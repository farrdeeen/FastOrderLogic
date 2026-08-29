// src/calling/callingApi.js
// API surface for the Calling module. Thin wrappers over the shared authenticated
// axios instance — same shape as marketing/marketingApi.js.

import api from "../api/axiosInstance";

// ── Live ──────────────────────────────────────────────────────────────────────

export async function getLive() {
  const { data } = await api.get("/calling/live");
  return data;
}

export async function startTestCall(scenario) {
  const { data } = await api.post("/calling/test-call", { scenario });
  return data;
}

// Places a REAL call through Asterisk that behaves exactly like a trunk call.
// Only the last mile is simulated — the part the SIM gateway supplies.
export async function simulateInbound(callerNumber) {
  const { data } = await api.post("/calling/simulate-inbound", {
    caller_number: callerNumber,
  });
  return data;
}

export async function answerWithAi(callId) {
  const { data } = await api.post(`/calling/calls/${callId}/answer-ai`);
  return data;
}

// One conversational turn. `speaker` is "customer" (the caller, simulated in test
// mode) or "staff" (a human who has taken the call over).
export async function say(callId, text, speaker = "customer") {
  const { data } = await api.post(`/calling/calls/${callId}/say`, { text, speaker });
  return data;
}

export async function listenToCall(callId, deviceId, whisper = false) {
  const { data } = await api.post(`/calling/calls/${callId}/listen`, {
    device_id: deviceId,
    whisper,
  });
  return data;
}

export async function requestHuman(callId, reason = "") {
  const { data } = await api.post(`/calling/calls/${callId}/request-human`, { reason });
  return data;
}

export async function answerCall(callId, deviceId) {
  const { data } = await api.post(`/calling/calls/${callId}/answer`, { device_id: deviceId });
  return data;
}

export async function silenceCall(callId, deviceId) {
  const { data } = await api.post(`/calling/calls/${callId}/silence`, { device_id: deviceId });
  return data;
}

export async function declineCall(callId, deviceId) {
  const { data } = await api.post(`/calling/calls/${callId}/decline`, { device_id: deviceId });
  return data;
}

export async function takeoverCall(callId, deviceId, reason = "") {
  const { data } = await api.post(`/calling/calls/${callId}/takeover`, {
    device_id: deviceId,
    reason,
  });
  return data;
}

export async function returnToAi(callId) {
  const { data } = await api.post(`/calling/calls/${callId}/return-to-ai`);
  return data;
}

export async function endCall(callId, reason = "hangup") {
  const { data } = await api.post(`/calling/calls/${callId}/end`, { reason });
  return data;
}

export async function getEvents(callId, after = 0) {
  const { data } = await api.get(`/calling/calls/${callId}/events`, { params: { after } });
  return data;
}

// ── History ───────────────────────────────────────────────────────────────────

export async function listCalls(filters = {}) {
  const params = Object.fromEntries(
    Object.entries(filters).filter(([, v]) => v !== "" && v !== null && v !== undefined),
  );
  const { data } = await api.get("/calling/calls", { params });
  return data.calls || [];
}

export async function getCall(callId) {
  const { data } = await api.get(`/calling/calls/${callId}`);
  return data;
}

// Recordings are NOT public URLs — the file lives outside the /media tree and this
// endpoint is behind the same page gate as everything else, so the browser has to
// fetch it with the bearer token and play it from a blob.
export async function getRecordingBlobUrl(callId) {
  const { data } = await api.get(`/calling/calls/${callId}/recording`, {
    responseType: "blob",
  });
  return URL.createObjectURL(data);
}

export async function uploadRecording(callId, blob, durationSeconds, extension = "webm") {
  const form = new FormData();
  // The extension tells the server what container it actually received, which is
  // what decides whether it needs converting for phones. See _to_portable_audio.
  form.append("file", blob, `recording.${extension}`);
  form.append("duration_seconds", String(Math.round(durationSeconds || 0)));
  const { data } = await api.post(`/calling/calls/${callId}/recording`, form);
  return data;
}

// ── Presence ──────────────────────────────────────────────────────────────────

export async function registerDevice(payload) {
  const { data } = await api.post("/calling/devices/register", payload);
  return data;
}

export async function heartbeat(payload) {
  const { data } = await api.post("/calling/devices/heartbeat", payload);
  return data;
}

export async function unregisterDevice(deviceId) {
  await api.post("/calling/devices/unregister", { device_id: deviceId });
}

// ── Browser softphone ─────────────────────────────────────────────────────────

export async function getWebrtcCredentials() {
  const { data } = await api.get("/calling/webrtc");
  return data;
}

export async function saveWebrtc(payload) {
  const { data } = await api.post("/calling/integrations/asterisk/webrtc", payload);
  return data;
}

// ── Agent, integrations, latency ──────────────────────────────────────────────

export async function getAgent() {
  const { data } = await api.get("/calling/agent");
  return data;
}

export async function saveAgent(patch) {
  const { data } = await api.put("/calling/agent", patch);
  return data.agent;
}

export async function getIntegrations() {
  const { data } = await api.get("/calling/integrations");
  return data;
}

export async function saveGateway(payload) {
  const { data } = await api.post("/calling/integrations/gateways", payload);
  return data;
}

export async function saveAsterisk(payload) {
  const { data } = await api.post("/calling/integrations/asterisk", payload);
  return data;
}

export async function saveExotel(payload) {
  const { data } = await api.post("/calling/integrations/exotel", payload);
  return data;
}

export async function deleteIntegration(id) {
  await api.delete(`/calling/integrations/${id}`);
}

export async function testIntegration(id) {
  const { data } = await api.post(`/calling/integrations/${id}/test`);
  return data;
}

export async function getLatency(days = 7) {
  const { data } = await api.get("/calling/latency", { params: { days } });
  return data;
}

// ── Live updates ──────────────────────────────────────────────────────────────
// The socket carries only a version number, so it is unauthenticated — same as
// the chat, orders and marketing hubs. Everything real is refetched through the
// authenticated endpoints above.

export function getCallingWsUrl() {
  const base = api.defaults.baseURL || window.location.origin;
  const url = new URL(base, window.location.origin);
  const rootPath = url.pathname.replace(/\/$/, "");
  url.pathname = `${rootPath}/calling/ws`;
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.search = "";
  return url.toString();
}

// Fallback for clients whose websocket cannot connect — which is every client
// until the Apache vhost (host AND VM) gets a ProxyPass for /api/calling/ws.
export async function getCallingVersion() {
  const { data } = await api.get("/calling/version");
  return data.version ?? 0;
}
