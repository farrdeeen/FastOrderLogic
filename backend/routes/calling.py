"""
routes/calling.py
─────────────────
REST + websocket for the Calling module. The whole HTTP surface of the feature.

AUTH
    Everything a browser calls is behind `require_page("calling")` — the same
    Clerk gate as every other page, so nothing new to configure. The two
    gateway endpoints cannot carry a Clerk JWT (they are called by an Android
    device, not a person), so they authenticate with a shared secret in
    `CALLING_GATEWAY_TOKEN`. That is a bootstrap credential, which the spec
    allows in env; everything an operator configures lives in the database.

WEBSOCKET
    `/calling/ws` carries ONE thing: a version number. It is unauthenticated for
    the same reason /marketing/ws and /chat/ws are — a browser websocket cannot
    send a bearer header — and it is safe for the same reason: a number leaks
    nothing. Clients refetch through the authenticated REST endpoints.

    Apache needs an explicit ProxyPass per websocket path, on the host AND on the
    VM. Until that exists this route 404s and every client silently falls back to
    polling /calling/version, which is correct and about two seconds slower.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import subprocess
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import (
    APIRouter, Depends, File, Form, Header, HTTPException, Query, Request,
    UploadFile, WebSocket, WebSocketDisconnect,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel

from auth.clerk_auth import require_page
from services.calling import agent, provider, store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/calling", tags=["Calling"])

#: Manager-and-above, gated on the page id (services/access_control.py).
require_calling = require_page("calling")

RECORDING_ROOT = Path(
    os.getenv("CALL_RECORDING_ROOT", str(Path(__file__).resolve().parents[1] / "storage" / "calls"))
)
GATEWAY_TOKEN = os.getenv("CALLING_GATEWAY_TOKEN", "")
MAX_RECORDING_BYTES = int(os.getenv("CALL_RECORDING_MAX_BYTES", str(40 * 1024 * 1024)))


# ── Identity ──────────────────────────────────────────────────────────────────

def _staff(user: dict) -> Dict[str, str]:
    return {
        "id": str(user.get("sub") or "unknown"),
        "name": str(
            user.get("full_name") or user.get("name") or user.get("email") or user.get("sub") or ""
        ),
    }


# ── Rate limiting ─────────────────────────────────────────────────────────────
#
# ponytail: per-worker token buckets, not global. With `--workers 2` the real
# ceiling is 2x what is written here, which is fine for a staff-only surface —
# the point is to stop a stuck client hammering the LLM, not to meter a public
# API. Move to a MySQL counter if this ever faces customers.

_BUCKETS: Dict[str, List[float]] = {}


def _rate_limit(key: str, limit: int, window: float = 60.0) -> None:
    now = time.monotonic()
    hits = [t for t in _BUCKETS.get(key, []) if now - t < window]
    if len(hits) >= limit:
        raise HTTPException(status_code=429, detail="Too many requests — slow down.")
    hits.append(now)
    _BUCKETS[key] = hits


# ── Websocket: the version nudge ──────────────────────────────────────────────

WATCH_SECONDS = max(0.5, float(os.getenv("CALLING_WATCH_SECONDS", "1.5") or 1.5))

ws_router = APIRouter(prefix="/calling", tags=["Calling"])


class CallHub:
    def __init__(self) -> None:
        self.clients: Set[WebSocket] = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.last_seen: int = 0

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.loop = asyncio.get_running_loop()
        self.clients.add(websocket)
        await websocket.send_json({"type": "calling_connected", "version": self.last_seen})

    def disconnect(self, websocket: WebSocket) -> None:
        self.clients.discard(websocket)

    async def broadcast(self, payload: dict) -> None:
        dead = []
        for websocket in list(self.clients):
            try:
                await websocket.send_json(payload)
            except Exception:
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(websocket)


hub = CallHub()


@ws_router.websocket("/ws")
async def calling_ws(websocket: WebSocket):
    await hub.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(websocket)
    except Exception:
        hub.disconnect(websocket)


async def _watch_version() -> None:
    """Notice calls handled on OTHER gunicorn workers and ring this worker's clients.

    Only probes while someone is connected, so an idle worker costs nothing."""
    while True:
        try:
            await asyncio.sleep(WATCH_SECONDS)
            if not hub.clients:
                continue
            current = await asyncio.to_thread(store.version)
            if current > hub.last_seen:
                hub.last_seen = current
                await hub.broadcast({"type": "calling_changed", "version": current})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover — the watcher must never die
            logger.warning("calling: version watcher error: %s", exc)


_WATCHER: Optional[asyncio.Task] = None


def start_call_watcher() -> None:
    global _WATCHER
    if _WATCHER and not _WATCHER.done():
        return
    try:
        _WATCHER = asyncio.get_running_loop().create_task(_watch_version())
    except RuntimeError:
        logger.warning("calling: no running loop; version watcher not started")


def _ring(version: Optional[int] = None) -> None:
    """Push the new version to this worker's clients immediately (0 ms).
    Other workers pick it up from the counter within WATCH_SECONDS."""
    value = version if version is not None else store.version()
    if value > hub.last_seen:
        hub.last_seen = value
    if not hub.clients:
        return
    loop = hub.loop
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(
            hub.broadcast({"type": "calling_changed", "version": value}), loop
        )


@router.get("/version")
def get_version(_=Depends(require_calling)):
    """Polling fallback for clients whose websocket cannot connect."""
    return {"version": store.version()}


# ── Payloads ──────────────────────────────────────────────────────────────────

class DevicePayload(BaseModel):
    device_id: str
    device_type: str = "web"
    platform: str = ""
    staff_name: str = ""
    status: str = store.ONLINE
    push_token: str = ""
    sip_extension: str = ""


class TestCallPayload(BaseModel):
    scenario: str = "test_customer"
    caller_number: str = ""


class SayPayload(BaseModel):
    text: str
    speaker: str = "customer"


class DeviceActionPayload(BaseModel):
    device_id: str


class TakeoverPayload(BaseModel):
    device_id: str = ""
    reason: str = ""


class HumanRequestPayload(BaseModel):
    reason: str = ""


class EndPayload(BaseModel):
    reason: str = "hangup"


class AgentPayload(BaseModel):
    name: Optional[str] = None
    voice: Optional[str] = None
    language: Optional[str] = None
    greeting: Optional[str] = None
    instructions: Optional[str] = None
    languages: Optional[List[str]] = None
    answer_mode: Optional[str] = None
    enabled_tools: Optional[List[str]] = None
    escalate_on_request: Optional[bool] = None
    business_hours: Optional[str] = None
    max_tool_rounds: Optional[int] = None


class GatewayPayload(BaseModel):
    id: Optional[str] = None
    name: str
    gateway_id: str
    host: str
    port: int
    api_username: str
    api_password: str = ""
    sip_username: str
    sip_password: str = ""
    sip_server: str
    sip_port: int
    protocol: str = "udp"
    notes: str = ""
    enabled: bool = True


class WebrtcPayload(BaseModel):
    """SIP credentials for the browser softphone, keyed by extension.

    Entered once by an admin, alongside the pjsip.conf endpoints they created.
    Stored inside the Asterisk integration's Fernet blob, so a browser only ever
    receives the one line belonging to the signed-in staff member."""
    wss_url: str
    realm: str = ""
    credentials: Dict[str, str] = {}
    # ICE/TURN servers, e.g.
    #   [{"urls": "turn:turn.example.com:3478", "username": "u", "credential": "p"}]
    # Left empty this falls back to a public STUN, which is enough on the office
    # LAN and NOT enough across the internet — see the runbook's media section.
    # Configurable rather than compiled in, so a TURN provider can be added later
    # without a deploy.
    ice_servers: List[Dict[str, Any]] = []


class AsteriskPayload(BaseModel):
    id: Optional[str] = None
    name: str
    host: str
    ari_port: int = 8088
    ari_username: str
    ari_password: str = ""
    ami_host: str = ""
    ami_port: Optional[int] = None
    ami_username: str = ""
    ami_password: str = ""
    sip_transport: str = "udp"
    sip_domain: str = ""
    rtp_port_range: str = ""
    external_host: str = ""
    internal_network: str = ""
    enabled: bool = True


class ExotelPayload(BaseModel):
    """An Exotel SIP trunk. INBOUND ONLY — there is deliberately no outbound
    field here, so nothing in this module can originate a billable call."""
    id: Optional[str] = None
    name: str
    exophone: str                    # the virtual number customers dial
    sip_domain: str                  # e.g. yourcompany.pstn.exotel.com
    subdomain: str = ""              # Exotel API subdomain (@api.exotel.com)
    account_sid: str = ""
    api_key: str = ""
    api_token: str = ""
    allowed_ips: str = ""            # comma-separated Exotel media IPs for the ACL
    enabled: bool = True


class GatewayRegisterPayload(BaseModel):
    gateway_id: str
    device_name: str = ""
    platform: str = "android"
    app_version: str = ""
    local_ip: str = ""
    capabilities: List[str] = []


class GatewayHeartbeatPayload(BaseModel):
    gateway_id: str
    status: str = "online"
    sim_present: Optional[bool] = None
    operator: str = ""
    network_type: str = ""
    signal_dbm: Optional[int] = None
    signal_level: Optional[int] = None
    registration_status: str = ""
    wifi_dbm: Optional[int] = None
    battery_level: Optional[int] = None
    charging: Optional[bool] = None
    sip_state: str = ""
    error: str = ""


# ── Presence ──────────────────────────────────────────────────────────────────

@router.post("/devices/register")
def register_device(payload: DevicePayload, user=Depends(require_calling)):
    staff = _staff(user)
    store.upsert_device(
        payload.device_id,
        staff["id"],
        staff_name=payload.staff_name or staff["name"],
        device_type=payload.device_type,
        platform=payload.platform,
        push_token=payload.push_token,
        status=payload.status,
        sip_extension=payload.sip_extension,
    )
    return {"ok": True, "device_id": payload.device_id, "staff_id": staff["id"]}


@router.post("/devices/heartbeat")
def device_heartbeat(payload: DevicePayload, user=Depends(require_calling)):
    """Presence heartbeat. A device that stops sending this drops out of the ring
    list on its own — that is what 'detect dead connections' means here."""
    staff = _staff(user)
    store.upsert_device(
        payload.device_id,
        staff["id"],
        staff_name=payload.staff_name or staff["name"],
        device_type=payload.device_type,
        platform=payload.platform,
        status=payload.status,
        sip_extension=payload.sip_extension,
    )
    return {"ok": True, "version": store.version()}


@router.post("/devices/unregister")
def unregister_device(payload: DeviceActionPayload, _=Depends(require_calling)):
    store.drop_device(payload.device_id)
    return {"ok": True}


@router.get("/devices")
def list_devices(_=Depends(require_calling)):
    return {"devices": store.list_devices()}


# ── Live ──────────────────────────────────────────────────────────────────────

@router.get("/live")
def live(_=Depends(require_calling)):
    """Everything the Live tab needs in one round trip.

    One store call, not six: this endpoint is polled by every signed-in browser
    on every page (the ring bar is sitewide), so the connection-per-query version
    of this was the module's heaviest read. See store.live_snapshot.
    """
    active = provider.current()
    snap = store.live_snapshot()
    gateways = snap["integrations"].get("gateway", [])
    asterisk = snap["integrations"].get("asterisk", [])
    exotel = snap["integrations"].get("exotel", [])
    return {
        "calls": snap["calls"],
        "devices": snap["devices"],
        "version": snap["version"],
        "provider": active.capabilities(),
        "test_mode": active.mode == "test",
        "scenarios": [
            {"id": key, "label": spec["label"], "hint": spec["hint"]}
            for key, spec in provider.SCENARIOS.items()
        ],
        "telephony": {
            # No gateway and no Asterisk means TEST MODE, stated as such. Signal
            # strength is NOT rendered from nothing — the spec is explicit that
            # fake signal information must never appear.
            "mode": "TEST MODE" if not gateways and not asterisk and not exotel else "LIVE",
            "gateways": gateways,
            "asterisk": asterisk,
            "exotel": exotel,
        },
    }


@router.post("/test-call")
async def start_test_call(payload: TestCallPayload, request: Request, user=Depends(require_calling)):
    """Create a simulated inbound call. No SIM, no Asterisk, no SIP."""
    staff = _staff(user)
    _rate_limit(f"testcall:{staff['id']}", limit=30)

    # When Asterisk is configured, a test call goes through IT — same trunk path,
    # same AudioSocket, same server-side speech as a real customer. Keeping a
    # separate browser-only pipeline would mean testing something production never
    # runs, which is exactly what this module was built to avoid.
    from services.calling import asterisk as ast

    if ast._config():
        spec = provider.SCENARIOS.get(payload.scenario) or provider.SCENARIOS["test_customer"]
        number = "".join(c for c in (payload.caller_number or "") if c.isdigit())
        if not number:
            number = provider._pick_real_number(payload.scenario) or provider._random_indian_mobile()
        placed = await ast.AsteriskARI(ast._config()).originate_inbound(number, mode="test")
        if not placed:
            raise HTTPException(status_code=502, detail="Asterisk refused the test call.")
        logger.info("calling: test call through Asterisk by %s", staff["id"])
        _ring()
        return {
            "call": None,
            "via": "asterisk",
            "caller_number": number,
            "opening": spec.get("opening", ""),
            "detail": "Ringing through Asterisk — it will appear below in a moment.",
        }

    active = provider.current()
    if active.mode != "test":
        raise HTTPException(status_code=409, detail="Test calls are only available in TEST MODE.")

    call = active.start_inbound_call(
        scenario=payload.scenario, caller_number=payload.caller_number
    )

    # Identify the caller before the AI says a word, and store the association.
    from database import SessionLocal
    from services.calling.adapters import CustomerAdapter

    db = SessionLocal()
    try:
        found = CustomerAdapter.find_by_phone(db, call["caller_number"])
    finally:
        db.close()
    if found.get("found"):
        store.update_call(call["id"], customer_id=found.get("customer_id"), customer_name=found.get("name"))

    store.add_event(
        call["id"], "audit.call_created", staff_id=staff["id"],
        meta={"scenario": payload.scenario, "by": staff["name"]},
    )
    _ring()
    return {"call": store.get_call(call["id"]), "opening": provider.SCENARIOS.get(payload.scenario, {}).get("opening", "")}


class SimulatePayload(BaseModel):
    caller_number: str = ""


@router.post("/simulate-inbound")
async def simulate_inbound(payload: SimulatePayload, user=Depends(require_calling)):
    """Place a REAL call through Asterisk that behaves exactly like a trunk call.

    Everything downstream is genuine — Stasis, ARI, the call row, the customer
    lookup, staff ringing, WebRTC audio, recording, transcript. The only thing
    faked is the last mile, which is the one part a SIM gateway supplies and
    nothing else can stand in for.

    Useful long after the hardware arrives: reproducing a bug costs a button
    press instead of a real call."""
    staff = _staff(user)
    _rate_limit(f"sim:{staff['id']}", limit=20)

    number = "".join(c for c in (payload.caller_number or "") if c.isdigit())
    if len(number) < 10:
        raise HTTPException(status_code=400, detail="Enter a full number with country code, e.g. 919876543210")

    from services.calling import asterisk as ast

    cfg = ast._config()
    if not cfg:
        raise HTTPException(
            status_code=503,
            detail="No Asterisk integration is enabled — this places a real call through Asterisk.",
        )
    result = await ast.AsteriskARI(cfg).originate_inbound(number)
    if not result:
        raise HTTPException(status_code=502, detail="Asterisk refused the call. Check its logs.")
    logger.info("calling: simulated inbound from %s by %s", number, staff["id"])
    return {"ok": True, "channel": result.get("id"), "caller_number": number}


@router.post("/calls/{call_id}/answer-ai")
async def answer_with_ai(call_id: str, _=Depends(require_calling)):
    """AI picks up. INCOMING → AI_ANSWERING → AI_ACTIVE."""
    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    if not store.transition(call_id, store.AI_ANSWERING, frm=[store.INCOMING]):
        raise HTTPException(status_code=409, detail=f"Call is {call['status']}, not INCOMING")

    cfg = agent.config()
    greeting = cfg["greeting"]
    store.add_event(call_id, "call.ai_answered")
    store.add_event(call_id, "transcript", speaker="ai", body=greeting)
    store.transition(call_id, store.AI_ACTIVE, frm=[store.AI_ANSWERING])
    _ring()
    # The locale recognition STARTS in. Speech recognition has to be given one
    # language before anyone has spoken; from the caller's first sentence the
    # detected language takes over (see /say).
    return {"status": store.AI_ACTIVE, "greeting": greeting, "locale": cfg["language"]}


def _history(call_id: str) -> List[dict]:
    """The conversation so far, in the model's message shape."""
    out = []
    for line in store.transcript(call_id):
        role = "assistant" if line["speaker"] in ("ai", "staff") else "user"
        out.append({"role": role, "content": line["text"]})
    return out


