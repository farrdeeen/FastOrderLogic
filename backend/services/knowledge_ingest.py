"""
services/knowledge_ingest.py
────────────────────────────
Seeds the MySQL-backed brain collections used by the sales agent's RAG:

  • product_knowledge — one rich doc per catalogue product (Layer 2)
  • faq_policy        — chunked FAQ / shipping / returns / warranty / policy text
                        from the training document + data/kb/* + uploads (Layer 2)

admin_knowledge (Layer 3 — team-curated Q→A) and knowledge_gaps are written
incrementally via the Knowledge page (services/knowledge_gaps.py); reseeds
never touch them.

All functions are defensive: if the brain store is unavailable they log and
return 0 — seeding must never crash startup or a catalogue refresh.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from pathlib import Path
from typing import Optional

from services import brain_db
from services import brain_store as vs

logger = logging.getLogger(__name__)

# The training doc now lives in MySQL (brain_config). The legacy file is still
# READ once, as a fallback, so a deploy that lands before the migration script
# runs doesn't blank the policy text.
_LEGACY_TRAINING_DOC = Path(os.getenv("TRAINING_DOC_PATH", "data/training_doc.txt"))
_KB_DIR = Path(os.getenv("RAG_KB_DIR", "data/kb"))
# Uploaded source documents stay on disk — they are the INPUT to chunking, not
# brain content (their chunks live in brain_entries). RAG_CHROMA_DIR is honoured
# as a legacy fallback so nothing has to move on the live server.
_DOCS_DIR = Path(
    os.getenv("RAG_DOCS_DIR")
    or str(Path(os.getenv("RAG_BRAIN_DIR") or os.getenv("RAG_CHROMA_DIR", "data")) / "kb_docs")
)
_DOC_EXTS = (".txt", ".md", ".pdf")


def _split_label(stored_name: str) -> tuple[str, str]:
    label, sep, orig = stored_name.partition("__")
    if not sep:
        return "document", stored_name
    return (label or "document"), (orig or stored_name)


# ── Training doc read/write (for the dashboard editor) ────────────────────────

def read_training_doc() -> str:
    """The store policy / training document, from MySQL.

    Falls back to the legacy on-disk file when the row is missing, so the code can
    be deployed before the one-shot migration has run."""
    doc = brain_db.get_config(brain_db.TRAINING_DOC_KEY, "")
    if doc:
        return doc
    try:
        if _LEGACY_TRAINING_DOC.exists():
            return _LEGACY_TRAINING_DOC.read_text(encoding="utf-8", errors="ignore")
    except Exception as exc:
        logger.warning("read_training_doc: legacy file read failed: %s", exc)
    return ""


def write_training_doc(content: str) -> None:
    """Save the training document and bump the brain version — live everywhere on
    the next customer message."""
    brain_db.set_config(brain_db.TRAINING_DOC_KEY, content or "")


# ── Labeled document management (for the dashboard uploader) ──────────────────

def list_documents() -> list[dict]:
    if not _DOCS_DIR.exists():
        return []
    out: list[dict] = []
    for f in sorted(_DOCS_DIR.glob("*")):
        if f.suffix.lower() not in _DOC_EXTS:
            continue
        label, orig = _split_label(f.name)
        out.append({"name": f.name, "label": label, "filename": orig, "size": f.stat().st_size})
    return out


def save_document(label: str, filename: str, data: bytes) -> dict:
    _DOCS_DIR.mkdir(parents=True, exist_ok=True)
    safe_label = re.sub(r"[^a-z0-9_-]+", "-", (label or "document").lower()).strip("-") or "document"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", filename or "doc.txt")
    if Path(safe_name).suffix.lower() not in _DOC_EXTS:
        safe_name += ".txt"
    stored = f"{safe_label}__{safe_name}"
    (_DOCS_DIR / stored).write_bytes(data)
    return {"name": stored, "label": safe_label, "filename": safe_name}


def delete_document(name: str) -> bool:
    if "/" in name or "\\" in name or ".." in name:
        return False
    f = _DOCS_DIR / name
    if not f.exists():
        return False
    f.unlink()
    return True

# Extra retrieval hints per catalogue category — so a Hinglish browse term like
# "fingerprint" / "anguthha" / "aeps" still pulls the right product docs even when
# the catalogue description doesn't spell them out.
_CATEGORY_KEYWORDS = {
    "biometric fingerprint scanner": "fingerprint scanner biometric thumb anguthha AEPS Aadhaar RD service banking CSP",
    "biometric": "fingerprint scanner biometric thumb AEPS Aadhaar RD service",
    "iris scanner": "iris scanner eye aankh Aadhaar authentication enrolment",
    "gps device": "gps receiver usb location CSP tracking",
    "thermal printer": "thermal receipt printer passbook billing print",
    "printers": "printer receipt passbook billing print",
    "mpos machine": "micro atm mpos card swipe banking withdrawal",
    "pos machine": "pos micro atm card swipe billing",
    "cash counting machine": "note counting cash currency money counter",
    # NOTE: no blanket "laptop desktop pc" hint here — appending it to EVERY computer
    # product made a Desktop's embedding contain the word "laptop", so a "hp laptop"
    # query could not be told apart from "hp desktop". Product-type words are now
    # derived per product from its own name instead (see _product_type_hint).
    "computer": "computer pc AEPS CSP office",
}

# Map a word found in the product NAME → the specific product-type hint added to
# ONLY that product's embedding. This disambiguates same-category items (e.g. a
# Laptop vs a Desktop that both sit under "Computer and Accessories") instead of
# giving them an identical category hint.
_PRODUCT_TYPE_HINTS = {
    "laptop":   "laptop notebook portable computer",
    "notebook": "laptop notebook portable computer",
    "desktop":  "desktop tower cpu computer",
    "mini pc":  "mini desktop pc computer",
    "elitedesk": "desktop mini pc computer",
    "tablet":   "tablet tab android touchscreen",
    "tab ":     "tablet tab android",
    "keyboard": "keyboard typing input",
    "mouse":    "mouse pointing input",
    "monitor":  "monitor screen display",
}


def _product_type_hint(name: str) -> str:
    """Product-type keywords derived from the product's OWN name — added only to
    that product's embedding so items sharing a category (Laptop vs Desktop) stay
    distinguishable. Returns '' when no known type word is present."""
    n = f" {(name or '').lower()} "
    hints: list[str] = []
    for token, hint in _PRODUCT_TYPE_HINTS.items():
        if token in n:
            for w in hint.split():
                if w not in hints:
                    hints.append(w)
    return " ".join(hints)


# ─────────────────────────────────────────────────────────────────────────────
# Products (Layer 2)
# ─────────────────────────────────────────────────────────────────────────────

_MAX_PRODUCT_DOC = 3500   # cap the embeddable doc so one product can't dominate


def _fmt_specs(specs) -> str:
    """'Sensor Type: Optical; Resolution: 500 DPI; ...' from the detail API's
    specifications list ([{key, value}, ...]). '' when absent/malformed."""
    if not isinstance(specs, list):
        return ""
    pairs = []
    for s in specs:
        if isinstance(s, dict):
            k = str(s.get("key") or s.get("name") or "").strip()
            v = str(s.get("value") or "").strip()
        elif isinstance(s, (list, tuple)) and len(s) >= 2:
            k, v = str(s[0]).strip(), str(s[1]).strip()
        else:
            continue
        if k and v:
            pairs.append(f"{k}: {v}")
    return "; ".join(pairs)


def _fmt_faqs(faqs) -> str:
    """'Q: … A: …  Q: … A: …' from the detail API's faqs list. '' when absent."""
    if not isinstance(faqs, list):
        return ""
    out = []
    for f in faqs:
        if isinstance(f, dict):
            q = str(f.get("question") or f.get("q") or "").strip()
            a = str(f.get("answer") or f.get("a") or "").strip()
        elif isinstance(f, (list, tuple)) and len(f) >= 2:
            q, a = str(f[0]).strip(), str(f[1]).strip()
        else:
            continue
        if q and a:
            out.append(f"Q: {q} A: {a}")
    return "  ".join(out)


