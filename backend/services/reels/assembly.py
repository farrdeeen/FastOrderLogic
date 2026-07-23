"""
services/reels/assembly.py
──────────────────────────
ffmpeg glue (Sections 4 + 5). Two jobs:

  1. mux_segment  — combine a generated (audio-off) segment clip with its Hindi
                    TTS track into one segment mp4. Kept separate from generation
                    so language quality stays fully under our control.
  2. assemble_reel — concat  intro.mp4 + [muxed segments…] + outro.mp4  into the
                    final reel. The intro/outro are FIXED, pre-rendered files read
                    straight off disk — they never pass through the generation or
                    TTS billing path (acceptance criterion #3).

ffmpeg is a system binary that may be absent on a given host. Every call here is
guarded: a missing/failing ffmpeg raises AssemblyError, which the pipeline records
as a failed assembly rather than letting it crash the worker or the app.
"""

import logging
import subprocess
import tempfile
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


def _target_scale() -> str:
    """Pad/scale filter forcing every clip to the same 720p geometry so concat
    doesn't choke on mismatched dimensions between segments and intro/outro."""
    w, h = config.VIDEO_WIDTH, config.VIDEO_HEIGHT
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )


def mux_segment(video_path: Path, audio_path: Optional[Path], out_path: Path) -> Path:
    """Mux the Hindi VO onto a segment clip. Video is re-encoded to canonical
    720p; audio is AAC. If there is no audio track, the video is normalised alone
    (so the concat step still gets uniform streams)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    args = [config.FFMPEG_BIN, "-y", "-i", str(video_path)]
    if audio_path and Path(audio_path).exists():
        args += ["-i", str(audio_path)]
    args += [
        "-vf", _target_scale(),
        "-r", str(config.VIDEO_FPS),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
    ]
    if audio_path and Path(audio_path).exists():
        args += [
            "-c:a", "aac", "-b:a", "128k",
            "-map", "0:v:0", "-map", "1:a:0",
            "-shortest",
        ]
    else:
        args += ["-an"]
    args.append(str(out_path))
    _run(args)
    if not out_path.exists():
        raise AssemblyError("mux produced no output")
    return out_path


def _normalise_for_concat(src: Path, out_path: Path) -> Path:
    """Re-encode any clip (segment / intro / outro) to identical codec + geometry
    so the concat demuxer can stitch them without re-muxing surprises."""
    args = [
        config.FFMPEG_BIN, "-y", "-i", str(src),
        "-vf", _target_scale(),
        "-r", str(config.VIDEO_FPS),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
        # Guarantee an audio track even for silent intros so -map lines up.
        "-af", "apad", "-shortest",
        str(out_path),
    ]
    _run(args)
    return out_path


def assemble_reel(
    segment_paths: List[Path],
    out_path: Path,
    intro_path: Optional[Path] = None,
    outro_path: Optional[Path] = None,
) -> Path:
    """Concat  [intro] + segments + [outro]  into the final reel.

    intro/outro are optional: a missing fixed asset is simply skipped (the reel
    still assembles from the generated middle). They are read as plain files —
    NO generation/TTS billing touches them.
    """
    if not segment_paths:
        raise AssemblyError("no segments to assemble")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    ordered: List[Path] = []
    if intro_path and Path(intro_path).exists():
        ordered.append(Path(intro_path))
    ordered.extend(Path(p) for p in segment_paths)
    if outro_path and Path(outro_path).exists():
        ordered.append(Path(outro_path))

    with tempfile.TemporaryDirectory(prefix="reel_concat_") as tmp:
        tmp_dir = Path(tmp)
        normalised: List[Path] = []
        for idx, clip in enumerate(ordered):
            norm = tmp_dir / f"part_{idx:03d}.mp4"
            _normalise_for_concat(clip, norm)
            normalised.append(norm)

        list_file = tmp_dir / "concat.txt"
        list_file.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in normalised),
            encoding="utf-8",
        )
        # Streams are already uniform, so a stream copy is safe and fast.
        _run([
            config.FFMPEG_BIN, "-y", "-f", "concat", "-safe", "0",
            "-i", str(list_file), "-c", "copy", str(out_path),
        ])

    if not out_path.exists():
        raise AssemblyError("concat produced no output")
    return out_path
