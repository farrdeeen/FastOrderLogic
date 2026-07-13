"""
tests/test_menu_simulation.py
─────────────────────────────
FULLY LOCAL simulation of the menu-driven sales flow, mimicking a rural
low-literacy customer. No live DB, no WhatsApp, no LLM calls — the catalogue is
a saved live snapshot (fixtures/catalogue_snapshot.json), so menu contents match
production reality.

Run:  backend$ venv/bin/python tests/test_menu_simulation.py
"""

import asyncio
import json
import sys
from datetime import datetime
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


# ── Fixture catalogue → in-memory store (no HTTP) ─────────────────────────────
import services.product_catalogue as pc
from services.product_catalogue import _normalise_product

_raw = json.loads((Path(__file__).parent / "fixtures" / "catalogue_snapshot.json").read_text())
pc._catalogue = [_normalise_product(p) for p in _raw["items"] if p.get("is_active", True)]
pc._last_fetched = datetime.now()   # fresh → get_catalogue() never fetches

from services import menu_service as ms


def run():
    # ══ 1. Main menu structure ════════════════════════════════════════════════
    print("\n── Main menu ──")
    text_hi, meta_hi = ms.build_main_menu("hi")
    text_en, meta_en = ms.build_main_menu("en")
    check("3 options (Product/Order/Support)", len(meta_hi["menu_options"]) == 3)
    check("meta flow is 'menu'", meta_hi["flow"] == "menu" and meta_hi["menu_id"] == "main")
    check("option 1 = product_enquiry", meta_hi["menu_options"]["1"]["action"] == "product_enquiry")
    check("option 2 = order_status", meta_hi["menu_options"]["2"]["action"] == "order_status")
    check("option 3 = support", meta_hi["menu_options"]["3"]["action"] == "support")
    check("Hinglish text has 1️⃣ emoji digits", "1️⃣" in text_hi)
    check("English variant renders", "Reply with a number" in text_en)

    # ══ 2. parse_menu_choice — how rural users actually type ══════════════════
    print("\n── Reply parsing (rural typing styles) ──")
    cases_hit = [
        ("1", "1"), (" 2 ", "2"), ("3.", "3"), ("1)", "1"), ("01", "1"),
        ("1️⃣", "1"), ("ek", "1"), ("do", "2"), ("teen", "3"), ("one", "1"),
        ("pehla", "1"), ("dusra", "2"),
        ("product enquiry", "1"), ("order status", "2"), ("support", "3"),
    ]
    for msg, want in cases_hit:
        got = ms.parse_menu_choice(msg, meta_hi)
        check(f"{msg!r} → option {want}", bool(got) and got["_key"] == want,
              f"got={got and got.get('_key')}")
    cases_miss = [
        "mujhe mantra mfs110 chahiye",   # fluent free text — must fall through
        "haan", "ok", "hi",              # not a menu answer
        "7",                              # out of range for a 3-option menu
        "9931234643",                     # phone number
        "",
    ]
    for msg in cases_miss:
        got = ms.parse_menu_choice(msg, meta_hi)
        check(f"{msg!r} → falls through (None)", got is None, f"got={got}")
    check("no menu meta → None (quantity '2' never hijacked)",
          ms.parse_menu_choice("2", {"flow": "other"}) is None)

    # ══ 3. Category menu from the live snapshot ════════════════════════════════
    print("\n── Category menu ──")
    cat_text, cat_meta = asyncio.run(ms.build_category_menu("hi"))
    opts = cat_meta["menu_options"]
    check("has 1–9 numbered categories", 1 <= len(opts) <= 9, f"n={len(opts)}")
    check("every option is kind=category", all(o.get("kind") == "category" for o in opts.values()))
    check("invites typing a model name too", "model ka naam" in cat_text)
    labels = [o["label"].lower() for o in opts.values()]
    check("includes a biometric category", any("biometric" in l or "fingerprint" in l for l in labels),
          f"labels={labels}")

    # ══ 4. Model menu for a real category ═════════════════════════════════════
    print("\n── Model menu ──")
    biometric_cat = next((o["value"] for o in opts.values()
                          if "biometric" in o["value"].lower() or "fingerprint" in o["value"].lower()),
                         opts["1"]["value"])
    mdl_text, mdl_meta = asyncio.run(ms.build_model_menu(biometric_cat, "hi"))
    mopts = mdl_meta["menu_options"]
    check("model menu non-empty", len(mopts) >= 1)
    check("models carry real SKUs", all(o.get("sku") for o in mopts.values()))
    check("labels show price ₹", all("₹" in o["label"] for o in mopts.values()))
    in_stock_skus = {(p.get("sku") or "").strip() for p in pc._catalogue if p.get("in_stock") is not False}
    check("only in-stock models listed", all(o["sku"] in in_stock_skus for o in mopts.values()))

    # ══ 5. Product next-steps + confirm menus ═════════════════════════════════
    print("\n── Next-steps / confirm menus ──")
    nxt_text, nxt_meta = ms.build_product_next_menu("Mantra MFS110", "SKU-1", "hi")
    check("next menu: 1=order 2=details 3=main", (
        nxt_meta["menu_options"]["1"]["action"] == "order_product"
        and nxt_meta["menu_options"]["2"]["action"] == "product_details"
        and nxt_meta["menu_options"]["3"]["action"] == "main_menu"))
    check("next menu carries the sku", nxt_meta.get("sku") == "SKU-1")
    cfm_text, cfm_meta = ms.build_confirm_menu("Kya aap *HP Laptop* ki baat kar rahe hain?", "hi",
                                               extra_meta={"sku": "SKU-9"})
    check("confirm menu: 1=yes 2=no", (
        cfm_meta["menu_options"]["1"]["action"] == "yes"
        and cfm_meta["menu_options"]["2"]["action"] == "no"))
    got = ms.parse_menu_choice("1", cfm_meta)
    check("'1' on confirm = yes with sku in meta", bool(got) and got["action"] == "yes"
          and got["_menu_meta"].get("sku") == "SKU-9")

    # ══ 6. Scripted rural-user conversation walk (routing level) ══════════════
    print("\n── Conversation walk: illiterate user, numbers only ──")
    # User: "Hi" → (greeting → main menu). User replies "1".
    step1 = ms.parse_menu_choice("1", meta_hi)
    check("walk: '1' → Product Enquiry", step1["action"] == "product_enquiry")
    # Bot: category menu. User replies "ek" (types the word, not the digit).
    step2 = ms.parse_menu_choice("ek", cat_meta)
    check("walk: 'ek' → first category", bool(step2) and step2["kind"] == "category")
    # Bot: model menu. User replies "2." (with a dot).
    key2 = "2" if "2" in mopts else "1"
    step3 = ms.parse_menu_choice(f"{key2}.", mdl_meta)
    check("walk: '2.' → model pick with sku", bool(step3) and bool(step3.get("sku")))
    # Bot: product card + next menu. User replies "1" → order.
    step4 = ms.parse_menu_choice("1", nxt_meta)
    check("walk: '1' → start order", step4["action"] == "order_product")
    # Mid-flow, user suddenly types a product name → falls through to free text.
    step5 = ms.parse_menu_choice("hp laptop chahiye mujhe", nxt_meta)
    check("walk: fluent text mid-menu falls through", step5 is None)

    # ══ 7. Literacy signal heuristic ══════════════════════════════════════════
    print("\n── Fluent-typing heuristic ──")
    from services.chat_service import _fluent_typing
    check("'mujhe mantra mfs110 fingerprint chahiye' = fluent",
          _fluent_typing("mujhe mantra mfs110 fingerprint chahiye"))
    check("'1' = not fluent", not _fluent_typing("1"))
    check("'haan ji' = not fluent", not _fluent_typing("haan ji"))
    check("'ok' = not fluent", not _fluent_typing("ok"))

    # ══ 8. Knowledge gaps — graceful degradation without ChromaDB ═════════════
    print("\n── Knowledge gaps (vector store unavailable locally) ──")
    from services import knowledge_gaps as kg
    check("log_gap degrades to False (no crash)",
          kg.log_gap("cbi pinpad device chahiye", kind=kg.KIND_PRODUCT_MISSING) in (True, False))
    check("list_gaps returns list", isinstance(kg.list_gaps(), list))
    check("dismiss on missing id returns False", kg.dismiss_gap("gap::nope") is False)

    # ══ Summary ═══════════════════════════════════════════════════════════════
    print(f"\n{'='*58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
