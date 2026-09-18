import { useCallback, useEffect, useRef, useState } from "react";
import api from "../../api/axiosInstance";
import { injectStyles } from "./styles";
import { toast, ToastContainer } from "./ToastSystem";
import { downloadShipments, fmtDate, getOrdersWsUrl } from "./helpers";
import { courierTheme } from "./courierTheme";
import TrackingModal from "./TrackingModal";
import OfflinePOD from "./OfflinePOD";
import { openChatPeek } from "../../chat/chatPeekBus";

/* Every parcel pushed to a courier, worst first. Data comes from the one
   shipment_tracking table (services/shipment_tracker.py); nothing here talks
   to a courier directly. The row is one DOM for phone and desktop — a grid
   that collapses to a single column under 900px — so there is no second
   "mobile" rendering to keep in step. */

const TABS = [
  ["delayed", "⏰ Delayed"],
  ["ndr", "⚠️ NDR"],
  ["active", "🚚 Active"],
  ["delivered", "✅ Delivered"],
  ["rto", "↩️ RTO"],
  ["all", "All"],
];

// Delivery attempts so far. Delhivery reports them; Ekart's are counted from
// its "Out for Delivery" scans (services/shipment_tracker.classify_ekart).
const ATTEMPT_OPTIONS = [
  ["", "Any attempts"],
  ["0", "Not attempted"],
  ["1", "1 attempt"],
  ["2", "2 attempts"],
  ["3+", "3+ attempts"],
];

const STATE_BADGE = {
  in_transit: ["badge-blue", "In transit"],
  ndr: ["badge-amber", "NDR"],
  delivered: ["badge-green", "Delivered"],
  rto: ["badge-purple", "RTO"],
  cancelled: ["badge-gray", "Cancelled"],
  unknown: ["badge-gray", "No tracking"],
};

const STYLES = `
  .sp-wrap { font-family: 'DM Sans', sans-serif; color: var(--text); }
  .sp-tabs {
    display: flex; gap: 6px; overflow-x: auto; padding: 8px 0; margin-bottom: 8px;
    position: sticky; top: 0; z-index: 5; background: var(--bg);
    scrollbar-width: none; -webkit-overflow-scrolling: touch;
  }
  .sp-tabs::-webkit-scrollbar { display: none; }
  .sp-tab {
    flex: 0 0 auto; display: inline-flex; align-items: center; gap: 6px;
    padding: 7px 12px; border-radius: 999px; border: 1px solid var(--border2);
    background: var(--surface); color: var(--text2); font: inherit; font-size: 12.5px;
    font-weight: 500; cursor: pointer; white-space: nowrap;
  }
  .sp-tab.on { background: var(--accent); border-color: var(--accent); color: #fff; }
  .sp-tab .n {
    min-width: 18px; padding: 0 6px; border-radius: 999px; font-size: 11px;
    background: var(--surface2); color: var(--text2); text-align: center;
  }
  .sp-tab.on .n { background: rgba(255,255,255,.25); color: #fff; }
  .sp-tab.hot .n { background: var(--red); color: #fff; }
  .sp-tab.warm .n { background: var(--amber); color: #fff; }
  .sp-bar {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    flex-wrap: wrap; margin-bottom: 10px; font-size: 12px; color: var(--text3);
  }
  .sp-select {
    font: inherit; font-size: 12.5px; padding: 6px 8px; border-radius: 8px;
    border: 1px solid var(--border2); background: var(--surface); color: var(--text);
  }
  .sp-list { display: flex; flex-direction: column; gap: 8px; }
  .sp-row {
    display: grid; gap: 4px 14px; align-items: center; cursor: pointer;
    grid-template-columns: minmax(200px, 1.5fr) minmax(140px, 1fr) minmax(220px, 2fr) minmax(150px, 1.2fr) auto;
    padding: 10px 14px; border: 1px solid var(--border); border-radius: var(--radius-lg);
    background: var(--surface); box-shadow: var(--shadow-sm); transition: background .15s;
  }
  .sp-row:hover { background-color: var(--surface2); }
  /* Tints are layered over the opaque surface, not composited onto whatever
     shell is behind the row: the dark tokens are translucent, and a
     translucent amber over a light shell is cream with white text on it. */
  .sp-row.ndr  { background-image: linear-gradient(var(--amber-bg), var(--amber-bg)); border-color: var(--amber); }
  .sp-row.late { background-image: linear-gradient(var(--red-bg), var(--red-bg)); border-color: var(--red); }
  .sp-row.handled { opacity: .6; }
  .sp-row.focus { outline: 3px solid var(--accent); animation: sp-flash 1.2s ease 2; }
  @keyframes sp-flash { 50% { outline-color: transparent; } }
  .sp-main { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  .sp-id { font-family: 'DM Mono', monospace; font-weight: 600; font-size: 13px; }
  .sp-awb { font-family: 'DM Mono', monospace; font-size: 11px; color: var(--text3); }
  .sp-cust { font-size: 13px; font-weight: 500; display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: baseline; }
  .sp-phone {
    background: none; border: none; padding: 0; font: inherit; font-family: 'DM Mono', monospace;
    font-size: 11.5px; color: var(--green); text-decoration: underline; cursor: pointer;
  }
  .sp-scan { font-size: 12.5px; color: var(--text); }
  .sp-scan small { color: var(--text3); }
  .sp-meta { font-size: 11.5px; color: var(--text2); display: flex; flex-wrap: wrap; gap: 4px 10px; }
  .sp-act { display: flex; gap: 6px; justify-content: flex-end; }
  .sp-empty { text-align: center; padding: 40px 16px; color: var(--text3); font-size: 13px; }
  @media (max-width: 900px) {
    .sp-row { grid-template-columns: 1fr; gap: 6px; padding: 12px; }
    .sp-act { justify-content: flex-start; }
  }
`;

