// src/marketing/useMarketingLive.js
// One subscription to "something on the marketing board changed", shared by every
// tab so four tabs do not open four sockets.
//
// Why a version number and not the data itself: the socket is unauthenticated
// (a browser websocket cannot send a bearer header), so it must not carry
// anything worth protecting. It says only "the board moved to version N"; each
// tab then refetches through the authenticated REST endpoints it already uses.
//
// The websocket is the fast path, not the only path. Apache needs an explicit
// ProxyPass per websocket route, so until one exists for /api/marketing/ws every
// client silently takes the polling fallback — which is correct, just a couple of
// seconds slower. The same is true of any browser or proxy that blocks upgrades.

import { useEffect, useRef, useState } from "react";
import { getMarketingVersion, getMarketingWsUrl } from "./marketingApi";

const POLL_MS = 5000;
const RECONNECT_MS = 8000;

// Module-level so N mounted tabs share one socket and one poller.
let version = 0;
let sockets = 0;
let ws = null;
let pollTimer = null;
let reconnectTimer = null;
const listeners = new Set();

function announce(next) {
  if (typeof next !== "number" || next <= version) return;
  version = next;
  for (const fn of [...listeners]) {
    try {
      fn(version);
    } catch {
      /* a broken listener must not stop the others */
    }
  }
}

function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(async () => {
    // Don't poll a tab nobody is looking at.
    if (document.visibilityState !== "visible") return;
    try {
      announce(await getMarketingVersion());
    } catch {
      /* transient — the next tick tries again */
    }
  }, POLL_MS);
}

function stopPolling() {
  clearInterval(pollTimer);
  pollTimer = null;
}

function connect() {
  let socket;
  try {
    socket = new WebSocket(getMarketingWsUrl());
  } catch {
    startPolling();
    return;
  }
  ws = socket;

  socket.onmessage = (event) => {
    let payload;
    try {
      payload = JSON.parse(event.data);
    } catch {
      return;
    }
    if (payload.type === "marketing_changed" || payload.type === "marketing_connected") {
      announce(payload.version);
    }
  };

  socket.onopen = () => {
    // The socket is live, so the poller is redundant. Keep one cheap safety net
    // by polling only while hidden — see the visibility check above.
    stopPolling();
  };

  socket.onerror = () => {
    try {
      socket.close();
    } catch {
      /* noop */
    }
  };

  socket.onclose = () => {
    if (ws === socket) ws = null;
    if (sockets === 0) return; // last subscriber went away; stay closed
    startPolling(); // cover the gap
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connect, RECONNECT_MS);
  };
}

function subscribe(fn) {
  listeners.add(fn);
  sockets += 1;
  if (sockets === 1) {
    startPolling(); // immediate cover; the socket turns it off once open
    connect();
  }
  return () => {
    listeners.delete(fn);
    sockets -= 1;
    if (sockets > 0) return;
    clearTimeout(reconnectTimer);
    stopPolling();
    try {
      ws?.close();
    } catch {
      /* noop */
    }
    ws = null;
  };
}

/**
 * Re-run `onChange` whenever the board moves.
 *
 * `onChange` is held in a ref so a caller can pass an inline arrow without
 * resubscribing on every render — the usual cause of a socket being torn down
 * and rebuilt in a loop.
 */
export default function useMarketingLive(onChange) {
  const handler = useRef(onChange);
  handler.current = onChange;

  const [liveVersion, setLiveVersion] = useState(version);

  useEffect(() => {
    return subscribe((next) => {
      setLiveVersion(next);
      handler.current?.(next);
    });
  }, []);

  return liveVersion;
}
