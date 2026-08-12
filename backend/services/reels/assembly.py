"""
services/reels/assembly.py
──────────────────────────
ffmpeg glue. One job now: re-encode the single clip Seedance returns to a
canonical H.264/yuv420p file at the reel's selected quality, so text-overlay
compositing (compositing.py) always has a consistent, predictable input. There
is no concat step and no separate mux step — Seedance's own output already
carries the full 30s of video AND its narration audio in one file; this module
only normalises geometry/codec, it never combines multiple clips.

ffmpeg is a system binary that may be absent on a given host. Every call here is
guarded: a missing/failing ffmpeg raises AssemblyError, which the pipeline records
as a failed reel rather than letting it crash the worker or the app.
"""

import logging
import subprocess
from pathlib import Path
from typing import List

from . import config

logger = logging.getLogger(__name__)


class AssemblyError(RuntimeError):
    pass


def _run(args: List[str], timeout: int = 300) -> None:
    try:
        proc = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise AssemblyError(f"ffmpeg binary not found: {exc}") from exc
    except subprocess.SubprocessError as exc:
        raise AssemblyError(f"ffmpeg failed: {exc}") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or b"").decode("utf-8", "ignore")[-400:]
        raise AssemblyError(f"ffmpeg exit {proc.returncode}: {tail}")


def normalise_video(src: Path, out_path: Path, width: int, height: int) -> Path:
    """Re-encode the downloaded Seedance clip to canonical geometry/codec.

    Audio (Seedance's own narration, when `generate_audio` was on) passes
    through re-encoded as AAC; a source with no audio stream simply produces a
    video-only output — `-c:a aac` is never forced onto a stream that isn't
    there.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    scale = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )
    args = [
        config.FFMPEG_BIN, "-y", "-i", str(src),
        "-vf", scale,
        "-r", str(config.VIDEO_FPS),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
        # Seedance returns 32 kHz audio. Left at 32 kHz it stutters on phone
        # players and is resampled again (badly) by Instagram/YouTube on upload,
        # which is the "jittering" heard on the 2026-08-13 clips. 48 kHz is the
        # rate every platform expects; async=1 stretches rather than drops
        # samples so the voice cannot drift out of sync with the picture.
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-af", "aresample=async=1:first_pts=0",
        "-movflags", "+faststart",
        str(out_path),
    ]
    _run(args)
    if not out_path.exists():
        raise AssemblyError("normalise produced no output")
    return out_path
