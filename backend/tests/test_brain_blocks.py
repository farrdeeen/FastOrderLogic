"""
tests/test_brain_blocks.py
──────────────────────────
FULLY LOCAL checks on the editable prompt-block registry. No DB, no LLM: the
brain_db layer is stubbed, so this runs anywhere.

Covers the two things most likely to break silently:

  1. REENTRANCY. Every writer in core_rules / brain_settings holds a module lock
     across a read-modify-write, and the read half re-takes that lock to publish
     the refreshed cache. With a plain threading.Lock that deadlocks — but ONLY
     on the cache-miss path, which is reached only when another worker has
     changed the brain. It therefore passes every single-process test and hangs
     the Save button in production. The locks must stay RLocks.

  2. DEFAULTS. With no admin overrides the assembled prompt must equal
     _BASE_SYSTEM_PROMPT byte for byte, and no registered block may have empty
     default text (an empty helper-LLM prompt would break intent routing).

Run:  backend$ venv/bin/python tests/test_brain_blocks.py
"""

import sys
import threading
import types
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


# ── Stub brain_db: an in-memory config store with a bumpable version ──────────
_store: dict[str, str] = {}
_version = [0]

stub = types.ModuleType("services.brain_db")
stub.VERSION_KEY = "version"
stub.TRAINING_DOC_KEY = "training_doc"
stub.ensure_schema = lambda: True
stub.is_available = lambda: True
stub.current_version = lambda: _version[0]
stub.bump_version = lambda: (_version.__setitem__(0, _version[0] + 1), _version[0])[1]
stub.get_config = lambda k, d="": _store.get(k, d)


def _set_config(k, v, bump=True):
    _store[k] = v
    if bump:
        stub.bump_version()
    return True


stub.set_config = _set_config
stub.get_json = lambda k, default=None: (__import__("json").loads(_store[k]) if k in _store else default)
stub.set_json = lambda k, v, bump=True: _set_config(k, __import__("json").dumps(v), bump)
sys.modules["services.brain_db"] = stub

from services import brain_settings as bset  # noqa: E402
from services import core_rules as cr  # noqa: E402


def run_write_path(name: str, warm, force_cache_miss, call) -> bool:
    """A writer must finish even when the cached version is stale — the exact
    condition another worker's edit creates."""
    warm()
    stub.bump_version()
    force_cache_miss()
    done = threading.Event()

    def go():
        try:
            call()
        finally:
            done.set()

    t = threading.Thread(target=go, daemon=True)
    t.start()
    return done.wait(8)


