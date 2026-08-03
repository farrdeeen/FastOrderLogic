"""
services/marketing/images.py
────────────────────────────
Image generation for the Content Creator, via OpenRouter.

Storage follows services/reels/config.py exactly: files land under the gitignored
backend/media tree and are served by routes/media.py, so a generated creative
survives `git clean -fd` on deploy and has a public URL.

That public URL is not incidental — Instagram's Graph API fetches the image from
a URL we give it rather than accepting an upload, so a creative that is not
publicly reachable cannot be published at all. /media/* is deliberately
unauthenticated for this reason (see routes/media.py); paths carry a uuid, so a
draft is unguessable rather than merely unlisted.

OpenRouter's image support is reached through the ordinary chat/completions
endpoint with `modalities: ["image", "text"]` — the model returns the image
inline as a data URI or an https URL. Both shapes are handled, because which one
comes back varies by model and has changed before.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from . import config, wallet

logger = logging.getLogger(__name__)

# Reuse the reels media layout rather than inventing a second one.
try:
    from services.reels import config as reels_config

    MEDIA_ROOT = reels_config.MEDIA_ROOT
    public_url = reels_config.public_url
except Exception:  # pragma: no cover - reels package should always be present
    MEDIA_ROOT = Path(__file__).resolve().parents[2] / "media"

    def public_url(path) -> str:
        return "/media/" + str(Path(path).name)


CREATIVES_DIR = MEDIA_ROOT / "marketing" / "creatives"

_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
}

_DATA_URI = re.compile(r"^data:(?P<mime>image/[a-z+]+);base64,(?P<data>.+)$", re.I)


class ImageError(RuntimeError):
    """Generation failed. The message is surfaced to the admin verbatim.

    `transient` says whether a retry could succeed. It is set explicitly at the
    raise site rather than inferred from the message: a wallet halt carries the
    admin's own wording ("paused for the weekend"), which no keyword list can be
    relied on to recognise, and mistaking it for a permanent failure buries work
    that should simply have waited.
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


def _extract_images(body: dict) -> List[Tuple[str, bool]]:
    """Pull (value, is_data_uri) pairs out of a completion response.

    OpenRouter has returned images in three different places across model
    families, so all three are checked rather than assuming the current one:
      • message.images[].image_url.url        (the documented shape)
      • message.content[] blocks of type image_url
      • a bare data: URI sitting in message.content as text
    """
    choices = body.get("choices") or []
    message = (choices[0].get("message") if choices else {}) or {}
    found: List[Tuple[str, bool]] = []

    for item in message.get("images") or []:
        if not isinstance(item, dict):
            continue
        url = ((item.get("image_url") or {}) if isinstance(item.get("image_url"), dict)
               else {}).get("url") or item.get("url")
        if url:
            found.append((str(url), bool(_DATA_URI.match(str(url)))))

    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") in {"image_url", "image"}:
                url = ((block.get("image_url") or {}) if isinstance(block.get("image_url"), dict)
                       else {}).get("url") or block.get("url") or block.get("data")
                if url:
                    found.append((str(url), bool(_DATA_URI.match(str(url)))))
    elif isinstance(content, str) and _DATA_URI.match(content.strip()):
        found.append((content.strip(), True))

    return found


def _save_bytes(raw: bytes, mime: str, creative_id: str) -> Path:
    CREATIVES_DIR.mkdir(parents=True, exist_ok=True)
    ext = _EXT_BY_MIME.get(mime.lower(), ".png")
    # The uuid is what keeps an unapproved draft unguessable on a public path.
    path = CREATIVES_DIR / f"{creative_id}-{uuid.uuid4().hex[:12]}{ext}"
    path.write_bytes(raw)
    return path