def _product_document(p: dict, detail: Optional[dict] = None) -> str:
    """Build the embeddable text for one product. Rich product knowledge:
    name, type, category, price, delivery, SPECIFICATIONS, benefits/use-cases,
    FAQs and the full description. `detail` carries specs/FAQ/full-description from
    the store detail API (product_catalogue.fetch_product_details); when it is None
    the doc falls back to the list-only fields so seeding still works.

    Order matters: the retrieval-critical, compact fields (name, type, specs,
    benefits, FAQ) go FIRST so they land inside the embedding model's ~512-token
    window; the long description goes LAST (still returned in full to the LLM once
    the product is retrieved by name/spec match)."""
    detail = detail or {}
    name = (p.get("name") or "").strip()
    category = (p.get("category") or "").strip()
    price = p.get("effective_price") or p.get("price_display") or ""
    in_stock = p.get("in_stock")
    stock_txt = "in stock" if in_stock else ("out of stock" if in_stock is False else "")
    hints = _CATEGORY_KEYWORDS.get((category or "").lower(), "")
    type_hint = _product_type_hint(name)   # per-product type (laptop/desktop/…)
    delivery_cost = p.get("delivery_cost")

    # Prefer the fuller description from the detail API; fall back to the list one.
    desc = (str(detail.get("description") or "").strip() or (p.get("description") or "").strip())
    specs_txt = _fmt_specs(detail.get("specifications"))
    faqs_txt = _fmt_faqs(detail.get("faqs"))

    def _joinlist(v) -> str:
        return "; ".join(str(x).strip() for x in v if str(x).strip()) if isinstance(v, list) else ""
    benefits = _joinlist(detail.get("key_benefits"))
    use_cases = _joinlist(detail.get("use_cases"))
    compatible = _joinlist(detail.get("compatible_with"))
    certs = _joinlist(detail.get("certifications"))
    warranty = str(detail.get("warranty_months") or "").strip()
    model_no = str(detail.get("model_number") or "").strip()
    manufacturer = str(detail.get("manufacturer") or "").strip()

    parts = [name]
    # Repeat the type word early so it weighs on the embedding (a Laptop reads as a
    # laptop, a Desktop as a desktop) — this is what keeps "hp laptop" ≠ "hp desktop".
    if type_hint:
        parts.append(type_hint + ".")
    if manufacturer:
        parts.append(f"Brand: {manufacturer}.")
    if model_no and model_no.lower() not in ("varies by model",):
        parts.append(f"Model: {model_no}.")
    if category:
        parts.append(f"Category: {category}.")
    if price:
        parts.append(f"Price: {price}.")
    if delivery_cost is not None:
        parts.append(f"Delivery charge: {'free' if delivery_cost == 0 else f'₹{delivery_cost:.0f}'}.")
    if warranty:
        parts.append(f"Warranty: {warranty}.")
    if specs_txt:
        parts.append(f"Specifications: {specs_txt}.")
    if benefits:
        parts.append(f"Key benefits: {benefits}.")
    if use_cases:
        parts.append(f"Use cases: {use_cases}.")
    if compatible:
        parts.append(f"Compatible with: {compatible}.")
    if certs:
        parts.append(f"Certifications: {certs}.")
    if faqs_txt:
        parts.append(f"FAQ: {faqs_txt}")
    if desc:
        parts.append(desc)
    if stock_txt:
        parts.append(stock_txt + ".")
    if hints:
        parts.append(hints)
    if type_hint:
        parts.append(type_hint)
    return " ".join(part for part in parts if part).strip()[:_MAX_PRODUCT_DOC]


