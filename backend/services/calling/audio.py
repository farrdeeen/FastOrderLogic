"""
services/calling/audio.py
─────────────────────────
The AudioSocket bridge — where a real caller's voice reaches the AI.

Asterisk opens a TCP connection here per call and streams raw 8 kHz PCM both
ways. That is the whole transport: no RTP stack, no jitter buffer, no SDP. The
protocol is three bytes of header and a payload.

    0x00  hangup          0x01  UUID (16 bytes, identifies the call)
    0x10  audio (SLIN)    0xff  error

WHY THIS REPLACES THE BROWSER PIPELINE RATHER THAN JOINING IT
    Browser speech could only ever work for a simulated call, because a real one
    has no browser in the path. Keeping both would mean test mode exercised a
    pipeline that production never uses — the exact trap the CallProvider seam
    was built to avoid. Now every call, test or live, arrives here.

TURN TAKING
    • Vosk streams, so a partial result appears while the caller is still
      speaking. That is the barge-in trigger: the outbound queue is dropped the
      instant they start talking, and the AI stops mid-word.
    • A final result ends the turn. The agent runs, Piper renders the reply, and
      it is queued as 20 ms frames.
    • Frames are paced by a real clock rather than written as fast as possible.
      Asterisk will accept a burst and then play it at the wrong speed; the
      caller hears a chipmunk. One frame per 20 ms is the whole fix.
"""

from __future__ import annotations

import asyncio
import logging
import struct
import time
import uuid as uuidlib
from typing import Optional

from . import speech, store

logger = logging.getLogger(__name__)

KIND_HANGUP, KIND_UUID, KIND_AUDIO, KIND_ERROR = 0x00, 0x01, 0x10, 0xFF
FRAME_MS = 20

def register(call_id: str) -> str:
    """Mint the token Asterisk will present when it connects back.

    Stored on the call row rather than in memory: with `--workers 2` the
    connection lands on whichever worker the kernel chooses, and a token only the
    other worker knew about would drop the call."""
    token = str(uuidlib.uuid4())
    store.update_call(call_id, audio_token=token)
    return token


