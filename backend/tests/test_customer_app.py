"""
tests/test_customer_app.py
──────────────────────────
The customer chat app (routes/customer_app.py) reuses chat_sessions and
chat_messages. The properties whose failure is expensive:

  1. AN APP THREAD NEVER REACHES META. Its phone_number is 'md:…'/'st:…'; the
     shared WhatsApp _post must short-circuit, or a staff reply would be sent to
     a garbage number (or worse).
  2. THE MD THREAD IS PRIVATE. Staff (and demo accounts) get 403 and never see
     it in the inbox list; the super admin does.
  3. LOGIN: OTP expiry/attempts/rate limit, token stored hashed, never expires.
  4. Linking: a buyer in BOTH customer and offline_customer gets both ids.

Part 1 runs anywhere. The rest needs a scratch MySQL with the prod schema
(SHOW CREATE TABLE for customer, offline_customer, chat_sessions,
chat_messages, notification_subscriptions) and is skipped without one:

  CUSTOMER_APP_TEST_DB="mysql+pymysql://fol:folpass@127.0.0.1:3307/n_mtm_store_db"
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TEST_DB = os.getenv("CUSTOMER_APP_TEST_DB", "")
if TEST_DB:
    # database.py builds its engine from these at import; point it at scratch.
    from urllib.parse import urlparse

    _u = urlparse(TEST_DB)
    os.environ.update({
        "DB_HOST": _u.hostname, "DB_PORT": str(_u.port or 3306), "DB_USER": _u.username,
        "DB_PASSWORD": _u.password or "", "DB_NAME": _u.path.lstrip("/"),
    })
    os.environ["WHATSAPP_ACCESS_TOKEN"] = ""
    os.environ["APP_OTP_ECHO"] = "1"

from services import customer_app as svc  # noqa: E402
from services import whatsapp_service  # noqa: E402
from services import chat_service as _cs  # noqa: E402

_REAL_PIPELINE = _cs.handle_inbound_message  # the fixture stubs the module attribute


# ── 1. pure ──────────────────────────────────────────────────────────────────

def test_normalize_mobile():
    assert svc.normalize_mobile("+91 98111 11111") == "9811111111"
    assert svc.normalize_mobile("09811111111") == "9811111111"
    assert svc.normalize_mobile("919811111111") == "9811111111"
    assert svc.normalize_mobile("12345") == ""
    assert svc.normalize_mobile("5811111111") == ""  # not a mobile series


def test_app_thread_never_calls_meta(monkeypatch):
    class Boom:
        def __init__(self, *a, **k):
            raise AssertionError("Meta must not be called for an app thread")

    monkeypatch.setattr(whatsapp_service.httpx, "AsyncClient", Boom)
    for phone in ("md:9811111111", "st:9811111111"):
        resp = asyncio.run(whatsapp_service._post({"to": phone, "type": "text"}))
        assert resp["messages"][0]["id"].startswith("app.")


def test_kind_of_phone():
    assert svc.kind_of_phone("md:9811111111") == "md"
    assert svc.kind_of_phone("st:9811111111") == "staff"
    assert svc.kind_of_phone("919811111111") is None


# ── 2-4. against a scratch MySQL ─────────────────────────────────────────────

needs_db = pytest.mark.skipif(not TEST_DB, reason="CUSTOMER_APP_TEST_DB not set")
MOBILE = "9811111111"


@pytest.fixture(scope="module")
def client():
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from sqlalchemy import text

    from auth import clerk_auth
    from database import SessionLocal
    from routes.chat import router as chat_router
    from routes.customer_app import admin_router, router

    db = SessionLocal()
    for t in ("chat_messages", "chat_sessions", "app_devices", "app_otps", "app_settings"):
        try:
            db.execute(text(f"DELETE FROM {t}"))
        except Exception:
            db.rollback()
    db.execute(text("DELETE FROM customer"))
    db.execute(text("DELETE FROM offline_customer"))
    db.execute(text("INSERT INTO customer (name, mobile) VALUES ('Online Buyer', :m)"), {"m": MOBILE})
    db.execute(text("INSERT INTO offline_customer (name, mobile) VALUES ('Offline Buyer', :m)"), {"m": MOBILE})
    db.commit()
    db.close()

    def fake_user(request: Request):
        role = request.headers.get("x-test-role", "staff")
        return {"sub": f"user_{role}", "fol_name": role.title(), "fol_is_super_admin": role in ("sa", "demo"),
                "fol_is_demo": role == "demo", "fol_access": ["chat"], "fol_features": []}

    # Never reach the live LLM from tests: the Staff thread's bot runner gets
    # no-op pipelines unless a test patches in a recorder.
    from services import chat_service

    async def _quiet(**_kw):
        return ""

    chat_service.handle_inbound_message = _quiet
    chat_service.handle_inbound_media = _quiet

    app = FastAPI()
    app.include_router(router)
    app.include_router(admin_router)
    app.include_router(chat_router)
    app.dependency_overrides[clerk_auth.get_current_user] = fake_user
    return TestClient(app)


def _login(client):
    from sqlalchemy import text
    from database import SessionLocal

    db = SessionLocal()  # each login starts under the 3-codes-per-15-min limit
    db.execute(text("DELETE FROM app_otps WHERE mobile = :m"), {"m": MOBILE})
    db.commit()
    db.close()
    r = client.post("/app/otp/send", json={"mobile": "+91 " + MOBILE})
    assert r.status_code == 200, r.text
    code = r.json()["dev_code"]
    assert client.post("/app/otp/verify", json={"mobile": MOBILE, "code": "000000" if code != "000000" else "111111"}).status_code == 400
    r = client.post("/app/otp/verify", json={"mobile": MOBILE, "code": code})
    assert r.status_code == 200, r.text
    # A used code is gone.
    assert client.post("/app/otp/verify", json={"mobile": MOBILE, "code": code}).status_code == 400
    return {"Authorization": f"Bearer {r.json()['token']}"}


@needs_db
def test_login_threads_and_linking(client):
    from sqlalchemy import text
    from database import SessionLocal

    h = _login(client)
    assert client.get("/app/me").status_code == 401
    threads = client.get("/app/threads", headers=h).json()
    assert [t["kind"] for t in threads] == ["md", "staff"]

    db = SessionLocal()
    rows = db.execute(text(
        "SELECT phone_number, channel, customer_id, offline_customer_id, is_human, wa_contact_name "
        "FROM chat_sessions ORDER BY phone_number")).mappings().all()
    token_hashes = [r[0] for r in db.execute(text("SELECT token_hash FROM app_devices")).all()]
    db.close()
    assert [r["phone_number"] for r in rows] == [f"md:{MOBILE}", f"st:{MOBILE}"]
    assert {r["channel"] for r in rows} == {"app_md", "app_staff"}
    assert all(r["customer_id"] and r["offline_customer_id"] for r in rows)  # both tables
    # MD is the super admin's own line (never the bot); Staff starts AI-first.
    assert {r["phone_number"]: r["is_human"] for r in rows} == {f"md:{MOBILE}": 1, f"st:{MOBILE}": 0}
    assert h["Authorization"][7:] not in token_hashes  # stored hashed only


@needs_db
def test_otp_rate_limit_and_attempts(client):
    from sqlalchemy import text
    from database import SessionLocal

    db = SessionLocal()
    db.execute(text("DELETE FROM app_otps"))
    db.commit()
    db.close()
    m = "9822222222"
    codes = [client.post("/app/otp/send", json={"mobile": m}) for _ in range(4)]
    assert [c.status_code for c in codes] == [200, 200, 200, 429]
    for _ in range(svc.OTP_MAX_ATTEMPTS):
        client.post("/app/otp/verify", json={"mobile": m, "code": "abcdef"})
    right = codes[2].json()["dev_code"]
    assert client.post("/app/otp/verify", json={"mobile": m, "code": right}).status_code == 429


@needs_db
def test_messages_md_privacy_and_ticks(client):
    h = _login(client)
    staff, sa, demo = {"x-test-role": "staff"}, {"x-test-role": "sa"}, {"x-test-role": "demo"}

    # Customer writes to both threads; a retried client_id is one message.
    m1 = client.post("/app/threads/staff/messages", headers=h, data={"text": "price of model X?", "client_id": "c1"}).json()
    again = client.post("/app/threads/staff/messages", headers=h, data={"text": "price of model X?", "client_id": "c1"}).json()
    assert again["id"] == m1["id"]
    client.post("/app/threads/md/messages", headers=h, data={"text": "private to MD", "client_id": "c2"})
    client.post("/app/threads/staff/messages", headers=h,
                files={"file": ("p.png", b"\x89PNG fake", "image/png")}, data={"client_id": "c3"})

    # Inbox: staff see only the Staff thread; super admin sees both; demo sees no MD.
    def phones(hdr):
        return {c["phone_number"] for c in client.get("/chat/conversations", headers=hdr).json()}
    assert phones(staff) == {f"st:{MOBILE}"}
    assert phones(demo) == {f"st:{MOBILE}"}
    assert phones(sa) == {f"st:{MOBILE}", f"md:{MOBILE}"}

    th = {t["kind"]: t["session_id"] for t in client.get("/app/threads", headers=h).json()}
    assert client.get(f"/chat/messages/{th['md']}", headers=staff).status_code == 403
    assert client.post("/chat/send", headers=staff, json={"session_id": th["md"], "message": "x"}).status_code == 403
    assert client.post(f"/app-admin/typing/{th['md']}", headers=staff).status_code == 403

    # Staff opens the thread -> customer's message shows read (blue ticks).
    client.get(f"/chat/messages/{th['staff']}", headers=staff)
    mine = client.get("/app/threads/staff/messages", headers=h).json()
    assert {m["status"] for m in mine if m["from"] == "me"} == {"read"}
    assert [m["type"] for m in mine] == ["text", "image"]

    # Staff replies through the normal inbox send (WA short-circuits); the app sees it with the name.
    r = client.post("/chat/send", headers=staff, json={"session_id": th["staff"], "message": "₹1,200"})
    assert r.status_code == 200, r.text
    last = client.get("/app/threads/staff/messages", headers=h).json()[-1]
    assert last["from"] == "them" and last["text"] == "₹1,200" and last["agent"] == "Staff"

    # Reply / react / edit / delete on the customer side.
    rep = client.post("/app/threads/staff/messages", headers=h,
                      data={"text": "ok", "reply_to": str(last["id"]), "client_id": "c4"}).json()
    assert rep["reply_to"]["id"] == last["id"]
    assert client.post(f"/app/messages/{last['id']}/react", headers=h, json={"emoji": "👍"}).json()["reactions"] == {"customer": "👍"}
    assert client.patch(f"/app/messages/{rep['id']}", headers=h, json={"text": "ok thanks"}).status_code == 200
    assert client.patch(f"/app/messages/{last['id']}", headers=h, json={"text": "hack"}).status_code == 404  # not mine
    assert client.delete(f"/app/messages/{rep['id']}", headers=h).status_code == 200
    final = {m["id"]: m for m in client.get("/app/threads/staff/messages", headers=h).json()}
    assert final[rep["id"]]["deleted"] and final[last["id"]]["reactions"] == {"customer": "👍"}


@needs_db
def test_sync_returns_on_change_and_logout_revokes(client):
    h = _login(client)
    fp = client.get("/app/sync", headers=h, params={"fp": "x"}).json()["fp"]
    client.post("/app/threads/staff/typing", headers=h)
    nxt = client.get("/app/sync", headers=h, params={"fp": fp}).json()
    assert nxt["changed"] and nxt["fp"] != fp
    assert client.post("/app/logout", headers=h).status_code == 200
    assert client.get("/app/me", headers=h).status_code == 401


@needs_db
def test_staff_thread_runs_the_bot_md_does_not(client, monkeypatch):
    """Staff is AI-first: a customer message there goes through the same bot
    pipeline as WhatsApp, keyed on the app thread ('st:<mobile>'), with the
    already-saved message not saved twice. MD never reaches the bot, and a
    staff takeover (is_human) stops it."""
    import routes.customer_app as capp
    from services import chat_service

    calls = []

    async def fake_pipeline(**kw):
        calls.append(kw)
        return ""

    monkeypatch.setattr(chat_service, "handle_inbound_message", fake_pipeline)
    h = _login(client)
    client.post("/app/threads/md/messages", headers=h, data={"text": "for the MD", "client_id": "ai-md"})
    assert calls == []
    client.post("/app/threads/staff/messages", headers=h, data={"text": "price of 5kVA?", "client_id": "ai-st"})
    assert len(calls) == 1
    assert calls[0]["phone"] == f"st:{MOBILE}" and calls[0]["already_saved"] is True
    assert calls[0]["text_body"] == "price of 5kVA?" and calls[0]["wa_message_id"] == "ai-st"

    # Staff takes over -> the bot stays quiet.
    sid = {t["kind"]: t["session_id"] for t in client.get("/app/threads", headers=h).json()}["staff"]
    from sqlalchemy import text
    from database import SessionLocal
    db = SessionLocal()
    db.execute(text("UPDATE chat_sessions SET is_human = 1 WHERE id = :s"), {"s": sid})
    db.commit()
    db.close()
    client.post("/app/threads/staff/messages", headers=h, data={"text": "hello?", "client_id": "ai-st2"})
    assert len(calls) == 1
    assert capp  # imported for the monkeypatch target's module load


@needs_db
def test_pipeline_uses_app_thread_and_does_not_resave(client):
    """The real pipeline, stopped at its human-mode gate (before any LLM call):
    it must resolve the APP session from 'st:<mobile>' — not normalise it into
    the customer's WhatsApp chat — and not store the message a second time."""
    import asyncio
    from sqlalchemy import text
    from database import SessionLocal
    handle_inbound_message = _REAL_PIPELINE

    h = _login(client)
    msg = client.post("/app/threads/staff/messages", headers=h, data={"text": "once only", "client_id": "pipe-1"}).json()
    db = SessionLocal()
    sid = db.execute(text("SELECT id FROM chat_sessions WHERE phone_number = :p"), {"p": f"st:{MOBILE}"}).scalar()
    db.execute(text("UPDATE chat_sessions SET is_human = 1 WHERE id = :s"), {"s": sid})
    db.commit()
    before = db.execute(text("SELECT COUNT(*) FROM chat_sessions")).scalar()
    asyncio.run(handle_inbound_message(db=db, phone=f"st:{MOBILE}", text_body="once only",
                                       wa_message_id="pipe-1", already_saved=True))
    after = db.execute(text("SELECT COUNT(*) FROM chat_sessions")).scalar()
    copies = db.execute(text("SELECT COUNT(*) FROM chat_messages WHERE session_id = :s AND message = 'once only'"),
                        {"s": sid}).scalar()
    db.close()
    assert after == before  # no WhatsApp session created for 9198...
    assert copies == 1 and msg["text"] == "once only"


