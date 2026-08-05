"""
services/marketing/tools/analytics.py
─────────────────────────────────────
The agents' read-only view of the business. Nothing here spends, publishes or
mutates, so every tool in this module is available to every agent.

The one rule that matters: **do not re-derive the numbers.** The dashboard's
definition of revenue is non-obvious — an mTm-series invoice, paid, not rejected,
replacements excluded (routes/dashboard.py `_FULFILLED` / `_APPROVED`). An agent
quoting a differently-derived revenue figure would quietly disagree with the
dashboard the team already trusts, and nobody would know which was right. So
`get_sales_overview` calls the real `sales_overview()` rather than writing its
own SQL.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

from .. import config, products, store, wallet
from . import Tool, ToolContext, register

logger = logging.getLogger(__name__)

_PERIOD_VALUES = ["today", "month", "last_month", "15d", "3m", "6m", "12m"]


# ── sales overview ────────────────────────────────────────────────────────────


def _get_sales_overview(args: Dict[str, Any], ctx: ToolContext) -> Any:
    period = str(args.get("period") or "month")
    if period not in _PERIOD_VALUES:
        period = "month"

    # Imported here, not at module scope: routes/ pulls in a large dependency
    # graph and this module is loaded by the background worker too.
    from routes.dashboard import sales_overview

    # sales_overview() gates historical periods on the caller's Clerk claims. An
    # agent run is authorised by the super admin who configured it, and the whole
    # marketing surface is already super-admin only, so we pass that identity
    # explicitly rather than re-implementing the query without the gate.
    data = sales_overview(
        period=period,
        user={"fol_is_super_admin": True, "fol_features": ["dashboard:history"]},
    )
    if data.get("error"):
        return f"Sales overview unavailable: {data['error']}"

    orders = data.get("orders") or {}
    channels = data.get("channels") or []
    revenue = sum(float(c.get("revenue") or 0) for c in channels)
    # Trim to what an agent can actually reason about — the raw payload carries
    # multi-hundred-point time series that would burn context for no benefit.
    return {
        "period": period,
        "revenue_inr": round(revenue, 2),
        "orders": {
            "total": orders.get("total"),
            "approved": orders.get("approved"),
            "rejected": orders.get("rejected"),
            "pending": orders.get("pending"),
        },
        "customers_total": (data.get("customers") or {}).get("total"),
        "new_customers": data.get("new_customers"),
        "repeat_customers": data.get("repeat_customers"),
        "leads": data.get("leads"),
        "dropoffs": data.get("dropoffs"),
        "channels": channels,
        "top_items": (data.get("items_ordered") or [])[:10],
        "ai_spend": data.get("ai"),
        "_note": (
            "Revenue counts only paid mTm-series invoices, excluding replacements — "
            "the same definition the dashboard uses. Do not recompute it."
        ),
    }


register(Tool(
    name="get_sales_overview",
    description=(
        "Read the store's sales numbers for a period: revenue, order counts, new vs "
        "repeat customers, leads, drop-offs, channel split and top-selling items. "
        "This is the authoritative source — never estimate these numbers yourself."
    ),
    parameters={
        "type": "object",
        "properties": {
            "period": {
                "type": "string",
                "enum": _PERIOD_VALUES,
                "description": "Which window to report on. Defaults to the current month.",
            }
        },
        "required": [],
    },
    handler=_get_sales_overview,
    agents=config.AGENT_IDS,
))


# ── products ──────────────────────────────────────────────────────────────────


def _list_products(args: Dict[str, Any], ctx: ToolContext) -> Any:
    """Visible catalogue products with their store price and hero image.

    The query itself lives in services/marketing/products.py, which the admin's
    product picker also reads. Sharing it is deliberate: if the picker and this
    tool could disagree about what is in the catalogue, an admin could hand the
    agent a product the agent then insists does not exist.
    """
    query = str(args.get("query") or "").strip()
    rows = products.search(query, limit=int(args.get("limit") or 15))
    if not rows:
        return (
            f"No visible products matched '{query}'. Do not invent one — try a "
            "different search term, or work from the top-selling items in the "
            "sales overview."
        )
    return rows


register(Tool(
    name="list_products",
    description=(
        "Search the real product catalogue by name or model number. Every creative, "
        "post or campaign must be about a product returned by this tool — never "
        "invent a model number, feature or price."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Name or model fragment to search for."},
            "limit": {"type": "integer", "description": "Max rows (1-50, default 15)."},
        },
        "required": [],
    },
    handler=_list_products,
    agents=config.AGENT_IDS,
))


# ── wallet ────────────────────────────────────────────────────────────────────


def _get_wallet_status(args: Dict[str, Any], ctx: ToolContext) -> Any:
    data = wallet.status(days=30)
    return {
        "spend": data["spend"],
        "ceiling_inr": data["ceiling_inr"],
        "remaining_inr": data["remaining_inr"],
        "used_pct": data["used_pct"],
        "halted": data["halted"],
        "halt_reason": data["halt_reason"],
        "by_agent": data["by_agent"],
        "your_spend_today_inr": data["agent_today"].get(ctx.agent),
        "your_daily_cap_inr": data["agent_caps"].get(ctx.agent) or None,
    }


register(Tool(
    name="get_wallet_status",
    description=(
        "Read the shared AI wallet: total and today's spend in rupees, the ceiling, "
        "what is left, and the per-agent breakdown. Check this before proposing "
        "anything expensive."
    ),
    parameters={"type": "object", "properties": {}, "required": []},
    handler=_get_wallet_status,
    agents=config.AGENT_IDS,
))


# ── work board ────────────────────────────────────────────────────────────────


def _summarise_work(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One board row as an agent needs to read it.

    Two things this has to get right, both learned from the Social Media Manager
    failing to post a finished creative:

    1. Anything held for approval stores its fields under `arguments` (see
       tools/__init__._queue_for_approval), so reading the payload flat returned
       summary=None and the row described itself as nothing at all.
    2. A creative is only postable once its asset exists. Without `image_url` on
       the row the agent cannot distinguish "queued, no picture yet" from "ready
       to post", so it cannot act on either.
    """
    from ..executors import effective_payload

    out = []
    for row in rows:
        payload = effective_payload(row)
        item = {
            "id": row.get("id"),
            "kind": row.get("kind"),
            "agent": row.get("agent"),
            "title": row.get("title"),
            "status": row.get("status"),
            "scheduled_for": str(row.get("scheduled_for") or "") or None,
            "created_at": str(row.get("created_at") or ""),
            "summary": (
                payload.get("summary")
                or payload.get("angle")
                or payload.get("headline")
                or payload.get("caption")
                or payload.get("instruction")
                or None
            ),
        }
        if row.get("kind") == config.KIND_CREATIVE:
            asset = payload.get("image_url") or payload.get("video_url") or ""
            item["product"] = payload.get("product") or None
            item["asset_url"] = asset or None
            item["ready_to_post"] = bool(asset) and row.get("status") == config.STATUS_DONE
        out.append(item)
    return out


