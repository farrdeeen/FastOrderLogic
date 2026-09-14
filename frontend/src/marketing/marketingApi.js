// src/marketing/marketingApi.js
// API surface for the marketing agent suite. Thin wrappers over the shared
// authenticated axios instance — every call hits the super-admin-only /marketing
// router. Mirrors the shape of reels/reelsApi.js.

import api from "../api/axiosInstance";

// ── Config + agents ───────────────────────────────────────────────────────────

export async function getMarketingConfig() {
  const { data } = await api.get("/marketing/config");
  return data;
}

export async function listAgents() {
  const { data } = await api.get("/marketing/agents");
  return data.agents || [];
}

export async function updateAgent(agentId, patch) {
  const { data } = await api.put(`/marketing/agents/${agentId}`, patch);
  return data.config;
}

export async function resetAgent(agentId) {
  const { data } = await api.post(`/marketing/agents/${agentId}/reset`);
  return data.config;
}

// `productIds` narrows the task to specific catalogue items. Only the ids travel:
// the server re-reads the name, price and image itself, so the agent's facts come
// from the catalogue rather than from whatever the browser happened to be showing.
export async function runAgent(agentId, instruction, runNow = false, productIds = []) {
  const { data } = await api.post(`/marketing/agents/${agentId}/run`, {
    instruction,
    run_now: runNow,
    product_ids: productIds,
  });
  return data;
}

export async function runDailyReview() {
  const { data } = await api.post("/marketing/manager/run-daily");
  return data;
}

export async function listModels() {
  const { data } = await api.get("/marketing/models");
  return data.models || [];
}

// The catalogue the agents themselves see — same server-side query as their
// list_products tool, so a product that can be picked here can always be found
// by the agent it is handed to.
// ── Live board updates ────────────────────────────────────────────────────────
// The socket carries only a version number, so it is unauthenticated (same as the
// orders and wholesale-price hubs). Clients refetch through the authenticated
// endpoints below.

export function getMarketingWsUrl() {
  const base = api.defaults.baseURL || window.location.origin;
  const url = new URL(base, window.location.origin);
  const rootPath = url.pathname.replace(/\/$/, "");
  url.pathname = `${rootPath}/marketing/ws`;
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.search = "";
  return url.toString();
}

// Fallback for clients whose websocket cannot connect — which is every client
// until the Apache vhost gets a ProxyPass for /api/marketing/ws.
export async function getMarketingVersion() {
  const { data } = await api.get("/marketing/version");
  return data.version ?? 0;
}

export async function listProducts(query = "", limit = 24) {
  const { data } = await api.get("/marketing/products", {
    params: { query, limit },
  });
  return data.products || [];
}

// ── Wallet ────────────────────────────────────────────────────────────────────

export async function getWallet(days = 30) {
  const { data } = await api.get("/marketing/wallet", { params: { days } });
  return data;
}

export async function updateWallet(patch) {
  const { data } = await api.put("/marketing/wallet", patch);
  return data;
}

// ── The board ─────────────────────────────────────────────────────────────────

export async function listWork(params = {}) {
  const { data } = await api.get("/marketing/work", { params });
  return data;
}

export async function getWork(workId) {
  const { data } = await api.get(`/marketing/work/${workId}`);
  return data;
}

export async function approveWork(workId) {
  const { data } = await api.post(`/marketing/work/${workId}/approve`);
  return data;
}

// Caption editing, only while the item is still awaiting approval — after that
// it is on its way to a real audience.
export async function updateCaption(workId, caption, language) {
  const { data } = await api.put(`/marketing/work/${workId}/caption`, {
    caption,
    language,
  });
  return data;
}

export async function translateCaption(text, language) {
  const { data } = await api.post("/marketing/caption/translate", {
    text,
    language,
  });
  return data;
}

export async function getCaptionLanguages() {
  const { data } = await api.get("/marketing/caption/languages");
  return data.languages || [];
}

// The instruction a creative will be rendered from. Readable at any time;
// writable only while it is still pending, which is also the only moment
// editing it changes anything — after approval the picture is already being made.
export async function getImagePrompt(workId) {
  const { data } = await api.get(`/marketing/work/${workId}/image-prompt`);
  return data;
}

export async function updateImagePrompt(workId, prompt) {
  const { data } = await api.put(`/marketing/work/${workId}/image-prompt`, {
    prompt,
  });
  return data;
}

// Change a proposed campaign before authorising its budget. Only while it is
// still pending — after that the campaign may already exist at the ad platform.
export async function updateCampaign(workId, patch) {
  const { data } = await api.put(`/marketing/work/${workId}/campaign`, patch);
  return data;
}

export async function rejectWork(workId, reason) {
  const { data } = await api.post(`/marketing/work/${workId}/reject`, { reason });
  return data;
}

// ── Connections ───────────────────────────────────────────────────────────────

