"""
services/marketing/executors.py
───────────────────────────────
Turning a claimed mkt_work row into a real action.

One executor per kind. The worker (worker.py) owns claiming and retry policy;
this module owns "what does doing this actually mean".

The thing to hold onto: **an executor never re-checks autonomy.** By the time a
row is claimable it has already passed the gate in tools/dispatch — either the
agent was on 'auto', or a human approved it. Re-checking here would be both
redundant and wrong (an approved row would be blocked forever). What executors DO
check is the connection's live flag, which is the separate, per-account decision
about whether agents may act on it at all.

Every executor returns (status, error). They never raise: the worker records
whatever comes back, and a raised exception would strand the claim.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from . import config, connections, store, wallet

logger = logging.getLogger(__name__)

# Which connection kind serves which publishing platform.
_PLATFORM_CONN = {
    "instagram": config.CONN_INSTAGRAM,
    "facebook": config.CONN_FACEBOOK,
    "youtube": config.CONN_YOUTUBE,
    "whatsapp": config.CONN_WHATSAPP,
}

_ADS_CONN = {
    "meta": config.CONN_META_ADS,
    "google": config.CONN_GOOGLE_ADS,
}


def effective_payload(work: dict) -> Dict[str, Any]:
    """The row's payload as an executor should read it.

    Two shapes reach here and they are not the same. An agent on 'auto' calls a
    tool that writes its fields flat (`{"product": …, "format": …}`). An agent on
    'approve' never reaches the tool at all: the gate in tools/dispatch captures
    the call and stores it as `{"tool": …, "arguments": {"product": …}}`, because
    the UI renders those arguments for the human deciding on it.

    Executors used to read only the flat shape, so every creative, post and
    campaign that went through an approval — which is the *default* for three of
    the four agents — arrived with its product, format and caption missing, and
    generated against empty strings.

    Flattening on read rather than changing what the gate stores keeps the
    approval UI and the stored history untouched. Arguments win over the outer
    keys: they are what the human actually approved.
    """
    payload = work.get("payload") or {}
    arguments = payload.get("arguments")
    if isinstance(arguments, dict):
        return {**payload, **arguments}
    return payload


def _first_live_connection(kind: str) -> Tuple[Optional[dict], str]:
    """The first connection of `kind` that agents are actually allowed to use.

    Returns (connection, reason_if_none). The reason is written onto the row so
    the admin sees "Instagram is in draft mode" rather than a bare failure.
    """
    rows = store.list_connections(kind, status=connections.STATUS_CONNECTED)
    if not rows:
        return None, f"No connected {kind} account. Add one in Connections."
    problems = []
    for row in rows:
        ok, why = connections.usable(row["id"], require_live=True)
        if ok:
            return row, ""
        problems.append(why)
    return None, problems[0] if problems else f"No usable {kind} account."


# ── Creatives ─────────────────────────────────────────────────────────────────


def execute_creative(work: dict) -> Tuple[str, Optional[str]]:
    """Generate the asset a creative row describes.

    Images go through services/marketing/images.py. Video reuses the entire
    existing reels pipeline rather than growing a second video path — the reel
    generator already handles drift checking, Hindi voiceover, assembly and its
    own spend ledger.
    """
    work_id = work["id"]
    payload = effective_payload(work)
    fmt = str(payload.get("format") or "image").lower()

    if fmt == "video":
        return _execute_video_creative(work)

    from . import images  # local import: Pillow/requests only needed on this path

    # The catalogue rows are the source of every factual claim on the creative.
    # They are resolved here rather than trusted from the agent's arguments so a
    # hallucinated feature or model number cannot reach the pixels.
    spec = _creative_spec(payload)

    try:
        result = images.generate(spec, creative_id=work_id, work_id=work_id)
    except images.ImageError as exc:
        # A wallet halt or a rate limit is not a defect in the creative — it goes
        # back on the queue and runs when the admin resumes. The raise site says
        # which it is; do NOT try to infer it from the message, because a halt
        # carries the admin's own wording and no keyword list survives that.
        if getattr(exc, "transient", False):
            return config.STATUS_QUEUED, str(exc)
        return config.STATUS_FAILED, str(exc)

    store.merge_payload(work_id, {
        "image_url": result["url"],
        "asset_path": result["path"],
        "image_model": result["model"],
        "image_prompt": result["prompt"],
        # Recorded so the Content tab can show what the render was anchored to —
        # "which real product is this?" is the first question about any creative.
        "reference_image_url": (spec.get("reference_image_urls") or [""])[0],
        "reference_image_urls": spec.get("reference_image_urls") or [],
    })
    _handoff_to_social(work_id, payload, media_kind="image")
    return config.STATUS_DONE, None


def _handoff_to_social(
    creative_id: str, payload: Dict[str, Any], *, media_kind: str,
) -> None:
    """Ask the Social Media Manager to post a creative that has just been made.

    This is the step the chain was missing. A brief of "announce X on Instagram
    and Facebook" produced: manager delegates → Content Creator makes the
    creative → and stop. Nothing ever told Social to post it, so a finished,
    approved creative sat on the board indefinitely and the run looked complete
    from every angle except the one that mattered.

    Queued as an ordinary task, so it goes through the same worker, the same
    autonomy gate and the same approval queue as anything else — this closes a
    gap in the workflow, it does not open a hole in the safety model. If Social
    is set to 'needs approval' the post still stops for a human; the difference
    is that it now gets written at all.

    The handoff is now unconditional. It used to fire only when the agent had
    filled in `then_post_to`, which made the entire chain depend on a language
    model remembering an optional argument — and when the Manager's brief named
    no platform ("develop new creative assets for the upcoming campaigns"), it
    did not. The creative generated, went to 'done', and nothing was ever posted
    or even queued for approval, with no error on any row to say so. A creative
    exists in order to be published, so publishing it is the default and
    `asset_only` is the way to opt out.
    """
    if payload.get("asset_only"):
        return
    # Fired once. A row that is re-queued by hand (or by a stale-claim reclaim
    # after a restart) must not produce a second post of the same creative.
    if payload.get("handoff_task_id"):
        return

    # Re-validated here rather than trusted: the tool filters these on the way in,
    # but a row can also be hand-edited or arrive from an older schema, and a task
    # to publish to "nonsense" would sit in the queue failing forever.
    raw = payload.get("then_post_to") or []
    if isinstance(raw, str):
        raw = [raw]
    asked = [
        p for p in (str(x).lower().strip() for x in raw) if p in _PLATFORM_CONN
    ]
    # The store's rule for this media kind always applies — both feeds for an
    # image, both Reels plus YouTube for a video. The agent may add to that set
    # but not narrow it, and YouTube is dropped from a still because there is no
    # way to publish one there.
    platforms = list(config.platforms_for_media(media_kind))
    platforms += [
        p for p in asked
        if p not in platforms and not (p == "youtube" and media_kind != "video")
    ]

    product = str(payload.get("product") or "").strip()
    label = product or "the new creative"
    asset_word = "video" if media_kind == "video" else "image"
    instruction = (
        f"Post creative {creative_id} to {', '.join(platforms)} — all of them, in "
        "ONE schedule_post call, not one call per platform. It is finished and "
        f"its {asset_word} is ready: pass its id as creative_id, do not create a "
        "new creative and do not search the board for a different one. Write the "
        f"caption for {label} to the full structure in the schedule_post "
        "description, using that product's real key_benefits and use_cases."
    )
    new_id = store.create_work(
        kind=config.KIND_TASK,
        agent=config.AGENT_SOCIAL,
        title=f"Post: {label}"[:200],
        status=config.STATUS_QUEUED,
        parent_id=creative_id,
        payload={
            "instruction": instruction,
            "summary": f"Post {label} to {', '.join(platforms)}",
            # Handed over explicitly so the agent does not have to go looking —
            # the search is what burned its whole hop budget the first time.
            "creative_id": creative_id,
            "platforms": platforms,
            "product_ids": payload.get("product_ids") or [],
            "delegated_by": "content",
            "source": "creative_handoff",
        },
    )
    if new_id:
        # Written back so a re-run of this row cannot queue the same post twice.
        store.merge_payload(creative_id, {"handoff_task_id": new_id})
        logger.info(
            "marketing: creative %s (%s) handed to social for %s (task %s)",
            creative_id, media_kind, ", ".join(platforms), new_id,
        )


"""How many products one creative may combine. Two fit as stacked panels the way
the store's hand-made series creatives do; beyond that every panel is too small
to read at feed size, so the agent is told to make a second creative instead."""
MAX_PRODUCTS_PER_CREATIVE = 2

# Per product, so two products still fit inside images.MAX_REFERENCE_IMAGES.
_REFS_PER_PRODUCT = 3


def _catalogue_ids(payload: Dict[str, Any]) -> List[int]:
    """The product ids this creative is about, in the order given.

    Accepts `product_ids` (the list form), a single `product_id`, or nothing —
    in which case the free-text product name the agent wrote is matched back to
    the catalogue, which is all older rows carry.
    """
    raw = payload.get("product_ids")
    if isinstance(raw, (int, str)):
        raw = [raw]
    elif not isinstance(raw, (list, tuple)):
        raw = []
    if not raw and payload.get("product_id"):
        raw = [payload["product_id"]]

    ids: List[int] = []
    for value in raw:
        try:
            pid = int(value)
        except (TypeError, ValueError):
            continue
        if pid not in ids:
            ids.append(pid)
    if ids:
        return ids[:MAX_PRODUCTS_PER_CREATIVE]

    if payload.get("product"):
        from . import products

        match = products.find_one(str(payload["product"]))
        if match:
            return [match["product_id"]]
    return []


def _creative_spec(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Merge the creative row with everything the catalogue knows about it.

    The agent supplies the copy; the catalogue supplies the facts and the
    photographs. Where they overlap the catalogue wins, because the agent can
    hallucinate a specification and the products table cannot.

    Reference photographs are the reason this matters most: images.generate has
    always accepted them, but nothing set them, so creatives were rendered from
    the product NAME and came back as plausible-looking hardware the store does
    not sell. Several angles per product are sent, so the far side of the device
    is photographed rather than imagined.
    """
    from . import products

    ids = _catalogue_ids(payload)
    records = products.detail(ids) if ids else []

    # Per-product copy the agent wrote, positional: features_by_product[0] goes
    # with the first product. A flat `features` list stays valid for one product.
    per_product = payload.get("features_by_product")
    if not isinstance(per_product, (list, tuple)):
        per_product = []

    items: List[Dict[str, Any]] = []
    references: List[str] = []
    for index, record in enumerate(records):
        item = dict(record)
        if index < len(per_product) and per_product[index]:
            item["features"] = per_product[index]
        items.append(item)
        references.extend((record.get("images") or [])[:_REFS_PER_PRODUCT])

    if not items:
        # Nothing matched the catalogue. Still render, using only what the agent
        # wrote — a creative with no reference beats silently failing the row.
        items = [{
            "name": payload.get("product") or "",
            "brand": payload.get("product_brand") or "",
            "model": payload.get("product_model") or "",
            "short_description": payload.get("product_description") or "",
            "features": payload.get("features") or [],
        }]

    explicit = payload.get("reference_image_urls")
    if isinstance(explicit, (list, tuple)) and explicit:
        references = [str(url) for url in explicit if url]
    elif payload.get("reference_image_url"):
        references = [str(payload["reference_image_url"])]

    return {
        **payload,
        "products": items,
        "reference_image_urls": references,
    }


