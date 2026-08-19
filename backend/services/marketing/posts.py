"""
services/marketing/posts.py
───────────────────────────
Reading back the posts we have ALREADY published, from our own board.

Every post — written by the content agent or composed by hand from the Compose
tab — is one mkt_work row of kind 'post' whose payload carries the caption, the
media that lives in our media tree, and a per-platform `results` map written by
executors/manual_post once the publish succeeded. That is the whole record;
nothing here calls Meta.

One row can be live on both Instagram and Facebook, so a row fans out into one
entry PER platform: each carries that platform's own permalink.

Parsing that board is the expensive part — 500 LONGTEXT payloads off the wire,
500 json.loads, plus a creative lookup for any post that carries its media by
reference. Doing it per keystroke was the whole weight of the search, so it is
done once per BOARD VERSION instead: store.board_version() is a single-row
counter bumped by every write to mkt_work and readable by every gunicorn worker,
so the cache below cannot go stale — a new post moves the version and the next
call rebuilds. Same mechanism the brain uses, for the same reason.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Dict, List, Optional

from . import config, store
from .executors import effective_payload

logger = logging.getLogger(__name__)

PLATFORMS = ("facebook", "instagram")

# How far back the picker can see. The board is small (prod marketing data is
# tiny) and this is now paid once per board version, not once per keystroke.
SCAN_LIMIT = 500

_index_lock = threading.Lock()
_index_cache: Dict[str, Any] = {"version": -1, "entries": []}


def _media(payload: Dict[str, Any]) -> tuple[str, str]:
    """The asset this post carries, following creative_id like the executor does."""
    for key, kind in (("video_url", "video"), ("image_url", "image")):
        if payload.get(key):
            return str(payload[key]), kind

    creative_id = payload.get("creative_id")
    if creative_id:
        creative = store.get_work(str(creative_id))
        if creative:
            cp = effective_payload(creative)
            if cp.get("video_url"):
                return str(cp["video_url"]), "video"
            if cp.get("image_url"):
                return str(cp["image_url"]), "image"
    return "", "none"


def _entry(row: Dict[str, Any], platform: str, outcome: Dict[str, Any],
           media_url: str, media_kind: str, caption: str,
           search_text: str) -> Dict[str, Any]:
    return {
        "id": f"{row['id']}:{platform}",
        "work_id": row["id"],
        "platform": platform,
        "caption": caption,
        # Pre-lowered caption + title + product, built here so the caller — the
        # picker, in the browser — never has to rebuild it per keystroke.
        "search_text": search_text,
        "media_url": media_url,
        "media_kind": media_kind,
        "permalink": str(outcome.get("permalink") or ""),
        "external_ref": str(outcome.get("external_ref") or ""),
        "posted_at": (row.get("updated_at") or row.get("created_at")),
    }


def _flatten(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One board row → one entry per platform it is actually live on."""
    payload = effective_payload(row)
    results = payload.get("results") or {}
    live = [
        p for p in PLATFORMS
        if isinstance(results.get(p), dict) and results[p].get("ok")
    ]
    if not live:
        return []  # never published, or every platform failed

    media_url, media_kind = _media(payload)
    if media_kind == "none":
        return []  # nothing to forward — a text-only Page post is not pickable

    caption = str(payload.get("caption") or "").strip()
    search_text = " ".join(
        str(v) for v in (
            caption,
            row.get("title") or "",
            payload.get("product") or "",
            payload.get("product_name") or "",
        ) if v
    ).lower()
    return [
        _entry(row, p, results[p], media_url, media_kind, caption, search_text)
        for p in live
    ]


def _entries() -> List[Dict[str, Any]]:
    """Every published post, newest first, parsed at most once per board version."""
    version = store.board_version()
    if _index_cache["version"] == version:
        return _index_cache["entries"]
    with _index_lock:
        if _index_cache["version"] == version:  # another thread just built it
            return _index_cache["entries"]
        entries: List[Dict[str, Any]] = []
        for row in store.list_work(kind=config.KIND_POST, limit=SCAN_LIMIT):
            entries.extend(_flatten(row))
        _index_cache["entries"] = entries
        _index_cache["version"] = version
        logger.info("marketing: post index rebuilt — %d entries at version %s",
                    len(entries), version)
        return entries


def _tokens(query: str) -> List[str]:
    return [t for t in re.split(r"[^0-9a-z]+", (query or "").lower()) if t]


def list_published(
    platform: str,
    query: str = "",
    limit: int = 24,
) -> List[Dict[str, Any]]:
    """Posts live on `platform`, newest first, optionally narrowed by `query`.

    Called with no query this is the whole index — which is how the chat picker
    uses it: it takes the list once and does its own ranked matching in the
    browser, so typing costs no request at all. The token filter here is for
    callers that want the server to narrow instead.
    """
    platform = (platform or "").strip().lower()
    if platform not in PLATFORMS:
        return []

    tokens = _tokens(query)
    out: List[Dict[str, Any]] = []
    for entry in _entries():
        if entry["platform"] != platform:
            continue
        if tokens and not all(t in entry["search_text"] for t in tokens):
            continue
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def get_published(work_id: str, platform: str) -> Optional[Dict[str, Any]]:
    """One published post by row id + platform, or None if it is not live there.

    Reads the row directly rather than the index: this is the send path, and it
    must answer for a post older than SCAN_LIMIT too.
    """
    row = store.get_work(str(work_id))
    if not row or row.get("kind") != config.KIND_POST:
        return None
    platform = (platform or "").strip().lower()
    return next(
        (e for e in _flatten(row) if e["platform"] == platform),
        None,
    )
