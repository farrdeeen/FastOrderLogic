// src/calling/softphone.js
// The staff member's phone, in the browser. WebRTC to Asterisk over SIP/WSS.
//
// WHY THIS EXISTS SEPARATELY FROM voice.js
//   voice.js is the TEST-mode audio path: the browser's own speech engines, no
//   network media. This is the LIVE path: real SRTP audio from a real caller.
//   They never run at the same time — a test call has no SIP session and a real
//   call has no SpeechRecognition — so keeping them apart means neither can break
//   the other.
//
// SAFARI, SPECIFICALLY
//   Every difference that actually bites is handled here rather than left to the
//   library:
//     • Autoplay. Safari refuses to play a MediaStream that no user gesture
//       preceded. `primeAudio()` must be called from a click handler once per
//       page; after that every subsequent call plays.
//     • The <audio> element must exist in the DOM, carry `playsinline`, and have
//       srcObject set BEFORE play() — assigning it late gives silent audio.
//     • Safari needs the remote track attached from the `track` event, not by
//       reading receivers after the fact.
//     • WSS must present a publicly trusted certificate. Safari gives no way to
//       accept a self-signed one on a WebSocket, which is why Asterisk sits behind
//       the existing mtmdash.com certificate rather than serving its own.
//
// FIRST-ANSWER-WINS IS STILL THE SERVER'S DECISION
//   The SIP session is never accepted directly from the ringing UI. The UI calls
//   the FOL /answer endpoint first; only the device that wins the atomic
//   transition accepts its INVITE, and the losers reject theirs. Letting SIP.js
//   answer on its own would put the race back in the client, which is exactly
//   what the state machine was built to prevent.

// sip.js is ~200 kB and only matters once a real WebRTC leg is in use, so it is
// pulled in on first connect() rather than at import. A dashboard running purely
// in test mode never downloads it.
import { getMic } from "./permissions";

let SIP = null;

async function lib() {
  if (!SIP) SIP = await import("sip.js");
  return SIP;
}

let ua = null;
let registerer = null;
let audioEl = null;
let primed = false;
let incoming = null; // the live Invitation, if one is ringing
let outgoing = null; // a call THIS browser placed
let monitor = null;  // a listen-in leg Asterisk dialled to us
let expectingMonitor = false;
const listeners = new Set();

function emit(event) {
  for (const fn of [...listeners]) {
    try {
      fn(event);
    } catch {
      /* one broken listener must not stop the others */
    }
  }
}

