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


# ── Training document editor ──────────────────────────────────────────────────

@router.get("/training-doc")
def get_training_doc(_=Depends(require_user)):
    return {"content": ki.read_training_doc()}


@router.put("/training-doc")
async def put_training_doc(body: TrainingDocUpdate, _=Depends(require_user)):
    ki.write_training_doc(body.content)
    await _reseed_faq_only()
    return {"success": True, "length": len(body.content or ""), "faq_count": vs.count(vs.FAQ_POLICY)}


# ── Labeled document upload (company details, policies, etc.) ──────────────────

@router.get("/documents")
def list_documents(_=Depends(require_user)):
    return {"documents": ki.list_documents()}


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
