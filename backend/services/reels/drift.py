"""
services/reels/drift.py
───────────────────────
Post-generation drift check — the automated product-fidelity QA gate. After a
reel is generated we compare EVERY canonical reference photo against a few
sampled frames of the generated clip and take the best match — a reel is
conditioned on several photos, and Seedance is free to lean on any subset of
them for a given shot, so scoring against only one reference photo would flag
perfectly faithful reels whose sampled frame simply favoured a different
picture. Below `config.DRIFT_THRESHOLD` the pipeline auto-retries once, then
flags the reel for manual review instead of auto-publishing it.

Similarity here is a perceptual dHash Hamming comparison computed with Pillow
only — no CLIP/torch, so the locked dependency set is untouched. dHash is robust
to the lighting/compression differences between a still photo and a video frame
while still reacting strongly to real shape/logo/packaging drift, which is what
this gate exists to catch. The score is logged per segment for threshold tuning.
"""

import logging
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional

from PIL import Image

from . import config

logger = logging.getLogger(__name__)

_HASH_SIZE = 16  # 16x17 grayscale grid -> 256-bit dHash


def _dhash(img: Image.Image) -> int:
    small = img.convert("L").resize((_HASH_SIZE + 1, _HASH_SIZE), Image.LANCZOS)
    px = list(small.getdata())
    w = _HASH_SIZE + 1
    bits = 0
    for row in range(_HASH_SIZE):
        for col in range(_HASH_SIZE):
            left = px[row * w + col]
            right = px[row * w + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return bits


def _similarity(hash_a: int, hash_b: int, nbits: int) -> float:
    hamming = bin(hash_a ^ hash_b).count("1")
    return 1.0 - (hamming / float(nbits))


def _image_hash(path: Path) -> Optional[int]:
    try:
        with Image.open(path) as img:
            return _dhash(img)
    except Exception as exc:
        logger.warning("reels.drift: hashing %s failed: %s", path, exc)
        return None


def extract_frames(video_path: Path, n: int, work_dir: Path) -> List[Path]:
    """Sample up to `n` evenly-spaced frames from a clip via ffmpeg. Returns [] if
    ffmpeg is unavailable — the caller treats that as "cannot verify"."""
    work_dir.mkdir(parents=True, exist_ok=True)
    out_pattern = str(work_dir / "frame_%03d.jpg")
    # fps low enough to sample across the clip; -frames caps the count.
    try:
        subprocess.run(
            [
                config.FFMPEG_BIN, "-y", "-i", str(video_path),
                "-vf", f"fps=1,scale={config.CANONICAL_SIZE}:-1",
                "-frames:v", str(max(1, n)),
                out_pattern,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
        )
    except (subprocess.SubprocessError, FileNotFoundError, OSError) as exc:
        logger.warning("reels.drift: ffmpeg frame extraction failed: %s", exc)
        return []
    return sorted(work_dir.glob("frame_*.jpg"))


def score_reel(canonical_photos: List[Path], generated_video: Path) -> Optional[float]:
    """Best (highest) perceptual similarity between ANY canonical reference photo
    and ANY sampled frame of the generated clip, in [0, 1]. None if it can't be
    measured (missing ffmpeg / unreadable assets / no photos) — the pipeline
    records that as unverified rather than a pass."""
    bases = [h for h in (_image_hash(p) for p in canonical_photos) if h is not None]
    if not bases:
        return None

    with tempfile.TemporaryDirectory(prefix="reel_drift_") as tmp:
        frames = extract_frames(generated_video, config.DRIFT_SAMPLE_FRAMES, Path(tmp))
        if not frames:
            return None
        nbits = _HASH_SIZE * _HASH_SIZE
        best = 0.0
        for frame in frames:
            fh = _image_hash(frame)
            if fh is None:
                continue
            for base in bases:
                best = max(best, _similarity(base, fh, nbits))
    return round(best, 4)


def passes(score: Optional[float]) -> bool:
    """A None score (unverified) is NOT a pass — never auto-publish unchecked."""
    return score is not None and score >= config.DRIFT_THRESHOLD
