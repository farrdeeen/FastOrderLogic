"""
routes/customer_app.py
──────────────────────
API for the customer chat app (PWA served at /c/) — mounted at /app — plus the
few dashboard-side endpoints it needs (/app-admin). Storage and the reasoning
behind it live in services/customer_app.py.

Customer auth is a device token (Authorization: Bearer <token>) minted after a
WhatsApp OTP. It never expires; only a revoke ends it.
"""

import asyncio
import io
import logging
import os
import time
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from auth.clerk_auth import get_current_user as require_user, require_super_admin
from database import SessionLocal
from services import customer_app as svc
from services.chat_media_service import save_media_bytes
from services.chat_service import save_message

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/app", tags=["Customer App"])
admin_router = APIRouter(prefix="/app-admin", tags=["Customer App Admin"])

MAX_UPLOAD_BYTES = 64 * 1024 * 1024
SYNC_WAIT_SECONDS = 25


def get_db():
    db = SessionLocal()
    try:
        svc.ensure_schema(db)
        yield db
    finally:
        db.close()


def current_device(authorization: str = Header(""), db: Session = Depends(get_db)) -> dict:
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    dev = svc.device_for_token(db, token)
    if not dev:
        raise HTTPException(status_code=401, detail="Not logged in")
    return dev


def _kind(kind: str) -> str:
    if kind not in svc.KINDS:
        raise HTTPException(status_code=404, detail="No such chat")
    return kind


# ── login ────────────────────────────────────────────────────────────────────

class OtpSend(BaseModel):
    mobile: str


class OtpVerify(BaseModel):
    mobile: str
    code: str
    label: Optional[str] = None


async def _deliver_otp(mobile: str, code: str) -> None:
    """WhatsApp AUTHENTICATION template (copy-code button). If the template is
    not approved yet, fall back to plain text — that only reaches numbers inside
    the 24h customer-service window, so the template is what makes this work for
    everyone."""
    from services.whatsapp_service import send_template_message, send_text_message

    to = f"91{mobile}"
    name = os.getenv("APP_OTP_TEMPLATE", "app_login_code")
    lang = os.getenv("APP_OTP_TEMPLATE_LANG", "en")
    try:
        await send_template_message(to, name, language=lang, components=[
            {"type": "body", "parameters": [{"type": "text", "text": code}]},
            {"type": "button", "sub_type": "url", "index": "0",
             "parameters": [{"type": "text", "text": code}]},
        ])
        return
    except Exception as exc:
        logger.warning("App OTP template send failed (%s); trying plain text", exc)
    await send_text_message(to, f"{code} is your login code. It expires in {svc.OTP_TTL_MINUTES} minutes. Do not share it.")


@router.post("/otp/send")
async def otp_send(body: OtpSend, db: Session = Depends(get_db)):
    mobile = svc.normalize_mobile(body.mobile)
    if not mobile:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number")
    try:
        code = svc.create_otp(db, mobile)
    except svc.OtpError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    if svc.otp_echo_enabled():
        return {"sent": True, "mobile": mobile, "dev_code": code}
    try:
        await _deliver_otp(mobile, code)
    except Exception:
        logger.exception("App OTP delivery failed for %s", mobile)
        raise HTTPException(status_code=502, detail="Could not send the code on WhatsApp. Try again.")
    return {"sent": True, "mobile": mobile}


@router.post("/otp/verify")
def otp_verify(body: OtpVerify, request: Request, db: Session = Depends(get_db)):
    mobile = svc.normalize_mobile(body.mobile)
    if not mobile:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number")
    try:
        svc.verify_otp(db, mobile, body.code)
    except svc.OtpError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    label = body.label or request.headers.get("user-agent", "")
    token = svc.create_device(db, mobile, label)
    svc.ensure_threads(db, mobile)
    return {"token": token, **_me(db, mobile)}


def _me(db: Session, mobile: str) -> dict:
    name = db.execute(text("SELECT wa_contact_name FROM chat_sessions WHERE phone_number = :ph"),
                      {"ph": svc.thread_phone("staff", mobile)}).scalar()
    return {"mobile": mobile, "name": name or ""}


