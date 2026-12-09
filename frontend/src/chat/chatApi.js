// src/chat/chatApi.js
// Uses the same axiosInstance as the rest of the app so Clerk auth headers
// and the base URL are applied automatically — no duplication.

import api from "../api/axiosInstance";

export function getChatWsUrl() {
  const base = api.defaults.baseURL || window.location.origin;
  const url = new URL(base, window.location.origin);
  const rootPath = url.pathname.replace(/\/$/, "");
  url.pathname = `${rootPath}/chat/ws`;
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.search = "";
  return url.toString();
}

// GET /chat/conversations
export async function fetchConversations({
  search = "",
  status = "",
  limit = 50,
  offset = 0,
} = {}) {
  const params = {};
  if (search) params.search = search;
  if (status) params.status = status;
  params.limit = limit;
  params.offset = offset;

  const res = await api.get("/chat/conversations", { params });
  return res.data || [];
}

// GET /chat/conversations/by-id/{session_id}
export async function fetchConversation(sessionId) {
  const res = await api.get(`/chat/conversations/by-id/${sessionId}`);
  return res.data;
}

// GET /chat/recent-user-messages
// Lightweight fallback for production servers where websocket fanout may miss
// cross-worker webhook events.
export async function fetchRecentUserMessages({
  since,
  afterId,
  latest = false,
  limit = 50,
} = {}) {
  const params = { limit };
  if (since) params.since = since;
  if (afterId !== undefined && afterId !== null) params.after_id = afterId;
  if (latest) params.latest = true;

  const res = await api.get("/chat/recent-user-messages", { params });
  return res.data || [];
}

// GET /chat/messages/{session_id}
export async function fetchMessages(
  sessionId,
  { limit = 100, beforeId = null } = {},
) {
  const params = { limit };
  if (beforeId) params.before_id = beforeId;

  const res = await api.get(`/chat/messages/${sessionId}`, { params });
  return res.data || [];
}

// POST /chat/send  (plain text — manual agent message)
// replyToWaId quote-replies (tags) an earlier message by its WhatsApp id.
export async function sendChatMessage(sessionId, message, replyToWaId = null) {
  const res = await api.post("/chat/send", {
    session_id: sessionId,
    message,
    reply_to_wa_id: replyToWaId || null,
  });
  return res.data;
}

// POST /chat/send-media  (operator image/file upload)
export async function uploadChatMedia(sessionId, file, caption = "") {
  const form = new FormData();
  form.append("session_id", String(sessionId));
  form.append("caption", caption || "");
  form.append("file", file);

  const res = await api.post("/chat/send-media", form);
  return res.data;
}

// GET /chat/saved-replies
export async function fetchSavedReplies() {
  const res = await api.get("/chat/saved-replies");
  return res.data || [];
}

// POST /chat/saved-replies  (save reusable text + optional photo)
export async function createSavedReply({ title, message = "", file = null }) {
  const form = new FormData();
  form.append("title", title || "");
  form.append("message", message || "");
  if (file) form.append("file", file);

  const res = await api.post("/chat/saved-replies", form);
  return res.data;
}

// DELETE /chat/saved-replies/{id}
export async function deleteSavedReply(replyId) {
  const res = await api.delete(`/chat/saved-replies/${replyId}`);
  return res.data;
}

// POST /chat/saved-replies/{id}/send
export async function sendSavedReply(sessionId, replyId) {
  const res = await api.post(`/chat/saved-replies/${replyId}/send`, {
    session_id: sessionId,
  });
  return res.data;
}

// GET /chat/products/search
export async function searchChatProducts(query = "") {
  const res = await api.get("/chat/products/search", {
    params: { query, limit: 12 },
  });
  return res.data || [];
}

// POST /chat/products/send
export async function sendChatProduct(sessionId, product) {
  const res = await api.post("/chat/products/send", {
    session_id: sessionId,
    sku: product?.sku || "",
    name: product?.name || "",
    query: product?.sku || product?.name || "",
  });
  return res.data;
}

// GET /chat/posts/search — posts we already published, read off our own board.
// Fetched WHOLE, once per picker session: the server caches the parsed board by
// its version, and the picker ranks the list locally as the staffer types, so
// typing costs no request at all.
export async function fetchChatPosts(platform, limit = 500) {
  const res = await api.get("/chat/posts/search", {
    params: { platform, limit },
  });
  return res.data || [];
}

