// src/knowledge/brainMapApi.js
// Client for the Brain-Map graph: the whole-brain topology aggregator plus the
// editable Layer-1 "core rules" store. Everything else the graph edits (products,
// FAQ, team answers, gaps, training doc, documents) reuses ./knowledgeApi.js.

import api from "../api/axiosInstance";

// One-shot topology: regions + counts + relations + retrieval config + customer
// rules. Powers the home brain graph in a single request.
export async function fetchBrainMap() {
  const res = await api.get("/knowledge/brain-map");
  return res.data || {};
}

// The LIVE system prompt, layer by layer — what the next customer message will
// actually be answered with (not a reconstruction). Use it to confirm an edit made
// in this UI really reached the bot.
export async function fetchEffectivePrompt() {
  const res = await api.get("/knowledge/brain-map/prompt");
  return res.data || { layers: [] };
}

// Run one customer message through the REAL retrieval and get back every memory it
// considered, which ones reach the prompt, and why the rest were dropped.
export async function traceQuestion(q, productHint = "") {
  const res = await api.post("/knowledge/brain-map/trace", { q, product_hint: productHint || null });
  return res.data || {};
}

// ── Brain settings (retrieval sizes + customer-tag thresholds) ────────────────

export async function fetchBrainSettings() {
  const res = await api.get("/knowledge/brain-settings");
  return res.data || { fields: [], settings: {} };
}

// Partial patch — only send the keys that changed. `{ reset: true }` restores every
// knob to its default.
export async function saveBrainSettings(settings) {
  const res = await api.put("/knowledge/brain-settings", { settings });
  return res.data;
}

export async function resetBrainSettings() {
  const res = await api.put("/knowledge/brain-settings", { reset: true });
  return res.data;
}

// ── Core rules (editable hardcoded Layer-1 blocks) ────────────────────────────

export async function fetchCoreRules() {
  const res = await api.get("/knowledge/core-rules");
  return res.data || { blocks: [] };
}

// Edit a rule's text and/or toggle it on/off. Pass text="" to clear a text
// override (revert the text to default) while keeping the enabled flag.
export async function updateCoreRule(blockId, { text, enabled } = {}) {
  const body = {};
  if (text !== undefined) body.text = text;
  if (enabled !== undefined) body.enabled = enabled;
  const res = await api.put(`/knowledge/core-rules/${encodeURIComponent(blockId)}`, body);
  return res.data;
}

export async function resetCoreRule(blockId) {
  const res = await api.post(`/knowledge/core-rules/${encodeURIComponent(blockId)}/reset`);
  return res.data;
}

// Add a brand-new admin-authored rule to a branch. It is appended after that
// branch's built-in blocks, so it becomes the last instruction Aria reads there.
// `group` comes from the region's `addable_group` (the server rejects anything
// else); omitting it files the rule under the always-on core prompt.
export async function createCoreRule(title, text, group) {
  const res = await api.post("/knowledge/core-rules", { title, text, ...(group ? { group } : {}) });
  return res.data;
}

// Delete an admin-authored rule. Built-in blocks can't be deleted (switch them
// off or reset them instead) — the server rejects those with a 400.
export async function deleteCoreRule(blockId) {
  const res = await api.delete(`/knowledge/core-rules/${encodeURIComponent(blockId)}`);
  return res.data;
}