def run():
    print("── Lock reentrancy (Save button hangs if this regresses) ──")
    check("locks are reentrant",
          type(cr._lock).__name__ == "RLock" and type(bset._lock).__name__ == "RLock",
          f"core_rules={type(cr._lock).__name__} brain_settings={type(bset._lock).__name__}")

    for label, mod, attr, call in (
        ("core_rules.set_block", cr, "_overrides_version",
         lambda: cr.set_block("dir_payment_nudge", text="probe")),
        ("core_rules.reset_block", cr, "_overrides_version",
         lambda: cr.reset_block("dir_payment_nudge")),
        ("core_rules.add_block", cr, "_overrides_version",
         lambda: cr.add_block("probe", "probe text")),
        ("core_rules.reset_all", cr, "_overrides_version", cr.reset_all),
        ("brain_settings.update_settings", bset, "_cache_version",
         lambda: bset.update_settings({"knowledge_k": 5})),
        ("brain_settings.reset_settings", bset, "_cache_version", bset.reset_settings),
    ):
        warm = cr.get_blocks if mod is cr else bset.get_settings
        ok = run_write_path(label, warm, lambda m=mod, a=attr: setattr(m, a, -999), call)
        check(f"{label} completes with a stale cache", ok, "DEADLOCK")

    print("\n── Defaults ──")
    _store.clear()
    stub.bump_version()
    from services.ai_service import _BASE_SYSTEM_PROMPT
    check("no overrides → prompt is the base prompt verbatim",
          cr.assemble_core_prompt() == _BASE_SYSTEM_PROMPT)

    blocks = cr.get_blocks()
    check("every registered block has default text",
          all((b["text"] or "").strip() for b in blocks),
          str([b["id"] for b in blocks if not (b["text"] or "").strip()]))
    check("helper-LLM prompts are required (cannot be switched off)",
          all(b["required"] for b in blocks if b["kind"] == cr.KIND_MACHINERY))

    cr.set_block("sys_classifier", enabled=False)
    check("switching off a required block is refused",
          cr.get_block("sys_classifier")["enabled"] is True)

    cr.set_block("dir_support_handoff", enabled=False)
    check("a disabled directive yields empty text",
          cr.text_for("dir_support_handoff") == "")
    cr.reset_all()

    print("\n── Prompt composition ──")
    check("directives are NOT joined into the system prompt",
          cr.text_for("dir_dispatch_ack") not in cr.assemble_core_prompt())
    check("language directive substitutes its placeholder",
          "Hindi" in cr.text_for("dir_language", language="Hindi"))
    check("a bad placeholder does not raise",
          isinstance(cr.text_for("dir_language"), str))

    print("\n── Wholesale Agent branch ──")
    from services import wholesale_agent as wsa

    branch = [b for b in cr.get_blocks() if b["group"] == cr.GROUP_WHOLESALE]
    check("branch has its own blocks", len(branch) >= 3, str(len(branch)))
    check("branch blocks are situational, not always-on",
          all(b["kind"] == cr.KIND_DIRECTIVE for b in branch))
    check("branch is NOT joined into the base prompt",
          all(b["text"] not in cr.assemble_core_prompt() for b in branch))

    # The ladder: max+delivery → max+free delivery → concessions → floor, never below.
    band = {"min_price": 1590.0, "max_price": 1650.0, "delivery_cost": 120.0,
            "moq": 10, "product_name": "X", "product_id": 1}
    rungs = [wsa.offer_for_stage(band, s) for s in range(8)]
    check("rung 0 = max price + real delivery",
          rungs[0]["unit_price"] == 1650.0 and not rungs[0]["free_delivery"])
    check("rung 1 = max price + free delivery",
          rungs[1]["unit_price"] == 1650.0 and rungs[1]["free_delivery"])
    check("price never rises between rungs",
          all(rungs[i]["unit_price"] >= rungs[i + 1]["unit_price"] for i in range(len(rungs) - 1)))
    check("price NEVER goes below the floor",
          all(r["unit_price"] >= band["min_price"] for r in rungs),
          str([r["unit_price"] for r in rungs]))
    check("ladder ends exactly on the floor and stops",
          rungs[-1]["unit_price"] == band["min_price"] and rungs[-1]["is_final"])

    degenerate = [wsa.offer_for_stage({**band, "min_price": 1650.0}, s) for s in range(6)]
    check("min == max never produces a cut",
          all(r["unit_price"] == 1650.0 for r in degenerate))

    # The floor is the number that decides whether the deal makes money. It must
    # never be in the text handed to the model — a prompt cannot keep a secret.
    import services.wholesale_agent as m
    state = {"sku": "", "qty": 0, "stage": 0}
    real_band, real_get, real_set = m.price_band, m.get_state, m.set_state
    m.price_band = lambda db, sku, qty: band
    m.get_state = lambda db, sid: dict(state)
    m.set_state = (lambda db, sid, sku, qty, stage, unit_price=0.0, free_delivery=False:
                   state.update(sku=sku, qty=qty, stage=stage))
    # build_context() is now facts + ONE rung line: the "HOW TO NEGOTIATE"
    # paragraph it used to append was a hardcoded restatement of the editable
    # "Wholesale — How to negotiate" rule, so editing that rule changed nothing.
    # With it gone the whole block is checkable, not just the half above it.
    leaks = []
    for _ in range(6):
        ctx = m.build_context(None, 1, "SKU", 10, "X", advance=True)
        facts = ctx
        at_floor = "FINAL price" in ctx
        for token in ("1590", "1,590", "minimum", "maximum", "price band", "price range", "floor"):
            numeric = token.replace(",", "").isdigit()
            # The floor as a NUMBER is fine once the ladder has reached it — that
            # is simply the price being quoted. Before then, and for every
            # band-revealing word, it must be absent.
            if token.lower() in facts.lower() and not (numeric and at_floor):
                leaks.append(token)
    m.price_band, m.get_state, m.set_state = real_band, real_get, real_set
    check("the floor never leaks into the facts given to the model",
          not leaks, str(sorted(set(leaks))))

    # A slab with no spread is "final" from its opening quote. It must still read
    # as an opening quote — the old if/elif chain tested stage BEFORE is_final,
    # and flattening that order would tell a first-time buyer "this is my FINAL
    # price, I cannot move" before any negotiation happened.
    m.price_band = lambda db, sku, qty: {**band, "max_price": 1590.0}
    m.get_state = lambda db, sid: {"sku": "SKU", "qty": 10, "stage": 0}
    m.set_state = lambda db, sid, sku, qty, stage, unit_price=0.0, free_delivery=False: None
    flat = m.build_context(None, 1, "SKU", 10, "X")
    m.price_band, m.get_state, m.set_state = real_band, real_get, real_set
    check("a no-spread slab still opens as an opening quote",
          "opening quote" in flat and "FINAL price" not in flat)

    # ── Regression: live session 38 sat at the max price for six turns ─────────
    # Two bugs cancelled into "the ladder never moves". evaluate_entry() checked
    # "negotiation in progress" BEFORE the quantity in the message, so "40 pcs
    # lelunga, kuch kam kijiye" was discarded; and build_context() keyed the rung
    # on (sku, qty) exactly, so a quantity that DID get through reset the ladder to
    # the opening price. The buyer asked for ₹2,250 on a band whose floor is
    # ₹2,212 — a closeable deal, lost to a stuck quote.
    SKU_A, SKU_B = "A-43", "B-137"
    bands = {
        (SKU_A, 10): {"moq": 10, "min_price": 2212.0, "max_price": 2275.0,
                      "delivery_cost": 90.0, "product_name": "Mantra L1"},
        (SKU_A, 50): {"moq": 50, "min_price": 2200.0, "max_price": 2250.0,
                      "delivery_cost": 90.0, "product_name": "Mantra L1"},
        (SKU_B, 10): {"moq": 10, "min_price": 1590.0, "max_price": 1650.0,
                      "delivery_cost": 90.0, "product_name": "Other"},
    }

    def _band_for(db, sku, qty):
        best = None
        for (s, moq), b in bands.items():
            if s == sku and qty >= moq and (best is None or moq > best["moq"]):
                best = b
        return best

    st = {"sku": "", "qty": 0, "stage": 0}
    real = (m.price_band, m.get_state, m.set_state, m.entry_moq,
            m.is_marked_wholesaler, m.qty_threshold)
    m.price_band = _band_for
    m.get_state = lambda db, sid: dict(st)
    m.set_state = (lambda db, sid, sku, qty, stage, unit_price=0.0, free_delivery=False:
        st.update(sku=sku, qty=qty, stage=stage))
    m.entry_moq = lambda db, sku: 10
    m.is_marked_wholesaler = lambda db, phone: True
    m.qty_threshold = lambda: 10

    # (message resolves to, quantity the understander found). Turn 2 is the killer:
    # a bare haggle naming no product, which semantic search answered with SKU_B.
    # Every turn after the first is a push-back; refers_current is False on all of
    # them (the worst case) so the push-back flag alone has to hold the deal.
    turns = [(SKU_A, 30), (SKU_B, None), (SKU_B, None), (SKU_A, 30), (SKU_A, 40), (SKU_B, None)]
    current, quotes = {"sku": ""}, []
    for i, (resolves_to, msg_qty) in enumerate(turns):
        pushback = i > 0
        sku = (resolves_to if m.switches_product(bool(st["sku"]), msg_qty, False, pushback)
               else (current["sku"] or resolves_to))
        dec = m.evaluate_entry(None, 38, "9312347643", sku, msg_qty=msg_qty)
        if not dec["enter"]:
            continue
        ctx = m.build_context(None, 38, sku, dec["qty"], "", advance=pushback)
        current["sku"] = sku
        unit = float(next(l for l in ctx.splitlines() if l.startswith("- Price:"))
                     .split("₹")[1].split(" ")[0].replace(",", ""))
        quotes.append((sku, dec["qty"], unit))
    m.price_band, m.get_state, m.set_state, m.entry_moq, \
        m.is_marked_wholesaler, m.qty_threshold = real

    check("a bare haggle never switches the product being negotiated",
          all(s == SKU_A for s, _, _ in quotes), str([s for s, _, _ in quotes]))
    check("a quantity stated mid-negotiation is honoured",
          [q for _, q, _ in quotes] == [30, 30, 30, 30, 40, 40],
          str([q for _, q, _ in quotes]))
    check("the quoted price never rises during a negotiation",
          all(quotes[i][2] >= quotes[i + 1][2] for i in range(len(quotes) - 1)),
          str([u for _, _, u in quotes]))
    check("the ladder actually leaves the maximum",
          quotes[-1][2] < 2275.0, str([u for _, _, u in quotes]))
    check("the ladder reaches the floor and never breaches it",
          quotes[-1][2] == 2212.0 and all(u >= 2212.0 for _, _, u in quotes),
          str([u for _, _, u in quotes]))

    # If the price book is mis-entered so the BIGGER slab is dearer, the two rules
    # collide: hold the smaller quantity's price, or respect the bigger slab's
    # floor? The floor wins — selling under it loses real money — but the clamp
    # still gives back everything above the floor rather than quoting the raw rung.
    bad = {(SKU_A, 10): dict(bands[(SKU_A, 10)]),
           (SKU_A, 50): {"moq": 50, "min_price": 2300.0, "max_price": 2400.0,
                         "delivery_cost": 90.0, "product_name": "Mantra L1"}}
    st2 = {"sku": SKU_A, "qty": 10, "stage": 2}
    real2 = (m.price_band, m.get_state, m.set_state)
    m.price_band = lambda db, sku, qty: (
        bad[(SKU_A, 50)] if qty >= 50 else bad[(SKU_A, 10)])
    m.get_state = lambda db, sid: dict(st2)
    m.set_state = lambda db, sid, sku, qty, stage, unit_price=0.0, free_delivery=False: None
    ctx = m.build_context(None, 38, SKU_A, 60, "")
    m.price_band, m.get_state, m.set_state = real2
    raised = float(next(l for l in ctx.splitlines() if l.startswith("- Price:"))
                   .split("₹")[1].split(" ")[0].replace(",", ""))
    check("a mis-entered dearer slab is clamped to its floor, not the raw rung",
          raised == 2300.0, f"quoted {raised}, expected the 2300 floor (raw rung would be 2367)")

    # ── Regression: the negotiated price has to reach the INVOICE ─────────────
    # The ladder settled a price in chat and place_ai_order billed the catalogue
    # single-piece price anyway, so the customer saw one number in the chat and a
    # higher one on the payment link.
    row = {"sku": "", "qty": 0, "stage": 0, "unit_price": 0.0, "free_delivery": False}
    real3 = (m.price_band, m.get_state, m.set_state, m.ensure_columns)
    m.price_band = lambda db, sku, qty: (
        None if sku != SKU_A or qty < 10 else
        (bands[(SKU_A, 50)] if qty >= 50 else bands[(SKU_A, 10)]))
    m.get_state = lambda db, sid: dict(row)
    m.set_state = (lambda db, sid, sku, qty, stage, unit_price=0.0, free_delivery=False:
                   row.update(sku=sku, qty=qty, stage=stage,
                              unit_price=unit_price, free_delivery=free_delivery))
    m.ensure_columns = lambda db: None
    for _ in range(5):                       # haggle down to the floor
        m.build_context(None, 38, SKU_A, 40, "Mantra L1", advance=True)
    agreed = row["unit_price"]
    settled = m.settled_price(None, 38, SKU_A, 40)
    fewer = m.settled_price(None, 38, SKU_A, 10)
    tiny = m.settled_price(None, 38, SKU_A, 2)
    other = m.settled_price(None, 38, "SOME-OTHER-SKU", 40)
    row.update(sku="", qty=0, stage=0, unit_price=0.0, free_delivery=False)
    none_negotiated = m.settled_price(None, 38, SKU_A, 40)
    m.price_band, m.get_state, m.set_state, m.ensure_columns = real3

    check("the quoted price is recorded, not re-derived from the rung",
          agreed == 2212.0, str(agreed))
    check("the order bills the negotiated price",
          settled and settled["unit_price"] == 2212.0, str(settled))
    check("a delivery concession survives to the invoice",
          settled and settled["free_delivery"] is True, str(settled))
    # Otherwise "negotiate 100, order 10" is a standing discount anyone can farm.
    check("ordering fewer pieces lifts the price to that slab's floor",
          fewer and fewer["unit_price"] == 2212.0, str(fewer))
    check("below every slab the order falls back to retail", tiny is None, str(tiny))
    check("a different product never inherits the negotiated price", other is None, str(other))
    check("a chat that never negotiated is unaffected", none_negotiated is None)

    # And the order path itself must honour it — assert on what reaches the INSERT.
    from services import ai_order_service as aos

    class _R:
        def __init__(s, rows=None):
            s._rows, s.rowcount, s.lastrowid = rows or [], 1, 1

        def mappings(s):
            return s

        def first(s):
            return s._rows[0] if s._rows else None

        def fetchall(s):
            return s._rows

        def fetchone(s):
            return s._rows[0] if s._rows else None

    grabbed = {}

    class _DB:
        def execute(s, stmt, params=None):
            if "INSERT INTO orders" in str(stmt):
                grabbed["order"] = dict(params or {})
            return _R()

        def commit(s):
            pass

        def rollback(s):
            pass

    real4 = (aos._fetch_product_by_sku, aos.get_product_addons,
             aos._get_or_create_offline_customer, aos._find_or_create_address,
             aos._generate_order_id)
    aos._fetch_product_by_sku = lambda sku, db: {
        "product_id": 43, "name": "Mantra L1", "sku": SKU_A,
        "price": 2500.0, "sale_price": 0, "delivery_cost": 90.0}
    aos.get_product_addons = lambda sku, db: {"variants": [], "combos": []}
    aos._get_or_create_offline_customer = lambda *a, **k: 1
    aos._find_or_create_address = lambda *a, **k: 1
    aos._generate_order_id = lambda db, cid: "AI-TEST1"
    order = {"name": "Ravi", "mobile": "9312347643", "address": "12 MG Road",
             "city": "Pune", "state": "Maharashtra", "pincode": "411001",
             "product_name": "Mantra L1", "sku": SKU_A, "quantity": 40}
    grabbed.clear()
    retail_res = aos.place_ai_order(dict(order), _DB())
    retail_row = dict(grabbed.get("order") or {})
    grabbed.clear()
    ws_res = aos.place_ai_order(dict(order), _DB(),
                                wholesale={"sku": SKU_A, "unit_price": 2212.0, "free_delivery": True})
    ws_row = dict(grabbed.get("order") or {})
    grabbed.clear()
    mismatch_res = aos.place_ai_order(dict(order), _DB(),
                                      wholesale={"sku": "OTHER", "unit_price": 100.0, "free_delivery": True})
    (aos._fetch_product_by_sku, aos.get_product_addons,
     aos._get_or_create_offline_customer, aos._find_or_create_address,
     aos._generate_order_id) = real4

    check("a retail order still bills the catalogue price",
          retail_res.get("unit_price") == 2500.0
          and float(retail_row.get("total_amount", 0)) == 2500 * 40 + 90,
          f"{retail_res.get('unit_price')} / {retail_row.get('total_amount')}")
    check("a wholesale order bills the negotiated price end to end",
          ws_res.get("unit_price") == 2212.0
          and float(ws_row.get("subtotal", 0)) == 2212.0 * 40,
          f"{ws_res.get('unit_price')} / {ws_row.get('subtotal')}")
    check("free delivery zeroes the delivery charge on the order row",
          float(ws_row.get("total_amount", 0)) == 2212.0 * 40, str(ws_row.get("total_amount")))
    check("GST is charged on the negotiated subtotal",
          abs(float(ws_row.get("gst", 0)) - 2212.0 * 40 * 0.18) < 0.01, str(ws_row.get("gst")))
    check("a negotiation for another product never leaks into this order",
          mismatch_res.get("unit_price") == 2500.0, str(mismatch_res.get("unit_price")))

    print("\n── Customer Memory branch ──")
    cr.reset_all()
    cm = [b for b in cr.get_blocks() if b["group"] == cr.GROUP_CUSTOMER]
    check("customer-memory rules are registered", len(cm) >= 10, str(len(cm)))
    check("customer-memory rules are situational, not always-on",
          all(b["kind"] == cr.KIND_DIRECTIVE for b in cm))
    check("customer-memory rules are NOT joined into the base prompt",
          all(b["text"] not in cr.assemble_core_prompt() for b in cm))
    check("the record header cannot be switched off",
          cr.get_block("cm_header")["required"] is True)

    from services import customer_rag as crag
    check("a live customer line reads its rule from the store",
          crag._rule("cm_pending_order") == cr.text_for("cm_pending_order"))
    check("a fact keeps its rule appended",
          crag._join_fact("- HAS A PENDING ORDER AI-1 (payment pending).", "Do NOT place a new order.")
          == "- HAS A PENDING ORDER AI-1 (payment pending). Do NOT place a new order.")
    check("a switched-off rule leaves the bare fact, with no trailing space",
          crag._join_fact("- HAS A PENDING ORDER AI-1 (payment pending).", "")
          == "- HAS A PENDING ORDER AI-1 (payment pending).")

    print("\n── Adding a rule to a branch ──")
    cr.reset_all()
    core_rule = cr.add_block("Core", "Never promise same-day delivery.")
    ws_rule = cr.add_block("WS", "Ask what monthly volume they expect.", group=cr.GROUP_WHOLESALE)
    cm_rule = cr.add_block("CM", "Use only their first name.", group=cr.GROUP_CUSTOMER)
    check("a rule can be filed under each addable branch",
          [core_rule["group"], ws_rule["group"], cm_rule["group"]]
          == [cr.GROUP_CUSTOM, cr.GROUP_WHOLESALE, cr.GROUP_CUSTOMER])
    check("an unknown group is refused", cr.add_block("x", "y", group="Products") is None)
    check("only a CORE custom rule joins the always-on prompt",
          core_rule["kind"] == cr.KIND_PROMPT
          and ws_rule["kind"] == cr.KIND_DIRECTIVE and cm_rule["kind"] == cr.KIND_DIRECTIVE)
    prompt = cr.assemble_core_prompt()
    check("the core rule reaches every reply", "Never promise same-day delivery." in prompt)
    check("branch rules stay out of every reply",
          "monthly volume" not in prompt and "first name" not in prompt)
    check("each branch sees its own custom rule",
          cr.custom_texts(cr.GROUP_WHOLESALE) == ["Ask what monthly volume they expect."]
          and cr.custom_texts(cr.GROUP_CUSTOMER) == ["Use only their first name."])
    cr.set_block(cm_rule["id"], enabled=False)
    check("switching a branch rule off removes it from its branch",
          cr.custom_texts(cr.GROUP_CUSTOMER) == [])
    check("a custom rule can be deleted", cr.delete_block(ws_rule["id"]) is True)
    check("a built-in block can NOT be deleted", cr.delete_block("cm_header") is False)

    # Production has one custom rule stored before branches existed. A missing
    # "group" key must keep meaning "the always-on core prompt", or the Store
    # Facts rule silently stops reaching Aria on deploy.
    import json as _json
    blob = _json.loads(_store[cr.CONFIG_KEY])
    blob["__custom__"].append({"id": "custom:legacy", "title": "Store Facts",
                               "text": "Our GST number is 07AAOCM9338C1Z7.", "enabled": True})
    stub.set_json(cr.CONFIG_KEY, blob)
    legacy = cr.get_block("custom:legacy")
    check("a rule stored before branches existed stays a core rule",
          legacy["group"] == cr.GROUP_CUSTOM and legacy["kind"] == cr.KIND_PROMPT)
    check("that legacy rule still reaches every reply",
          "Our GST number is 07AAOCM9338C1Z7." in cr.assemble_core_prompt())
    cr.reset_all()

    print("\n── Wholesale entry (regression: live session 38) ──")
    # Session 38 asked "30 pcs Mantra L1 price ?" and got RETAIL pricing, because
    # the decision keyed off current_product — which still held the PREVIOUS
    # product. Pin every way in, and every way out.
    MANTRA, OTHER = "21-37-84716050-43", "12-48-84713020-89"
    band = {"moq": 10, "min_price": 2212.0, "max_price": 2275.0,
            "delivery_cost": 90.0, "product_name": "Mantra L1", "product_id": 43}
    st = {"sku": "", "qty": 0, "stage": 0}
    marked = [False]
    real = (wsa.price_band, wsa.entry_moq, wsa.get_state, wsa.set_state, wsa.is_marked_wholesaler)
    wsa.price_band = lambda db, sku, qty: band if (sku == MANTRA and qty >= 10) else None
    wsa.entry_moq = lambda db, sku: 10 if sku == MANTRA else 0
    wsa.get_state = lambda db, sid: dict(st)
    wsa.set_state = lambda db, sid, sku, qty, stage: st.update(sku=sku, qty=qty, stage=stage)
    wsa.is_marked_wholesaler = lambda db, phone: marked[0]

    e = lambda **kw: wsa.evaluate_entry(None, 38, "919312347643", **kw)
    check("bulk qty on the product named THIS message enters",
          e(sku=MANTRA, msg_qty=30) == {"enter": True, "qty": 30,
                                        "reason": wsa.REASON_BULK_QTY, "handover": False})
    check("bulk qty as the answer to 'kitne pieces?' enters",
          e(sku=MANTRA, msg_qty=30, qty_is_field_answer=True)["reason"] == wsa.REASON_QTY_ANSWER)
    marked[0] = True
    d = e(sku=MANTRA, msg_qty=None)
    check("a MARKED wholesaler enters with no quantity at all",
          d["enter"] and d["qty"] == 10 and d["reason"] == wsa.REASON_MARKED)
    marked[0] = False
    st.update(sku=MANTRA, qty=30, stage=2)
    check("a haggle with no restated quantity stays in",
          e(sku=MANTRA, msg_qty=None)["reason"] == wsa.REASON_IN_PROGRESS)
    st.update(sku="", qty=0, stage=0)
    check("below the threshold does NOT enter", not e(sku=MANTRA, msg_qty=5)["enter"])
    check("a product with no slab does NOT enter", not e(sku=OTHER, msg_qty=50)["enter"])
    check("no resolved product does NOT enter", not e(sku="", msg_qty=100)["enter"])

    # Bulk quantity with NO price book → a human, never a retail quote and never an
    # improvised bulk rate. The agent has no floor to enforce for this product.
    nopb = e(sku=OTHER, msg_qty=50)
    check("bulk qty with no price book HANDS OVER to a human",
          nopb["handover"] and nopb["qty"] == 50 and nopb["reason"] == wsa.REASON_NO_PRICE_BOOK, str(nopb))
    check("the handover never enters the negotiation", not nopb["enter"])
    check("below the threshold with no price book does NOT hand over",
          not e(sku=OTHER, msg_qty=5)["handover"])
    check("a slab product never hands over", not e(sku=MANTRA, msg_qty=30)["handover"])
    marked[0] = True
    check("a marked wholesaler with NO quantity does not hand over a no-slab product",
          not e(sku=OTHER, msg_qty=None)["handover"])
    marked[0] = False
    check("no resolved product never hands over", not e(sku="", msg_qty=100)["handover"])

    # ── Regression: live session 271 quoted the antenna's ₹600 floor as Mantra's ─
    # The rung moved on EVERY wholesale turn, so "Usi par", a GST answer and two
    # questions about other products walked the antenna (₹600–650) to its floor
    # with no haggle at all. Then "Mantra L1 price ??" could not switch product
    # mid-negotiation, so "10 pc dealer price ??" quoted ₹600 "final" for Mantra.
    marked[0] = True
    check("a stated sub-threshold qty is retail for a MARKED wholesaler",
          not e(sku=MANTRA, msg_qty=2)["enter"])
    st.update(sku=MANTRA, qty=30, stage=2)
    check("a stated sub-threshold qty is retail mid-negotiation",
          not e(sku=MANTRA, msg_qty=2)["enter"])
    st.update(sku="", qty=0, stage=0)
    marked[0] = False
    wsa.price_band, wsa.entry_moq, wsa.get_state, wsa.set_state, wsa.is_marked_wholesaler = real

    check("naming another product mid-negotiation switches to it",
          wsa.switches_product(True, None, refers_current=False, pushback=False))
    check("a bare haggle never switches product",
          not wsa.switches_product(True, None, refers_current=False, pushback=True))
    check("a message about the current product never switches",
          not wsa.switches_product(True, None, refers_current=True, pushback=False))

    antenna = {"moq": 10, "min_price": 600.0, "max_price": 650.0, "delivery_cost": 90.0,
               "product_name": "DaSh Antenna", "product_id": 112}
    row271 = {"sku": "", "qty": 0, "stage": 0, "unit_price": 0.0, "free_delivery": False}
    real4 = (wsa.price_band, wsa.get_state, wsa.set_state)
    wsa.price_band = lambda db, sku, qty: antenna
    wsa.get_state = lambda db, sid: dict(row271)
    wsa.set_state = (lambda db, sid, sku, qty, stage, unit_price=0.0, free_delivery=False:
                     row271.update(sku=sku, qty=qty, stage=stage, unit_price=unit_price,
                                   free_delivery=free_delivery))
    for _ in range(6):                       # six turns, none of them a haggle
        wsa.build_context(None, 271, "ANT", 10, "DaSh Antenna")
    held = dict(row271)
    wsa.build_context(None, 271, "ANT", 10, "DaSh Antenna", advance=True)
    pushed = dict(row271)
    wsa.price_band, wsa.get_state, wsa.set_state = real4
    check("turns that are not a push-back never move the price",
          held["stage"] == 0 and held["unit_price"] == 650.0, str(held))
    check("one push-back moves exactly one rung",
          pushed["stage"] == 1 and pushed["unit_price"] == 650.0 and pushed["free_delivery"],
          str(pushed))

    # A negotiation idle past the TTL is over — the DB says so via `fresh`.
    class _OneRow:
        def __init__(s, row):
            s.row = row
        execute = lambda s, *a, **k: s
        mappings = lambda s: s
        first = lambda s: s.row
    real_ec = wsa.ensure_columns
    wsa.ensure_columns = lambda db: None
    stale_row = {"wholesale_sku": "ANT", "wholesale_qty": 10, "wholesale_stage": 4,
                 "wholesale_unit_price": 600, "wholesale_free_delivery": 1, "fresh": 0}
    stale = wsa.get_state(_OneRow(stale_row), 271)
    live = wsa.get_state(_OneRow({**stale_row, "fresh": 1}), 271)
    wsa.ensure_columns = real_ec
    check("an expired negotiation reads as no negotiation", stale["sku"] == "", str(stale))
    check("a live negotiation keeps its rung and price",
          live["sku"] == "ANT" and live["stage"] == 4 and live["unit_price"] == 600.0, str(live))

    # Quantity read WITHOUT the LLM — the floor under a failed understand_message.
    print("\n── Deterministic quantity fallback ──")
    for text_in, want in (
        ("mujhe 20 pcs chahiye", 20), ("20pcs bhejo", 20), ("50 pieces ka rate?", 50),
        ("qty: 30", 30), ("100 nos chahiye", 100), ("15 units", 15),
        ("mujhe 12 nag chahiye", 12), ("30 पीस चाहिए", 30),
    ):
        check(f"reads {text_in!r} as {want}", wsa.quantity_in_text(text_in) == want,
              str(wsa.quantity_in_text(text_in)))
    # The dangerous half: a bare number is NEVER a quantity.
    for text_in in ("mera pincode 201301 hai", "mujhe 2250 mai mil raha hai",
                    "mera number 9876543210", "order 00042#00007 kahan hai",
                    "price 2499 hai kya", "haan bhejo", ""):
        check(f"never reads a quantity from {text_in!r}", wsa.quantity_in_text(text_in) is None,
              str(wsa.quantity_in_text(text_in)))
    check("the largest stated quantity wins", wsa.quantity_in_text("2 pcs nahi, 40 pcs chahiye") == 40)

    print("\n── Language detection (regression: Telugu answered in Hinglish) ──")
    from services.chat_service import _infer_language
    from services import language as LANG
    check("the live Telugu message is detected",
          _infer_language("సర్, మీ డివైస్‌ను ద్వారా ఇప్పటికే డిస్పాచ్ చేశాము") == "te")
    check("a bare Telugu word is detected", _infer_language("సర్") == "te")
    for label, text, want in (("Kannada", "ಬೆಲೆ ಎಷ್ಟು", "kn"),
                              ("Malayalam", "വില എത്ര", "ml"),
                              ("Gujarati", "ભાવ કેટલો", "gu"),
                              ("Hindi", "कीमत क्या है", "hi"),
                              ("Hinglish stays English", "kuch kam kijiye", "en")):
        check(f"{label} detected", _infer_language(text) == want, _infer_language(text))
    check("the language tables are self-consistent (no code without a name)",
          LANG.verify() == [], str(LANG.verify()))

    for label, text, want in (
        ("Marathi", "मला दहा नग पाहिजे, किंमत काय आहे?", "mr"),
        ("Nepali", "मलाई दस थान चाहिन्छ, कति पर्छ?", "ne"),
        ("Konkani", "म्हाका धा जाय, कितलो?", "kok"),
        ("Urdu", "مجھے دس پیس چاہیے، قیمت کیا ہے؟", "ur"),
        ("Assamese", "মোৰ দহটা লাগে, কিমান দাম?", "as"),
        ("Bengali", "আমার দশটা লাগবে, দাম কত?", "bn"),
        ("Odia", "ମୋତେ ଦଶଟି ଦରକାର", "or"),
        ("Santali", "ᱟᱢ ᱫᱚ ᱜᱮᱞ ᱞᱟᱹᱠᱛᱤ", "sat"),
        ("Manipuri", "ꯑꯩꯉꯣꯟꯗ ꯇꯔꯥ ꯃꯊꯧ ꯇꯥꯏ", "mni"),
    ):
        check(f"{label} detected", _infer_language(text) == want, _infer_language(text))

    # Marathi "मला" is a substring of Nepali "मलाई": substring matching would
    # score both languages off one Nepali word, so matching must be whole-token.
    check("Nepali is not mistaken for Marathi on मलाई",
          _infer_language("मलाई यो चाहिन्छ") == "ne")
    check("Marathi still wins on मला", _infer_language("मला हे पाहिजे") == "mr")

    # Hindi is the highest-volume language; a marker table that steals from it
    # would be far worse than one that misses a rarer language.
    hindi = ("कीमत क्या है", "मुझे चाहिए", "कितना है भाई", "नहीं चाहिए",
             "और कुछ", "यह कितने का है", "हाँ ठीक है", "आपका पता क्या है")
    stolen = [h for h in hindi if _infer_language(h) != "hi"]
    check("ordinary Hindi is never misclassified", not stolen, str(stolen))

    # Low-resource languages are detected but answered in a language the customer
    # very likely also reads — a bad reply in their own language is worse.
    check("a redirected language answers in its target",
          LANG.reply_language_name("sat") == "Hindi"
          and LANG.reply_language_name("ks") == "Urdu"
          and LANG.reply_language_name("kok") == "Marathi")
    check("English yields no language directive",
          LANG.reply_language_name("en") == "")

    print(f"\n{'='*58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
