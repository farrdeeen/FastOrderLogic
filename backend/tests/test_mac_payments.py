"""
tests/test_mac_payments.py
──────────────────────────
Mac Payment Approvals against a REAL MySQL — the guarantees are row locks and
UNIQUE indexes, which SQLite cannot exercise. Uses a throwaway database:

  MAC_TEST_DB_URL=mysql+pymysql://root@127.0.0.1:3399/mactest python tests/test_mac_payments.py

Every table in that database is dropped and recreated. WhatsApp delivery is
mocked; nothing leaves the machine.
"""

import asyncio
import os
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DB_HOST", "127.0.0.1")
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

URL = os.environ.get("MAC_TEST_DB_URL")
if not URL:
    print("SKIPPED: set MAC_TEST_DB_URL to a throwaway MySQL database")
    sys.exit(0)

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import services.mac_payment_service as mps
import services.payment_receipt_service as prs

engine = create_engine(URL, pool_size=10)
Session = sessionmaker(bind=engine)
FP = "f" * 64


def fp(n):
    return f"{n:064x}"


def reset():
    with engine.begin() as c:
        for t in ("mac_worker_log", "mac_payment_requests", "mac_payment_audit", "mac_payment_settings", "orders"):
            c.execute(text(f"DROP TABLE IF EXISTS {t}"))
        c.execute(text("""
            CREATE TABLE orders (order_id VARCHAR(64) PRIMARY KEY, utr_number VARCHAR(255),
              total_amount DECIMAL(10,2), amount_paid DECIMAL(10,2) NOT NULL DEFAULT 0,
              payment_status VARCHAR(20) DEFAULT 'pending', payment_type VARCHAR(20),
              order_status VARCHAR(20) DEFAULT 'PEND', paid_at DATETIME, updated_at DATETIME,
              receipt_number VARCHAR(12) UNIQUE, created_at DATETIME, send_whatsapp INT DEFAULT 1,
              channel VARCHAR(20) DEFAULT 'online')
        """))
    mps._SCHEMA_READY = False
    prs._COLUMNS_READY = False
    db = Session()
    mps.ensure_schema(db)
    db.close()


def order(oid, utr, total="2451.05"):
    with engine.begin() as c:
        c.execute(text("INSERT INTO orders (order_id, utr_number, total_amount, created_at) VALUES (:o,:u,:t,NOW())"),
                  {"o": oid, "u": utr, "t": total})


def row(oid):
    with engine.connect() as c:
        return c.execute(text("SELECT * FROM orders WHERE order_id=:o"), {"o": oid}).mappings().first()


def req(rid):
    with engine.connect() as c:
        return c.execute(text("SELECT * FROM mac_payment_requests WHERE id=:i"), {"i": rid}).mappings().first()


def turn_on():
    db = Session()
    mps.set_enabled(db, True, "super@test")
    db.close()
    time.sleep(1.1)  # DATETIME has 1s resolution: requests must postdate enabled_at


def new_request(oid, utr, total="2451.05"):
    order(oid, utr, total)
    db = Session()
    rid = mps.create_request(db, oid, utr, total)
    db.close()
    return rid


def approve(rid, utr, paise, sms_at=None, fingerprint=FP, **kw):
    db = Session()
    try:
        r = req(rid)
        return mps.approve(db, request_id=rid, version=kw.pop("version", r["version"]), utr=utr,
                           amount_paise=paise, sms_at=sms_at or datetime.now(), sms_fingerprint=fingerprint, **kw)
    finally:
        db.close()


# ── tests ───────────────────────────────────────────────────────────────────

def test_old_table_gains_sms_columns():
    """The first deploy created mac_payment_requests without the sms_* columns."""
    reset()
    with engine.begin() as c:
        for col in ("sms_at", "sms_sender", "sms_bank", "sms_account"):
            c.execute(text(f"ALTER TABLE mac_payment_requests DROP COLUMN {col}"))
    mps._SCHEMA_READY = False
    db = Session(); mps.ensure_schema(db); db.close()
    with engine.connect() as c:
        cols = {r[0] for r in c.execute(text("SHOW COLUMNS FROM mac_payment_requests"))}
    assert {"sms_at", "sms_sender", "sms_bank", "sms_account"} <= cols


def test_default_off():
    reset()
    db = Session()
    assert int(mps.get_settings(db)["enabled"]) == 0
    order("A", "432112345678")
    assert mps.create_request(db, "A", "432112345678", "2451.05") is None
    assert mps.pending_for_worker(db) == {"enabled": False, "requests": []}
    db.close()


