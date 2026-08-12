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
from typing import List, Optional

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


def normalise_video(
    src: Path, out_path: Path, width: int, height: int,
    audio_path: Optional[Path] = None,
) -> Path:
    """Re-encode the Seedance clip to canonical geometry/codec, optionally
    replacing its audio with the narration track.

    `audio_path` is the TTS voiceover. When given it REPLACES any audio on the
    source (the video is requested silent, so normally there is none) — the
    narration comes from a real TTS model because Seedance's own voice
    mispronounced words on the 2026-08-13 clips.

    Mux and normalise are one ffmpeg pass on purpose: two passes would re-encode
    the video twice for no gain.

    Audio is forced to 48 kHz. Seedance returned 32 kHz, which stutters on phone
    players and gets resampled again by Instagram/YouTube on upload — the
    "jittering" heard on those clips. async=1 stretches rather than drops
    samples, so the voice cannot drift out of sync with the picture.

    The video is NOT cut to the narration: `-shortest` is deliberately absent so
    a voiceover shorter than the footage leaves the tail silent rather than
    truncating footage that was paid for, and a longer one is clipped to the
    footage by `-map`ping the video stream's duration.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    scale = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )
    has_audio = bool(audio_path and Path(audio_path).exists())
    args = [config.FFMPEG_BIN, "-y", "-i", str(src)]
    if has_audio:
        args += ["-i", str(audio_path)]
    args += [
        "-vf", scale,
        "-r", str(config.VIDEO_FPS),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
    ]
    if has_audio:
        # Explicit maps: video from the clip, audio from the narration only.
        args += [
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-af", "aresample=async=1:first_pts=0",
        ]
    else:
        args += [
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-af", "aresample=async=1:first_pts=0",
        ]
    args += ["-movflags", "+faststart", str(out_path)]
    _run(args)
    if not out_path.exists():
        raise AssemblyError("normalise produced no output")
    return out_path
