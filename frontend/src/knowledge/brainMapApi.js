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

// Add a brand-new admin-authored rule. It is appended after the built-in blocks,
// so it becomes the last instruction in Aria's prompt.
export async function createCoreRule(title, text) {
  const res = await api.post("/knowledge/core-rules", { title, text });
  return res.data;
}

// Delete an admin-authored rule. Built-in blocks can't be deleted (switch them
// off or reset them instead) — the server rejects those with a 400.
export async function deleteCoreRule(blockId) {
  const res = await api.delete(`/knowledge/core-rules/${encodeURIComponent(blockId)}`);
  return res.data;
}
