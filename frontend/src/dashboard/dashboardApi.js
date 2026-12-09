// src/dashboard/dashboardApi.js
import api from "../api/axiosInstance";

export async function fetchDashboardStats() {
  const res = await api.get("/dashboard/stats");
  return res.data;
}

export async function fetchAnalytics(days = 30) {
  const res = await api.get("/dashboard/analytics", { params: { days } });
  return res.data;
}

export async function fetchSalesOverview(period = "15d") {
  const res = await api.get("/dashboard/sales-overview", { params: { period } });
  return res.data;
}

// Drop-off click-throughs — the customers/items behind the two numbers on the
// Drop-offs KPI card. Both accept the same period ids as the overview.
export async function fetchAbandonedCarts(period = "15d") {
  const res = await api.get("/dashboard/dropoffs/abandoned-carts", {
    params: { period, limit: 500 },
  });
  return res.data || {};
}

// `limit` caps the rows returned, never the `count` field — pass limit=1 when you
// only need the number (the KPI card does), 500 for the full list (the lightbox).
export async function fetchPaymentDropouts(period = "15d", limit = 500) {
  const res = await api.get("/dashboard/dropoffs/payment-dropouts", {
    params: { period, limit },
  });
  return res.data || {};
}

export async function fetchChatSummaryLatest() {
  const res = await api.get("/dashboard/chat-summary/latest");
  return res.data;
}

export async function fetchTodaysOrders() {
  const res = await api.get("/dashboard/todays-orders");
  return res.data;
}

// Orders websocket URL (same hub OrdersTable uses) — for live dashboard updates.
export function getOrdersWsUrl() {
  const base = api.defaults.baseURL || window.location.origin;
  const url = new URL(base, window.location.origin);
  const rootPath = url.pathname.replace(/\/$/, "");
  url.pathname = `${rootPath}/orders/ws`;
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.search = "";
  return url.toString();
}

export async function fetchAiBalance() {
  const res = await api.get("/dashboard/ai-balance");
  return res.data;
}

export async function fetchAiFailures(limit = 50) {
  const res = await api.get("/dashboard/ai-failures", { params: { limit } });
  return res.data || [];
}

export async function fetchRecentConversations(limit = 10) {
  const res = await api.get("/dashboard/recent-conversations", {
    params: { limit },
  });
  return res.data || [];
}

export async function fetchInvoicePending(limit = 50) {
  const res = await api.get("/dashboard/invoice-pending", {
    params: { limit },
  });
  return res.data || [];
}

export async function updateInvoiceNumberForOrders(orderIds = [], invoiceNumber = "") {
  const res = await api.put("/dashboard/invoice-pending/invoice-number", {
    order_ids: orderIds,
    invoice_number: invoiceNumber,
  });
  return res.data;
}

// ── Price book (retail + wholesale) ──
// Reads are open to every dashboard user; each write call 403s without the
// matching feature — `retail-pricing:edit` or `wholesale-pricing:edit`.
export async function fetchPrices({
  q = "",
  status = "all",
  limit = 50,
  offset = 0,
} = {}) {
  const res = await api.get("/pricing/products", {
    params: { q, status, limit, offset },
  });
  return res.data || { items: [], total: 0 };
}

// One call for the whole device: repricing three colours must not land as two.
export async function updateRetailPrices(productId, items) {
  const res = await api.put("/pricing/retail", {
    product_id: productId,
    items,
  });
  return res.data;
}

export async function createWholesalePrice(payload) {
  const res = await api.post("/pricing/entries", payload);
  return res.data;
}

export async function updateWholesalePrice(entryId, payload) {
  const res = await api.put(`/pricing/entries/${entryId}`, payload);
  return res.data;
}

export async function deleteWholesalePrice(entryId) {
  const res = await api.delete(`/pricing/entries/${entryId}`);
  return res.data;
}

// The price book's change bell — pushes a version number (never prices), so the
// table can refresh the instant a super admin saves, on any device.
export function getPricingWsUrl() {
  const base = api.defaults.baseURL || window.location.origin;
  const url = new URL(base, window.location.origin);
  const rootPath = url.pathname.replace(/\/$/, "");
  url.pathname = `${rootPath}/pricing/ws`;
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.search = "";
  return url.toString();
}