def _execute_video_creative(work: dict) -> Tuple[str, Optional[str]]:
    """Hand a video creative to the reels pipeline and track it by reel id."""
    work_id = work["id"]
    payload = effective_payload(work)

    existing = payload.get("reel_id")
    if existing:
        return _poll_reel(work_id, existing, payload)

    # A reel needs source photographs, which an agent cannot invent — they are
    # uploaded by a human on the Product Reels tab. Say so plainly rather than
    # failing with something the admin has to decode.
    return config.STATUS_PENDING_APPROVAL, (
        "Video creatives are produced on the Product Reels tab, which needs real "
        "product photographs uploaded by a person. Open Product Reels, create the "
        "reel, then link it here."
    )


def _poll_reel(
    work_id: str, reel_id: str, payload: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Optional[str]]:
    try:
        from services.reels import store as reel_store

        reel = reel_store.get_reel(reel_id)
    except Exception as exc:  # noqa: BLE001
        return config.STATUS_FAILED, f"Could not read reel {reel_id}: {exc}"
    if not reel:
        return config.STATUS_FAILED, f"Reel {reel_id} no longer exists."

    status = str(reel.get("status") or "")
    if status == "ready":
        store.merge_payload(work_id, {"video_url": reel.get("final_video_url")})
        # The video path used to end here, so a finished reel never reached the
        # Social Media Manager at all — only the image path handed off. A video
        # goes out as a Reel on Instagram and Facebook and as a video on YouTube.
        _handoff_to_social(work_id, payload or {}, media_kind="video")
        return config.STATUS_DONE, None
    if status in {"failed", "halted"}:
        return config.STATUS_FAILED, reel.get("error") or f"Reel {status}."
    # Still generating — put it back so a later pass checks again.
    return config.STATUS_QUEUED, f"Reel is {status}."