// POST /chat/posts/send
export async function sendChatPost(sessionId, post) {
  const res = await api.post("/chat/posts/send", {
    session_id: sessionId,
    work_id: post?.work_id,
    platform: post?.platform,
  });
  return res.data;
}

// ── shop_now marketing template ──
// The same approved template the affiliate lead trigger fires, sent deliberately
// by staff from the sidebar's "+" button. The preview is resolved server-side on
// purpose: a marketing template cannot be unsent, so the price on screen must be
// the one that will actually go out, not a client-side guess.

// The shared axiosInstance sets no timeout, so a stalled connection leaves the
// dialog spinning with no way forward. Both of these are the only thing on
// screen while they run, so they need a bound.
//
// The send bound is 60s deliberately: it sits inside the server's 90s
// SHOP_NOW_RESEND_COOLDOWN_SECONDS, so if a send times out here but actually
// went through, the staffer's retry is caught by the server dedupe (409) rather
// than putting a second marketing template on the customer's phone.
const PREVIEW_TIMEOUT_MS = 45000;
const SEND_TIMEOUT_MS = 60000;

// GET /chat/marketing/shop-now/preview
export async function previewShopNowTemplate({ sku = "", productId = "", phone = "" }) {
  const res = await api.get("/chat/marketing/shop-now/preview", {
    params: { sku, product_id: productId, phone },
    timeout: PREVIEW_TIMEOUT_MS,
  });
  return res.data;
}

// GET /chat/templates — every APPROVED template on the WABA, for the "+" dialog.
export async function fetchWaTemplates() {
  const res = await api.get("/chat/templates", { timeout: PREVIEW_TIMEOUT_MS });
  return res.data?.templates || [];
}

// POST /chat/templates/send — any approved template to one number. Same 60s
// bound as shop_now, for the same reason: the server dedupes a retry.
export async function sendWaTemplate({ phone, name = "", templateName, values }) {
  const res = await api.post(
    "/chat/templates/send",
    { phone, name, template_name: templateName, values: values || {} },
    { timeout: SEND_TIMEOUT_MS },
  );
  return res.data;
}

// POST /chat/marketing/shop-now/send
export async function sendShopNowTemplate({ phone, name = "", sku = "", productId = "" }) {
  const res = await api.post(
    "/chat/marketing/shop-now/send",
    {
      phone,
      name,
      sku,
      product_id: productId,
    },
    { timeout: SEND_TIMEOUT_MS },
  );
  return res.data;
}

// POST /chat/send-invoice — Zoho invoice PDF to the open chat as a template.
export async function sendChatInvoice(sessionId, invoiceNumber) {
  const res = await api.post(
    "/chat/send-invoice",
    { session_id: sessionId, invoice_number: invoiceNumber },
    { timeout: SEND_TIMEOUT_MS },
  );
  return res.data;
}

// POST /chat/payment-request
export async function sendChatPaymentRequest(sessionId, amount) {
  const res = await api.post("/chat/payment-request", {
    session_id: sessionId,
    amount: Number(amount),
  });
  return res.data;
}

// POST /chat/refine-message
export async function refineChatMessage(message) {
  const res = await api.post("/chat/refine-message", { message });
  return res.data;
}

// POST /chat/send-dispatch-slip  (tracking link + dispatch PDF)
export async function sendDispatchSlip({ sessionId, orderId }) {
  const res = await api.post("/chat/send-dispatch-slip", {
    session_id: sessionId,
    order_id: orderId,
  });
  return res.data;
}

// POST /chat/send-payment-receipt  (re-send the order's payment receipt image)
export async function sendPaymentReceipt({ sessionId, orderId }) {
  const res = await api.post("/chat/send-payment-receipt", {
    session_id: sessionId,
    order_id: orderId,
  });
  return res.data;
}

// POST /chat/sessions/{id}/save-contact  (save WA contact into customer table)
export async function saveChatContact(sessionId, { name, phone, category }) {
  const res = await api.post(`/chat/sessions/${sessionId}/save-contact`, {
    name,
    phone,
    // 1 = Wholesaler, 2 = Retailer, 3 = Consumer (optional)
    category: category ?? null,
  });
  return res.data;
}

// PUT /orders/{id}/reject — marks the order REJECTED and stops its WhatsApp
// notifications (dispatch/tracking, payment reminders, order-created). The
// customer's chat is unaffected; the AI keeps answering them.
export async function rejectOrder(orderId) {
  const res = await api.put(`/orders/${encodeURIComponent(orderId)}/reject`);
  return res.data;
}

