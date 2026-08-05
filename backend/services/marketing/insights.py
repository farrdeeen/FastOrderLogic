"""
services/marketing/insights.py
──────────────────────────────
Pulling ad performance back out of the platforms, which is what finally makes
ROAS computable.

Runs daily. For every live ad connection it reads a rolling window of per-day,
per-campaign rows and records each one exactly once:

    → a mkt_work row of kind='metric'  (the history the agents read)
    → a mkt_wallet_events row of kind='ads_spend'  (so ad money sits in the same
      ledger as AI money and one number answers "what did marketing cost")

**Idempotence is the whole design.** The window is rolling, so yesterday's data
is re-read every day. Both writes are keyed on a reference that is unique per
(platform, campaign, date), and both check before inserting. Without that, a
week's ad spend would land in the ledger seven times over and every ROAS figure
would be wrong in the direction that looks like failure.

A note on what ROAS means here: the revenue side comes from the store's own
orders (routes/dashboard.py's definition), and nothing links an order back to the
ad that produced it. So this is ACCOUNT-LEVEL ROAS — total ad spend against total
revenue for the period. It is a real number and a useful one, but it is not
per-campaign attribution, and `compute_roas` labels it as such so the agents
cannot quietly present it as something stronger.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import config, connections, store, wallet

logger = logging.getLogger(__name__)

_TASK: Optional[asyncio.Task] = None

_ADS_CONN = {
    "meta": config.CONN_META_ADS,
    "google": config.CONN_GOOGLE_ADS,
}

# Below this share of revenue, ad spend is too small for revenue ÷ spend to carry
# any signal, and printing the ratio would flatter the ads for revenue they had
# nothing to do with. 5% is a judgement call, not a standard — it is roughly the
# point at which a swing in ad performance could plausibly move the top line.
MEANINGFUL_SPEND_SHARE = float(os.getenv("MKT_ROAS_MIN_SPEND_SHARE", "0.05"))


def _reference(platform: str, campaign_id: str, date: str) -> str:
    """The idempotence key. Same shape for the metric row and the ledger row."""
    return f"{platform}:{campaign_id}:{date}"[:120]


def ingest_platform(platform: str, connection: dict, days: int = 7) -> Dict[str, int]:
    """Read one platform's insights and record anything new."""
    from .ads import adapter_for

    adapter = adapter_for(platform, connection)
    rows = adapter.fetch_insights(days=days)

    created, skipped, spend_recorded = 0, 0, 0
    for row in rows:
        campaign_id = str(row.get("campaign_id") or "")
        date = str(row.get("date") or "")
        if not campaign_id or not date:
            # Without a date we cannot deduplicate, and recording it anyway is
            # how a ledger silently doubles. Drop it and say so in the log.
            logger.warning("marketing insights: %s row missing campaign/date, skipped",
                           platform)
            skipped += 1
            continue

        ref = _reference(platform, campaign_id, date)

        if store.find_work_by_external_ref(ref, kind=config.KIND_METRIC) is None:
            store.create_work(
                kind=config.KIND_METRIC,
                agent=config.AGENT_ADS,
                title=f"{row.get('name') or campaign_id} — {date}"[:200],
                status=config.STATUS_DONE,
                external_ref=ref,
                payload={**row, "platform": platform},
            )
            created += 1
        else:
            skipped += 1

        # Ad spend into the shared wallet, once per campaign-day.
        spend = float(row.get("spend_inr") or 0)
        if spend > 0 and not store.wallet_event_exists(ref):
            wallet.record(
                agent=config.AGENT_ADS,
                kind="ads_spend",
                cost_inr=spend,
                model=f"{platform}:ads",
                external_ref=ref,
            )
            spend_recorded += 1

    logger.info(
        "marketing insights: %s — %s new metric rows, %s already known, %s spend events",
        platform, created, skipped, spend_recorded,
    )
    return {"created": created, "skipped": skipped, "spend_events": spend_recorded}