def _materialise(value: str, is_data_uri: bool, creative_id: str) -> Path:
    if is_data_uri:
        match = _DATA_URI.match(value)
        if not match:
            raise ImageError("the model returned a malformed data URI")
        try:
            raw = base64.b64decode(match.group("data"), validate=False)
        except (binascii.Error, ValueError) as exc:
            raise ImageError(f"could not decode the returned image ({exc})") from exc
        return _save_bytes(raw, match.group("mime"), creative_id)

    try:
        resp = requests.get(value, timeout=config.HTTP_TIMEOUT_SECONDS)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise ImageError(f"could not download the generated image ({exc})") from exc
    mime = (resp.headers.get("Content-Type") or "image/png").split(";")[0].strip()
    return _save_bytes(resp.content, mime, creative_id)


LAYOUT_POSTER = "poster"
LAYOUT_PHOTO = "photo"
LAYOUTS = (LAYOUT_POSTER, LAYOUT_PHOTO)

# Upper bound on reference photographs sent with one generation: up to three per
# product across at most two products. Past three per product the fidelity stops
# improving and every extra image is billed as input on every run.
MAX_REFERENCE_IMAGES = 6

# Brand palette for the poster layout. mTm's storefront creatives are dark green
# and white with a gold accent; naming it beats letting the model pick a colour
# scheme afresh on every generation, which is what makes a feed look incoherent.
_BRAND_STYLE = (
    "Brand style: deep forest green and white with a gold/amber accent for "
    "emphasised words. Clean, modern, high-contrast Indian e-commerce look."
)

# The single most important constraint. The reference photographs are of real
# hardware the store actually ships; a creative that "improves" the product is
# worse than useless, because a customer receives the unimproved one.
_REFERENCE_RULE = (
    "The attached photographs are the REAL products. Reproduce each product's "
    "exact shape, proportions, colour, materials, buttons, ports, lens count, "
    "antennas and printed branding precisely as photographed. Do not redesign, "
    "restyle, simplify, embellish or invent any part of the hardware, and do not "
    "substitute a similar-looking product. You may relight, rescale, rotate "
    "slightly and cut the product out onto the new background — nothing more. "
    # Catalogue photography is shot for a product page, so a good number of the
    # reference images are packaging shots. Reproduced faithfully, they put a
    # cardboard box in the middle of the creative.
    "Show ONLY the device itself: exclude the retail box, packaging, printed "
    "inserts, chargers, cables and accessories visible in the photographs, unless "
    "the product being advertised is itself a cable or an accessory."
)

_TEXT_RULE = (
    "Typography must be crisp, correctly spelled and fully legible at feed size. "
    "Every piece of text must fit completely inside the canvas with a clear margin: "
    "never let a word, line or label run off an edge, overlap another element, or "
    "end mid-word — if something does not fit, set it smaller or use fewer words. "
    "Keep all body copy to short labels; do not typeset paragraphs or sentences of "
    "product description onto the creative. "
    "Use ONLY the words given above — do not invent any other text, specification, "
    "model number, price, percentage, rating, offer or claim. Never render a price "
    "or a currency symbol anywhere on the creative. No lorem ipsum, no placeholder "
    "text, no gibberish lettering, no hands, no people, no competitor logos."
)


def _shorten(text: str, width: int) -> str:
    """Trim to `width` on a word boundary, never mid-word.

    A hard slice produced labels like "Stable Dual Antenna Conn" — which the model
    then rendered faithfully, so the creative looked like it had a text-overflow
    bug. Dropping the last whole word reads as a deliberate short label instead.
    """
    text = text.strip()
    if len(text) <= width:
        return text
    cut = text[:width]
    if " " in cut:
        cut = cut[:cut.rindex(" ")]
    return cut.rstrip(" -–—,;:")


