"""
tests/test_calling.py
─────────────────────
FULLY LOCAL checks on the Calling module. No MySQL, no network, no WhatsApp, no
LLM — an in-memory SQLite stands in for the `calls` table so the ACTUAL SQL in
services/calling/store.py runs rather than being mocked.

What is pinned here is the short list of things whose failure is either invisible
or expensive:

  1. FIRST ANSWER WINS. The backend runs `gunicorn --workers 2`, so two staff
     devices WILL press Accept in the same millisecond on two different workers.
     The entire race protection is one conditional UPDATE and its rowcount. If
     that guard is ever dropped, two people answer the same call and nothing in
     the UI says so.

  2. TAKEOVER IS THE SAME RACE. Two staff can click TAKE OVER at once; exactly
     one must win, and the AI must stop for good.

  3. SILENCE IS NOT DECLINE. Silencing one device must leave the call ringing
     everywhere else. Confusing the two hangs up on a customer.

  4. THE AI NEVER INVENTS. Two rules that cost real money and trust: a shipment
     with no courier response must NOT produce a location, and a WhatsApp that
     did not leave must NOT be reported as sent.

  5. LATENCY IS MEASURED, NOT ESTIMATED. An empty sample set reports None, never
     a plausible-looking number.

Run: python tests/test_calling.py
"""

import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# database.py builds a MySQL engine at import time from .env; it never connects
# unless a session is used, and this test never opens a MySQL one.
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.calling import store


# ── SQLite stand-in for the `calls` table ─────────────────────────────────────

_SQLITE_CALLS = """
CREATE TABLE calls (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    caller_number TEXT,
    created_at TIMESTAMP,
    ai_started_at TIMESTAMP,
    human_requested_at TIMESTAMP,
    human_answered_at TIMESTAMP,
    ended_at TIMESTAMP,
    duration_sec INTEGER,
    answered_by TEXT,
    updated_at TIMESTAMP
)
"""


