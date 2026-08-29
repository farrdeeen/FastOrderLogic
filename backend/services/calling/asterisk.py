"""
services/calling/asterisk.py
────────────────────────────
The Asterisk provider: real GSM calls in, staff softphones out.

HUMAN-FIRST BY DESIGN. A live call goes straight to the staff ring — the AI is
not in the audio path at all unless `answer_mode` is switched to "ai_first" in
Calling → Agents. That is deliberate: telephony and the voice agent are separate
problems, and this half needs no speech engine, no per-minute AI cost and no new
vendor. Get calls flowing, then decide about the AI.

WHY STAFF USE A SOFTPHONE AND NOT THE BROWSER. Answering real call audio in a
browser needs a full WebRTC leg — WSS, DTLS-SRTP, ICE, a SIP.js client and an
Asterisk built for it. A softphone (Linphone, Zoiper — both free, both on every
platform) registers to Asterisk in two minutes and works on day one. The web app
stays what it already is: the screen showing who is calling, their orders, the
transcript and the controls. Audio on the phone, context on the screen.

WHAT THIS FILE DOES NOT TOUCH. The state machine, first-answer-wins, presence,
recording metadata, history, latency and the order service are all unchanged —
they never knew where a call came from. This is the CallProvider seam being used
for the thing it was built for.
"""

from __future__ import annotations

import asyncio
import os
import base64
import json
import logging
from typing import Optional
from urllib.parse import quote

import httpx

from . import store
from .provider import CallProvider

logger = logging.getLogger(__name__)

APP_NAME = "fol-calling"

#: Identifies this gunicorn worker when claiming the ARI lease.
_WORKER_ID = f"{os.getpid()}"


def _config() -> Optional[dict]:
    """The enabled Asterisk integration, with its decrypted secrets, or None."""
    for row in store.list_integrations("asterisk"):
        if not row.get("enabled"):
            continue
        secret = store.integration_secret(row["id"])
        cfg = dict(row.get("config") or {})
        cfg["id"] = row["id"]
        cfg["ari_password"] = secret.get("ari_password", "")
        return cfg
    return None


