import { useState } from "react";
import api from "../../api/axiosInstance";

export function PaymentBadge({ status }) {
  const map = {
    paid: ["badge-green", "Paid"],
    pending: ["badge-amber", "Pending"],
    cancelled: ["badge-red", "Cancelled"],
  };
  const [cls, label] = map[status?.toLowerCase()] || [
    "badge-gray",
    status || "—",
  ];
  return <span className={`badge ${cls}`}>{label}</span>;
}

export function DeliveryBadge({ status }) {
  const map = {
    not_shipped: ["badge-gray", "Not Shipped"],
    shipped: ["badge-blue", "Shipped"],
    completed: ["badge-green", "Completed"],
    ready: ["badge-purple", "Ready"],
  };
  const [cls, label] = map[status?.toLowerCase()] || [
    "badge-gray",
    status || "—",
  ];
  return <span className={`badge ${cls}`}>{label}</span>;
}

export function FulfillmentBadge({ status }) {
  const map = {
    0: ["badge-gray", "Pending"],
    1: ["badge-amber", "Processing"],
    2: ["badge-blue", "Packed"],
    3: ["badge-purple", "Ready"],
    4: ["badge-green", "Fulfilled"],
    5: ["badge-red", "Cancelled"],
  };
  if (status == null) return <span className="badge badge-gray">—</span>;
  const [cls, label] = map[status] || ["badge-gray", `${status}`];
  return <span className={`badge ${cls}`}>{label}</span>;
}

export function SerialBadge({ status }) {
  const map = {
    complete: ["badge-green", "✓ Complete"],
    partial: ["badge-amber", "Partial"],
    none: ["badge-gray", "No Serials"],
  };
  const [cls, label] = map[status] || ["badge-gray", "—"];
  return <span className={`badge ${cls}`}>{label}</span>;
}

export function InvoiceCell({ invoiceNumber, orderStatus }) {
  if (orderStatus === "REJECTED")
    return <span className="badge badge-red">NA</span>;
  if (invoiceNumber === "NA")
    return <span className="badge badge-red">NA</span>;
  if (invoiceNumber)
    return <span className="invoice-num">🧾 {invoiceNumber}</span>;
  return <span className="badge badge-gray">Pending</span>;
}

export function InvoiceButton({
  orderId,
  invoiceNumber,
  detailsInvoice,
  onGenerate,
  loading,
  orderStatus,
}) {
  const existingInvoice = detailsInvoice || invoiceNumber;

  if (orderStatus === "REJECTED" || existingInvoice === "NA") {
    return (
      <span className="badge badge-red" style={{ fontSize: 11.5 }}>
        Invoice N/A
      </span>
    );
  }

  if (existingInvoice) {
    const printUrl = `${import.meta.env.VITE_API_URL}/zoho/orders/${encodeURIComponent(orderId)}/invoice/print`;
    return (
      <a
        href={printUrl}
        target="_blank"
        rel="noopener noreferrer"
        className="lb-btn lb-btn-teal"
        style={{ textDecoration: "none" }}
      >
        🖨️ Print Invoice
        <span
          style={{
            fontFamily: "'DM Mono', monospace",
            fontSize: 10.5,
            opacity: 0.75,
            marginLeft: 4,
          }}
        >
          {existingInvoice}
        </span>
      </a>
    );
  }

  return (
    <button
      className="lb-btn lb-btn-primary"
      onClick={onGenerate}
      disabled={loading}
    >
      {loading ? "Generating…" : "🧾 Invoice"}
    </button>
  );
}

/*
  ── QUOTATION ──
  The built-in quotation PDF (backend services/quotation_pdf.py) rendered from
  the order's current lines — always up to date, nothing stored, no Zoho.
  Fetched with the bearer token, then opened as a blob in a new tab.
*/
export function QuoteButton({ orderId, orderStatus }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const open = async () => {
    // Open the tab inside the click, or popup blockers eat it after the await.
    const tab = window.open("", "_blank");
    setBusy(true);
    setError("");
    try {
      const res = await api.get(`/quotation/order/${encodeURIComponent(orderId)}`, { responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      if (tab) tab.location.href = url;
      else window.open(url, "_blank");
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (err) {
      tab?.close();
      let detail = err?.response?.data;
      if (detail instanceof Blob) {
        try { detail = JSON.parse(await detail.text()); } catch { detail = null; }
      }
      setError(typeof detail?.detail === "string" ? detail.detail : "Quotation failed.");
    } finally {
      setBusy(false);
    }
  };

  if (orderStatus === "REJECTED") return null;

  return (
    <>
      <button className="lb-btn lb-btn-secondary" onClick={open} disabled={busy}
        title="Open a quotation PDF for this order's current items">
        {busy ? "Preparing…" : "📄 Quote"}
      </button>
      {error && <QuoteError message={error} />}
    </>
  );
}

function QuoteError({ message }) {
  return (
    <span
      className="badge badge-red"
      style={{ fontSize: 11, maxWidth: 320, whiteSpace: "normal" }}
    >
      {message}
    </span>
  );
}
