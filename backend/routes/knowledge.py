"""
routes/knowledge.py
───────────────────
Admin API for the sales agent's RAG knowledge base (ChromaDB).

Lets operators/admins inspect what the bot has learned and curate it:
  • GET    /knowledge/stats                 — counts per collection + status
  • GET    /knowledge/{collection}          — list or search entries
  • PUT    /knowledge/{collection}/{id}     — edit an entry (re-embeds)
  • DELETE /knowledge/{collection}/{id}     — prune an entry
  • POST   /knowledge/reseed                — rebuild product + FAQ collections

All endpoints require an authenticated dashboard user.
"""

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Form
from pydantic import BaseModel

from auth.clerk_auth import get_current_user as require_user, require_page
from services import vector_store as vs
from services import knowledge_ingest as ki

logger = logging.getLogger(__name__)

# The Knowledge Base is super-admin only — enforced for every route here, not
# just hidden in the nav.
router = APIRouter(
    prefix="/knowledge",
    tags=["Knowledge"],
    dependencies=[Depends(require_page("knowledge"))],
)

# Human-friendly labels for the admin UI.
_COLLECTION_LABELS = {
    vs.PRODUCT_KNOWLEDGE: "Product Knowledge",
    vs.FAQ_POLICY: "FAQ & Policies",
    vs.ADMIN_KNOWLEDGE: "Team Answers (curated)",
    vs.KNOWLEDGE_GAPS: "Knowledge Gaps (unanswered)",
}


class EntryUpdate(BaseModel):
    document: Optional[str] = None
    metadata: Optional[dict] = None


class CoreRuleUpdate(BaseModel):
    # text="" clears the text override (revert to default); enabled toggles the
    # block on/off in the live prompt.
    text: Optional[str] = None
    enabled: Optional[bool] = None


class CoreRuleCreate(BaseModel):
    # A brand-new admin-authored rule, appended after the built-in blocks.
    title: Optional[str] = None
    text: str


class TrainingDocUpdate(BaseModel):
    content: str


class TeachQA(BaseModel):
    question: str
    answer: str


async def _reseed_faq_only():
    """Rebuild just the FAQ/policy collection (training doc + labeled docs) off the loop."""
    await asyncio.to_thread(ki.seed_faq_policy)


def _require_collection(collection: str) -> str:
    if collection not in vs.COLLECTIONS:
        raise HTTPException(status_code=404, detail=f"Unknown collection: {collection}")
    return collection


def _require_available() -> None:
    if not vs.is_available():
        raise HTTPException(
            status_code=503,
            detail="Knowledge base (vector store) is unavailable on the server. "
                   "Check that chromadb + fastembed are installed.",
        )


@router.get("/stats")
def knowledge_stats(_=Depends(require_user)):
    s = vs.stats()
    s["labels"] = _COLLECTION_LABELS
    return s


# ══════════════════════════════════════════════════════════════════════════════
# Brain Map — the whole "brain" topology in one call (regions, counts, relations,
# retrieval config, customer-tag rules). Powers the graphical Knowledge interface.
#
# NOTE: these specific GET/PUT routes MUST be registered BEFORE the generic
# "/{collection}" and "/{collection}/{entry_id}" routes below — otherwise the
# catch-all shadows them and they 404 as an "unknown collection".
# ══════════════════════════════════════════════════════════════════════════════

# Retrieval config — mirrors services/customer_rag.py so the map documents exactly
# how a customer message is matched to knowledge (kept here as the single place the
# UI reads it from).
_RETRIEVAL = {
    "product_k": 4,
    "faq_k": 4,
    "admin_distance_threshold": 0.6,
    "embed_window_tokens": 512,
}


