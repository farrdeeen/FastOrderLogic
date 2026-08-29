"""
services/calling/speech.py
──────────────────────────
Speech in and speech out, ON THE SERVER.

WHY THIS HAD TO EXIST
    Until now the AI could only hear a caller through the browser's Web Speech
    API, which meant it could never hear a REAL caller at all — a call arriving
    over Asterisk is audio on the server with no browser anywhere in the path.
    It also meant test mode and live mode were two different pipelines, so
    testing proved less than it looked like it did.

WHY VOSK AND PIPER RATHER THAN AN API
    A hosted STT+TTS pair is ₹1.5–4 per minute, which is more than the entire
    per-minute budget. These two run on the CPU this VM already has and cost
    nothing per call, which keeps a call at roughly ₹0.37/min — all of it LLM.
      • Vosk streams. It emits partial results while the caller is still talking,
        which is what makes barge-in possible at all.
      • Piper is a neural voice, not a formant synthesiser. It is the difference
        between "a person" and the screen-reader voice.

DEGRADES, NEVER CRASHES
    Missing model, missing package, corrupt download — every entry point returns
    None and logs once. A call then still connects, still rings staff, still
    records; it just cannot be answered by the AI. Losing the robot is survivable;
    dropping the customer is not.

AUDIO FORMAT
    Asterisk hands us 8 kHz 16-bit signed linear mono, and wants the same back.
    Piper speaks at its model's rate (usually 22.05 kHz), so output is resampled
    with audioop from the standard library — no scipy, no numpy.
"""

from __future__ import annotations

import audioop
import json
import logging
import os
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

SAMPLE_RATE = 8000          # what Asterisk speaks
FRAME_BYTES = 320           # 20 ms of 8 kHz 16-bit mono

# OUTSIDE the repo, deliberately. The deploy runs `git clean -fd`, which deletes
# every untracked file under /var/www/FastOrderLogic — so models kept in the
# checkout are wiped by the next push, and the AI goes deaf with no code change to
# blame. 118 MB of binaries do not belong in git either.
def _default_model_root() -> Path:
    """Where the models live — OUTSIDE the repo, deliberately.

    The deploy runs `git clean -fd`, which deletes every untracked file under
    /var/www/FastOrderLogic. Models kept in the checkout are wiped by the next
    push and the AI goes deaf with no code change to blame — which is exactly how
    this failed the first time. 118 MB of binaries do not belong in git either.

    /var/lib needs root to create and the service account's sudo is
    systemctl-only, so the home directory is the fallback that always works.
    Whichever exists wins; CALLING_SPEECH_MODELS overrides both."""
    for candidate in (Path("/var/lib/fol-speech"), Path.home() / "fol-speech"):
        if candidate.is_dir():
            return candidate
    return Path.home() / "fol-speech"


MODEL_ROOT = Path(os.getenv("CALLING_SPEECH_MODELS") or "") if os.getenv("CALLING_SPEECH_MODELS") else _default_model_root()
VOSK_MODEL = os.getenv("CALLING_VOSK_MODEL", "vosk-model-small-en-in-0.4")

#: Whisper does the actual transcription. Vosk's en-in model cannot produce a word
#: of Hindi — it is an ENGLISH model, so "मंत्रा" came back as "mantra ellen" and
#: every other Indian language was hopeless. Whisper is multilingual (Hindi,
#: Tamil, Telugu, Bengali, Marathi, Gujarati, Kannada, Malayalam, Punjabi, Urdu)
#: and, unlike Vosk, handles the code-mixing real customers actually speak.
#: Vosk stays, but only as the endpointer: it streams, so it knows when the caller
#: STOPPED, which is the one thing Whisper cannot tell us.
WHISPER_MODEL = os.getenv("CALLING_WHISPER_MODEL", "small")
WHISPER_DEVICE = os.getenv("CALLING_WHISPER_DEVICE", "cpu")

#: Voice per language. A US English voice reading romanised Hindi is what turned
#: "hoon" into "houn" — the letters are English, the word is not.
PIPER_VOICES = {
    "en": os.getenv("CALLING_PIPER_VOICE", "en_US-lessac-medium.onnx"),
    "hi": os.getenv("CALLING_PIPER_VOICE_HI", "hi_IN-priyamvada-medium.onnx"),
}
PIPER_VOICE = PIPER_VOICES["en"]

_lock = threading.Lock()
_vosk_model = None
_piper_voices: dict = {}
_whisper = None
_vosk_failed = False
_whisper_failed = False
_piper_failed: set = set()