# ── Posts ─────────────────────────────────────────────────────────────────────


def execute_post(work: dict) -> Tuple[str, Optional[str]]:
    """Publish one post to every platform its media belongs on.

    Platforms are independent: Instagram failing must not stop the Facebook post
    from going out, and a platform that already succeeded must never be published
    twice if the row is retried. Per-platform results are recorded on the row,
    and only the outstanding ones are attempted.

    The set itself is derived from the asset rather than read off the row — see
    config.platforms_for_media. tools/workflow applies the same rule when the
    post is written, so this is load-bearing only for rows queued before that
    existed, rows written by hand, and any future caller that reaches the
    executor another way.
    """
    work_id = work["id"]
    payload = effective_payload(work)

    caption = str(payload.get("caption") or "").strip()
    media_url, media_kind = _resolve_media(payload)
    asked = [p for p in (payload.get("platforms") or []) if p in _PLATFORM_CONN]

    if media_kind == "none":
        # No asset resolved, so there is no media to derive a set from. Publish
        # only where the agent asked — forcing a text-only post onto Instagram,
        # which has no such thing, would fail every time.
        platforms = asked
    else:
        platforms = list(config.platforms_for_media(media_kind))
        platforms += [
            p for p in asked
            if p not in platforms and not (p == "youtube" and media_kind != "video")
        ]
    if not platforms:
        return config.STATUS_FAILED, "No valid platforms on this post."

    results: Dict[str, Any] = dict(payload.get("results") or {})
    elsewhere = _published_elsewhere(payload.get("creative_id"), work_id)
    from .channels import publish_to

    for platform in platforms:
        if (results.get(platform) or {}).get("ok"):
            continue  # already published on an earlier attempt — never repeat
        if platform in elsewhere:
            # A sibling row already put this exact creative on this platform.
            # Two rows for one creative is what the model's post-per-platform
            # habit produced; approving both must not post the product twice.
            results[platform] = {
                "ok": True, "skipped": True, "platform": platform,
                **elsewhere[platform],
            }
            logger.info("marketing: %s already published %s — skipping on %s",
                        platform, payload.get("creative_id"), work_id)
            continue

        conn, reason = _first_live_connection(_PLATFORM_CONN[platform])
        if not conn:
            results[platform] = {"ok": False, "error": reason, "retryable": True}
            continue

        try:
            outcome = publish_to(
                platform,
                connection=conn,
                caption=caption,
                media_url=media_url,
                media_kind=media_kind,
                payload=payload,
            )
            results[platform] = {"ok": True, **outcome}
            logger.info("marketing: published %s to %s (%s)",
                        work_id, platform, outcome.get("external_ref"))
        except Exception as exc:  # noqa: BLE001 — one platform must not kill the rest
            logger.warning("marketing: %s publish failed for %s: %s", platform, work_id, exc)
            results[platform] = {"ok": False, "error": str(exc)[:500], "retryable": True}

    store.merge_payload(work_id, {"results": results})

    succeeded = [p for p in platforms if (results.get(p) or {}).get("ok")]
    failed = [p for p in platforms if not (results.get(p) or {}).get("ok")]

    if not failed:
        refs = [str((results[p] or {}).get("external_ref") or "") for p in succeeded]
        store.update_work(work_id, external_ref=(refs[0] if refs else None))
        return config.STATUS_DONE, None
    if succeeded:
        # Partly out. Done, but the error column names what did not go, so the
        # admin can retry just those rather than re-publishing the lot.
        return config.STATUS_DONE, (
            "Published to " + ", ".join(succeeded)
            + ". Still outstanding: "
            + "; ".join(f"{p}: {(results[p] or {}).get('error')}" for p in failed)
        )
    return config.STATUS_QUEUED, "; ".join(
        f"{p}: {(results[p] or {}).get('error')}" for p in failed
    )


