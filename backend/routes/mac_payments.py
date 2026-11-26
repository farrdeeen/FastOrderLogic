"""Mac Payment Approvals API (services/mac_payment_service.py).

Two audiences, two routers:
  router         /mac-payments/*         Super Admin only (Clerk) — switch, credential, status.
  worker_router  /mac-payments/worker/*  the one Mac, bearer credential only — no Clerk.
"""

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from auth.clerk_auth import require_super_admin
from database import get_db
from services import mac_payment_service as mps

router = APIRouter(prefix="/mac-payments", tags=["Mac Payments"])
worker_router = APIRouter(prefix="/mac-payments/worker", tags=["Mac Payments"])


def _actor(user: dict) -> str:
    return str(user.get("email") or user.get("sub") or "unknown")[:191]


class SwitchIn(BaseModel):
    enabled: bool


@router.get("/status")
def status(db: Session = Depends(get_db), _user=Depends(require_super_admin)):
    s = mps.get_settings(db)
    return {
        "enabled": bool(s.get("enabled")),
        "enabled_at": s.get("enabled_at"),
        "updated_by": s.get("updated_by"),
        "updated_at": s.get("updated_at"),
        "worker_registered": bool(s.get("token_hash")),
        "token_created_at": s.get("token_created_at"),
        "last_seen_at": s.get("last_seen_at"),
        "last_seen_info": s.get("last_seen_info"),
        "last_event": s.get("last_event"),
        "last_event_at": s.get("last_event_at"),
        "recent": mps.recent(db),
        "audit": mps.audit(db),
        "worker_log": mps.worker_log(db),
    }


@router.put("/switch")
def switch(payload: SwitchIn, db: Session = Depends(get_db), user=Depends(require_super_admin)):
    mps.set_enabled(db, payload.enabled, _actor(user))
    return {"enabled": payload.enabled}


@router.post("/token")
def issue_token(db: Session = Depends(get_db), user=Depends(require_super_admin)):
    """Shown once. Store it in the Mac's Keychain; issuing again revokes the old one."""
    return {"token": mps.rotate_token(db, _actor(user))}


@router.delete("/token")
def revoke(db: Session = Depends(get_db), user=Depends(require_super_admin)):
    mps.revoke_token(db, _actor(user))
    return {"revoked": True}


@router.post("/requests/{request_id}/retry-receipt")
async def retry_receipt(request_id: int, db: Session = Depends(get_db), _user=Depends(require_super_admin)):
    return await mps.deliver_receipt(db, request_id)


# ── worker ──────────────────────────────────────────────────────────────────

def require_worker(authorization: Optional[str] = Header(None), db: Session = Depends(get_db)):
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not mps.token_valid(db, token):
        raise HTTPException(status_code=401, detail="Invalid worker credential")
    return True


class WorkerEvent(BaseModel):
    at: float
    level: str = Field("INFO", max_length=8)
    msg: str = Field(..., max_length=300)


class HeartbeatIn(BaseModel):
    info: str = Field("", max_length=255)  # counts / version only — never SMS text
    events: List[WorkerEvent] = Field(default_factory=list, max_length=200)


class ApproveIn(BaseModel):
    request_id: int
    version: int
    utr: str = Field(..., min_length=6, max_length=64)
    amount_paise: int = Field(..., gt=0)
    sms_epoch: float  # when the bank SMS arrived
    sms_fingerprint: str = Field(..., min_length=64, max_length=64)  # sha256 of the raw SMS, computed on the Mac
    dry_run: bool = False


@worker_router.get("/pending")
def worker_pending(db: Session = Depends(get_db), _w=Depends(require_worker)):
    mps.check_in(db, "polled")
    return mps.pending_for_worker(db)


@worker_router.post("/heartbeat")
def worker_heartbeat(payload: HeartbeatIn, db: Session = Depends(get_db), _w=Depends(require_worker)):
    mps.check_in(db, payload.info)
    mps.record_worker_log(db, [e.model_dump() for e in payload.events])
    return {"ok": True}


@worker_router.post("/approve")
async def worker_approve(payload: ApproveIn, db: Session = Depends(get_db), _w=Depends(require_worker)):
    result = mps.approve(
        db, request_id=payload.request_id, version=payload.version, utr=payload.utr,
        amount_paise=payload.amount_paise, sms_at=datetime.fromtimestamp(payload.sms_epoch),
        sms_fingerprint=payload.sms_fingerprint, dry_run=payload.dry_run,
    )
    if result["outcome"] == "approved":
        result.update(await mps.deliver_receipt(db, payload.request_id))
        result.update(await mps.tell_accounts(db, payload.request_id))
    elif result["outcome"] == mps.REVIEW:
        mps._event(db, f"Request {payload.request_id} left for manual review: {result['reason']}")
    return result
