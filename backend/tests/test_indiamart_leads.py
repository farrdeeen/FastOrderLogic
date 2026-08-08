"""
tests/test_indiamart_leads.py
─────────────────────────────
FULLY LOCAL checks on the IndiaMART lead integration. No DB, no network.

The cases here are the ones where being wrong is expensive and silent:

  1. FIELD MAPPING. IndiaMART's pull API returns a flat record per lead and the
     push API sends the same fields wrapped in a RESPONSE object. Both have to
     land in the same row, and a field we fail to map is a buyer detail the sales
     desk never sees. The raw payload is kept verbatim precisely because this
     mapping cannot be assumed complete.

  2. RESPONSE SHAPE. RESPONSE is a list on pull, a dict on push, and sometimes a
     plain string on failure. Treating a failure string as a lead would insert
     garbage; treating a push dict as "not a list" would drop a real lead.

  3. PHONE NORMALISATION. The number decides who receives a marketing template.
     An Indian number has to normalise to the same 91XXXXXXXXXX the chat sessions
     are keyed on — otherwise the same customer gets two inboxes — and a foreign
     number must NOT be pushed through that 10-digit assumption, which would
     truncate it into somebody else's number.

  4. RATE LIMIT. IndiaMART allows one call per 5 minutes and locks the key for 15
     if that is exceeded. The poller runs in every gunicorn worker, so the lease
     is the only thing standing between a normal deploy and a locked-out key.

  5. TEMPLATE SAFETY. Meta rejects a template parameter carrying newlines, tabs
     or four consecutive spaces — a rejection that only shows up at send time.

Run:  backend$ python3 tests/test_indiamart_leads.py
"""

import json
import os
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PASS, FAIL = 0, []


def check(name: str, cond: bool, detail: str = ""):
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


# ── Stub the DB layer so importing the service touches no server ──────────────
db_stub = types.ModuleType("database")
db_stub.SessionLocal = lambda: None
sys.modules["database"] = db_stub

from services import indiamart_leads as im  # noqa: E402


# A real pull-API record, with every field the v2 docs list.
PULL_LEAD = {
    "UNIQUE_QUERY_ID": "2101885377",
    "QUERY_TYPE": "W",
    "QUERY_TIME": "2026-08-08 11:14:02",
    "SENDER_NAME": "Ramesh  Kumar",
    "SENDER_MOBILE": "+91-9311886444",
    "SENDER_EMAIL": "ramesh@example.com",
    "SENDER_COMPANY": "Kumar Enterprises",
    "SENDER_ADDRESS": "12 MG Road, Indiranagar",
    "SENDER_CITY": "Bengaluru",
    "SENDER_STATE": "Karnataka",
    "SENDER_PINCODE": "560038",
    "SENDER_COUNTRY_ISO": "IN",
    "SENDER_MOBILE_ALT": "9876543210",
    "SENDER_EMAIL_ALT": "accounts@example.com",
    "SUBJECT": "Requirement for biometric device",
    "QUERY_PRODUCT_NAME": "Mantra MFS100 Fingerprint Scanner",
    "QUERY_MESSAGE": "Need 50 units, please share best price.",
    "QUERY_MCAT_NAME": "Biometric Devices",
    "CALL_DURATION": "0",
    "RECEIVER_MOBILE": "9311886000",
}


