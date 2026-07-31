"""
services/marketing/wallet.py
────────────────────────────
ONE wallet for every rupee the AI spends.

Before this module the codebase had two disconnected spend systems sharing a
single OpenRouter key:
  • chat AI cost as JSON inside chat_messages.meta ($.ai_cost), captured for only
    one of ~10 call sites in services/ai_service.py, and
  • services/reels/store.py's reel_billing_events, with its own ₹ ceiling that
    counted reel spend alone.
Neither could see the other, so no ceiling was ever a real ceiling.

Now every spender — the four agents, the chat bot, the reels pipeline — guards
against and records into the same ledger (mkt_wallet_events), under one policy.

Policy lives in brain_config['mkt_wallet'] rather than a table: it is tiny, it is
read before every billable call, and it must change without a redeploy. The brain
version stamp propagates an edit to every gunicorn worker within ~1s.

The guard contract
  guard(agent) is called immediately BEFORE a billable call and raises
  WalletHalted if the switch is engaged, the global ceiling is reached, or the
  agent's own daily cap is spent. Reaching the ceiling engages the switch and
  persists it, so the halt survives a restart and a human has to decide to resume
  — the same auto-trip behaviour reels already had, applied to everything.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from services import brain_db

from . import config, store

logger = logging.getLogger(__name__)

CONFIG_KEY = "mkt_wallet"
STORAGE = f"mysql:brain_config/{CONFIG_KEY}"

_lock = threading.RLock()
_cache: Optional[Dict[str, Any]] = None
_cache_version: int = -1


class WalletHalted(RuntimeError):
    """Raised instead of spending. The message is shown to the admin verbatim."""


def _defaults() -> Dict[str, Any]:
    return {
        "ceiling_inr": config.DEFAULT_WALLET_CEILING_INR,
        "kill_switch": False,
        "kill_reason": "",
        "alert_at_pct": config.DEFAULT_ALERT_AT_PCT,
        # Per-agent daily caps, keyed by agent id. Absent/0 = uncapped.
        "per_agent_caps": {},
    }


def _clamp(raw: Any) -> Dict[str, Any]:
    out = _defaults()
    if not isinstance(raw, dict):
        return out
    try:
        ceiling = float(raw.get("ceiling_inr", out["ceiling_inr"]))
        out["ceiling_inr"] = max(0.0, min(ceiling, 100_000_000.0))
    except (TypeError, ValueError):
        pass
    out["kill_switch"] = bool(raw.get("kill_switch", False))
    out["kill_reason"] = str(raw.get("kill_reason") or "")[:255]
    try:
        out["alert_at_pct"] = max(1, min(int(raw.get("alert_at_pct", 80)), 100))
    except (TypeError, ValueError):
        pass
    caps = raw.get("per_agent_caps")
    if isinstance(caps, dict):
        clean = {}
        for key, value in caps.items():
            if key not in config.AGENT_IDS:
                continue
            try:
                clean[key] = max(0.0, min(float(value), 1_000_000.0))
            except (TypeError, ValueError):
                continue
        out["per_agent_caps"] = clean
    return out


def get_policy() -> Dict[str, Any]:
    """Live wallet policy, cached against the brain version stamp."""
    global _cache, _cache_version
    version = brain_db.current_version()
    with _lock:
        if _cache is not None and version == _cache_version:
            return _cache
    resolved = _clamp(brain_db.get_json(CONFIG_KEY, default={}))
    with _lock:
        _cache, _cache_version = resolved, version
    return resolved


def update_policy(patch: Dict[str, Any], *, updated_by: str = "") -> Dict[str, Any]:
    """Merge a patch into the policy and publish it to every worker."""
    current = dict(get_policy())
    merged = {**current, **(patch or {})}
    # Turning the switch off by hand is how you resume after an auto-trip; clear
    # the stale reason at the same time so the UI doesn't keep showing it.
    if patch and patch.get("kill_switch") is False:
        merged["kill_reason"] = ""
    clean = _clamp(merged)
    clean["updated_by"] = str(updated_by or "")[:64]
    brain_db.set_json(CONFIG_KEY, clean)
    _invalidate()
    return get_policy()


def _invalidate() -> None:
    global _cache, _cache_version
    with _lock:
        _cache, _cache_version = None, -1


def engage_kill_switch(reason: str) -> None:
    """Trip the switch and persist it, so the halt survives a restart."""
    logger.warning("marketing wallet: kill switch engaged — %s", reason)
    current = dict(get_policy())
    current["kill_switch"] = True
    current["kill_reason"] = str(reason)[:255]
    brain_db.set_json(CONFIG_KEY, _clamp(current))
    _invalidate()


def _start_of_day() -> datetime:
    now = store.now()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


# ── the guard ─────────────────────────────────────────────────────────────────


def guard(agent: str, *, note: str = "") -> None:
    """Call immediately before any billable request. Raises WalletHalted.

    Three gates, cheapest first:
      1. the manual/auto kill switch,
      2. the global ₹ ceiling across every spender,
      3. this agent's own daily ₹ cap.
    """
    policy = get_policy()

    if policy.get("kill_switch"):
        raise WalletHalted(
            policy.get("kill_reason") or "AI wallet kill switch is engaged"
        )

    ceiling = float(policy.get("ceiling_inr") or 0)
    if ceiling > 0:
        spent = store.total_spend_inr()
        if spent >= ceiling:
            reason = f"Wallet ceiling reached: ₹{spent:.2f} ≥ ₹{ceiling:.2f}"
            engage_kill_switch(reason)
            raise WalletHalted(reason)

    cap = float((policy.get("per_agent_caps") or {}).get(agent) or 0)
    if cap > 0:
        today = store.total_spend_inr(since=_start_of_day(), agent=agent)
        if today >= cap:
            raise WalletHalted(
                f"{agent}: daily cap reached (₹{today:.2f} ≥ ₹{cap:.2f}). "
                "It resets at midnight UTC, or raise the cap in the Wallet tab."
            )


def is_halted() -> bool:
    """Cheap check for the UI and for schedulers that shouldn't even start."""
    try:
        guard(config.AGENT_MANAGER)
        return False
    except WalletHalted:
        return True