def test_exact_amount_and_happy_path():
    reset(); turn_on()
    rid = new_request("A", "432112345678")
    assert req(rid)["amount_paise"] == 245105
    assert approve(rid, "432112345678", 245104)["reason"] == "amount_mismatch"
    assert row("A")["amount_paid"] == 0 and req(rid)["status"] == "review"

    rid = new_request("B", "432112345679")
    assert approve(rid, "432112345679", 245105, fingerprint=fp(2))["outcome"] == "approved"
    o = row("B")
    assert (float(o["amount_paid"]), o["payment_status"], o["order_status"]) == (2451.05, "paid", "APPR")
    # Lost-response retry of the same SMS: idempotent, not a second credit.
    assert approve(rid, "432112345679", 245105, fingerprint=fp(2), version=1)["outcome"] == "already_approved"
    assert float(row("B")["amount_paid"]) == 2451.05


def test_both_arrival_orders_and_stale():
    reset(); turn_on()
    # SMS arrived an hour BEFORE staff typed the UTR.
    rid = new_request("A", "111111111111")
    assert approve(rid, "111111111111", 245105, sms_at=datetime.now() - timedelta(hours=1), fingerprint=fp(1))["outcome"] == "approved"
    # SMS arrives AFTER the request.
    rid = new_request("B", "222222222222")
    assert approve(rid, "222222222222", 245105, sms_at=datetime.now(), fingerprint=fp(2))["outcome"] == "approved"
    # An alert from four days before the request is stale.
    rid = new_request("C", "333333333333")
    assert approve(rid, "333333333333", 245105, sms_at=datetime.now() - timedelta(days=4), fingerprint=fp(3))["reason"] == "stale"


def test_duplicate_utr_across_orders():
    reset(); turn_on()
    r1 = new_request("A", "432112345678")
    r2 = new_request("B", "432112345678")
    assert approve(r1, "432112345678", 245105, fingerprint=fp(1))["reason"] == "duplicate_utr"
    assert approve(r2, "432112345678", 245105, fingerprint=fp(2))["reason"] == "duplicate_utr"
    assert row("A")["amount_paid"] == 0 and row("B")["amount_paid"] == 0
    # Same SMS offered for two different requests → the UNIQUE fingerprint stops the second.
    r3 = new_request("C", "555555555555")
    assert approve(r3, "555555555555", 245105, fingerprint=fp(9))["outcome"] == "approved"
    r4 = new_request("D", "666666666666")
    assert approve(r4, "666666666666", 245105, fingerprint=fp(9))["reason"] == "duplicate_claim"
    assert row("D")["amount_paid"] == 0


def test_rechecks_and_versions():
    reset(); turn_on()
    rid = new_request("A", "432112345678")
    # Staff retyped the UTR → old request superseded, its version moved on.
    db = Session()
    db.execute(text("UPDATE orders SET utr_number='999999999999' WHERE order_id='A'")); db.commit()
    rid2 = mps.create_request(db, "A", "999999999999", "2451.05"); db.close()
    assert req(rid)["status"] == "superseded"
    assert approve(rid, "432112345678", 245105, version=1)["outcome"] == "not_pending"
    assert approve(rid2, "999999999999", 245105, version=99)["outcome"] == "version_mismatch"
    # UTR edited on the order without a new request → parked.
    rid3 = new_request("B", "777777777777")
    with engine.begin() as c:
        c.execute(text("UPDATE orders SET utr_number='777777777770' WHERE order_id='B'"))
    assert approve(rid3, "777777777777", 245105)["reason"] == "utr_changed_on_order"
    # Partial payment already recorded by the accountant → not eligible.
    rid4 = new_request("C", "888888888888")
    with engine.begin() as c:
        c.execute(text("UPDATE orders SET amount_paid=1000 WHERE order_id='C'"))
    assert approve(rid4, "888888888888", 245105)["reason"] == "already_paid"
    assert float(row("C")["amount_paid"]) == 1000