class AsteriskARI:
    """Minimal ARI client — REST for control, one websocket for events.

    No ari-py dependency: the four calls we make are plain HTTP, and the event
    stream is a websocket httpx cannot do, so it uses the `websockets` package
    that uvicorn already pulls in."""

    def __init__(self, cfg: dict):
        self.host = cfg["host"]
        self.port = int(cfg.get("ari_port") or 8088)
        self.user = cfg["ari_username"]
        self.password = cfg["ari_password"]
        self.base = f"http://{self.host}:{self.port}/ari"
        self._auth = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()

    def _headers(self) -> dict:
        return {"Authorization": f"Basic {self._auth}"}

    async def request(self, method: str, path: str, **kw) -> Optional[dict]:
        async with httpx.AsyncClient(timeout=12) as client:
            resp = await client.request(method, f"{self.base}{path}", headers=self._headers(), **kw)
        if resp.status_code >= 400:
            logger.warning("ari %s %s -> %s %s", method, path, resp.status_code, resp.text[:200])
            return None
        try:
            return resp.json()
        except Exception:
            return {}

    async def info(self) -> Optional[dict]:
        return await self.request("GET", "/asterisk/info")

    async def answer(self, channel_id: str) -> None:
        await self.request("POST", f"/channels/{quote(channel_id)}/answer")

    async def hangup(self, channel_id: str) -> None:
        await self.request("DELETE", f"/channels/{quote(channel_id)}")

    async def play_ringing(self, channel_id: str) -> None:
        await self.request("POST", f"/channels/{quote(channel_id)}/ring")

    async def create_bridge(self) -> Optional[str]:
        bridge = await self.request("POST", "/bridges", params={"type": "mixing"})
        return (bridge or {}).get("id")

    async def add_to_bridge(self, bridge_id: str, *channels: str) -> bool:
        """Add channels one at a time, and say so when one does not land.

        A single call with repeated `channel` parameters put only the LAST channel
        in the bridge: the staff member's listen leg was dropped and the snoop sat
        in a bridge on its own, which sounds exactly like silence. One request per
        channel is unambiguous, and the result is checked instead of assumed."""
        ok = True
        for channel in channels:
            result = await self.request(
                "POST", f"/bridges/{quote(bridge_id)}/addChannel",
                params={"channel": channel},
            )
            if result is None:
                logger.warning("calling: could not add %s to bridge %s", channel, bridge_id)
                ok = False
        return ok

    async def dial_monitor(self, extension: str, call_id: str, whisper: bool) -> Optional[str]:
        """Ring a staff member's browser so they can LISTEN to a call in progress."""
        chan = await self.request(
            "POST", "/channels",
            params={
                "endpoint": f"PJSIP/{extension}",
                "app": APP_NAME,
                "appArgs": f"monitor,{call_id},{'whisper' if whisper else 'listen'}",
                "callerId": "Monitor",
                "timeout": 30,
            },
        )
        return (chan or {}).get("id")

    async def dial_staff(self, extension: str, call_id: str) -> Optional[str]:
        """Ring one staff softphone. Returns the new channel id."""
        chan = await self.request(
            "POST", "/channels",
            params={
                "endpoint": f"PJSIP/{extension}",
                "app": APP_NAME,
                "appArgs": f"staff,{call_id}",
                "callerId": "FOL Calling",
                "timeout": 30,
            },
        )
        return (chan or {}).get("id")

    async def external_media(self, token: str, host: str) -> Optional[str]:
        """An AudioSocket leg for this call, controlled from ARI.

        `encapsulation=audiosocket` means Asterisk opens a plain TCP connection to
        us and streams 8 kHz PCM both ways — no RTP to parse. The token is how the
        connection identifies which call it belongs to."""
        chan = await self.request(
            "POST", "/channels/externalMedia",
            params={
                "app": APP_NAME,
                "external_host": host,
                "format": "slin",
                "encapsulation": "audiosocket",
                "transport": "tcp",
                "data": token,
            },
        )
        return (chan or {}).get("id")

    async def snoop(self, channel_id: str, *, whisper: bool, call_id: str) -> Optional[str]:
        """A listen-only (or whisper) tap on a live channel.

        `spy=both` hears BOTH legs — the caller and whatever is talking to them,
        AI or human. `whisper=both` additionally lets the listener be heard, which
        is how a supervisor cuts into a call without taking it over. Asterisk does
        this natively; there is no audio forking to write."""
        chan = await self.request(
            "POST", f"/channels/{quote(channel_id)}/snoop",
            params={
                "spy": "both",
                "whisper": "both" if whisper else "none",
                "app": APP_NAME,
                "appArgs": f"snoop,{call_id}",
            },
        )
        return (chan or {}).get("id")

    async def originate_inbound(self, caller_number: str, *, mode: str = "live") -> Optional[dict]:
        """Make Asterisk place a call to itself that looks like a real inbound one.

        The Local channel's two halves do different jobs: `;2` runs the dialplan at
        9<number>@from-internal, which sets the caller ID and drops into from-sim
        exactly as a trunk call does; `;1` runs Playback, so the "caller" has a
        voice and the staff member who answers actually hears something. Without
        that second half it is a silent call and proves nothing about audio."""
        return await self.request(
            "POST", "/channels",
            params={
                "endpoint": f"Local/9{caller_number}@from-internal",
                "app": APP_NAME,
                "appArgs": "simulated",
                "callerId": caller_number,
                "timeout": 40,
                # Double underscore so the variable survives onto the Local
                # channel's other half, which is the leg that reaches Stasis.
                "variables": json.dumps({"variables": {"__FOL_MODE": mode}}),
            },
        )

    async def record(self, bridge_id: str, name: str) -> Optional[dict]:
        """Record BOTH legs server-side — which is also the fix for Phase 1's
        microphone-only recording.

        Asterisk writes into /var/spool/asterisk/recording, which does not exist
        on a fresh install; the failure surfaced only as "Unrecognized recording
        error: No such file or directory" buried in Asterisk's own log, with the
        call otherwise looking fine. The result is returned so the caller can log
        the failure against the call instead."""
        return await self.request(
            "POST", f"/bridges/{quote(bridge_id)}/record",
            params={"name": name, "format": "wav", "ifExists": "overwrite",
                    "beep": "false", "terminateOn": "none"},
        )


class AsteriskCallProvider(CallProvider):
    name = "asterisk"
    mode = "live"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.ari = AsteriskARI(cfg)

    def start_inbound_call(self, *, caller_number: str = "", channel_id: str = "", **_) -> dict:
        return store.create_call(
            caller_number=caller_number or "unknown",
            provider=self.name,
            mode=self.mode,
            external_call_id=channel_id,
        )

    def hangup(self, call_id: str, reason: str = "") -> None:
        call = store.get_call(call_id) or {}
        channel = call.get("external_call_id")
        if not channel:
            return
        try:
            asyncio.get_running_loop().create_task(self.ari.hangup(channel))
        except RuntimeError:
            asyncio.run(self.ari.hangup(channel))

    def capabilities(self) -> dict:
        return {
            "provider": self.name,
            "mode": self.mode,
            "server_audio": True,
            "recording": "server",
            "real_signal": True,
        }


# ── Event loop ────────────────────────────────────────────────────────────────

#: Channel technologies that are MEDIA LEGS of a call, never a call themselves.
#: Asterisk puts these into Stasis too, and they must be ignored — see
#: is_media_leg() for what happens when they are not.
_MEDIA_TECHS = ("AudioSocket/", "UnicastRTP/", "Snoop/", "Recorder/", "Announcer/")