export function onSoftphone(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/** The hidden <audio> the remote party is heard through. */
function element() {
  if (audioEl) return audioEl;
  audioEl = document.createElement("audio");
  audioEl.setAttribute("playsinline", ""); // required on iOS Safari
  audioEl.autoplay = true;
  audioEl.style.display = "none";
  document.body.appendChild(audioEl);
  return audioEl;
}

/**
 * Unlock audio playback. MUST be called from inside a user gesture — Safari
 * blocks playback otherwise and the call connects with no sound at all, which
 * looks exactly like a broken media path.
 */
export function primeAudio() {
  if (primed) return;
  const el = element();
  try {
    // A silent context resumed under a gesture is what actually lifts the block.
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    ctx.resume().catch(() => {});
    el.play().catch(() => {});
    primed = true;
  } catch {
    /* older browser — play() on the real stream may still work */
  }
}

function attachRemote(session) {
  const pc = session.sessionDescriptionHandler?.peerConnection;
  if (!pc) return;
  const stream = new MediaStream();
  // Safari delivers tracks through ontrack; reading pc.getReceivers() afterwards
  // is unreliable there.
  pc.ontrack = (event) => {
    stream.addTrack(event.track);
    const el = element();
    el.srcObject = stream;
    el.play().catch(() => emit({ type: "audio_blocked" }));
  };
  pc.getReceivers?.().forEach((r) => r.track && stream.addTrack(r.track));
  if (stream.getTracks().length) {
    const el = element();
    el.srcObject = stream;
    el.play().catch(() => emit({ type: "audio_blocked" }));
  }
}

/**
 * Register this browser as a SIP endpoint.
 * `creds` comes from GET /calling/webrtc — the server hands out only the
 * extension belonging to the signed-in staff member.
 */
export async function connect(creds) {
  if (ua) await disconnect();
  if (!creds?.wss_url || !creds?.extension || !creds?.password) {
    emit({ type: "error", detail: "Softphone is not configured" });
    return false;
  }

  const { Registerer, UserAgent, Web } = await lib();

  // Hand sip.js the SHARED microphone. Left to itself it calls getUserMedia on
  // every session, and on iOS that is a fresh prompt each time — or a silent
  // failure when it does not follow a gesture.
  const sdhFactory = Web.defaultSessionDescriptionHandlerFactory(async () => {
    const stream = await getMic();
    if (!stream) throw new Error("Microphone unavailable");
    return stream;
  });

  const uri = UserAgent.makeURI(`sip:${creds.extension}@${creds.realm}`);
  if (!uri) {
    emit({ type: "error", detail: "Bad SIP address" });
    return false;
  }

  ua = new UserAgent({
    uri,
    transportOptions: { server: creds.wss_url },
    authorizationUsername: creds.extension,
    authorizationPassword: creds.password,
    // Opus everywhere; Safari and Chrome both negotiate it against Asterisk.
    sessionDescriptionHandlerFactory: sdhFactory,
    sessionDescriptionHandlerFactoryOptions: {
      constraints: { audio: true, video: false },
      peerConnectionConfiguration: {
        iceServers: creds.ice_servers || [{ urls: "stun:stun.l.google.com:19302" }],
        // Safari has been happiest on the default bundle policy; do not force
        // max-bundle here, it breaks renegotiation on older versions.
      },
    },
    delegate: {
      onInvite: (invitation) => {
        // A LISTEN leg, not a call. Asterisk dials the staff member back so they
        // can hear a call in progress — pressing Listen WAS the consent, so
        // waiting for a second Accept just leaves the invite ringing until it
        // times out. That is why Listen did nothing: monitor_started fired, the
        // INVITE arrived, and nobody was ever going to answer it.
        if (expectingMonitor) {
          expectingMonitor = false;
          monitor = invitation;
          primeAudio();
          invitation
            .accept({ sessionDescriptionHandlerOptions: { constraints: { audio: true, video: false } } })
            .then(() => {
              attachRemote(invitation);
              emit({ type: "monitoring" });
            })
            .catch((err) => emit({ type: "error", detail: `Listen failed: ${err?.message || err}` }));
          invitation.stateChange.addListener((state) => {
            if (state === SIP?.SessionState?.Terminated && monitor === invitation) {
              monitor = null;
              emit({ type: "monitor_ended" });
            }
          });
          return;
        }
        incoming = invitation;
        attachRemote(invitation);
        invitation.stateChange.addListener((state) => {
          if (state === SIP.SessionState.Terminated && incoming === invitation) {
            incoming = null;
            emit({ type: "ended" });
          }
        });
        emit({
          type: "ringing",
          from: invitation.remoteIdentity?.uri?.user || "",
        });
      },
    },
  });

  ua.transport.stateChange.addListener((state) =>
    emit({ type: "transport", state }),
  );

  try {
    await ua.start();
    registerer = new Registerer(ua);
    registerer.stateChange.addListener((state) => emit({ type: "register", state }));
    await registerer.register();
    emit({ type: "connected" });
    return true;
  } catch (err) {
    emit({ type: "error", detail: String(err?.message || err) });
    ua = null;
    return false;
  }
}

export async function disconnect() {
  try {
    await registerer?.unregister();
  } catch {
    /* already gone */
  }
  try {
    await ua?.stop();
  } catch {
    /* already stopped */
  }
  ua = null;
  registerer = null;
  incoming = null;
}

/**
 * Place a call FROM this browser — the second half of testing without a softphone.
 *
 * With one forwarded port there is room for the TURN relay and nothing else, so
 * there is no SIP port a phone app could register on. There does not need to be:
 * this browser is already registered over the websocket that rides the existing
 * 443, so it can dial as easily as it can answer. Open the app on a second device
 * (or a second profile), dial 9 + a number, and that device IS the customer while
 * the first rings as staff — full two-way audio, one port.
 */
export async function dial(target) {
  if (!ua) throw new Error("Softphone is not registered");
  const { Inviter, SessionState, UserAgent } = await lib();
  const uri = UserAgent.makeURI(`sip:${target}@${ua.configuration.uri.host}`);
  if (!uri) throw new Error(`Cannot dial ${target}`);

  primeAudio();
  const inviter = new Inviter(ua, uri, {
    sessionDescriptionHandlerOptions: { constraints: { audio: true, video: false } },
  });
  outgoing = inviter;
  inviter.stateChange.addListener((state) => {
    if (state === SessionState.Established) attachRemote(inviter);
    if (state === SessionState.Terminated && outgoing === inviter) {
      outgoing = null;
      emit({ type: "ended" });
    }
  });
  await inviter.invite();
  emit({ type: "dialing", target });
  return true;
}

/** Hang up a call this browser placed. */
export async function hangupOutgoing() {
  const { SessionState } = await lib();
  try {
    if (outgoing?.state === SessionState.Established) await outgoing.bye();
    else await outgoing?.cancel();
  } catch {
    /* already gone */
  }
  outgoing = null;
}

export function isDialing() {
  return !!outgoing;
}

/**
 * Arm auto-accept for the listen-in leg Asterisk is about to dial.
 * Called immediately BEFORE asking the server to start monitoring, so the INVITE
 * never arrives to an unarmed client.
 */
export function expectMonitor() {
  expectingMonitor = true;
  primeAudio();
  // If the leg never arrives, stop treating the next real call as a monitor.
  setTimeout(() => {
    expectingMonitor = false;
  }, 20000);
}

export async function stopMonitor() {
  try {
    await monitor?.bye();
  } catch {
    /* already gone */
  }
  monitor = null;
  expectingMonitor = false;
}

/** Live audio diagnostics — turns "I hear nothing" into a number. */
export async function audioStats() {
  const session = monitor || incoming || outgoing;
  const pc = session?.sessionDescriptionHandler?.peerConnection;
  if (!pc) return { state: "no session" };
  const out = {
    state: pc.connectionState,
    ice: pc.iceConnectionState,
    remoteTracks: (pc.getReceivers?.() || []).filter((r) => r.track).length,
    bytesReceived: 0,
    packetsReceived: 0,
    element: audioEl ? (audioEl.paused ? "paused" : "playing") : "none",
  };
  try {
    const stats = await pc.getStats();
    stats.forEach((r) => {
      if (r.type === "inbound-rtp" && r.kind === "audio") {
        out.bytesReceived = r.bytesReceived || 0;
        out.packetsReceived = r.packetsReceived || 0;
      }
    });
  } catch {
    /* stats unavailable */
  }
  return out;
}

/** Accept the ringing INVITE. Only ever called after the SERVER said we won. */
export async function accept() {
  if (!incoming) return false;
  primeAudio();
  await incoming.accept({
    sessionDescriptionHandlerOptions: { constraints: { audio: true, video: false } },
  });
  attachRemote(incoming);
  emit({ type: "answered" });
  return true;
}

/** Reject the ringing INVITE — used by the devices that LOST the race. */
export async function reject() {
  try {
    await incoming?.reject();
  } catch {
    /* it may already be gone, which is the same outcome */
  }
  incoming = null;
}

export async function hangup() {
  if (!incoming) return;
  try {
    if (incoming.state === SIP?.SessionState?.Established) await incoming.bye();
    else await incoming.reject();
  } catch {
    /* nothing to hang up */
  }
  incoming = null;
}

/** Mute this side only. The caller keeps hearing the room fall silent, not a drop. */
export function setMuted(muted) {
  const pc = (monitor || incoming || outgoing)?.sessionDescriptionHandler?.peerConnection;
  pc?.getSenders?.().forEach((sender) => {
    if (sender.track?.kind === "audio") sender.track.enabled = !muted;
  });
}

export function isRinging() {
  return !!incoming && incoming.state !== SIP?.SessionState?.Established;
}

export function isConnected() {
  return !!ua && ua.transport?.state === "Connected";
}