def test_offline_paid_on_trust_still_verified():
    # Offline orders are created 'paid' with no money recorded; the Mac must
    # still verify them. An online order marked paid stays out.
    assert mps.awaiting_money("paid", "offline", 0) and mps.awaiting_money("pending", "online", None)
    assert not mps.awaiting_money("paid", "online", 0) and not mps.awaiting_money("paid", "offline", 10)
    reset(); turn_on()
    rid = new_request("OFF", "432112345601")
    rid_on = new_request("ON", "432112345602")
    with engine.begin() as c:
        c.execute(text("UPDATE orders SET payment_status='paid', payment_type='upi', "
                       "channel=IF(order_id='OFF','offline','online')"))
    db = Session()
    assert [r["id"] for r in mps.pending_for_worker(db)["requests"]] == [rid]
    db.close()
    assert approve(rid_on, "432112345602", 245105, fingerprint=fp(2))["reason"] == "already_paid"
    assert approve(rid, "432112345601", 245105, fingerprint=fp(1))["outcome"] == "approved"
    assert float(row("OFF")["amount_paid"]) == 2451.05
    # Once recorded, a second request on it is refused.
    db = Session(); rid2 = mps.create_request(db, "OFF", "432112345601", "2451.05"); db.close()
    assert approve(rid2, "432112345601", 245105, fingerprint=fp(3))["reason"] == "already_paid"


def test_dry_run_writes_nothing():
    reset(); turn_on()
    rid = new_request("A", "432112345678")
    assert approve(rid, "432112345678", 245105, dry_run=True)["outcome"] == "would_approve"
    assert approve(rid, "432112345678", 1, dry_run=True)["reason"] == "amount_mismatch"
    assert row("A")["amount_paid"] == 0 and req(rid)["status"] == "pending" and req(rid)["version"] == 1


def test_off_blocks_fetched_and_new_period():
    reset(); turn_on()
    rid = new_request("A", "432112345678")
    db = Session()
    fetched = mps.pending_for_worker(db)["requests"]
    assert [r["id"] for r in fetched] == [rid]
    mps.set_enabled(db, False, "super@test")
    assert approve(rid, "432112345678", 245105)["outcome"] == "disabled"
    assert row("A")["amount_paid"] == 0
    # Back ON: a new enablement period. The old request is not a backlog to approve.
    time.sleep(1.1)
    mps.set_enabled(db, True, "super@test")
    assert mps.pending_for_worker(db)["requests"] == []
    assert approve(rid, "432112345678", 245105)["outcome"] == "outside_enablement_period"
    assert [a["action"] for a in mps.audit(db)][:3] == ["switch_on", "switch_off", "switch_on"]
    db.close()


def test_disable_during_inflight_approval():
    """Approve holds the switch row's share lock for its whole transaction, so
    OFF waits for it and every claim after OFF is refused — no interleaving."""
    reset(); turn_on()
    rid = new_request("A", "432112345678")
    rid2 = new_request("B", "432112345679")
    blocker = engine.connect()
    tx = blocker.begin()
    blocker.execute(text("SELECT * FROM orders WHERE order_id='A' FOR UPDATE"))  # stall approve mid-claim
    out, off_done = {}, {}
    t1 = threading.Thread(target=lambda: out.update(a=approve(rid, "432112345678", 245105, fingerprint=fp(1))))
    t1.start(); time.sleep(0.5)

    def flip():
        db = Session(); mps.set_enabled(db, False, "super@test"); off_done["at"] = time.time(); db.close()
    t2 = threading.Thread(target=flip); t2.start(); time.sleep(0.5)
    assert "at" not in off_done, "OFF committed while a claim held the switch"
    released = time.time(); tx.rollback(); blocker.close()
    t1.join(5); t2.join(5)
    assert out["a"]["outcome"] == "approved" and off_done["at"] >= released
    assert approve(rid2, "432112345679", 245105, fingerprint=fp(2))["outcome"] == "disabled"
    assert row("B")["amount_paid"] == 0


# ── manual "received" vs Mac race, and receipts ─────────────────────────────

def _mock_whatsapp(sent):
    prs.get_dispatch_pod_data = lambda db, oid: {"order": {"order_id": oid, "customer_mobile": "9999999999",
                                                           "customer_name": "T", "order_status": "PEND"}, "items": []}
    prs.build_payment_receipt_image = lambda *a, **k: {"public_url": "https://x/r.png", "download_url": "https://x/r.png",
                                                       "filename": "r.png", "size": 1}
    prs.whatsapp_window_open = lambda db, sid: True
    prs.get_or_create_session = lambda db, phone, name="": {"id": 1}
    prs.save_message = lambda *a, **k: 1

    async def send(phone, url, caption=""):
        sent.append(caption)
        return {"messages": [{"id": "wamid"}]}
    prs.send_image_message = send


def manual_received(oid, amount):
    db = Session()
    try:
        return asyncio.run(prs.send_payment_receipt(db, oid, utr=None, amount=amount))
    finally:
        db.close()


