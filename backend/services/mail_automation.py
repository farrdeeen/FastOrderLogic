"""
services/mail_automation.py
───────────────────────────
Background loop for the Inbox mail features Gmail runs server-side and IMAP
does not expose. Started from main.py in every gunicorn worker; a MySQL
GET_LOCK makes each pass run in exactly one of them.

Every 5 s   send what is due in mail_outbox (undo window over, or scheduled time)
Every 30 s  wake snoozed mail · blocked senders → Spam · muted threads skip the
            Inbox · filters on new Inbox mail · vacation auto-reply

Ceiling: these run while the backend runs. Mail that arrives while it is down is
filtered when it comes back (we track the last processed Inbox UID), but a
Gmail-side filter would have acted instantly.
"""
from __future__ import annotations

import asyncio
import email
import email.policy
import logging
import smtplib
import time
from contextlib import contextmanager
from datetime import date, datetime
from email.message import EmailMessage
from email.utils import format_datetime, localtime, make_msgid
from typing import List

from database import SessionLocal, engine
from services import mail_inbox, mail_store

logger = logging.getLogger(__name__)

_TASK = None
_SLOW_EVERY = 30.0


@contextmanager
def _single_runner(name: str):
    conn = engine.connect()
    try:
        got = conn.exec_driver_sql(f"SELECT GET_LOCK('{name}', 0)").scalar()
        yield got == 1
    finally:
        try:
            conn.exec_driver_sql(f"SELECT RELEASE_LOCK('{name}')")
        finally:
            conn.close()


# ── sending ──────────────────────────────────────────────────────────────────
def send_due() -> int:
    db = SessionLocal()
    n = 0
    try:
        for row in mail_store.claim_due(db):
            raw = bytes(row["raw"] or b"")
            try:
                mail_inbox.smtp_send(raw)
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, ValueError,
                    smtplib.SMTPDataError) as exc:
                mail_store.mark_sent(db, row["id"], error=str(exc))
                continue
            except Exception as exc:  # network / auth — retry a few times
                mail_store.mark_sent(db, row["id"], error=str(exc), retry=row["attempts"] < 3)
                logger.warning("mail outbox %s send failed: %s", row["id"], exc)
                continue
            mail_store.mark_sent(db, row["id"])
            n += 1
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            people = [{"name": nm, "email": a} for nm, a in email.utils.getaddresses(
                [str(v) for h in ("To", "Cc", "Bcc") for v in (msg.get_all(h) or [])])]
            try:
                mail_store.seen_contacts(db, people, contacted=True)
            except Exception:
                pass
            if row.get("draft_uid"):
                try:
                    mail_inbox.delete_draft(row["draft_uid"])
                except Exception as exc:
                    logger.info("could not delete sent draft %s: %s", row["draft_uid"], exc)
    finally:
        db.close()
    return n


# ── filters ──────────────────────────────────────────────────────────────────
def _forward(msgid: str, to: str) -> None:
    all_mail = mail_inbox._run(lambda c: mail_inbox._folder_of(c, "all"))
    uids = mail_inbox._run(lambda c: (mail_inbox._select(c, all_mail, readonly=True),
                                      mail_inbox._uids_for_msgids(c, [msgid]))[1])
    if not uids:
        return
    raw = mail_inbox.raw_message(all_mail, uids[0])
    orig = email.message_from_bytes(raw, policy=email.policy.default)
    fwd = EmailMessage()
    fwd["From"] = mail_inbox.account()
    fwd["To"] = to
    fwd["Subject"] = f"Fwd: {orig.get('Subject', '')}"
    fwd["Date"] = format_datetime(localtime())
    fwd["Message-ID"] = make_msgid()
    fwd.set_content(f"---------- Forwarded message ---------\nFrom: {orig.get('From', '')}\n"
                    f"Date: {orig.get('Date', '')}\nSubject: {orig.get('Subject', '')}\nTo: {orig.get('To', '')}\n")
    fwd.add_attachment(raw, maintype="message", subtype="rfc822", filename="original.eml")
    mail_inbox.smtp_send(fwd.as_bytes())


def apply_filter_actions(msgids: List[str], actions: dict) -> None:
    """Act on messages by Gmail message id, wherever they are (All Mail)."""
    if not msgids:
        return
    all_mail = mail_inbox._run(lambda c: mail_inbox._folder_of(c, "all"))
    if actions.get("label"):
        mail_inbox.label_by_msgid(msgids, add=[actions["label"]])
    if actions.get("important"):
        mail_inbox.label_by_msgid(msgids, add=["\\Important"])
    if actions.get("not_important"):
        mail_inbox.label_by_msgid(msgids, remove=["\\Important"])
    if actions.get("mark_read"):
        mail_inbox.label_by_msgid(msgids, unread=False)
    if actions.get("star"):
        mail_inbox.act(all_mail, None, "star", msgids=msgids)
    for mid in msgids[:20] if actions.get("forward_to") else []:
        try:
            _forward(mid, actions["forward_to"])
        except Exception as exc:
            logger.warning("filter forward failed: %s", exc)
    if actions.get("delete"):
        mail_inbox.act(all_mail, None, "trash", msgids=msgids)
    elif actions.get("skip_inbox"):
        mail_inbox.label_by_msgid(msgids, remove=["INBOX"])


def apply_filter_now(filter_row: dict) -> int:
    """'Also apply filter to matching conversations' — over All Mail."""
    all_mail = mail_inbox._run(lambda c: mail_inbox._folder_of(c, "all"))
    ids = mail_inbox.search_msgids(all_mail, filter_row["query"])
    apply_filter_actions(ids, filter_row["actions"])
    return len(ids)


