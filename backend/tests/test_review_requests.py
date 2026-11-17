"""
tests/test_review_requests.py
─────────────────────────────
Local checks on the post-delivery review request sender. In-memory SQLite runs
the module's real SQL; Meta is faked.

  1. Two workers, one queued row → exactly one send.
  2. One reminder, ever — and none once reviewed_at is set.
  3. STOP to a review message records an opt-out; STOP elsewhere does not.
  4. Orders before activation, send_whatsapp=0, REJECTED, opted-out → skipped.

Run: backend$ venv/bin/python tests/test_review_requests.py
"""

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from services import review_requests as rr  # noqa: E402

NOW = datetime(2026, 11, 25, 11, 0, 0)
rr.OPT_OUT_SQL = rr.OPT_OUT_SQL.replace("INSERT IGNORE", "INSERT OR IGNORE")  # SQLite dialect


def make_db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as c:
        c.execute(text("""CREATE TABLE review_requests (order_id TEXT PRIMARY KEY, sent_at DATETIME,
            channel TEXT DEFAULT 'email', status TEXT DEFAULT 'sent', token TEXT, phone TEXT,
            customer_name TEXT, products TEXT, review_url TEXT, scheduled_for DATETIME,
            claimed_by TEXT, claimed_at DATETIME, wa_message_id TEXT, reminder_count INT DEFAULT 0,
            last_sent_at DATETIME, reviewed_at DATETIME, error TEXT, created_at DATETIME)"""))
        c.execute(text("CREATE TABLE orders (order_id TEXT PRIMARY KEY, created_at DATETIME, "
                       "send_whatsapp INT DEFAULT 1, order_status TEXT)"))
        c.execute(text("CREATE TABLE review_opt_outs (phone TEXT PRIMARY KEY, created_at DATETIME, source TEXT)"))
        c.execute(text("CREATE TABLE chat_sessions (id INTEGER PRIMARY KEY, phone_number TEXT)"))
        c.execute(text("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY, session_id INT, sender TEXT, "
                       "message TEXT, meta TEXT)"))
    return sessionmaker(bind=engine)


def queue(Session, order_id, created=NOW - timedelta(days=3), **order):
    db = Session()
    db.execute(text("INSERT INTO orders (order_id, created_at, send_whatsapp, order_status) VALUES (:o, :c, :s, :st)"),
               {"o": order_id, "c": created, "s": order.get("send_whatsapp", 1), "st": order.get("order_status")})
    db.execute(text("""INSERT INTO review_requests (order_id, channel, status, token, phone, customer_name,
                       products, scheduled_for, created_at)
                       VALUES (:o, 'whatsapp', 'queued', :t, '9876543210', 'Ramesh Kumar', :p, :s, :s)"""),
               {"o": order_id, "t": "tok" + order_id, "s": NOW - timedelta(hours=1),
                "p": json.dumps([{"product_id": 1, "name": "Mantra MFS110 L1", "slug": "mfs110"}])})
    db.commit()
    db.close()


def wire(Session, sends):
    """Point the module at SQLite and a fake Meta."""
    rr.SessionLocal = Session
    rr.now_ist = lambda: NOW
    rr._start = lambda: datetime(2026, 11, 17)

    from services import whatsapp_templates as wt

    async def fake_list(approved_only=False):
        return [{"name": "review_request", "language": "en"}, {"name": "review_request", "language": "hi"}]

    async def fake_send(db, phone, template, values, **kw):
        await asyncio.sleep(0)  # let the other worker interleave
        sends.append((phone, template["language"], values, kw["meta_extra"]["flow"]))
        return {"wa_message_id": f"wamid.{len(sends)}"}

    wt.list_templates = fake_list
    wt.send_to_number = fake_send
    wt.BATCH_PAUSE_SECONDS = 0


