// src/calling/permissions.js
// One microphone grant and one notification grant per session, shared by
// everything that needs them.
//
// THE BUG THIS FIXES
//   Three separate things wanted the microphone — the recorder, SpeechRecognition
//   and the SIP session — and each called getUserMedia on its own. Every call is a
//   fresh permission decision to the browser, so staff were prompted again on each
//   call, and on an iOS home-screen PWA the prompt can be refused outright when it
//   does not follow a user gesture. One stream, acquired once from a real tap and
//   held for the session, is what makes the prompt appear exactly once.
//
// iOS HOME-SCREEN SPECIFICS
//   • A standalone PWA gets its own permission store, separate from Safari's — so
//     granting in Safari does NOT carry over, and the first launch from the icon
//     asks again. That is Apple's model, not a bug we can code around.
//   • getUserMedia in a standalone PWA needs iOS 16.4+; Notification/Push needs
//     16.4+ AND the app to have been added to the Home Screen.
//   • Both must be requested from inside a user gesture or they fail silently.

let micStream = null;
let micError = "";

/** True when the browser already holds a mic grant, so no prompt will appear. */
export async function micGranted() {
  try {
    const status = await navigator.permissions?.query({ name: "microphone" });
    return status?.state === "granted";
  } catch {
    // Safari has no Permissions API for microphone — treat unknown as "ask".
    return false;
  }
}

/**
 * The one shared microphone stream. Call from a user gesture the first time.
 * Every later caller gets the same live stream and no second prompt.
 */
export async function getMic() {
  if (micStream && micStream.getAudioTracks().some((t) => t.readyState === "live")) {
    return micStream;
  }
  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    micError = "";
    return micStream;
  } catch (err) {
    micError = err?.name === "NotAllowedError"
      ? "Microphone blocked. Allow it in your browser's site settings for this app."
      : String(err?.message || err);
    micStream = null;
    return null;
  }
}

export function micProblem() {
  return micError;
}

/** Release the shared stream — on sign-out or when leaving the Calling page. */
export function releaseMic() {
  micStream?.getTracks().forEach((t) => t.stop());
  micStream = null;
}

/**
 * Ask for notification permission once. Must be called from a user gesture on
 * iOS, where a bare request outside one is rejected without a prompt.
 */
export async function ensureNotifications() {
  if (!("Notification" in window)) return "unsupported";
  if (Notification.permission !== "default") return Notification.permission;
  try {
    return await Notification.requestPermission();
  } catch {
    return Notification.permission;
  }
}

export function isStandalone() {
  return (
    window.matchMedia?.("(display-mode: standalone)").matches ||
    window.navigator.standalone === true
  );
}

export function isIos() {
  return (
    /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
  );
}

/**
 * Everything a staff device needs before it can take a call, asked for together
 * on one tap. Returns what is still missing so the UI can say so precisely
 * instead of failing at the moment a call arrives.
 */
export async function grantAll() {
  const notification = await ensureNotifications();
  const stream = await getMic();
  return {
    mic: !!stream,
    micError,
    notification,
    ready: !!stream && notification === "granted",
    iosNeedsHomeScreen: isIos() && !isStandalone(),
  };
}