def test_serialize_reads_bot_image_keys():
    row = {"id": 1, "wa_message_id": None, "sender": "ai", "message": "UPI QR", "status": "sent",
           "timestamp": None, "meta": '{"flow": "payment_qr", "qr_url": "https://x/qr.png"}'}
    m = svc.serialize(row)
    assert m["type"] == "image" and m["media_url"] == "https://x/qr.png"


@needs_db
def test_staff_photo_goes_to_the_photo_pipeline(client, monkeypatch):
    from services import chat_service

    calls = []

    async def rec(**kw):
        calls.append(kw)
        return ""

    monkeypatch.setattr(chat_service, "handle_inbound_media", rec)
    h = _login(client)
    from sqlalchemy import text
    from database import SessionLocal
    db = SessionLocal()  # an earlier test took the chat over; hand it back to the AI
    db.execute(text("UPDATE chat_sessions SET is_human = 0 WHERE phone_number = :p"), {"p": f"st:{MOBILE}"})
    db.commit()
    db.close()
    msg = client.post("/app/threads/staff/messages", headers=h, data={"text": "this one", "client_id": "ph-1"},
                      files={"file": ("p.jpg", b"\xff\xd8 fake", "image/jpeg")}).json()
    assert len(calls) == 1
    c = calls[0]
    assert c["phone"] == f"st:{MOBILE}" and c["saved_message_id"] == msg["id"]
    assert c["caption"] == "this one" and os.path.exists(c["local_path"])
