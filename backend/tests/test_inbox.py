"""
tests/test_inbox.py
───────────────────
Local checks (no Meta, no Gmail, no MySQL) on the two properties of the
super-admin Inbox whose failure is expensive:

  1. THE COEXISTENCE NUMBER NEVER REACHES THE BOT. The official number shares
     the bot's webhook; if one of its messages slipped through, Aria would
     auto-reply to a real customer on the owner's own number.
  2. ONLY REAL SUPER ADMINS GET IN. A demo account carries the super-admin flag
     but must never read the store's mail; manager/admin are refused too.
"""
import os
import sys

os.environ.setdefault("WHATSAPP_PHONE_ID", "1024802667392817")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import routes.webhook as webhook  # noqa: E402
from auth import clerk_auth  # noqa: E402
from routes.inbox import router as inbox_router  # noqa: E402
from services import access_control, wa_inbox  # noqa: E402


def _payload(pid, field="messages"):
    return {"entry": [{"changes": [{"field": field, "value": {
        "metadata": {"phone_number_id": pid, "display_phone_number": "919311886444"},
        "contacts": [{"wa_id": "919800000001", "profile": {"name": "Ravi"}}],
        "messages": [{"id": "wamid.X", "from": "919800000001", "timestamp": "1700000000",
                      "type": "text", "text": {"body": "hi"}}]}}]}]}


def _webhook_client(monkeypatch):
    calls = {"bot": 0, "inbox": 0}

    async def bot(*_a, **_k):
        calls["bot"] += 1

    monkeypatch.setattr(webhook, "_process_inbound", bot)
    monkeypatch.setattr(webhook, "mark_message_read", bot)
    monkeypatch.setattr(wa_inbox, "ingest", lambda body: calls.__setitem__("inbox", calls["inbox"] + 1))
    app = FastAPI()
    app.include_router(webhook.router)
    return TestClient(app), calls


def test_coexistence_number_never_reaches_bot(monkeypatch):
    client, calls = _webhook_client(monkeypatch)
    assert client.post("/webhook/whatsapp", json=_payload("999000111")).status_code == 200
    assert calls == {"bot": 0, "inbox": 1}
    for field in ("smb_message_echoes", "history", "smb_app_state_sync"):
        client.post("/webhook/whatsapp", json=_payload("999000111", field))
    assert calls["bot"] == 0 and calls["inbox"] == 4


def test_bot_number_still_reaches_bot(monkeypatch):
    client, calls = _webhook_client(monkeypatch)
    client.post("/webhook/whatsapp", json=_payload(os.environ["WHATSAPP_PHONE_ID"]))
    assert calls["inbox"] == 0 and calls["bot"] >= 1


def _inbox_client(meta):
    app = FastAPI()
    app.include_router(inbox_router)
    access = access_control.access_from_metadata(meta)

    def fake_user():
        return {"sub": "u1", "fol_access": access["allowed_pages"], "fol_features": access["features"],
                "fol_is_super_admin": access["is_super_admin"], "fol_is_demo": access["is_demo"]}

    app.dependency_overrides[clerk_auth.get_current_user] = fake_user
    return TestClient(app), access


def test_only_real_super_admins(monkeypatch):
    monkeypatch.delenv("MAIL_INBOX_USER", raising=False)
    client, access = _inbox_client({"role": "super_admin"})
    assert "inbox" in access["allowed_pages"]
    r = client.get("/inbox/mail/status")
    assert r.status_code == 200 and r.json()["configured"] is False
    assert client.get("/inbox/mail/folders").status_code == 503  # setup card, not a crash

    for meta in ({"role": "demo"}, {"role": "manager"}, {"role": "admin"},
                 {"role": "admin", "features": ["inbox"]}):
        client, access = _inbox_client(meta)
        assert "inbox" not in access["allowed_pages"], meta
        assert client.get("/inbox/mail/status").status_code == 403, meta
        assert client.get("/inbox/wa/chats").status_code == 403, meta