@router.get("/me")
def me(dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    return {**_me(db, dev["mobile"]), "device_id": dev["id"]}


class MePatch(BaseModel):
    name: str


@router.patch("/me")
def me_patch(body: MePatch, dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    svc.set_name(db, dev["mobile"], body.name)
    return _me(db, dev["mobile"])


@router.post("/logout")
def logout(dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    svc.revoke_device(db, dev["id"])
    return {"ok": True}


@router.get("/devices")
def devices(dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    return [{**d, "current": d["id"] == dev["id"]} for d in svc.list_devices(db, dev["mobile"])]


@router.delete("/devices/{device_id}")
def device_delete(device_id: int, dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    if not svc.revoke_device(db, device_id, mobile=dev["mobile"]):
        raise HTTPException(status_code=404, detail="Device not found")
    return {"ok": True}


# ── brand + manifest (public) ────────────────────────────────────────────────

@router.get("/brand")
def brand(db: Session = Depends(get_db)):
    return svc.get_brand(db)


@router.get("/manifest.webmanifest")
def manifest(db: Session = Depends(get_db)):
    b = svc.get_brand(db)
    icons = [
        {"src": b["icon_192"] or "/c/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": b["icon_512"] or "/c/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": b["icon_512"] or "/c/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ]
    return JSONResponse({
        "id": "/c/",
        "name": b["name"],
        "short_name": b["name"][:12],
        "start_url": "/c/",
        "scope": "/c/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#ffffff",
        "theme_color": "#008069",
        "icons": icons,
    }, media_type="application/manifest+json")


# ── threads + messages ───────────────────────────────────────────────────────

@router.get("/threads")
def threads(dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    svc.ensure_threads(db, dev["mobile"])
    return svc.thread_summaries(db, dev["mobile"])


@router.get("/threads/{kind}/messages")
def thread_messages(
    kind: str,
    before_id: Optional[int] = Query(None),
    limit: int = Query(60, ge=1, le=200),
    read: bool = Query(True, description="Mark the staff messages read (thread is open)"),
    dev: dict = Depends(current_device),
    db: Session = Depends(get_db),
):
    sid = svc.session_id_for(db, dev["mobile"], _kind(kind))
    if read and not before_id:
        svc.mark_read(db, sid, "customer")
    return svc.list_messages(db, sid, before_id=before_id, limit=limit)


@router.post("/threads/{kind}/messages")
async def thread_send(
    kind: str,
    text_body: str = Form("", alias="text"),
    client_id: str = Form(""),
    reply_to: Optional[int] = Form(None),
    voice: bool = Form(False),
    duration: Optional[float] = Form(None),
    lat: Optional[float] = Form(None),
    lng: Optional[float] = Form(None),
    place: str = Form(""),
    contact_name: str = Form(""),
    contact_phone: str = Form(""),
    file: Optional[UploadFile] = File(None),
    background: BackgroundTasks = None,
    dev: dict = Depends(current_device),
    db: Session = Depends(get_db),
):
    mobile = dev["mobile"]
    sid = svc.session_id_for(db, mobile, _kind(kind))
    client_id = (client_id or "")[:120]

    # The offline queue retries on flaky networks: the same client_id twice is
    # one message, not two.
    dup = svc.existing_by_client_id(db, sid, client_id)
    if dup:
        return dup

    caption = (text_body or "").strip()
    meta: dict = {"flow": "customer_app"}
    rmeta = svc.reply_meta(db, sid, reply_to)
    if rmeta:
        meta["reply_to"] = rmeta

    app_media = None
    if file is not None and file.filename:
        data = await file.read()
        if not data:
            raise HTTPException(status_code=400, detail="File is empty")
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="File is larger than 64 MB")
        ctype = file.content_type or "application/octet-stream"
        saved = save_media_bytes(data, filename=file.filename, folder=f"app/{sid}", content_type=ctype)
        if voice or ctype.startswith("audio/"):
            media_type = "audio"
        elif ctype.startswith("image/"):
            media_type = "image"
        elif ctype.startswith("video/"):
            media_type = "video"
        else:
            media_type = "document"
        meta.update({
            "media_type": media_type,
            "mime_type": ctype,
            "media_url": saved["public_url"],
            "download_url": saved["download_url"],
            "file_name": saved["filename"],
            "file_size": saved["size"],
        })
        app_media = {"path": saved["path"], "url": saved["public_url"], "mime": ctype, "name": saved["filename"]}
        if voice:
            meta["voice"] = True
        if duration:
            meta["duration"] = round(float(duration), 1)
        message = caption or {
            "image": "📷 Photo", "video": "🎥 Video", "audio": "🎤 Voice message",
        }.get(media_type, f"📄 {saved['filename']}")
    elif lat is not None and lng is not None:
        meta.update({"kind": "location", "location": {"lat": lat, "lng": lng, "name": place[:200]}})
        message = f"📍 Location{(': ' + place[:200]) if place else ''}\nhttps://maps.google.com/?q={lat},{lng}"
    elif contact_phone.strip():
        meta.update({"kind": "contact", "contact": {"name": contact_name[:120], "phone": contact_phone[:40]}})
        message = f"👤 Contact: {contact_name[:120]} {contact_phone[:40]}".strip()
    elif caption:
        message = caption
    else:
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    msg_id = save_message(db, sid, "user", message, wa_message_id=client_id or None, meta=meta)
    db.execute(text("UPDATE chat_messages SET status = 'sent' WHERE id = :id"), {"id": msg_id})
    db.execute(text(
        "UPDATE chat_sessions SET typing_by = NULL, typing_until = NULL, status = 'active' WHERE id = :sid"
    ), {"sid": sid})
    db.commit()
    row = db.execute(text(
        "SELECT id, wa_message_id, sender, message, meta, status, timestamp FROM chat_messages WHERE id = :id"
    ), {"id": msg_id}).mappings().first()
    if kind == "staff":
        background.add_task(_run_staff_ai, mobile, sid, message, client_id or f"app-{msg_id}",
                            (rmeta or {}).get("wa_id") or "", msg_id, app_media, caption)
    elif _is_accounts_md(svc.thread_phone(kind, mobile)):
        background.add_task(_run_accounts, sid, svc.thread_phone(kind, mobile), message, rmeta, app_media, caption)
    return svc.serialize(row)


def _is_accounts_md(phone: str) -> bool:
    from services.payment_receipt_service import is_accounts_app_thread
    return is_accounts_app_thread(phone)


async def _run_accounts(session_id: int, phone: str, message: str, rmeta: Optional[dict],
                        media: Optional[dict], caption: str) -> None:
    """The accounts number writing in its MD thread gets exactly what its
    WhatsApp chat gets: "received" quote-replies, admin orders, serial entries
    and bills. Its own DB session — the request's is closed by now."""
    from services import admin_bill_service
    from services.payment_receipt_service import handle_accounts_message

    quoted_wa_id = (rmeta or {}).get("wa_id") or ""
    db = SessionLocal()
    try:
        if media:
            if admin_bill_service.is_bill_caption(caption) or admin_bill_service.is_bill_reply(db, quoted_wa_id):
                await admin_bill_service.handle_media(
                    db, session_id, phone, {"path": media["path"], "mime": media["mime"], "name": media["name"]},
                    caption, quoted_wa_id,
                )
        else:
            await handle_accounts_message(db, session_id, phone, message, rmeta, quoted_wa_id)
    except Exception:
        logger.exception("Accounts message in MD thread %s failed", session_id)
    finally:
        db.close()


async def _run_staff_ai(mobile: str, session_id: int, message: str, turn_id: str, reply_to_wa_id: str,
                        msg_id: Optional[int] = None, media: Optional[dict] = None, caption: str = "") -> None:
    """The Staff thread is AI-first: the same pipeline as a WhatsApp message
    (brain, orders, payment links), on the app thread. Its own DB session — the
    request's is closed by now. The pipeline itself stops when staff have taken
    the chat over (is_human), exactly as on WhatsApp."""
    from services import chat_service

    db = SessionLocal()
    try:
        human = db.execute(text("SELECT is_human FROM chat_sessions WHERE id = :sid"), {"sid": session_id}).scalar()
        if human:
            return
        svc.set_typing(db, session_id, "agent")  # customer sees "typing…" while the AI composes
        phone = svc.thread_phone("staff", mobile)
        if media:
            # Photos get the WhatsApp photo pipeline: a vision reading, the
            # payment-proof check, then product search. Voice/video/files get
            # its "please type it" reply, as on WhatsApp.
            await chat_service.handle_inbound_media(
                db=db, phone=phone, media_url=media["url"], media_type=media["mime"],
                filename=media["name"], wa_message_id=turn_id, reply_to_wa_id=reply_to_wa_id,
                caption=caption, saved_message_id=msg_id, local_path=media["path"],
            )
        else:
            await chat_service.handle_inbound_message(
                db=db, phone=phone, text_body=message,
                wa_message_id=turn_id, reply_to_wa_id=reply_to_wa_id, already_saved=True,
            )
    except Exception:
        logger.exception("Staff-thread AI reply failed for session %s", session_id)
    finally:
        try:
            db.execute(text(
                "UPDATE chat_sessions SET typing_by = NULL, typing_until = NULL, updated_at = NOW() "
                "WHERE id = :sid AND typing_by = 'agent'"), {"sid": session_id})
            db.commit()
        except Exception:
            db.rollback()
        db.close()


class EditBody(BaseModel):
    text: str


class ReactBody(BaseModel):
    emoji: str = ""


def _msg_errors(fn):
    try:
        return fn()
    except KeyError:
        raise HTTPException(status_code=404, detail="Message not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/messages/{message_id}")
def message_edit(message_id: int, body: EditBody, dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    return _msg_errors(lambda: svc.edit_message(db, dev["mobile"], message_id, body.text))


@router.delete("/messages/{message_id}")
def message_delete(message_id: int, dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    return _msg_errors(lambda: svc.delete_message(db, dev["mobile"], message_id))


@router.post("/messages/{message_id}/react")
def message_react(message_id: int, body: ReactBody, dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    return _msg_errors(lambda: svc.react(db, dev["mobile"], message_id, body.emoji))


@router.post("/messages/{message_id}/star")
def message_star(message_id: int, dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    return _msg_errors(lambda: svc.toggle_star(db, dev["mobile"], message_id))


@router.post("/threads/{kind}/typing")
def typing(kind: str, dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    svc.set_typing(db, svc.session_id_for(db, dev["mobile"], _kind(kind)), "customer")
    return {"ok": True}


@router.get("/sync")
async def sync(fp: str = Query(""), dev: dict = Depends(current_device)):
    """Long-poll: returns as soon as anything visible changes (or after ~25s).
    Plain HTTP on purpose — no websocket means no extra Apache ws:// rules on
    the host or the VM, and it is correct across gunicorn workers because the
    state it watches is in MySQL."""
    mobile = dev["mobile"]

    def _probe():
        db = SessionLocal()
        try:
            ids = [t["session_id"] for t in svc.thread_summaries(db, mobile)]
            svc.mark_delivered(db, ids)
            return svc.fingerprint(db, ids)
        finally:
            db.close()

    deadline = time.monotonic() + SYNC_WAIT_SECONDS
    current = await run_in_threadpool(_probe)
    while current == fp and time.monotonic() < deadline:
        await asyncio.sleep(1.0)
        current = await run_in_threadpool(_probe)
    return {"fp": current, "changed": current != fp}


# ── push ─────────────────────────────────────────────────────────────────────

class PushSub(BaseModel):
    endpoint: str
    keys: dict


@router.get("/push/key")
def push_key():
    from services.web_push_service import public_key_payload
    return public_key_payload()


@router.post("/push/subscribe")
def push_subscribe(body: PushSub, request: Request, dev: dict = Depends(current_device), db: Session = Depends(get_db)):
    from services.web_push_service import save_subscription
    return save_subscription(
        db, user_id=f"app:{dev['mobile']}", endpoint=body.endpoint,
        p256dh=str(body.keys.get("p256dh") or ""), auth=str(body.keys.get("auth") or ""),
        platform="customer-app", user_agent=request.headers.get("user-agent", "")[:255],
    )


# ── dashboard side ───────────────────────────────────────────────────────────

def _png(data: bytes, size: int) -> bytes:
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGBA")
    img.thumbnail((size, size))
    canvas = Image.new("RGBA", (size, size), (255, 255, 255, 255))
    canvas.paste(img, ((size - img.width) // 2, (size - img.height) // 2), img)
    out = io.BytesIO()
    canvas.save(out, "PNG")
    return out.getvalue()


def _avatar(data: bytes, size: int = 256) -> bytes:
    """Center-crop to a square PNG — avatars render as circles, so no padding."""
    from PIL import Image, ImageOps

    img = ImageOps.fit(Image.open(io.BytesIO(data)).convert("RGB"), (size, size))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


@admin_router.get("/brand")
def admin_brand(_=Depends(require_user), db: Session = Depends(get_db)):
    return svc.get_brand(db)


@admin_router.post("/brand")
async def admin_brand_save(
    name: Optional[str] = Form(None),
    md_label: Optional[str] = Form(None),
    staff_label: Optional[str] = Form(None),
    remove_logo: bool = Form(False),
    logo: Optional[UploadFile] = File(None),
    remove_md_photo: bool = Form(False),
    md_photo: Optional[UploadFile] = File(None),
    remove_staff_photo: bool = Form(False),
    staff_photo: Optional[UploadFile] = File(None),
    _=Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    values = {
        "name": name.strip()[:40] if name is not None else None,
        "md_label": md_label.strip()[:24] if md_label is not None else None,
        "staff_label": staff_label.strip()[:24] if staff_label is not None else None,
    }
    if remove_logo:
        values.update({"logo_url": "", "icon_192": "", "icon_512": ""})
    if logo is not None and logo.filename:
        data = await logo.read()
        try:
            icon192, icon512 = _png(data, 192), _png(data, 512)
        except Exception:
            raise HTTPException(status_code=400, detail="Logo must be an image (PNG/JPG/WebP)")
        values["logo_url"] = save_media_bytes(data, logo.filename, "app/brand", logo.content_type)["public_url"]
        values["icon_192"] = save_media_bytes(icon192, "icon-192.png", "app/brand", "image/png")["public_url"]
        values["icon_512"] = save_media_bytes(icon512, "icon-512.png", "app/brand", "image/png")["public_url"]
    for key, upload, remove in (("md_photo", md_photo, remove_md_photo), ("staff_photo", staff_photo, remove_staff_photo)):
        if remove:
            values[key] = ""
        if upload is not None and upload.filename:
            try:
                png = _avatar(await upload.read())
            except Exception:
                raise HTTPException(status_code=400, detail="Profile photo must be an image (PNG/JPG/WebP)")
            values[key] = save_media_bytes(png, f"{key}.png", "app/brand", "image/png")["public_url"]
    return svc.save_brand(db, values)


def _app_session(db: Session, session_id: int, user: dict) -> dict:
    row = db.execute(text("SELECT id, phone_number, channel FROM chat_sessions WHERE id = :sid"),
                     {"sid": session_id}).mappings().first()
    if not row or not svc.kind_of_phone(row["phone_number"]):
        raise HTTPException(status_code=404, detail="Not an app chat")
    if svc.kind_of_phone(row["phone_number"]) == "md" and not is_md_viewer(user):
        raise HTTPException(status_code=403, detail="MD chats are private to the super admin")
    return dict(row)


def is_md_viewer(user: dict) -> bool:
    # A demo account carries fol_is_super_admin to see everything else; the
    # MD's private thread is not part of the demo.
    return bool(user.get("fol_is_super_admin")) and not user.get("fol_is_demo")


@admin_router.post("/typing/{session_id}")
def admin_typing(session_id: int, user=Depends(require_user), db: Session = Depends(get_db)):
    _app_session(db, session_id, user)
    svc.set_typing(db, session_id, "agent")
    return {"ok": True}


@admin_router.get("/sessions/{session_id}")
def admin_session(session_id: int, user=Depends(require_user), db: Session = Depends(get_db)):
    row = _app_session(db, session_id, user)
    mobile = row["phone_number"][3:]
    t = db.execute(text("SELECT typing_by, typing_until FROM chat_sessions WHERE id = :sid"),
                   {"sid": session_id}).mappings().first()
    from datetime import datetime
    return {
        "mobile": mobile,
        "kind": svc.kind_of_phone(row["phone_number"]),
        "last_seen": svc.last_seen(db, mobile),
        "customer_typing": bool(t and t["typing_by"] == "customer" and t["typing_until"] and t["typing_until"] > datetime.now()),
        "devices": svc.list_devices(db, mobile),
    }


@admin_router.delete("/devices/{device_id}")
def admin_device_revoke(device_id: int, _=Depends(require_super_admin), db: Session = Depends(get_db)):
    if not svc.revoke_device(db, device_id):
        raise HTTPException(status_code=404, detail="Device not found")
    return {"ok": True}