function injectShipmentStyles() {
  if (document.getElementById("sp-styles")) return;
  const s = document.createElement("style");
  s.id = "sp-styles";
  s.textContent = STYLES;
  document.head.appendChild(s);
}

function ago(value) {
  if (!value) return "";
  const ms = Date.now() - new Date(value).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "";
  const m = Math.round(ms / 60000);
  if (m < 2) return "just now";
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}

function lateLabel(minutes) {
  const d = Math.floor(minutes / 1440);
  const h = Math.floor((minutes % 1440) / 60);
  return `${d ? `${d}d ` : ""}${h}h late`;
}

export default function ShipmentsPage({ focusOrderId, onFocusConsumed }) {
  injectStyles();
  injectShipmentStyles();

  const [tab, setTab] = useState(null); // decided once the first summary lands
  const [attempts, setAttempts] = useState("");
  const [summary, setSummary] = useState(null);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [polling, setPolling] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [trackOrder, setTrackOrder] = useState(null);
  const [podData, setPodData] = useState(null);
  const [focused, setFocused] = useState(null);
  const rowRefs = useRef({});

  const loadSummary = useCallback(async () => {
    try {
      const res = await api.get("/couriers/shipments/summary");
      setSummary(res.data);
      return res.data;
    } catch {
      return null;
    }
  }, []);

  const loadRows = useCallback(async (which, tries = "") => {
    if (!which) return;
    setLoading(true);
    try {
      const res = await api.get("/couriers/shipments", { params: { filter: which, attempts: tries || undefined } });
      setRows(res.data?.rows || []);
    } catch (e) {
      toast.error(e?.response?.data?.detail || "Failed to load shipments");
    } finally {
      setLoading(false);
    }
  }, []);

  /* First landing: the tab that needs attention. A packet deep-link always
     goes to "all" so the row is guaranteed to be in the list. */
  useEffect(() => {
    if (tab) return;
    if (focusOrderId) {
      setTab("all");
      return;
    }
    loadSummary().then((s) => {
      setTab(s?.delayed > 0 ? "delayed" : s?.ndr > 0 ? "ndr" : "active");
    });
  }, [tab, focusOrderId, loadSummary]);

  useEffect(() => {
    loadRows(tab, attempts);
    loadSummary();
  }, [tab, attempts, loadRows, loadSummary]);

  /* Live: the tracker writes one "shipment" relay event per cycle on the same
     /orders/ws the Orders table uses — no timers, no new route. */
  useEffect(() => {
    let stopped = false;
    let ws;
    let timer;
    let debounce;
    const connect = () => {
      if (stopped) return;
      ws = new WebSocket(getOrdersWsUrl());
      ws.onmessage = (event) => {
        let p;
        try {
          p = JSON.parse(event.data);
        } catch {
          return;
        }
        if (p.type !== "orders_changed" || p.action !== "shipment") return;
        window.clearTimeout(debounce);
        debounce = window.setTimeout(() => {
          loadRows(tab, attempts);
          loadSummary();
        }, 400);
      };
      ws.onerror = () => ws.close();
      ws.onclose = () => {
        if (!stopped) timer = window.setTimeout(connect, 5000);
      };
    };
    connect();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      window.clearTimeout(debounce);
      ws?.close();
    };
  }, [tab, attempts, loadRows, loadSummary]);

  /* A notification tap (or ?shipment=…) lands on its packet: scroll, flash, open. */
  useEffect(() => {
    if (!focusOrderId || loading) return;
    const row = rows.find((r) => r.order_id === focusOrderId);
    if (!row) return;
    setFocused(focusOrderId);
    rowRefs.current[focusOrderId]?.scrollIntoView({ block: "center", behavior: "smooth" });
    setTrackOrder(row);
    onFocusConsumed?.();
  }, [focusOrderId, rows, loading, onFocusConsumed]);

  const pollNow = async () => {
    setPolling(true);
    try {
      const res = await api.post("/couriers/shipments/poll");
      toast.success(`Checked ${res.data?.polled ?? 0} parcels · ${res.data?.changed ?? 0} updated`);
      await Promise.all([loadRows(tab, attempts), loadSummary()]);
    } catch (e) {
      toast.error(e?.response?.data?.detail || "Refresh failed");
    } finally {
      setPolling(false);
    }
  };

  const toggleHandled = async (e, row) => {
    e.stopPropagation();
    try {
      const res = await api.post(`/couriers/shipments/${encodeURIComponent(row.order_id)}/handled`);
      setRows((rs) =>
        rs.map((r) => (r.order_id === row.order_id ? { ...r, handled_at: res.data.handled_at } : r)),
      );
    } catch {
      toast.error("Could not update");
    }
  };

  const printPOD = async (orderId) => {
    try {
      const res = await api.get(`/delhivery/pod-data/${encodeURIComponent(orderId)}`);
      setPodData(res.data);
      setTrackOrder(null);
    } catch {
      toast.error("Failed to load POD data");
    }
  };

  const exportExcel = async () => {
    setExporting(true);
    try {
      await downloadShipments(tab, attempts);
    } catch (e) {
      toast.error(e?.response?.data?.detail || "Export failed");
    } finally {
      setExporting(false);
    }
  };

  const count = (key) => summary?.[key] ?? "";

  return (
    <div className="sp-wrap">
      <ToastContainer />

      <div className="sp-tabs">
        {TABS.map(([key, label]) => (
          <button
            key={key}
            type="button"
            className={`sp-tab ${tab === key ? "on" : ""} ${
              key === "delayed" && summary?.delayed > 0 ? "hot" : key === "ndr" && summary?.ndr > 0 ? "warm" : ""
            }`}
            onClick={() => setTab(key)}
          >
            {label}
            <span className="n">{count(key === "all" ? "total" : key)}</span>
          </button>
        ))}
      </div>

      <div className="sp-bar">
        <span>
          {summary?.polled_at ? `Couriers last checked ${ago(summary.polled_at)}` : "Not checked yet"}
          {" · "}delayed = more than a day past the courier's EDD
        </span>
        <span style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          <select
            className="sp-select"
            value={attempts}
            onChange={(e) => setAttempts(e.target.value)}
            title="Filter by delivery attempts made so far"
          >
            {ATTEMPT_OPTIONS.map(([v, label]) => (
              <option key={v} value={v}>
                {label}
              </option>
            ))}
          </select>
          <button
            className="lb-btn lb-btn-secondary"
            onClick={exportExcel}
            disabled={exporting || !tab || rows.length === 0}
            title="This tab as an Excel sheet, rows coloured as here — to share with a client"
          >
            {exporting ? "Preparing…" : "⬇ Excel"}
          </button>
          <button className="lb-btn lb-btn-secondary" onClick={pollNow} disabled={polling}>
            {polling ? "Checking…" : "↻ Check couriers now"}
          </button>
        </span>
      </div>

      {loading && rows.length === 0 ? (
        <div className="sp-empty">Loading…</div>
      ) : rows.length === 0 ? (
        <div className="sp-empty">
          <div style={{ fontSize: 28, marginBottom: 6 }}>{(tab === "delayed" || tab === "ndr") && !attempts ? "🎉" : "📭"}</div>
          Nothing here.
        </div>
      ) : (
        <div className="sp-list">
          {rows.map((row) => {
            const theme = courierTheme(row.courier);
            const [stateClass, stateLabel] = STATE_BADGE[row.state] || STATE_BADGE.unknown;
            const late = Number(row.is_delayed) === 1;
            const ndr = row.state === "ndr";
            const cls = [
              "sp-row",
              late && !row.handled_at ? "late" : "",
              ndr && !late && !row.handled_at ? "ndr" : "",
              row.handled_at ? "handled" : "",
              focused === row.order_id ? "focus" : "",
            ].join(" ");
            return (
              <div
                key={row.order_id}
                ref={(el) => (rowRefs.current[row.order_id] = el)}
                className={cls}
                onClick={() => setTrackOrder(row)}
                title="Open tracking timeline"
              >
                <div className="sp-main">
                  <span className="sp-id" style={{ color: theme?.cssVar }}>
                    {row.order_id}
                  </span>
                  <span className={`badge ${theme?.badgeClass || "badge-gray"}`}>
                    {theme?.icon} {theme?.label || row.courier}
                  </span>
                  <span className="sp-awb">{row.awb}</span>
                  {late && <span className="badge badge-red">⏰ {lateLabel(row.minutes_past_edd)}</span>}
                  {ndr && <span className="badge badge-amber">⚠️ {row.ndr_reason || "Attempt failed"}</span>}
                  {!late && !ndr && <span className={`badge ${stateClass}`}>{stateLabel}</span>}
                  {row.handled_at && <span className="badge badge-green">✓ Handled</span>}
                </div>

                <div className="sp-cust">
                  <span>{row.customer_name || "—"}</span>
                  {row.customer_mobile && (
                    <button
                      type="button"
                      className="sp-phone"
                      title="Open WhatsApp chat"
                      onClick={(e) => {
                        e.stopPropagation();
                        openChatPeek({ phone: row.customer_mobile, name: row.customer_name });
                      }}
                    >
                      {row.customer_mobile}
                    </button>
                  )}
                </div>

                <div className="sp-scan">
                  {row.last_scan || row.status || "No scans yet"}
                  {row.last_scan_at && <small> · {ago(row.last_scan_at)}</small>}
                </div>

                <div className="sp-meta">
                  <span>Shipped {fmtDate(row.shipped_at)}</span>
                  <span>EDD {row.edd ? fmtDate(row.edd) : "—"}</span>
                  {row.attempts > 0 && (
                    <span>
                      {row.attempts} attempt{row.attempts === 1 ? "" : "s"}
                    </span>
                  )}
                  {row.delivered_at && <span>Delivered {fmtDate(row.delivered_at)}</span>}
                </div>

                <div className="sp-act">
                  {(late || ndr || row.handled_at) && (
                    <button
                      className={`lb-btn lb-btn-sm ${row.handled_at ? "lb-btn-secondary" : "lb-btn-primary"}`}
                      onClick={(e) => toggleHandled(e, row)}
                      title="Ticket raised / customer called — clears the alert for everyone"
                    >
                      {row.handled_at ? "Undo handled" : "Mark handled"}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {trackOrder && (
        <TrackingModal
          waybill={trackOrder.awb}
          orderId={trackOrder.order_id}
          courier={trackOrder.courier}
          onClose={() => setTrackOrder(null)}
          onPrintPOD={() => printPOD(trackOrder.order_id)}
        />
      )}
      {podData && <OfflinePOD data={podData} onClose={() => setPodData(null)} />}
    </div>
  );
}
