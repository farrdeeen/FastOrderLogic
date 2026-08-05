"""
services/marketing/ads/google_ads.py
────────────────────────────────────
Google Ads adapter, over the REST interface.

Deliberately REST rather than the official `google-ads` library: that package
pulls in protobuf, grpcio and a chain of transitive pins, and this codebase's
dependency situation is already tight enough that adding httpx to
requirements.txt broke a deploy. REST needs nothing but `requests`.

Two things about Google Ads that differ from Meta and cause most of the friction:

  • THE DEVELOPER TOKEN. Every request carries a `developer-token` header that is
    separate from OAuth and has to be approved by Google (Basic Access review,
    typically weeks). Without it every call returns the same unhelpful
    PERMISSION_DENIED, so it is checked up front with a message that says so.

  • BUDGETS ARE A SEPARATE RESOURCE. You cannot set a budget on a campaign
    directly; you create a CampaignBudget and reference it. `set_budget`
    therefore has to resolve the campaign's budget resource first.

Money is in "micros" (1 unit = 1,000,000 micros) rather than minor units, so this
adapter does NOT use base.rupees_to_minor.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

import requests

from .base import AdAdapter, AdsError

logger = logging.getLogger(__name__)

API_VERSION = os.getenv("GOOGLE_ADS_API_VERSION", "v18")
BASE_URL = f"https://googleads.googleapis.com/{API_VERSION}"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TIMEOUT = int(os.getenv("MKT_GOOGLE_ADS_TIMEOUT_SECONDS", "60"))


def rupees_to_micros(amount_inr: float) -> int:
    try:
        value = float(amount_inr)
    except (TypeError, ValueError) as exc:
        raise AdsError(f"budget must be a number, got {amount_inr!r}") from exc
    if value <= 0:
        raise AdsError("budget must be greater than zero")
    return int(round(value * 1_000_000))


def micros_to_rupees(micros: Any) -> float:
    try:
        return round(float(micros) / 1_000_000.0, 2)
    except (TypeError, ValueError):
        return 0.0


class GoogleAdsAdapter(AdAdapter):
    platform = "google"

    def __init__(self, connection: dict, secret: dict) -> None:
        super().__init__(connection, secret)
        # Customer ids are shown as 123-456-7890 but the API wants bare digits.
        self.customer_id = "".join(ch for ch in self.account_ref if ch.isdigit())
        if not self.customer_id:
            raise AdsError(f"'{self.account_ref}' is not a Google Ads customer id.")

        self.developer_token = str(self.secret.get("developer_token") or "")
        if not self.developer_token:
            raise AdsError(
                "This Google Ads connection has no developer token. Google requires "
                "one on every request, and it has to be approved by them (Basic "
                "Access) — that review takes weeks, so start it early. Until then "
                "campaigns stay as drafts."
            )
        self._access_token: Optional[str] = None
        self.login_customer_id = "".join(
            ch for ch in str(self.secret.get("login_customer_id") or "") if ch.isdigit()
        )

    # ── auth ──────────────────────────────────────────────────────────────────

    def _token(self) -> str:
        if self._access_token:
            return self._access_token
        missing = [k for k in ("refresh_token", "client_id", "client_secret")
                   if not self.secret.get(k)]
        if missing:
            raise AdsError(
                "This Google Ads connection is missing " + ", ".join(missing)
                + ". Reconnect it in the Connections tab."
            )
        try:
            resp = requests.post(
                TOKEN_URL,
                data={
                    "client_id": self.secret["client_id"],
                    "client_secret": self.secret["client_secret"],
                    "refresh_token": self.secret["refresh_token"],
                    "grant_type": "refresh_token",
                },
                timeout=60,
            )
            body = resp.json()
        except requests.RequestException as exc:
            raise AdsError(f"could not reach Google to refresh the token ({exc})") from exc
        except ValueError as exc:
            raise AdsError("Google returned a non-JSON token response") from exc

        if resp.status_code >= 400:
            detail = body.get("error_description") or body.get("error") or resp.text[:200]
            raise AdsError(f"Google refused the refresh token ({detail}).")
        token = body.get("access_token")
        if not token:
            raise AdsError("Google returned no access token.")
        self._access_token = str(token)
        return self._access_token

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._token()}",
            "developer-token": self.developer_token,
            "Content-Type": "application/json",
        }
        if self.login_customer_id:
            headers["login-customer-id"] = self.login_customer_id
        return headers

    def _call(self, method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
        url = f"{BASE_URL}/{path.lstrip('/')}"
        try:
            resp = requests.request(method.upper(), url, headers=self._headers(),
                                    json=payload, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise AdsError(f"{method} {path}: could not reach Google Ads ({exc})") from exc
        try:
            body = resp.json()
        except ValueError:
            if resp.status_code >= 400:
                raise AdsError(f"{method} {path}: HTTP {resp.status_code} — {resp.text[:300]}")
            return {}
        if resp.status_code >= 400:
            raise AdsError(f"{method} {path}: {_google_error(body)}")
        return body if isinstance(body, dict) else {"results": body}

    def _search(self, query: str) -> List[Dict[str, Any]]:
        body = self._call(
            "POST", f"customers/{self.customer_id}/googleAds:search", {"query": query}
        )
        return body.get("results") or []

    # ── create ────────────────────────────────────────────────────────────────

    def create_campaign(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        name = str(spec.get("name") or spec.get("objective") or "mTm campaign")[:120]
        micros = rupees_to_micros(spec.get("daily_budget_inr"))

        budget_body = self._call(
            "POST", f"customers/{self.customer_id}/campaignBudgets:mutate",
            {"operations": [{"create": {
                "name": f"{name} budget"[:120],
                "amountMicros": str(micros),
                "deliveryMethod": "STANDARD",
                "explicitlyShared": False,
            }}]},
        )
        budget_resource = _first_resource(budget_body)
        if not budget_resource:
            raise AdsError(f"Google Ads returned no budget resource: {str(budget_body)[:200]}")

        campaign_body = self._call(
            "POST", f"customers/{self.customer_id}/campaigns:mutate",
            {"operations": [{"create": {
                "name": name,
                "status": "PAUSED",  # never self-starting
                "campaignBudget": budget_resource,
                "advertisingChannelType": _channel_for(spec.get("objective")),
                # Manual CPC with no bids set spends nothing until configured;
                # a smart-bidding strategy would start optimising immediately.
                "manualCpc": {"enhancedCpcEnabled": False},
            }}]},
        )
        campaign_resource = _first_resource(campaign_body)
        if not campaign_resource:
            raise AdsError(f"Google Ads returned no campaign: {str(campaign_body)[:200]}")

        return {
            "campaign_id": campaign_resource,
            "budget_resource": budget_resource,
            "daily_budget_inr": micros_to_rupees(micros),
            "status": "PAUSED",
            "platform": "google",
            "note": (
                "Created paused with no ad groups or ads. Add those in Google Ads, "
                "then enable it — nothing is delivered or charged until you do."
            ),
        }

    # ── control ───────────────────────────────────────────────────────────────

    def set_status(self, campaign_ref: str, *, paused: bool) -> None:
        self._call(
            "POST", f"customers/{self.customer_id}/campaigns:mutate",
            {"operations": [{
                "update": {"resourceName": campaign_ref,
                           "status": "PAUSED" if paused else "ENABLED"},
                "updateMask": "status",
            }]},
        )

    def set_budget(self, campaign_ref: str, daily_budget_inr: float) -> None:
        """Budgets are their own resource, so resolve it before updating."""
        micros = rupees_to_micros(daily_budget_inr)
        rows = self._search(
            "SELECT campaign.id, campaign_budget.resource_name FROM campaign "
            f"WHERE campaign.resource_name = '{campaign_ref}'"
        )
        budget_resource = ""
        for row in rows:
            budget_resource = ((row.get("campaignBudget") or {}).get("resourceName")
                               or budget_resource)
        if not budget_resource:
            raise AdsError(f"Could not find the budget attached to {campaign_ref}.")
        self._call(
            "POST", f"customers/{self.customer_id}/campaignBudgets:mutate",
            {"operations": [{
                "update": {"resourceName": budget_resource, "amountMicros": str(micros)},
                "updateMask": "amount_micros",
            }]},
        )

    # ── insights ──────────────────────────────────────────────────────────────

    def fetch_insights(self, days: int = 7) -> List[Dict[str, Any]]:
        """One row PER CAMPAIGN PER DAY.

        Selecting `segments.date` is what splits the result by day. Without it
        Google aggregates the whole window into one row, and a daily ingestion
        would re-add that total to the ledger every run.
        """
        window = "LAST_7_DAYS" if days <= 7 else "LAST_30_DAYS"
        rows = self._search(
            "SELECT campaign.id, campaign.name, segments.date, metrics.cost_micros, "
            "metrics.impressions, metrics.clicks, metrics.conversions "
            f"FROM campaign WHERE segments.date DURING {window}"
        )
        out = []
        for row in rows:
            campaign = row.get("campaign") or {}
            metrics = row.get("metrics") or {}
            insight = self.normalise_insight({
                "campaign_id": campaign.get("id"),
                "name": campaign.get("name"),
                "platform": "google",
                "spend_inr": micros_to_rupees(metrics.get("costMicros")),
                "impressions": metrics.get("impressions"),
                "clicks": metrics.get("clicks"),
                "conversions": metrics.get("conversions"),
            })
            insight["date"] = str((row.get("segments") or {}).get("date") or "")
            out.append(insight)
        return out

    def fetch_account_metrics(self, days: int = 30) -> Dict[str, Any]:
        """Account totals for the window, summed from the customer report.

        Google has no "account level" switch the way Meta does; you select
        without `segments.date` and it aggregates, but the rows still come back
        per campaign, so they are summed here. `metrics.impressions` on the
        `customer` resource covers campaigns that no longer exist too, which is
        what makes this a real account history rather than a sum of live ones.
        """
        window = "LAST_7_DAYS" if days <= 7 else (
            "LAST_30_DAYS" if days <= 30 else "LAST_90_DAYS"
        )
        rows = self._search(
            "SELECT metrics.cost_micros, metrics.impressions, metrics.clicks, "
            "metrics.conversions FROM customer "
            f"WHERE segments.date DURING {window}"
        )
        spend = impressions = clicks = 0.0
        conversions = 0.0
        for row in rows:
            metrics = row.get("metrics") or {}
            spend += micros_to_rupees(metrics.get("costMicros"))
            impressions += float(metrics.get("impressions") or 0)
            clicks += float(metrics.get("clicks") or 0)
            conversions += float(metrics.get("conversions") or 0)
        return self.normalise_account({
            "spend_inr": spend,
            "impressions": int(impressions),
            # Google reports unique reach only on video/display campaigns and not
            # in this report, so it is left unset rather than filled with
            # impressions — which would make frequency read as a flat 1.0.
            "reach": 0,
            "clicks": int(clicks),
            "conversions": conversions,
        }, "google", days)


def _first_resource(body: Dict[str, Any]) -> str:
    for result in body.get("results") or []:
        if isinstance(result, dict) and result.get("resourceName"):
            return str(result["resourceName"])
    return ""


def _channel_for(objective: Any) -> str:
    text = str(objective or "").lower()
    if any(w in text for w in ("shopping", "product", "catalogue", "catalog")):
        return "SHOPPING"
    if any(w in text for w in ("video", "youtube")):
        return "VIDEO"
    if any(w in text for w in ("display", "banner", "awareness")):
        return "DISPLAY"
    return "SEARCH"


def _google_error(body: Dict[str, Any]) -> str:
    """Google Ads nests the useful message several levels down."""
    error = body.get("error") or {}
    message = error.get("message") or ""
    details = error.get("details") or []
    for detail in details:
        for failure in (detail.get("errors") or []):
            text = failure.get("message")
            if text:
                message = f"{message} — {text}" if message else text
    return message or str(body)[:300]