export async function listConnections(kind) {
  const { data } = await api.get("/marketing/connections", {
    params: kind ? { kind } : {},
  });
  return data.connections || [];
}

export async function getConnectionKinds() {
  const { data } = await api.get("/marketing/connections/kinds");
  return data;
}

export async function saveConnection(payload) {
  const { data } = await api.post("/marketing/connections", payload);
  return data.connection;
}

export async function testConnection(connectionId) {
  const { data } = await api.post(`/marketing/connections/${connectionId}/test`);
  return data;
}

export async function setConnectionLive(connectionId, live) {
  const { data } = await api.post(`/marketing/connections/${connectionId}/live`, {
    live,
  });
  return data.connection;
}

export async function deleteConnection(connectionId) {
  const { data } = await api.delete(`/marketing/connections/${connectionId}`);
  return data;
}

// ── WhatsApp templates (the WhatsApp Templates tab) ───────────────────────────

export async function listWaTemplates(all = true) {
  const { data } = await api.get("/marketing/whatsapp/templates", {
    params: all ? { all: 1 } : {},
  });
  return data.templates || [];
}

export async function createWaTemplate(spec) {
  const { data } = await api.post("/marketing/whatsapp/templates", spec, {
    // A media header sample is downloaded and re-uploaded to Meta first.
    timeout: 120000,
  });
  return data;
}

export async function previewWaAudience(sql) {
  const { data } = await api.post("/marketing/whatsapp/audience/preview", { sql });
  return data;
}

export async function sendWaTemplate(payload) {
  const { data } = await api.post("/marketing/whatsapp/send", payload);
  return data;
}

export async function listWaSends(limit = 20) {
  const { data } = await api.get("/marketing/whatsapp/sends", { params: { limit } });
  return data.jobs || [];
}

export async function cancelWaSend(jobId) {
  const { data } = await api.post(`/marketing/whatsapp/sends/${jobId}/cancel`);
  return data;
}

// ── IndiaMART leads ───────────────────────────────────────────────────────────
// A separate router (/indiamart) rather than /marketing, because these are
// inbound enquiries rather than anything the agents produce — but the same page
// permission gates both, so the tab lives beside them.

// Same list as listProducts, through the IndiaMART router's admin gate rather
// than the marketing page's — an admin working leads has no `marketing` access.
export async function listIndiamartProducts(query = "", limit = 24) {
  const { data } = await api.get("/indiamart/products", {
    params: { query, limit },
  });
  return data.products || [];
}

export async function getIndiamartStatus() {
  const { data } = await api.get("/indiamart/status");
  return data;
}

export async function listIndiamartLeads(params = {}) {
  const { data } = await api.get("/indiamart/leads", { params });
  return data;
}

export async function getIndiamartLead(leadId) {
  const { data } = await api.get(`/indiamart/leads/${leadId}`);
  return data.lead;
}

export async function updateIndiamartLead(leadId, patch) {
  const { data } = await api.put(`/indiamart/leads/${leadId}`, patch);
  return data.lead;
}

// The dial itself is a tel: link in the browser; this records that it happened,
// which is what keeps the table a worklist rather than a list.
export async function logIndiamartCall(leadId) {
  const { data } = await api.post(`/indiamart/leads/${leadId}/call`);
  return data.lead;
}

// Only the product id travels. The server re-reads the name, price, photo and
// store page from the catalogue, so the customer is quoted the store's price
// rather than whatever this tab happened to be showing.
export async function sendIndiamartWhatsapp(leadId, productId) {
  const { data } = await api.post(`/indiamart/leads/${leadId}/whatsapp`, {
    product_id: productId,
  });
  return data;
}

export async function syncIndiamartNow(days) {
  const { data } = await api.post("/indiamart/sync", null, {
    params: days ? { days } : {},
  });
  return data;
}

export const LEAD_STATUS_LABELS = {
  new: "New",
  contacted: "Contacted",
  qualified: "Qualified",
  won: "Won",
  lost: "Lost",
};

export function leadStatusColor(status) {
  if (status === "won") return "success";
  if (status === "lost") return "default";
  if (status === "qualified") return "info";
  if (status === "contacted") return "primary";
  return "warning"; // 'new' — the one that needs somebody to act
}

// ── Display helpers ───────────────────────────────────────────────────────────

export const AUTONOMY_LABELS = {
  approve: "Needs approval",
  auto: "Autonomous",
  off: "Switched off",
};

export const AUTONOMY_HELP = {
  approve:
    "Everything this agent creates, schedules or launches is held for you to sign off. Nothing is published or charged without you.",
  auto: "This agent acts on its own, within its daily cap and the wallet ceiling. You see what it did afterwards.",
  off: "This agent does not run at all.",
};