def status(Session, order_id):
    db = Session()
    row = db.execute(text("SELECT * FROM review_requests WHERE order_id = :o"), {"o": order_id}).mappings().first()
    db.close()
    return dict(row)


def test_two_workers_one_send():
    Session, sends = make_db(), []
    wire(Session, sends)
    queue(Session, "A1")

    async def both():
        return await asyncio.gather(rr.run_once("w1"), rr.run_once("w2"))

    results = asyncio.run(both())
    assert len(sends) == 1, sends
    assert sum(r["sent"] for r in results) == 1, results
    row = status(Session, "A1")
    assert row["status"] == "sent" and row["wa_message_id"] == "wamid.1" and row["last_sent_at"], row
    phone, lang, values, flow = sends[0]
    assert phone == "919876543210" and lang == "en" and flow == "review_request"
    assert values["buttons"] == {"0": "tokA1"} and values["body"][1] == "Mantra MFS110 L1"


def test_single_reminder_and_none_after_review():
    Session, sends = make_db(), []
    wire(Session, sends)
    queue(Session, "R1")
    queue(Session, "R2")
    asyncio.run(rr.run_once("w1"))
    assert len(sends) == 2
    db = Session()
    db.execute(text("UPDATE review_requests SET last_sent_at = :t"), {"t": NOW - timedelta(days=5)})
    db.execute(text("UPDATE review_requests SET reviewed_at = :t WHERE order_id = 'R2'"), {"t": NOW})
    db.commit()
    db.close()

    asyncio.run(rr.run_once("w1"))
    asyncio.run(rr.run_once("w2"))
    reminders = [s for s in sends if s[3] == "review_reminder"]
    assert len(reminders) == 1, sends
    assert status(Session, "R1")["reminder_count"] == 1
    assert status(Session, "R2")["reminder_count"] == 0

    # Even 10 days later there is never a second one.
    rr.now_ist = lambda: NOW + timedelta(days=10)
    asyncio.run(rr.run_once("w1"))
    assert len([s for s in sends if s[3] == "review_reminder"]) == 1


def test_skips():
    Session, sends = make_db(), []
    wire(Session, sends)
    queue(Session, "OLD", created=datetime(2026, 11, 10))
    queue(Session, "OFF", send_whatsapp=0)
    queue(Session, "REJ", order_status="rejected")
    queue(Session, "OPT")
    db = Session()
    db.execute(text("UPDATE review_requests SET phone = '9000000001' WHERE order_id = 'OPT'"))
    db.execute(text("INSERT INTO review_opt_outs VALUES ('9000000001', :n, 'whatsapp_stop')"), {"n": NOW})
    db.execute(text("INSERT INTO review_requests (order_id, sent_at) VALUES ('EMAIL', :n)"), {"n": NOW})
    db.commit()
    db.close()
    asyncio.run(rr.run_once("w1"))
    assert sends == [], sends
    assert {o: status(Session, o)["error"] for o in ("OLD", "OFF", "REJ", "OPT")} == {
        "OLD": "before_activation", "OFF": "send_whatsapp_off", "REJ": "order_rejected", "OPT": "opted_out"}
    email = status(Session, "EMAIL")
    assert email["channel"] == "email" and email["status"] == "sent" and email["claimed_by"] is None


def test_flow_settings_drive_the_sender():
    Session, sends = make_db(), []
    wire(Session, sends)
    queue(Session, "S1")
    db = Session()
    cfg = rr.save_settings(db, {"reminder_days": "2", "send_start_hour": "12", "optout_en": "Done."})
    assert cfg["reminder_days"] == "2" and cfg["support_en"], cfg
    try:
        rr.save_settings(db, {"reminder_days": "two"})
        raise AssertionError("non-number accepted")
    except ValueError:
        pass
    assert rr.opt_out_ack(db, "STOP") == "Done." and "मैसेज" in rr.opt_out_ack(db, "मत भेजो")
    db.close()
    asyncio.run(rr.run_once("w1"))  # 11:00 < new start 12:00
    assert sends == []
    rr.now_ist = lambda: NOW.replace(hour=12)
    asyncio.run(rr.run_once("w1"))
    db = Session()
    db.execute(text("UPDATE review_requests SET last_sent_at = :t"), {"t": NOW - timedelta(days=3)})
    db.commit()
    db.close()
    asyncio.run(rr.run_once("w1"))
    assert [s[3] for s in sends] == ["review_request", "review_reminder"], sends