// PUT /orders/{id}/unreject — restores the order and re-enables its notifications.
export async function unrejectOrder(orderId) {
  const res = await api.put(`/orders/${encodeURIComponent(orderId)}/unreject`);
  return res.data;
}

// GET /chat/sessions/{id}/last-order
export async function fetchChatLastOrder(sessionId) {
  const res = await api.get(`/chat/sessions/${sessionId}/last-order`);
  return res.data?.order || null;
}

// POST /chat/send-order-confirmation  (sends the approved WA template)
// phone must be E.164 without '+', e.g. "919311886444"
export async function sendOrderConfirmation({
  phone,
  customerName,
  orderId,
  amount,
  sessionId = null,
}) {
  const res = await api.post("/chat/send-order-confirmation", {
    phone,
    customer_name: customerName,
    order_id: orderId,
    amount,
    session_id: sessionId,
  });
  return res.data;
}

// POST /chat/sessions/{id}/resolve
export async function resolveSession(sessionId) {
  const res = await api.post(`/chat/sessions/${sessionId}/resolve`);
  return res.data;
}

// POST /chat/sessions/{id}/flag
export async function updateSessionFlag(sessionId, flag) {
  const res = await api.post(`/chat/sessions/${sessionId}/flag`, { flag });
  return res.data;
}

// POST /chat/toggle-human
export async function toggleHumanMode(sessionId, phone, isHuman) {
  const res = await api.post("/chat/toggle-human", {
    session_id: sessionId,
    phone,
    is_human: isHuman,
  });
  return res.data;
}

// GET /chat/session-by-phone  — resolve a customer number to its chat session.
// Called lazily on click (never during list rendering) so order lists stay fast.
export async function fetchSessionByPhone(phone) {
  const res = await api.get("/chat/session-by-phone", { params: { phone } });
  return res.data?.session || null;
}

// GET /chat/conversations/count
export async function fetchConversationCount(status = "") {
  const params = status ? { status } : {};
  const res = await api.get("/chat/conversations/count", { params });
  return res.data;
}

// GET /chat/{session_id}/ai-cost  — per-chat AI token spend
export async function fetchSessionAiCost(sessionId) {
  const res = await api.get(`/chat/${sessionId}/ai-cost`);
  return res.data;
}

// GET /chat/ai-cost/total  — total AI spend across all chats
export async function fetchTotalAiCost() {
  const res = await api.get("/chat/ai-cost/total");
  return res.data;
}

// POST /chat/read-image-text — the preview's Select text mode. The image is
// already loaded in the browser, so we send its bytes rather than a URL.
export async function readImageText(imageUrl) {
  const blob = await fetch(imageUrl).then((r) => {
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.blob();
  });
  const form = new FormData();
  form.append("file", blob, "image");
  const res = await api.post("/chat/read-image-text", form, { timeout: 60000 });
  return res.data?.text || "";
}

// ── Customer chat app (threads 'md:<mobile>' / 'st:<mobile>') ────────────────
// The inbox itself is shared; these are the few app-only extras.
export function appThreadKind(phone) {
  const p = String(phone || "");
  if (p.startsWith("md:")) return "md";
  if (p.startsWith("st:")) return "staff";
  return null;
}

export async function postAppTyping(sessionId) {
  await api.post(`/app-admin/typing/${sessionId}`);
}

export async function fetchAppSession(sessionId) {
  const res = await api.get(`/app-admin/sessions/${sessionId}`);
  return res.data;
}

export async function revokeAppDevice(deviceId) {
  await api.delete(`/app-admin/devices/${deviceId}`);
}

export async function fetchAppBrand() {
  const res = await api.get("/app-admin/brand");
  return res.data;
}

export async function saveAppBrand({ name, mdLabel, staffLabel, logo = null, removeLogo = false, photos = {} }) {
  const form = new FormData();
  form.append("name", name || "");
  form.append("md_label", mdLabel || "");
  form.append("staff_label", staffLabel || "");
  if (removeLogo) form.append("remove_logo", "true");
  if (logo) form.append("logo", logo);
  for (const kind of ["md", "staff"]) {
    const p = photos[kind];
    if (p?.remove) form.append(`remove_${kind}_photo`, "true");
    if (p?.file) form.append(`${kind}_photo`, p.file);
  }
  const res = await api.post("/app-admin/brand", form);
  return res.data;
}