@router.post("/calls/{call_id}/say")
async def say(call_id: str, payload: SayPayload, user=Depends(require_calling)):
    """One turn of the conversation.

    From the customer while the AI holds the call → the agent answers.
    From the customer while a human holds it → recorded only; the human replies.
    From staff (`speaker="staff"`) → recorded as the human's spoken line.
    """
    staff = _staff(user)
    _rate_limit(f"say:{staff['id']}", limit=120)

    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    if call["status"] in store.TERMINAL:
        raise HTTPException(status_code=409, detail=f"Call already {call['status']}")

    body = (payload.text or "").strip()
    if not body:
        raise HTTPException(status_code=400, detail="Nothing to say")

    if payload.speaker == "staff":
        store.add_event(call_id, "transcript", speaker="staff", body=body, staff_id=staff["id"])
        _ring()
        return {"spoken": body, "reply": None}

    store.add_event(call_id, "transcript", speaker="customer", body=body)

    if call["status"] != store.AI_ACTIVE:
        # A human has the call. The customer's line is on the record; the AI must
        # not speak over them.
        _ring()
        return {"reply": None, "status": call["status"]}

    store.add_event(call_id, "call.ai_listening")
    try:
        result = await agent.respond(call, body, _history(call_id))
    except Exception as exc:
        logger.warning("calling: agent turn failed on %s: %s", call_id, exc)
        store.add_event(call_id, "call.error", body=str(exc)[:400])
        _ring()
        raise HTTPException(status_code=502, detail=f"The voice agent could not answer: {exc}")

    reply = result["text"]
    if reply:
        store.add_event(call_id, "transcript", speaker="ai", body=reply)
        store.add_event(call_id, "call.ai_speaking")

    if result["escalate"] and agent.config()["escalate_on_request"]:
        await _begin_human_ring(call_id, reason="AI escalated: customer asked for a person")

    _ring()
    return {
        "reply": reply,
        "tools": [{"name": t["name"], "ms": t["ms"]} for t in result["tools"]],
        "latency_ms": result["latency_ms"],
        "status": (store.get_call(call_id) or {}).get("status"),
        # The browser retunes recognition AND speech to this for the next turn, so
        # a caller who switches to Marathi is heard and answered in Marathi.
        "language": result["language"],
        "locale": result["locale"],
    }