def test_language_fallback_and_no_template():
    Session, sends = make_db(), []
    wire(Session, sends)
    from services import whatsapp_templates as wt

    async def none_approved(approved_only=False):
        return []

    async def only_hi(approved_only=False):
        return [{"name": "review_request", "language": "hi"}]

    queue(Session, "L1")
    wt.list_templates = none_approved
    asyncio.run(rr.run_once("w1"))
    assert sends == [] and status(Session, "L1")["status"] == "queued", "must wait, not fail"
    wt.list_templates = only_hi
    asyncio.run(rr.run_once("w1"))
    assert [s[1] for s in sends] == ["hi"] and status(Session, "L1")["status"] == "sent"


def test_outside_hours_does_nothing():
    Session, sends = make_db(), []
    wire(Session, sends)
    queue(Session, "N1")
    rr.now_ist = lambda: NOW.replace(hour=19, minute=5)
    asyncio.run(rr.run_once("w1"))
    assert sends == [] and status(Session, "N1")["status"] == "queued"


def test_opt_out():
    Session = make_db()
    db = Session()
    db.execute(text("INSERT INTO chat_messages (session_id, sender, message, meta) VALUES "
                    "(1, 'system', '[template:review_request]', :m), (2, 'system', 'tracking', :d)"),
               {"m": json.dumps({"flow": "review_request"}), "d": json.dumps({"flow": "dispatch_tracking"})})
    db.commit()
    assert not rr.handle_opt_out(db, 1, "919876543210", "stop working ho gaya")
    assert not rr.handle_opt_out(db, 2, "919876543211", "STOP"), "STOP not after a review message"
    for msg in ("STOP", "band karo", "मत भेजो", "Stop."):
        assert rr.handle_opt_out(db, 1, "919876543210", msg), msg  # repeat is a no-op, not an error
    rows = db.execute(text("SELECT phone, source FROM review_opt_outs")).all()
    assert rows == [("9876543210", "whatsapp_stop")], rows
    db.close()


def test_pure_helpers():
    assert rr.product_label('[{"name":"A"},{"name":"B"},{"name":"C"}]') == "A and 2 more"
    assert rr.product_label("[]") == "order"
    s = rr.scrub("bad token tokX for 919876543210 and 9876543210", {"token": "tokX", "phone": "9876543210"})
    assert "tokX" not in s and "9876543210" not in s, s
    assert rr.in_send_hours(NOW.replace(hour=10)) and not rr.in_send_hours(NOW.replace(hour=19))
    from services import whatsapp_templates as wt
    for spec in rr.TEMPLATE_SPECS:
        comps = wt.build_create_components(spec)
        assert comps[-1]["buttons"][0]["url"] == "https://mtm-store.com/review/{{1}}"
        assert len(spec["footer"]) <= 60
    from services import dispatch_slip_service as dss
    comps = wt.build_create_components({**dss.DISPATCH_TEMPLATE_SPEC, "header": {"format": "document", "handle": "h"}})
    assert comps[0]["format"] == "DOCUMENT" and comps[-1]["buttons"][0]["type"] == "PHONE_NUMBER"
    assert asyncio.run(dss._send_dispatch_template(None, "91", {}, {}, "", None)) is False, "no slip → old path"


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✅ {name}")
            except Exception as exc:
                failed += 1
                print(f"  ❌ {name}: {exc!r}")
    sys.exit(1 if failed else 0)
