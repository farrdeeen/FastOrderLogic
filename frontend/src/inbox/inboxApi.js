// src/inbox/inboxApi.js
// The super-admin Inbox: sales@ mail (IMAP/SMTP) + the coexistence WhatsApp
// number. Thin wrappers over the shared authenticated axios instance.

import api from "../api/axiosInstance";

const data = (p) => p.then((r) => r.data);

export const errText = (e, fallback = "Something went wrong") =>
  e?.response?.data?.detail || e?.message || fallback;

// ── Mail ──────────────────────────────────────────────────────────────────────
export const mailStatus = () => data(api.get("/inbox/mail/status"));
export const mailSettings = () => data(api.get("/inbox/mail/settings"));
export const mailSaveSettings = (s) => data(api.put("/inbox/mail/settings", s));
export const mailFolders = () => data(api.get("/inbox/mail/folders"));
export const mailCreateLabel = (name) => data(api.post("/inbox/mail/labels", { name }));
export const mailUpdateLabel = (body) => data(api.patch("/inbox/mail/labels", body));
export const mailDeleteLabel = (id) => data(api.delete("/inbox/mail/labels", { params: { id } }));
export const mailMessages = (params) => data(api.get("/inbox/mail/messages", { params }));
export const mailMessage = (folder, uid) =>
  data(api.get("/inbox/mail/message", { params: { folder, uid } }));
export const mailRaw = (folder, uid) =>
  data(api.get("/inbox/mail/raw", { params: { folder, uid }, responseType: "text" }));
export const mailAction = (folder, uids, action, target = "", select_all = null) =>
  data(api.post("/inbox/mail/action", { folder, uids, action, target, select_all }));
export const mailUndo = (ops) => data(api.post("/inbox/mail/undo", { ops }));
export const mailSnooze = (folder, uids, seconds) => data(api.post("/inbox/mail/snooze", { folder, uids, seconds }));
export const mailUnsnooze = (msgids) => data(api.post("/inbox/mail/unsnooze", { msgids }));
export const mailMute = (body) => data(api.post("/inbox/mail/mute", body));
export const mailContacts = (q) => data(api.get("/inbox/mail/contacts", { params: { q } }));
export const mailScheduled = () => data(api.get("/inbox/mail/scheduled"));
export const mailReschedule = (id, seconds) => data(api.post(`/inbox/mail/scheduled/${id}/reschedule`, { seconds }));
export const mailCancelSend = (id) => data(api.post(`/inbox/mail/outbox/${id}/cancel`));
export const mailOutbox = (id) => data(api.get(`/inbox/mail/outbox/${id}`));
export const mailFilters = () => data(api.get("/inbox/mail/filters"));
export const mailCreateFilter = (body) => data(api.post("/inbox/mail/filters", body));
export const mailUpdateFilter = (id, body) => data(api.put(`/inbox/mail/filters/${id}`, body));
export const mailDeleteFilter = (id) => data(api.delete(`/inbox/mail/filters/${id}`));
export const mailBlock = (email, block = true) => data(api.post("/inbox/mail/block", { email, block }));

const composeForm = (c) => {
  const f = new FormData();
  ["to", "cc", "bcc", "subject", "body_html", "in_reply_to", "references", "quoted_html", "src_folder"].forEach((k) =>
    f.append(k, c[k] || ""),
  );
  if (c.draft_uid) f.append("draft_uid", String(c.draft_uid));
  if (c.src_folder && c.src_uid) {
    f.append("src_uid", String(c.src_uid));
    f.append("src_keep", (c.src_attachments || []).map((a) => a.idx).join(","));
  }
  if (c.schedule_in != null) f.append("schedule_in", String(Math.round(c.schedule_in)));
  (c.files || []).forEach((file) => f.append("files", file, file.name));
  return f;
};
export const mailSend = (c) => data(api.post("/inbox/mail/send", composeForm(c)));
export const mailSaveDraft = (c) => data(api.post("/inbox/mail/draft", composeForm(c)));
export const mailAttachmentBlob = (folder, uid, idx) =>
  api.get("/inbox/mail/attachment", { params: { folder, uid, idx, inline: true }, responseType: "blob" }).then((r) => r.data);

export async function downloadBlob(url, params, filename) {
  const r = await api.get(url, { params, responseType: "blob" });
  const href = URL.createObjectURL(r.data);
  const a = document.createElement("a");
  a.href = href;
  a.download = filename || "download";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(href), 30000);
}

export const mailAttachment = (folder, uid, att) =>
  downloadBlob("/inbox/mail/attachment", { folder, uid, idx: att.idx }, att.filename);
export const mailAttachmentsZip = (folder, uid) =>
  downloadBlob("/inbox/mail/attachments.zip", { folder, uid }, "attachments.zip");
export const mailDownloadEml = (folder, uid) =>
  downloadBlob("/inbox/mail/raw", { folder, uid, download: true }, `message-${uid}.eml`);

// ── WhatsApp (coexistence) ────────────────────────────────────────────────────
export const waStatus = () => data(api.get("/inbox/wa/status"));
export const waSetEsConfig = (es_config_id) => data(api.post("/inbox/wa/es-config", { es_config_id }));
export const waConnect = (body) => data(api.post("/inbox/wa/connect", body));
export const waLink = (phone_number_id) => data(api.post("/inbox/wa/link", { phone_number_id }));
export const waDisconnect = () => data(api.post("/inbox/wa/disconnect"));
export const waChats = (q = "") => data(api.get("/inbox/wa/chats", { params: { q } }));
export const waMessages = (contact, before) =>
  data(api.get("/inbox/wa/messages", { params: { contact, before } }));
export const waRead = (contact) => data(api.post("/inbox/wa/read", { contact }));
export const waSend = (contact, body, file) => {
  const f = new FormData();
  f.append("contact", contact);
  f.append("body", body || "");
  if (file) f.append("file", file, file.name);
  return data(api.post("/inbox/wa/send", f));
};
export const waMediaBlob = (mediaId) =>
  api.get(`/inbox/wa/media/${encodeURIComponent(mediaId)}`, { responseType: "blob" }).then((r) => r.data);
export const waMediaDownload = (mediaId, filename) =>
  downloadBlob(`/inbox/wa/media/${encodeURIComponent(mediaId)}`, {}, filename);