def _published_elsewhere(creative_id: Any, work_id: str) -> Dict[str, Dict[str, Any]]:
    """Platforms another post row has already published this same creative to.

    The Social Media Manager's failure mode is making one post row per platform
    for a single creative, so a creative can have siblings on the board. Once
    two rows exist, each carries its own `results` and neither can see the
    other's — approve both and the product is posted twice on every platform
    they share.

    Keyed by platform, valued with that row's external_ref and permalink so the
    skip is recorded with the real post it points at rather than a bare flag.
    """
    if not creative_id:
        return {}
    found: Dict[str, Dict[str, Any]] = {}
    for row in store.list_work(kind=config.KIND_POST, limit=100):
        if row.get("id") == work_id:
            continue
        row_payload = effective_payload(row)
        if str(row_payload.get("creative_id") or "") != str(creative_id):
            continue
        for platform, outcome in (row_payload.get("results") or {}).items():
            if not isinstance(outcome, dict) or not outcome.get("ok"):
                continue
            if outcome.get("skipped"):
                continue  # itself a skip — don't chain one skip off another
            found.setdefault(platform, {
                "external_ref": outcome.get("external_ref"),
                "permalink": outcome.get("permalink"),
                "published_by": row.get("id"),
            })
    return found


def _resolve_media(payload: dict) -> Tuple[Optional[str], str]:
    """Find the asset a post should carry, following creative_id if given."""
    for key, kind in (("video_url", "video"), ("image_url", "image")):
        if payload.get(key):
            return str(payload[key]), kind

    creative_id = payload.get("creative_id")
    if creative_id:
        creative = store.get_work(str(creative_id))
        if creative:
            cp = creative.get("payload") or {}
            if cp.get("video_url"):
                return str(cp["video_url"]), "video"
            if cp.get("image_url"):
                return str(cp["image_url"]), "image"
    return None, "none"