def sqlite_store(initial_status):
    """Point store.SessionLocal at an in-memory SQLite holding one call.

    The real UPDATE statement from store.transition() is executed — the point of
    the test is the statement, not a stub of it."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Session = sessionmaker(bind=engine)
    with engine.begin() as conn:
        conn.execute(text(_SQLITE_CALLS))
        conn.execute(
            text(
                "INSERT INTO calls (id, status, caller_number, created_at, updated_at) "
                "VALUES ('c1', :st, '919876543210', :now, :now)"
            ),
            {"st": initial_status, "now": datetime.now()},
        )
    store.SessionLocal = Session
    store._schema_ready = True   # the SQLite table is already there
    return Session


def status_of(Session):
    with Session() as db:
        return db.execute(text("SELECT status FROM calls WHERE id = 'c1'")).scalar()


# ── 1. First answer wins ──────────────────────────────────────────────────────

def test_first_answer_wins():
    """Three devices answer a ringing call. Exactly one may succeed."""
    Session = sqlite_store(store.HUMAN_RINGING)

    results = [
        store.transition("c1", store.HUMAN_ACTIVE, frm=[store.HUMAN_RINGING])
        for _ in range(3)
    ]

    assert results.count(True) == 1, f"expected exactly one winner, got {results}"
    assert results[0] is True, "the first caller should be the winner"
    assert status_of(Session) == store.HUMAN_ACTIVE
    assert store.transition("c1", store.HUMAN_ACTIVE, frm=[store.HUMAN_RINGING]) is False, (
        "a late answer must be refused even after the call is already answered"
    )


def test_takeover_is_single_winner():
    """Two staff take over the same AI call. One wins; the AI is off for good."""
    Session = sqlite_store(store.AI_ACTIVE)

    first = store.transition("c1", store.HUMAN_ACTIVE, frm=[store.AI_ACTIVE, store.HUMAN_RINGING])
    second = store.transition("c1", store.HUMAN_ACTIVE, frm=[store.AI_ACTIVE, store.HUMAN_RINGING])

    assert first is True and second is False, "takeover must be single-winner"
    assert status_of(Session) == store.HUMAN_ACTIVE
    # /say only runs the agent while status is AI_ACTIVE, so this IS "the AI
    # stopped" — there is no second switch that could be left on.
    assert status_of(Session) != store.AI_ACTIVE


def test_transition_refuses_a_wrong_source_state():
    """A call that is still INCOMING cannot jump to HUMAN_ACTIVE."""
    Session = sqlite_store(store.INCOMING)
    assert store.transition("c1", store.HUMAN_ACTIVE, frm=[store.HUMAN_RINGING]) is False
    assert status_of(Session) == store.INCOMING


def test_transition_records_the_stage_timestamp():
    """Stage timings are written by the transition itself, so the latency numbers
    cannot drift from the state they describe."""
    Session = sqlite_store(store.INCOMING)
    assert store.transition("c1", store.AI_ANSWERING, frm=[store.INCOMING]) is True
    with Session() as db:
        started = db.execute(text("SELECT ai_started_at FROM calls WHERE id = 'c1'")).scalar()
    assert started is not None, "ai_started_at must be stamped by the transition"


# ── 2. The state machine itself ───────────────────────────────────────────────

def test_state_machine_is_closed_and_terminal_states_are_sinks():
    known = set(store.ALLOWED)
    for state, targets in store.ALLOWED.items():
        unknown = targets - known
        assert not unknown, f"{state} can reach undeclared state(s) {unknown}"
    for state in store.TERMINAL:
        assert store.ALLOWED[state] == set(), f"{state} is terminal but has exits"
    # Every non-terminal state must have a way to end, or a call could get stuck
    # open forever with a customer on the line.
    for state, targets in store.ALLOWED.items():
        if state in store.TERMINAL:
            continue
        assert targets & store.TERMINAL, f"{state} cannot reach any terminal state"


def test_ai_path_and_human_path_both_exist():
    assert store.AI_ACTIVE in store.ALLOWED[store.AI_ANSWERING]
    assert store.HUMAN_ACTIVE in store.ALLOWED[store.AI_ACTIVE], "takeover path missing"
    assert store.HUMAN_RINGING in store.ALLOWED[store.HUMAN_REQUESTED]
    assert store.HUMAN_ACTIVE in store.ALLOWED[store.HUMAN_RINGING]


# ── 3. Silence is not decline ─────────────────────────────────────────────────

def test_silence_is_local_and_decline_is_per_device(monkeypatch):
    """device_call_state folds the event log. Silencing device A must leave B
    ringing — the whole point of separating SILENCE from DECLINE."""
    events = [
        {"event_type": "call.device_ringing", "device_id": "A", "meta": {}},
        {"event_type": "call.device_ringing", "device_id": "B", "meta": {}},
        {"event_type": "call.device_silenced", "device_id": "A", "meta": {}},
    ]
    monkeypatch(events)
    state = store.device_call_state("c1")
    assert state == {"A": "silenced", "B": "ringing"}

    events.append({"event_type": "call.device_declined", "device_id": "B", "meta": {}})
    assert store.device_call_state("c1")["B"] == "declined"

    # A later answer wins over an earlier silence on the same device — a staffer
    # who silenced the ringtone can still pick the call up.
    events.append({"event_type": "call.device_answered", "device_id": "A", "meta": {}})
    assert store.device_call_state("c1")["A"] == "answered"


# ── 4. The AI never invents ───────────────────────────────────────────────────

def test_untracked_shipment_never_produces_a_location():
    """An order with an AWB whose courier did not answer must carry an explicit
    'unavailable' and NO location. Inventing one is the single worst thing this
    feature could do."""
    from services.calling.agent import _order_brief

    order = {
        "order_id": "MTM123", "payment_status": "paid", "delivery_status": "SHIPPED",
        "total_amount": 2500, "created_at": "2026-08-01", "awb_number": "AWB999",
        "courier_partner": "ekart",
    }
    brief = _order_brief(order, None)          # courier API returned nothing

    assert brief["shipment_status"] == "TRACKING_UNAVAILABLE"
    assert "last_location" not in brief, "a location must not be fabricated"
    assert "temporarily unavailable" in brief["_instruction"]
    # The customer still gets something real: the carrier's own tracking page,
    # and the RIGHT carrier — an Ekart AWB on Delhivery's site is a dead page.
    assert brief["courier"] == "Ekart"
    assert "ekartlogistics" in brief["tracking_link"]


def test_a_skipped_whatsapp_send_is_not_reported_as_sent():
    """send_template_message returns {"status": "skipped"} instead of raising when
    credentials are missing. Treating that as success would have the AI tell a
    customer it sent something that never left."""
    import asyncio

    from services.calling import adapters

    async def fake_send(**_):
        return {"status": "skipped", "reason": "credentials_missing"}

    import services.whatsapp_service as whatsapp_service
    import routes.chat as chat_routes

    original_send = whatsapp_service.send_shop_now_template
    original_resolve = chat_routes._resolve_catalogue_product
    original_image = chat_routes._shop_now_image_url
    try:
        whatsapp_service.send_shop_now_template = fake_send
        chat_routes._resolve_catalogue_product = lambda **_: _async({"name": "X", "slug": "x", "price_amount": 10})
        chat_routes._shop_now_image_url = lambda _p: _async("https://mtm-store.com/x.jpg")

        result = asyncio.run(
            adapters.WhatsAppAdapter.send_shop_now("919876543210", sku="SKU1")
        )
    finally:
        whatsapp_service.send_shop_now_template = original_send
        chat_routes._resolve_catalogue_product = original_resolve
        chat_routes._shop_now_image_url = original_image

    assert result["sent"] is False, "a skipped send must never be reported as sent"
    assert "credentials" in result["error"]


def _async(value):
    async def _coro():
        return value

    return _coro()


def test_an_invalid_number_is_refused_before_anything_leaves():
    import asyncio

    from services.calling import adapters

    result = asyncio.run(adapters.WhatsAppAdapter.send_shop_now("12345", sku="SKU1"))
    assert result["sent"] is False
    assert "valid" in result["error"].lower()


# ── 5. Latency is measured, never estimated ───────────────────────────────────

def test_percentiles_are_measured_and_absent_when_unmeasured():
    from routes.calling import _stats

    empty = _stats([])
    assert empty["p50"] is None and empty["p95"] is None and empty["samples"] == 0, (
        "with no samples the dashboard must show nothing, not a plausible number"
    )

    values = [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000]
    stats = _stats(values)
    assert stats["samples"] == 10
    assert stats["max"] == 1000
    assert stats["avg"] == 550
    assert stats["p50"] in (500, 600), stats["p50"]
    assert stats["p95"] >= stats["p50"]
    assert stats["p99"] >= stats["p95"]
    assert stats["p99"] <= stats["max"], "a percentile can never exceed the maximum"


# ── 6. The page is reachable ──────────────────────────────────────────────────

def test_calling_page_id_is_registered_and_gated():
    """An activePage value missing from the alias map is not merely ungated — it
    is unreachable, and the nav button reads as dead."""
    from services import access_control

    assert "calling" in access_control.ALL_PAGE_IDS
    assert access_control.ALIAS_TO_PAGE.get("calling") == "calling"
    assert "calling" in access_control.MANAGER_PAGE_IDS
    assert "calling" not in access_control.ADMIN_PAGE_IDS, (
        "calling is manager-and-above: it sends WhatsApp in the store's name and "
        "its recordings carry customer conversations"
    )
    super_admin = access_control.access_from_metadata({"role": "superadmin"})
    assert "calling" in super_admin["allowed_pages"]


def test_create_order_is_not_armed_by_default():
    """The order adapter exists and works; arming it is an operator's decision,
    not a deploy's."""
    from services.calling.agent import DEFAULT_AGENT, TOOL_SCHEMAS

    assert "create_order" in TOOL_SCHEMAS, "the capability must exist"
    assert "create_order" not in DEFAULT_AGENT["enabled_tools"], (
        "placing a real billable order from a voice call must be opt-in"
    )


