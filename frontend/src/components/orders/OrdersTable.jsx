import { useState, useEffect, useRef, useCallback, useMemo } from "react";
import api from "../../api/axiosInstance";
import { injectStyles } from "./styles";
import { ToastContainer, toast } from "./ToastSystem";
import { PaymentBadge, DeliveryBadge, InvoiceCell } from "./Badges";
import { fmtCurrency, fmtDate, getOrdersWsUrl } from "./helpers";
import DeliveryCell from "./DeliveryCell";
import OrderLightbox from "./OrderLightbox";
import TrackingModal from "./TrackingModal";
import OfflinePOD from "./OfflinePOD";
import { courierOf, courierTheme } from "./courierTheme";
import { openChatPeek } from "../../chat/chatPeekBus";
import { useAccess } from "../../auth/AccessContext";
import { demoVisibleOrders } from "../../auth/accessControl";
import { invalidateSalespersons } from "./InvoiceDialog";

/* ─── Auto lifecycle badge ──────────────────────────────────────────────────
   Priority: invoice_number → awb_number → utr_number → Pending
   ─────────────────────────────────────────────────────────────────────────── */
function LifecycleBadge({ order }) {
  const { invoice_number, awb_number, utr_number, order_status } = order;
  if (
    order_status &&
    ["REJECTED", "REJ", "CANCELLED", "CANCELED"].includes(
      order_status.toUpperCase(),
    )
  )
    return <span className="badge badge-red">Cancelled</span>;
  if (invoice_number && invoice_number !== "NA" && invoice_number.trim() !== "")
    return <span className="badge badge-green">Fulfilled</span>;
  if (awb_number && awb_number !== "To be assigned" && awb_number.trim() !== "")
    return <span className="badge badge-blue">Shipped</span>;
  if (utr_number && utr_number.trim() !== "")
    return <span className="badge badge-amber">Paid</span>;
  return <span className="badge badge-gray">Pending</span>;
}

/* ─── Serial status badge ─────────────────────────────────────────────────── */
function SerialBadge({ status }) {
  if (!status || status === "none") return null;
  if (status === "complete")
    return (
      <span
        className="badge badge-green"
        style={{ fontSize: 10, padding: "1px 6px" }}
      >
        Serials ✓
      </span>
    );
  return (
    <span
      className="badge badge-amber"
      style={{ fontSize: 10, padding: "1px 6px" }}
    >
      Partial
    </span>
  );
}

/* ─── Virtualised row window ──────────────────────────────────────────────── */
const PAGE_SIZE = 200;

function useVirtualRows(rows) {
  const [limit, setLimit] = useState(PAGE_SIZE);
  const sentinelRef = useRef(null);

  useEffect(() => {
    setLimit(PAGE_SIZE);
  }, [rows]);

  useEffect(() => {
    if (!sentinelRef.current) return;
    const obs = new IntersectionObserver(
      ([e]) => {
        if (e.isIntersecting)
          setLimit((l) => Math.min(l + PAGE_SIZE, rows.length));
      },
      { rootMargin: "400px" },
    );
    obs.observe(sentinelRef.current);
    return () => obs.disconnect();
  }, [rows.length]);

  return {
    visibleRows: rows.slice(0, limit),
    sentinelRef,
    hasMore: limit < rows.length,
  };
}