def is_media_leg(name: str) -> bool:
    """True for a channel that exists to carry audio for an existing call.

    This guard is load-bearing. An externalMedia channel enters Stasis exactly
    like an inbound call does, and without this it was treated as one: a new call
    row, answered, given a bridge, and handed its OWN externalMedia leg — which
    entered Stasis and did it again. 223 channels in a few minutes on production.

    Only real telephony channels can start a call, so the test is what a channel
    IS rather than what its arguments happen to say."""
    return str(name or "").startswith(_MEDIA_TECHS)


async def _on_stasis_start(ari: AsteriskARI, provider: AsteriskCallProvider, event: dict) -> None:
    channel = event.get("channel") or {}
    args = event.get("args") or []

    if is_media_leg(channel.get("name")):
        return

    # The caller side of a simulated inbound call. Give it something to say, or
    # whoever answers hears silence and cannot tell a broken audio path from a
    # quiet one.
    if args and args[0] == "simulated":
        await ari.answer(channel["id"])
        await ari.request("POST", f"/channels/{quote(channel['id'])}/play",
                          params={"media": "sound:demo-congrats"})
        return

    # The snoop tap itself. It is bridged by the monitor branch below; arriving
    # here it must simply be left alone.
    if args and args[0] == "snoop":
        return

    # A monitor leg: the staff member's own channel, to be bridged with a snoop
    # of the live call rather than with the call itself.
    if args and args[0] == "monitor":
        call_id = args[1] if len(args) > 1 else ""
        whisper = len(args) > 2 and args[2] == "whisper"
        call = store.get_call(call_id) or {}
        target = call.get("external_call_id")
        if not target:
            await ari.hangup(channel["id"])
            return
        await ari.answer(channel["id"])
        snoop_id = await ari.snoop(target, whisper=whisper, call_id=call_id)
        bridge_id = await ari.create_bridge()
        if not (snoop_id and bridge_id):
            store.add_event(call_id, "call.error", body="could not create the listen tap")
            await ari.hangup(channel["id"])
            return
        joined = await ari.add_to_bridge(bridge_id, channel["id"], snoop_id)
        store.add_event(
            call_id, "call.monitor_connected" if joined else "call.error",
            body="" if joined else "listen leg did not join the bridge",
            meta={"mode": "whisper" if whisper else "listen", "bridge": bridge_id},
        )
        return

    # A staff leg re-entering Stasis after being dialled — bridge it, don't treat
    # it as a new inbound call.
    if args and args[0] == "staff":
        call_id = args[1] if len(args) > 1 else ""
        bridge_id = ((store.get_call(call_id) or {}).get("bridge_id"))
        if bridge_id:
            await ari.answer(channel["id"])
            await ari.add_to_bridge(bridge_id, channel["id"])
            store.add_event(call_id, "call.media_connected", meta={"leg": "staff"})
        return

    caller = (channel.get("caller") or {}).get("number") or ""
    call = provider.start_inbound_call(caller_number=caller, channel_id=channel["id"])
    call_id = call["id"]
    logger.info("calling: inbound %s from %s (channel %s)", call_id, caller, channel["id"])

    # Identify the caller before anyone picks up, so the screen is already right.
    from database import SessionLocal
    from .adapters import CustomerAdapter

    db = SessionLocal()
    try:
        found = CustomerAdapter.find_by_phone(db, caller)
    finally:
        db.close()
    if found.get("found"):
        store.update_call(call_id, customer_id=found.get("customer_id"),
                          customer_name=found.get("name"))

    await ari.answer(channel["id"])
    bridge_id = await ari.create_bridge()
    if bridge_id:
        store.update_call(call_id, bridge_id=bridge_id)
        await ari.add_to_bridge(bridge_id, channel["id"])
        if not await ari.record(bridge_id, f"fol-{call_id}"):
            store.add_event(call_id, "call.error",
                            body="Asterisk could not start recording this call")

    from .agent import config as agent_config

    # A test call always gets the AI — exercising it is the entire point. A live
    # call only does when an operator has switched answer_mode over.
    is_test = (channel.get("channelvars") or {}).get("FOL_MODE") == "test"
    if is_test:
        store.update_call(call_id, mode="test")
    if is_test or agent_config().get("answer_mode") == "ai_first":
        store.transition(call_id, store.AI_ANSWERING, frm=[store.INCOMING])
        store.transition(call_id, store.AI_ACTIVE, frm=[store.AI_ANSWERING])
        store.add_event(call_id, "call.ai_answered")

        # Hand the audio to the bridge. Without a speech engine this is where a
        # call would go silent, so the failure is recorded rather than inferred.
        from . import audio

        token = audio.register(call_id)
        host = os.getenv("CALLING_AUDIOSOCKET_HOST", "192.168.1.60:9092")
        media = await ari.external_media(token, host)
        if media and bridge_id:
            await ari.add_to_bridge(bridge_id, media)
        else:
            store.add_event(call_id, "call.error", body="could not attach the AI audio leg")
        return

    # HUMAN FIRST — ring every available staff device and dial its softphone.
    store.transition(call_id, store.HUMAN_REQUESTED, frm=[store.INCOMING])
    devices = store.available_devices()
    if not devices:
        store.transition(call_id, store.DECLINED, frm=[store.HUMAN_REQUESTED])
        store.update_call(call_id, outcome="no_agent")
        store.add_event(call_id, "call.no_agents_available")
        await ari.hangup(channel["id"])
        return

    store.transition(call_id, store.HUMAN_RINGING, frm=[store.HUMAN_REQUESTED])
    from .push import queue_call_push

    queue_call_push(call_id)
    await ari.play_ringing(channel["id"])
    for device in devices:
        store.add_event(call_id, "call.device_ringing", device_id=device["device_id"],
                        staff_id=device["staff_id"],
                        meta={"staff_name": device.get("staff_name")})
        extension = (device.get("sip_extension") or "").strip()
        if extension:
            await ari.dial_staff(extension, call_id)
        else:
            # Without this the failure is silent and looks like an audio problem:
            # the device rings on screen, no SIP leg is ever dialled, and the call
            # sits in a bridge by itself.
            logger.warning("calling: device %s has no SIP extension — it will ring "
                           "on screen but cannot carry audio", device["device_id"])
            store.add_event(call_id, "call.error", device_id=device["device_id"],
                            body="device has no softphone extension; no audio leg was created")


