"""
routes/knowledge.py
───────────────────
Admin API for the sales agent's RAG knowledge base (MySQL-backed brain store).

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

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from auth.clerk_auth import get_current_user as require_user, require_page
from services import brain_store as vs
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
    # A brand-new admin-authored rule, appended after the built-in blocks of the
    # branch it is filed under. `group` omitted = the always-on core prompt, which
    # is what every rule created before branches existed did.
    title: Optional[str] = None
    text: str
    group: Optional[str] = None


class TraceQuery(BaseModel):
    # A customer message to run through the live retrieval. `product_hint` mirrors
    # the chat pipeline: when a product is already in focus its name is prefixed
    # onto the knowledge query, so "iski warranty?" still reaches that product.
    q: str
    product_hint: Optional[str] = None


class BrainSettingsUpdate(BaseModel):
    # Partial patch of the retrieval / customer-tag knobs; `reset` drops them all
    # back to their defaults.
    settings: Optional[dict] = None
    reset: bool = False


class TeachQA(BaseModel):
    question: str
    answer: str


def _require_collection(collection: str) -> str:
    if collection not in vs.COLLECTIONS:
        raise HTTPException(status_code=404, detail=f"Unknown collection: {collection}")
    return collection


def _require_available() -> None:
    if not vs.is_available():
        raise HTTPException(
            status_code=503,
            detail="Knowledge base is unavailable on the server — the brain tables "
                   "(brain_entries / brain_config) could not be reached in MySQL.",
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

# Retrieval config — read from the Brain-Map settings store, which is the SAME
# store services/customer_rag.py reads on every customer message. (It used to be a
# hand-copied literal here, which silently drifted from the real values.)
def _retrieval_config() -> dict:
    from services import brain_settings
    s = brain_settings.get_settings()
    return {
        "knowledge_k": s["knowledge_k"],
        "product_k": s["product_k"],
        "faq_k": s["faq_k"],
        "admin_k": s["admin_k"],
        "admin_distance_threshold": s["admin_distance_threshold"],
        "embed_window_tokens": 512,
    }


def _customer_tag_rules() -> list[dict]:
    """The five relationship tags Aria infers from MySQL order history, with their
    live thresholds — read from the same Brain-Map settings store the tagging code
    reads, so the map can never drift from the behaviour."""
    from services import brain_settings
    s = brain_settings.get_settings()
    return [
        {"id": "existing", "label": "Existing Customer",
         "when": "Has at least 1 non-rejected order.", "setting_key": None, "value": None},
        {"id": "repeat", "label": "Repeat Buyer",
         "when": "2+ paid orders (or 2+ orders total).", "setting_key": None, "value": None},
        {"id": "high_value", "label": "High-Value Customer",
         "when": f"Lifetime value ≥ ₹{int(s['high_value_ltv']):,}.",
         "setting_key": "high_value_ltv", "value": s["high_value_ltv"]},
        {"id": "wholesale", "label": "Wholesale Buyer",
         "when": f"Any single order line quantity ≥ {int(s['wholesale_qty'])}.",
         "setting_key": "wholesale_qty", "value": s["wholesale_qty"]},
        {"id": "long_gap", "label": "Returning After Long Gap",
         "when": f"Idle ≥ {int(s['long_gap_days'])} days since last order.",
         "setting_key": "long_gap_days", "value": s["long_gap_days"]},
    ]


@router.get("/brain-map")
def brain_map(_=Depends(require_user)):
    """One-shot topology for the Brain-Map graph: every knowledge region with its
    live entry count, how the regions feed each other, the retrieval mechanics, and
    the customer-relationship rules. Read-only aggregation — safe & cheap."""
    from services import brain_db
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

    # Blocks filed under a branch group are drawn on that branch, not under Core
    # Rules. `rule_group` is what tells the graph which blocks belong to a hub —
    # null means "everything that is not on a branch". The frontend reads these
    # instead of keeping its own copy of the branch names, which could drift.
    ws_rules = core_stats.get("by_group", {}).get(cr.GROUP_WHOLESALE, 0)
    cm_rules = core_stats.get("by_group", {}).get(cr.GROUP_CUSTOMER, 0)

    regions = [
        {
            "id": "core_rules", "kind": "core", "label": "Core Rules",
            "icon": "rules", "color": "#f59e0b",
            "count": core_stats["count"], "editable": True,
            "children_kind": "rule",
            "rule_group": None, "addable_group": cr.GROUP_CUSTOM,
            "overridden": core_stats["overridden"], "disabled": core_stats["disabled"],
            "description": "Every instruction that reaches a language model: Aria's persona and selling "
                           "rules, the per-situation handoff directives, the helper prompts that pick the "
                           "code path, and the fixed messages. Nothing is hardcoded out of view.",
            "source": "Prompt blocks (editable per rule)",
        },
        {
            # A BRANCH of the core rules, not a separate store: these blocks live in
            # the same block registry but fire only inside a wholesale negotiation,
            # so a retail buyer is never told about slabs or bulk concessions.
            "id": "wholesale_agent", "kind": "core", "label": "Wholesale Agent",
            "icon": "rules", "color": "#059669",
            "count": ws_rules,
            "editable": True, "children_kind": "rule",
            "rule_group": cr.GROUP_WHOLESALE, "addable_group": cr.GROUP_WHOLESALE,
            "description": "Aria's negotiating branch for bulk buyers — how she works down the price "
                           "ladder, collects a GST number, and when she hands over to the sales team. "
                           "The PRICE itself is never here: it is computed per step from the wholesale "
                           "price book so the floor can't be talked out of her.",
            "source": "Prompt blocks (Wholesale Agent)",
        },
        {
            "id": "product_knowledge", "kind": "memory", "label": "Products",
            "icon": "product", "color": "#2563eb",
            "count": counts.get(vs.PRODUCT_KNOWLEDGE, 0), "editable": True,
            "children_kind": "product",
            "description": "One memory per catalogue product — name, specs, price, delivery, FAQ.",
            "source": "Live catalogue (auto-seeded / reseed)",
        },
        {
            "id": "faq_policy", "kind": "memory", "label": "FAQ & Policy",
            "icon": "faq", "color": "#0d9488",
            "count": counts.get(vs.FAQ_POLICY, 0), "editable": True,
            "children_kind": "chunk",
            "description": "One memory per product FAQ from the live catalogue. Store POLICY is not here — "
                           "it lives in Core Rules, where it reaches every reply and is editable above.",
            "source": "Product FAQs (live catalogue)",
        },
        {
            "id": "admin_knowledge", "kind": "memory", "label": "Team Answers",
            "icon": "learn", "color": "#7c3aed",
            "count": counts.get(vs.ADMIN_KNOWLEDGE, 0), "editable": True,
            "children_kind": "qa",
            "description": "Curated question→answer pairs your team taught. The most trusted source after the live catalogue.",
            "source": "Taught by admin / resolved gaps",
        },
        {
            "id": "knowledge_gaps", "kind": "memory", "label": "Gaps",
            "icon": "gap", "color": "#dc2626",
            "count": open_gaps, "editable": True,
            "children_kind": "gap",
            "description": "Questions the bot could NOT answer. Answer one and it becomes a live Team Answer instantly.",
            "source": "Logged automatically when Aria misses",
        },
        {
            # Two kinds of child: the tags MySQL computes (read-only facts) and the
            # rules that tell Aria what to DO with them (editable). Those rules used
            # to be literals inside services/customer_rag.py — invisible here while
            # travelling with every single reply.
            "id": "customer_memory", "kind": "mysql", "label": "Customer Memory",
            "icon": "people", "color": "#0891b2",
            "count": len(tag_rules) + cm_rules, "editable": True,
            "children_kind": "tag",
            "rule_group": cr.GROUP_CUSTOMER, "addable_group": cr.GROUP_CUSTOMER,
            "description": "Who each customer is — tags, order history and lifetime value looked up live from "
                           "the order system for every chat, plus the rules that decide how Aria uses them "
                           "(re-selling to someone who just paid, reusing a saved address, and so on).",
            "source": "MySQL orders (read-only) + prompt blocks",
        },
    ]

    # Directed relations between regions — the edges the graph draws between hubs.
    relations = [
        {"from": "knowledge_gaps", "to": "admin_knowledge", "label": "resolve → teach", "kind": "feeds"},
        {"from": "faq_policy", "to": "core_rules", "label": "policy facts", "kind": "supports"},
        {"from": "product_knowledge", "to": "admin_knowledge", "label": "specs backstop", "kind": "supports"},
        {"from": "core_rules", "to": "wholesale_agent", "label": "bulk buyer → branch", "kind": "feeds"},
        {"from": "customer_memory", "to": "wholesale_agent", "label": "Wholesale tag", "kind": "supports"},
    ]

    return {
        "available": available,
        "brain_version": brain_db.current_version(),
        # The groups an admin may file a new rule under, and the ones the graph
        # draws as their own branch. Served so the UI never hardcodes them.
        "addable_groups": list(cr.ADDABLE_GROUPS),
        "branch_groups": list(cr.BRANCH_GROUPS),
        "embedder": s.get("embedder"),
        "embed_model": s.get("embed_model"),
        "path": s.get("path"),
        "total_entries": sum(v for v in counts.values() if isinstance(v, int)),
        "regions": regions,
        "relations": relations,
        "retrieval": {
            **_retrieval_config(),
            "order": ["Customer Memory (MySQL)", "Products + FAQ (vector search)", "Team Answers (vector search)"],
            "note": "Every customer message is embedded and matched against Products, FAQ and Team Answers "
                    "(exact cosine search over the vectors stored in MySQL); the closest chunks plus the "
                    "customer's own record are injected into Aria's prompt before she replies. Any edit is "
                    "live on the next message, on every worker.",
        },
        "customer_rules": {"tags": tag_rules},
    }


@router.get("/brain-map/prompt")
async def brain_map_prompt(_=Depends(require_user)):
    """The LIVE system prompt, layer by layer — literally what the next customer
    message will be answered with.

    This is the answer to "I edited a rule in the Brain Map, did it actually take
    effect?": the layers come from ai_service.build_prompt_layers(), which
    generate_reply() does nothing but join around the per-message context, so an
    edit that isn't visible here is not in the live prompt either.

    `after_context` marks the layers appended AFTER the retrieved knowledge — the
    last thing the model reads, and therefore the ones that win a contradiction."""
    from services.ai_service import build_prompt_layers
    from services import brain_db
    from services import core_rules as cr

    # A language is passed so the trailing language directive is rendered too; the
    # live prompt uses whatever the customer's detected language is.
    layers = await build_prompt_layers(language="hi")
    blocks = cr.get_blocks()
    return {
        "layers": [{**layer, "chars": len(layer.get("text") or "")} for layer in layers],
        "total_chars": sum(len(layer.get("text") or "") for layer in layers),
        "links": next((layer.get("links") for layer in layers if layer["id"] == "shareable_links"), []),
        "core_rules": {
            # NOTE: keep cr.stats() nested — it has its own int "disabled"/"count"
            # keys that would shadow these lists if spread in alongside them.
            "active": [{"id": b["id"], "title": b["title"], "overridden": b["overridden"], "custom": b.get("custom", False)}
                       for b in blocks if b["enabled"]],
            "disabled": [{"id": b["id"], "title": b["title"]} for b in blocks if not b["enabled"]],
            "stats": cr.stats(),
        },
        "storage": cr.STORAGE,
        "brain_version": brain_db.current_version(),
    }


@router.post("/brain-map/trace")
def brain_map_trace(body: TraceQuery, _=Depends(require_user)):
    """Trace one customer message through the brain: every memory the retrieval
    considered, which ones actually reach Aria's prompt, and why each of the rest
    was dropped (ranked out, duplicate, weaker than the match threshold).

    Runs the live ranking in services/customer_rag.py — not an approximation of it
    — so the graph lights up the real path to the answer."""
    _require_available()
    from services import customer_rag as cr
    from services import core_rules as core

    query = (body.q or "").strip()
    if len(query) < 2:
        raise HTTPException(status_code=400, detail="Type at least 2 characters to trace.")

    result = cr.trace_retrieval(query, product_hint=(body.product_hint or "").strip())

    # Core Rules and Customer Memory are not retrieved by similarity — every ENABLED
    # rule and every tag is injected into literally every reply. The map needs them
    # marked as firing, or a trace would show them dark and imply the opposite.
    # "Always on" means exactly that: the Layer-1 prompt blocks joined into EVERY
    # reply, plus the Customer-Memory rules, which ride along with the customer's
    # record on every message. Situational directives, helper-LLM prompts, fixed
    # messages and the Wholesale branch fire only in their own situation, so
    # listing them here would light up leaves with nothing to do with this message.
    _blocks = core.get_blocks()
    _always = [b for b in _blocks
               if b["kind"] == core.KIND_PROMPT and b["group"] not in core.BRANCH_GROUPS]
    # The Customer-Memory rules travel with the customer's record, so they fire on
    # every message this customer sends — the same "always on" as a Layer-1 rule,
    # just scoped to that branch. A switched-off one stays dark, like a core rule.
    _cm = [b for b in _blocks if b["group"] == core.GROUP_CUSTOMER]
    result["always_on"] = {
        "core_rules": [{"id": b["id"], "title": b["title"]} for b in _always if b["enabled"]],
        "core_rules_disabled": [{"id": b["id"], "title": b["title"]} for b in _always if not b["enabled"]],
        "customer_memory": (
            [{"id": t["id"], "label": t["label"]} for t in _customer_tag_rules()]
            + [{"id": b["id"], "label": b["title"]} for b in _cm if b["enabled"]]
        ),
    }
    return result


# ── Brain settings (retrieval sizes + customer-tag thresholds) ────────────────

@router.get("/brain-settings")
def get_brain_settings(_=Depends(require_user)):
    """Every tunable knob with its value, default, range and plain-English help."""
    from services import brain_settings
    return brain_settings.describe()


@router.put("/brain-settings")
def put_brain_settings(body: BrainSettingsUpdate, _=Depends(require_user)):
    """Retune retrieval / customer tagging. Live on the next customer message —
    no restart, no reseed. Values are clamped to their safe range server-side."""
    from services import brain_settings
    if body.reset:
        brain_settings.reset_settings()
    elif body.settings:
        brain_settings.update_settings(body.settings)
    else:
        raise HTTPException(status_code=400, detail="Nothing to update.")
    return {"success": True, **brain_settings.describe()}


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
    """Add a brand-new rule to a branch. It is appended after that branch's built-in
    blocks, so it is the last instruction Aria reads there — live on the next
    message. Omit `group` for the always-on core prompt."""
    from services import core_rules as cr
    if len(body.text or "") > 20000:
        raise HTTPException(status_code=400, detail="Rule text is too long (max 20,000 chars).")
    group = body.group or cr.GROUP_CUSTOM
    if group not in cr.ADDABLE_GROUPS:
        raise HTTPException(
            status_code=400,
            detail=f"Rules can only be added to: {', '.join(cr.ADDABLE_GROUPS)}.",
        )
    block = cr.add_block(body.title or "", body.text or "", group=group)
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


@router.post("/reseed")
async def reseed(_=Depends(require_user)):
    """Rebuild product_knowledge + faq_policy from the live catalogue + docs.
    admin_knowledge (team-curated answers) and knowledge_gaps are preserved."""
    _require_available()
    # Run the blocking embed work off the event loop.
    result = await asyncio.to_thread(ki.reseed_all_blocking)
    return {"success": result.get("available", False), **result, **vs.stats()}