/* ─── Boot / Splash screen ─────────────────────────────────────────────────── */
const BOOT_STYLES = `
  @keyframes bt-bar {
    0%   { width: 0% }
    15%  { width: 22% }
    35%  { width: 45% }
    55%  { width: 62% }
    75%  { width: 80% }
    90%  { width: 91% }
    100% { width: 100% }
  }
  @keyframes bt-fade-in {
    from { opacity: 0; transform: translateY(10px); }
    to   { opacity: 1; transform: translateY(0); }
  }
  @keyframes bt-pulse-dot {
    0%, 80%, 100% { opacity: 0.2; transform: scale(0.8); }
    40%           { opacity: 1;   transform: scale(1.2); }
  }
  @keyframes bt-spin-ring { to { transform: rotate(360deg); } }
  @keyframes bt-count-up { from { opacity: 0.4; } to { opacity: 1; } }

  .bt-overlay {
    position: fixed; inset: 0; display: flex; align-items: center;
    justify-content: center; background: #f4f5f7; z-index: 900;
    font-family: 'DM Sans', sans-serif;
  }
  .bt-card {
    background: #ffffff; border: 1px solid #e4e7ec; border-radius: 16px;
    padding: 40px 48px; box-shadow: 0 20px 24px -4px rgba(16,24,40,.08), 0 8px 8px -4px rgba(16,24,40,.03);
    display: flex; flex-direction: column; align-items: center;
    gap: 28px; min-width: 340px; animation: bt-fade-in 0.3s ease both;
  }
  .bt-icon-ring {
    width: 56px; height: 56px; border-radius: 50%;
    border: 3px solid #e4e7ec; border-top-color: #1570ef;
    animation: bt-spin-ring 0.9s linear infinite;
  }
  .bt-title { font-size: 15px; font-weight: 600; color: #101828; text-align: center; }
  .bt-subtitle { font-size: 12.5px; color: #98a2b3; text-align: center; margin-top: -18px; font-family: 'DM Mono', monospace; }
  .bt-bar-track { width: 260px; height: 4px; background: #e4e7ec; border-radius: 99px; overflow: hidden; }
  .bt-bar-fill {
    height: 100%; border-radius: 99px;
    background: linear-gradient(90deg, #1570ef 0%, #60a5fa 100%);
    animation: bt-bar var(--bt-duration, 8s) cubic-bezier(.4,0,.2,1) both;
    will-change: width;
  }
  .bt-dots { display: flex; gap: 6px; align-items: center; }
  .bt-dot {
    width: 6px; height: 6px; border-radius: 50%; background: #1570ef;
    animation: bt-pulse-dot 1.4s ease-in-out infinite;
  }
  .bt-dot:nth-child(2) { animation-delay: 0.2s; }
  .bt-dot:nth-child(3) { animation-delay: 0.4s; }
  .bt-count { font-size: 13px; color: #475467; font-family: 'DM Mono', monospace; animation: bt-count-up 0.3s ease; }
  .bt-count strong { color: #101828; font-weight: 700; }

  /* ── Dark mode (driven by <html data-fol-theme="dark">) ── */
  :root[data-fol-theme="dark"] .bt-overlay { background: #070b16; }
  :root[data-fol-theme="dark"] .bt-card {
    background: #121a2c; border-color: rgba(148,163,184,0.18);
    box-shadow: 0 20px 40px -10px rgba(0,0,0,.7), 0 0 60px -28px rgba(124,58,237,.5);
  }
  :root[data-fol-theme="dark"] .bt-icon-ring { border-color: rgba(148,163,184,0.20); border-top-color: #818cf8; }
  :root[data-fol-theme="dark"] .bt-title { color: #e9eef8; }
  :root[data-fol-theme="dark"] .bt-subtitle { color: #8a97b4; }
  :root[data-fol-theme="dark"] .bt-bar-track { background: rgba(148,163,184,0.18); }
  :root[data-fol-theme="dark"] .bt-bar-fill { background: linear-gradient(90deg, #6366f1 0%, #8b5cf6 100%); }
  :root[data-fol-theme="dark"] .bt-dot { background: #818cf8; }
  :root[data-fol-theme="dark"] .bt-count { color: #aab6cf; }
  :root[data-fol-theme="dark"] .bt-count strong { color: #e9eef8; }
`;

function injectBootStyles() {
  const existing = document.getElementById("bt-styles");
  if (existing) {
    if (existing.textContent !== BOOT_STYLES) existing.textContent = BOOT_STYLES;
    return;
  }
  const s = document.createElement("style");
  s.id = "bt-styles";
  s.textContent = BOOT_STYLES;
  document.head.appendChild(s);
}