def build_product_document(p: dict, detail: Optional[dict] = None) -> str:
    """Public wrapper over _product_document — used by the chat path to inject the
    current product's full knowledge (specs/FAQ/description) directly into the
    prompt, bypassing similarity search (which can't match 'iski RAM kitni hai?'
    to a product doc when the message names no product)."""
    return _product_document(p, detail=detail)


def _product_id(p: dict) -> str:
    key = (p.get("sku") or p.get("slug") or p.get("name") or "").strip()
    return f"prod::{key}"


def seed_products_from_list(catalogue: list[dict], details: Optional[dict] = None) -> int:
    """Rebuild product_knowledge from a catalogue list. Recreates the collection so
    discontinued products don't linger. Returns the number of products seeded.

    `details` (optional) maps str(product id) → the specs/FAQ/full-description block
    from product_catalogue.fetch_product_details, used to build the rich doc. When
    omitted, the doc falls back to the list-only fields."""
    if not vs.is_available():
        return 0
    items = [p for p in (catalogue or []) if (p.get("sku") or p.get("slug") or p.get("name"))]
    if not items:
        logger.info("seed_products: empty catalogue — skipping")
        return 0

    details = details or {}
    ids, docs, metas = [], [], []
    seen: set[str] = set()
    for p in items:
        pid = _product_id(p)
        if pid in seen:
            continue
        seen.add(pid)
        ids.append(pid)
        docs.append(_product_document(p, detail=details.get(str(p.get("id")))))
        metas.append({
            "sku": (p.get("sku") or "").strip(),
            "name": (p.get("name") or "").strip(),
            "category": (p.get("category") or "").strip(),
            "price": str(p.get("effective_price") or p.get("price_display") or ""),
            "link": (p.get("link") or "").strip(),
            "in_stock": bool(p.get("in_stock")) if p.get("in_stock") is not None else False,
        })
    n = vs.replace_all(vs.PRODUCT_KNOWLEDGE, ids=ids, documents=docs, metadatas=metas)
    logger.info("seed_products: seeded %d products into product_knowledge", n)
    return n