def ingest_all(days: int = 7) -> Dict[str, Any]:
    """Ingest every live ad connection. One platform failing must not stop others."""
    summary: Dict[str, Any] = {"platforms": {}, "errors": {}}
    for platform, conn_kind in _ADS_CONN.items():
        for conn in store.list_connections(conn_kind,
                                           status=connections.STATUS_CONNECTED):
            ok, why = connections.usable(conn["id"], require_live=True)
            if not ok:
                summary["errors"][f"{platform}:{conn['label']}"] = why
                continue
            try:
                summary["platforms"][f"{platform}:{conn['label']}"] = ingest_platform(
                    platform, conn, days=days
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("marketing insights: %s failed — %s", platform, exc)
                summary["errors"][f"{platform}:{conn['label']}"] = str(exc)[:500]
                store.set_connection_status(conn["id"], connections.STATUS_ERROR, str(exc))
    return summary


def _not_connected_reason(platform: str) -> str:
    """Which step is actually outstanding, not just "not connected".

    Google is two steps and they look like one from the Connections screen. The
    OAuth client id/secret are entered once and stored in brain_config; that is
    what lights up the "Sign in with Google" button. Pressing that button is a
    SECOND action, and it is what creates the mkt_connections row this reads.

    An admin who has done the first can reasonably believe Google is connected —
    it was reported that way — so saying "no account is connected" is true and
    useless. Name the step that is missing.
    """
    if platform != "google":
        return (
            "No Meta ad account is connected. Connections → Meta Ads → sign in "
            "with Facebook."
        )

    try:
        from . import google_oauth

        configured, _ = google_oauth.is_configured()
    except Exception:  # noqa: BLE001 — diagnosing must not raise
        configured = False

    if not configured:
        return (
            "Google is not set up. It needs an OAuth client (client id + secret) "
            "from your own Google Cloud project — Connections → Google Ads."
        )
    return (
        "The Google OAuth client is saved, but nobody has completed the sign-in "
        "yet — press 'Sign in with Google' on Google Ads in Connections. Note "
        "that reading Google Ads data also needs a developer token, which Google "
        "issues after a review that takes weeks; the sign-in works without it, "
        "but metrics stay empty until it is granted."
    )


def account_metrics(days: int = 30) -> Dict[str, Any]:
    """Account-level performance for every connected ad platform.

    Answers the question the Ad Agent has BEFORE it has run anything: what does
    reaching people on this account actually cost? fetch_insights covers our own
    campaigns and is empty until one exists, which is precisely when a budget
    proposal is being invented out of nothing.

    Every platform is reported, including ones that are connected but not live
    and ones that failed — a panel that silently omits Google is
    indistinguishable from a Google account with no spend, and those need
    different actions from the reader.
    """
    days = max(1, min(int(days or 30), 365))
    platforms: List[Dict[str, Any]] = []

    for platform, conn_kind in _ADS_CONN.items():
        rows = store.list_connections(conn_kind, status=connections.STATUS_CONNECTED)
        if not rows:
            platforms.append({
                "platform": platform, "days": days, "connected": False,
                "live": False,
                "note": _not_connected_reason(platform),
            })
            continue

        for conn in rows:
            ok, why = connections.usable(conn["id"], require_live=True)
            entry: Dict[str, Any] = {
                "platform": platform,
                "days": days,
                "connected": True,
                "live": ok,
                "label": conn.get("label"),
                "account_ref": conn.get("account_ref"),
            }
            if not ok:
                entry["note"] = why
                platforms.append(entry)
                continue

            # The OAuth callback stores a placeholder row when it cannot yet
            # enumerate the ad accounts, so the admin's sign-in is not thrown
            # away while Google reviews the developer token. Querying it would
            # fail with a raw API error that says nothing about the real cause.
            conf = conn.get("config") or {}
            if conf.get("needs_developer_token") or conn.get("account_ref") == "pending":
                entry["note"] = (
                    "Signed in, but Google Ads has not issued a developer token "
                    "for this project yet, so no account data can be read. "
                    "Metrics start arriving once Google approves it."
                )
                platforms.append(entry)
                continue

            try:
                from .ads import adapter_for

                entry.update(adapter_for(platform, conn).fetch_account_metrics(days))
            except Exception as exc:  # noqa: BLE001 — one platform must not blank the panel
                logger.warning("marketing insights: %s account metrics failed — %s",
                               platform, exc)
                entry["note"] = str(exc)[:400]
            platforms.append(entry)

    # Combined, so a reader gets one answer to "what are we spending and what is
    # it buying" without adding two platforms up by eye.
    live = [p for p in platforms if p.get("live") and p.get("impressions") is not None]
    spend = sum(float(p.get("spend_inr") or 0) for p in live)
    impressions = sum(int(p.get("impressions") or 0) for p in live)
    clicks = sum(int(p.get("clicks") or 0) for p in live)
    conversions = sum(float(p.get("conversions") or 0) for p in live)

    return {
        "days": days,
        "platforms": platforms,
        "combined": {
            "spend_inr": round(spend, 2),
            "impressions": impressions,
            "clicks": clicks,
            "conversions": conversions,
            "ctr_pct": round(clicks / impressions * 100, 2) if impressions else None,
            "cpc_inr": round(spend / clicks, 2) if clicks else None,
            "cpm_inr": round(spend / impressions * 1000, 2) if impressions else None,
        },
        "has_data": impressions > 0 or spend > 0,
    }


# ── ROAS ──────────────────────────────────────────────────────────────────────


def ad_spend_inr(days: int = 30) -> float:
    """Total ad spend in the window, from the shared ledger."""
    since = store.now() - timedelta(days=max(1, int(days or 30)))
    if not store.ensure_schema():
        return 0.0
    from sqlalchemy import text as _text

    from database import SessionLocal as _Session

    db = _Session()
    try:
        value = db.execute(
            _text(
                "SELECT COALESCE(SUM(cost_inr), 0) FROM mkt_wallet_events "
                "WHERE kind = 'ads_spend' AND created_at >= :since"
            ),
            {"since": since},
        ).scalar()
    finally:
        db.close()
    return float(value or 0)


def compute_roas(days: int = 30) -> Dict[str, Any]:
    """Account-level ROAS: period revenue ÷ period ad spend.

    Returns an explicit `attribution` field rather than a bare number, because
    the difference between "this is what the ads earned" and "this is what the
    business earned while ads were running" is the whole caveat, and a number on
    its own loses it.
    """
    spend = ad_spend_inr(days)
    period = "month" if days <= 31 else ("3m" if days <= 92 else "12m")

    revenue = 0.0
    revenue_error = ""
    try:
        from routes.dashboard import sales_overview

        data = sales_overview(
            period=period,
            user={"fol_is_super_admin": True, "fol_features": ["dashboard:history"]},
        )
        if data.get("error"):
            revenue_error = str(data["error"])
        else:
            revenue = sum(float(c.get("revenue") or 0)
                          for c in (data.get("channels") or []))
    except Exception as exc:  # noqa: BLE001
        revenue_error = str(exc)

    result: Dict[str, Any] = {
        "days": days,
        "ad_spend_inr": round(spend, 2),
        "revenue_inr": round(revenue, 2),
        "revenue_period": period,
        "attribution": "account-level",
        "roas": None,
        "note": "",
    }

    if revenue_error:
        result["note"] = f"Revenue unavailable ({revenue_error}); ROAS not computed."
        return result
    if spend <= 0:
        result["note"] = (
            "No ad spend recorded in this window, so ROAS cannot be computed. "
            "Connect and enable an ad account for it to become available."
        )
        return result

    # When ad spend is a trivial share of revenue, revenue/spend is arithmetically
    # fine and completely meaningless — ₹650 of ads against ₹486,000 of revenue
    # yields "747×", which reads as a spectacular result and is really just a
    # measure of how little was spent. Almost all of that revenue would have
    # happened with no ads at all. Withhold the ratio rather than print a number
    # whose only honest reading is a paragraph of caveats.
    share = spend / revenue if revenue > 0 else 1.0
    if share < MEANINGFUL_SPEND_SHARE:
        result["spend_share_of_revenue_pct"] = round(share * 100, 3)
        result["note"] = (
            f"Ad spend (₹{spend:,.0f}) is only "
            f"{share * 100:.2f}% of revenue (₹{revenue:,.0f}) in this window — far "
            "too small a share for revenue ÷ spend to mean anything, since nearly "
            "all of that revenue would have happened without the ads. Report the "
            "spend and the platform's own conversions instead of a ratio. A "
            "meaningful ROAS needs either materially more spend or click-id "
            "attribution on orders."
        )
        return result

    result["roas"] = round(revenue / spend, 2)
    result["spend_share_of_revenue_pct"] = round(share * 100, 2)
    result["note"] = (
        "Account-level: total store revenue for the period divided by total ad "
        "spend. Orders are NOT attributed to specific ads — nothing captures the "
        "click id on an order yet — so this reflects the whole business, not the "
        "ads alone. Do not present it as per-campaign ROAS."
    )
    return result


# ── Scheduler ─────────────────────────────────────────────────────────────────


def _seconds_until_next_run(hour: int) -> float:
    now = datetime.now()
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(60.0, (target - now).total_seconds())


async def _loop() -> None:
    # An hour before the Top Manager's daily review, so its report reads fresh
    # numbers rather than yesterday's.
    hour = max(0, min(config.MANAGER_HOUR - 1, 23))
    while True:
        await asyncio.sleep(_seconds_until_next_run(hour))
        try:
            summary = await asyncio.to_thread(ingest_all, 7)
            if summary.get("platforms") or summary.get("errors"):
                logger.info("marketing insights: daily ingestion %s", summary)
        except Exception:
            logger.exception("marketing insights: daily ingestion failed")
        await asyncio.sleep(60)


def start_insights_scheduler() -> Optional[asyncio.Task]:
    global _TASK
    if not config.MANAGER_ENABLED:
        return None
    if _TASK and not _TASK.done():
        return _TASK
    _TASK = asyncio.create_task(_loop())
    logger.info("marketing insights scheduler started (daily at %02d:00)",
                max(0, config.MANAGER_HOUR - 1))
    return _TASK