# ── 7. Indian language support ─────────────────────────────────────

def test_every_resolvable_language_has_a_voice_locale():
    """The Telugu bug, in voice form: a language code with no locale would silently
    drop the caller back to English — the exact failure services/language.py exists
    to prevent, so it gets the same assertion here."""
    from services import language
    from services.calling.agent import VOICE_LOCALES, voice_locale

    for code in language.NAMES:
        resolved = language.reply_language(code)
        assert resolved in VOICE_LOCALES, (
            f"{code} answers in {resolved!r}, which has no browser voice locale"
        )
        assert voice_locale(code).endswith(("-IN", "-NP")), voice_locale(code)

    # The redirects language.py already makes must carry through to the voice, or
    # a Konkani caller would be answered in Marathi text but spoken to in English.
    assert voice_locale("kok") == voice_locale("mr"), "Konkani must speak as Marathi"
    assert voice_locale("ks") == voice_locale("ur"), "Kashmiri must speak as Urdu"
    assert voice_locale("sat") == voice_locale("hi"), "Santali must speak as Hindi"


def test_language_is_sticky_across_short_replies():
    """On a phone people answer 'ok' and 'haan'. Those are script-less and detect
    as English; taking each turn at face value would throw a Marathi caller back
    into English mid-conversation."""
    from services.calling.agent import resolve_language

    assert resolve_language("मला हे हवे आहे", None) == "mr", "opening line sets the language"
    assert resolve_language("ok", "mr") == "mr", "a short English-looking reply must not reset it"
    assert resolve_language("yes please", "mr") == "mr"
    # A genuine switch is still a switch — this is evidence, not absence of it.
    assert resolve_language("எனக்கு வேண்டும்", "mr") == "ta", "a real language change must win"
    assert resolve_language("hello", None) == "en", "no history, no script → English"