// Fallback for clients whose websocket cannot connect.
export async function fetchPriceVersion() {
  const res = await api.get("/pricing/version");
  return Number(res.data?.version || 0);
}

export async function fetchStockReconStatus() {
  const res = await api.get("/dashboard/stock-recon/status");
  return res.data;
}

export async function fetchStockReconLogs(limit = 20) {
  const res = await api.get("/dashboard/stock-recon/logs", {
    params: { limit },
  });
  return res.data || [];
}

export async function startStockRecon() {
  const res = await api.post("/dashboard/stock-recon/start");
  return res.data;
}

export async function stopStockRecon(runId) {
  const res = await api.post("/dashboard/stock-recon/stop", {
    run_id: runId,
  });
  return res.data;
}

export async function completeStockRecon(runId, counts) {
  const res = await api.post("/dashboard/stock-recon/complete", {
    run_id: runId,
    counts,
  });
  return res.data;
}


// SQL Query tab — super admin only (`sql-query`). UPDATE is two calls: the first
// previews the row count, the second sends confirm + that count to apply.
export async function runSql(sql, { confirm = false, expectedRows = null } = {}) {
  const res = await api.post("/sql/run", { sql, confirm, expected_rows: expectedRows });
  return res.data;
}

export async function fetchSavedSql() {
  const res = await api.get("/sql/saved");
  return res.data || [];
}

// `id` present overwrites that saved query; returns the fresh list.
export async function saveSql({ id = null, name, sql }) {
  const res = await api.post("/sql/saved", { id, name, sql });
  return res.data || [];
}

export async function deleteSavedSql(id) {
  const res = await api.delete(`/sql/saved/${id}`);
  return res.data || [];
}

// The result on screen as .xlsx — posts the rows back rather than re-running the query.
export async function exportSqlXlsx({ columns, rows, name }) {
  const res = await api.post("/sql/export", { columns, rows, name }, { responseType: "blob" });
  return res.data;
}

// Quotation tab (`quotation`) — corporate PDF from store products, saved by kit + bank.
export async function searchQuoteProducts(q) {
  const res = await api.get("/quotation/products", { params: { q } });
  return res.data || [];
}

export async function fetchQuoteProduct(productId) {
  const res = await api.get(`/quotation/products/${productId}`);
  return res.data;
}

export async function downloadQuotePdf(quote) {
  const res = await api.post("/quotation/pdf", quote, { responseType: "blob" });
  return res.data;
}

export async function fetchSavedQuotes(q = "") {
  const res = await api.get("/quotation/saved", { params: { q } });
  return res.data || [];
}

export async function fetchSavedQuote(id) {
  const res = await api.get(`/quotation/saved/${id}`);
  return res.data;
}

// `id` present overwrites; returns {id}.
export async function saveQuote(body) {
  const res = await api.post("/quotation/saved", body);
  return res.data;
}

export async function deleteSavedQuote(id) {
  await api.delete(`/quotation/saved/${id}`);
}

// Reviews tab (`review-moderation`) — approve / reject before mtm-store shows them.
export async function fetchReviews(status = "pending") {
  const res = await api.get("/reviews/moderation", { params: { status } });
  return res.data;
}

export async function decideReview(reviewId, status) {
  const res = await api.post(`/reviews/moderation/${reviewId}`, { status });
  return res.data;
}

export async function fetchReviewFlow() {
  const res = await api.get("/reviews/flow");
  return res.data;
}

export async function saveReviewFlow(values) {
  const res = await api.put("/reviews/flow/settings", { values });
  return res.data;
}

export async function editReviewTemplate(language, body) {
  const res = await api.post("/reviews/flow/template", { language, body });
  return res.data;
}

// Profit & Ads tab (super admin only) — backend: routes/profit.py.
export async function fetchProfitProducts() {
  const res = await api.get("/profit/products");
  return res.data || [];
}

export async function savePurchasePrice(productId, purchasePrice) {
  const res = await api.put(`/profit/products/${productId}`, { purchase_price: purchasePrice });
  return res.data;
}

export async function saveUnitCost(itemId, unitCost) {
  const res = await api.put(`/profit/items/${itemId}/unit-cost`, { unit_cost: unitCost });
  return res.data;
}

export async function fetchProfitReport(start, end) {
  const res = await api.get("/profit/report", { params: { start, end } });
  return res.data;
}
