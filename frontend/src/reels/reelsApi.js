// src/reels/reelsApi.js
// API surface for the AI Product Intro Video (reel) feature. Thin wrappers over
// the shared authenticated axios instance — every call hits the super-admin-only
// /reels router on the backend.

import api from "../api/axiosInstance";

const API_BASE = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

// Backend media URLs come back root-relative (/media/...) unless a public base is
// configured; prefix the API origin so <video>/<img> can load them. Mirrors the
// resolver in chat/ChatWindow.jsx.
export function resolveMediaUrl(url) {
  if (!url) return "";
  if (/^(blob:|data:)/i.test(url)) return url;
  if (/^https?:\/\//i.test(url)) return url;
  const base = API_BASE || window.location.origin;
  const slash = url.startsWith("/") ? "" : "/";
  return `${base}${slash}${url}`;
}

export async function getReelsConfig() {
  const { data } = await api.get("/reels/config");
  return data;
}

// ── Spend kill switch ─────────────────────────────────────────────────────────
export async function getKillSwitch() {
  const { data } = await api.get("/reels/kill-switch");
  return data;
}

export async function setKillSwitch({ kill_switch, spend_ceiling_inr, kill_reason } = {}) {
  const body = {};
  if (kill_switch != null) body.kill_switch = kill_switch;
  if (spend_ceiling_inr != null) body.spend_ceiling_inr = spend_ceiling_inr;
  if (kill_reason != null) body.kill_reason = kill_reason;
  const { data } = await api.post("/reels/kill-switch", body);
  return data;
}

// ── Text overlays + styles (zero-cost compositing layer) ──────────────────────
export async function listOverlays(reelId) {
  const { data } = await api.get(`/reels/${reelId}/text-overlays`);
  return data.overlays || [];
}

export async function addOverlay(reelId, body) {
  const { data } = await api.post(`/reels/${reelId}/text-overlays`, body);
  return data.overlays || [];
}

export async function updateOverlay(reelId, overlayId, body) {
  const { data } = await api.patch(`/reels/${reelId}/text-overlays/${overlayId}`, body);
  return data.overlays || [];
}

export async function deleteOverlay(reelId, overlayId) {
  const { data } = await api.delete(`/reels/${reelId}/text-overlays/${overlayId}`);
  return data;
}

export async function listStyles() {
  const { data } = await api.get("/reels/overlay-styles");
  return data.styles || [];
}

export async function createStyle(body) {
  const { data } = await api.post("/reels/overlay-styles", body);
  return data.styles || [];
}

export async function getMotionTemplates() {
  const { data } = await api.get("/reels/motion-templates");
  return data;
}

export async function listReels() {
  const { data } = await api.get("/reels");
  return data.reels || [];
}

export async function getReel(reelId) {
  const { data } = await api.get(`/reels/${reelId}`);
  return data;
}

export async function getReelStatus(reelId) {
  const { data } = await api.get(`/reels/${reelId}/status`);
  return data;
}

// segments: [{ file, template, flavor, scriptLine }]
export async function createReel({ title, script, segments }) {
  const form = new FormData();
  form.append("title", title || "");
  form.append("script", script || "");
  form.append("templates", JSON.stringify(segments.map((s) => s.template || "")));
  form.append("flavors", JSON.stringify(segments.map((s) => s.flavor || "")));
  form.append("script_lines", JSON.stringify(segments.map((s) => s.scriptLine || "")));
  segments.forEach((s) => form.append("photos", s.file));
  const { data } = await api.post("/reels", form, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data;
}

// Regenerate ONE segment. Optional new photo/template/flavor/scriptLine.
export async function regenerateSegment(reelId, segmentId, { template, flavor, scriptLine, file } = {}) {
  const form = new FormData();
  if (template != null) form.append("template", template);
  if (flavor != null) form.append("flavor", flavor);
  if (scriptLine != null) form.append("script_line", scriptLine);
  if (file) form.append("photo", file);
  const { data } = await api.post(
    `/reels/${reelId}/segments/${segmentId}/regenerate`,
    form,
    { headers: { "Content-Type": "multipart/form-data" } },
  );
  return data;
}

// Human labels for the granular per-segment / reel status values the pipeline
// writes, so the UI never shows a raw enum.
export const STATUS_LABELS = {
  pending: "Queued",
  generating: "Generating video",
  drift_check: "Checking product fidelity",
  tts: "Adding Hindi voiceover",
  muxing: "Merging audio",
  assembling: "Assembling reel",
  compositing: "Applying text overlays",
  ready: "Ready",
  needs_review: "Needs review",
  failed: "Failed",
  halted: "Halted (spend limit)",
};

export function statusLabel(status) {
  return STATUS_LABELS[status] || status || "—";
}

// Terminal reel states (stop polling). `compositing` is transient (overlay edit).
export function isTerminal(status) {
  return ["ready", "failed", "needs_review", "halted"].includes(status);
}