def run():
    print("\n1 — every documented field reaches a column")
    mapped = im._map_lead(PULL_LEAD)
    check("the lead maps at all", mapped is not None)
    check("unique id is the dedupe key", mapped["unique_query_id"] == "2101885377")
    check("buyer name is collapsed to single spaces",
          mapped["sender_name"] == "Ramesh Kumar", mapped["sender_name"])
    check("company", mapped["sender_company"] == "Kumar Enterprises")
    check("city / state / pincode",
          (mapped["sender_city"], mapped["sender_state"], mapped["sender_pincode"])
          == ("Bengaluru", "Karnataka", "560038"))
    check("both emails", (mapped["sender_email"], mapped["sender_email_alt"])
          == ("ramesh@example.com", "accounts@example.com"))
    check("both mobiles", (mapped["sender_mobile"], mapped["sender_mobile_alt"])
          == ("+91-9311886444", "9876543210"))
    check("enquiry product", mapped["product_name"] == "Mantra MFS100 Fingerprint Scanner")
    check("IndiaMART category", mapped["mcat_name"] == "Biometric Devices")
    check("the buyer's message", mapped["query_message"].startswith("Need 50 units"))
    check("receiver mobile", mapped["receiver_mobile"] == "9311886000")
    check("QUERY_TIME parses to a real datetime",
          mapped["query_time"] == datetime(2026, 8, 8, 11, 14, 2), mapped["query_time"])

    every_field = {c for c, _, _ in im._FIELD_MAP}
    check("no mapped column came back missing",
          every_field.issubset(mapped.keys()))
    check("the raw payload is kept verbatim, so an unmapped field is recoverable",
          json.loads(mapped["raw"])["QUERY_MCAT_NAME"] == "Biometric Devices")

    print("\n2 — a lead with no id is refused rather than stored blank")
    check("no UNIQUE_QUERY_ID means no row",
          im._map_lead({"SENDER_NAME": "Nobody"}) is None)
    check("an unparseable time falls back to now rather than dropping the lead",
          im._map_lead({"UNIQUE_QUERY_ID": "x", "QUERY_TIME": "garbage"}) is not None)
    check("placeholder junk is treated as absent, not as a value",
          im._map_lead({"UNIQUE_QUERY_ID": "x", "SENDER_CITY": "NA"})["sender_city"]
          is None)

    print("\n3 — RESPONSE arrives in three shapes and all three are handled")
    check("pull: a list of leads",
          len(im._response_rows({"CODE": 200, "RESPONSE": [PULL_LEAD, PULL_LEAD]})) == 2)
    check("push: a single object",
          len(im._response_rows({"CODE": 200, "RESPONSE": PULL_LEAD})) == 1)
    check("failure: a string is NOT mistaken for a lead",
          im._response_rows({"CODE": 401, "RESPONSE": "Invalid key"}) == [])
    check("a missing RESPONSE is empty, not an exception",
          im._response_rows({"CODE": 500}) == [])

    print("\n4 — phone numbers decide who receives a marketing template")
    indian = im._whatsapp_number(dict(PULL_LEAD, sender_mobile="+91-9311886444",
                                      sender_country_iso="IN"))
    check("an Indian number normalises to the chat session's 91XXXXXXXXXX form",
          indian == "919311886444", indian)
    check("…so the tel: link is the same number in +E.164",
          im._dial_number({"sender_mobile": "+91-9311886444",
                           "sender_country_iso": "IN"}) == "+919311886444")
    check("a messy Indian number still resolves",
          im._whatsapp_number({"sender_mobile": "0 93118 86444",
                               "sender_country_iso": "IN"}) == "919311886444")
    foreign = im._whatsapp_number({"sender_mobile": "+971 50 123 4567",
                                   "sender_country_iso": "AE"})
    check("a foreign number is NOT truncated to 10 digits by the Indian rule",
          foreign == "971501234567", foreign)
    check("the alternate mobile is used when the primary is missing",
          im._whatsapp_number({"sender_mobile": "", "sender_mobile_alt": "9876543210",
                               "sender_country_iso": "IN"}) == "919876543210")
    check("a lead with no usable number reports empty rather than guessing",
          im._whatsapp_number({"sender_mobile": "123"}) == "")

    print("\n5 — the rate-limit lease is what keeps the key alive")

    class FakeResult:
        def __init__(self, rowcount):
            self.rowcount = rowcount

    class FakeDB:
        """Stands in for MySQL's conditional UPDATE: the first caller inside the
        window wins the row, everybody else gets rowcount 0."""

        def __init__(self):
            self.last_attempt = None

        def execute(self, _sql, params=None):
            params = params or {}
            if self.last_attempt is None or self.last_attempt < params["cutoff"]:
                self.last_attempt = params["now"]
                return FakeResult(1)
            return FakeResult(0)

        def commit(self):
            pass

    db = FakeDB()
    first = im._claim_call_slot(db)
    second = im._claim_call_slot(db)
    third = im._claim_call_slot(db)
    check("the first worker wins the slot", first is True)
    check("a second worker in the same window is refused", second is False)
    check("…and so is a third — four workers cannot become four calls a minute",
          third is False)

    db.last_attempt = datetime.now() - timedelta(seconds=im.MIN_INTERVAL_SECONDS + 5)
    check("once the window passes, the next call is allowed",
          im._claim_call_slot(db) is True)
    check("the configured interval clears IndiaMART's own 5-minute floor",
          im.MIN_INTERVAL_SECONDS >= 300, im.MIN_INTERVAL_SECONDS)

    print("\n6 — the pull window matches IndiaMART's expected format")
    formatted = im._format_window(datetime(2026, 8, 8, 9, 5, 3))
    check("DD-MM-YYYYHH:MM:SS, no separator before the time",
          formatted == "08-08-202609:05:03", formatted)

    print("\n7 — template parameters Meta would otherwise reject")
    check("newlines are flattened",
          im._template_safe("Mantra\nMFS100") == "Mantra MFS100")
    check("runs of spaces are collapsed (4+ is a hard rejection)",
          im._template_safe("Mantra     MFS100") == "Mantra MFS100")
    check("tabs too", im._template_safe("\tMantra\tMFS100\t") == "Mantra MFS100")

    print("\n8 — the push URL an admin copies into IndiaMART")
    # Found on the live server, not here: Apache fronts the app with
    # `ProxyPass /api/ http://127.0.0.1:8000/`, which strips the prefix before
    # FastAPI sees it. Building the URL from request.base_url therefore produced
    # https://mtmdash.com/indiamart/push/… — no /api — which Apache serves as the
    # React SPA. IndiaMART would have got a 200 for every lead and we would have
    # stored none of them, with nothing anywhere saying so.
    real_identifier = im.push_identifier
    im.push_identifier = lambda: "abc123"
    for key in ("INDIAMART_PUSH_BASE_URL", "PUBLIC_BACKEND_URL",
                "BACKEND_PUBLIC_URL", "BASE_URL"):
        os.environ.pop(key, None)

    os.environ["BASE_URL"] = "https://mtmdash.com"
    url = im.push_url("http://127.0.0.1:8000/")
    check("BASE_URL is the SITE root, so the /api mount must be added",
          url == "https://mtmdash.com/api/indiamart/push/abc123", url)
    check("…and the request's own base_url does NOT win, because behind the "
          "proxy it is the wrong one", "127.0.0.1" not in url)

    os.environ["PUBLIC_BACKEND_URL"] = "https://api.example.com"
    check("a var already naming the BACKEND root is used verbatim, no /api added",
          im.push_url("") == "https://api.example.com/indiamart/push/abc123")

    os.environ["INDIAMART_PUSH_BASE_URL"] = "https://custom.example.com/x"
    check("an explicit override beats everything",
          im.push_url("") == "https://custom.example.com/x/indiamart/push/abc123")

    for key in ("INDIAMART_PUSH_BASE_URL", "PUBLIC_BACKEND_URL", "BASE_URL"):
        os.environ.pop(key, None)
    check("with nothing configured it falls back to the request (dev only)",
          im.push_url("http://127.0.0.1:8000/")
          == "http://127.0.0.1:8000/indiamart/push/abc123")

    im.push_identifier = lambda: ""
    check("no connection yet means no URL, rather than a URL with a blank secret",
          im.push_url("https://mtmdash.com/api") == "")
    im.push_identifier = real_identifier

    print("\n9 — the status vocabulary the tab and the API agree on")
    check("'new' is the state an untouched lead sits in",
          im.STATUS_NEW == "new" and im.LEAD_STATUSES[0] == "new")
    check("every IndiaMART enquiry type has a readable label",
          set(im.QUERY_TYPE_LABELS) == {"W", "B", "P", "BIZ", "WA"})

    print(f"\n{'=' * 58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