# ── vacation responder ───────────────────────────────────────────────────────
def _vacation_active(v: dict) -> bool:
    if not v.get("enabled"):
        return False
    today = date.today().isoformat()
    if v.get("start") and today < v["start"]:
        return False
    if v.get("end") and today > v["end"]:
        return False
    return True


def _vacation_reply(db, v: dict, m: dict) -> None:
    sender = (m["from"].get("email") or "").lower()
    me = mail_inbox.account().lower()
    if not sender or sender == me or m["bulk"] or "noreply" in sender or "no-reply" in sender or "mailer-daemon" in sender:
        return
    if v.get("only_contacts") and not mail_store.is_contact(db, sender):
        return
    if not mail_store.vacation_should_reply(db, sender):
        return
    subject = v.get("subject") or f"Re: {m.get('subject') or ''}"
    msg = mail_inbox.build_message(sender, "", "", subject, body_html=v.get("body_html") or "",
                                   in_reply_to=m.get("message_id") or "")
    msg["Auto-Submitted"] = "auto-replied"
    mail_inbox.smtp_send(msg.as_bytes())
    mail_store.vacation_mark(db, sender)


# ── the slow pass ────────────────────────────────────────────────────────────
def slow_pass() -> dict:
    db = SessionLocal()
    stats = {"unsnoozed": 0, "blocked": 0, "muted": 0, "filtered": 0, "vacation": 0}
    try:
        mail_store.requeue_stuck(db)
        due = mail_store.due_snoozes(db)
        if due:
            snooze_label = mail_inbox.utf7_encode(mail_inbox.SNOOZE_LABEL)
            for d in due:
                mail_inbox.label_by_msgid([d["msgid"]], add=[d["source_label"] or "INBOX"],
                                          remove=[snooze_label], unread=True)
            mail_store.end_snoozes(db, [d["msgid"] for d in due])
            stats["unsnoozed"] = len(due)

        state = mail_store.get_state(db, "auto_inbox", {}) or {}
        res = mail_inbox.new_inbox_messages(int(state.get("last_uid") or 0), state.get("validity") or "")
        first_run = not state
        new = [] if first_run else [m for m in res["messages"] if m["msgid"]]
        if new:
            blocked = set(mail_store.list_blocked(db))
            muted = mail_store.muted_ids(db)
            spam_ids = [m["msgid"] for m in new if (m["from"].get("email") or "").lower() in blocked]
            if spam_ids:
                mail_inbox.act("INBOX", None, "spam", msgids=spam_ids)
                stats["blocked"] = len(spam_ids)
            rest = [m for m in new if m["msgid"] not in spam_ids]
            mute_ids = [m["msgid"] for m in rest if m["thread_id"] in muted]
            if mute_ids:
                mail_inbox.label_by_msgid(mute_ids, remove=["INBOX"])
                stats["muted"] = len(mute_ids)
            min_uid = min(m["uid"] for m in new)
            for f in mail_store.list_filters(db):
                if not f["enabled"]:
                    continue
                try:
                    hit = set(mail_inbox.search_msgids("INBOX", f["query"], uid_from=min_uid))
                except Exception as exc:
                    logger.warning("filter %s search failed: %s", f["id"], exc)
                    continue
                ids = [m["msgid"] for m in rest if m["msgid"] in hit]
                if ids:
                    apply_filter_actions(ids, f["actions"])
                    stats["filtered"] += len(ids)
            settings = mail_store.get_settings(db)
            v = settings.get("vacation") or {}
            if _vacation_active(v):
                for m in rest:
                    if m["msgid"] in mute_ids:
                        continue
                    try:
                        _vacation_reply(db, v, m)
                        stats["vacation"] += 1
                    except Exception as exc:
                        logger.warning("vacation reply failed: %s", exc)
        # never_spam filters rescue matching mail from Spam
        for f in mail_store.list_filters(db):
            if f["enabled"] and f["actions"].get("never_spam"):
                spam = mail_inbox._run(lambda c: mail_inbox._folder_of(c, "spam"))
                ids = mail_inbox.search_msgids(spam, f"{f['query']} newer_than:2d") if spam else []
                if ids:
                    mail_inbox.act(spam, None, "notspam", msgids=ids)
        mail_store.set_state(db, "auto_inbox", {"validity": res["validity"], "last_uid": res["last_uid"]})
    finally:
        db.close()
    return stats


async def _loop() -> None:
    last_slow = 0.0
    while True:
        await asyncio.sleep(5)
        if not mail_inbox.configured():
            await asyncio.sleep(25)
            continue
        try:
            def tick():
                with _single_runner("fol_mail_automation") as mine:
                    if not mine:
                        return None
                    sent = send_due()
                    slow = None
                    nonlocal_last = time.time()
                    if nonlocal_last - last_slow >= _SLOW_EVERY:
                        slow = slow_pass()
                    return sent, slow

            out = await asyncio.to_thread(tick)
            if out and out[1] is not None:
                last_slow = time.time()
                if any(out[1].values()):
                    logger.info("mail automation: %s", out[1])
        except mail_inbox.MailNotConfigured:
            await asyncio.sleep(60)
        except Exception:
            logger.exception("mail automation pass failed")


def start() -> None:
    global _TASK
    if _TASK and not _TASK.done():
        return
    _TASK = asyncio.create_task(_loop())


if __name__ == "__main__":
    assert _vacation_active({"enabled": True})
    assert not _vacation_active({"enabled": True, "end": "2000-01-01"})
    assert not _vacation_active({"enabled": True, "start": "2999-01-01"})
    assert not _vacation_active({"enabled": False})
    print("mail_automation self-check OK")