async def _fetch_details_safe(catalogue: list[dict]) -> dict:
    """Best-effort specs/FAQ/description enrichment for a catalogue. Never raises —
    returns {} on any failure so seeding degrades to list-only docs."""
    try:
        from services.product_catalogue import fetch_product_details
        return await fetch_product_details([p.get("id") for p in (catalogue or []) if p.get("id")])
    except Exception as exc:
        logger.warning("product detail enrichment failed (%s) — seeding list-only", exc)
        return {}


async def seed_products() -> int:
    """Fetch the live catalogue (+ per-product specs/FAQ) and seed product_knowledge."""
    if not vs.is_available():
        return 0
    try:
        from services.product_catalogue import get_catalogue
        catalogue = await get_catalogue()
    except Exception as exc:
        logger.warning("seed_products: catalogue fetch failed: %s", exc)
        return 0
    details = await _fetch_details_safe(catalogue)
    return seed_products_from_list(catalogue, details=details)


def schedule_product_reseed(catalogue: list[dict]) -> None:
    """Fire-and-forget product reseed on a daemon thread — used from the catalogue
    refresh hook so embedding (and any first-run model download) never blocks the
    event loop. Enriches with specs/FAQ from the detail API on the SAME background
    thread, so the hot catalogue-refresh path stays list-only and fast."""
    if not vs.is_available():
        return

    def _run() -> None:
        import asyncio
        try:
            details = asyncio.run(_fetch_details_safe(catalogue))
        except Exception as exc:
            logger.warning("reseed: detail enrichment failed (%s) — seeding list-only", exc)
            details = {}
        seed_products_from_list(catalogue, details=details)

    threading.Thread(target=_run, name="rag-product-reseed", daemon=True).start()


# ─────────────────────────────────────────────────────────────────────────────
# FAQ / policy (Layer 2)
# ─────────────────────────────────────────────────────────────────────────────

def _hash8(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:8]


def _pdf_text(path: Path) -> str:
    try:
        import pdfplumber
        with pdfplumber.open(str(path)) as pdf:
            return "\n".join(pg.extract_text() or "" for pg in pdf.pages[:30])
    except Exception as exc:
        logger.warning("knowledge_ingest: PDF read failed %s: %s", path, exc)
        return ""


def _chunk_text(text: str) -> list[str]:
    """Split policy/FAQ text into reasonably-sized chunks on blank lines and the
    `=====` section separators used in training_doc.txt."""
    text = re.sub(r"=+", "\n\n", text or "")
    chunks: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = re.sub(r"[ \t]+", " ", para).strip()
        if not para:
            continue
        # Drop the leading "# FILENAME:" marker line if present.
        para = re.sub(r"^#\s*FILENAME:[^\n]*\n?", "", para).strip()
        if len(para) < 25 or len(re.sub(r"[^a-zA-Z]", "", para)) < 15:
            continue
        # Keep chunks readable; break very long paragraphs at ~700 chars.
        while len(para) > 800:
            cut = para.rfind(". ", 0, 800)
            cut = cut + 1 if cut > 200 else 800
            chunks.append(para[:cut].strip())
            para = para[cut:].strip()
        chunks.append(para)
    return chunks


def _product_faq_rows() -> list[tuple]:
    """Pull per-product FAQs (question, answer, product name) from products.faqs JSON."""
    rows: list[tuple] = []
    try:
        import json as _json
        from database import SessionLocal
        from sqlalchemy import text as _t
        db = SessionLocal()
        try:
            res = db.execute(_t(
                "SELECT name, faqs FROM products WHERE faqs IS NOT NULL AND is_visible = 1"
            )).mappings().all()
        finally:
            db.close()
        for r in res:
            pname = (r.get("name") or "").strip()
            raw = r.get("faqs")
            try:
                data = _json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(data, str):   # faqs is double-encoded JSON
                    data = _json.loads(data)
            except Exception:
                continue
            if not isinstance(data, list):
                continue
            for item in data:
                if isinstance(item, dict):
                    q = str(item.get("question") or item.get("q") or item.get("title") or "").strip()
                    a = str(item.get("answer") or item.get("a") or item.get("content") or "").strip()
                elif isinstance(item, (list, tuple)) and len(item) >= 2:
                    q, a = str(item[0]).strip(), str(item[1]).strip()
                else:
                    continue
                if q and a:
                    rows.append((q, a, pname))
    except Exception as exc:
        logger.warning("product faq pull failed: %s", exc)
    return rows