# ── Human ring / answer / silence / decline ───────────────────────────────────

async def _begin_human_ring(call_id: str, reason: str) -> dict:
    """Move a call to the human stage and ring every eligible device.

    'Eligible' is AVAILABLE and heartbeating — see store.available_devices(). One
    `device_ringing` event per device is what the client checks to decide whether
    to play a ringtone, and what SILENCE later overrides for that device alone."""
    if not store.transition(call_id, store.HUMAN_REQUESTED, frm=[store.INCOMING, store.AI_ACTIVE]):
        current = (store.get_call(call_id) or {}).get("status")
        raise HTTPException(status_code=409, detail=f"Call is {current}; cannot request a human")

    store.add_event(call_id, "call.human_requested", body=reason)
    devices = store.available_devices()
    if not devices:
        store.transition(call_id, store.DECLINED, frm=[store.HUMAN_REQUESTED])
        store.add_event(call_id, "call.no_agents_available")
        store.update_call(call_id, outcome="no_agent")
        _ring()
        return {"ringing": [], "status": store.DECLINED}

    store.transition(call_id, store.HUMAN_RINGING, frm=[store.HUMAN_REQUESTED])
    for device in devices:
        store.add_event(
            call_id, "call.device_ringing",
            device_id=device["device_id"], staff_id=device["staff_id"],
            meta={"staff_name": device.get("staff_name")},
        )
    # Buzz the phone too. A staff member with the app on their home screen and the
    # screen locked gets a WhatsApp-style call notification, not just a ring in a
    # tab they may not be looking at.
    from services.calling.push import queue_call_push

    queue_call_push(call_id)
    _ring()
    return {"ringing": [d["device_id"] for d in devices], "status": store.HUMAN_RINGING}