async def _on_stasis_end(event: dict) -> None:
    chan = event.get("channel") or {}
    channel = chan.get("id")
    if not channel:
        return
    # Name and cause, because "the call dropped" is not a diagnosis. Knowing WHICH
    # leg left and why is the difference between reading one log line and guessing
    # for an hour — the last drop turned out to be ICE dying during ringing, long
    # before anyone pressed answer.
    logger.info(
        "calling: StasisEnd %s (%s) cause=%s/%s",
        chan.get("name"), channel,
        chan.get("cause"), chan.get("cause_txt") or (chan.get("state") or ""),
    )
    for call in store.active_calls():
        if call.get("external_call_id") != channel:
            continue
        final = store.MISSED if call["status"] in (store.INCOMING, store.HUMAN_RINGING) else store.ENDED
        store.transition(call["id"], final)
        store.add_event(call["id"], "call.call_ended", body="caller hung up")
        from .agent import summarise

        try:
            await summarise(call["id"])
        except Exception:
            pass
        break


async def run_event_loop() -> None:
    """Stay connected to ARI, reconnecting for as long as an integration is enabled."""
    import websockets

    while True:
        cfg = _config()
        if not cfg:
            await asyncio.sleep(30)
            continue
        ari = AsteriskARI(cfg)
        provider = AsteriskCallProvider(cfg)
        url = (
            f"ws://{cfg['host']}:{cfg.get('ari_port') or 8088}/ari/events"
            f"?api_key={quote(cfg['ari_username'])}:{quote(cfg['ari_password'])}"
            f"&app={APP_NAME}&subscribeAll=true"
        )
        try:
            async with websockets.connect(url, ping_interval=20) as socket:
                store.integration_status(cfg["id"], "CONNECTED")
                logger.info("calling: ARI connected to %s", cfg["host"])
                async for raw in socket:
                    # Both workers receive every event; only the lease holder acts
                    # on one. Without this each call was built twice.
                    if not await asyncio.to_thread(store.ari_lease, _WORKER_ID):
                        continue
                    try:
                        event = json.loads(raw)
                        kind = event.get("type")
                        if kind == "StasisStart":
                            await _on_stasis_start(ari, provider, event)
                        elif kind == "StasisEnd":
                            await _on_stasis_end(event)
                    except Exception as exc:
                        logger.warning("calling: ARI event error: %s", exc)
        except Exception as exc:
            store.integration_status(cfg["id"], "ERROR", error=str(exc)[:400])
            logger.warning("calling: ARI disconnected (%s) — retrying in 15s", exc)
            await asyncio.sleep(15)


_TASK: Optional[asyncio.Task] = None


def start() -> None:
    """Start the ARI listener. Safe to call with no Asterisk configured — the loop
    just idles until an integration is added through the UI."""
    global _TASK
    if _TASK and not _TASK.done():
        return
    try:
        _TASK = asyncio.get_running_loop().create_task(run_event_loop())
    except RuntimeError:
        logger.warning("calling: no running loop; ARI listener not started")