def _list_work(args: Dict[str, Any], ctx: ToolContext) -> Any:
    kind = args.get("kind")
    status = args.get("status")
    if kind and kind not in config.WORK_KINDS:
        return f"Unknown kind '{kind}'. Valid: {', '.join(config.WORK_KINDS)}"
    if status and status not in config.WORK_STATUSES:
        return f"Unknown status '{status}'. Valid: {', '.join(config.WORK_STATUSES)}"
    rows = store.list_work(
        kind=kind,
        status=status,
        agent=args.get("agent") if args.get("agent") in config.AGENT_IDS else None,
        limit=max(1, min(int(args.get("limit") or 25), 100)),
    )
    if not rows:
        return "Nothing on the board matches that filter."
    return _summarise_work(rows)


register(Tool(
    name="list_work",
    description=(
        "List items on the marketing board — tasks, creatives, posts, campaigns, "
        "metrics and reports — optionally filtered by kind, status or agent. Use it "
        "to see what already exists before creating something new.\n"
        "To find a creative you can post, call it once with kind='creative' and no "
        "status filter, then take the newest row with ready_to_post=true; that row's "
        "id is the creative_id for schedule_post. A creative that is not yet 'done' "
        "has no image, so it cannot be posted."
    ),
    parameters={
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(config.WORK_KINDS)},
            "status": {"type": "string", "enum": list(config.WORK_STATUSES)},
            "agent": {"type": "string", "enum": list(config.AGENT_IDS)},
            "limit": {"type": "integer", "description": "Max rows (1-100, default 25)."},
        },
        "required": [],
    },
    handler=_list_work,
    agents=config.AGENT_IDS,
))


# ── campaign metrics ──────────────────────────────────────────────────────────