@router.post("/calls/{call_id}/request-human")
async def request_human(call_id: str, payload: HumanRequestPayload, user=Depends(require_calling)):
    if not store.get_call(call_id):
        raise HTTPException(status_code=404, detail="Call not found")
    return await _begin_human_ring(call_id, payload.reason or "requested")


@router.post("/calls/{call_id}/answer")
def answer(call_id: str, payload: DeviceActionPayload, user=Depends(require_calling)):
    """FIRST ANSWER WINS.

    The whole race is one conditional UPDATE inside store.transition(): InnoDB
    serialises the row, so of N devices pressing Accept at the same instant
    exactly one gets rowcount 1. Everyone else is told the call is gone. No client
    decides anything."""
    staff = _staff(user)
    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")

    if not store.transition(call_id, store.HUMAN_ACTIVE, frm=[store.HUMAN_RINGING]):
        current = (store.get_call(call_id) or {}).get("status")
        raise HTTPException(
            status_code=409,
            detail="REJECTED_ALREADY_ANSWERED" if current in (store.HUMAN_ACTIVE, store.ENDED)
            else f"Call is {current}",
        )

    store.update_call(
        call_id, answered_by=staff["id"], answered_by_name=staff["name"],
        answered_device=payload.device_id,
    )
    store.add_event(
        call_id, "call.device_answered", device_id=payload.device_id,
        staff_id=staff["id"], meta={"staff_name": staff["name"]},
    )
    store.upsert_device(payload.device_id, staff["id"], staff_name=staff["name"], status=store.BUSY)
    _ring()
    return {"status": store.HUMAN_ACTIVE, "context": agent.live_context(call_id)}


@router.post("/calls/{call_id}/silence")
def silence(call_id: str, payload: DeviceActionPayload, user=Depends(require_calling)):
    """SILENCE IS NOT DECLINE.

    It stops the ringtone on this one device and changes nothing else: the call
    stays ringing, every other device can still answer, and this staff member
    stays eligible."""
    if not store.get_call(call_id):
        raise HTTPException(status_code=404, detail="Call not found")
    store.add_event(
        call_id, "call.device_silenced",
        device_id=payload.device_id, staff_id=_staff(user)["id"],
    )
    _ring()
    return {"ok": True, "silenced": payload.device_id, "call_status": (store.get_call(call_id) or {}).get("status")}


@router.post("/calls/{call_id}/decline")
def decline(call_id: str, payload: DeviceActionPayload, user=Depends(require_calling)):
    """Decline on this device. The call only dies when nobody is left to take it."""
    staff = _staff(user)
    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")

    store.add_event(call_id, "call.device_declined", device_id=payload.device_id, staff_id=staff["id"])

    states = store.device_call_state(call_id)
    still_open = [d for d, s in states.items() if s in ("ringing", "silenced")]
    if not still_open and call["status"] == store.HUMAN_RINGING:
        store.transition(call_id, store.DECLINED, frm=[store.HUMAN_RINGING])
        store.update_call(call_id, outcome="declined")
    _ring()
    return {"ok": True, "call_status": (store.get_call(call_id) or {}).get("status")}


class ListenPayload(BaseModel):
    device_id: str = ""
    whisper: bool = False


@router.post("/calls/{call_id}/listen")
async def listen(call_id: str, payload: ListenPayload, user=Depends(require_calling)):
    """Listen in on a live call without taking it.

    `whisper=false` is listen-only — the caller and the AI hear nothing. `true`
    lets the staff member be heard too, which is how you cut into a call mid-
    sentence without seizing it. Neither touches the call state, so the AI keeps
    running and first-answer-wins is unaffected.

    On a TEST call there is no SIP channel to tap: the AI's voice is synthesised in
    the browser, so monitoring tabs speak the transcript themselves. This endpoint
    tells the caller which of the two applies."""
    staff = _staff(user)
    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    if call["status"] in store.TERMINAL:
        raise HTTPException(status_code=409, detail=f"Call already {call['status']}")

    store.add_event(
        call_id, "call.monitor_started", staff_id=staff["id"], device_id=payload.device_id or None,
        meta={"mode": "whisper" if payload.whisper else "listen", "by": staff["name"]},
    )
    store.add_event(call_id, "audit.monitor", staff_id=staff["id"],
                    meta={"whisper": payload.whisper})

    if call.get("mode") == "test" or call.get("provider") != "asterisk":
        _ring()
        return {"mode": "browser", "detail": "Monitoring speaks the transcript in your browser."}

    from services.calling import asterisk as _ast

    _cfg = _ast._config()
    _creds = (store.integration_secret(_cfg["id"]).get("webrtc") or {}).get("credentials", {}) if _cfg else {}
    extension = store.claim_extension(staff["id"], sorted(_creds))
    if not extension:
        raise HTTPException(status_code=400, detail="No softphone extension is available for you.")

    from services.calling import asterisk as ast

    cfg = ast._config()
    if not cfg:
        raise HTTPException(status_code=503, detail="No Asterisk integration is enabled.")
    channel = await ast.AsteriskARI(cfg).dial_monitor(extension, call_id, payload.whisper)
    if not channel:
        raise HTTPException(status_code=502, detail="Asterisk refused the monitor leg.")
    _ring()
    return {"mode": "sip", "channel": channel, "whisper": payload.whisper}


@router.post("/calls/{call_id}/takeover")
def takeover(call_id: str, payload: TakeoverPayload, user=Depends(require_calling)):
    """Human takes an ACTIVE AI call without disconnecting the customer.

    Atomic and single-winner for the same reason answer() is. The AI stops because
    /say refuses to run the agent unless status is AI_ACTIVE — there is no second
    switch to forget to flip."""
    staff = _staff(user)
    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")

    before = call["status"]
    if not store.transition(call_id, store.HUMAN_ACTIVE, frm=[store.AI_ACTIVE, store.HUMAN_RINGING, store.HUMAN_REQUESTED]):
        current = (store.get_call(call_id) or {}).get("status")
        raise HTTPException(
            status_code=409,
            detail="REJECTED_ALREADY_ANSWERED" if current == store.HUMAN_ACTIVE else f"Call is {current}",
        )

    store.update_call(
        call_id, answered_by=staff["id"], answered_by_name=staff["name"],
        answered_device=payload.device_id or None,
        takeover_reason=(payload.reason or "")[:400] or None,
    )
    context = agent.live_context(call_id)
    store.add_event(
        call_id, "call.human_takeover", staff_id=staff["id"], device_id=payload.device_id or None,
        body=payload.reason or "",
        # The state and the AI's transcript at the moment of handover, kept so the
        # takeover can be reviewed later exactly as the staff member found it.
        meta={"staff_name": staff["name"], "state_before": before, "context": context},
    )
    store.add_event(call_id, "audit.takeover", staff_id=staff["id"], meta={"call_id": call_id})
    _ring()
    return {"status": store.HUMAN_ACTIVE, "context": context, "transcript": store.transcript(call_id)}


