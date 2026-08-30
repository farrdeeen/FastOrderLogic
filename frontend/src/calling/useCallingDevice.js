// src/calling/useCallingDevice.js
// This browser AS A CALLING DEVICE: its id, its presence with the server, and its
// SIP registration. One refcounted singleton, the same shape as useCallingLive.
//
// WHY IT IS NOT INSIDE CallingPage ANY MORE
//   The ring bar is sitewide, so a call can now be accepted from the dashboard.
//   Two things made that a lie while this lived on the Calling page:
//     • _begin_human_ring only rings devices that are AVAILABLE and heartbeating
//       (store.available_devices()), so a browser that stopped heartbeating the
//       moment you left the page was never rung at all.
//     • Accepting is worth nothing without the SIP leg the audio arrives on, and
//       that registration died with the page too.
//   Hoisting both here keeps exactly one registration and one heartbeat alive for
//   as long as anything is subscribed, whichever page that happens to be.
//
// The MICROPHONE is deliberately NOT acquired here. Holding a live input stream
// for every manager sitting on the dashboard would light the browser's recording
// indicator all day; the Calling page still asks for it (grantAll), and
// softphone.accept() re-acquires it from inside the Accept click, which is the
// gesture iOS insists on.

import { useEffect, useState } from "react";
import * as softphone from "./softphone";
import { ensureNotifications } from "./permissions";
import {
  deviceId, getWebrtcCredentials, heartbeat, registerDevice, unregisterDevice,
} from "./callingApi";
import {
  registerChatNotificationWorker, ensureChatPushSubscription,
} from "../chat/pushNotifications";

const HEARTBEAT_MS = 15000;

let snapshot = { phone: { state: "idle", detail: "", extension: "" }, available: true };
let staffName = "";
let subscribers = 0;
let offSoftphone = null;
let timer = null;
let primeHandler = null;
const listeners = new Set();

function emit(patch) {
  snapshot = { ...snapshot, ...patch };
  for (const fn of [...listeners]) {
    try {
      fn(snapshot);
    } catch {
      /* one broken listener must not stop the others */
    }
  }
}

function presencePayload() {
  return {
    device_id: deviceId(),
    device_type: "web",
    platform: navigator.userAgent.slice(0, 110),
    staff_name: staffName,
    status: snapshot.available ? "AVAILABLE" : "ONLINE",
  };
}

/** Availability is shared: the switch is on the Calling page, the consequence is
 *  sitewide, so it cannot be one component's useState. */
export function setAvailable(next) {
  emit({ available: !!next });
  heartbeat(presencePayload()).catch(() => {});
}

const leave = () => unregisterDevice(deviceId()).catch(() => {});

function start() {
  // Presence. Register once, then heartbeat — a browser that closes stops
  // heartbeating and drops out of the ring list on the server's own timer, so a
  // crashed tab can never swallow a call.
  registerDevice(presencePayload()).catch(() => {});
  timer = setInterval(() => heartbeat(presencePayload()).catch(() => {}), HEARTBEAT_MS);
  window.addEventListener("pagehide", leave);

  // Softphone. Silently inert until an admin has configured WebRTC and this staff
  // member has an extension, so nothing here affects test mode.
  offSoftphone = softphone.onSoftphone((e) => {
    if (e.type === "connected") emit({ phone: { ...snapshot.phone, state: "registered", detail: "" } });
    else if (e.type === "error") emit({ phone: { ...snapshot.phone, state: "error", detail: e.detail } });
    else if (e.type === "audio_blocked")
      emit({ phone: { ...snapshot.phone, state: "registered", detail: "Tap anywhere to allow audio" } });
  });
  getWebrtcCredentials()
    .then((creds) => {
      if (!creds.configured) {
        emit({ phone: { state: "off", detail: creds.reason || "", extension: "" } });
        return undefined;
      }
      emit({ phone: { state: "connecting", detail: "", extension: creds.extension } });
      return softphone.connect(creds);
    })
    .catch(() => emit({ phone: { state: "off", detail: "", extension: "" } }));

  // Safari blocks playback until a gesture; arm it on the first click anywhere.
  // Notifications ride the same gesture because iOS rejects a bare request
  // outside one, silently.
  primeHandler = async () => {
    softphone.primeAudio();
    await ensureNotifications();
    try {
      await registerChatNotificationWorker();
      await ensureChatPushSubscription({ prompt: false });
    } catch {
      /* push is a bonus; the in-tab ring still works without it */
    }
  };
  window.addEventListener("pointerdown", primeHandler, { once: true });
}

function stop() {
  clearInterval(timer);
  timer = null;
  window.removeEventListener("pagehide", leave);
  if (primeHandler) window.removeEventListener("pointerdown", primeHandler);
  primeHandler = null;
  offSoftphone?.();
  offSoftphone = null;
  leave();
  softphone.disconnect();
  emit({ phone: { state: "idle", detail: "", extension: "" } });
}

/** @param {string} [name] the signed-in staff member's name, if the caller knows it. */
export default function useCallingDevice(name = "") {
  const [state, setState] = useState(snapshot);

  useEffect(() => {
    listeners.add(setState);
    subscribers += 1;
    if (subscribers === 1) start();
    setState(snapshot);
    return () => {
      listeners.delete(setState);
      subscribers -= 1;
      if (subscribers === 0) stop();
    };
  }, []);

  // Whoever knows the name tells the server; the rest mount without one.
  useEffect(() => {
    if (!name || name === staffName) return;
    staffName = name;
    registerDevice(presencePayload()).catch(() => {});
  }, [name]);

  return { ...state, deviceId: deviceId(), setAvailable };
}