def _clean_lines(value: Any, limit: int, width: int = 60) -> List[str]:
    """Normalise a list-or-string field into short display lines.

    `width` is a layout constraint, not a data one: a label longer than the row it
    sits in comes back clipped by the image model, which looks like a rendering
    bug rather than a long label.

    Labels that already fit are preferred over longer ones that would need
    trimming — the catalogue's key_benefits lists are long and mixed, so there is
    usually a naturally short phrase available further down the list.
    """
    if isinstance(value, str):
        items = [part for part in re.split(r"[\n;|]+", value)]
    elif isinstance(value, (list, tuple)):
        items = [str(part) for part in value]
    else:
        return []

    cleaned = []
    for item in items:
        text = " ".join(str(item).split()).strip(" -•*")
        if text and text not in cleaned:
            cleaned.append(text)

    fits = [t for t in cleaned if len(t) <= width]
    if len(fits) >= limit:
        return fits[:limit]
    # Not enough short ones: keep document order, trimming what must be trimmed.
    out = []
    for text in cleaned:
        shortened = _shorten(text, width)
        if shortened and shortened not in out:
            out.append(shortened)
        if len(out) >= limit:
            break
    return out


def build_prompt(spec: Dict[str, Any]) -> str:
    """Turn a creative row's payload into an image prompt.

    Two layouts, because "a creative" means two different things here:

      poster — a designed marketing graphic: headline, per-product feature
        callouts, a benefit strip, brand colours. What a social post actually
        needs; the default.
      photo  — a clean product shot on a plain background, no lettering. Still
        wanted for ad sets and catalogue images, where a text-heavy creative
        reads as an ad and performs worse.

    This module used to hard-code the `photo` behaviour and end every prompt with
    "no text, no words, no letters" — so every creative came back as a bare
    product shot no matter what copy the agent had written. The headline, body and
    angle were generated, stored, and then thrown away at render time.

    `spec["products"]` is a list, so two selected products become one creative
    with a panel each rather than two unrelated posts. Each entry carries its own
    catalogue facts (key_benefits, use_cases, compatible_with), which is what
    turns a generic layout into the product-specific one the store hand-makes.

    Copy is never invented here. Every line comes from the agent (which wrote it
    from the catalogue) or from the catalogue row itself, and the prompt says so —
    an image model asked to fill in a spec sheet will happily draw a fake model
    number. Price is deliberately absent from the creative in every layout: a
    rendered price goes stale the moment the store changes it, and a published
    graphic cannot be quietly corrected.
    """
    items = spec.get("products") or []
    if not items:
        # Single-product row written before `products` existed, or an agent that
        # only named the product. Rebuild the one-item shape so there is exactly
        # one code path below.
        items = [{
            "name": spec.get("product") or "",
            "brand": spec.get("product_brand") or "",
            "model": spec.get("product_model") or "",
            "short_description": spec.get("product_description") or "",
        }]

    angle = str(spec.get("angle") or "").strip()
    layout = str(spec.get("layout") or LAYOUT_POSTER).strip().lower()
    if layout not in LAYOUTS:
        layout = LAYOUT_POSTER
    has_reference = bool(spec.get("reference_image_urls") or spec.get("reference_image_url"))

    if layout == LAYOUT_PHOTO:
        names = ", ".join(str(i.get("name") or "") for i in items if i.get("name"))
        parts = [
            f"Professional product marketing photograph of: {names}.",
            "Clean modern commercial studio lighting, uncluttered background, "
            "sharp focus on the product, shallow depth of field, photorealistic.",
            "Square composition suitable for an Instagram feed post, with clear "
            "empty space in the lower third where a caption can be placed later.",
        ]
        if len(items) > 1:
            parts.append(
                f"Show all {len(items)} products together in one balanced "
                "arrangement, each clearly visible and none overlapping another."
            )
        if angle:
            parts.append(f"The image should convey: {angle}.")
        if has_reference:
            parts.append(_REFERENCE_RULE)
        parts.append(
            "No text, no words, no letters, no numbers, no logos overlaid, "
            "no watermarks, no hands, no people."
        )
        return " ".join(parts)

    headline = str(spec.get("headline") or "").strip() or str(items[0].get("name") or "")
    subheadline = str(spec.get("subheadline") or spec.get("body") or "").strip()
    cta = str(spec.get("cta") or "").strip()
    style_notes = str(spec.get("style_notes") or "").strip()
    multi = len(items) > 1

    parts = [
        "Design a premium square social-media marketing creative for an Indian "
        "consumer-electronics brand — a finished, agency-quality promotional "
        "graphic of the kind a brand posts to Instagram, not a bare product photo.",
    ]

    if multi:
        parts.append(
            f"This creative features {len(items)} products together as a series. "
            "Give each product its own clearly separated panel or band, stacked "
            "vertically, with that product's own photograph, its own name as a "
            "panel heading, and its own feature list. Both panels share one "
            "headline at the top and one benefit strip at the bottom."
        )
    parts.append(
        "Structure the layout in clear zones: a headline area at the top, the "
        "product hero area, a feature-callout area, and a slim benefit strip "
        "across the bottom. Generous margins, strong visual hierarchy, nothing "
        "touching the edges."
    )

    parts.append(
        f'Main headline, large and dominant at the top, render exactly: "{headline}".'
    )
    if subheadline:
        parts.append(f'Supporting line under the headline, exactly: "{subheadline}".')

    for index, item in enumerate(items, start=1):
        label = "Product" if not multi else f"Product {index}"
        name = str(item.get("name") or "").strip()
        bits = [f'{label}: "{name}"']
        if item.get("brand"):
            bits.append(f'brand "{str(item["brand"]).strip()}"')
        if item.get("model"):
            bits.append(f'model "{str(item["model"]).strip()}"')
        parts.append(". ".join([" · ".join(bits)]) + ".")

        # Per-product callouts: the agent's own labels win; otherwise the
        # catalogue's key_benefits, which are already written as short phrases.
        features = _clean_lines(item.get("features"), 6, width=24)
        if not features and not multi:
            features = _clean_lines(spec.get("features"), 6, width=24)
        if not features:
            features = _clean_lines(item.get("key_benefits"), 6, width=24)
        if features:
            rendered = "; ".join(f'"{f}"' for f in features)
            parts.append(
                f"Its feature callouts, exactly {len(features)} of them, each a "
                f"small flat line-art icon beside its label. Labels verbatim, in "
                f"order: {rendered}. Render each label once, on its own row, in "
                "full — never merge two labels into one row, never repeat a label, "
                "never add a label that is not listed, and never clip, truncate or "
                "abbreviate one. Size the rows to fit the longest label."
            )
        elif item.get("short_description"):
            # SOURCE MATERIAL, not copy. Handed over without this framing the model
            # sets the whole paragraph as a line of body text and runs it off the
            # edge of the canvas.
            parts.append(
                "Write three short benefit callouts with flat line-art icons, each "
                "label at most 24 characters, derived from the following product "
                "description. The description is reference material only — do NOT "
                "render its sentences anywhere on the creative, and invent nothing "
                f'beyond it: "{str(item["short_description"])[:400]}".'
            )

    strip = _clean_lines(spec.get("benefit_strip"), 5, width=22)
    if not strip:
        strip = _clean_lines(items[0].get("use_cases"), 5, width=22)
    if strip:
        rendered = "; ".join(f'"{s}"' for s in strip)
        parts.append(
            f"Across the bottom, a slim horizontal strip of {len(strip)} small "
            f"icon-and-label pairs, labels verbatim: {rendered}."
        )

    compat = _clean_lines(items[0].get("compatible_with"), 4, width=24)
    if compat and not multi:
        parts.append(
            "Include a small 'Compatible with' row listing exactly: "
            + "; ".join(f'"{c}"' for c in compat) + "."
        )

    parts.append(
        "The product photographs are the hero of the composition: large, sharply "
        "lit, cleanly cut out, with a soft contact shadow so they sit on the "
        "background rather than float."
    )
    if has_reference:
        parts.append(_REFERENCE_RULE)
        if multi:
            parts.append(
                "The attached photographs are grouped by product in the order the "
                "products are listed above. Keep each product's identity distinct — "
                "do not blend features of one product into another."
            )

    if cta:
        parts.append(f'Call-to-action button or ribbon reading exactly: "{cta}".')
    if angle:
        parts.append(f"The creative should convey: {angle}.")

    parts.append(_BRAND_STYLE)
    if style_notes:
        parts.append(f"Art direction from the client: {style_notes}.")
    parts.append(_TEXT_RULE)
    return " ".join(parts)


