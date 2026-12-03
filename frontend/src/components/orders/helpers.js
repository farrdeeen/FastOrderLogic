import api from "../../api/axiosInstance";

export const fmtCurrency = (v) =>
  v != null
    ? `₹${Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`
    : "—";

export const fmtDate = (d) =>
  d
    ? new Date(d).toLocaleDateString("en-IN", {
        day: "2-digit",
        month: "short",
        year: "numeric",
      })
    : "—";

export const fmtDateTime = (d) => {
  if (!d) return "—";
  const dt = new Date(d);
  return dt.toLocaleString("en-IN", {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
};

/* Save a blob the browser fetched through axios. The Clerk header rules out a
   plain <a href> to the API, so every export comes back as a blob and is
   handed to the browser by hand — same shape as the bulk dispatch export. */
export const saveBlob = (blob, filename) => {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
};

/* Serial numbers for one order as .xlsx. */
export const downloadOrderSerials = async (orderId) => {
  const res = await api.get("/serial-search/by-order/export", {
    params: { order_id: orderId },
    responseType: "blob",
  });
  saveBlob(res.data, `serials-${orderId}.xlsx`);
};

/* The Shipments page's open tab as .xlsx, rows coloured like the page. */
export const downloadShipments = async (filter, attempts) => {
  const res = await api.get("/couriers/shipments/export", {
    params: { filter, attempts: attempts || undefined },
    responseType: "blob",
  });
  saveBlob(res.data, `shipments-${filter}-${new Date().toISOString().slice(0, 10)}.xlsx`);
};

/* The orders change socket (routes/orders.py /ws). Shared by the Orders table
   and the Shipments page, which listens on the same socket for tracker relays. */
export function getOrdersWsUrl(since) {
  const base = api.defaults.baseURL || window.location.origin;
  const url = new URL(base, window.location.origin);
  const rootPath = url.pathname.replace(/\/$/, "");
  url.pathname = `${rootPath}/orders/ws`;
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  // Last event this tab saw, so the server replays whatever moved while the
  // socket was down (dropped connection, sleeping phone, worker restart).
  url.search = since ? `?since=${since}` : "";
  return url.toString();
}

/* How a paid order's money came in, read off what each rail writes:
   ICICI PG sets payment_type 'icici', Razorpay leaves a pay_ id, and anything
   else with a UTR came to the account QR. Credit / unpaid stay blank. */
export function paidVia(order) {
  if ((order.payment_status || "").toLowerCase() !== "paid") return "";
  if ((order.payment_type || "").toLowerCase() === "credit") return "";
  if ((order.payment_type || "").toLowerCase() === "icici") return "ICICI";
  const utr = (order.utr_number || "").trim();
  if (utr.startsWith("pay_")) return "Razorpay";
  return /\d{6,}/.test(utr) ? "Account QR" : "";
}