def _customer_tag_rules() -> list[dict]:
    """The five relationship tags Aria infers from MySQL order history, with their
    live (env-tunable) thresholds — read straight from customer_rag so the map can
    never drift from the code."""
    from services import customer_rag as cr
    return [
        {"id": "existing", "label": "Existing Customer",
         "when": "Has at least 1 non-rejected order.", "threshold_env": None, "value": None},
        {"id": "repeat", "label": "Repeat Buyer",
         "when": "2+ paid orders (or 2+ orders total).", "threshold_env": None, "value": None},
        {"id": "high_value", "label": "High-Value Customer",
         "when": f"Lifetime value ≥ ₹{int(cr._HIGH_VALUE_LTV):,}.",
         "threshold_env": "RAG_HIGH_VALUE_LTV", "value": cr._HIGH_VALUE_LTV},
        {"id": "wholesale", "label": "Wholesale Buyer",
         "when": f"Any single order line quantity ≥ {cr._WHOLESALE_QTY}.",
         "threshold_env": "RAG_WHOLESALE_QTY", "value": cr._WHOLESALE_QTY},
        {"id": "long_gap", "label": "Returning After Long Gap",
         "when": f"Idle ≥ {cr._LONG_GAP_DAYS} days since last order.",
         "threshold_env": "RAG_LONG_GAP_DAYS", "value": cr._LONG_GAP_DAYS},
    ]


@router.get("/brain-map")
def brain_map(_=Depends(require_user)):
    """One-shot topology for the Brain-Map graph: every knowledge region with its
    live entry count, how the regions feed each other, the retrieval mechanics, and
    the customer-relationship rules. Read-only aggregation — safe & cheap."""
    from services import core_rules as cr

    s = vs.stats()
    counts = s.get("collections", {}) if isinstance(s, dict) else {}
    available = bool(s.get("available"))

    core_stats = cr.stats()
    open_gaps = 0
    if available:
        try:
            from services import knowledge_gaps as kg
            open_gaps = kg.open_gap_count()
        except Exception:
            open_gaps = counts.get(vs.KNOWLEDGE_GAPS, 0)

    tag_rules = _customer_tag_rules()

    regions = [
        {
            "id": "core_rules", "kind": "core", "label": "Core Rules",
            "icon": "rules", "color": "#f59e0b",
            "count": core_stats["count"], "editable": True,
            "children_kind": "rule",
            "overridden": core_stats["overridden"], "disabled": core_stats["disabled"],
            "description": "Aria's hardcoded persona and selling instincts — the rules baked into every reply.",
            "source": "System prompt (editable per rule)",
        },
        {
            "id": "product_knowledge", "kind": "chroma", "label": "Products",
            "icon": "product", "color": "#2563eb",
            "count": counts.get(vs.PRODUCT_KNOWLEDGE, 0), "editable": True,
            "children_kind": "product",
            "description": "One memory per catalogue product — name, specs, price, delivery, FAQ.",
            "source": "Live catalogue (auto-seeded / reseed)",
        },
        {
            "id": "faq_policy", "kind": "chroma", "label": "FAQ & Policy",
            "icon": "faq", "color": "#0d9488",
            "count": counts.get(vs.FAQ_POLICY, 0), "editable": True,
            "children_kind": "chunk",
            "description": "Store policies, warranty, delivery, payment — chunked from the training doc, uploaded docs and product FAQs.",
            "source": "Training doc + uploaded documents + product FAQs",
        },
        {
            "id": "admin_knowledge", "kind": "chroma", "label": "Team Answers",
            "icon": "learn", "color": "#7c3aed",
            "count": counts.get(vs.ADMIN_KNOWLEDGE, 0), "editable": True,
            "children_kind": "qa",
            "description": "Curated question→answer pairs your team taught. The most trusted source after the live catalogue.",
            "source": "Taught by admin / resolved gaps",
        },
        {
            "id": "knowledge_gaps", "kind": "chroma", "label": "Gaps",
            "icon": "gap", "color": "#dc2626",
            "count": open_gaps, "editable": True,
            "children_kind": "gap",
            "description": "Questions the bot could NOT answer. Answer one and it becomes a live Team Answer instantly.",
            "source": "Logged automatically when Aria misses",
        },
        {
            "id": "customer_memory", "kind": "mysql", "label": "Customer Memory",
            "icon": "people", "color": "#0891b2",
            "count": len(tag_rules), "editable": False,
            "children_kind": "tag",
            "description": "Who each customer is — tags, order history and lifetime value looked up live from the order system for every chat.",
            "source": "MySQL orders (env-tuned thresholds)",
        },
    ]

    # Directed relations between regions (the "chroma DB relations" the graph draws
    # as edges between hubs).
    relations = [
        {"from": "knowledge_gaps", "to": "admin_knowledge", "label": "resolve → teach", "kind": "feeds"},
        {"from": "faq_policy", "to": "core_rules", "label": "policy facts", "kind": "supports"},
        {"from": "product_knowledge", "to": "admin_knowledge", "label": "specs backstop", "kind": "supports"},
    ]

    return {
        "available": available,
        "embedder": s.get("embedder"),
        "embed_model": s.get("embed_model"),
        "path": s.get("path"),
        "total_entries": sum(v for v in counts.values() if isinstance(v, int)),
        "regions": regions,
        "relations": relations,
        "retrieval": {
            **_RETRIEVAL,
            "order": ["Customer Memory (MySQL)", "Products + FAQ (vector search)", "Team Answers (vector search)"],
            "note": "Every customer message is embedded and matched against Products, FAQ and Team Answers; "
                    "the closest chunks plus the customer's own record are injected into Aria's prompt before she replies.",
        },
        "customer_rules": {"tags": tag_rules},
    }