def generate(
    spec: Dict[str, Any],
    *,
    creative_id: str,
    work_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate one image. Guards the wallet BEFORE spending and records after.

    Returns {url, path, model, prompt}. Raises ImageError on anything the admin
    needs to see.
    """
    if not config.OPENROUTER_API_KEY:
        raise ImageError("OPENROUTER_API_KEY is not set on the server.")

    # Same contract as the reels pipeline: guard immediately before the billable
    # call, never at the top of a long function where state could have changed.
    try:
        wallet.guard(config.AGENT_CONTENT)
    except wallet.WalletHalted as exc:
        raise ImageError(str(exc), transient=True) from exc

    model = str(spec.get("model") or config.DEFAULT_IMAGE_MODEL)
    prompt = build_prompt(spec)

    # Several angles of the real product, not one. A single photo leaves the far
    # side of the hardware to the model's imagination, which is where invented
    # ports, extra lenses and wrong button counts come from.
    references = spec.get("reference_image_urls")
    if not references:
        single = spec.get("reference_image_url")
        references = [single] if single else []
    references = [str(url) for url in references if url][:MAX_REFERENCE_IMAGES]

    content: Any = prompt
    if references:
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": url}} for url in references
        ]

    try:
        resp = requests.post(
            f"{config.OPENROUTER_BASE_URL}{config.CHAT_ENDPOINT}",
            headers={
                "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [{"role": "user", "content": content}],
                "modalities": ["image", "text"],
            },
            timeout=config.HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise ImageError(f"could not reach OpenRouter ({exc})", transient=True) from exc

    if resp.status_code == 429:
        raise ImageError("OpenRouter rate-limited the image request; it will retry.",
                         transient=True)
    if resp.status_code >= 400:
        raise ImageError(f"OpenRouter returned HTTP {resp.status_code}: {resp.text[:300]}")

    try:
        body = resp.json()
    except ValueError as exc:
        raise ImageError("OpenRouter sent a non-JSON response") from exc

    usage = body.get("usage") or {}
    # Record whatever it cost even if the image itself turns out unusable — the
    # money left regardless, and a silent gap here is exactly what made the old
    # chat-side accounting untrustworthy.
    wallet.record(
        agent=config.AGENT_CONTENT,
        kind="image",
        model=model,
        work_id=work_id,
        cost_usd=float(usage.get("cost") or 0) or _estimate_cost(usage),
        tokens_in=int(usage.get("prompt_tokens") or 0),
        tokens_out=int(usage.get("completion_tokens") or 0),
    )

    images = _extract_images(body)
    if not images:
        raise ImageError(
            f"{model} returned no image. It may not support image output — pick an "
            "image-capable model in the Content Creator's settings."
        )

    value, is_data_uri = images[0]
    path = _materialise(value, is_data_uri, creative_id)
    logger.info("marketing: generated creative image %s (%s)", path.name, model)
    return {
        "url": public_url(path),
        "path": str(path),
        "model": model,
        "prompt": prompt,
    }


def _estimate_cost(usage: dict) -> float:
    """Fallback when OpenRouter does not report a cost for the image call."""
    try:
        tokens = int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        tokens = 0
    if tokens:
        return tokens / 1_000_000 * config.FALLBACK_COST_OUT_PER_M
    # A typical image call bills flat rather than per token; a small non-zero
    # figure keeps the ceiling meaningful instead of letting images look free.
    return 0.04
