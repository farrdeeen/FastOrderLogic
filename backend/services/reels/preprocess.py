"""
services/reels/preprocess.py
────────────────────────────
Photo preprocessing pipeline (Section 3.1). Runs BEFORE any AI call so the video
model is always conditioned on a consistent, canonical framing of the product —
never the raw upload. This is the first app-controlled fidelity layer.

What "canonical" means here (dependency-light, Pillow only):
  • auto-orient from EXIF
  • trim near-uniform borders so the product fills the frame consistently
  • center on a fixed square canvas with a clean, neutral background
  • normalise size so every segment is anchored on an identically-framed image

A heavier background-removal model (rembg / U^2-Net) would improve isolation, but
it drags in onnxruntime/torch and would jeopardise the locked, CI-critical
dependency set. The `_clean_background_pad` seam below is where such a step slots
in later without touching callers.
"""

import io
import logging
from pathlib import Path
from typing import Optional, Tuple

from PIL import Image, ImageOps, ImageChops

from . import config

logger = logging.getLogger(__name__)

_BG_COLOR = (245, 245, 245)  # near-white studio backdrop for the padded canvas


def _load(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)  # honour phone orientation
    return img.convert("RGB")


def _autotrim(img: Image.Image, tol: int = 12) -> Image.Image:
    """Trim a near-uniform border (common in product shots on white)."""
    try:
        bg = Image.new("RGB", img.size, img.getpixel((0, 0)))
        diff = ImageChops.difference(img, bg)
        bbox = ImageChops.add(diff, diff, 2.0, -tol).getbbox()
        if bbox:
            return img.crop(bbox)
    except Exception:
        pass
    return img


def _clean_background_pad(img: Image.Image, size: int) -> Image.Image:
    """Center the (trimmed) product on a fixed square neutral canvas.

    Seam for a future real background-removal step: strip the background to
    transparency first, then composite onto this canvas.
    """
    img = img.copy()
    img.thumbnail((size, size), Image.LANCZOS)
    canvas = Image.new("RGB", (size, size), _BG_COLOR)
    x = (size - img.width) // 2
    y = (size - img.height) // 2
    canvas.paste(img, (x, y))
    return canvas


def make_canonical(data: bytes, out_path: Path) -> Tuple[Path, Tuple[int, int]]:
    """Produce and save the canonical version of one uploaded photo.

    Returns (saved_path, (width, height)). This saved file — not the raw upload —
    is what every segment's dual-frame conditioning uses.
    """
    img = _load(data)
    img = _autotrim(img)
    canonical = _clean_background_pad(img, config.CANONICAL_SIZE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canonical.save(out_path, format="JPEG", quality=90)
    return out_path, canonical.size


def to_data_uri(path: Path) -> Optional[str]:
    """Base64 data URI of a canonical image, for sending to the video model as a
    first/last-frame anchor without needing the file to be publicly reachable."""
    try:
        import base64

        raw = Path(path).read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    except Exception as exc:
        logger.warning("reels: failed to build data URI for %s: %s", path, exc)
        return None
