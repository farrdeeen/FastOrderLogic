// src/calling/useCallingLive.js
// One shared subscription to "something on a call changed", so five tabs do not
// open five sockets. Same design as marketing/useMarketingLive.js — see the notes
// there; the short version is that the socket is an accelerator and the poller is
// the thing that makes it correct.
//
// The poll interval is faster than marketing's (2s vs 5s) because this drives a
// live conversation and a ringing phone, not a work board.

import { useEffect, useRef, useState } from "react";
import { getCallingVersion, getCallingWsUrl } from "./callingApi";

const POLL_MS = 2000;
const RECONNECT_MS = 6000;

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
    // A ringing phone must still be noticed in a background tab, so unlike the
    // marketing poller this one does not skip while hidden.
    try {
      announce(await getCallingVersion());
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
    socket = new WebSocket(getCallingWsUrl());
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
    if (payload.type === "calling_changed" || payload.type === "calling_connected") {
      announce(payload.version);
    }
  };

  socket.onopen = () => stopPolling();

  socket.onerror = () => {
    try {
      socket.close();
    } catch {
      /* noop */
    }
  };

  socket.onclose = () => {
    if (ws === socket) ws = null;
    if (sockets === 0) return;
    startPolling();
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connect, RECONNECT_MS);
  };
}

function subscribe(fn) {
  listeners.add(fn);
  sockets += 1;
  if (sockets === 1) {
    startPolling();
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

export default function useCallingLive(onChange) {
  const handler = useRef(onChange);
  handler.current = onChange;
  const [liveVersion, setLiveVersion] = useState(version);

  useEffect(
    () =>
      subscribe((next) => {
        setLiveVersion(next);
        handler.current?.(next);
      }),
    [],
  );

  return liveVersion;
}