@router.post("/calls/{call_id}/return-to-ai")
def return_to_ai(call_id: str, user=Depends(require_calling)):
    """Hand the call back to the AI. Safe: the AI resumes from the same transcript
    the human just added to, so it has the human's turns in its context."""
    if not store.get_call(call_id):
        raise HTTPException(status_code=404, detail="Call not found")
    if not store.transition(call_id, store.AI_ACTIVE, frm=[store.HUMAN_ACTIVE]):
        current = (store.get_call(call_id) or {}).get("status")
        raise HTTPException(status_code=409, detail=f"Call is {current}")
    store.add_event(call_id, "call.returned_to_ai", staff_id=_staff(user)["id"])
    _ring()
    return {"status": store.AI_ACTIVE}


@router.post("/calls/{call_id}/end")
async def end_call(call_id: str, payload: EndPayload, user=Depends(require_calling)):
    """Hang up, then summarise.

    The summary is best effort and runs after the state has already moved — a
    model outage must not leave a call stuck open."""
    staff = _staff(user)
    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    if call["status"] in store.TERMINAL:
        return {"status": call["status"]}

    final = store.MISSED if call["status"] == store.INCOMING else store.ENDED
    store.transition(call_id, final)
    provider.current().hangup(call_id, payload.reason)

    if call.get("answered_device"):
        store.upsert_device(call["answered_device"], staff["id"], staff_name=staff["name"], status=store.AVAILABLE)

    store.add_event(call_id, "call.call_ended", body=payload.reason, staff_id=staff["id"])
    summary = await agent.summarise(call_id)
    _ring()
    return {"status": final, "summary": summary, "call": store.get_call(call_id)}


# ── History and detail ────────────────────────────────────────────────────────

@router.get("/calls")
def history(
    _=Depends(require_calling),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    phone: Optional[str] = None,
    customer: Optional[str] = None,
    handled_by: Optional[str] = None,
    outcome: Optional[str] = None,
    answered: Optional[str] = None,
    takeover: Optional[bool] = None,
    with_order: Optional[bool] = None,
    mode: Optional[str] = None,
    limit: int = Query(100, le=500),
    offset: int = 0,
):
    return {
        "calls": store.list_calls(
            date_from=date_from, date_to=date_to, phone=phone, customer=customer,
            handled_by=handled_by, outcome=outcome, answered=answered,
            takeover=takeover, with_order=with_order, mode=mode,
            limit=limit, offset=offset,
        )
    }


@router.get("/calls/{call_id}")
def call_detail(call_id: str, user=Depends(require_calling)):
    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    staff = _staff(user)
    store.add_event(call_id, "audit.call_viewed", staff_id=staff["id"], meta={"by": staff["name"]})
    return {
        "call": call,
        "events": store.events(call_id, limit=2000),
        "transcript": store.transcript(call_id),
        "context": agent.live_context(call_id),
        "devices": store.device_call_state(call_id),
        "latency": _call_latency(call_id, call),
        "has_recording": bool(call.get("recording_path")),
    }


@router.get("/calls/{call_id}/events")
def call_events(call_id: str, after: int = 0, _=Depends(require_calling)):
    """Incremental feed for the live transcript. `after` is the last event id seen."""
    if not store.get_call(call_id):
        raise HTTPException(status_code=404, detail="Call not found")
    events, stamp = store.events_with_version(call_id, after_id=after)
    return {"events": events, "version": stamp}


# ── Recording ─────────────────────────────────────────────────────────────────

def _recording_path(call_id: str, created: datetime, suffix: str) -> Path:
    return RECORDING_ROOT / f"{created:%Y}" / f"{created:%m}" / call_id / f"recording{suffix}"


@lru_cache(maxsize=1)
def _ffmpeg_bin() -> Optional[str]:
    """Where ffmpeg is, or None.

    The system package is preferred, but the FOL VM does not have it and the
    service account's sudo is NOPASSWD for systemctl ONLY — so `apt install` is
    not something a deploy can do. `imageio-ffmpeg` is a pip package that ships a
    static binary, which installs into the venv the deploy already runs
    `pip install -r requirements.txt` against. No root, no manual step, and the
    same binary in every environment.
    """
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        logger.warning("calling: no ffmpeg available (%s)", exc)
        return None


def _to_portable_audio(source: Path, mime: str) -> tuple[Path, str]:
    """Convert a WebM/Opus recording to m4a/AAC so it plays on every device.

    Chrome's MediaRecorder produces WebM/Opus, which **iOS Safari cannot play at
    all** — so a recording made at a desk would be silent on the phone the manager
    actually carries. AAC in an MP4 container plays everywhere, including iOS.

    ffmpeg is already a dependency of the reels pipeline. If it is missing or the
    conversion fails, the original file is kept as-is: a WebM playable on desktop
    beats no recording, and the failure is logged rather than swallowed.
    """
    if "webm" not in (mime or "") and source.suffix.lower() not in (".webm", ".ogg"):
        return source, mime

    binary = _ffmpeg_bin()
    if not binary:
        logger.warning("calling: no ffmpeg — keeping WebM, which iOS cannot play")
        return source, mime

    target = source.with_suffix(".m4a")
    try:
        result = subprocess.run(
            [binary, "-y", "-loglevel", "error", "-i", str(source),
             "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", str(target)],
            capture_output=True, timeout=120,
        )
        if result.returncode != 0 or not target.exists() or target.stat().st_size == 0:
            raise RuntimeError((result.stderr or b"").decode("utf-8", "replace")[:300])
    except Exception as exc:
        logger.warning("calling: audio conversion failed (%s) — keeping the original", exc)
        target.unlink(missing_ok=True)
        return source, mime

    source.unlink(missing_ok=True)
    return target, "audio/mp4"


@router.post("/calls/{call_id}/recording")
async def upload_recording(
    call_id: str,
    file: UploadFile = File(...),
    duration_seconds: int = Form(0),
    user=Depends(require_calling),
):
    """Store the call audio on the server, outside the database.

    The layout is /storage/calls/{YYYY}/{MM}/{CALL_ID}/ — the same layout Asterisk
    recordings will land in, so nothing downstream changes when the provider does.
    The DB keeps only path, size, mime, duration and a checksum."""
    call = store.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")

    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=400, detail="Empty recording")
    if len(payload) > MAX_RECORDING_BYTES:
        raise HTTPException(status_code=413, detail="Recording too large")

    suffix = Path(file.filename or "").suffix or ".webm"
    target = _recording_path(call_id, call["created_at"], suffix)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)

    target, mime = _to_portable_audio(target, file.content_type or "audio/webm")
    stored = target.read_bytes()

    store.update_call(
        call_id,
        recording_path=str(target),
        recording_bytes=len(stored),
        recording_mime=mime,
        recording_sha256=hashlib.sha256(stored).hexdigest(),
        recording_seconds=int(duration_seconds or 0) or None,
    )
    store.add_event(
        call_id, "call.recording_ready",
        meta={"bytes": len(payload), "seconds": duration_seconds, "mime": file.content_type},
    )
    _ring()
    return {"ok": True, "bytes": len(payload)}