def seed_faq_policy() -> int:
    """Rebuild faq_policy from the training document + data/kb/* + uploaded docs + product FAQs."""
    if not vs.is_available():
        return 0

    sources: list[tuple[str, str, str]] = []  # (source_name, raw_text, label)
    doc = read_training_doc()
    if doc:
        sources.append(("training_doc", doc, "store_policy"))

    def _add_dir(d: Path, label_from_name: bool):
        if not d.exists():
            return
        for f in sorted(d.glob("*")):
            if f.suffix.lower() not in _DOC_EXTS:
                continue
            label = _split_label(f.name)[0] if label_from_name else "kb"
            try:
                raw = _pdf_text(f) if f.suffix.lower() == ".pdf" else f.read_text(encoding="utf-8", errors="ignore")
            except Exception as exc:
                logger.warning("seed_faq_policy: %s read failed: %s", f, exc)
                continue
            if raw:
                sources.append((f.name, raw, label))

    _add_dir(_KB_DIR, label_from_name=False)
    _add_dir(_DOCS_DIR, label_from_name=True)   # labeled dashboard uploads

    ids, docs, metas = [], [], []
    seen: set[str] = set()
    for source_name, raw, label in sources:
        for chunk in _chunk_text(raw):
            cid = f"faq::{_hash8(chunk)}"
            if cid in seen:
                continue
            seen.add(cid)
            ids.append(cid)
            docs.append(chunk)
            metas.append({"source": source_name, "label": label})

    # Per-product FAQs from products.faqs JSON.
    faq_n = 0
    for q, a, pname in _product_faq_rows():
        chunk = f"{pname} — Q: {q} A: {a}"
        cid = f"faq::{_hash8(chunk)}"
        if cid in seen:
            continue
        seen.add(cid)
        ids.append(cid)
        docs.append(chunk)
        metas.append({"source": "product_faq", "label": "product_faq", "product": pname})
        faq_n += 1

    n = vs.replace_all(vs.FAQ_POLICY, ids=ids, documents=docs, metadatas=metas)
    logger.info("seed_faq_policy: seeded %d chunks (%d product FAQs) from %d source(s)",
                n, faq_n, len(sources))
    return n


# ─────────────────────────────────────────────────────────────────────────────
# Full reseed
# ─────────────────────────────────────────────────────────────────────────────

async def reseed_all() -> dict:
    """Rebuild product_knowledge + faq_policy. (admin_knowledge + knowledge_gaps
    are left untouched — they are curated incrementally on the Knowledge page.)"""
    if not vs.is_available():
        return {"available": False, "products": 0, "faq": 0}
    products = await seed_products()
    faq = seed_faq_policy()
    return {"available": True, "products": products, "faq": faq, **vs.stats()}


def warm_seed_blocking() -> None:
    """Startup warm-up (run on a daemon thread): seed FAQ/policy always, and seed
    products only if the collection is empty (the catalogue pre-warm hook normally
    seeds products, so this just covers the case where that hasn't run)."""
    if not vs.is_available():
        logger.info("warm_seed: brain store unavailable — RAG will use keyword fallback")
        return
    try:
        seed_faq_policy()
    except Exception as exc:
        logger.warning("warm_seed: faq seed failed: %s", exc)
    try:
        if vs.count(vs.PRODUCT_KNOWLEDGE) == 0:
            import asyncio
            asyncio.run(seed_products())
    except Exception as exc:
        logger.warning("warm_seed: product seed failed: %s", exc)


def start_warm_seed() -> None:
    """Kick off warm_seed_blocking on a daemon thread so a slow first-run model
    download never blocks uvicorn startup."""
    threading.Thread(target=warm_seed_blocking, name="rag-warm-seed", daemon=True).start()


def reseed_all_blocking() -> dict:
    """Synchronous reseed for use on a background thread (startup). Runs the async
    product seed in a private event loop so it doesn't need the main loop."""
    if not vs.is_available():
        return {"available": False, "products": 0, "faq": 0}
    import asyncio
    try:
        products = asyncio.run(seed_products())
    except Exception as exc:
        logger.warning("reseed_all_blocking: product seed failed: %s", exc)
        products = 0
    faq = seed_faq_policy()
    logger.info("reseed_all_blocking: products=%s faq=%s", products, faq)
    return {"available": True, "products": products, "faq": faq}
