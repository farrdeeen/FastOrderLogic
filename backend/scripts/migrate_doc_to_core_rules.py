#!/usr/bin/env python3
"""
scripts/migrate_doc_to_core_rules.py
────────────────────────────────────
Retires the store policy / training document by folding whatever it says that the
Core Rules DON'T already say into an editable Core-Rules block.

Why
  The document was a second, invisible home for store policy. It reached Aria two
  ways at once — pasted into every prompt as a whole layer, AND chunked into the
  FAQ collection to be retrieved by similarity — so the same fact could be stated
  twice, in two different wordings, with no way to tell from the Brain Map which
  one the bot actually used. After this, every instruction lives in Core Rules and
  every product fact lives in Products / FAQ.

What it does
  Walks a fact-by-fact checklist of the document. For each fact it searches the
  EFFECTIVE core prompt (defaults + admin overrides, live from MySQL). Anything
  already stated there is left alone — the Core Rules wording wins, because it is
  the one an admin can see and edit. Only genuinely missing facts are written, as
  a single "Store Facts" block.

Safety
  • --dry-run (the default) writes nothing and prints the full comparison.
  • Idempotent: re-running updates the same block instead of adding a second one.
  • Never edits a built-in rule — it only adds/updates one admin block, which the
    Brain Map can edit or delete like any other.

Usage (backend directory, in the venv):
    venv/bin/python3 scripts/migrate_doc_to_core_rules.py            # compare only
    venv/bin/python3 scripts/migrate_doc_to_core_rules.py --apply
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=BACKEND_DIR / ".env")
except Exception as exc:  # pragma: no cover
    print(f"WARNING: could not load {BACKEND_DIR / '.env'}: {exc}", file=sys.stderr)

# The block this script owns. Matched by title so re-runs update it in place.
BLOCK_TITLE = "Store Facts (from the retired policy document)"

HEADER = "STORE FACTS — reference details about us. State them only when the customer asks."

# One entry per statement in the training document.
#   patterns — if ANY matches the effective core prompt, the fact is already
#              stated there and is NOT copied (the Core Rules wording wins).
#   line     — what to add to the Store Facts block when it is missing.
FACTS: list[dict] = [
    {
        "id": "audience",
        "label": "Who we serve (CSP operators, Aadhaar centres, resellers, wholesalers…)",
        "patterns": [r"CSP operators", r"district coordinator"],
        "line": "- Who we serve: CSP operators, Aadhaar centres, retailers, resellers, "
                "district coordinators and wholesalers.",
    },
    {
        "id": "prepaid",
        "label": "Payment is PREPAID only — no COD / pay-later",
        "patterns": [r"PREPAID only", r"\bno COD\b"],
        "line": "- Payment is PREPAID only — no COD or pay-later.",
    },
    {
        "id": "delivery_days",
        "label": "Delivery usually 4–5 days after dispatch",
        "patterns": [r"4\s*[-–]\s*5\s*days", r"4 to 5 days"],
        "line": "- Delivery usually takes 4-5 days after dispatch.",
    },
    {
        "id": "delivery_charge",
        "label": "Quote the product's own delivery charge, never a flat/guessed number",
        "patterns": [r"delivery charge", r"delivery charges from the PRODUCT CATALOGUE"],
        "line": "- Always quote the specific product's delivery charge from the catalogue — "
                "never a flat or guessed number.",
    },
    {
        # The document's original wording ("more than 8 → hand to the sales team")
        # is now WRONG: the Wholesale Agent branch negotiates those orders itself
        # from the wholesale price book. Left as a fact about who to involve when
        # the branch runs out of room, not as a handover threshold.
        "id": "bulk",
        "label": "Bulk / reseller enquiries",
        "patterns": [r"\bbulk\b", r"\breseller\b"],
        "line": "- Bulk / reseller enquiries: collect the product and the quantity. Bulk pricing is "
                "quoted from our own price book; involve the Sales team only for terms you cannot "
                "decide (credit, contracts, quantities beyond the price book).",
    },
    {
        "id": "emails",
        "label": "Contact emails (sales@ / orders@mtm-store.com)",
        "patterns": [r"sales@mtm-store\.com", r"orders@mtm-store\.com"],
        "line": "- Email us: sales@mtm-store.com for sales, orders@mtm-store.com for orders.",
    },
    {
        "id": "catalogue_url",
        "label": "Catalogue URL",
        "patterns": [r"https://mtm-store\.com/shop"],
        "line": "- Catalogue: https://mtm-store.com/shop",
    },
    {
        # Deliberately scheme-aware, and NOT satisfied by a bare "mtm-store.com"
        # mention. _shareable_links_block builds Aria's link allowlist by pulling
        # full URLs out of the Core Rules, and the allowlist then tells her never
        # to send a link that isn't on it. A URL that exists only as unlinked text
        # would therefore go from allowed to forbidden when the document is
        # dropped — so "mentioned somewhere" is not the same as "still sendable".
        "id": "store_home_url",
        "label": "Store homepage URL (must stay in the link allowlist)",
        "patterns": [r"https://mtm-store\.com(?![\w/#?.\-])"],
        "line": "- Store: https://mtm-store.com",
    },
    {
        "id": "phone",
        "label": "Public phone number",
        "patterns": [r"9355754722"],
        "line": "- Phone: +91-9355754722",
    },
    {
        "id": "address",
        "label": "Full registered address (street, floor, PIN)",
        "patterns": [r"Hemkunt Chambers", r"110019"],
        "line": "- Registered office: Maseehum Task Manager Pvt. Ltd., 722B, 7th Floor, "
                "Hemkunt Chambers, Nehru Place, New Delhi 110019.",
    },
    {
        "id": "google_loc",
        "label": "Google location link",
        "patterns": [r"share\.google/s5OCScRh0DNe9trUm"],
        "line": "- Google location: https://share.google/s5OCScRh0DNe9trUm",
    },
    {
        "id": "metro",
        "label": "Nearest metro station",
        "patterns": [r"Nehru Enclave", r"Gate No\.?\s*2"],
        "line": "- Nearest metro: Nehru Enclave — exit from Gate No. 2.",
    },
]


def read_retired_doc() -> str:
    """The old policy document, straight from its storage.

    Read here rather than through knowledge_ingest: the application no longer has
    a reader for it — that is the entire point of this migration. This script is
    the last thing that looks at it."""
    from services import brain_db
    doc = brain_db.get_config(brain_db.TRAINING_DOC_KEY, "")
    if doc:
        return doc
    import os
    legacy = Path(os.getenv("TRAINING_DOC_PATH", "data/training_doc.txt"))
    try:
        return legacy.read_text(encoding="utf-8", errors="ignore") if legacy.exists() else ""
    except Exception as exc:
        print(f"WARNING: could not read {legacy}: {exc}", file=sys.stderr)
        return ""


def reference_prompt() -> str:
    """The effective core prompt WITHOUT this script's own Store Facts block.

    Coverage has to be judged against everything else, not against our own output.
    Otherwise the second run sees the facts it added last time as "already
    covered", finds nothing missing, and rewrites the block with an empty set —
    quietly deleting the migration. Excluding it makes the script idempotent: the
    block always ends up holding exactly the facts nothing else states."""
    from services import core_rules as cr
    parts = [b["text"] for b in cr.get_blocks()
             if b["kind"] == cr.KIND_PROMPT and b["enabled"]
             and (b["text"] or "").strip()
             and b.get("title") != BLOCK_TITLE]
    return "\n\n".join(parts)


def compare(core_prompt: str) -> tuple[list[dict], list[dict]]:
    """Split the checklist into (already covered, missing)."""
    covered, missing = [], []
    for fact in FACTS:
        hit = next((p for p in fact["patterns"] if re.search(p, core_prompt, re.I)), None)
        (covered if hit else missing).append({**fact, "matched": hit})
    return covered, missing


def build_block_text(missing: list[dict]) -> str:
    return "\n".join([HEADER] + [f["line"] for f in missing])


def link_allowlist_check(doc: str, core_prompt: str, proposed: str) -> list[str]:
    """URLs Aria can currently send that she would LOSE when the document goes.

    Her allowlist is derived from full URLs found in the prompt, and it ends with
    "never share a link that is not on this list" — so a URL that lives only in
    the document silently flips from allowed to forbidden. Returns the URLs still
    unaccounted for after the proposed block is added."""
    from services.ai_service import _extract_links
    before = set(_extract_links(core_prompt, doc))
    after = set(_extract_links(core_prompt, proposed))
    return sorted(before - after)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true",
                    help="write the Store Facts block (default is compare-only)")
    ap.add_argument("--show-doc", action="store_true", help="print the document and exit")
    args = ap.parse_args()

    from services import brain_db
    from services import core_rules as cr

    doc = read_retired_doc()
    if args.show_doc:
        print(doc or "(the training document is empty)")
        return

    if not doc.strip():
        print("The training document is already empty — nothing to fold in.")

    # Judged against everything EXCEPT our own block — see reference_prompt().
    core_prompt = reference_prompt()
    covered, missing = compare(core_prompt)

    print(f"Document: {len(doc)} chars    Core Rules: {len(core_prompt)} chars\n")
    print("Already stated in Core Rules (left alone — that wording wins):")
    for f in covered:
        print(f"  ✓ {f['label']}")
        print(f"      matched /{f['matched']}/")
    print("\nNot in Core Rules (will be added):" if missing
          else "\nNothing missing — the document adds nothing the Core Rules don't already say.")
    for f in missing:
        print(f"  + {f['label']}")

    text = build_block_text(missing) if missing else ""
    if missing:
        print("\n" + "─" * 70)
        print(text)
        print("─" * 70)

    lost = link_allowlist_check(doc, core_prompt, text)
    print("\nLink allowlist after the document is removed:",
          "unchanged ✓" if not lost else "LINKS WOULD BE LOST ✗")
    for url in lost:
        print(f"  ! {url} is only in the document — Aria would stop sending it. "
              "Add it to a Core Rule first.")
    if lost:
        raise SystemExit("Aborting: fix the link allowlist before retiring the document.")

    if not missing:
        print("\nSafe to retire the document as-is.")
        return

    if not args.apply:
        print(f"\nDRY RUN — nothing written. Re-run with --apply to save this as "
              f"the Core-Rules block {BLOCK_TITLE!r}.")
        return

    existing = next((b for b in cr.get_blocks()
                     if b.get("custom") and b.get("title") == BLOCK_TITLE), None)
    if existing:
        block = cr.set_block(existing["id"], text=text)
        print(f"\nUpdated existing block {existing['id']} ({len(block['text'])} chars).")
    else:
        block = cr.add_block(BLOCK_TITLE, text)
        if not block:
            raise SystemExit("Failed to create the Store Facts block.")
        print(f"\nCreated block {block['id']} ({len(block['text'])} chars).")

    from services import brain_db
    print(f"Brain version is now {brain_db.current_version()} — live on the next message.")
    print("The block is editable in Brain Map → Core Rules → "
          f"{BLOCK_TITLE!r}.")


if __name__ == "__main__":
    main()