@router.get("/calls/{call_id}/recording")
def get_recording(call_id: str, download: bool = False, user=Depends(require_calling)):
    """Authenticated playback. There is no public recording URL: the file lives
    outside the /media tree precisely so nothing can serve it anonymously, and
    every access is written to the audit log."""
    call = store.get_call(call_id)
    if not call or not call.get("recording_path"):
        raise HTTPException(status_code=404, detail="No recording for this call")
    path = Path(call["recording_path"])
    if not path.exists():
        raise HTTPException(status_code=410, detail="Recording file is missing from storage")

    staff = _staff(user)
    store.add_event(
        call_id, "audit.recording_access", staff_id=staff["id"],
        meta={"by": staff["name"], "download": download},
    )
    return FileResponse(
        path,
        media_type=call.get("recording_mime") or "audio/webm",
        filename=f"call-{call_id}{path.suffix}" if download else None,
        content_disposition_type="attachment" if download else "inline",
    )


# ── Latency ───────────────────────────────────────────────────────────────────

def _percentile(values: List[int], pct: float) -> Optional[int]:
    if not values:
        return None
    ordered = sorted(values)
    # Nearest-rank. Exact on small samples, which is what a call log is; no
    # interpolation to argue about when n = 3.
    index = max(0, min(len(ordered) - 1, int(round(pct / 100 * len(ordered) + 0.5)) - 1))
    return ordered[index]


def _stats(values: List[int]) -> dict:
    if not values:
        return {"samples": 0, "p50": None, "p95": None, "p99": None, "avg": None, "max": None}
    return {
        "samples": len(values),
        "p50": _percentile(values, 50),
        "p95": _percentile(values, 95),
        "p99": _percentile(values, 99),
        "avg": int(sum(values) / len(values)),
        "max": max(values),
    }


def _call_latency(call_id: str, call: dict) -> dict:
    """Measured stage timings for one call. Every number is a real measurement or
    absent — nothing here is estimated or filled in."""
    ai_turns, tool_ms = [], {}
    first_ring = None
    for event in store.events(call_id, limit=2000):
        if event["event_type"] == "call.device_ringing" and first_ring is None:
            first_ring = event["created_at"]
        if event.get("latency_ms") is None:
            continue
        if event["event_type"] == "call.ai_response":
            ai_turns.append(event["latency_ms"])
        elif event["event_type"] == "call.tool_call":
            tool_ms.setdefault(event["text"], []).append(event["latency_ms"])

    def _gap(a, b):
        return int((b - a).total_seconds() * 1000) if a and b else None

    return {
        "ai_response_ms": _stats(ai_turns),
        "tools_ms": {name: _stats(values) for name, values in tool_ms.items()},
        "stages": {
            # Measured against the first device_ringing event, not against the
            # request timestamp — "how long until a phone actually rang" is the
            # number an operator cares about, and comparing a column to itself
            # would report a confident zero.
            "incoming_to_ai_ms": _gap(call.get("created_at"), call.get("ai_started_at")),
            "ring_notification_ms": _gap(call.get("human_requested_at"), first_ring),
            "answer_setup_ms": _gap(call.get("human_requested_at"), call.get("human_answered_at")),
            "duration_sec": call.get("duration_sec"),
        },
    }


@router.get("/latency")
def latency_dashboard(days: int = 7, _=Depends(require_calling)):
    """Aggregated, MEASURED latency. Endpoints with no samples report null rather
    than a plausible-looking number."""
    from sqlalchemy import text as sql_text

    from database import SessionLocal

    store.ensure_schema()
    db = SessionLocal()
    try:
        rows = db.execute(
            sql_text(
                "SELECT event_type, text, latency_ms FROM call_events "
                "WHERE latency_ms IS NOT NULL AND created_at >= DATE_SUB(NOW(), INTERVAL :d DAY)"
            ),
            {"d": max(1, min(int(days or 7), 90))},
        ).fetchall()
    finally:
        db.close()

    ai, tools = [], {}
    for event_type, label, ms in rows:
        if event_type == "call.ai_response":
            ai.append(int(ms))
        elif event_type == "call.tool_call":
            tools.setdefault(label or "unknown", []).append(int(ms))

    return {
        "days": days,
        "ai_response": _stats(ai),
        "tools": {name: _stats(values) for name, values in tools.items()},
        "courier": _stats(
            tools.get("find_orders_by_customer", []) + tools.get("find_order_by_id", [])
            + tools.get("get_delivery_tracking", []) + tools.get("get_ekart_tracking", [])
        ),
        "whatsapp": _stats(tools.get("send_whatsapp_shop_now", [])),
    }


# ── Agent configuration ───────────────────────────────────────────────────────

@router.get("/agent")
def get_agent(_=Depends(require_calling)):
    return {
        "agent": agent.config(),
        "defaults": agent.DEFAULT_AGENT,
        "all_tools": sorted(agent.TOOL_SCHEMAS.keys()),
        "tool_descriptions": {
            name: schema["function"]["description"] for name, schema in agent.TOOL_SCHEMAS.items()
        },
    }


