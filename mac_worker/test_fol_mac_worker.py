"""Worker-side checks: parsers (exact paise), what is dropped, matching in
both arrival orders, and the read-only Messages reader. No network.

Run: python3 mac_worker/test_fol_mac_worker.py
"""
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fol_mac_worker as w

NOW = time.time()
CFG = {"accounts": {"axis": ["1234"], "icici": ["828"], "hdfc": ["8255"]},
       "live_banks": ["axis", "icici", "hdfc"], "max_age_hours": 72}
AXIS = "INR 2,451.05 credited to A/c no. XX1234 on 25-11-26 at 14:22:10 IST. Info- UPI/P2A/432112345678/TEST/okaxis - Axis Bank"


def test_parsers_exact_paise():
    c = w.parse_sms("AX-AXISBK-S", AXIS, NOW)
    assert (c.bank, c.utr, c.paise, c.account) == ("axis", "432112345678", 245105, "1234"), c
    c = w.parse_sms("VM-ICICIT", "ICICI Bank Acct XX828 credited with Rs 1,999.50 on 25-Nov-26; X credited. UPI:532112345679.", NOW)
    assert (c.bank, c.utr, c.paise, c.account) == ("icici", "532112345679", 199950, "828"), c
    c = w.parse_sms("VM-ICICIB", "ICICI Bank Account XX828 is credited with INR 700.00 on 25-Nov-26 from X. IMPS Ref no. 532112345111.", NOW)
    assert (c.utr, c.paise) == ("532112345111", 70000), c
    c = w.parse_sms("JD-HDFCBK", "Money Received - INR 2,500.00 in your HDFC Bank A/c xx8255 on 25-11-26 by UPI ID a@b (UPI Ref No 632112345670).", NOW)
    assert (c.bank, c.utr, c.paise, c.account) == ("hdfc", "632112345670", 250000, "8255"), c
    # three decimals is not a rupee amount — never truncated to 2451.00
    assert w.parse_sms("AX-AXISBK-S", AXIS.replace("2,451.05", "2451.005"), NOW) is None


# Real Axis UPI credit, 2026-11-26 — name and account digits redacted, layout kept.
AXIS_REAL = ("INR 2391.00 credited\nA/c no. XX1234\n26-11-26, 15:28:21 IST\n"
             "UPI/P2A/320037586657/XXXXXXXX /SBIN/Sent - Axis Bank ")


def test_axis_real_sms():
    c = w.parse_sms("AXISBK-S", AXIS_REAL, NOW)
    assert c is not None, "real Axis credit SMS not recognised"
    assert (c.bank, c.utr, c.paise, c.account) == ("axis", "320037586657", 239100, "1234"), c
    assert c.sender == "AXISBK-S"  # reported to the backend for the accounts note
    req = _req(1, "320037586657", 239100)
    assert w.decide([req], [c], CFG, NOW)[0][1] == "propose"
    # The same layout as a debit must still be refused.
    assert w.parse_sms("AXISBK-S", AXIS_REAL.replace("credited", "debited"), NOW) is None


def test_dropped():
    assert w.parse_sms("AX-AXISBK-S", "Your OTP is 123456 for credited txn - Axis Bank", NOW) is None
    assert w.parse_sms("AX-AXISBK-S", "INR 500.00 debited from A/c no. XX1234. Info- UPI/P2A/432112349999/X credited", NOW) is None
    assert w.parse_sms("+919999999999", AXIS, NOW) is None  # right text, not a bank sender
    # Spoofing: an iMessage handle that merely CONTAINS the bank header.
    assert w.parse_sms("axisbk@icloud.com", AXIS, NOW) is None
    assert w.parse_sms("AXISBK-S.fake", AXIS, NOW) is None
    assert all(w.bank_of(h) == "axis" for h in ("AXISBK-S", "AX-AXISBK-S", "AXISBK", "jd-axisbk-s"))
    assert w.parse_sms("AX-AXISBK-S", "Axis Bank: your statement is ready", NOW) is None  # unsupported
    masked = w.parse_sms("VM-ICICIT", "ICICI Bank Acct XX828 credited with Rs 700.00 on 25-Nov-26. UPI Ref XXXXXX5678.", NOW)
    assert masked is not None and masked.utr is None  # incomplete reference → never matched


def _req(i, utr, paise):
    return {"id": i, "version": 1, "utr": utr, "amount_paise": paise, "created_at": "x"}


def test_matching_both_orders_and_skips():
    credit = w.parse_sms("AX-AXISBK-S", AXIS, NOW - 60)
    req = _req(1, "432112345678", 245105)
    # Request first, SMS later: nothing on cycle 1, a proposal on cycle 2.
    assert w.decide([req], [], CFG, NOW)[0][1:] == ("skip", "no_sms_yet")
    assert w.decide([req], [credit], CFG, NOW)[0][1] == "propose"
    # SMS first (it sat in chat.db), request later: matched the moment it appears.
    assert w.decide([], [credit], CFG, NOW) == []
    assert w.decide([req], [credit], CFG, NOW + 3600)[0][1] == "propose"
    # Partial UTR typed by staff → no match.
    assert w.decide([_req(2, "345678", 245105)], [credit], CFG, NOW)[0][2] == "no_sms_yet"
    # Stale SMS.
    assert w.decide([req], [credit], CFG, NOW + 73 * 3600)[0][2] == "no_sms_yet"
    # Unverified bank / unknown receiving account.
    assert w.decide([req], [credit], {**CFG, "live_banks": []}, NOW)[0][2] == "parser_not_verified:axis"
    assert w.decide([req], [credit], {**CFG, "live_banks": []}, NOW, dry_run=True)[0][1] == "propose"
    assert w.decide([req], [credit], {**CFG, "accounts": {"axis": ["9999"]}}, NOW)[0][2] == "account_not_configured"
    # Two different SMS carrying the same UTR → manual.
    other = w.parse_sms("AX-AXISBK-S", AXIS, NOW - 30)
    assert w.decide([req], [credit, other], CFG, NOW)[0][2] == "duplicate_sms_for_utr"