def test_manual_and_mac_race():
    sent = []
    _mock_whatsapp(sent)
    reset(); turn_on()
    # Deterministic orders first.
    rid = new_request("A", "100000000001")
    assert approve(rid, "100000000001", 245105, fingerprint=fp(1))["outcome"] == "approved"
    assert manual_received("A", 2451.05)["error"] == "amount_exceeds_balance"
    rid = new_request("B", "100000000002")
    assert manual_received("B", 2451.05)["success"]
    assert approve(rid, "100000000002", 245105, fingerprint=fp(2))["reason"] == "already_paid"
    # Then truly concurrent, many rounds: exactly one credit every time.
    for i in range(15):
        oid, utr = f"R{i}", f"2000000000{i:02d}"
        rid = new_request(oid, utr)
        gate, res = threading.Barrier(2), {}
        ta = threading.Thread(target=lambda: (gate.wait(), res.update(m=approve(rid, utr, 245105, fingerprint=fp(100 + i)))))
        tb = threading.Thread(target=lambda: (gate.wait(), res.update(h=manual_received(oid, 2451.05))))
        ta.start(); tb.start(); ta.join(10); tb.join(10)
        wins = (res["m"]["outcome"] == "approved") + bool(res["h"].get("success"))
        assert wins == 1, (i, res)
        assert float(row(oid)["amount_paid"]) == 2451.05, (i, row(oid))


def test_receipt_failure_after_payment_recorded():
    sent = []
    _mock_whatsapp(sent)
    reset(); turn_on()
    rid = new_request("A", "432112345678")
    assert approve(rid, "432112345678", 245105)["outcome"] == "approved"

    async def down(phone, url, caption=""):
        raise RuntimeError("WhatsApp down")
    prs.send_image_message = down
    db = Session()
    assert asyncio.run(mps.deliver_receipt(db, rid))["receipt_status"] == "failed"
    assert req(rid)["receipt_status"] == "failed" and float(row("A")["amount_paid"]) == 2451.05
    _mock_whatsapp(sent)  # back up → retry
    assert asyncio.run(mps.deliver_receipt(db, rid))["receipt_status"] == "sent"
    # Already sent: further retries never reach the customer again.
    again = asyncio.run(mps.deliver_receipt(db, rid))
    assert again == {"receipt_status": "sent", "error": "already_sent"}, again
    db.close()
    r, o = req(rid), row("A")
    assert r["receipt_attempts"] == 2 and float(o["amount_paid"]) == 2451.05 and o["receipt_number"]
    assert len(sent) == 1, sent  # the failed attempt never reached the customer; the retry did, once


