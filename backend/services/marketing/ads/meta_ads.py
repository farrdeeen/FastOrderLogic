"""
services/marketing/ads/meta_ads.py
──────────────────────────────────
Meta (Facebook/Instagram) Marketing API adapter.

A Meta campaign is three nested objects and you cannot skip any of them:

    Campaign   objective + status                    /{act_id}/campaigns
      AdSet    budget + targeting + schedule         /{act_id}/adsets
        Ad     the creative                          /{act_id}/ads

The daily budget lives on the AD SET, not the campaign — a detail that is easy to
get wrong because the agent and the UI both talk about "the campaign's budget".
`set_budget` therefore resolves the campaign's ad sets and updates those.

Everything is created PAUSED (see base.py). Meta will happily start delivering
the moment a campaign goes ACTIVE with a funded account, so nothing here does
that; a human does.

Reuses the Graph plumbing in ../channels/meta_graph.py, including its handling of
Meta's habit of returning errors inside a 200 response.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

from ..channels import meta_graph
from ..channels.meta_graph import GraphError
from .base import AdAdapter, AdsError, minor_to_rupees, rupees_to_minor

logger = logging.getLogger(__name__)

# Meta's objective vocabulary changed with Outcome-Driven Ad Experiences; these
# are the current ODAX names. The agent writes prose, so map loosely and fall
# back to traffic rather than failing a whole campaign on a synonym.
_OBJECTIVES = {
    "sales": "OUTCOME_SALES",
    "purchase": "OUTCOME_SALES",
    "purchases": "OUTCOME_SALES",
    "website purchases": "OUTCOME_SALES",
    "conversions": "OUTCOME_SALES",
    "leads": "OUTCOME_LEADS",
    "lead generation": "OUTCOME_LEADS",
    "traffic": "OUTCOME_TRAFFIC",
    "awareness": "OUTCOME_AWARENESS",
    "brand awareness": "OUTCOME_AWARENESS",
    "engagement": "OUTCOME_ENGAGEMENT",
    "app promotion": "OUTCOME_APP_PROMOTION",
}
DEFAULT_OBJECTIVE = "OUTCOME_TRAFFIC"


def map_objective(text: str) -> str:
    key = str(text or "").strip().lower()
    if key in _OBJECTIVES:
        return _OBJECTIVES[key]
    for phrase, value in _OBJECTIVES.items():
        if phrase in key:
            return value
    return DEFAULT_OBJECTIVE


class MetaAdsAdapter(AdAdapter):
    platform = "meta"

    def __init__(self, connection: dict, secret: dict) -> None:
        super().__init__(connection, secret)
        # Meta ad account ids are "act_<digits>"; accept either form so an admin
        # pasting the bare number from Ads Manager still works.
        if not self.account_ref.startswith("act_"):
            self.account_ref = f"act_{self.account_ref}"
        self.token = meta_graph.token_from(connection, secret)

    # ── create ────────────────────────────────────────────────────────────────

    def create_campaign(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        objective = map_objective(spec.get("objective"))
        name = str(spec.get("name") or spec.get("objective") or "mTm campaign")[:100]
        budget_minor = rupees_to_minor(spec.get("daily_budget_inr"))

        campaign = meta_graph.post(
            f"/{self.account_ref}/campaigns",
            token=self.token,
            data={
                "name": name,
                "objective": objective,
                "status": "PAUSED",  # never self-starting
                "special_ad_categories": json.dumps([]),
            },
            context="meta create campaign",
        )
        campaign_id = campaign.get("id")
        if not campaign_id:
            raise AdsError(f"Meta returned no campaign id: {str(campaign)[:200]}")

        # The ad set carries the money and the targeting.
        try:
            adset = meta_graph.post(
                f"/{self.account_ref}/adsets",
                token=self.token,
                data={
                    "name": f"{name} — ad set"[:100],
                    "campaign_id": campaign_id,
                    "daily_budget": budget_minor,
                    "billing_event": "IMPRESSIONS",
                    "optimization_goal": _optimisation_for(objective),
                    "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
                    "targeting": json.dumps(_targeting(spec)),
                    "status": "PAUSED",
                },
                context="meta create ad set",
            )
        except GraphError as exc:
            # A campaign with no ad set spends nothing, but it clutters Ads
            # Manager and would confuse the admin. Say what was left behind.
            raise AdsError(
                f"{exc} — campaign {campaign_id} was created but has no ad set; "
                "delete it in Ads Manager or add the ad set by hand."
            ) from exc

        return {
            "campaign_id": str(campaign_id),
            "adset_id": str(adset.get("id") or ""),
            "objective": objective,
            "daily_budget_inr": minor_to_rupees(budget_minor),
            "status": "PAUSED",
            "platform": "meta",
            "note": (
                "Created paused. Nothing will be delivered or charged until it is "
                "turned on in Ads Manager."
            ),
        }

    # ── control ───────────────────────────────────────────────────────────────

    def set_status(self, campaign_ref: str, *, paused: bool) -> None:
        meta_graph.post(
            f"/{campaign_ref}",
            token=self.token,
            data={"status": "PAUSED" if paused else "ACTIVE"},
            context="meta set campaign status",
        )

    def _adset_ids(self, campaign_ref: str) -> List[str]:
        body = meta_graph.get(
            f"/{campaign_ref}/adsets",
            token=self.token,
            params={"fields": "id", "limit": 100},
            context="meta list ad sets",
        )
        return [str(row.get("id")) for row in (body.get("data") or []) if row.get("id")]

    def set_budget(self, campaign_ref: str, daily_budget_inr: float) -> None:
        """Budget lives on the ad set, so update those rather than the campaign."""
        budget_minor = rupees_to_minor(daily_budget_inr)
        adset_ids = self._adset_ids(campaign_ref)
        if not adset_ids:
            raise AdsError(
                f"Campaign {campaign_ref} has no ad sets, so there is no budget to "
                "change."
            )
        for adset_id in adset_ids:
            meta_graph.post(
                f"/{adset_id}",
                token=self.token,
                data={"daily_budget": budget_minor},
                context="meta set ad set budget",
            )

    # ── insights ──────────────────────────────────────────────────────────────

    def fetch_insights(self, days: int = 7) -> List[Dict[str, Any]]:
        """One row PER CAMPAIGN PER DAY.

        `time_increment: 1` is what makes the daily breakdown happen, and it is
        load-bearing: without it Meta returns one cumulative row for the whole
        window, and an ingestion that runs daily would add that cumulative figure
        to the ledger again every day. Per-day rows are discrete facts that can be
        deduplicated on (platform, campaign, date).
        """
        preset = "last_7d" if days <= 7 else ("last_30d" if days <= 30 else "last_90d")
        body = meta_graph.get(
            f"/{self.account_ref}/insights",
            token=self.token,
            params={
                "level": "campaign",
                "date_preset": preset,
                "time_increment": 1,
                "fields": "campaign_id,campaign_name,spend,impressions,clicks,actions",
                "limit": 500,
            },
            context="meta insights",
        )
        out = []
        for row in body.get("data") or []:
            insight = self.normalise_insight({
                "campaign_id": row.get("campaign_id"),
                "name": row.get("campaign_name"),
                "platform": "meta",
                # Meta reports spend in the ACCOUNT currency as a decimal string,
                # not minor units — unlike budgets. Assumed INR because the ad
                # account belongs to an Indian business; a non-INR account would
                # need converting here.
                "spend_inr": row.get("spend"),
                "impressions": row.get("impressions"),
                "clicks": row.get("clicks"),
                "conversions": _conversions(row.get("actions")),
            })
            insight["date"] = str(row.get("date_start") or "")
            out.append(insight)
        return out

    def fetch_account_metrics(self, days: int = 30) -> Dict[str, Any]:
        """Account totals for the window — no campaign breakdown, no time split.

        Deliberately NOT `time_increment: 1` here: this is one cumulative row by
        design, and it never reaches the ledger (insights.ingest_platform is what
        writes spend, and it reads fetch_insights). Reporting only.
        """
        preset = "last_7d" if days <= 7 else ("last_30d" if days <= 30 else "last_90d")
        body = meta_graph.get(
            f"/{self.account_ref}/insights",
            token=self.token,
            params={
                "level": "account",
                "date_preset": preset,
                # reach and frequency are account-level facts Meta will not give
                # at campaign level in the same call, and reach is what makes
                # "how many people did we actually get in front of" answerable.
                "fields": "spend,impressions,reach,clicks,frequency,actions",
                "limit": 1,
            },
            context="meta account insights",
        )
        rows = body.get("data") or []
        row = rows[0] if rows else {}
        return self.normalise_account({
            "spend_inr": row.get("spend"),
            "impressions": row.get("impressions"),
            "reach": row.get("reach"),
            "clicks": row.get("clicks"),
            "conversions": _conversions(row.get("actions")),
        }, "meta", days)


def _optimisation_for(objective: str) -> str:
    return {
        "OUTCOME_SALES": "OFFSITE_CONVERSIONS",
        "OUTCOME_LEADS": "LEAD_GENERATION",
        "OUTCOME_TRAFFIC": "LINK_CLICKS",
        "OUTCOME_AWARENESS": "REACH",
        "OUTCOME_ENGAGEMENT": "POST_ENGAGEMENT",
        "OUTCOME_APP_PROMOTION": "LINK_CLICKS",
    }.get(objective, "LINK_CLICKS")


def _targeting(spec: Dict[str, Any]) -> Dict[str, Any]:
    """A conservative default: India, adults.

    The agent describes an audience in prose, which cannot be turned into Meta's
    interest/behaviour ids without a lookup the Ad Agent has no tool for. Rather
    than guess at interest targeting — which quietly wastes budget — the spec's
    prose is carried on the work row for a human to refine in Ads Manager.
    """
    geo = spec.get("geo_countries") or ["IN"]
    return {
        "geo_locations": {"countries": list(geo)},
        "age_min": int(spec.get("age_min") or 18),
        "age_max": int(spec.get("age_max") or 65),
    }


def _conversions(actions: Any) -> float:
    """Total purchase-ish conversions out of Meta's `actions` array."""
    if not isinstance(actions, list):
        return 0.0
    wanted = {"purchase", "offsite_conversion.fb_pixel_purchase",
              "onsite_conversion.purchase", "lead"}
    total = 0.0
    for action in actions:
        if not isinstance(action, dict):
            continue
        if str(action.get("action_type") or "") in wanted:
            try:
                total += float(action.get("value") or 0)
            except (TypeError, ValueError):
                continue
    return total