function BootScreen({ loadedCount, totalEstimate, durationHint }) {
  injectBootStyles();
  const dur = durationHint
    ? `${Math.max(3, Math.min(durationHint, 15))}s`
    : "10s";
  const pct =
    totalEstimate && loadedCount
      ? Math.min(Math.round((loadedCount / totalEstimate) * 100), 95)
      : null;

  return (
    <div className="bt-overlay">
      <div className="bt-card">
        <div className="bt-icon-ring" />
        <div>
          <div className="bt-title">Loading your orders…</div>
          <div className="bt-subtitle" style={{ marginTop: 4 }}>
            Please wait while we fetch everything
          </div>
        </div>
        <div
          className="bt-bar-track"
          title={pct != null ? `${pct}% loaded` : "Loading…"}
        >
          <div className="bt-bar-fill" style={{ "--bt-duration": dur }} />
        </div>
        {loadedCount > 0 ? (
          <div className="bt-count" key={loadedCount}>
            <strong>{loadedCount.toLocaleString()}</strong>
            {totalEstimate
              ? ` / ~${totalEstimate.toLocaleString()} orders`
              : " orders loaded so far…"}
          </div>
        ) : (
          <div className="bt-dots">
            <span className="bt-dot" />
            <span className="bt-dot" />
            <span className="bt-dot" />
          </div>
        )}
      </div>
    </div>
  );
}

/* ─── Delta sync toast ─────────────────────────────────────────────────────── */
function SyncIndicator({ syncing, lastSync }) {
  if (syncing)
    return (
      <span
        style={{
          fontSize: 11,
          color: "var(--text3)",
          display: "flex",
          alignItems: "center",
          gap: 4,
        }}
      >
        <span
          style={{
            width: 8,
            height: 8,
            borderRadius: "50%",
            border: "1.5px solid #e4e7ec",
            borderTopColor: "var(--accent)",
            animation: "spin .7s linear infinite",
            display: "inline-block",
          }}
        />
        Syncing…
      </span>
    );
  if (!lastSync) return null;
  if (lastSync === "live") {
    return (
      <span style={{ fontSize: 11, color: "var(--text3)" }}>
        Live updates on
      </span>
    );
  }
  return (
    <span style={{ fontSize: 11, color: "var(--text3)" }}>
      ↻ Synced {lastSync}
    </span>
  );
}


/* ═══════════════════════════════════════════════════════════════════════════
   CLIENT-SIDE FILTER — maps quick_status + other fields to row visibility
   ═══════════════════════════════════════════════════════════════════════════ */