@router.put("/agent")
def put_agent(payload: AgentPayload, user=Depends(require_calling)):
    patch = {k: v for k, v in payload.model_dump().items() if v is not None}
    unknown = [t for t in (patch.get("enabled_tools") or []) if t not in agent.TOOL_SCHEMAS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown tools: {', '.join(unknown)}")
    saved = agent.save_config(patch)
    logger.info("calling: agent config updated by %s", _staff(user)["id"])
    return {"agent": saved}


# ── Integrations ──────────────────────────────────────────────────────────────

@router.get("/integrations")
def integrations(_=Depends(require_calling)):
    """Every integration, plus the status of the ones the module only reads.

    Secrets are stripped in store.list_integrations — a gateway or ARI password
    never reaches the browser, so it can never reach a frontend log either."""
    store.mark_stale_gateways()
    from services import whatsapp_service
    from services.calling.adapters import llm_config

    llm = llm_config()
    return {
        "gateways": store.list_integrations("gateway"),
        "asterisk": store.list_integrations("asterisk"),
        "exotel": store.list_integrations("exotel"),
        "whatsapp": {
            "status": "CONNECTED" if whatsapp_service._check_credentials() else "DISCONNECTED",
            "detail": "Existing WhatsApp Business integration (shop_now template).",
        },
        "ai": {
            "status": "CONNECTED" if (llm["api_key"] and llm["enabled"]) else "DISCONNECTED",
            "provider": "OpenRouter",
            "model": llm["model"],
            "detail": "The project's existing LLM wallet — shared with the chat bot.",
        },
        "provider": provider.current().capabilities(),
        # A missing speech model should be visible here rather than discovered by
        # a customer talking to silence.
        "speech": __import__("services.calling.speech", fromlist=["status"]).status(),
    }


def _require_secret_store() -> None:
    """Refuse to save an integration when secrets cannot be encrypted.

    services/marketing/crypto.py fails closed on a missing MKT_SECRET_KEY, which
    is the right behaviour — a gateway or ARI password must never be written in
    the clear. Without this check that surfaces as a 500; with it, the operator
    is told exactly which env var to set."""
    from services.marketing import crypto

    if not crypto.available():
        raise HTTPException(
            status_code=503,
            detail=(
                "MKT_SECRET_KEY is not set on the server, so integration passwords "
                "cannot be stored securely. Generate one with: python -c \"from "
                "cryptography.fernet import Fernet;print(Fernet.generate_key().decode())\" "
                "and add it to backend/.env."
            ),
        )


@router.post("/integrations/gateways")
def save_gateway(payload: GatewayPayload, user=Depends(require_calling)):
    for field in ("name", "gateway_id", "host", "api_username", "sip_username", "sip_server"):
        if not str(getattr(payload, field) or "").strip():
            raise HTTPException(status_code=400, detail=f"{field} is required")
    if payload.protocol.lower() not in ("udp", "tcp", "tls"):
        raise HTTPException(status_code=400, detail="protocol must be udp, tcp or tls")
    if not payload.id and not payload.api_password:
        raise HTTPException(status_code=400, detail="api_password is required")
    if payload.api_password or payload.sip_password:
        _require_secret_store()

    secret = {}
    if payload.api_password:
        secret["api_password"] = payload.api_password
    if payload.sip_password:
        secret["sip_password"] = payload.sip_password

    iid = store.save_integration(
        kind="gateway",
        name=payload.name,
        ext_id=payload.gateway_id,
        integration_id=payload.id,
        enabled=payload.enabled,
        config={
            "host": payload.host, "port": payload.port,
            "api_username": payload.api_username,
            "sip_username": payload.sip_username, "sip_server": payload.sip_server,
            "sip_port": payload.sip_port, "protocol": payload.protocol.lower(),
            "notes": payload.notes,
        },
        secret=secret or None,
    )
    logger.info("calling: gateway %s saved by %s", payload.gateway_id, _staff(user)["id"])
    return {"id": iid, "gateways": store.list_integrations("gateway")}


@router.post("/integrations/asterisk")
def save_asterisk(payload: AsteriskPayload, user=Depends(require_calling)):
    for field in ("name", "host", "ari_username"):
        if not str(getattr(payload, field) or "").strip():
            raise HTTPException(status_code=400, detail=f"{field} is required")
    if payload.sip_transport.lower() not in ("udp", "tcp", "tls"):
        raise HTTPException(status_code=400, detail="sip_transport must be udp, tcp or tls")
    if not payload.id and not payload.ari_password:
        raise HTTPException(status_code=400, detail="ari_password is required")
    if payload.ari_password or payload.ami_password:
        _require_secret_store()

    secret = {}
    if payload.ari_password:
        secret["ari_password"] = payload.ari_password
    if payload.ami_password:
        secret["ami_password"] = payload.ami_password

    iid = store.save_integration(
        kind="asterisk",
        name=payload.name,
        ext_id=payload.host,
        integration_id=payload.id,
        enabled=payload.enabled,
        config={
            "host": payload.host, "ari_port": payload.ari_port,
            "ari_username": payload.ari_username,
            "ami_host": payload.ami_host, "ami_port": payload.ami_port,
            "ami_username": payload.ami_username,
            "sip_transport": payload.sip_transport.lower(), "sip_domain": payload.sip_domain,
            "rtp_port_range": payload.rtp_port_range,
            "external_host": payload.external_host, "internal_network": payload.internal_network,
        },
        secret=secret or None,
    )
    logger.info("calling: asterisk %s saved by %s", payload.host, _staff(user)["id"])
    return {"id": iid, "asterisk": store.list_integrations("asterisk")}


@router.get("/webrtc")
def webrtc_credentials(user=Depends(require_calling)):
    """This staff member's own softphone credentials — and nobody else's.

    The password is looked up by the extension recorded on one of THIS user's
    devices, so a signed-in user cannot pull a colleague's line by guessing an
    extension. Returns `configured: false` rather than an error when WebRTC has
    not been set up, so the UI can say so instead of looking broken."""
    staff = _staff(user)
    integration = next(
        (i for i in store.list_integrations("asterisk") if i.get("enabled")), None
    )
    if not integration:
        return {"configured": False, "reason": "No Asterisk integration is enabled."}

    secret = store.integration_secret(integration["id"])
    webrtc = secret.get("webrtc") or {}
    if not webrtc.get("wss_url"):
        return {"configured": False, "reason": "WebRTC credentials have not been set."}

    # Assigned by the server, not typed by the user. Leaving it to a text field
    # meant a blank one silently produced an unregistered softphone and a greyed
    # out button with nothing explaining why.
    credentials = webrtc.get("credentials") or {}
    extension = store.claim_extension(staff["id"], sorted(credentials))
    if not extension:
        return {
            "configured": False,
            "reason": (
                f"All {len(credentials)} softphone extensions are already assigned. "
                "Add more in Asterisk and to the WebRTC credentials."
            ),
        }

    password = credentials.get(extension)
    if not password:
        return {
            "configured": False,
            "reason": f"No SIP password is stored for extension {extension}.",
        }

    # Logged, NOT written to call_events: MAX(call_events.id) is the version stamp
    # the websocket broadcasts, so an audit row here would ring every connected
    # client on every credential fetch.
    logger.info("calling: webrtc credentials issued to %s for extension %s",
                staff["id"], extension)
    return {
        "configured": True,
        "wss_url": webrtc["wss_url"],
        "realm": webrtc.get("realm") or (integration["config"] or {}).get("sip_domain") or "",
        "extension": extension,
        "password": password,
        "ice_servers": webrtc.get("ice_servers") or [],
    }


@router.post("/integrations/asterisk/webrtc")
def save_webrtc(payload: WebrtcPayload, user=Depends(require_calling)):
    """Store the browser-softphone credentials on the Asterisk integration."""
    _require_secret_store()
    integration = next(
        (i for i in store.list_integrations("asterisk") if i.get("enabled")), None
    )
    if not integration:
        raise HTTPException(status_code=404, detail="Save the Asterisk connection first.")
    if not payload.wss_url.startswith("wss://"):
        raise HTTPException(
            status_code=400,
            detail="The WSS URL must start with wss:// — Safari will not open an insecure "
                   "SIP websocket, and Chrome refuses it from an https page.",
        )
    secret = store.integration_secret(integration["id"])
    secret["webrtc"] = {
        "wss_url": payload.wss_url,
        "realm": payload.realm,
        "credentials": payload.credentials,
        "ice_servers": payload.ice_servers,
    }
    store.save_integration(
        kind="asterisk",
        name=integration["name"],
        config=integration["config"],
        secret=secret,
        ext_id=integration.get("ext_id"),
        enabled=True,
        integration_id=integration["id"],
    )
    logger.info("calling: webrtc credentials updated by %s (%d extensions)",
                _staff(user)["id"], len(payload.credentials))
    return {"ok": True, "extensions": sorted(payload.credentials)}


@router.post("/integrations/exotel")
def save_exotel(payload: ExotelPayload, user=Depends(require_calling)):
    """Register an Exotel SIP trunk.

    Exotel is just another SIP trunk into the same Asterisk — the calling module
    itself does not change, which is the point of the CallProvider seam. What this
    row adds is the identity of the trunk (which Exophone, which IPs are allowed to
    send us INVITEs) plus optional API credentials for pulling call detail later.
    """
    for field in ("name", "exophone", "sip_domain"):
        if not str(getattr(payload, field) or "").strip():
            raise HTTPException(status_code=400, detail=f"{field} is required")
    if payload.api_token or payload.api_key:
        _require_secret_store()

    secret = {}
    if payload.api_key:
        secret["api_key"] = payload.api_key
    if payload.api_token:
        secret["api_token"] = payload.api_token

    iid = store.save_integration(
        kind="exotel",
        name=payload.name,
        ext_id=payload.exophone,
        integration_id=payload.id,
        enabled=payload.enabled,
        config={
            "exophone": payload.exophone,
            "sip_domain": payload.sip_domain,
            "subdomain": payload.subdomain,
            "account_sid": payload.account_sid,
            # Whitespace is the usual paste artefact from Exotel's docs.
            "allowed_ips": [ip.strip() for ip in payload.allowed_ips.split(",") if ip.strip()],
            "direction": "inbound",
        },
        secret=secret or None,
    )
    logger.info("calling: exotel trunk %s saved by %s", payload.exophone, _staff(user)["id"])
    return {"id": iid, "exotel": store.list_integrations("exotel")}


@router.post("/exotel/incoming")
def exotel_incoming(
    request: Request,
    CallSid: str = "",
    From: str = "",
    To: str = "",
    CallType: str = "",
    x_gateway_token: Optional[str] = Header(default=None, alias="X-Gateway-Token"),
):
    """Exotel's inbound call webhook — the passthru applet on the Exophone flow.

    It fires BEFORE the SIP leg arrives and carries the real caller number, which
    is worth having: an analog or badly-configured trunk can mangle SIP caller ID,
    and the customer lookup is only as good as that number. The row is created
    here so the screen already shows who is calling by the time it rings.

    Authenticated by the same shared secret the gateway endpoints use — Exotel
    cannot present a Clerk token.
    """
    _gateway_auth(x_gateway_token)

    caller = "".join(c for c in (From or "") if c.isdigit())
    if not caller:
        raise HTTPException(status_code=400, detail="No caller number in the webhook")

    existing = next(
        (c for c in store.active_calls() if c.get("external_call_id") == CallSid), None
    )
    if existing:
        return {"ok": True, "call_id": existing["id"], "duplicate": True}

    call = store.create_call(
        caller_number=caller, provider="exotel", mode="live",
        external_call_id=CallSid or None,
    )
    from database import SessionLocal
    from services.calling.adapters import CustomerAdapter

    db = SessionLocal()
    try:
        found = CustomerAdapter.find_by_phone(db, caller)
    finally:
        db.close()
    if found.get("found"):
        store.update_call(call["id"], customer_id=found.get("customer_id"),
                          customer_name=found.get("name"))
    store.add_event(call["id"], "call.exotel_webhook",
                    meta={"call_sid": CallSid, "to": To, "type": CallType})
    _ring()
    logger.info("calling: exotel inbound %s from %s (sid %s)", call["id"], caller, CallSid)
    return {"ok": True, "call_id": call["id"]}


@router.delete("/integrations/{integration_id}")
def remove_integration(integration_id: str, user=Depends(require_calling)):
    if not store.get_integration(integration_id):
        raise HTTPException(status_code=404, detail="Integration not found")
    store.delete_integration(integration_id)
    logger.info("calling: integration %s deleted by %s", integration_id, _staff(user)["id"])
    return {"ok": True}


@router.post("/integrations/{integration_id}/test")
async def test_integration(integration_id: str, _=Depends(require_calling)):
    """Reachability check. Honest about what it proves: a TCP connect says the
    host answers on that port, not that credentials are right."""
    import socket

    row = store.get_integration(integration_id)
    if not row:
        raise HTTPException(status_code=404, detail="Integration not found")

    config = row["config"] or {}
    host = config.get("host") or ""
    port = int(config.get("ari_port") or config.get("port") or 0)
    if not host or not port:
        store.integration_status(integration_id, "ERROR", error="No host/port configured", tested=True)
        raise HTTPException(status_code=400, detail="No host/port configured")

    try:
        await asyncio.to_thread(lambda: socket.create_connection((host, port), timeout=5).close())
    except Exception as exc:
        store.integration_status(integration_id, "ERROR", error=str(exc)[:400], tested=True)
        return {"ok": False, "status": "ERROR", "detail": f"{host}:{port} — {exc}"}

    store.integration_status(integration_id, "REACHABLE", tested=True)
    return {
        "ok": True,
        "status": "REACHABLE",
        "detail": f"{host}:{port} accepted a TCP connection. Credentials are not verified by this check.",
    }


# ── Gateway device API (no Clerk token — an Android device calls these) ───────

def _gateway_auth(token: Optional[str]) -> None:
    if not GATEWAY_TOKEN:
        raise HTTPException(status_code=503, detail="CALLING_GATEWAY_TOKEN is not configured on the server")
    if token != GATEWAY_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid gateway token")


@router.post("/gateways/register")
def gateway_register(
    payload: GatewayRegisterPayload,
    x_gateway_token: Optional[str] = Header(default=None, alias="X-Gateway-Token"),
):
    """A SIM gateway announcing itself.

    It must already exist as a gateway integration created in /calling →
    Integrations. Self-registration of an unknown device would let anyone holding
    the token add a phone line to the system."""
    _gateway_auth(x_gateway_token)
    match = next(
        (g for g in store.list_integrations("gateway") if g.get("ext_id") == payload.gateway_id),
        None,
    )
    if not match:
        raise HTTPException(
            status_code=404,
            detail="Unknown gateway_id. Add the gateway in Calling → Integrations first.",
        )
    store.integration_status(match["id"], "REGISTERED")
    store.gateway_heartbeat(payload.gateway_id, {
        "device_name": payload.device_name, "platform": payload.platform,
        "app_version": payload.app_version, "local_ip": payload.local_ip,
        "capabilities": payload.capabilities, "registered_at": str(store.now()),
    })
    _ring()
    return {"ok": True, "integration_id": match["id"], "heartbeat_seconds": 15}


@router.post("/gateways/heartbeat")
def gateway_heartbeat(
    payload: GatewayHeartbeatPayload,
    x_gateway_token: Optional[str] = Header(default=None, alias="X-Gateway-Token"),
):
    """Periodic health from the gateway. These are the ONLY real signal numbers
    the UI ever shows — with no gateway, the panel says TEST MODE instead."""
    _gateway_auth(x_gateway_token)
    telemetry = payload.model_dump()
    telemetry["received_at"] = str(store.now())
    integration_id = store.gateway_heartbeat(payload.gateway_id, telemetry)
    if not integration_id:
        raise HTTPException(status_code=404, detail="Unknown gateway_id — register first")
    return {"ok": True, "next_heartbeat_seconds": 15}
