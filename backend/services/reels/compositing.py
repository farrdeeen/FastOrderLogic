"""
services/reels/compositing.py
─────────────────────────────
Editable on-screen text (Addendum 8). Text is NEVER baked into the AI-generated
video — it is composited ON TOP of the finished clip with ffmpeg `drawtext`. That
makes every text edit a pure local ffmpeg pass: a few seconds, zero OpenRouter
cost, and fully re-editable because the pre-overlay footage (pre_overlay_url) is
always retained.

    pre_overlay.mp4  +  active text_overlays  ──drawtext──▶  final.mp4

No network, no billing ledger writes — that's the proof the layer is free.
"""

import logging
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from . import config

logger = logging.getLogger(__name__)


class CompositingError(RuntimeError):
    pass


# Anchor point → (x, y) expressions in drawtext's coordinate vocabulary
# (w/h = frame size, tw/th = this text's size). 48px margin from the edges.
_M = 48
_POSITIONS = {
    "top-left": (f"{_M}", f"{_M}"),
    "top-center": ("(w-tw)/2", f"{_M}"),
    "top-right": (f"w-tw-{_M}", f"{_M}"),
    "center": ("(w-tw)/2", "(h-th)/2"),
    "bottom-left": (f"{_M}", f"h-th-{_M}"),
    "bottom-center": ("(w-tw)/2", f"h-th-{_M}"),
    "bottom-right": (f"w-tw-{_M}", f"h-th-{_M}"),
}


def _escape(text: str) -> str:
    """Escape text for a drawtext value. We keep the content to a safe charset
    (product name / price / CTA / caption) and escape the filtergraph specials."""
    text = re.sub(r"[\r\n\t]+", " ", text or "").strip()
    # Drop characters that make filtergraph quoting fragile; keep common symbols.
    text = re.sub(r"[^0-9A-Za-z ₹$€.,!?%&@()\-_/+:'\"]", "", text)
    # Order matters: backslash first.
    text = text.replace("\\", "\\\\")
    text = text.replace(":", r"\:")
    text = text.replace("'", r"\'")
    text = text.replace("%", r"\%")
    text = text.replace(",", r"\,")
    return text[:400]


def _drawtext(overlay: Dict, style: Optional[Dict], fontfile: str) -> str:
    text = _escape(overlay.get("text_content", ""))
    if not text:
        return ""
    style = style or {}
    font_size = int(style.get("font_size") or 48)
    color = style.get("color") or "white"
    bg = style.get("background_color")
    animation = (style.get("animation") or "").lower()

    pos = overlay.get("position") or "bottom-center"
    x, y = _POSITIONS.get(pos, _POSITIONS["bottom-center"])

    parts = [f"text='{text}'", f"fontsize={font_size}", f"fontcolor={color}"]
    if fontfile:
        parts.append(f"fontfile='{fontfile}'")
    if bg:
        parts += ["box=1", f"boxcolor={bg}", "boxborderw=16"]

    # Timing on the assembled timeline. end<=start → show for the whole video.
    start_ms = int(overlay.get("start_time_ms") or 0)
    end_ms = int(overlay.get("end_time_ms") or 0)
    start_s = max(0.0, start_ms / 1000.0)
    if end_ms > start_ms:
        end_s = end_ms / 1000.0
        parts.append(f"enable='between(t,{start_s:.3f},{end_s:.3f})'")

    # A light fade-in (0.4s) if the style asks for it; slide-up nudges y upward.
    if animation in {"fade", "fade-in", "fadein"}:
        parts.append(f"alpha='if(lt(t,{start_s:.3f}),0,if(lt(t,{start_s + 0.4:.3f}),(t-{start_s:.3f})/0.4,1))'")
    elif animation in {"slide-up", "slide_up", "slideup"}:
        y = f"({y})+(1-min(1,(t-{start_s:.3f})/0.4))*40"

    parts.append(f"x={x}")
    parts.append(f"y={y}")
    return "drawtext=" + ":".join(parts)


def composite(pre_path: Path, overlays: List[Dict], styles_by_id: Dict[str, Dict], out_path: Path) -> Path:
    """Burn `overlays` onto `pre_path`, writing `out_path`. Raises
    CompositingError on ffmpeg failure (caller falls back to the pre-overlay
    video). No overlays is handled by the caller, not here."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fontfile = config.resolve_overlay_font()

    chains = []
    for ov in overlays:
        style = styles_by_id.get(ov.get("style_id")) if ov.get("style_id") else None
        dt = _drawtext(ov, style, fontfile)
        if dt:
            chains.append(dt)
    if not chains:
        raise CompositingError("no drawable overlays")

    filtergraph = "[0:v]" + ",".join(chains) + "[v]"
    args = [
        config.FFMPEG_BIN, "-y", "-i", str(pre_path),
        "-filter_complex", filtergraph,
        "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
        "-c:a", "copy",
        str(out_path),
    ]
    try:
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    except FileNotFoundError as exc:
        raise CompositingError(f"ffmpeg not found: {exc}") from exc
    except subprocess.SubprocessError as exc:
        raise CompositingError(f"ffmpeg failed: {exc}") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or b"").decode("utf-8", "ignore")[-400:]
        raise CompositingError(f"ffmpeg exit {proc.returncode}: {tail}")
    if not out_path.exists():
        raise CompositingError("compositing produced no output")
    return out_path
