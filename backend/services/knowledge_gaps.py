"""
services/knowledge_gaps.py
──────────────────────────
Captures customer questions the bot could NOT answer, so the admin can resolve
them on the dashboard Knowledge page — replacing the retired sales_learning
auto-learn flow with an explicit, curated loop:

  1. Bot misses (product not in catalogue / spec not in knowledge) → gap logged
     into the `knowledge_gaps` Chroma collection (deduped by normalised question,
     repeat askers bump a `count` so the admin sees what hurts most).
  2. Admin answers the gap on the Knowledge page → the Q→A pair is upserted into
     `admin_knowledge` (embedded on the QUESTION) and the gap is marked resolved.
  3. `customer_rag.retrieve_admin_answers` retrieves it on the VERY NEXT customer
     message — no reseed, no restart. Reseeds never touch either collection.

All functions are defensive no-ops when the vector store is unavailable.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from typing import Optional

from services import vector_store as vs

logger = logging.getLogger(__name__)

# Gap kinds — what was missing.
KIND_PRODUCT_MISSING = "product_missing"   # asked for a product we couldn't match
KIND_INFO_MISSING = "info_missing"         # asked a spec/FAQ we had no data for

_MAX_QUESTION = 300


def _norm(q: str) -> str:
    return re.sub(r"[^0-9a-zऀ-ॿ]+", " ", (q or "").lower()).strip()


def _gap_id(question: str) -> str:
    return f"gap::{hashlib.sha1(_norm(question).encode('utf-8', 'ignore')).hexdigest()[:12]}"


def log_gap(
    question: str,
    kind: str = KIND_INFO_MISSING,
    session_id: Optional[int] = None,
    product_hint: str = "",
) -> bool:
    """Record an unanswered customer question (best-effort, never raises).

    Deduped by normalised question: a repeat bumps `count` and refreshes
    `last_seen`. A gap already marked resolved/dismissed is left untouched —
    the admin's answer (in admin_knowledge) should now be covering it."""
    question = (question or "").strip()[:_MAX_QUESTION]
    if len(_norm(question)) < 3 or not vs.is_available():
        return False
    try:
        gid = _gap_id(question)
        existing = vs.get_one(vs.KNOWLEDGE_GAPS, gid)
        now = int(time.time())
        if existing:
            meta = dict(existing.get("metadata") or {})
            if (meta.get("status") or "open") != "open":
                return False
            meta["count"] = int(meta.get("count") or 1) + 1
            meta["last_seen"] = now
            if product_hint and not meta.get("product_hint"):
                meta["product_hint"] = product_hint[:120]
            vs.upsert(vs.KNOWLEDGE_GAPS, ids=[gid],
                      documents=[existing.get("document") or question], metadatas=[meta])
            return True
        meta = {
            "question": question,
            "kind": kind if kind in (KIND_PRODUCT_MISSING, KIND_INFO_MISSING) else KIND_INFO_MISSING,
            "status": "open",
            "count": 1,
            "created_at": now,
            "last_seen": now,
        }
        if session_id is not None:
            meta["session_id"] = int(session_id)
        if product_hint:
            meta["product_hint"] = product_hint[:120]
        vs.upsert(vs.KNOWLEDGE_GAPS, ids=[gid], documents=[question], metadatas=[meta])
        logger.info("knowledge_gap logged (%s): %r", meta["kind"], question[:80])
        return True
    except Exception as exc:
        logger.debug("log_gap failed: %s", exc)
        return False


def list_gaps(status: str = "open", limit: int = 200) -> list[dict]:
    """Gaps sorted by (count desc, last_seen desc) — the admin sees the questions
    customers hit most often first. status: open | resolved | dismissed | all."""
    rows = vs.list_entries(vs.KNOWLEDGE_GAPS, limit=max(1, limit))
    out = []
    for r in rows:
        meta = r.get("metadata") or {}
        st = meta.get("status") or "open"
        if status != "all" and st != status:
            continue
        out.append({"id": r.get("id"), "document": r.get("document") or "", **meta, "status": st})
    out.sort(key=lambda g: (-int(g.get("count") or 1), -int(g.get("last_seen") or 0)))
    return out


def resolve_gap(gap_id: str, answer: str) -> Optional[dict]:
    """Admin answered a gap: write the Q→A into admin_knowledge (LIVE immediately)
    and mark the gap resolved. Returns the admin entry, or None if gap not found."""
    answer = (answer or "").strip()
    gap = vs.get_one(vs.KNOWLEDGE_GAPS, gap_id)
    if not gap or not answer:
        return None
    meta = dict(gap.get("metadata") or {})
    question = (meta.get("question") or gap.get("document") or "").strip()
    if not question:
        return None

    admin_id = f"admin::{_gap_id(question).split('::', 1)[1]}"
    n = vs.upsert(
        vs.ADMIN_KNOWLEDGE,
        ids=[admin_id],
        documents=[question[:400]],   # embed the QUESTION → match future questions
        metadatas=[{
            "question": question[:_MAX_QUESTION],
            "answer": answer[:1200],
            "source": "gap_resolve",
            "gap_id": gap_id,
            "created_at": int(time.time()),
        }],
    )
    if not n:
        return None
    meta["status"] = "resolved"
    meta["resolved_at"] = int(time.time())
    vs.upsert(vs.KNOWLEDGE_GAPS, ids=[gap_id],
              documents=[gap.get("document") or question], metadatas=[meta])
    logger.info("knowledge_gap resolved: %r", question[:80])
    return vs.get_one(vs.ADMIN_KNOWLEDGE, admin_id)


def dismiss_gap(gap_id: str) -> bool:
    """Mark a gap dismissed (not worth answering) without adding knowledge."""
    gap = vs.get_one(vs.KNOWLEDGE_GAPS, gap_id)
    if not gap:
        return False
    meta = dict(gap.get("metadata") or {})
    meta["status"] = "dismissed"
    return bool(vs.upsert(vs.KNOWLEDGE_GAPS, ids=[gap_id],
                          documents=[gap.get("document") or ""], metadatas=[meta]))


def open_gap_count() -> int:
    return len(list_gaps(status="open", limit=500))