class Session:
    """One live call's audio."""

    def __init__(self, call_id: str, writer: asyncio.StreamWriter):
        self.call_id = call_id
        self.writer = writer
        self.transcriber = speech.Transcriber()
        self.outbound: asyncio.Queue = asyncio.Queue()
        self.speaking = False
        self.thinking = False
        self.history: list[dict] = []
        self.closed = False

    # ── outbound ─────────────────────────────────────────────────────────────
    async def say(self, text: str, language: str = "en") -> None:
        pcm = await asyncio.to_thread(speech.synthesize, text, language)
        if not pcm:
            return
        for i in range(0, len(pcm), speech.FRAME_BYTES):
            frame = pcm[i:i + speech.FRAME_BYTES].ljust(speech.FRAME_BYTES, b"\x00")
            await self.outbound.put(frame)

    def interrupt(self) -> None:
        """Barge-in. Drop everything still queued so the AI shuts up now."""
        dropped = 0
        while not self.outbound.empty():
            try:
                self.outbound.get_nowait()
                dropped += 1
            except asyncio.QueueEmpty:
                break
        if dropped:
            store.add_event(self.call_id, "call.barge_in", meta={"frames_dropped": dropped})

    async def pump(self) -> None:
        """Send queued audio at wall-clock speed, 20 ms per frame."""
        try:
            while not self.closed:
                frame = await self.outbound.get()
                self.speaking = True
                self.writer.write(struct.pack(">BH", KIND_AUDIO, len(frame)) + frame)
                await self.writer.drain()
                await asyncio.sleep(FRAME_MS / 1000)
                if self.outbound.empty():
                    self.speaking = False
        except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
            pass
        except Exception as exc:
            logger.debug("calling.audio: pump ended: %s", exc)

    # ── inbound ──────────────────────────────────────────────────────────────
    async def on_audio(self, pcm: bytes) -> None:
        final = await asyncio.to_thread(self.transcriber.accept, pcm)

        # Caller started talking over the AI — stop immediately, before the LLM
        # is involved. Waiting for a server round trip here is what makes an
        # agent feel like it is talking at you rather than with you.
        if self.speaking and self.transcriber.partial:
            self.interrupt()

        if not final or self.thinking:
            return
        await self.turn(final)

    async def turn(self, said: str) -> None:
        self.thinking = True
        try:
            store.add_event(self.call_id, "transcript", speaker="customer", body=said)
            call = store.get_call(self.call_id) or {}
            if call.get("status") != store.AI_ACTIVE:
                return                       # a human has it; record only
            from .agent import respond

            started = time.perf_counter()
            result = await respond(call, said, self.history)
            self.history.append({"role": "user", "content": said})
            reply = (result.get("text") or "").strip()
            if reply:
                self.history.append({"role": "assistant", "content": reply})
                store.add_event(self.call_id, "transcript", speaker="ai", body=reply)
                # Speak it in the language it was written in, or a US English voice
                # reads Devanagari as gibberish.
                await self.say(reply, result.get("language") or self.transcriber.language or "en")
            store.add_event(
                self.call_id, "call.turn", latency_ms=int((time.perf_counter() - started) * 1000),
                meta={"tools": [t["name"] for t in result.get("tools", [])]},
            )
        except Exception as exc:
            logger.warning("calling.audio: turn failed on %s: %s", self.call_id, exc)
        finally:
            self.thinking = False


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    session: Optional[Session] = None
    pump: Optional[asyncio.Task] = None
    peer = writer.get_extra_info("peername")
    try:
        while True:
            header = await reader.readexactly(3)
            kind, length = struct.unpack(">BH", header)
            payload = await reader.readexactly(length) if length else b""

            if kind == KIND_UUID:
                token = str(uuidlib.UUID(bytes=payload))
                call = store.call_by_audio_token(token)
                if not call:
                    logger.warning("calling.audio: unknown token from %s", peer)
                    return
                call_id = call["id"]
                session = Session(call_id, writer)
                pump = asyncio.create_task(session.pump())
                store.add_event(call_id, "call.media_connected", meta={"transport": "audiosocket"})
                if not session.transcriber.ok:
                    store.add_event(call_id, "call.error",
                                    body="speech-to-text unavailable — the AI cannot hear this caller")
                from .agent import config as agent_config

                await session.say(agent_config()["greeting"])

            elif kind == KIND_AUDIO and session:
                await session.on_audio(payload)

            elif kind in (KIND_HANGUP, KIND_ERROR):
                break
    except (asyncio.IncompleteReadError, ConnectionResetError):
        pass
    except Exception as exc:
        logger.warning("calling.audio: session error: %s", exc)
    finally:
        if session:
            session.closed = True
            tail = await asyncio.to_thread(session.transcriber.flush)
            if tail:
                store.add_event(session.call_id, "transcript", speaker="customer", body=tail)
        if pump:
            pump.cancel()
        try:
            writer.close()
        except Exception:
            pass


_server: Optional[asyncio.AbstractServer] = None


async def _serve(port: int) -> None:
    global _server
    # reuse_port so BOTH gunicorn workers can listen — without it the second to
    # start dies with EADDRINUSE and half the workers have no audio bridge at all.
    _server = await asyncio.start_server(_handle, "0.0.0.0", port, reuse_port=True)
    logger.info("calling.audio: AudioSocket listening on 0.0.0.0:%d", port)
    async with _server:
        await _server.serve_forever()


def start(port: int = 9092) -> None:
    """Start the bridge. Harmless with no Asterisk configured — it simply never
    receives a connection."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("calling.audio: no running loop; AudioSocket not started")
        return
    loop.create_task(_serve(port))
