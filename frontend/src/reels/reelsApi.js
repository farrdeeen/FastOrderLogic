// src/reels/reelsApi.js
// API surface for the AI Product Reels feature. Thin wrappers over the shared
// authenticated axios instance — every call hits the super-admin-only /reels
// router on the backend.

import api from "../api/axiosInstance";

const API_BASE = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

// Backend media URLs come back root-relative (/media/...) unless a public base is
// configured; prefix the API origin so <video>/<img> can load them. Mirrors the
// resolver in marketing/marketingApi.js.
export function resolveMediaUrl(url) {
  if (!url) return "";
  if (/^(blob:|data:)/i.test(url)) return url;
  if (/^https?:\/\//i.test(url)) return url;
  const base = API_BASE || window.location.origin;
  const slash = url.startsWith("/") ? "" : "/";
  return `${base}${slash}${url}`;
}

// A save-to-disk URL for a finished reel. routes/media.py serves mp4 inline by
// default (so the <video> player works) and only forces a file-save dialog when
// asked with ?dl=1 — so the player and the download button need different URLs
// off the same path.
export function downloadUrl(mediaUrl, filename) {
  const base = resolveMediaUrl(mediaUrl);
  if (!base) return "";
  const sep = base.includes("?") ? "&" : "?";
  const name = (filename || "reel").replace(/[^\w.-]+/g, "_").slice(0, 60);
  return `${base}${sep}dl=1&filename=${encodeURIComponent(`${name}.mp4`)}`;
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

// Creates a DRAFT only — nothing is generated and nothing is spent until
// approveReel() is called. `productIds` pulls a picked catalogue product's own
// photos in as reference images, same as ContentTab's product picker; `photos`
// are extra uploaded screenshots. At least one of the two must add up to the
// server's minimum reference-photo count.
export async function createReel({
  title, script, narrationLanguage, videoQuality, productIds, prompt, photos,
}) {
  const form = new FormData();
  form.append("title", title || "");
  form.append("script", script || "");
  form.append("narration_language", narrationLanguage || "hi");
  form.append("video_quality", videoQuality || "720p");
  form.append("product_ids", JSON.stringify(productIds || []));
  form.append("prompt", prompt || "");
  (photos || []).forEach((f) => form.append("photos", f));
  const { data } = await api.post("/reels", form, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data;
}

// Edit the prompt/narration/language/quality while the reel is still a draft (or
// after needs_review/failed/ready, before re-approving). Any change re-opens the
// approval gate server-side.
export async function patchReel(reelId, patch) {
  const { data } = await api.patch(`/reels/${reelId}`, patch);
  return data;
}

// The spend trigger — generation starts only from here.
export async function approveReel(reelId) {
  const { data } = await api.post(`/reels/${reelId}/approve`);
  return data;
}

export async function rejectReel(reelId, reason) {
  const { data } = await api.post(`/reels/${reelId}/reject`, { reason: reason || null });
  return data;
}

// Human labels for the granular status values the pipeline writes, so the UI
// never shows a raw enum.
export const STATUS_LABELS = {
  pending_approval: "Waiting for your approval",
  pending: "Queued",
  generating: "Generating video",
  drift_check: "Checking product fidelity",
  assembling: "Finishing the video",
  compositing: "Applying text overlays",
  ready: "Ready",
  needs_review: "Needs review",
  failed: "Failed",
  halted: "Halted (spend limit)",
  rejected: "Rejected",
};

export function statusLabel(status) {
  return STATUS_LABELS[status] || status || "—";
}

// Terminal states a processing-screen poll should stop on. `compositing` is
// transient (overlay edit); `pending_approval`/`rejected` are reached directly,
// never mid-poll.
export function isTerminal(status) {
  return ["ready", "failed", "needs_review", "halted"].includes(status);
}