# ── Speech to text ────────────────────────────────────────────────────────────

def _load_vosk():
    global _vosk_model, _vosk_failed
    if _vosk_model is not None or _vosk_failed:
        return _vosk_model
    with _lock:
        if _vosk_model is not None or _vosk_failed:
            return _vosk_model
        try:
            from vosk import Model, SetLogLevel

            SetLogLevel(-1)                     # its default chatter is per-frame
            path = MODEL_ROOT / VOSK_MODEL
            if not path.exists():
                raise FileNotFoundError(f"{path} — download a Vosk model there")
            _vosk_model = Model(str(path))
            logger.info("calling.speech: Vosk loaded from %s", path)
        except Exception as exc:
            _vosk_failed = True
            logger.warning("calling.speech: no speech-to-text (%s)", exc)
    return _vosk_model


def _load_whisper():
    global _whisper, _whisper_failed
    if _whisper is not None or _whisper_failed:
        return _whisper
    with _lock:
        if _whisper is not None or _whisper_failed:
            return _whisper
        try:
            from faster_whisper import WhisperModel

            _whisper = WhisperModel(
                WHISPER_MODEL, device=WHISPER_DEVICE, compute_type="int8",
                download_root=str(MODEL_ROOT / "whisper"),
            )
            logger.info("calling.speech: Whisper '%s' loaded", WHISPER_MODEL)
        except Exception as exc:
            _whisper_failed = True
            logger.warning("calling.speech: Whisper unavailable (%s) — falling back to Vosk", exc)
    return _whisper


#: Phrases Whisper emits from silence rather than speech — subtitle boilerplate
#: baked in by its training data.
_HALLUCINATIONS = {
    "Thank you.", "Thanks for watching!", "Thank you for watching!", "you",
    "Bye.", "Okay.", "Subtitles by the Amara.org community", ".", "!", "?",
    "Thank you for watching.", "Please subscribe.", "MBC 뉴스 이덕영입니다.",
}


def transcribe(pcm: bytes) -> tuple[str, str]:
    """One finished utterance → (text, language code).

    Whisper detects the language itself, which is what makes a caller who switches
    to Marathi mid-call work without anyone configuring anything."""
    model = _load_whisper()
    if not model or not pcm:
        return "", ""
    # Under half a second is a door closing, not a customer.
    if len(pcm) < SAMPLE_RATE * 2 * 0.5:
        return "", ""
    try:
        import numpy as np

        # WHISPER EXPECTS 16 kHz. Asterisk speaks 8 kHz, and handing those samples
        # over unchanged makes every word play at half rate to the model — Hindi
        # came back as French, and "Mantra" as "Munch of". Resampling first is the
        # whole difference between multilingual transcription and noise.
        pcm16k, _ = audioop.ratecv(pcm, 2, 1, SAMPLE_RATE, 16000, None)
        audio = np.frombuffer(pcm16k, dtype=np.int16).astype(np.float32) / 32768.0
        segments, info = model.transcribe(
            audio,
            beam_size=1,
            temperature=0,
            # WHISPER HALLUCINATES ON SILENCE, confidently and in any language. A
            # caller pausing produced "아까봐 내가 내가 내가", and once it invented
            # the word "English" the agent obligingly switched language. Every
            # setting below exists to make it say nothing instead of something.
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 400, "speech_pad_ms": 200},
            no_speech_threshold=0.6,
            log_prob_threshold=-0.8,
            compression_ratio_threshold=2.2,
            # Without this it conditions on its own previous output and can loop,
            # repeating a phrase it never heard.
            condition_on_previous_text=False,
        )
        kept = []
        for seg in segments:
            if getattr(seg, "no_speech_prob", 0) > 0.6:
                continue
            if getattr(seg, "avg_logprob", 0) < -0.8:
                continue
            body = seg.text.strip()
            if body and body not in _HALLUCINATIONS:
                kept.append(body)
        text = " ".join(kept).strip()
        # A single stray word out of near-silence is noise far more often than it
        # is a customer, and each one costs an LLM turn and a spoken reply.
        if len(text) < 2:
            return "", ""
        return text, (info.language or "")
    except Exception as exc:
        logger.warning("calling.speech: transcription failed: %s", exc)
        return "", ""


