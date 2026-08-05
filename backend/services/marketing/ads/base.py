"""
services/marketing/ads/base.py
──────────────────────────────
The contract every ad platform adapter implements.

Four operations are all the Ad Agent needs, and keeping the surface this small is
deliberate — each one is a place real money moves, so each one is a place worth
being able to read end to end.

    create_campaign(spec)      → {campaign_id, ...}
    set_status(ref, paused)    → None
    set_budget(ref, inr)       → None
    fetch_insights(days)       → [{campaign_id, name, spend_inr, impressions,
                                   clicks, conversions, ...}]

Two conventions that matter across both platforms:

  • CAMPAIGNS ARE CREATED PAUSED. Neither adapter starts a campaign spending on
    creation. A human turns it on. This is belt-and-braces on top of the approval
    gate: even if a campaign row reaches an adapter unexpectedly, nothing spends
    until somebody deliberately resumes it.

  • MONEY IS INTEGER MINOR UNITS. Both APIs take budgets in the currency's
    smallest unit (paise for INR). Passing rupees where paise are expected is a
    100× budget error in the dangerous direction, so the conversion happens in
    one place here rather than in each adapter.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


class AdsError(RuntimeError):
    """An ad platform call failed. Message is shown to the admin verbatim."""


def rupees_to_minor(amount_inr: float) -> int:
    """₹ → paise, rounded to whole paise.

    Both Meta and Google price budgets in minor units. Getting this wrong is a
    100× error, so it lives in exactly one function that both adapters call.
    """
    try:
        value = float(amount_inr)
    except (TypeError, ValueError) as exc:
        raise AdsError(f"budget must be a number, got {amount_inr!r}") from exc
    if value <= 0:
        raise AdsError("budget must be greater than zero")
    return int(round(value * 100))


def minor_to_rupees(amount_minor: Any) -> float:
    try:
        return round(float(amount_minor) / 100.0, 2)
    except (TypeError, ValueError):
        return 0.0


class AdAdapter:
    """Base class. Subclasses hold a connection dict and its decrypted secret."""

    platform = "base"

    def __init__(self, connection: dict, secret: dict) -> None:
        self.connection = connection or {}
        self.secret = secret or {}
        self.account_ref = str(self.connection.get("account_ref") or "").strip()
        if not self.account_ref:
            raise AdsError(
                f"{self.connection.get('label') or self.platform} has no account id."
            )

    # ── operations ────────────────────────────────────────────────────────────

    def create_campaign(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

    def set_status(self, campaign_ref: str, *, paused: bool) -> None:
        raise NotImplementedError

    def set_budget(self, campaign_ref: str, daily_budget_inr: float) -> None:
        raise NotImplementedError

    def fetch_insights(self, days: int = 7) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def fetch_account_metrics(self, days: int = 30) -> Dict[str, Any]:
        """Whole-account performance for the window, not split by campaign.

        Separate from fetch_insights because it answers a different question and
        is available when that one is not. fetch_insights returns rows for OUR
        campaigns; with none launched it is empty, which is exactly the state the
        Ad Agent is in when it most needs numbers — designing its first campaign.

        The account has history regardless (anything ever run on it), and its
        CPM, CTR and CPC are the benchmarks a budget should be reasoned from:
        "₹500/day at this account's ₹180 CPM buys roughly 2,800 impressions" is a
        proposal grounded in something. Without it the agent picks a budget from
        nowhere.
        """
        raise NotImplementedError

    @staticmethod
    def normalise_account(row: Dict[str, Any], platform: str, days: int) -> Dict[str, Any]:
        """One shape for account metrics regardless of platform.

        Every derived figure guards its own denominator. A brand-new ad account
        legitimately reports zero impressions, and a division there would take
        down the whole metrics panel over an account that simply has no history.
        """
        spend = float(row.get("spend_inr") or 0)
        impressions = int(row.get("impressions") or 0)
        clicks = int(row.get("clicks") or 0)
        reach = int(row.get("reach") or 0)
        conversions = float(row.get("conversions") or 0)
        return {
            "platform": platform,
            "days": days,
            "spend_inr": round(spend, 2),
            "impressions": impressions,
            "reach": reach,
            "clicks": clicks,
            "conversions": conversions,
            "ctr_pct": round(clicks / impressions * 100, 2) if impressions else None,
            "cpc_inr": round(spend / clicks, 2) if clicks else None,
            # Cost per thousand impressions — the figure that turns a rupee
            # budget into an expected audience size.
            "cpm_inr": round(spend / impressions * 1000, 2) if impressions else None,
            "platform_cpa_inr": round(spend / conversions, 2) if conversions else None,
            "frequency": round(impressions / reach, 2) if reach else None,
        }

    # ── shared helpers ────────────────────────────────────────────────────────

    @staticmethod
    def normalise_insight(row: Dict[str, Any]) -> Dict[str, Any]:
        """One shape for the manager's tools regardless of platform."""
        spend = float(row.get("spend_inr") or 0)
        clicks = int(row.get("clicks") or 0)
        impressions = int(row.get("impressions") or 0)
        conversions = float(row.get("conversions") or 0)
        return {
            "campaign_id": str(row.get("campaign_id") or ""),
            "name": row.get("name") or "",
            "platform": row.get("platform") or "",
            "spend_inr": round(spend, 2),
            "impressions": impressions,
            "clicks": clicks,
            "conversions": conversions,
            "ctr_pct": round(clicks / impressions * 100, 2) if impressions else None,
            "cpc_inr": round(spend / clicks, 2) if clicks else None,
            # Cost per acquisition, using the platform's OWN conversion count.
            # This is not the store's revenue — see the note in tools/analytics.py
            # about attribution. Naming it platform_cpa keeps that distinction.
            "platform_cpa_inr": round(spend / conversions, 2) if conversions else None,
        }