# ── recording ─────────────────────────────────────────────────────────────────


def record(
    *,
    agent: str,
    kind: str,
    cost_inr: float = 0.0,
    cost_usd: float = 0.0,
    model: Optional[str] = None,
    work_id: Optional[str] = None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    external_ref: Optional[str] = None,
) -> Optional[str]:
    """Append to the ledger. Give either cost_inr or cost_usd — the other is
    derived, so callers never have to know the conversion rate."""
    usd = float(cost_usd or 0)
    inr = float(cost_inr or 0)
    if inr <= 0 and usd > 0:
        inr = config.usd_to_inr(usd)
    elif usd <= 0 and inr > 0 and config.USD_TO_INR:
        usd = round(inr / config.USD_TO_INR, 6)
    return store.record_wallet_event(
        agent=agent, kind=kind, cost_inr=inr, cost_usd=usd, model=model,
        work_id=work_id, tokens_in=tokens_in, tokens_out=tokens_out,
        external_ref=external_ref,
    )


def record_llm_usage(
    *,
    agent: str,
    model: str,
    usage: Optional[dict],
    work_id: Optional[str] = None,
    reported_cost_usd: Optional[float] = None,
) -> Optional[str]:
    """Record one chat-completion call from an OpenRouter `usage` block.

    Prefers OpenRouter's own reported cost when present (it knows the real
    per-model price); falls back to the configured per-million rates, which are
    an estimate and are documented as such in config.py.
    """
    usage = usage or {}
    try:
        tokens_in = int(usage.get("prompt_tokens") or 0)
        tokens_out = int(usage.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        tokens_in = tokens_out = 0

    if reported_cost_usd is not None:
        usd = float(reported_cost_usd or 0)
    else:
        usd = (
            tokens_in / 1_000_000 * config.FALLBACK_COST_IN_PER_M
            + tokens_out / 1_000_000 * config.FALLBACK_COST_OUT_PER_M
        )
    if not tokens_in and not tokens_out and usd <= 0:
        return None  # nothing measurable happened; don't write a noise row
    return record(
        agent=agent, kind="llm", model=model, cost_usd=round(usd, 6),
        work_id=work_id, tokens_in=tokens_in, tokens_out=tokens_out,
    )


# ── status (what the Wallet tab renders) ──────────────────────────────────────


def status(days: int = 30) -> Dict[str, Any]:
    policy = get_policy()
    since = store.now() - timedelta(days=max(1, min(int(days or 30), 365)))
    total = store.total_spend_inr()
    today = store.total_spend_inr(since=_start_of_day())
    period = store.total_spend_inr(since=since)
    ceiling = float(policy.get("ceiling_inr") or 0)
    return {
        "policy": policy,
        "spend": {
            "total_inr": round(total, 2),
            "today_inr": round(today, 2),
            "period_inr": round(period, 2),
            "period_days": days,
        },
        "ceiling_inr": ceiling,
        "remaining_inr": round(max(0.0, ceiling - total), 2) if ceiling > 0 else None,
        "used_pct": round(total / ceiling * 100, 1) if ceiling > 0 else None,
        "halted": bool(policy.get("kill_switch")),
        "halt_reason": policy.get("kill_reason") or "",
        "by_agent": store.spend_breakdown(since=since),
        "agent_caps": policy.get("per_agent_caps") or {},
        "agent_today": {
            agent_id: round(
                store.total_spend_inr(since=_start_of_day(), agent=agent_id), 2
            )
            for agent_id in config.AGENT_IDS
        },
    }
