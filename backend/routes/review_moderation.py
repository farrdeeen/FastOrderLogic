"""
routes/review_moderation.py
───────────────────────────
Dashboard → Reviews tab: approve or reject buyer reviews before mtm-store shows them.

`reviews` belongs to mtm-store. Moderation needs a `reviews.status` column
('pending' | 'approved' | 'rejected') that mtm-store adds and filters its product
pages on; FOL never ALTERs the table. Until that column exists the tab lists the
reviews read-only and says why the buttons are off.

Rejecting is for spam, abuse, personal data or a review that is not about the
product. An honest low rating must be approved: hiding negative reviews breaks
Google's review policy and India's IS 19000:2022 / CCPA guidance on online reviews.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from auth.clerk_auth import require_feature
from database import SessionLocal
from services.review_requests import now_ist

router = APIRouter(prefix="/reviews", tags=["Review Moderation"])
require_reviews = require_feature("review-moderation")

STATUSES = ("pending", "approved", "rejected")
STORE_PRODUCT_URL = "https://mtm-store.com/shop/"


def _columns(db) -> set:
    return {r[0] for r in db.execute(text("SHOW COLUMNS FROM reviews"))}


def _has_status(db) -> bool:
    return "status" in _columns(db)


@router.get("/moderation")
def list_reviews(status: str = "pending", limit: int = 100, _user=Depends(require_reviews)):
    db = SessionLocal()
    try:
        cols = _columns(db)
        ready = "status" in cols
        # order_id / source / status arrive with mtm-store's table script.
        optional = ", ".join(f"r.{c}" if c in cols else f"NULL AS {c}" for c in ("order_id", "source", "status"))
        where, params = "", {"lim": max(1, min(limit, 300))}
        if ready and status in STATUSES:
            where, params["st"] = "WHERE r.status = :st", status
        rows = db.execute(text(f"""
            SELECT r.review_id, r.product_id, p.name AS product_name, p.slug, r.rating, r.description,
                   r.created_at, {optional},
                   cu.name AS customer_name, cu.mobile
            FROM reviews r
            LEFT JOIN products p ON p.product_id = r.product_id
            LEFT JOIN customer cu ON cu.customer_id = r.customer_id
            {where}
            ORDER BY r.created_at DESC, r.review_id DESC
            LIMIT :lim
        """), params).mappings().all()
        counts = {}
        if ready:
            counts = {k: n for k, n in db.execute(text("SELECT status, COUNT(*) FROM reviews GROUP BY status"))}
        return {
            "ready": ready,
            "counts": counts,
            "items": [{
                **{k: v for k, v in dict(r).items() if k != "created_at"},
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "page_url": STORE_PRODUCT_URL + r["slug"] if r["slug"] else None,
                "needs_follow_up": (r["rating"] or 0) <= 2,
            } for r in rows],
        }
    finally:
        db.close()


class Decision(BaseModel):
    status: str


@router.post("/moderation/{review_id}")
def decide(review_id: int, body: Decision, _user=Depends(require_reviews)):
    if body.status not in ("approved", "rejected"):
        raise HTTPException(400, "status must be approved or rejected")
    db = SessionLocal()
    try:
        if not _has_status(db):
            raise HTTPException(409, "mtm-store has not added reviews.status yet, so approval cannot be saved.")
        res = db.execute(
            text("UPDATE reviews SET status = :st, updated_at = :now WHERE review_id = :id"),
            {"st": body.status, "now": now_ist(), "id": review_id},
        )
        db.commit()
        if res.rowcount != 1:
            raise HTTPException(404, "Review not found")
        return {"review_id": review_id, "status": body.status}
    finally:
        db.close()


# ── Message flow: what goes to the buyer, when, and in which words ───────────

def _template_text(t: dict) -> dict:
    comps = {str(c.get("type") or "").upper(): c for c in t.get("components") or []}
    return {
        "id": t.get("id"),
        "status": t.get("status"),
        "category": t.get("category"),
        "body": (comps.get("BODY") or {}).get("text") or "",
        "footer": (comps.get("FOOTER") or {}).get("text") or "",
        "buttons": [b.get("text") for b in (comps.get("BUTTONS") or {}).get("buttons") or []],
        "rejected_reason": t.get("rejected_reason"),
    }


@router.get("/flow")
async def get_flow(_user=Depends(require_reviews)):
    from services import review_requests as rr
    from services import whatsapp_templates as wt

    db = SessionLocal()
    try:
        cfg = rr.settings(db)
    finally:
        db.close()
    templates, error = {}, ""
    try:
        for t in await wt.list_templates():
            if t.get("name") in (rr.TEMPLATE_NAME, "order_dispatched"):
                templates.setdefault(t["name"], {})[t.get("language")] = _template_text(t)
    except Exception as exc:
        error = str(exc)[:300]
    return {
        "settings": cfg,
        "enabled": rr._enabled(),
        "start": rr._start().date().isoformat(),
        "templates": templates,
        "template_error": error,
    }


class FlowSettings(BaseModel):
    values: dict


@router.put("/flow/settings")
def put_flow_settings(body: FlowSettings, _user=Depends(require_reviews)):
    from services import review_requests as rr

    db = SessionLocal()
    try:
        return {"settings": rr.save_settings(db, body.values)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    finally:
        db.close()


class TemplateEdit(BaseModel):
    language: str
    body: str


@router.post("/flow/template")
async def edit_review_template(body: TemplateEdit, _user=Depends(require_reviews)):
    """Re-submit the review_request wording to Meta. It goes back into review;
    Meta allows about one edit a day per template."""
    import httpx

    from services import review_requests as rr
    from services import whatsapp_templates as wt

    spec = next((s for s in rr.TEMPLATE_SPECS if s["language"] == body.language), None)
    if not spec:
        raise HTTPException(400, "language must be en or hi")
    text_ = body.body.strip()
    if sorted(set(wt.VAR_RE.findall(text_))) != ["1", "2"]:
        raise HTTPException(400, "Keep both {{1}} (name) and {{2}} (product) in the text.")
    try:
        comps = wt.build_create_components({**spec, "body": text_})
        current = next((t for t in await wt.list_templates()
                        if t.get("name") == rr.TEMPLATE_NAME and t.get("language") == body.language), None)
        if not current:
            raise wt.TemplateError("The review_request template was not found on Meta.")
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(f"{wt._GRAPH}/{current['id']}", json={"components": comps}, headers=wt._HEADERS)
        wt._graph_error(resp, "Editing the template")
    except wt.TemplateError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "status": "submitted to Meta for review"}