class Transcriber:
    """One streaming recogniser per call.

    `accept()` returns a FINAL utterance the moment the caller stops talking, and
    None the rest of the time. `partial` is whatever they are mid-way through
    saying — that is the barge-in signal, and it is why this has to stream rather
    than transcribe a finished recording."""

    def __init__(self, rate: int = SAMPLE_RATE):
        self.ok = False
        self.partial = ""
        self.language = ""
        self._buffer = bytearray()
        model = _load_vosk()
        if not model:
            return
        try:
            from vosk import KaldiRecognizer

            self._rec = KaldiRecognizer(model, rate)
            self._rec.SetWords(False)
            self.ok = True
        except Exception as exc:
            logger.warning("calling.speech: recogniser failed to start: %s", exc)

    def accept(self, pcm: bytes) -> Optional[str]:
        if not self.ok:
            return None
        self._buffer += pcm
        try:
            if self._rec.AcceptWaveform(pcm):
                vosk_text = (json.loads(self._rec.Result()).get("text") or "").strip()
                self.partial = ""
                # Vosk said the caller stopped. Whisper says what they actually
                # said, in whatever language they said it in.
                utterance = bytes(self._buffer)
                self._buffer.clear()
                text, lang = transcribe(utterance)
                if text:
                    self.language = lang
                    return text
                return vosk_text or None
            self.partial = (json.loads(self._rec.PartialResult()).get("partial") or "").strip()
            # A caller who never pauses would buffer for ever.
            if len(self._buffer) > SAMPLE_RATE * 2 * 30:
                del self._buffer[:SAMPLE_RATE * 2 * 10]
        except Exception as exc:
            logger.debug("calling.speech: accept failed: %s", exc)
        return None

    def flush(self) -> Optional[str]:
        """Whatever is still buffered when the caller hangs up mid-sentence."""
        if not self.ok:
            return None
        try:
            return (json.loads(self._rec.FinalResult()).get("text") or "").strip() or None
        except Exception:
            return None


# ── Text to speech ────────────────────────────────────────────────────────────

def _load_piper(language: str = "en"):
    """The voice for this language, falling back to English."""
    code = (language or "en").split("-")[0].lower()
    name = PIPER_VOICES.get(code) or PIPER_VOICES["en"]
    if name in _piper_voices:
        return _piper_voices[name]
    if name in _piper_failed:
        return _piper_voices.get(PIPER_VOICES["en"])
    with _lock:
        try:
            from piper.voice import PiperVoice

            path = MODEL_ROOT / name
            if not path.exists():
                raise FileNotFoundError(f"{path} — download a Piper voice there")
            _piper_voices[name] = PiperVoice.load(str(path))
            logger.info("calling.speech: Piper voice %s loaded", name)
        except Exception as exc:
            _piper_failed.add(name)
            logger.warning("calling.speech: voice %s unavailable (%s)", name, exc)
            if name != PIPER_VOICES["en"]:
                return _load_piper("en")
    return _piper_voices.get(name)


def synthesize(text: str, language: str = "en") -> bytes:
    """`text` → 8 kHz signed-linear PCM, ready to hand straight to Asterisk.

    Returns b"" rather than raising: a call with no AI voice is recoverable (the
    staff ring still works), a crashed audio thread is not."""
    body = (text or "").strip()
    if not body:
        return b""
    voice = _load_piper(language)
    if not voice:
        return b""
    try:
        chunks = []
        for chunk in voice.synthesize_stream_raw(body):
            chunks.append(chunk)
        raw = b"".join(chunks)
        if not raw:
            return b""
        source_rate = getattr(voice.config, "sample_rate", 22050)
        if source_rate != SAMPLE_RATE:
            raw, _ = audioop.ratecv(raw, 2, 1, source_rate, SAMPLE_RATE, None)
        return raw
    except Exception as exc:
        logger.warning("calling.speech: synthesis failed: %s", exc)
        return b""


def status() -> dict:
    """What the Integrations screen shows, so a missing model is visible before a
    customer is the one who discovers it."""
    return {
        "stt": {
            "engine": "vosk",
            "model": VOSK_MODEL,
            "ready": bool(_load_vosk()),
            "path": str(MODEL_ROOT / VOSK_MODEL),
        },
        "tts": {
            "engine": "piper",
            "voices": {k: bool(_load_piper(k)) for k in PIPER_VOICES},
            "ready": bool(_load_piper("en")),
        },
        "whisper": {
            "engine": "faster-whisper",
            "model": WHISPER_MODEL,
            "ready": bool(_load_whisper()),
        },
    }
