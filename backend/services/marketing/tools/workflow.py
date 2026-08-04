"""
services/marketing/tools/workflow.py
────────────────────────────────────
The tools that produce work: creatives, posts, campaigns, delegation and
reports.

Everything marked `outward=True` here is what the autonomy dial gates (see
tools/__init__.dispatch). When an agent is set to 'approve', these never run at
all — the call is intercepted and becomes a pending_approval row. When it is set
to 'auto', they run and produce a 'queued' row that the worker executes.

Note what these tools do NOT do: none of them talks to Meta, Google, Instagram or
YouTube. They record an intent in mkt_work. The channel adapters that turn a
queued row into a real API call arrive with their phases, and they read the row —
so the approval gate sits upstream of every future integration by construction,
rather than each adapter having to remember to check it.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict

from .. import agents as agent_registry
from .. import config, store
from ..executors import MAX_PRODUCTS_PER_CREATIVE
from . import Tool, ToolContext, register

logger = logging.getLogger(__name__)


def _parse_when(value: Any) -> Any:
    """Accept an ISO timestamp from the model; None means 'as soon as approved'.

    Everything in this suite runs on naive IST (store.now()), so an offset-aware
    timestamp is converted rather than merely stripped. Stripping the offset was
    the old behaviour and it silently shifted a "09:30+05:30" post by 5h30m.
    A bare timestamp is taken as IST, which is what an agent writing for an
    Indian store means by it.
    """
    if not value:
        return None
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return store.to_ist(parsed)


# ── Content Creator ───────────────────────────────────────────────────────────


def _create_creative(args: Dict[str, Any], ctx: ToolContext) -> Any:
    product = str(args.get("product") or "").strip()
    if not product:
        return "A product is required. Call list_products first and use a real one."
    fmt = str(args.get("format") or "image").lower()
    if fmt not in {"image", "video"}:
        return "format must be 'image' or 'video'."

    # Accept the list form, the single-id form, or neither. The ids are what let
    # the executor pull the real photographs and specifications; the name alone is
    # ambiguous, and a creative that renders invented-looking hardware is worse
    # than no creative at all.
    raw_ids = args.get("product_ids")
    if raw_ids in (None, ""):
        raw_ids = [args.get("product_id")] if args.get("product_id") else []
    elif not isinstance(raw_ids, (list, tuple)):
        raw_ids = [raw_ids]
    product_ids = []
    for value in raw_ids:
        try:
            pid = int(value)
        except (TypeError, ValueError):
            continue
        if pid not in product_ids:
            product_ids.append(pid)
    product_ids = product_ids[:MAX_PRODUCTS_PER_CREATIVE]

    layout = str(args.get("layout") or "poster").lower()
    if layout not in {"poster", "photo"}:
        layout = "poster"

    features = args.get("features") or []
    per_product = args.get("features_by_product")
    if not isinstance(per_product, (list, tuple)):
        per_product = []

    raw_post_to = args.get("then_post_to")
    if isinstance(raw_post_to, str):
        raw_post_to = [raw_post_to]
    then_post_to = [
        p for p in (str(x).lower().strip() for x in (raw_post_to or []))
        if p in _PLATFORMS
    ]

    work_id = store.create_work(
        kind=config.KIND_CREATIVE,
        agent=ctx.agent,
        title=f"{fmt.title()}: {product}"[:200],
        status=config.STATUS_QUEUED,
        parent_id=ctx.work_id,
        payload={
            "product": product,
            "product_ids": product_ids,
            # Kept alongside the list so a row written by an older agent run, and
            # anything reading the single-product shape, still resolves.
            "product_id": product_ids[0] if product_ids else None,
            "format": fmt,
            "angle": args.get("angle"),
            "headline": args.get("headline"),
            "body": args.get("body"),
            # The copy that gets rendered INTO the creative. Before these existed
            # the image prompt had only the product name to work with, so every
            # creative came back as a bare product shot.
            "subheadline": args.get("subheadline"),
            "features": features,
            "features_by_product": list(per_product),
            "benefit_strip": args.get("benefit_strip") or [],
            "cta": args.get("cta"),
            "style_notes": args.get("style_notes"),
            "layout": layout,
            # Where this should go once it exists. The Content Creator cannot post
            # — but the chain used to simply stop here, so a brief that said
            # "create and post" produced a creative nobody ever published. The
            # executor hands it to the Social Media Manager when the asset lands.
            "then_post_to": then_post_to,
            "summary": args.get("angle") or args.get("headline"),
        },
    )
    if not work_id:
        return "Could not queue the creative (database unavailable)."
    return (
        f"Creative queued as {work_id} ({fmt} for {product}). It will be generated "
        "and will then appear in the Content tab."
    )


register(Tool(
    name="create_creative",
    description=(
        "Queue a postable creative for a real catalogue product — an image, or a "
        "video where video generation has been authorised. Call list_products first: "
        "the product, its price and its features must come from there.\n"
        "You are writing the copy that gets RENDERED INTO the graphic, so write it "
        "as finished marketing copy, not as a description of what to draw. Every "
        "claim must come from the product's own catalogue record — its description, "
        "key_benefits, use_cases, compatible_with and specifications. Never invent a "
        "specification, a model number or a percentage.\n"
        "Never put a price on a creative: the store changes prices and a published "
        "graphic cannot be corrected. Prices belong in the post caption."
    ),
    parameters={
        "type": "object",
        "properties": {
            "product": {"type": "string", "description": "Product name or model number, exactly as list_products returned it. For two products, the series name."},
            "product_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": (
                    "The product_id(s) from list_products. ALWAYS pass this — it is "
                    "what pulls the real photographs and specifications, and without "
                    "it the image is drawn from the product name alone. Pass two ids "
                    "to build one creative featuring both products as a series, but "
                    "only when they genuinely belong together; otherwise make two "
                    "creatives. Never more than two."
                ),
            },
            "format": {"type": "string", "enum": ["image", "video"], "description": "Defaults to image. Video costs far more."},
            "layout": {
                "type": "string",
                "enum": ["poster", "photo"],
                "description": (
                    "'poster' (default) is a designed marketing graphic with the "
                    "headline and features rendered on it — use it for social "
                    "posts. 'photo' is a clean product shot with no text at all — "
                    "use it for ad sets and catalogue images, where text on the "
                    "creative reads as an ad and performs worse."
                ),
            },
            "angle": {"type": "string", "description": "The single message this creative makes, in one sentence."},
            "headline": {"type": "string", "description": "The big headline rendered on the creative. Under 45 characters. Defaults to the product name."},
            "subheadline": {"type": "string", "description": "One short supporting line under the headline, under 90 characters."},
            "features": {
                "type": "array",
                "items": {"type": "string"},
                "description": "3-6 very short benefit labels shown beside icons, e.g. ['Stable Signal', 'Durable Build']. Keep each under 24 characters — longer labels get clipped in the layout. Take them from the product's key_benefits.",
            },
            "features_by_product": {
                "type": "array",
                "items": {"type": "array", "items": {"type": "string"}},
                "description": "Only when passing two product_ids: one feature list per product, in the same order, so each panel gets its own callouts.",
            },
            "benefit_strip": {
                "type": "array",
                "items": {"type": "string"},
                "description": "3-5 very short labels for the strip across the bottom, e.g. ['Easy Setup', 'Night Vision']. Take them from the product's use_cases.",
            },
            "cta": {"type": "string", "description": "Optional short call to action, e.g. 'Order Now'."},
            "style_notes": {"type": "string", "description": "Art direction the admin asked for — colours, mood, layout preferences. Pass their wording through."},
            "then_post_to": {
                "type": "array",
                "items": {"type": "string", "enum": ["instagram", "facebook", "youtube", "whatsapp"]},
                "description": (
                    "Platforms this creative should be POSTED to once it has been "
                    "generated. Set this whenever the brief asks for a post, a "
                    "campaign or anything published — you cannot post yourself, and "
                    "without it the creative is made and then simply sits there. "
                    "The Social Media Manager is handed the finished asset and "
                    "writes the caption. Leave empty only for a creative that is "
                    "explicitly just an asset."
                ),
            },
            "body": {"type": "string", "description": "Optional longer supporting line, used for the post caption."},
        },
        "required": ["product"],
    },
    handler=_create_creative,
    agents=(config.AGENT_CONTENT,),
    outward=True,
    creates_kind=config.KIND_CREATIVE,
    approval_title="Creative awaiting approval",
))


# ── Social Media Manager ──────────────────────────────────────────────────────

_PLATFORMS = ["instagram", "facebook", "youtube", "whatsapp"]


def _schedule_post(args: Dict[str, Any], ctx: ToolContext) -> Any:
    platforms = args.get("platforms") or []
    if isinstance(platforms, str):
        platforms = [platforms]
    platforms = [p for p in (str(x).lower().strip() for x in platforms) if p in _PLATFORMS]
    if not platforms:
        return f"At least one valid platform is required: {', '.join(_PLATFORMS)}."

    caption = str(args.get("caption") or "").strip()
    if not caption:
        return "A caption is required."

    when = _parse_when(args.get("scheduled_for"))
    creative_id = args.get("creative_id")
    if creative_id:
        creative = store.get_work(str(creative_id))
        if not creative:
            return (
                f"No creative found with id {creative_id}. Call list_work with "
                "kind='creative' to see what exists."
            )
        # A post whose creative has no asset publishes as a bare caption, which is
        # not what anyone asked for. Say so here rather than letting the channel
        # adapter discover it at publish time.
        from ..executors import effective_payload

        cp = effective_payload(creative)
        if not (cp.get("image_url") or cp.get("video_url")):
            return (
                f"Creative {creative_id} has no image yet (status "
                f"'{creative.get('status')}'), so there is nothing to post. Wait "
                "for it to reach 'done', or pick a creative with "
                "ready_to_post=true from list_work."
            )

    work_id = store.create_work(
        kind=config.KIND_POST,
        agent=ctx.agent,
        title=(args.get("title") or caption)[:200],
        status=config.STATUS_SCHEDULED if when else config.STATUS_QUEUED,
        parent_id=str(creative_id) if creative_id else ctx.work_id,
        scheduled_for=when,
        payload={
            "platforms": platforms,
            "caption": caption,
            # Recorded so the preview can offer "show me this in Marathi" without
            # having to guess what it is already written in.
            "language": str(args.get("language") or "").strip().lower()[:8] or "en",
            "hashtags": [
                str(tag).lstrip("#").strip()
                for tag in (args.get("hashtags") or [])
                if str(tag).strip()
            ][:20],
            "creative_id": creative_id,
            "summary": caption[:200],
        },
    )
    if not work_id:
        return "Could not schedule the post (database unavailable)."
    timing = f"for {when.isoformat()} IST" if when else "to go out as soon as it is processed"
    return f"Post {work_id} scheduled {timing} on {', '.join(platforms)}."


register(Tool(
    name="schedule_post",
    description=(
        "Put a post on the calendar for one or more platforms, optionally attached to "
        "an existing creative. Times are India Standard Time, ISO-8601. Omit the time "
        "to publish as "
        "soon as it is processed.\n"
        "To post an existing creative: call list_work with kind='creative', take the "
        "newest row with ready_to_post=true, and pass its id as creative_id. Do this "
        "in one search — do not keep re-listing the board with different filters.\n"
        "\n"
        "THE CAPTION IS THE POST. Write it long and search-friendly, in this shape:\n"
        "  1. an emoji hook line that makes someone stop scrolling;\n"
        "  2. two or three sentences naming the product in full and who it is for;\n"
        "  3. a '✨ Key features:' block of 4-6 ✅ bullets, taken from the product's "
        "key_benefits and specifications — never invented;\n"
        "  4. one line on a real use case from use_cases;\n"
        "  5. '🛒 Order now:' followed by the product's order link exactly as given;\n"
        "  6. a delivery line (🚚 fast delivery across India);\n"
        "  7. 12-18 hashtags on the last line — product, category, brand, use case "
        "and location terms, mixing English and the caption's own language.\n"
        "Write it in the language the audience reads: Hindi or Hinglish for consumer "
        "products, English for B2B and government/banking hardware, unless told "
        "otherwise. Never state a price."
    ),
    parameters={
        "type": "object",
        "properties": {
            "platforms": {
                "type": "array", "items": {"type": "string", "enum": _PLATFORMS},
                "description": "Where to publish.",
            },
            "caption": {
                "type": "string",
                "description": (
                    "The full caption, written to the seven-part shape in this "
                    "tool's description. Aim for 120-250 words plus the hashtag "
                    "line — a two-line caption wastes the post."
                ),
            },
            "language": {
                "type": "string",
                "description": (
                    "ISO code the caption is written in: 'en', 'hi', 'mr', 'ta', "
                    "'bn', 'te'… Use 'hi' when the caption is Devanagari Hindi and "
                    "'en' for English or Hinglish. Recorded so a human can ask for "
                    "the caption in another language before approving."
                ),
            },
            "hashtags": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "12-18 hashtags without the '#'. Mix product, category, brand, "
                    "use-case and location terms, and include the caption's own "
                    "language as well as English."
                ),
            },
            "creative_id": {"type": "string", "description": "id of a creative from list_work."},
            "scheduled_for": {"type": "string", "description": "ISO-8601 in India Standard Time, e.g. 2026-08-06T09:30:00. Schedule for Indian business hours."},
            "title": {"type": "string", "description": "Short label for the calendar."},
        },
        "required": ["platforms", "caption"],
    },
    handler=_schedule_post,
    agents=(config.AGENT_SOCIAL,),
    outward=True,
    creates_kind=config.KIND_POST,
    approval_title="Post awaiting approval",
))


# ── Ad Agent ──────────────────────────────────────────────────────────────────


def _propose_campaign(args: Dict[str, Any], ctx: ToolContext) -> Any:
    platform = str(args.get("platform") or "").lower().strip()
    if platform not in {"meta", "google"}:
        return "platform must be 'meta' or 'google'."
    try:
        budget = float(args.get("daily_budget_inr") or 0)
    except (TypeError, ValueError):
        budget = 0.0
    if budget <= 0:
        return "daily_budget_inr must be a positive number of rupees."

    objective = str(args.get("objective") or "").strip()
    if not objective:
        return "An objective is required (e.g. 'website purchases', 'lead generation')."

    # Which catalogue products the campaign actually advertises. Without this a
    # proposal reads "Meta, ₹500/day, website purchases" and nobody approving it
    # can tell what is being sold — and nothing downstream can build a product
    # ad set or check that the creatives match the products.
    raw_ids = args.get("product_ids")
    if raw_ids in (None, ""):
        raw_ids = []
    elif not isinstance(raw_ids, (list, tuple)):
        raw_ids = [raw_ids]
    product_ids = []
    for value in raw_ids:
        try:
            pid = int(value)
        except (TypeError, ValueError):
            continue
        if pid not in product_ids:
            product_ids.append(pid)

    products_label = ""
    if product_ids:
        from .. import products as catalogue

        found = catalogue.by_ids(product_ids)
        if not found:
            return (
                "None of those product_ids are in the visible catalogue. Call "
                "list_products and use the ids it returned."
            )
        product_ids = [item["product_id"] for item in found]
        products_label = ", ".join(str(item["name"]) for item in found)

    work_id = store.create_work(
        kind=config.KIND_CAMPAIGN,
        agent=ctx.agent,
        title=(args.get("name") or f"{platform} — {objective}")[:200],
        status=config.STATUS_QUEUED,
        parent_id=ctx.work_id,
        payload={
            "platform": platform,
            "objective": objective,
            "daily_budget_inr": budget,
            "audience": args.get("audience"),
            "product_ids": product_ids,
            "products_label": products_label,
            "creative_ids": args.get("creative_ids") or [],
            "rationale": args.get("rationale"),
            "summary": (
                f"{platform} · ₹{budget:.0f}/day · {objective}"
                + (f" · {products_label}" if products_label else "")
            ),
        },
    )
    if not work_id:
        return "Could not record the proposal (database unavailable)."
    return (
        f"Campaign proposal {work_id} recorded: {platform}, ₹{budget:.0f}/day, "
        f"{objective}. It will not spend anything until a super admin authorises the "
        "budget and the ad account is switched to live."
    )


register(Tool(
    name="propose_campaign",
    description=(
        "Propose an ad campaign with an explicit daily rupee budget, objective, "
        "audience and creatives. This never launches anything by itself — a super "
        "admin authorises the budget and switches the account live."
    ),
    parameters={
        "type": "object",
        "properties": {
            "platform": {"type": "string", "enum": ["meta", "google"]},
            "objective": {"type": "string", "description": "What the campaign optimises for."},
            "daily_budget_inr": {"type": "number", "description": "Daily budget in rupees."},
            "audience": {"type": "string", "description": "Who it targets, in a sentence."},
            "product_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": (
                    "The product_id(s) from list_products that this campaign "
                    "advertises. Always pass them — a budget proposal that does not "
                    "say which products it is selling cannot be judged, and the "
                    "admin briefing you may have picked the products already."
                ),
            },
            "creative_ids": {"type": "array", "items": {"type": "string"}},
            "name": {"type": "string"},
            "rationale": {"type": "string", "description": "Why this is worth running, citing numbers you read."},
        },
        "required": ["platform", "objective", "daily_budget_inr", "product_ids"],
    },
    handler=_propose_campaign,
    agents=(config.AGENT_ADS,),
    outward=True,
    creates_kind=config.KIND_CAMPAIGN,
    approval_title="Campaign awaiting budget authorisation",
))


def _adjust_campaign(args: Dict[str, Any], ctx: ToolContext) -> Any:
    campaign_id = str(args.get("campaign_id") or "").strip()
    campaign = store.get_work(campaign_id) if campaign_id else None
    if not campaign or campaign.get("kind") != config.KIND_CAMPAIGN:
        return f"No campaign found with id {campaign_id!r}. Use list_work with kind='campaign'."

    action = str(args.get("action") or "").lower().strip()
    if action not in {"pause", "resume", "set_budget"}:
        return "action must be 'pause', 'resume' or 'set_budget'."

    payload = {"action": action, "campaign_id": campaign_id, "reason": args.get("reason")}
    if action == "set_budget":
        try:
            new_budget = float(args.get("daily_budget_inr") or 0)
        except (TypeError, ValueError):
            new_budget = 0.0
        if new_budget <= 0:
            return "set_budget needs a positive daily_budget_inr."
        current = float((campaign.get("payload") or {}).get("daily_budget_inr") or 0)
        if current and new_budget > current:
            # The agent's charter says it recommends increases rather than taking
            # them. Enforce that here too, so a persuasive prompt can't override it.
            return (
                f"You cannot raise a budget yourself (₹{current:.0f} → ₹{new_budget:.0f}). "
                "Recommend the increase in your report with the numbers that justify "
                "it; a super admin decides."
            )
        payload["daily_budget_inr"] = new_budget

    work_id = store.create_work(
        kind=config.KIND_TASK,
        agent=ctx.agent,
        title=f"{action} · {campaign.get('title')}"[:200],
        status=config.STATUS_QUEUED,
        parent_id=campaign_id,
        payload={**payload, "summary": f"{action} on {campaign.get('title')}"},
    )
    if not work_id:
        return "Could not record the adjustment (database unavailable)."
    return f"Adjustment {work_id} recorded: {action} on campaign {campaign_id}."


register(Tool(
    name="adjust_campaign",
    description=(
        "Pause or resume a campaign, or lower its daily budget. Budget increases are "
        "not available to you — recommend those in your report instead."
    ),
    parameters={
        "type": "object",
        "properties": {
            "campaign_id": {"type": "string"},
            "action": {"type": "string", "enum": ["pause", "resume", "set_budget"]},
            "daily_budget_inr": {"type": "number", "description": "Required for set_budget. Must not exceed the current budget."},
            "reason": {"type": "string", "description": "Why, citing the numbers you read."},
        },
        "required": ["campaign_id", "action"],
    },
    handler=_adjust_campaign,
    agents=(config.AGENT_ADS,),
    outward=True,
    creates_kind=config.KIND_TASK,
    approval_title="Campaign adjustment awaiting approval",
))


# ── Top Manager ───────────────────────────────────────────────────────────────


def _delegate(args: Dict[str, Any], ctx: ToolContext) -> Any:
    target = str(args.get("agent") or "").lower().strip()
    if target not in config.AGENT_IDS:
        return f"agent must be one of: {', '.join(config.AGENT_IDS)}."
    if target == config.AGENT_MANAGER:
        return "You cannot delegate to yourself."
    if not agent_registry.is_enabled(target):
        return (
            f"{agent_registry.display_name(target)} is switched off, so it will not "
            "pick this up. Mention it in your report instead."
        )

    instruction = str(args.get("instruction") or "").strip()
    if not instruction:
        return "An instruction is required — one specific sentence."

    work_id = store.create_work(
        kind=config.KIND_TASK,
        agent=target,
        title=instruction[:200],
        status=config.STATUS_QUEUED,
        parent_id=ctx.work_id,
        payload={"instruction": instruction, "delegated_by": ctx.agent,
                 "summary": instruction[:200]},
    )
    if not work_id:
        return "Could not delegate (database unavailable)."
    return (
        f"Delegated to {agent_registry.display_name(target)} as {work_id}. "
        f"That agent's own autonomy setting ({agent_registry.autonomy_for(target)}) "
        "still applies to whatever it does next."
    )


register(Tool(
    name="delegate",
    description=(
        "Hand one specific piece of work to another agent. One sentence, actionable, "
        "grounded in a number you actually read. Do not delegate vague busywork."
    ),
    parameters={
        "type": "object",
        "properties": {
            "agent": {"type": "string", "enum": [a for a in config.AGENT_IDS if a != config.AGENT_MANAGER]},
            "instruction": {"type": "string"},
        },
        "required": ["agent", "instruction"],
    },
    handler=_delegate,
    agents=(config.AGENT_MANAGER,),
))


def _write_report(args: Dict[str, Any], ctx: ToolContext) -> Any:
    summary = str(args.get("summary") or "").strip()
    if not summary:
        return "A summary is required."
    work_id = store.create_work(
        kind=config.KIND_REPORT,
        agent=ctx.agent,
        title=(args.get("title") or "Marketing report")[:200],
        status=config.STATUS_DONE,
        parent_id=ctx.work_id,
        payload={
            "summary": summary,
            "metrics": args.get("metrics") or {},
            "recommendations": args.get("recommendations") or [],
        },
    )
    if not work_id:
        return "Could not save the report (database unavailable)."
    return f"Report {work_id} saved. It is now visible on the Overview tab."


register(Tool(
    name="write_report",
    description=(
        "Save your findings as a report on the Overview tab. Include only metrics you "
        "read from a tool; if a number was unavailable, say so in the summary rather "
        "than filling it in."
    ),
    parameters={
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string", "description": "A few sentences a busy owner can read."},
            "metrics": {
                "type": "object",
                "description": "Flat key/value numbers, e.g. revenue_inr, orders, roas.",
            },
            "recommendations": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["summary"],
    },
    handler=_write_report,
    agents=(config.AGENT_MANAGER,),
))


# ── everyone ──────────────────────────────────────────────────────────────────


def _notify_admin(args: Dict[str, Any], ctx: ToolContext) -> Any:
    message = str(args.get("message") or "").strip()
    if not message:
        return "A message is required."
    work_id = store.create_work(
        kind=config.KIND_TASK,
        agent=ctx.agent,
        title=f"⚠ {message[:180]}",
        status=config.STATUS_PENDING_APPROVAL,
        parent_id=ctx.work_id,
        payload={"notice": message, "summary": message[:200],
                 "from_agent": ctx.agent, "requires": "attention"},
    )
    return (
        f"Flagged for the admin as {work_id}."
        if work_id
        else "Could not flag it (database unavailable)."
    )


register(Tool(
    name="notify_admin",
    description=(
        "Raise something that needs a human decision — a blocker, a missing "
        "connection, a number that looks wrong. Use it sparingly."
    ),
    parameters={
        "type": "object",
        "properties": {"message": {"type": "string"}},
        "required": ["message"],
    },
    handler=_notify_admin,
    agents=config.AGENT_IDS,
))