# ── Core rules (editable Layer-1 blocks) ──────────────────────────────────────

@router.get("/core-rules")
def get_core_rules(_=Depends(require_user)):
    """Every hardcoded core-rule block with its effective + default text and
    override state. This is Aria's Layer-1 'instinct' — editable live."""
    from services import core_rules as cr
    return {"blocks": cr.get_blocks(), **cr.stats()}


@router.put("/core-rules/{block_id}")
def update_core_rule(block_id: str, body: CoreRuleUpdate, _=Depends(require_user)):
    """Edit a core rule's text and/or switch it on/off. Takes effect on the very
    next customer message (no restart, no reseed)."""
    from services import core_rules as cr
    if body.text is not None and len(body.text) > 20000:
        raise HTTPException(status_code=400, detail="Rule text is too long (max 20,000 chars).")
    block = cr.set_block(block_id, text=body.text, enabled=body.enabled)
    if block is None:
        raise HTTPException(status_code=404, detail=f"Unknown core rule: {block_id}")
    return {"success": True, "block": block, **cr.stats()}


@router.post("/core-rules/{block_id}/reset")
def reset_core_rule(block_id: str, _=Depends(require_user)):
    """Revert a core rule to its hardcoded default (drops any edit/toggle)."""
    from services import core_rules as cr
    cr.reset_block(block_id)
    block = next((b for b in cr.get_blocks() if b["id"] == block_id), None)
    if block is None:
        raise HTTPException(status_code=404, detail=f"Unknown core rule: {block_id}")
    return {"success": True, "block": block, **cr.stats()}


# NOTE: both routes below MUST stay above the generic "/{collection}" handlers —
# otherwise DELETE /core-rules/{id} is swallowed as collection="core-rules".

@router.post("/core-rules")
def create_core_rule(body: CoreRuleCreate, _=Depends(require_user)):
    """Add a brand-new core rule. It is appended after the built-in blocks, so it
    is the last instruction in Aria's prompt — live on the next message."""
    from services import core_rules as cr
    if len(body.text or "") > 20000:
        raise HTTPException(status_code=400, detail="Rule text is too long (max 20,000 chars).")
    block = cr.add_block(body.title or "", body.text or "")
    if block is None:
        raise HTTPException(status_code=400, detail="Rule text cannot be empty.")
    return {"success": True, "block": block, **cr.stats()}


