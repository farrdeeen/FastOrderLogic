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
    m.set_state = lambda db, sid, sku, qty, stage: state.update(sku=sku, qty=qty, stage=stage)
    # Check the FACTS half only. The instruction half legitimately contains the
    # words "minimum"/"maximum" because it forbids saying them — matching those
    # would be testing the prohibition, not a leak.
    leaks = []
    for _ in range(6):
        ctx = m.build_context(None, 1, "SKU", 10, "X")
        facts = ctx.split("HOW TO NEGOTIATE:")[0]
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
          e(sku=MANTRA, msg_qty=30) == {"enter": True, "qty": 30, "reason": wsa.REASON_BULK_QTY})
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
    wsa.price_band, wsa.entry_moq, wsa.get_state, wsa.set_state, wsa.is_marked_wholesaler = real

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