export const STATUS_LABELS = {
  draft: "Draft",
  queued: "Queued",
  pending_approval: "Needs approval",
  approved: "Approved",
  scheduled: "Scheduled",
  running: "Running",
  done: "Done",
  failed: "Failed",
  rejected: "Rejected",
};

export const KIND_LABELS = {
  task: "Task",
  creative: "Creative",
  post: "Post",
  campaign: "Campaign",
  metric: "Metric",
  report: "Report",
};

export function statusColor(status) {
  if (status === "done" || status === "approved") return "success";
  if (status === "failed" || status === "rejected") return "error";
  if (status === "pending_approval") return "warning";
  if (status === "running") return "info";
  return "default";
}

export function rupees(value) {
  const n = Number(value || 0);
  return `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

// ── Ads & insights (phase 4) ──────────────────────────────────────────────────

export async function getRoas(days = 30) {
  const { data } = await api.get("/marketing/roas", { params: { days } });
  return data;
}

// Account-level Meta/Google performance. Available before any campaign of ours
// exists, which is when a budget is hardest to justify.
export async function getAdMetrics(days = 30) {
  const { data } = await api.get("/marketing/ads/metrics", { params: { days } });
  return data;
}

export async function refreshInsights(days = 7) {
  const { data } = await api.post("/marketing/insights/refresh", null, {
    params: { days },
  });
  return data;
}

export async function getWhatsappTemplates() {
  const { data } = await api.get("/marketing/whatsapp/templates");
  return data;
}

// Backend media URLs come back root-relative (/media/...) unless a public base
// is configured; prefix the API origin so <img>/<video> can load them. Mirrors
// resolveMediaUrl in reels/reelsApi.js.
const API_BASE = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

export function resolveMediaUrl(url) {
  if (!url) return "";
  if (/^(blob:|data:)/i.test(url)) return url;
  if (/^https?:\/\//i.test(url)) return url;
  const base = API_BASE || window.location.origin;
  return `${base}${url.startsWith("/") ? "" : "/"}${url}`;
}

export const PLATFORM_LABELS = {
  instagram: "Instagram",
  facebook: "Facebook",
  youtube: "YouTube",
  whatsapp: "WhatsApp",
};

// ── OAuth (Facebook Login for Business) ───────────────────────────────────────
// The browser never sees the app secret or the code→token exchange; it only gets
// a dialog URL to navigate to, and later a ?fb= flag on the way back.

export async function getFacebookOauthStatus() {
  const { data } = await api.get("/marketing/oauth/facebook/status");
  return data;
}

export async function startFacebookOauth() {
  const { data } = await api.get("/marketing/oauth/facebook/start");
  return data;
}

// Reads the ?fb=… the backend appends when it redirects the browser back, and
// strips it from the URL so a refresh doesn't replay the banner.
export function consumeOauthResult() {
  if (typeof window === "undefined") return null;
  const params = new URLSearchParams(window.location.search);
  // Both providers redirect back the same way, under their own flag, so the
  // Connections tab handles one shape rather than two.
  const provider = params.get("fb") ? "facebook" : params.get("google") ? "google" : null;
  if (!provider) return null;
  const status = params.get(provider === "facebook" ? "fb" : "google");
  const result = {
    provider,
    status,
    pages: Number(params.get("pages") || 0),
    reason: params.get("reason") || "",
  };
  params.delete("fb");
  params.delete("google");
  params.delete("pages");
  params.delete("reason");
  const qs = params.toString();
  window.history.replaceState(
    {},
    "",
    window.location.pathname + (qs ? `?${qs}` : "") + window.location.hash,
  );
  return result;
}

// ── Manual posting (Compose tab) ──────────────────────────────────────────────

export async function getComposeTargets() {
  const { data } = await api.get("/marketing/compose/targets");
  return data;
}

export async function uploadComposeMedia(file, onProgress) {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/marketing/compose/upload", form, {
    headers: { "Content-Type": "multipart/form-data" },
    onUploadProgress: (e) => {
      if (onProgress && e.total) onProgress(Math.round((e.loaded / e.total) * 100));
    },
  });
  return data;
}

export async function publishNow(payload) {
  const { data } = await api.post("/marketing/compose/publish", payload);
  return data;
}

// ── Meta Ads / Google one-click connect ───────────────────────────────────────

export async function startFacebookOauthFor(purpose) {
  const { data } = await api.get("/marketing/oauth/facebook/start", {
    params: { purpose },
  });
  return data;
}

export async function getGoogleOauthStatus() {
  const { data } = await api.get("/marketing/oauth/google/status");
  return data;
}

export async function saveGoogleCredentials(clientId, clientSecret) {
  const { data } = await api.post("/marketing/oauth/google/credentials", {
    client_id: clientId,
    client_secret: clientSecret,
  });
  return data;
}

export async function startGoogleOauth(purpose) {
  const { data } = await api.get("/marketing/oauth/google/start", {
    params: { purpose },
  });
  return data;
}
