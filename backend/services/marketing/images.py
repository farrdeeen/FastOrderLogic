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


def build_prompt(spec: Dict[str, Any]) -> str:
    """Turn a creative row's payload into an image prompt.

    Text is deliberately NOT asked for. Image models render lettering badly and
    inconsistently, and the reels feature already established that on-screen text
    belongs in a compositing layer that stays editable and costs nothing
    (services/reels/compositing.py). Headline and body are carried on the row for
    that layer and for the post caption, not baked into the pixels.
    """
    product = str(spec.get("product") or "").strip()
    angle = str(spec.get("angle") or "").strip()
    parts = [
        f"Professional product marketing photograph of: {product}.",
        "Clean modern commercial studio lighting, uncluttered background, "
        "sharp focus on the product, shallow depth of field, photorealistic.",
        "Square composition suitable for an Instagram feed post, with clear "
        "empty space in the lower third where a caption can be placed later.",
    ]
    if angle:
        parts.append(f"The image should convey: {angle}.")
    if spec.get("reference_image_url"):
        parts.append(
            "Match the product's real shape, colour and branding exactly as shown "
            "in the reference image. Do not redesign or restyle the product."
        )
    parts.append(
        "No text, no words, no letters, no numbers, no logos overlaid, "
        "no watermarks, no hands, no people."
    )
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

    content: Any = prompt
    reference = spec.get("reference_image_url")
    if reference:
        content = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": str(reference)}},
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
