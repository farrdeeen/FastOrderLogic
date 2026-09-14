"""
tests/test_wa_templates.py
──────────────────────────
FULLY LOCAL checks on services/whatsapp_templates.py. No network, no MySQL.

What is pinned and why:

  1. THE CREATE PAYLOAD IS META'S SHAPE. A wrong key here is a 400 from Meta
     after the staffer has filled in the whole form.
  2. THE SEND PAYLOAD MATCHES THE TEMPLATE. Header/body/button parameters are
     derived from the template definition; a miscount is a 132000-series error
     on every recipient.
  3. AUTHENTICATION IS SPECIAL. No free text on create; on send the code goes to
     both the body and the copy-code button.
  4. THE SQL GUARD. Anything but one SELECT is refused before it runs; the phone
     column is found, normalised, de-duplicated and capped.
  5. ONE WORKER PER BATCH. Two claims of the same job → exactly one wins.
  6. THE OUTREACH FLAG. `awaiting_reply` SQL runs against the real column set.

Run: python tests/test_wa_templates.py
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import services.whatsapp_templates as wt  # noqa: E402

PASS, FAIL = 0, []


def check(label, cond):
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {label}")
    else:
        FAIL.append(label)
        print(f"  ❌ {label}")


def raises(label, fn, needle=""):
    try:
        fn()
        check(label, False)
    except wt.TemplateError as exc:
        check(label, needle.lower() in str(exc).lower())


# ── 1. create payload ─────────────────────────────────────────────────────────
print("\n1. create components")
ig = wt.build_create_components({
    "name": "instagram_post", "category": "MARKETING",
    "header": {"format": "image", "handle": "4::aW1h"},
    "body": "We just posted something new on Instagram 📸 Tap below to take a look!",
    "buttons": [{"type": "url", "text": "View Post", "url": "https://www.instagram.com/{{1}}"}],
})
check("image header carries the sample handle",
      ig[0] == {"type": "HEADER", "format": "IMAGE", "example": {"header_handle": ["4::aW1h"]}})
check("body without variables has no example", ig[1] == {"type": "BODY", "text": ig[1]["text"]} and "example" not in ig[1])
check("URL button with {{1}} carries a full-URL example",
      ig[2] == {"type": "BUTTONS", "buttons": [{"type": "URL", "text": "View Post",
                "url": "https://www.instagram.com/{{1}}", "example": ["https://www.instagram.com/sample"]}]})

promo = wt.build_create_components({
    "name": "promo", "header": {"format": "video", "handle": "h"},
    "body": "{{1}} — now ₹{{2}}", "body_samples": ["Wi-Fi Dash Cam", ""],
    "footer": "Reply STOP to opt out",
    "buttons": [{"text": "Order Now", "url": "https://mtm-store.com/{{1}}"},
                {"type": "quick_reply", "text": "Not interested"}],
})
check("video header", promo[0]["format"] == "VIDEO")
check("body example fills blanks with Sample n",
      promo[1]["example"] == {"body_text": [["Wi-Fi Dash Cam", "Sample 2"]]})
check("footer + mixed buttons", promo[2] == {"type": "FOOTER", "text": "Reply STOP to opt out"}
      and promo[3]["buttons"][1] == {"type": "QUICK_REPLY", "text": "Not interested"})

raises("bad name", lambda: wt.build_create_components({"name": "Bad Name", "body": "x"}), "lowercase")
raises("{{1}} mid-URL", lambda: wt.build_create_components(
    {"name": "x", "body": "x", "buttons": [{"text": "Go", "url": "https://a.b/{{1}}/c"}]}), "end of the URL")
raises("variable gap", lambda: wt.build_create_components({"name": "x", "body": "Hi {{2}}"}), "without gaps")
raises("media header without sample", lambda: wt.build_create_components(
    {"name": "x", "body": "x", "header": {"format": "image"}}), "sample")
raises("4 buttons", lambda: wt.build_create_components(
    {"name": "x", "body": "x", "buttons": [{"text": "a", "url": "https://a"}] * 4}), "3 buttons")

print("\n3. authentication create")
otp = wt.build_create_components({
    "name": "login_code", "category": "AUTHENTICATION",
    "body": "ignored on purpose", "otp": {"expiry_minutes": 5, "security_recommendation": True},
})
check("no free text, Meta's knobs only", otp == [
    {"type": "BODY", "add_security_recommendation": True},
    {"type": "FOOTER", "code_expiration_minutes": 5},
    {"type": "BUTTONS", "buttons": [{"type": "OTP", "otp_type": "COPY_CODE", "text": "Copy code"}]},
])
raises("expiry out of range", lambda: wt.build_create_components(
    {"name": "x", "category": "AUTHENTICATION", "otp": {"expiry_minutes": 120}}), "1 and 90")

# ── 2. send payload ───────────────────────────────────────────────────────────
print("\n2. send components")
IG_DEF = {
    "name": "instagram_post", "language": "en", "category": "MARKETING", "status": "APPROVED",
    "components": [
        {"type": "HEADER", "format": "IMAGE"},
        {"type": "BODY", "text": "We just posted something new."},
        {"type": "BUTTONS", "buttons": [{"type": "URL", "text": "View Post", "url": "https://www.instagram.com/{{1}}"}]},
    ],
}
sent = wt.build_send_components(IG_DEF, {"header_media_url": "https://x/y.jpg", "buttons": {"0": "p/ABC/"}})
check("image header link + button suffix, no body component", sent == [
    {"type": "header", "parameters": [{"type": "image", "image": {"link": "https://x/y.jpg"}}]},
    {"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": "p/ABC/"}]},
])
raises("missing header media", lambda: wt.build_send_components(IG_DEF, {"buttons": {"0": "p/1/"}}), "image")
raises("missing button value", lambda: wt.build_send_components(IG_DEF, {"header_media_url": "https://x"}), "link value")

VID_DEF = {**IG_DEF, "components": [{"type": "HEADER", "format": "VIDEO"}, {"type": "BODY", "text": "Hi {{1}}, {{2}}"}]}
sent = wt.build_send_components(VID_DEF, {"header_media_url": "https://x/r.mp4", "body": ["Asha", "new reel\n\nout"]})
check("video header + body params, newlines cleaned", sent == [
    {"type": "header", "parameters": [{"type": "video", "video": {"link": "https://x/r.mp4"}}]},
    {"type": "body", "parameters": [{"type": "text", "text": "Asha"}, {"type": "text", "text": "new reel out"}]},
])
raises("too few body values", lambda: wt.build_send_components(VID_DEF, {"header_media_url": "https://x", "body": ["a"]}), "2 value")

OTP_DEF = {"name": "login_code", "category": "AUTHENTICATION", "components": [{"type": "BODY"}, {"type": "BUTTONS", "buttons": [{"type": "OTP"}]}]}
sent = wt.build_send_components(OTP_DEF, {"code": "123456"})
check("OTP code fills body and button 0", sent == [
    {"type": "body", "parameters": [{"type": "text", "text": "123456"}]},
    {"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": "123456"}]},
])

filled = wt.fill_values({"body": ["Hi {name}", "{missing}"], "code": "{otp}", "buttons": {"0": "p/{slug}/"}},
                        {"name": "Asha", "otp": 4321, "slug": "X"})
check("{column} substitution from the row, blank when absent",
      filled == {"body": ["Hi Asha", ""], "code": "4321", "buttons": {"0": "p/X/"}})
check("no row → values untouched", wt.fill_values({"body": ["{name}"]}, None) == {"body": ["{name}"]})
link, label = wt._first_button_link(IG_DEF, {"buttons": {"0": "p/ABC/"}})
check("chat bubble link resolves the button URL", (link, label) == ("https://www.instagram.com/p/ABC/", "View Post"))

# ── 4. SQL guard ──────────────────────────────────────────────────────────────
print("\n4. SQL guard")
check("plain select passes, trailing ; dropped", wt.check_sql("  SELECT mobile FROM customer ; ") == "SELECT mobile FROM customer")
check("WITH passes", wt.check_sql("with x as (select 1) select * from x").startswith("with"))
raises("DELETE refused", lambda: wt.check_sql("DELETE FROM customer"), "SELECT")
raises("two statements refused", lambda: wt.check_sql("select 1; drop table customer"), "one statement")
raises("empty refused", lambda: wt.check_sql("  ;"), "enter")

picked = wt.pick_phones(["name", "mobile"], [
    ("A", "9311886444"), ("B", "+91 93118 86444"), ("C", "12345"), ("D", None), ("E", "919876543210"),
], cap=1)
check("phone column found by name", picked["phone_column"] == "mobile")
check("normalised + de-duplicated + invalid counted",
      picked["total_rows"] == 5 and picked["invalid"] == 2 and picked["capped"] is True)
check("capped list keeps the row for {column} fills",
      picked["recipients"] == [{"phone": "919311886444", "row": {"name": "A", "mobile": "9311886444"}}])
check("no phone-ish column → first column",
      wt.pick_phones(["num"], [("9311886444",)], 10)["recipients"][0]["phone"] == "919311886444")

# ── 5. claim / cancel on SQLite ───────────────────────────────────────────────
print("\n5. batch claim")
engine = create_engine("sqlite://")
db = sessionmaker(bind=engine)()
import re as _re  # noqa: E402

db.execute(text(_re.sub(r",\s*KEY idx\w+ \([^)]*\)", "", wt._SCHEMA.replace("LONGTEXT", "TEXT"))))
wt._SCHEMA_READY = True
from datetime import datetime  # noqa: E402

job = wt.create_job(db, template_name="instagram_post", sql="select 1", values={},
                    scheduled_for=datetime(2026, 1, 1), total=3, created_by="u")
first, second = wt.claim_job(db, job), wt.claim_job(db, job)
check("two claims → exactly one wins", (first, second) == (True, False))
check("running job cannot be cancelled", wt.cancel_job(db, job) is False)
job2 = wt.create_job(db, template_name="x", sql="select 1", values={}, scheduled_for=datetime(2030, 1, 1), total=1)
check("scheduled job cancels once", wt.cancel_job(db, job2) is True and wt.cancel_job(db, job2) is False)
jobs = wt.list_jobs(db)
check("jobs list parses json columns", jobs[0]["values"] == {} and jobs[0]["failures"] == [])
wt._SCHEMA_READY = False

# ── 6. awaiting_reply ─────────────────────────────────────────────────────────
print("\n6. awaiting_reply flag")
from tests.test_shop_now_marketing import sqlite_sessions_db  # noqa: E402

sdb = sqlite_sessions_db(rows=[(1, "911", "A"), (2, "912", "B"), (3, "913", "C")])
sdb.execute(text("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY, session_id INTEGER, sender TEXT, message TEXT, timestamp TEXT)"))
sdb.execute(text("UPDATE chat_sessions SET lead_source='admin' WHERE id IN (1,2)"))
sdb.execute(text("UPDATE chat_sessions SET lead_source='indiamart' WHERE id=3"))
sdb.execute(text("INSERT INTO chat_messages (session_id, sender, message) VALUES (2, 'user', 'yes')"))
flags = dict(sdb.execute(text(
    "SELECT cs.id, (cs.lead_source = 'admin' AND NOT EXISTS (SELECT 1 FROM chat_messages cm5 "
    "WHERE cm5.session_id = cs.id AND cm5.sender = 'user')) FROM chat_sessions cs"
)).fetchall())
check("admin + no reply → outreach", flags[1] == 1)
check("admin + replied → main list", flags[2] == 0)
check("indiamart + no reply → main list (user's choice)", flags[3] == 0)

print(f"\n{PASS} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", *FAIL, sep="\n  - ")
    sys.exit(1)
