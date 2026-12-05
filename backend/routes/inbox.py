"""
routes/inbox.py — the super-admin Inbox: sales@ mail + the coexistence WhatsApp
number. Every route is super-admin only (demo accounts excluded: they carry the
super-admin flag but must never read the store's mail).

Mail:      services/mail_inbox.py   (IMAP/SMTP, Gmail is the only store)
WhatsApp:  services/wa_inbox.py     (webhook-fed MySQL + Cloud API replies)
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import logging
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy.orm import Session

from auth.clerk_auth import require_feature
from database import get_db
from services import mail_inbox, mail_store, wa_inbox

logger = logging.getLogger(__name__)

# "inbox" is in DEMO_DENIED_FEATURES and in no grantable feature list, so this
# passes real super admins only.
require_inbox = require_feature("inbox")
router = APIRouter(prefix="/inbox", tags=["Inbox"], dependencies=[Depends(require_inbox)])

_MAX_UPLOAD = 25 * 1024 * 1024  # Gmail's own attachment ceiling


def _who(user) -> str:
    return (user or {}).get("email") or (user or {}).get("sub") or "super-admin"


def _mail(fn, *a, **kw):
    """Map mail errors onto HTTP statuses the UI can show as-is."""
    try:
        return fn(*a, **kw)
    except mail_inbox.MailNotConfigured as exc:
        raise HTTPException(503, str(exc))
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except (imaplib.IMAP4.error, RuntimeError, OSError) as exc:
        logger.warning("mail inbox error: %s", exc)
        raise HTTPException(502, f"Mail server error: {exc}")


async def _files(files: Optional[List[UploadFile]]) -> List[dict]:
    out, total = [], 0
    for f in files or []:
        data = await f.read()
        total += len(data)
        if total > _MAX_UPLOAD:
            raise HTTPException(413, "Attachments are over 25 MB in total")
        out.append({"data": data, "filename": f.filename or "file",
                    "mime": f.content_type or "application/octet-stream"})
    return out


def _download(blob: dict, inline: bool) -> Response:
    name = blob["filename"]
    disp = "inline" if inline else "attachment"
    return Response(blob["data"], media_type=blob["mime"] or "application/octet-stream", headers={
        "Content-Disposition": f"{disp}; filename*=UTF-8''{quote(name)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
    })


# ── mail ─────────────────────────────────────────────────────────────────────
@router.get("/mail/status")
def mail_status():
    return {"configured": mail_inbox.configured(), "account": mail_inbox.account(),
            "label_colors": mail_store.LABEL_COLORS}


@router.get("/mail/settings")
def mail_settings(db: Session = Depends(get_db)):
    return mail_store.get_settings(db)


@router.put("/mail/settings")
def mail_save_settings(body: dict, db: Session = Depends(get_db), user=Depends(require_inbox)):
    return _mail(mail_store.save_settings, db, _who(user), body)


@router.get("/mail/folders")
def mail_folders(db: Session = Depends(get_db)):
    folders = _mail(mail_inbox.list_folders)
    prefs = mail_store.label_prefs(db)
    for f in folders:
        p = prefs.get(f["id"], {})
        f["color"], f["hidden"] = p.get("color"), p.get("hidden", False)
    try:
        q = mail_inbox.quota()
    except Exception:
        q = None
    return {"folders": folders, "quota": q, "scheduled": len(mail_store.list_scheduled(db))}


class LabelIn(BaseModel):
    name: str


@router.post("/mail/labels")
def mail_create_label(body: LabelIn):
    return _mail(mail_inbox.create_label, body.name)


class LabelPatch(BaseModel):
    id: str
    name: Optional[str] = None
    color: Optional[str] = None
    hidden: Optional[bool] = None


@router.patch("/mail/labels")
def mail_update_label(body: LabelPatch, db: Session = Depends(get_db)):
    label_id = body.id
    if body.name:
        res = _mail(mail_inbox.rename_label, label_id, body.name)
        mail_store.rename_label_pref(db, label_id, res["id"])
        label_id = res["id"]
    if body.color is not None or body.hidden is not None:
        _mail(mail_store.set_label_pref, db, label_id, body.color, body.hidden)
    return {"ok": True, "id": label_id}


@router.delete("/mail/labels")
def mail_delete_label(id: str):
    return _mail(mail_inbox.delete_label, id)


@router.get("/mail/messages")
def mail_messages(folder: str = "INBOX", page: int = 0, q: str = "", category: str = "",
                  threaded: bool = True, page_size: int = 50, db: Session = Depends(get_db)):
    res = _mail(mail_inbox.list_conversations, folder, page, q, category, threaded, page_size)
    contacts = res.pop("_contacts", [])
    try:
        mail_store.seen_contacts(db, contacts)
        snoozed = mail_store.snooze_map(db, [m for it in res["items"] for m in it["msgids"]])
        muted = mail_store.muted_ids(db)
    except Exception as exc:
        logger.warning("mail list extras failed: %s", exc)
        snoozed, muted = {}, set()
    for it in res["items"]:
        left = [snoozed[m] for m in it["msgids"] if m in snoozed]
        it["snoozed_seconds"] = min(left) if left else None
        it["muted"] = it["thread_id"] in muted
    return res


@router.get("/mail/message")
def mail_message(folder: str, uid: int, db: Session = Depends(get_db)):
    res = _mail(mail_inbox.get_message, folder, uid)
    res["muted"] = res["message"].get("thread_id") in mail_store.muted_ids(db)
    res["blocked"] = [t["from"]["email"] for t in res["thread"]
                      if (t["from"].get("email") or "").lower() in set(mail_store.list_blocked(db))]
    return res


@router.get("/mail/raw")
def mail_raw(folder: str, uid: int, download: bool = False):
    raw = _mail(mail_inbox.raw_message, folder, uid)
    if download:
        return _download({"data": raw, "mime": "message/rfc822", "filename": f"message-{uid}.eml"}, False)
    return Response(raw.decode("utf-8", "replace"), media_type="text/plain; charset=utf-8",
                    headers={"X-Content-Type-Options": "nosniff"})


@router.get("/mail/attachment")
def mail_attachment(folder: str, uid: int, idx: int, inline: bool = False):
    return _download(_mail(mail_inbox.get_attachment, folder, uid, idx), inline)


@router.get("/mail/attachments.zip")
def mail_attachments_zip(folder: str, uid: int):
    return _download(_mail(mail_inbox.attachments_zip, folder, uid), False)


class ActionIn(BaseModel):
    folder: str
    uids: List[int] = []
    action: str
    target: str = ""
    select_all: Optional[dict] = None  # {"q":..., "category":...} = every match in the folder


@router.post("/mail/action")
def mail_action(body: ActionIn):
    if len(body.uids) > 2000:
        raise HTTPException(400, "Too many messages at once")
    if body.action == "delete_forever" and body.select_all is not None:
        pass  # emptying Trash/Spam — the UI confirms first
    return _mail(mail_inbox.act, body.folder, body.uids, body.action, body.target, select_all=body.select_all)


class UndoIn(BaseModel):
    ops: List[dict]


@router.post("/mail/undo")
def mail_undo(body: UndoIn):
    for op in body.ops:
        if op.get("action") not in mail_inbox.ACTIONS or op.get("action") == "delete_forever":
            raise HTTPException(400, "That can't be undone")
    return _mail(mail_inbox.run_undo, body.ops)


class SnoozeIn(BaseModel):
    folder: str
    uids: List[int]
    seconds: int  # from now, computed by the browser from the picked date/time


@router.post("/mail/snooze")
def mail_snooze(body: SnoozeIn, db: Session = Depends(get_db), user=Depends(require_inbox)):
    if body.seconds < 60 or body.seconds > 400 * 86400:
        raise HTTPException(400, "Pick a time between a minute and a year from now")
    rows = _mail(mail_inbox.snooze_move, body.folder, body.uids)
    mail_store.add_snoozes(db, _who(user), rows, body.seconds)
    return {"ok": True, "count": len(rows), "msgids": [r["msgid"] for r in rows]}


class MsgidsIn(BaseModel):
    msgids: List[str]


@router.post("/mail/unsnooze")
def mail_unsnooze(body: MsgidsIn, db: Session = Depends(get_db)):
    lid = mail_inbox.utf7_encode(mail_inbox.SNOOZE_LABEL)
    _mail(mail_inbox.label_by_msgid, body.msgids, add=["INBOX"], remove=[lid])
    mail_store.end_snoozes(db, body.msgids, status="cancelled")
    return {"ok": True}


class MuteIn(BaseModel):
    folder: str
    uids: List[int]
    thread_id: str
    subject: str = ""
    mute: bool = True


@router.post("/mail/mute")
def mail_mute(body: MuteIn, db: Session = Depends(get_db), user=Depends(require_inbox)):
    if body.mute:
        mail_store.mute(db, _who(user), body.thread_id, body.subject)
        if body.uids:
            _mail(mail_inbox.act, body.folder, body.uids, "archive")
    else:
        mail_store.unmute(db, body.thread_id)
    return {"ok": True}


@router.get("/mail/contacts")
def mail_contacts(q: str = "", db: Session = Depends(get_db)):
    return mail_store.search_contacts(db, q)


def _parse_keep(s: str) -> Optional[List[int]]:
    s = (s or "").strip()
    if s == "*":
        return None
    return [int(x) for x in s.split(",") if x.strip().isdigit()]


async def _compose(form: dict, files) -> "mail_inbox.EmailMessage":
    uploads = await _files(files)
    if form.get("src_folder") and form.get("src_uid"):
        keep = _parse_keep(form.get("src_keep", ""))
        if keep is None or keep:
            uploads += await run_in_threadpool(_mail, mail_inbox.forward_attachments,
                                               form["src_folder"], int(form["src_uid"]), keep)
        if sum(len(f["data"]) for f in uploads) > _MAX_UPLOAD:
            raise HTTPException(413, "Attachments are over 25 MB in total")
    return _mail(mail_inbox.build_message, form.get("to", ""), form.get("cc", ""), form.get("bcc", ""),
                 form.get("subject", ""), "", form.get("body_html", ""), form.get("in_reply_to", ""),
                 form.get("references", ""), uploads, form.get("quoted_html", ""))


def _compose_form(to: str = Form(""), cc: str = Form(""), bcc: str = Form(""), subject: str = Form(""),
                  body_html: str = Form(""), in_reply_to: str = Form(""), references: str = Form(""),
                  quoted_html: str = Form(""), draft_uid: Optional[int] = Form(None),
                  src_folder: str = Form(""), src_uid: Optional[int] = Form(None), src_keep: str = Form(""),
                  schedule_in: Optional[int] = Form(None)) -> dict:
    return locals()


@router.post("/mail/send")
async def mail_send(form: dict = Depends(_compose_form), files: Optional[List[UploadFile]] = File(None),
                    db: Session = Depends(get_db), user=Depends(require_inbox)):
    if not mail_inbox.configured():
        raise HTTPException(503, "Mail inbox is not configured")
    msg = await _compose(form, files)
    if not mail_inbox.recipients(msg):
        raise HTTPException(400, "Add at least one recipient")
    scheduled = form.get("schedule_in") is not None
    delay = int(form["schedule_in"]) if scheduled else int(mail_store.get_settings(db)["undo_seconds"])
    if scheduled and not (60 <= delay <= 400 * 86400):
        raise HTTPException(400, "Schedule between a minute and a year from now")
    oid = mail_store.queue_send(db, _who(user), msg.as_bytes(), msg.get("Subject", ""),
                                ", ".join(mail_inbox.recipients(msg)), delay, scheduled, form.get("draft_uid"))
    logger.info("inbox mail queued #%s by %s (%ss)", oid, _who(user), delay)
    return {"id": oid, "scheduled": scheduled, "seconds": delay}


def _to_compose(raw: bytes) -> dict:
    p = mail_inbox.parse_message(raw)
    addr = lambda lst: ", ".join(f'{a["name"]} <{a["email"]}>' if a["name"] else a["email"] for a in lst)  # noqa: E731
    return {"to": addr(p["to"]), "cc": addr(p["cc"]), "bcc": addr(p["bcc"]),
            "subject": p["subject"] if p["subject"] != "(no subject)" else "",
            "body_html": p["html"], "in_reply_to": p["in_reply_to"], "references": p["references"]}


@router.post("/mail/outbox/{oid}/cancel")
def mail_cancel(oid: int, db: Session = Depends(get_db)):
    """Undo send / cancel a scheduled send: the message goes back to Drafts."""
    got = mail_store.cancel_send(db, oid)
    if got is None:
        raise HTTPException(409, "Too late — the message has already been sent")
    raw, old_draft = got
    draft = _mail(mail_inbox.save_draft, raw, old_draft)  # replaces the draft it came from
    draft["attachments"] = mail_inbox._attachments(email.message_from_bytes(raw, policy=email.policy.default))
    return {"ok": True, "draft": draft, "compose": _to_compose(raw)}


@router.get("/mail/outbox/{oid}")
def mail_outbox(oid: int, db: Session = Depends(get_db)):
    row = mail_store.outbox_status(db, oid)
    if not row:
        raise HTTPException(404, "Not found")
    return row


@router.get("/mail/scheduled")
def mail_scheduled(db: Session = Depends(get_db)):
    return mail_store.list_scheduled(db)


class RescheduleIn(BaseModel):
    seconds: int


@router.post("/mail/scheduled/{oid}/reschedule")
def mail_reschedule(oid: int, body: RescheduleIn, db: Session = Depends(get_db)):
    if not (60 <= body.seconds <= 400 * 86400):
        raise HTTPException(400, "Schedule between a minute and a year from now")
    if not mail_store.reschedule(db, oid, body.seconds):
        raise HTTPException(409, "It has already been sent")
    return {"ok": True}


@router.post("/mail/draft")
async def mail_draft(form: dict = Depends(_compose_form), files: Optional[List[UploadFile]] = File(None)):
    msg = await _compose(form, files)
    raw = msg.as_bytes()
    res = await run_in_threadpool(_mail, mail_inbox.save_draft, raw, form.get("draft_uid"))
    # The composer re-points its attachments at the saved draft (same bytes →
    # same part indexes as Gmail will serve).
    res["attachments"] = mail_inbox._attachments(email.message_from_bytes(raw, policy=email.policy.default))
    return res


# filters, blocked senders
class FilterIn(BaseModel):
    criteria: dict
    actions: dict
    apply_existing: bool = False


@router.get("/mail/filters")
def mail_filters(db: Session = Depends(get_db)):
    return {"filters": mail_store.list_filters(db), "blocked": mail_store.list_blocked(db)}


@router.post("/mail/filters")
def mail_create_filter(body: FilterIn, db: Session = Depends(get_db), user=Depends(require_inbox)):
    row = _mail(mail_store.save_filter, db, _who(user), body.criteria, body.actions)
    if body.apply_existing:
        from services import mail_automation
        row["applied"] = _mail(mail_automation.apply_filter_now, row)
    return row


@router.put("/mail/filters/{fid}")
def mail_update_filter(fid: int, body: FilterIn, db: Session = Depends(get_db), user=Depends(require_inbox)):
    return _mail(mail_store.save_filter, db, _who(user), body.criteria, body.actions, fid)


@router.delete("/mail/filters/{fid}")
def mail_delete_filter(fid: int, db: Session = Depends(get_db)):
    mail_store.delete_filter(db, fid)
    return {"ok": True}


class BlockIn(BaseModel):
    email: str
    block: bool = True


@router.post("/mail/block")
def mail_block(body: BlockIn, db: Session = Depends(get_db), user=Depends(require_inbox)):
    if body.block:
        _mail(mail_store.block, db, _who(user), body.email)
        # Like Gmail: what is already in the Inbox from them goes to Spam too.
        ids = _mail(mail_inbox.search_msgids, "INBOX", f"from:{body.email.strip()}")
        if ids:
            _mail(mail_inbox.act, "INBOX", None, "spam", msgids=ids)
    else:
        mail_store.unblock(db, body.email)
    return {"ok": True}


# ── WhatsApp (coexistence) ───────────────────────────────────────────────────
def _wa(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except wa_inbox.WindowClosed as exc:
        raise HTTPException(409, str(exc))
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/wa/status")
def wa_status(db: Session = Depends(get_db)):
    return wa_inbox.status(db)


class EsConfigIn(BaseModel):
    es_config_id: str


@router.post("/wa/es-config")
def wa_es_config(body: EsConfigIn, db: Session = Depends(get_db), user=Depends(require_inbox)):
    _wa(wa_inbox.set_es_config, db, _who(user), body.es_config_id)
    return wa_inbox.status(db)


class ConnectIn(BaseModel):
    code: str
    waba_id: Optional[str] = ""
    phone_number_id: Optional[str] = ""
    page_url: Optional[str] = ""


@router.post("/wa/connect")
def wa_connect(body: ConnectIn, db: Session = Depends(get_db), user=Depends(require_inbox)):
    return _wa(wa_inbox.connect, db, _who(user), body.code, body.waba_id, body.phone_number_id, body.page_url)


class ManualIn(BaseModel):
    phone_number_id: str


@router.post("/wa/link")
def wa_link(body: ManualIn, db: Session = Depends(get_db), user=Depends(require_inbox)):
    return _wa(wa_inbox.link_manual, db, _who(user), body.phone_number_id)


@router.post("/wa/disconnect")
def wa_disconnect(db: Session = Depends(get_db), user=Depends(require_inbox)):
    wa_inbox.disconnect(db, _who(user))
    return wa_inbox.status(db)


@router.get("/wa/chats")
def wa_chats(q: str = "", db: Session = Depends(get_db)):
    return wa_inbox.list_chats(db, q)


@router.get("/wa/messages")
def wa_messages(contact: str, before: Optional[int] = None, db: Session = Depends(get_db)):
    return wa_inbox.list_messages(db, contact, before)


class ReadIn(BaseModel):
    contact: str


@router.post("/wa/read")
def wa_read(body: ReadIn, db: Session = Depends(get_db)):
    wa_inbox.mark_read(db, body.contact)
    return {"ok": True}


@router.post("/wa/send")
async def wa_send(
    contact: str = Form(...), body: str = Form(""),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db), user=Depends(require_inbox),
):
    blob = None
    if file is not None:
        data = await file.read()
        if len(data) > 16 * 1024 * 1024:
            raise HTTPException(413, "WhatsApp files must be under 16 MB")
        blob = {"data": data, "filename": file.filename or "file",
                "mime": file.content_type or "application/octet-stream"}
    return await run_in_threadpool(_wa, wa_inbox.send, db, _who(user), contact, body, blob)


@router.get("/wa/media/{media_id}")
def wa_media(media_id: str, db: Session = Depends(get_db)):
    return _download(_wa(wa_inbox.fetch_media, db, media_id), inline=True)