# ── Campaigns ─────────────────────────────────────────────────────────────────


def execute_campaign(work: dict) -> Tuple[str, Optional[str]]:
    """Create an ad campaign, or hold it as a draft when we cannot yet.

    Draft mode is the normal state until an ad account exists, is authenticated
    and is switched to live. A draft is a complete, reviewable campaign spec the
    admin can apply by hand — not an error.
    """
    work_id = work["id"]
    payload = effective_payload(work)
    platform = str(payload.get("platform") or "").lower()
    if platform not in _ADS_CONN:
        return config.STATUS_FAILED, f"Unknown ad platform '{platform}'."

    # Never launch twice. Check every place the launch is recorded, not just one:
    # the id lands on the row's external_ref COLUMN and in payload.campaign_ref,
    # and an earlier version of this guard read payload["external_ref"] — which
    # is never set — so a re-run created a second, real, spending campaign.
    already = (
        work.get("external_ref")
        or payload.get("campaign_ref")
        or payload.get("launched")
    )
    if already:
        logger.info("marketing: campaign %s already launched (%s) — not relaunching",
                    work_id, already)
        return config.STATUS_DONE, None

    conn, reason = _first_live_connection(_ADS_CONN[platform])
    if not conn:
        store.merge_payload(work_id, {"draft_mode": True, "draft_reason": reason})
        return config.STATUS_PENDING_APPROVAL, (
            f"Held as a draft — {reason} The full spec is on this row and can be "
            "set up by hand in the meantime."
        )

    from .ads import adapter_for

    try:
        adapter = adapter_for(platform, conn)
        result = adapter.create_campaign(payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("marketing: campaign launch failed for %s: %s", work_id, exc)
        return config.STATUS_FAILED, str(exc)[:1000]

    store.merge_payload(work_id, {
        "draft_mode": False,
        "launched": True,
        "campaign_ref": result.get("campaign_id"),
        "launch_detail": result,
    })
    store.update_work(work_id, external_ref=str(result.get("campaign_id") or "")[:120])
    logger.info("marketing: launched %s campaign %s", platform, result.get("campaign_id"))
    return config.STATUS_DONE, None


def execute_campaign_adjustment(work: dict) -> Tuple[str, Optional[str]]:
    """Pause, resume or lower the budget on an existing campaign."""
    work_id = work["id"]
    payload = effective_payload(work)
    action = str(payload.get("action") or "").lower()
    campaign_id = str(payload.get("campaign_id") or "")

    campaign = store.get_work(campaign_id) if campaign_id else None
    if not campaign:
        return config.STATUS_FAILED, f"Campaign {campaign_id} no longer exists."

    cp = campaign.get("payload") or {}
    external_ref = campaign.get("external_ref") or cp.get("campaign_ref")
    platform = str(cp.get("platform") or "").lower()

    if not external_ref:
        # Never launched, so there is nothing live to change — just amend the
        # draft spec so the adjustment isn't silently lost.
        if action == "set_budget" and payload.get("daily_budget_inr"):
            store.merge_payload(campaign_id,
                                {"daily_budget_inr": payload["daily_budget_inr"]})
            return config.STATUS_DONE, "Campaign is still a draft — its budget was updated."
        return config.STATUS_DONE, "Campaign is still a draft; nothing live to change."

    conn, reason = _first_live_connection(_ADS_CONN.get(platform, ""))
    if not conn:
        return config.STATUS_QUEUED, reason

    from .ads import adapter_for

    try:
        adapter = adapter_for(platform, conn)
        if action == "pause":
            adapter.set_status(external_ref, paused=True)
        elif action == "resume":
            adapter.set_status(external_ref, paused=False)
        elif action == "set_budget":
            adapter.set_budget(external_ref, float(payload.get("daily_budget_inr") or 0))
            store.merge_payload(campaign_id,
                                {"daily_budget_inr": payload.get("daily_budget_inr")})
        else:
            return config.STATUS_FAILED, f"Unknown action '{action}'."
    except Exception as exc:  # noqa: BLE001
        return config.STATUS_FAILED, str(exc)[:1000]

    return config.STATUS_DONE, None


# ── Registry ──────────────────────────────────────────────────────────────────

EXECUTORS = {
    config.KIND_CREATIVE: execute_creative,
    config.KIND_POST: execute_post,
    config.KIND_CAMPAIGN: execute_campaign,
}


def is_campaign_adjustment(work: dict) -> bool:
    """A task row carrying an action+campaign_id is an adjustment, not an
    instruction for the agent runtime."""
    payload = effective_payload(work)
    return bool(payload.get("action") and payload.get("campaign_id"))