function applyFilters(orders, filters) {
  const {
    search = "",
    quick_status = "",
    channel = "",
    date_from = "",
    date_to = "",
    last_days = "",
    // Legacy compat — kept so parent components that still pass old shape work
    payment_status = "",
    delivery_status = "",
    pending_invoice = false,
    order_status = "",
    affiliate_name = "",
  } = filters;

  const isRejected = (o) =>
    ["REJECTED", "REJ", "CANCELLED", "CANCELED"].includes(
      (o.order_status || "").toUpperCase(),
    );
  // Cancelled = rejected; its payment is cancelled too, so it is owed neither
  // a payment nor an invoice and must stay out of the "pending" filters.
  const isCancelled = (o) =>
    isRejected(o) || (o.payment_status || "").toLowerCase() === "cancelled";
  // An invoiced order is settled as far as payment chasing goes: once it has a
  // real invoice number it never shows as payment pending. "NA" is not one.
  const hasInvoice = (o) => {
    const inv = (o.invoice_number || "").trim().toUpperCase();
    return inv !== "" && inv !== "NA";
  };

  return orders.filter((o) => {
    const cust = o.customer || {};

    // ── Text search ──
    if (search) {
      const q = search.toLowerCase().trim();
      const hay = [
        o.order_id,
        cust.name,
        cust.mobile,
        o.awb_number,
        o.utr_number,
        o.channel,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }

    // ── Quick status (new unified filter) ──
    if (quick_status) {
      switch (quick_status) {
        case "payment_pending":
          if (isCancelled(o) || hasInvoice(o)) return false;
          if (o.payment_status?.toLowerCase() === "paid") return false;
          break;
        case "shipping_pending":
          // Paid but not yet shipped
          if (o.payment_status?.toLowerCase() !== "paid") return false;
          if (o.delivery_status?.toUpperCase() !== "NOT_SHIPPED") return false;
          break;
        case "serial_pending":
          // serial_status injected by backend or locally tracked
          // Treat missing serial_status as "none" (pending)
          if (o.serial_status === "complete") return false;
          break;
        case "invoice_pending": {
          if (isCancelled(o)) return false;
          const inv = (o.invoice_number || "").trim();
          if (inv && inv !== "") return false;
          break;
        }
        case "complete": {
          const inv = (o.invoice_number || "").trim();
          if (!inv || inv === "" || inv === "NA") return false;
          break;
        }
        default:
          break;
      }
    }

    // ── Order status (e.g. "rejected") ──
    if (order_status) {
      if (order_status.toLowerCase() === "rejected") {
        if (!isRejected(o)) return false;
      } else if ((o.order_status || "").toUpperCase() !== order_status.toUpperCase()) {
        return false;
      }
    }

    // ── Legacy compat filters (still work if passed) ──
    if (
      payment_status &&
      o.payment_status?.toLowerCase() !== payment_status.toLowerCase()
    )
      return false;
    if (payment_status.toLowerCase() === "pending" && (isCancelled(o) || hasInvoice(o)))
      return false;
    if (
      delivery_status &&
      o.delivery_status?.toUpperCase() !== delivery_status.toUpperCase()
    )
      return false;
    if (pending_invoice) {
      if (isCancelled(o)) return false;
      const inv = (o.invoice_number || "").trim();
      if (inv && inv !== "") return false;
    }

    // ── Affiliate ──
    if (affiliate_name && o.affiliate_name !== affiliate_name) return false;

    // ── Channel ──
    if (channel) {
      const ch = (o.channel || "").trim().toLowerCase();
      const target = channel.toLowerCase();
      if (target === "online") {
        if (!["online", "wix", "website"].includes(ch)) return false;
      } else {
        if (ch !== target) return false;
      }
    }

    // ── Today / Yesterday / Last N days (rolling window) ──
    if (last_days) {
      if (last_days === "today") {
        const start = new Date();
        start.setHours(0, 0, 0, 0); // 00:00 today
        if (new Date(o.created_at) < start) return false;
      } else if (last_days === "yesterday") {
        const start = new Date();
        start.setHours(0, 0, 0, 0);
        start.setDate(start.getDate() - 1); // 00:00 yesterday
        const end = new Date();
        end.setHours(0, 0, 0, 0); // 00:00 today
        const d = new Date(o.created_at);
        if (d < start || d >= end) return false;
      } else {
        const days = parseInt(last_days, 10);
        if (days > 0) {
          const cutoff = new Date();
          cutoff.setHours(0, 0, 0, 0);
          cutoff.setDate(cutoff.getDate() - (days - 1));
          if (new Date(o.created_at) < cutoff) return false;
        }
      }
    }

    // ── Date range ──
    if (date_from || date_to) {
      const d = new Date(o.created_at);
      if (date_from && d < new Date(date_from)) return false;
      if (date_to) {
        const end = new Date(date_to);
        end.setHours(23, 59, 59, 999);
        if (d > end) return false;
      }
    }

    return true;
  });
}

/* ═══════════════════════════════════════════════════════════════════════════
   MAIN COMPONENT
   ═══════════════════════════════════════════════════════════════════════════ */
export default function OrdersTable({
  orders = [],
  filters = {},
  onAction,
  onOrdersUpdate, // NEW: callback so parent can merge delta orders
  onOrdersDelete,
  isInitialLoading = false,
  isLoadingMore = false,
  loadedCount = 0,
  totalEstimate = null,
  invoiceLoading = {},
}) {
  injectStyles();

  const { isDemo } = useAccess();

  const [activeOrder, setActiveOrder] = useState(null);
  const [detailsCache, setDetailsCache] = useState({});
  const [loadingDetails, setLoadingDetails] = useState({});

  // Tracking is opened from the order ID once an order has shipped.
  const [trackOrder, setTrackOrder] = useState(null);
  const [podData, setPodData] = useState(null);

  // ── Live order-change state ──
  const [syncing, setSyncing] = useState(false);
  const [lastSync, setLastSync] = useState(null);
  const wsRef = useRef(null);
  const wsReconnectRef = useRef(null);
  const lastEventIdRef = useRef(null);

  const isBusy = isInitialLoading || isLoadingMore;

  const durationHint = useMemo(() => {
    if (!totalEstimate) return null;
    return Math.round(totalEstimate / 300);
  }, [totalEstimate]);

  const markSyncedNow = useCallback(() => {
    const now = new Date();
    setLastSync(
      now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    );
  }, []);

  const refreshOrderFromServer = useCallback(
    async (orderId) => {
      if (!orderId || !onOrdersUpdate) return;
      try {
        setSyncing(true);
        const res = await api.get(
          `/orders/summary/${encodeURIComponent(orderId)}`,
        );
        if (res.data?.order_id) onOrdersUpdate([res.data]);
        markSyncedNow();
      } catch (e) {
        console.warn("Order live refresh failed:", e?.message);
      } finally {
        setSyncing(false);
      }
    },
    [markSyncedNow, onOrdersUpdate],
  );

  /* ── Live refresh: websocket event → fetch only the changed order row ───── */
  useEffect(() => {
    if (isBusy) return;

    let stopped = false;

    const connect = () => {
      if (stopped) return;

      const ws = new WebSocket(getOrdersWsUrl(lastEventIdRef.current));
      wsRef.current = ws;
      let lastHeard = Date.now();
      let heartbeat = null;

      ws.onopen = () => {
        setLastSync("live");
        // A socket killed by a proxy, NAT or a sleeping laptop often never
        // fires onclose, and the table just stops updating. Ping, and treat
        // 60s of silence as dead so onclose reconnects (and replays the gap).
        heartbeat = window.setInterval(() => {
          if (Date.now() - lastHeard > 60000) ws.close();
          else if (ws.readyState === WebSocket.OPEN) ws.send("ping");
        }, 25000);
      };

      ws.onmessage = (event) => {
        lastHeard = Date.now();
        let payload;
        try {
          payload = JSON.parse(event.data);
        } catch {
          return;
        }

        if (payload.type === "orders_connected" && payload.last_id != null) {
          lastEventIdRef.current = Math.max(lastEventIdRef.current || 0, payload.last_id);
        }
        if (payload.type !== "orders_changed") return;
        if (payload.id) {
          lastEventIdRef.current = Math.max(lastEventIdRef.current || 0, payload.id);
        }
        // Tracking-only changes (services/shipment_tracker) touch nothing this
        // table shows; the Shipments page listens for them on the same socket.
        if (payload.action === "shipment") return;
        if (payload.action === "salespersons") {
          invalidateSalespersons();
          return;
        }

        if (payload.action === "deleted" && payload.order_id) {
          onOrdersDelete && onOrdersDelete(payload.order_id);
          markSyncedNow();
          return;
        }

        refreshOrderFromServer(payload.order_id);
      };

      ws.onerror = () => {
        ws.close();
      };

      ws.onclose = () => {
        window.clearInterval(heartbeat);
        if (stopped || wsRef.current !== ws) return;
        wsReconnectRef.current = window.setTimeout(connect, 5000);
      };
    };

    // Coming back to the tab/app: don't wait out the heartbeat to notice a
    // socket the OS closed while it was in the background.
    const onVisible = () => {
      const ws = wsRef.current;
      if (document.visibilityState !== "visible" || stopped) return;
      if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
        window.clearTimeout(wsReconnectRef.current);
        connect();
      }
    };
    document.addEventListener("visibilitychange", onVisible);

    connect();

    return () => {
      stopped = true;
      document.removeEventListener("visibilitychange", onVisible);
      if (wsReconnectRef.current) {
        window.clearTimeout(wsReconnectRef.current);
        wsReconnectRef.current = null;
      }
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [isBusy, markSyncedNow, onOrdersDelete, refreshOrderFromServer]);

  /* ── Client-side filter + enrichment ──
     Demo accounts only ever see mTm-invoiced orders or ones with no invoice yet
     — the same rule the dashboard's Today's Orders applies. */
  const demoOrders = useMemo(
    () => demoVisibleOrders(orders, isDemo),
    [orders, isDemo],
  );

  const filtered = useMemo(
    () => applyFilters(demoOrders, filters),
    [demoOrders, filters],
  );

  const deduped = useMemo(() => {
    const seen = new Set();
    return filtered.filter((o) => {
      if (seen.has(o.order_id)) return false;
      seen.add(o.order_id);
      return true;
    });
  }, [filtered]);

  const {
    visibleRows,
    sentinelRef,
    hasMore: hasMoreVirtual,
  } = useVirtualRows(deduped);

  /* ── Optimistic local update helper ─────────────────────────────────────
     Mutates the order in-place in the parent orders array via onOrdersUpdate.
     This gives instant feedback without any re-fetch.
     ─────────────────────────────────────────────────────────────────────── */
  const applyLocalUpdate = useCallback(
    (orderId, patch) => {
      if (onOrdersUpdate) {
        // Wrap in the same shape as delta-sync response
        const current = orders.find((o) => o.order_id === orderId);
        if (current) {
          const updatedOrder = { ...current, ...patch, order_id: orderId };
          onOrdersUpdate([updatedOrder]);
          setActiveOrder((active) =>
            active?.order_id === orderId ? { ...active, ...patch } : active,
          );
        }
      }
    },
    [orders, onOrdersUpdate],
  );

  /* ── Open detail lightbox ── */
  const openOrder = useCallback(
    async (order) => {
      setActiveOrder(order);
      const id = order.order_id;
      if (detailsCache[id]) return;
      setLoadingDetails((p) => ({ ...p, [id]: true }));
      try {
        const res = await api.get(`/orders/${encodeURIComponent(id)}/details`);
        setDetailsCache((p) => ({ ...p, [id]: res.data }));
      } catch (e) {
        console.error(e);
      } finally {
        setLoadingDetails((p) => ({ ...p, [id]: false }));
      }
    },
    [detailsCache],
  );

  /* ── Print POD from the tracking modal ── */
  const handlePrintPOD = useCallback(async (orderId) => {
    try {
      const res = await api.get(`/delhivery/pod-data/${encodeURIComponent(orderId)}`);
      setPodData(res.data);
      setTrackOrder(null);
    } catch {
      toast.error("Failed to load POD data");
    }
  }, []);

  /* ── Action handler: intercepts actions for optimistic updates ─────────
     After calling the real onAction (parent), we patch the local state
     immediately so the row reflects the change without waiting for a sync.
     ─────────────────────────────────────────────────────────────────────── */
  const handleAction = useCallback(
    async (id, action, payload) => {
      // Call parent handler first (makes the API call)
      if (onAction) await onAction(id, action, payload);

      // Optimistic local patches
      switch (action) {
        case "toggle-payment":
          // We don't know current state here, so invalidate and let sync handle it
          // But we DO know from context — find the order
          {
            const o = orders.find((x) => x.order_id === id);
            if (o) {
              const newStatus =
                o.payment_status === "paid" ? "pending" : "paid";
              applyLocalUpdate(id, {
                payment_status: newStatus,
                ...(newStatus === "paid" ? { payment_type: "prepaid" } : {}),
                order_status: newStatus === "paid" ? "APPR" : "PEND",
              });
            }
          }
          break;
        case "mark-fulfilled":
          applyLocalUpdate(id, { delivery_status: "READY" });
          break;
        case "mark-delhivery":
          applyLocalUpdate(id, {
            delivery_status: "SHIPPED",
            awb_number: payload || "To be assigned",
          });
          break;
        case "update-awb":
          applyLocalUpdate(id, {
            awb_number: payload,
            delivery_status: payload ? "SHIPPED" : "NOT_SHIPPED",
          });
          break;
        case "update-invoice-number":
          applyLocalUpdate(id, { invoice_number: payload });
          break;
        case "create-invoice":
          // invoice number comes back from api — trigger details refresh
          break;
        case "mark-invoiced":
          applyLocalUpdate(id, { order_status: "COMPLETED" });
          break;
        case "reject":
          applyLocalUpdate(id, {
            order_status: "REJECTED",
            invoice_number: "NA",
          });
          break;
        case "update-remarks":
          setDetailsCache((p) => ({
            ...p,
            [id]: { ...p[id], remarks: payload },
          }));
          break;
        case "refresh":
          // Invalidate details cache and re-fetch details silently
          setDetailsCache((p) => {
            const c = { ...p };
            delete c[id];
            return c;
          });
          try {
            const res = await api.get(
              `/orders/${encodeURIComponent(id)}/details`,
            );
            setDetailsCache((p) => ({ ...p, [id]: res.data }));
            const rowPatch = {};
            if (res.data?.serial_status) {
              rowPatch.serial_status = res.data.serial_status;
            }
            if ("invoice_number" in res.data) {
              rowPatch.invoice_number = res.data.invoice_number;
            }
            if ("total_amount" in res.data) {
              rowPatch.total_amount = res.data.total_amount;
            }
            if ("total_items" in res.data) {
              rowPatch.total_items = res.data.total_items;
            }
            if ("payment_status" in res.data) {
              rowPatch.payment_status = res.data.payment_status;
            }
            if ("payment_type" in res.data) {
              rowPatch.payment_type = res.data.payment_type;
            }
            if ("order_status" in res.data) {
              rowPatch.order_status = res.data.order_status;
            }
            if ("utr_number" in res.data) {
              rowPatch.utr_number = res.data.utr_number;
            }
            if ("send_whatsapp" in res.data) {
              rowPatch.send_whatsapp = res.data.send_whatsapp;
            }
            // Pushing happens in the lightbox, so the row learns its AWB and
            // courier through this refresh — without these the order ID keeps its
            // unshipped styling until a full reload.
            if ("awb_number" in res.data) {
              rowPatch.awb_number = res.data.awb_number;
              rowPatch.delivery_status = res.data.awb_number ? "SHIPPED" : "NOT_SHIPPED";
            }
            if ("courier_partner" in res.data) {
              rowPatch.courier_partner = res.data.courier_partner;
            }
            if (Object.keys(rowPatch).length > 0) {
              applyLocalUpdate(id, rowPatch);
            }
          } catch (e) {
            console.error(e);
          }
          break;
        default:
          break;
      }
    },
    [onAction, applyLocalUpdate, orders],
  );

  /* ── Boot screen ── */
  if (isBusy) {
    return (
      <>
        <ToastContainer />
        <BootScreen
          loadedCount={loadedCount}
          totalEstimate={totalEstimate}
          durationHint={durationHint}
        />
      </>
    );
  }

  /* ── Fully loaded: render table ── */
  return (
    <div className="ot-wrap">
      <ToastContainer />

      <div className="ot-table-wrap">
        {deduped.length === 0 ? (
          <div className="ot-empty">
            <div style={{ fontSize: 32, marginBottom: 8 }}>📭</div>
            No orders match your filters.
          </div>
        ) : (
          <>
            <div className="ot-table-scroll">
              <table className="ot-table">
                <colgroup>
                  <col className="col-date" />
                  <col className="col-orderid" />
                  <col className="col-customer" />
                  <col className="col-mobile" />
                  <col className="col-items ot-col-hide-md" />
                  <col className="col-amount" />
                  <col className="col-channel ot-col-hide-sm" />
                  <col className="col-payment" />
                  <col className="col-delivery" />
                  <col className="col-fulfill ot-col-hide-sm" />
                  <col className="col-invoice" />
                </colgroup>
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Order ID</th>
                    <th>Customer</th>
                    <th>Mobile</th>
                    <th
                      className="ot-col-hide-md"
                      style={{ textAlign: "center" }}
                    >
                      Qty
                    </th>
                    <th>Amount</th>
                    <th className="ot-col-hide-sm">Channel</th>
                    <th>Payment</th>
                    <th>Delivery</th>
                    <th className="ot-col-hide-sm">Status</th>
                    <th>Invoice</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleRows.map((order) => {
                    const cust = order.customer || {};
                    // Colour the order ID by courier: blue = Ekart, red = Delhivery.
                    // Unshipped orders have no courier and keep the default accent.
                    const rowCourier = courierOf(order);
                    const rowTheme = courierTheme(rowCourier);
                    return (
                      <tr key={order.order_id} onClick={() => openOrder(order)}>
                        <td style={{ color: "var(--text2)" }}>
                          {fmtDate(order.created_at)}
                        </td>
                        <td>
                          {/* Shipped: the ID tracks. Unshipped: it's inert and the
                              row click still opens the lightbox. */}
                          {rowTheme ? (
                            <span
                              className="order-id order-id-track"
                              style={{ color: rowTheme.cssVar }}
                              title={`Track with ${rowTheme.label} — ${order.awb_number}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                setTrackOrder(order);
                              }}
                            >
                              {order.order_id}
                            </span>
                          ) : (
                            <span className="order-id">{order.order_id}</span>
                          )}
                        </td>
                        <td style={{ fontWeight: 500 }}>{cust.name || "—"}</td>
                        <td
                          style={{
                            fontFamily: "'DM Mono',monospace",
                            fontSize: "11.5px",
                            color: "var(--text2)",
                          }}
                        >
                          {cust.mobile ? (
                            // Session is resolved on click, so this adds no work
                            // to rendering or fetching the orders list.
                            <button
                              type="button"
                              onClick={(e) => {
                                // Row click opens the order lightbox — keep the
                                // number scoped to the chat preview only.
                                e.stopPropagation();
                                openChatPeek({ phone: cust.mobile, name: cust.name });
                              }}
                              title="Read this WhatsApp chat"
                              style={{
                                background: "none",
                                border: "none",
                                padding: 0,
                                font: "inherit",
                                color: "var(--green)",
                                textDecoration: "underline",
                                cursor: "pointer",
                              }}
                            >
                              {cust.mobile}
                            </button>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td
                          className="ot-col-hide-md"
                          style={{ color: "var(--text2)", textAlign: "center" }}
                        >
                          {order.total_items ?? "—"}
                        </td>
                        <td style={{ fontWeight: 600 }}>
                          {fmtCurrency(order.total_amount)}
                        </td>
                        <td className="ot-col-hide-sm">
                          <span
                            className={`badge ${order.channel?.toLowerCase() === "offline" ? "badge-purple" : "badge-blue"}`}
                          >
                            {order.channel || "—"}
                          </span>
                        </td>

                        {/* Payment + UTR */}
                        <td>
                          <div
                            style={{
                              display: "flex",
                              flexDirection: "column",
                              gap: 3,
                            }}
                          >
                            <PaymentBadge status={order.payment_status} />
                            {order.payment_status?.toLowerCase() === "paid" &&
                              order.utr_number && (
                                <span
                                  style={{
                                    fontFamily: "'DM Mono', monospace",
                                    fontSize: 10,
                                    color: "var(--green)",
                                    lineHeight: 1.2,
                                  }}
                                >
                                  {order.utr_number}
                                </span>
                              )}
                          </div>
                        </td>

                        {/* Delivery */}
                        <td>
                          <DeliveryCell order={order} />
                        </td>

                        {/* Status — auto-derived */}
                        <td className="ot-col-hide-sm">
                          <div
                            style={{
                              display: "flex",
                              flexDirection: "column",
                              gap: 3,
                            }}
                          >
                            <LifecycleBadge order={order} />
                            <SerialBadge status={order.serial_status} />
                          </div>
                        </td>

                        {/* Invoice */}
                        <td>
                          <InvoiceCell
                            invoiceNumber={order.invoice_number}
                            orderStatus={order.order_status}
                          />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {hasMoreVirtual && (
              <div ref={sentinelRef} className="ot-load-more">
                Loading more rows…
              </div>
            )}
          </>
        )}
      </div>

      {/* ── Footer: count + sync indicator ── */}
      <div
        style={{
          marginTop: 10,
          fontSize: 12,
          color: "var(--text3)",
          display: "flex",
          alignItems: "center",
          gap: 12,
          flexWrap: "wrap",
        }}
      >
        <span>
          Showing {Math.min(visibleRows.length, deduped.length)} of{" "}
          {deduped.length} filtered
          {demoOrders.length !== deduped.length ? ` (${demoOrders.length} total)` : ""}
        </span>
        <SyncIndicator syncing={syncing} lastSync={lastSync} />
      </div>

      {activeOrder && (
        <OrderLightbox
          order={
            orders.find((o) => o.order_id === activeOrder.order_id) || activeOrder
          }
          details={detailsCache[activeOrder.order_id]}
          loading={loadingDetails[activeOrder.order_id]}
          invoiceLoading={invoiceLoading[activeOrder.order_id]}
          onClose={() => setActiveOrder(null)}
          onAction={handleAction}
        />
      )}

      {trackOrder && (
        <TrackingModal
          waybill={trackOrder.awb_number}
          orderId={trackOrder.order_id}
          courier={courierOf(trackOrder)}
          onClose={() => setTrackOrder(null)}
          onPrintPOD={() => handlePrintPOD(trackOrder.order_id)}
        />
      )}

      {podData && <OfflinePOD data={podData} onClose={() => setPodData(null)} />}
    </div>
  );
}
