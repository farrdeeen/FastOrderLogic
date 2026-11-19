import { useCallback, useEffect, useState } from "react";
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
  A quotation is a Zoho estimate whose reference_number is the order_id, so
  there is nothing about it on the order row — the component asks Zoho directly.
  That is one request per opened lightbox, not one per row in the table.

  "Sync" re-pushes the order's current lines onto the estimate, which is how a
  quotation gets updated: edit the order, then sync. Zoho locks an estimate once
  it is accepted or invoiced, and the backend reports that as `editable: false`.
*/
export function QuoteButton({ orderId, orderStatus }) {
  const [quote, setQuote] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const res = await api.get(`/zoho/quote/${encodeURIComponent(orderId)}`);
      setQuote(res.data?.exists ? res.data : null);
    } catch {
      // A missing quote is the normal case and must not shout at the user.
      setQuote(null);
    }
  }, [orderId]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const run = async (verb) => {
    setBusy(true);
    setError("");
    try {
      const url = `/zoho/quote/${encodeURIComponent(orderId)}`;
      const res = verb === "create" ? await api.post(url) : await api.put(url);
      setQuote(res.data);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(
        typeof detail === "string"
          ? detail
          : detail?.message || "Quotation failed.",
      );
    } finally {
      setBusy(false);
    }
  };

  if (orderStatus === "REJECTED") return null;

  if (!quote) {
    return (
      <>
        <button
          className="lb-btn lb-btn-secondary"
          onClick={() => run("create")}
          disabled={busy}
          title="Create a quotation in Zoho for this order"
        >
          {busy ? "Creating…" : "📄 Quote"}
        </button>
        {error && <QuoteError message={error} />}
      </>
    );
  }

  const printUrl = `${import.meta.env.VITE_API_URL}/zoho/orders/${encodeURIComponent(orderId)}/quote/print`;

  return (
    <>
      <a
        href={printUrl}
        target="_blank"
        rel="noopener noreferrer"
        className="lb-btn lb-btn-teal"
        style={{ textDecoration: "none" }}
        title={`Quotation ${quote.estimate_number} — ${quote.status}`}
      >
        🖨️ Print Quote
        <span
          style={{
            fontFamily: "'DM Mono', monospace",
            fontSize: 10.5,
            opacity: 0.75,
            marginLeft: 4,
          }}
        >
          {quote.estimate_number}
        </span>
      </a>

      {quote.editable !== false && (
        <button
          className="lb-btn lb-btn-secondary"
          onClick={() => run("update")}
          disabled={busy}
          title="Push the order's current items and prices onto the quotation"
        >
          {busy ? "Syncing…" : "↻ Sync Quote"}
        </button>
      )}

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