# ── 8. A caller must never hear JSON ──────────────────────────────────────────

def test_the_order_json_block_is_never_spoken_aloud():
    """Aria's Core Rules tell her to emit a finished order as a ```json block —
    chat parses it, but on a call the model does the same thing and the caller
    would be READ the JSON. It has to be stripped whether or not ordering is armed."""
    from services.calling.agent import _strip_order_block

    reply = (
        "Great, here is your order.\n"
        '```json\n{"name": "Ravi", "sku": "MFS110", "quantity": 2}\n```\n'
        "Shall I confirm?"
    )
    spoken = _strip_order_block(reply)
    assert "json" not in spoken.lower() and "{" not in spoken, spoken
    assert "Great, here is your order." in spoken and "Shall I confirm?" in spoken
    # A normal reply must survive untouched.
    assert _strip_order_block("Your order is on the way.") == "Your order is on the way."


def test_ordering_by_voice_is_refused_while_the_tool_is_disabled():
    """One switch governs voice ordering however the model chooses to express it —
    a JSON block must not be a way around the disabled tool."""
    from services.calling import agent

    assert "create_order" not in agent.DEFAULT_AGENT["enabled_tools"]
    call = {"id": "t", "caller_number": "919999999999"}
    reply = 'Done.\n```json\n{"name":"R","sku":"X","quantity":1}\n```'
    spoken, note = agent._handle_order_block(call, reply, [])
    assert "{" not in spoken, "the block must be stripped"
    assert "not switched on" in note, note


def test_a_failed_order_is_never_reported_as_placed():
    from services.calling.agent import _spoken_order_confirmation

    fail = _spoken_order_confirmation({"success": False, "message": "Missing pincode"})
    assert "placed" not in fail.lower() and "Missing pincode" in fail

    ok = _spoken_order_confirmation({"success": True, "order_id": "MTM9", "total": 4398})
    assert "MTM9" in ok and "4,398" in ok, ok


# ── 9. A media leg is not a call ──────────────────────────────────────────────

def test_media_legs_never_start_a_call():
    """The runaway-loop guard.

    An externalMedia channel enters Stasis exactly like an inbound call. Treated
    as one it got a call row, a bridge, and its own externalMedia leg — which did
    the same again. 223 channels in minutes on production. This is the assertion
    that would have caught it."""
    from services.calling.asterisk import is_media_leg

    for name in ("AudioSocket/192.168.1.60:9092-46bb620e", "UnicastRTP/192.168.1.60:4000",
                 "Snoop/PJSIP-1001-00000001", "Recorder/ARI-00000003;2",
                 "Announcer/ARI-00000001;1"):
        assert is_media_leg(name), name

    # Real telephony channels must still be able to start one.
    for name in ("PJSIP/1001-00000002", "PJSIP/simgw01-0000000a", "Local/9919876543210@from-internal-1;2"):
        assert not is_media_leg(name), name

    assert not is_media_leg("") and not is_media_leg(None)


# ── Runner ────────────────────────────────────────────────────────────────────

def _monkeypatch_events(events):
    store.events = lambda call_id, after_id=0, limit=500: events


if __name__ == "__main__":
    original_events = store.events
    original_session = store.SessionLocal

    passed = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        store.SessionLocal = original_session
        store.events = original_events
        if fn.__code__.co_argcount == 1:
            fn(_monkeypatch_events)
        else:
            fn()
        print(f"  ✓ {name}")
        passed += 1

    store.events = original_events
    store.SessionLocal = original_session
    print(f"\n{passed} calling checks passed.")