def test_read_sms_readonly():
    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "chat.db"
        conn = sqlite3.connect(db)
        conn.executescript("CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);"
                           "CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, attributedBody BLOB,"
                           " date INTEGER, handle_id INT, is_from_me INT, service TEXT);")
        conn.execute("INSERT INTO handle VALUES (1, 'AX-AXISBK-S')")
        apple = lambda t: int((t - w.APPLE_EPOCH) * 1e9)
        body = AXIS.encode()
        blob = b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + bytes([0x81]) + len(body).to_bytes(2, "little") + body + b"\x86"
        conn.execute("INSERT INTO message VALUES (1, NULL, ?, ?, 1, 0, 'SMS')", (blob, apple(NOW - 10)))
        conn.execute("INSERT INTO message VALUES (2, 'mine', NULL, ?, 1, 1, 'SMS')", (apple(NOW - 5),))
        conn.execute("INSERT INTO message VALUES (3, 'old', NULL, ?, 1, 0, 'SMS')", (apple(NOW - 99999),))
        conn.execute("INSERT INTO message VALUES (4, ?, NULL, ?, 1, 0, 'iMessage')", (AXIS, apple(NOW - 8)))
        conn.commit(); conn.close()
        got = w.read_sms(NOW - 3600, db)
        assert len(got) == 1 and got[0][1] == AXIS and abs(got[0][2] - (NOW - 10)) < 1, got
        try:
            sqlite3.connect(f"file:{db}?mode=ro", uri=True).execute("DELETE FROM message")
            raise AssertionError("read-only open allowed a write")
        except sqlite3.OperationalError:
            pass


def test_unrecognised_format_reported_once_and_log_shipped():
    import logging
    ship = w.ShipHandler()
    w.log.addHandler(ship); w.log.setLevel(logging.INFO)
    try:
        odd = "Axis Bank: Rs. 2391 has been credited into your account by Ramesh Kumar rk.77@okaxis"
        for _ in range(3):  # three cycles, one report
            credits, unparsed = w._scan([("AXISBK-S", odd, NOW - 60), ("AXISBK-S", AXIS_REAL, NOW - 30)])
            assert unparsed == 1 and len(credits) == 1
        lines = [e["msg"] for e in ship.take()]
        assert len(lines) == 1 and "not recognised" in lines[0], lines
        # Only the shape leaves: template words stay, names / ids / digits don't.
        assert lines[0].endswith("chars): Axis Bank: Rs. 9999 has been credited X your account by X X X.99@X"), lines
        for secret in ("2391", "Ramesh", "Kumar", "rk", "77", "okaxis"):
            assert secret not in lines[0].split("chars): ")[1], secret
        # A skip reason is shipped once, not every cycle.
        cfg = {**CFG, "_fixture_pending": {"enabled": True, "requests": [_req(42, "999999999999", 100)]}}
        for _ in range(3):
            w.run_cycle(None, cfg, [], False, NOW)
        assert [e["msg"] for e in ship.take()] == ["request 42: no_sms_yet"]
        ship.put_back([{"at": 1, "level": "INFO", "msg": "x"}])
        assert ship.take() == [{"at": 1, "level": "INFO", "msg": "x"}]
    finally:
        w.log.removeHandler(ship)


def test_main_loop_ships_log_and_survives_server_down():
    import json as _json
    calls, state = [], {"down": True}

    class FakeServer:
        def __init__(self, base, token):
            assert base.startswith("https://") and token == "macw_x"

        def call(self, method, path, body=None):
            if state["down"]:
                raise OSError("network down")
            calls.append((path, body))
            return {"enabled": True, "requests": []} if path.endswith("/pending") else {"ok": True}

    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / "config.json"
        cfg.write_text(_json.dumps({**CFG, "base_url": "https://example.test/api", "live_banks": ["axis"]}))
        orig = (w.CONFIG, w.Server, w.keychain_token, w.read_sms)
        w.CONFIG, w.Server, w.keychain_token = cfg, FakeServer, (lambda: "macw_x")
        w.read_sms = lambda since: [("AXISBK-S", "Axis Bank: Rs 5 credited into your account via new wording", NOW)]
        class Stop(Exception):
            pass

        sleeps = []

        def fake_sleep(_s):             # one process, two cycles: down, then back up
            sleeps.append(_s)
            if len(sleeps) == 1:
                assert calls == []      # nothing got through while down
                state["down"] = False
            else:
                raise Stop

        real_sleep = w.time.sleep
        w.time.sleep = fake_sleep
        try:
            w.main([])
        except Stop:
            pass
        finally:
            w.time.sleep = real_sleep
            w.CONFIG, w.Server, w.keychain_token, w.read_sms = orig
            for h in [h for h in w.log.handlers if isinstance(h, w.ShipHandler)]:
                w.log.removeHandler(h)
    hb = [b for p, b in calls if p.endswith("/heartbeat")]
    assert len(hb) == 1, calls
    msgs = [e["msg"] for e in hb[0]["events"]]
    assert any("started; live banks: axis" in m for m in msgs), msgs
    assert any("cycle failed: OSError" in m for m in msgs), msgs
    assert any("not recognised by the parser" in m for m in msgs), msgs
    assert not any("new wording" in m for m in msgs)  # SMS text never shipped
    assert hb[0]["info"].startswith(f"v{w.VERSION} sms=1") and "unparsed=1" in hb[0]["info"], hb[0]["info"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("mac worker: all checks passed")
