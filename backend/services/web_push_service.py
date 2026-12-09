import hashlib
import json
import logging
import os
import threading
from datetime import datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from database import SessionLocal

try:
    from pywebpush import WebPushException, webpush
except Exception:  # pragma: no cover - optional dependency until installed on server
    WebPushException = None
    webpush = None

logger = logging.getLogger(__name__)


def _public_key() -> str:
    return os.getenv("WEB_PUSH_PUBLIC_KEY", "").strip()


def _private_key() -> str:
    return os.getenv("WEB_PUSH_PRIVATE_KEY", "").strip()


def _subject() -> str:
    return os.getenv("WEB_PUSH_SUBJECT", "mailto:admin@mtmdash.com").strip()


def is_web_push_configured() -> bool:
    return bool(_public_key() and _private_key() and webpush)


def public_key_payload() -> dict:
    return {
        "enabled": bool(_public_key() and _private_key()),
        "server_ready": is_web_push_configured(),
        "public_key": _public_key(),
        "dependency_ready": bool(webpush),
    }


def _endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def save_subscription(
    db: Session,
    *,
    user_id: str,
    endpoint: str,
    p256dh: str,
    auth: str,
    platform: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> dict:
    now = datetime.now()
    endpoint_digest = _endpoint_hash(endpoint)

    db.execute(
        text(
            """
            INSERT INTO notification_subscriptions
                (user_id, endpoint_hash, endpoint, p256dh, auth, platform, user_agent,
                 enabled, last_error, created_at, updated_at)
            VALUES
                (:user_id, :endpoint_hash, :endpoint, :p256dh, :auth, :platform,
                 :user_agent, 1, NULL, :now, :now)
            ON DUPLICATE KEY UPDATE
                user_id = VALUES(user_id),
                endpoint = VALUES(endpoint),
                p256dh = VALUES(p256dh),
                auth = VALUES(auth),
                platform = VALUES(platform),
                user_agent = VALUES(user_agent),
                enabled = 1,
                last_error = NULL,
                updated_at = VALUES(updated_at)
            """
        ),
        {
            "user_id": user_id,
            "endpoint_hash": endpoint_digest,
            "endpoint": endpoint,
            "p256dh": p256dh,
            "auth": auth,
            "platform": platform,
            "user_agent": user_agent,
            "now": now,
        },
    )
    db.commit()
    return {"success": True, "endpoint_hash": endpoint_digest}


def disable_subscription(db: Session, endpoint: str, error: str = "") -> None:
    db.execute(
        text(
            """
            UPDATE notification_subscriptions
            SET enabled = 0, last_error = :error, updated_at = :now
            WHERE endpoint_hash = :endpoint_hash
            """
        ),
        {
            "endpoint_hash": _endpoint_hash(endpoint),
            "error": error[:1000],
            "now": datetime.now(),
        },
    )
    db.commit()


def _active_subscriptions(db: Session, super_admin_only: bool = False) -> list[dict]:
    """Every STAFF device. Customer-app devices ('app:<mobile>') share the table
    but must never receive staff traffic, so they are excluded here, the one
    place every staff fan-out reads from."""
    rows = db.execute(
        text(
            """
            SELECT id, user_id, endpoint, p256dh, auth
            FROM notification_subscriptions
            WHERE enabled = 1 AND (user_id IS NULL OR user_id NOT LIKE 'app:%')
            ORDER BY updated_at DESC
            LIMIT 250
            """
        )
    ).mappings().all()
    subs = [dict(row) for row in rows]
    if super_admin_only:
        # The MD thread is private to super admins — its pushes too.
        from services.access_control import access_from_metadata, fetch_clerk_metadata

        def _is_sa(uid: str) -> bool:
            try:
                return bool(access_from_metadata(fetch_clerk_metadata(uid), default_allowed=False)["is_super_admin"])
            except Exception:
                return False

        verdict: dict = {}
        subs = [s for s in subs if verdict.setdefault(s["user_id"], _is_sa(s["user_id"]))]
    return subs


def send_app_customer_push(mobile: str, payload: dict) -> int:
    """Push to a customer-app user's own devices. Blocking; returns sent count."""
    if not is_web_push_configured():
        return 0
    db = SessionLocal()
    try:
        return sum(
            1 for sub in _subscriptions_for_user(db, f"app:{mobile}")
            if _send_to_subscription(db, sub, payload).get("ok")
        )
    except Exception:
        logger.exception("send_app_customer_push failed")
        return 0
    finally:
        db.close()


def _subscriptions_for_user(db: Session, user_id: str) -> list[dict]:
    rows = db.execute(
        text(
            """
            SELECT id, endpoint, p256dh, auth
            FROM notification_subscriptions
            WHERE enabled = 1 AND user_id = :user_id
            ORDER BY updated_at DESC
            LIMIT 25
            """
        ),
        {"user_id": user_id},
    ).mappings().all()
    return [dict(row) for row in rows]


def _subscription_error_rows(db: Session, subscription_ids: list[int]) -> list[dict]:
    if not subscription_ids:
        return []
    rows = db.execute(
        text(
            """
            SELECT id, enabled, last_error, updated_at, LEFT(endpoint, 80) AS endpoint_preview
            FROM notification_subscriptions
            WHERE id IN :ids
            ORDER BY updated_at DESC
            """
        ).bindparams(ids=tuple(subscription_ids)),
    ).mappings().all()
    return [dict(row) for row in rows]


# A subscription created under a different VAPID key can never be pushed to
# again: the push service rejects it on every single attempt, forever — 400
# VapidPkHashMismatch from Mozilla autopush, 403 "credentials … do not
# correspond" from FCM. Retiring it is the only exit, and it costs nothing: the
# browser re-subscribes under the current key on its next visit, because
# pushNotifications.js compares applicationServerKey and rotates itself.
#
# Matched on the response text, not the bare status, so an ordinary 400/403 (a
# malformed payload, a temporary refusal) still just records last_error and is
# retried. Only these two verdicts are permanent.
_DEAD_KEY_MARKERS = ("vapidpkhashmismatch", "do not correspond")


def _is_permanently_dead(status_code, error_text: str) -> bool:
    if status_code in (404, 410):          # endpoint gone — the pre-existing case
        return True
    if status_code in (400, 401, 403):
        blob = (error_text or "").lower()
        return any(marker in blob for marker in _DEAD_KEY_MARKERS)
    return False


def _send_to_subscription(db: Session, subscription: dict, payload: dict) -> dict:
    if not is_web_push_configured():
        return {"ok": False, "error": "web_push_not_configured"}

    info = {
        "endpoint": subscription["endpoint"],
        "keys": {
            "p256dh": subscription["p256dh"],
            "auth": subscription["auth"],
        },
    }

    try:
        webpush(
            subscription_info=info,
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=_private_key(),
            vapid_claims={"sub": _subject()},
            timeout=10,
        )
        logger.info("Web push sent subscription_id=%s type=%s", subscription.get("id"), payload.get("type"))
        return {"ok": True}
    except Exception as exc:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        response_text = getattr(getattr(exc, "response", None), "text", "") or ""
        error_text = f"{exc}"
        if response_text and response_text not in error_text:
            error_text = f"{error_text} | response={response_text}"
        logger.warning("Web push failed status=%s error=%s", status_code, error_text)
        if _is_permanently_dead(status_code, error_text):
            disable_subscription(db, subscription["endpoint"], error_text)
        else:
            db.execute(
                text(
                    """
                    UPDATE notification_subscriptions
                    SET last_error = :error, updated_at = :now
                    WHERE id = :id
                    """
                ),
                {"id": subscription["id"], "error": error_text[:1000], "now": datetime.now()},
            )
            db.commit()
        return {"ok": False, "status_code": status_code, "error": error_text[:1000]}


def send_chat_push_notification(session_id: int, message_id: int, message: str) -> dict:
    db = SessionLocal()
    try:
        if not is_web_push_configured():
            return {"success": False, "sent": 0, "error": "web_push_not_configured"}

        session = db.execute(
            text(
                """
                SELECT id, phone_number, wa_contact_name
                FROM chat_sessions
                WHERE id = :sid
                LIMIT 1
                """
            ),
            {"sid": session_id},
        ).mappings().first()
        if not session:
            return {"success": False, "sent": 0, "error": "session_not_found"}

        title_name = session.get("wa_contact_name") or session.get("phone_number") or "Customer"
        phone = str(session.get("phone_number") or "")
        is_md = phone.startswith("md:")
        if phone.startswith(("md:", "st:")):
            title_name = f"{'MD' if is_md else 'App'} · {title_name}"
        payload = {
            "type": "chat_message",
            "title": f"New message from {title_name}",
            "body": message or "New WhatsApp message",
            "session_id": session_id,
            "message_id": message_id,
            "tag": f"chat-{session_id}",
            "url": f"/?chat_session={session_id}",
        }

        sent = 0
        subscriptions = _active_subscriptions(db, super_admin_only=is_md)
        logger.info(
            "Sending chat web push session_id=%s message_id=%s subscriptions=%s",
            session_id,
            message_id,
            len(subscriptions),
        )
        for subscription in subscriptions:
            result = _send_to_subscription(db, subscription, payload)
            if result.get("ok"):
                sent += 1
        return {"success": True, "sent": sent}
    except Exception as exc:
        logger.exception("send_chat_push_notification failed")
        return {"success": False, "sent": 0, "error": str(exc)}
    finally:
        db.close()


def send_push_to_all(payload: dict) -> dict:
    """Push one payload to every enabled subscription — every staff device.
    Blocking (pywebpush); callers on the event loop run it in an executor."""
    db = SessionLocal()
    try:
        if not is_web_push_configured():
            return {"success": False, "sent": 0, "error": "web_push_not_configured"}
        sent = 0
        subscriptions = _active_subscriptions(db)
        for subscription in subscriptions:
            if _send_to_subscription(db, subscription, payload).get("ok"):
                sent += 1
        return {"success": True, "sent": sent, "subscriptions": len(subscriptions)}
    except Exception as exc:
        logger.exception("send_push_to_all failed")
        return {"success": False, "sent": 0, "error": str(exc)}
    finally:
        db.close()


def queue_chat_push_notification(session_id: int, message_id: int, message: str) -> None:
    if not is_web_push_configured():
        logger.warning(
            "Web push skipped: configured=%s public_key=%s private_key=%s dependency=%s",
            is_web_push_configured(),
            bool(_public_key()),
            bool(_private_key()),
            bool(webpush),
        )
        return

    thread = threading.Thread(
        target=send_chat_push_notification,
        args=(session_id, message_id, message),
        daemon=True,
    )
    thread.start()


def send_test_push_notification(user_id: str) -> dict:
    db = SessionLocal()
    try:
        if not is_web_push_configured():
            return {"success": False, "sent": 0, "error": "web_push_not_configured"}

        subscriptions = _subscriptions_for_user(db, user_id)
        payload = {
            "type": "test",
            "title": "mTm DaSh CRM notification test",
            "body": "Chrome/Web Push is working on this device.",
            "tag": "fol-test-notification",
            "url": "/",
        }
        sent = 0
        results = []
        for subscription in subscriptions:
            result = _send_to_subscription(db, subscription, payload)
            results.append({"id": subscription["id"], **result})
            if result.get("ok"):
                sent += 1
        errors = _subscription_error_rows(db, [row["id"] for row in subscriptions])

        return {
            "success": sent > 0,
            "sent": sent,
            "subscriptions": len(subscriptions),
            "error": None if sent > 0 else "no_active_subscription_sent",
            "results": results,
            "subscription_errors": errors,
        }
    except Exception as exc:
        logger.exception("send_test_push_notification failed")
        return {"success": False, "sent": 0, "error": str(exc)}
    finally:
        db.close()