def test_receipt_sent_once_under_concurrent_retries():
    """Approval delivery + several Retry clicks at the same moment: one receipt."""
    sent = []
    _mock_whatsapp(sent)
    reset(); turn_on()
    rid = new_request("A", "432112345678")
    assert approve(rid, "432112345678", 245105)["outcome"] == "approved"
    gate, results = threading.Barrier(5), []

    def deliver():
        db = Session()
        gate.wait()
        results.append(asyncio.run(mps.deliver_receipt(db, rid)))
        db.close()
    threads = [threading.Thread(target=deliver) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(sent) == 1, (sent, results)
    assert sum(r.get("error") is None for r in results) == 1, results
    assert req(rid)["receipt_status"] == "sent" and req(rid)["receipt_attempts"] == 1
    # A Mac-approved order: the accountant's "received" adds nothing and sends nothing.
    assert manual_received("A", 2451.05)["error"] == "amount_exceeds_balance" and len(sent) == 1


def test_api_access():
    """Switch API is Super Admin only; worker API is credential only."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from auth.clerk_auth import get_current_user
    from database import get_db
    from routes.mac_payments import router, worker_router

    reset()
    app = FastAPI(); app.include_router(worker_router); app.include_router(router)
    def _db():
        db = Session()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = _db
    who = {}
    app.dependency_overrides[get_current_user] = lambda: who
    c = TestClient(app)

    who.update({"sub": "u1", "fol_is_admin": True, "fol_is_super_admin": False})
    assert c.put("/mac-payments/switch", json={"enabled": True}).status_code == 403
    assert c.get("/mac-payments/status").status_code == 403
    assert c.post("/mac-payments/token").status_code == 403
    db = Session(); assert int(mps.get_settings(db)["enabled"]) == 0; db.close()

    who.update({"sub": "su", "fol_is_super_admin": True})
    assert c.put("/mac-payments/switch", json={"enabled": True}).json() == {"enabled": True}
    token = c.post("/mac-payments/token").json()["token"]
    assert c.get("/mac-payments/status").json()["audit"][0]["actor"] == "su"

    assert c.get("/mac-payments/worker/pending").status_code == 401
    assert c.get("/mac-payments/worker/pending", headers={"Authorization": "Bearer nope"}).status_code == 401
    ok = c.get("/mac-payments/worker/pending", headers={"Authorization": f"Bearer {token}"})
    assert ok.status_code == 200 and ok.json()["enabled"] is True
    assert c.get("/mac-payments/status").json()["last_seen_at"]
    # The Mac's own log lines arrive with the heartbeat and are readable here.
    hb = {"info": "v2 sms=1", "events": [{"at": time.time() - 5, "level": "WARNING",
                                         "msg": "axis credit-like SMS not recognised by the parser at 26-Nov 15:28 (140 chars)"},
                                        {"at": time.time(), "level": "INFO", "msg": "request 7: no_sms_yet"}]}
    assert c.post("/mac-payments/worker/heartbeat", json=hb, headers={"Authorization": f"Bearer {token}"}).json() == {"ok": True}
    assert c.post("/mac-payments/worker/heartbeat", json=hb).status_code == 401  # no credential, nothing stored
    log = c.get("/mac-payments/status").json()["worker_log"]
    assert [l["msg"] for l in log] == ["request 7: no_sms_yet", hb["events"][0]["msg"]], log
    # Oversized input is refused, not truncated into the DB.
    too_long = {"events": [{"at": time.time(), "msg": "x" * 301}]}
    assert c.post("/mac-payments/worker/heartbeat", json=too_long, headers={"Authorization": f"Bearer {token}"}).status_code == 422
    too_many = {"events": [{"at": time.time(), "msg": "x"}] * 201}
    assert c.post("/mac-payments/worker/heartbeat", json=too_many, headers={"Authorization": f"Bearer {token}"}).status_code == 422
    # Old lines are pruned on the next heartbeat.
    with engine.begin() as conn:
        conn.execute(text("UPDATE mac_worker_log SET received_at = NOW() - INTERVAL 15 DAY"))
    c.post("/mac-payments/worker/heartbeat", json={"info": "v2"}, headers={"Authorization": f"Bearer {token}"})
    assert c.get("/mac-payments/status").json()["worker_log"] == []
    # The signed release the launcher installs: relayed as-is, verifiable with the repo's public key.
    import base64, subprocess, tempfile
    rel = c.get("/mac-payments/worker/release", headers={"Authorization": f"Bearer {token}"}).json()
    assert c.get("/mac-payments/worker/release").status_code == 401
    repo = Path(__file__).resolve().parents[2] / "mac_worker"
    assert base64.b64decode(rel["script_b64"]) == (repo / "fol_mac_worker.py").read_bytes()
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "s").write_bytes(base64.b64decode(rel["script_b64"]))
        (Path(d) / "g").write_bytes(base64.b64decode(rel["signature_b64"]))
        out = subprocess.run(["/usr/bin/openssl", "dgst", "-sha256", "-verify", str(repo / "release_pubkey.pem"),
                              "-signature", str(Path(d) / "g"), str(Path(d) / "s")], capture_output=True)
    assert b"Verified OK" in out.stdout, out
    # Launcher lines are stored but are NOT a check-in (a dead worker must still look silent).
    db = Session(); seen_before = mps.get_settings(db)["last_seen_at"]; db.close()
    time.sleep(1.1)
    ev = {"events": [{"at": time.time(), "level": "ERROR", "msg": "launcher: worker v9 crashed 3 times — rolled back to v3"}]}
    assert c.post("/mac-payments/worker/log", json=ev, headers={"Authorization": f"Bearer {token}"}).json() == {"ok": True}
    assert c.post("/mac-payments/worker/log", json=ev).status_code == 401
    st = c.get("/mac-payments/status").json()
    assert st["worker_log"][0]["msg"].startswith("launcher: worker v9") and st["last_seen_at"] == (
        seen_before.isoformat() if seen_before else None), st["last_seen_at"]

    # A v1 worker (no events field) still works.
    who.update({"fol_is_super_admin": False})
    assert c.get("/mac-payments/status").status_code == 403  # the log is Super Admin only, like the rest
    who.update({"fol_is_super_admin": True})

    c.delete("/mac-payments/token")
    assert c.get("/mac-payments/worker/pending", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_accounts_number_told_about_auto_approval():
    """The worker's approve endpoint records the payment, sends the receipt and
    tells the accounts number (9311886444) with amount, UTR tail and receipt."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import services.chat_service as cs
    from database import get_db
    from routes.mac_payments import worker_router

    sent, texts = [], []
    _mock_whatsapp(sent)
    cs.get_or_create_session = lambda db, phone, name="": {"id": 568}
    cs.save_message = lambda *a, **k: 1

    async def fake_text(phone, message):
        texts.append((phone, message))
        return {"messages": [{"id": "wamid.acc"}]}
    prs.send_text_message = fake_text

    reset(); turn_on()
    db = Session(); token = mps.rotate_token(db, "su"); db.close()
    app = FastAPI(); app.include_router(worker_router)

    def _db():
        d = Session()
        try:
            yield d
        finally:
            d.close()
    app.dependency_overrides[get_db] = _db
    c = TestClient(app)
    auth = {"Authorization": f"Bearer {token}"}

    rid = new_request("A", "320037586657")
    sms_at = datetime(2026, 11, 26, 15, 28, 21)
    body = {"request_id": rid, "version": 1, "utr": "320037586657", "amount_paise": 245105,
            "sms_epoch": sms_at.timestamp(), "sms_fingerprint": fp(1),
            "sms_sender": "AXISBK-S", "sms_bank": "axis", "sms_account": "2231"}
    res = c.post("/mac-payments/worker/approve", json=body, headers=auth).json()
    assert res["outcome"] == "approved" and res["receipt_status"] == "sent" and res["accounts_notified"], res
    assert len(texts) == 1 and texts[0][0] == prs.ACCOUNTS_PHONE == "919311886444", texts
    msg = texts[0][1]
    assert "₹2,451.05" in msg and "…6657" in msg and f"Receipt {row('A')['receipt_number']}" in msg, msg
    # Fraud-spotting details: where the money was seen, and when.
    assert "Received via: bank SMS from AXISBK-S (AXIS A/c XX2231)" in msg, msg
    assert "SMS time: 26-Nov 15:28:21" in msg and "Approved: " in msg and "Switch Mac Payment Approvals OFF" in msg, msg
    assert req(rid)["sms_sender"] == "AXISBK-S" and req(rid)["sms_at"] == sms_at

    # A credentialed Mac reporting a non-bank sender is refused.
    rid_x = new_request("X", "320037586659")
    spoof = {**body, "request_id": rid_x, "utr": "320037586659", "sms_fingerprint": fp(7)}
    assert c.post("/mac-payments/worker/approve", json={**spoof, "sms_sender": "axisbk@icloud.com"},
                  headers=auth).status_code == 422
    res = c.post("/mac-payments/worker/approve", json={**spoof, "sms_sender": "9999999999"}, headers=auth).json()
    assert res["reason"] == "sender_not_a_bank" and row("X")["amount_paid"] == 0, res
    rid_y = new_request("Y", "320037586650")
    res = c.post("/mac-payments/worker/approve", json={**spoof, "request_id": rid_y, "utr": "320037586650",
                                                       "sms_sender": "VM-ICICIT"}, headers=auth).json()
    assert res["reason"] == "sender_not_a_bank", res  # an ICICI header can't vouch for an "axis" SMS
    # An old (v2) worker sends no sender: still approved, and the note says so.
    rid_o = new_request("O", "320037586651")
    old = {k: v for k, v in body.items() if not k.startswith("sms_") or k in ("sms_epoch", "sms_fingerprint")}
    res = c.post("/mac-payments/worker/approve", json={**old, "request_id": rid_o, "utr": "320037586651",
                                                       "sms_fingerprint": fp(8)}, headers=auth).json()
    assert res["outcome"] == "approved", res
    assert "sender not reported (old Mac worker)" in texts[-1][1], texts[-1]
    texts.clear(); texts.append(("seed", ""))  # the closed-window case below counts sends from here

    # Accounts number silent for 24h → no send that Meta would drop; flagged on the dashboard.
    prs.whatsapp_window_open = lambda db, sid: False
    rid = new_request("B", "320037586658")
    res = c.post("/mac-payments/worker/approve", json={**body, "request_id": rid, "utr": "320037586658",
                                                       "sms_fingerprint": fp(2)}, headers=auth).json()
    assert res["outcome"] == "approved" and res["accounts_error"] == "window_closed", res
    assert len(texts) == 1
    db = Session(); assert "window closed" in mps.get_settings(db)["last_event"]; db.close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print("mac payments: all checks passed")