@router.delete("/core-rules/{block_id}")
def delete_core_rule(block_id: str, _=Depends(require_user)):
    """Delete an admin-authored core rule. Built-in blocks can't be deleted —
    switch them off or reset them instead."""
    from services import core_rules as cr
    if not cr.delete_block(block_id):
        raise HTTPException(status_code=400, detail="Only custom rules can be deleted. Switch a built-in rule off instead.")
    return {"success": True, "id": block_id, **cr.stats()}


# ── Training document & labeled documents (GET relocated above the catch-all so
#    the generic "/{collection}" route doesn't shadow them). ───────────────────

@router.get("/training-doc")
def get_training_doc(_=Depends(require_user)):
    return {"content": ki.read_training_doc()}


@router.get("/documents")
def list_documents(_=Depends(require_user)):
    return {"documents": ki.list_documents()}


@router.get("/{collection}")
def list_or_search(
    collection: str,
    q: str = Query("", description="Search query; empty lists recent entries"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _=Depends(require_user),
):
    _require_collection(collection)
    _require_available()
    query = (q or "").strip()
    if query:
        rows = vs.query(collection, query, k=limit)
        return {"collection": collection, "mode": "search", "query": query, "count": len(rows), "items": rows}
    rows = vs.list_entries(collection, limit=limit, offset=offset)
    return {
        "collection": collection,
        "mode": "list",
        "total": vs.count(collection),
        "offset": offset,
        "count": len(rows),
        "items": rows,
    }


@router.put("/{collection}/{entry_id}")
def update_entry(collection: str, entry_id: str, body: EntryUpdate, _=Depends(require_user)):
    _require_collection(collection)
    _require_available()
    existing = vs.get_one(collection, entry_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Entry not found")

    document = body.document if body.document is not None else existing.get("document") or ""
    metadata = dict(existing.get("metadata") or {})
    if body.metadata:
        metadata.update(body.metadata)
    if not (document or "").strip():
        raise HTTPException(status_code=400, detail="Document text cannot be empty")

    n = vs.upsert(collection, ids=[entry_id], documents=[document], metadatas=[metadata])
    if not n:
        raise HTTPException(status_code=500, detail="Failed to update entry")
    return {"success": True, "id": entry_id, "entry": vs.get_one(collection, entry_id)}


@router.delete("/{collection}/{entry_id}")
def delete_entry(collection: str, entry_id: str, _=Depends(require_user)):
    _require_collection(collection)
    _require_available()
    if not vs.get_one(collection, entry_id):
        raise HTTPException(status_code=404, detail="Entry not found")
    n = vs.delete(collection, [entry_id])
    return {"success": bool(n), "id": entry_id}


# ── Teach the AI a Q&A (admin-curated, live immediately) ──────────────────────

@router.post("/teach")
def teach_qa(body: TeachQA, _=Depends(require_user)):
    """Admin teaches the AI a clean question → answer pair. Stored in the
    admin_knowledge collection (embedded on the QUESTION, never wiped by reseed)
    so similar future customer questions reuse this exact answer — live from the
    next message. Deduped by the normalised question — re-teaching UPDATES it."""
    import hashlib
    import re
    import time

    _require_available()
    question = (body.question or "").strip()
    answer = (body.answer or "").strip()
    if len(question) < 3:
        raise HTTPException(status_code=400, detail="Question is too short.")
    if len(answer) < 2:
        raise HTTPException(status_code=400, detail="Answer is too short.")
    if len(question) > 400 or len(answer) > 1200:
        raise HTTPException(status_code=400, detail="Question/answer too long.")

    norm = re.sub(r"[^0-9a-zऀ-ॿ]+", " ", question.lower()).strip()
    if not norm:
        raise HTTPException(status_code=400, detail="Question has no searchable text.")
    doc_id = f"admin::{hashlib.sha1(norm.encode('utf-8', 'ignore')).hexdigest()[:12]}"

    n = vs.upsert(
        vs.ADMIN_KNOWLEDGE,
        ids=[doc_id],
        documents=[question[:400]],          # embed the QUESTION → match future questions
        metadatas=[{
            "question": question[:300],
            "answer": answer[:1200],
            "source": "manual_teach",
            "created_at": int(time.time()),
        }],
    )
    if not n:
        raise HTTPException(status_code=500, detail="Failed to save the taught answer.")
    return {"success": True, "id": doc_id, "count": vs.count(vs.ADMIN_KNOWLEDGE)}


# ── Knowledge gaps — questions the bot couldn't answer ────────────────────────

class GapResolve(BaseModel):
    answer: str


@router.get("/gaps/list")
def list_knowledge_gaps(
    status: str = Query("open", pattern="^(open|resolved|dismissed|all)$"),
    limit: int = Query(200, ge=1, le=500),
    _=Depends(require_user),
):
    """Unanswered customer questions, most-asked first. The admin resolves each
    with an answer (goes live immediately) or dismisses it."""
    _require_available()
    from services import knowledge_gaps as kg
    items = kg.list_gaps(status=status, limit=limit)
    return {"status": status, "count": len(items), "items": items,
            "open_count": kg.open_gap_count()}


@router.post("/gaps/{gap_id}/resolve")
def resolve_knowledge_gap(gap_id: str, body: GapResolve, _=Depends(require_user)):
    """Answer a gap: the Q→A goes into admin_knowledge (retrieved from the very
    next customer message — no reseed) and the gap is marked resolved."""
    _require_available()
    from services import knowledge_gaps as kg
    entry = kg.resolve_gap(gap_id, body.answer)
    if not entry:
        raise HTTPException(status_code=404, detail="Gap not found or answer empty")
    return {"success": True, "gap_id": gap_id, "admin_entry": entry}


@router.post("/gaps/{gap_id}/dismiss")
def dismiss_knowledge_gap(gap_id: str, _=Depends(require_user)):
    """Dismiss a gap without adding knowledge (spam / not worth answering).
    POST (not DELETE /gaps/{id}) so it can't be shadowed by the generic
    DELETE /{collection}/{entry_id} route registered above."""
    _require_available()
    from services import knowledge_gaps as kg
    if not kg.dismiss_gap(gap_id):
        raise HTTPException(status_code=404, detail="Gap not found")
    return {"success": True, "gap_id": gap_id}


# ── Training document editor (GET is registered above the catch-all) ──────────

@router.put("/training-doc")
async def put_training_doc(body: TrainingDocUpdate, _=Depends(require_user)):
    ki.write_training_doc(body.content)
    await _reseed_faq_only()
    return {"success": True, "length": len(body.content or ""), "faq_count": vs.count(vs.FAQ_POLICY)}


# ── Labeled document upload (company details, policies, etc.) ──────────────────

@router.post("/documents")
async def upload_document(
    file: UploadFile = File(...),
    label: str = Form("document"),
    _=Depends(require_user),
):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="File is empty")
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large (max 8 MB)")
    saved = ki.save_document(label, file.filename or "doc.txt", data)
    await _reseed_faq_only()
    return {"success": True, **saved, "faq_count": vs.count(vs.FAQ_POLICY)}


@router.delete("/documents/{name}")
async def delete_document(name: str, _=Depends(require_user)):
    if not ki.delete_document(name):
        raise HTTPException(status_code=404, detail="Document not found")
    await _reseed_faq_only()
    return {"success": True, "name": name}


@router.post("/reseed")
async def reseed(_=Depends(require_user)):
    """Rebuild product_knowledge + faq_policy from the live catalogue + docs.
    admin_knowledge (team-curated answers) and knowledge_gaps are preserved."""
    _require_available()
    # Run the blocking embed work off the event loop.
    result = await asyncio.to_thread(ki.reseed_all_blocking)
    return {"success": result.get("available", False), **result, **vs.stats()}