def _get_campaign_metrics(args: Dict[str, Any], ctx: ToolContext) -> Any:
    from datetime import timedelta

    from .. import insights

    days = max(1, min(int(args.get("days") or 30), 365))
    since = store.now() - timedelta(days=days)
    snapshots = store.list_work(kind=config.KIND_METRIC, since=since, limit=500)
    roas = insights.compute_roas(days)

    if not snapshots:
        return {
            "days": days,
            "ad_spend_inr": roas["ad_spend_inr"],
            "campaigns": [],
            "roas": None,
            "_note": (
                "No campaign metrics have been ingested, so there is nothing to "
                "report on ads. Say this plainly rather than estimating a figure. "
                "Metrics arrive daily once an ad account is connected AND switched "
                "to live in the Connections tab."
            ),
        }

    # Snapshots are per campaign-day; the agent wants per campaign. Roll them up
    # here rather than handing the model hundreds of rows to add up itself —
    # models are unreliable at arithmetic over long lists, and this is a number
    # the business will act on.
    rolled: Dict[str, Dict[str, Any]] = {}
    for row in snapshots:
        payload = row.get("payload") or {}
        campaign_id = str(payload.get("campaign_id") or "")
        if not campaign_id:
            continue
        entry = rolled.setdefault(campaign_id, {
            "campaign_id": campaign_id,
            "name": payload.get("name") or campaign_id,
            "platform": payload.get("platform") or "",
            "spend_inr": 0.0, "impressions": 0, "clicks": 0, "conversions": 0.0,
            "days_of_data": 0,
        })
        entry["spend_inr"] += float(payload.get("spend_inr") or 0)
        entry["impressions"] += int(payload.get("impressions") or 0)
        entry["clicks"] += int(payload.get("clicks") or 0)
        entry["conversions"] += float(payload.get("conversions") or 0)
        entry["days_of_data"] += 1

    campaigns = []
    for entry in sorted(rolled.values(), key=lambda e: e["spend_inr"], reverse=True):
        spend, clicks = entry["spend_inr"], entry["clicks"]
        impressions, conversions = entry["impressions"], entry["conversions"]
        campaigns.append({
            **entry,
            "spend_inr": round(spend, 2),
            "ctr_pct": round(clicks / impressions * 100, 2) if impressions else None,
            "cpc_inr": round(spend / clicks, 2) if clicks else None,
            "platform_cpa_inr": round(spend / conversions, 2) if conversions else None,
        })

    return {
        "days": days,
        "ad_spend_inr": roas["ad_spend_inr"],
        "revenue_inr": roas["revenue_inr"],
        "roas": roas["roas"],
        "roas_attribution": roas["attribution"],
        "campaigns": campaigns,
        "_note": (
            roas["note"]
            + " Per-campaign figures below are the platform's own numbers: "
            "'conversions' and 'platform_cpa_inr' are what Meta/Google counted, "
            "not orders confirmed in our database."
        ),
    }


register(Tool(
    name="get_campaign_metrics",
    description=(
        "Read ingested ad-campaign performance for the last N days, plus total ad "
        "spend. Returns an explicit note when no metrics exist — report that rather "
        "than guessing a ROAS."
    ),
    parameters={
        "type": "object",
        "properties": {
            "days": {"type": "integer", "description": "Look-back window (1-365, default 30)."}
        },
        "required": [],
    },
    handler=_get_campaign_metrics,
    agents=(config.AGENT_MANAGER, config.AGENT_ADS),
))


def _get_ad_account_metrics(args: Dict[str, Any], ctx: ToolContext) -> Any:
    from .. import insights

    data = insights.account_metrics(int(args.get("days") or 30))
    if not data.get("has_data"):
        data["_note"] = (
            "No account has spent anything in this window, so there are no "
            "benchmarks to design against. Say so plainly and base the proposal "
            "on the product and the audience instead of inventing a CPM. Do not "
            "quote a cost-per-click or a reach figure you did not read here."
        )
    else:
        data["_note"] = (
            "These are ACCOUNT-level platform figures for the window, covering "
            "everything ever run on the account — not just campaigns this agent "
            "created. Use cpm_inr to turn a rupee budget into an expected "
            "impression count, and ctr_pct and cpc_inr to sanity-check whether "
            "the objective you are proposing is affordable. 'conversions' is the "
            "platform's own count, not orders confirmed in our database."
        )
    return data


register(Tool(
    name="get_ad_account_metrics",
    description=(
        "Account-level performance on Meta and Google for the last N days: spend, "
        "impressions, reach, clicks, CTR, CPC, CPM and the platform's conversion "
        "count. Use this BEFORE proposing a campaign — it is what turns a budget "
        "into a defensible expectation ('₹500/day at this account's CPM buys "
        "roughly N impressions') instead of a number picked from nowhere. Unlike "
        "get_campaign_metrics this is available even when no campaign of ours has "
        "ever run, which is exactly when the first proposal is being written."
    ),
    parameters={
        "type": "object",
        "properties": {
            "days": {"type": "integer", "description": "Look-back window (1-365, default 30)."}
        },
        "required": [],
    },
    handler=_get_ad_account_metrics,
    agents=(config.AGENT_MANAGER, config.AGENT_ADS),
))
