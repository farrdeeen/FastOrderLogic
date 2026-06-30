// src/dashboard/DashboardPage.jsx
import { useEffect, useState, useCallback, useRef } from "react";
import { UserButton } from "@clerk/clerk-react";
import SalesOverviewSection from "./SalesOverviewSection";
import TodaysOrders from "./TodaysOrders";
import {
  useThemeController,
  DashThemeContext,
  injectDashChrome,
} from "./theme";
import { ThemeToggle, DashFx } from "./ThemeFx";
import {
  fetchDashboardStats,
  fetchAiFailures,
  fetchRecentConversations,
  fetchInvoicePending,
  updateInvoiceNumberForOrders,
  fetchStockReconStatus,
  fetchStockReconLogs,
  startStockRecon,
  stopStockRecon,
  completeStockRecon,
  fetchTrainingDocInfo,
  uploadTrainingDoc,
  deleteTrainingDoc,
  getOrdersWsUrl,
} from "./dashboardApi";

const STOCK_RECON_STORAGE_KEY = "fol_stock_recon_in_progress";

// ─── Tiny sparkline SVG ───────────────────────────────────────────────────────
function Sparkline({ data, color = "#6ee7b7", height = 36 }) {
  if (!data || data.length === 0) return null;
  const vals = data.map((d) => d.count);
  const max = Math.max(...vals, 1);
  const w = 120;
  const h = height;
  const pts = vals
    .map((v, i) => `${(i / (vals.length - 1)) * w},${h - (v / max) * h}`)
    .join(" ");
  return (
    <svg
      width={w}
      height={h}
      viewBox={`0 0 ${w} ${h}`}
      style={{ display: "block" }}
    >
      <polyline
        points={pts}
        fill="none"
        stroke={color}
        strokeWidth="2"
        strokeLinejoin="round"
        strokeLinecap="round"
        opacity="0.85"
      />
      {vals.map((v, i) => (
        <circle
          key={i}
          cx={(i / (vals.length - 1)) * w}
          cy={h - (v / max) * h}
          r={i === vals.length - 1 ? 3.5 : 2}
          fill={color}
          opacity={i === vals.length - 1 ? 1 : 0.5}
        />
      ))}
    </svg>
  );
}

// ─── Stat card ────────────────────────────────────────────────────────────────
function StatCard({
  label,
  value,
  sub,
  sparkData,
  sparkColor,
  accent,
  icon,
  loading,
}) {
  return (
    <div style={styles.statCard}>
      <div style={styles.statCardTop}>
        <div
          style={{
            ...styles.statIcon,
            background: accent + "18",
            color: accent,
          }}
        >
          {icon}
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={styles.statLabel}>{label}</div>
          <div style={styles.statValue}>
            {loading ? <span style={styles.skeleton}>——</span> : (value ?? "—")}
          </div>
          {sub && !loading && <div style={styles.statSub}>{sub}</div>}
        </div>
        {sparkData && !loading && (
          <div style={{ flexShrink: 0 }}>
            <Sparkline data={sparkData} color={sparkColor || accent} />
          </div>
        )}
      </div>
    </div>
  );
}

// ─── Section header ───────────────────────────────────────────────────────────
function SectionHeader({ title, action }) {
  return (
    <div style={styles.sectionHeader}>
      <span style={styles.sectionTitle}>{title}</span>
      {action}
    </div>
  );
}

// ─── Badge ────────────────────────────────────────────────────────────────────
function Badge({ label, variant = "default" }) {
  const colors = {
    default: { bg: "var(--dt-surface2)", color: "var(--dt-text3)" },
    success: { bg: "var(--dt-okBg)", color: "var(--dt-successFg)" },
    danger: { bg: "var(--dt-dangerBg)", color: "var(--dt-dangerFg)" },
    warning: { bg: "var(--dt-warnBg)", color: "var(--dt-warnFg)" },
    info: { bg: "var(--dt-infoBg)", color: "var(--dt-infoFg)" },
  };
  const c = colors[variant] || colors.default;
  return (
    <span style={{ ...styles.badge, background: c.bg, color: c.color }}>
      {label}
    </span>
  );
}

function formatAmount(value) {
  const amount = Number(value || 0);
  return amount.toLocaleString("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  });
}

function useIsMobile(maxWidth = 768) {
  const [isMobile, setIsMobile] = useState(() =>
    typeof window === "undefined"
      ? false
      : window.matchMedia(`(max-width: ${maxWidth}px)`).matches,
  );

  useEffect(() => {
    if (typeof window === "undefined") return undefined;
    const query = window.matchMedia(`(max-width: ${maxWidth}px)`);
    const onChange = (event) => setIsMobile(event.matches);
    setIsMobile(query.matches);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, [maxWidth]);

  return isMobile;
}

function publishStockReconBanner(run) {
  if (typeof window === "undefined") return;
  const payload = run
    ? {
        active: true,
        run_id: run.run_id,
        week_start: run.week_start,
        week_end: run.week_end,
      }
    : { active: false };

  if (run) {
    window.localStorage.setItem(STOCK_RECON_STORAGE_KEY, JSON.stringify(payload));
  } else {
    window.localStorage.removeItem(STOCK_RECON_STORAGE_KEY);
  }

  window.dispatchEvent(
    new CustomEvent("stock-recon:status", { detail: payload }),
  );
}

function InvoicePendingSection({
  items,
  loading,
  isMobile = false,
  invoiceValues = {},
  invoiceSaving = {},
  invoiceMessages = {},
  onInvoiceChange,
  onInvoiceSave,
}) {
  const customers = items || [];
  const pendingOrders = customers.reduce(
    (sum, customer) => sum + Number(customer.order_count || 0),
    0,
  );

  return (
    <div style={isMobile ? { ...styles.card, ...styles.cardMobile } : styles.card}>
      <SectionHeader
        title="Invoice Pending"
        action={
          !loading && customers.length > 0 ? (
            <span style={styles.sectionMeta}>
              {customers.length} customers · {pendingOrders} orders
            </span>
          ) : null
        }
      />
      {loading ? (
        <div style={styles.emptyState}>Loading…</div>
      ) : customers.length === 0 ? (
        <div style={styles.emptyState}>
          No customers with multiple pending-invoice orders.
        </div>
      ) : (
        <div style={styles.invoiceList}>
          {customers.map((customer) => {
            const devices = customer.devices || [];
            const customerKey = customer.customer_key;
            const invoiceValue = invoiceValues[customerKey] || "";
            const saving = Boolean(invoiceSaving[customerKey]);
            const message = invoiceMessages[customerKey];
            return (
              <div key={customer.customer_key} style={styles.invoiceRow}>
                <div style={styles.invoiceHeaderRow}>
                  <div style={styles.invoiceCustomer}>
                    <strong
                      style={
                        isMobile
                          ? { ...styles.invoiceName, ...styles.invoiceNameMobile }
                          : styles.invoiceName
                      }
                    >
                      {customer.customer_name || "Unknown Customer"}
                    </strong>
                    <div style={styles.invoiceSub}>
                      {customer.customer_mobile || "No mobile"} ·{" "}
                      {customer.order_count} orders
                    </div>
                  </div>

                  <div
                    style={
                      isMobile
                        ? { ...styles.invoiceTotals, ...styles.invoiceTotalsMobile }
                        : styles.invoiceTotals
                    }
                  >
                    <span style={styles.totalQtyLabel}>Invoice pending</span>
                    <strong style={styles.totalQtyValue}>
                      {customer.total_quantity} items
                    </strong>
                    <span style={styles.totalAmount}>
                      {formatAmount(customer.total_amount)}
                    </span>
                  </div>
                </div>

                <div style={styles.orderPills}>
                  {(customer.order_ids || []).map((orderId) => (
                    <span key={orderId} style={styles.orderPill}>
                      {orderId}
                    </span>
                  ))}
                </div>

                <div
                  style={
                    isMobile
                      ? { ...styles.invoiceBulkBox, ...styles.invoiceBulkBoxMobile }
                      : styles.invoiceBulkBox
                  }
                >
                  <div style={styles.invoiceBulkText}>
                    <strong>Update invoice number</strong>
                    <span>
                      Applies to all {customer.order_count} pending orders above.
                    </span>
                  </div>
                  <input
                    value={invoiceValue}
                    onChange={(event) =>
                      onInvoiceChange?.(customerKey, event.target.value)
                    }
                    placeholder="Enter invoice number"
                    disabled={saving}
                    style={styles.invoiceBulkInput}
                  />
                  <button
                    type="button"
                    onClick={() => onInvoiceSave?.(customer)}
                    disabled={saving || !invoiceValue.trim()}
                    style={{
                      ...styles.invoiceBulkBtn,
                      ...(saving || !invoiceValue.trim()
                        ? styles.invoiceBulkBtnDisabled
                        : {}),
                    }}
                  >
                    {saving ? "Updating..." : "Update all"}
                  </button>
                  {message && (
                    <div
                      style={{
                        ...styles.invoiceBulkMsg,
                        ...(message.type === "error"
                          ? styles.invoiceBulkMsgError
                          : styles.invoiceBulkMsgSuccess),
                      }}
                    >
                      {message.text}
                    </div>
                  )}
                </div>

                {devices.length === 0 ? (
                  <div style={styles.emptyInline}>No item details found</div>
                ) : (
                  <div style={styles.deviceBreakdown}>
                    <div
                      style={
                        isMobile
                          ? {
                              ...styles.deviceBreakdownHeader,
                              ...styles.deviceBreakdownHeaderMobile,
                            }
                          : styles.deviceBreakdownHeader
                      }
                    >
                      <span>Qty</span>
                      <span>Item / SKU</span>
                      <span>Orders</span>
                    </div>
                    {devices.map((device) => (
                      <div
                        key={`${device.sku_id || "sku"}-${device.product_name}`}
                        style={
                          isMobile
                            ? { ...styles.deviceLine, ...styles.deviceLineMobile }
                            : styles.deviceLine
                        }
                      >
                        <strong style={styles.deviceQty}>
                          {device.quantity}x
                        </strong>
                        <div style={styles.deviceNameWrap}>
                          <span style={styles.deviceName}>
                            {device.product_name}
                          </span>
                          {device.sku_id ? (
                            <span style={styles.deviceSku}>{device.sku_id}</span>
                          ) : null}
                        </div>
                        <span
                          style={
                            isMobile
                              ? { ...styles.deviceOrders, ...styles.deviceOrdersMobile }
                              : styles.deviceOrders
                          }
                        >
                          {(device.order_ids || []).join(", ") ||
                            `${device.order_count || 0} orders`}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function formatDateLabel(value) {
  if (!value) return "—";
  return new Date(value).toLocaleDateString([], {
    day: "numeric",
    month: "short",
  });
}

function StockReconSection({
  status,
  logs,
  items,
  counts,
  loading,
  submitting,
  message,
  onStart,
  onCountChange,
  onStop,
  onComplete,
  isMobile = false,
}) {
  const activeRun = status?.in_progress;
  const currentWeek =
    status?.current_week_start && status?.current_week_end
      ? `${formatDateLabel(status.current_week_start)} - ${formatDateLabel(
          status.current_week_end,
        )}`
      : "Current week";
  const enteredCount = items.filter((item) => counts[item.model_name] !== undefined && counts[item.model_name] !== "").length;

  return (
    <div>
      <div style={isMobile ? { ...styles.card, ...styles.cardMobile } : styles.card}>
        <SectionHeader
          title="Stock Recon"
          action={
            activeRun ? (
              <Badge label="In Progress" variant="warning" />
            ) : (
              <span style={styles.sectionMeta}>{currentWeek}</span>
            )
          }
        />

        {message && (
          <div
            style={{
              ...styles.reconMsg,
              ...(message.type === "error" ? styles.reconMsgError : styles.reconMsgSuccess),
            }}
          >
            {message.text}
          </div>
        )}

        {!activeRun ? (
          <div style={styles.reconStartPanel}>
            <div style={styles.reconStartText}>
              <strong>Weekly physical count</strong>
              <span>
                Start recon to load device model names. DB stock counts stay hidden
                during counting.
              </span>
            </div>
            <button
              type="button"
              style={styles.reconPrimaryBtn}
              onClick={onStart}
              disabled={loading || submitting}
            >
              {submitting ? "Starting..." : "Start Recon"}
            </button>
          </div>
        ) : (
          <div>
            <div style={styles.reconLivePanel}>
              <div>
                <strong>Recon in progress</strong>
                <span>
                  Week {formatDateLabel(activeRun.week_start)} -{" "}
                  {formatDateLabel(activeRun.week_end)}
                </span>
              </div>
              <span style={styles.reconProgressText}>
                {enteredCount}/{items.length} counted
              </span>
            </div>

            {items.length === 0 ? (
              <div style={styles.reconEmptyWarning}>
                No model names returned from stock. Refresh once; if it stays empty,
                check that `vw_mtm_stock` has rows.
              </div>
            ) : (
              <div style={styles.reconInputGrid}>
                {items.map((item) => (
                  <label
                    key={item.model_name}
                    style={
                      isMobile
                        ? { ...styles.reconInputRow, ...styles.reconInputRowMobile }
                        : styles.reconInputRow
                    }
                  >
                    <span style={styles.reconModelName}>{item.model_name}</span>
                    <input
                      type="number"
                      min="0"
                      inputMode="numeric"
                      value={counts[item.model_name] ?? ""}
                      onChange={(event) =>
                        onCountChange(item.model_name, event.target.value)
                      }
                      style={styles.reconCountInput}
                      placeholder="Count"
                    />
                  </label>
                ))}
              </div>
            )}

            <div style={styles.reconFooter}>
              <button
                type="button"
                style={styles.reconStopBtn}
                onClick={onStop}
                disabled={submitting}
              >
                Stop Recon
              </button>
              <button
                type="button"
                style={styles.reconPrimaryBtn}
                onClick={onComplete}
                disabled={submitting || items.length === 0}
              >
                {submitting ? "Saving..." : "Complete Recon"}
              </button>
            </div>
          </div>
        )}
      </div>

      <div style={isMobile ? { ...styles.card, ...styles.cardMobile } : styles.card}>
        <SectionHeader
          title="Stock Recon Logs"
          action={<span style={styles.sectionMeta}>{logs.length} weeks</span>}
        />
        {loading ? (
          <div style={styles.emptyState}>Loading...</div>
        ) : logs.length === 0 ? (
          <div style={styles.emptyState}>No recon logs yet.</div>
        ) : (
          <div style={styles.reconLogList}>
            {logs.map((run) => {
              const runLogs = run.logs || [];
              return (
                <div key={run.run_id} style={styles.reconLogCard}>
                  <div style={styles.reconLogHeader}>
                    <div>
                      <strong style={styles.reconWeekTitle}>
                        Week {formatDateLabel(run.week_start)} -{" "}
                        {formatDateLabel(run.week_end)}
                      </strong>
                      <div style={styles.reconLogSub}>
                        {run.completed_at
                          ? `Completed ${new Date(run.completed_at).toLocaleString([], {
                              day: "numeric",
                              month: "short",
                              hour: "2-digit",
                              minute: "2-digit",
                            })}`
                          : run.status === "missed"
                            ? "Not completed"
                            : "In progress"}
                      </div>
                    </div>
                    <Badge
                      label={run.status === "missed" ? "Didn't Recon" : run.status}
                      variant={
                        run.status === "completed"
                          ? runLogs.length
                            ? "warning"
                            : "success"
                          : run.status === "missed"
                            ? "danger"
                            : "info"
                      }
                    />
                  </div>

                  {run.status === "completed" && runLogs.length === 0 ? (
                    <div style={styles.reconCleanState}>No mismatch found.</div>
                  ) : (
                    <div style={styles.reconMismatchList}>
                      {runLogs.map((log) =>
                        log.log_type === "missed" ? (
                          <div key={log.log_id || `${run.run_id}-missed`} style={styles.reconMissedLine}>
                            Didn't recon for this week.
                          </div>
                        ) : (
                          <div key={log.log_id || `${run.run_id}-${log.model_name}`} style={styles.reconMismatchLine}>
                            <span style={styles.reconMismatchModel}>
                              {log.model_name}
                            </span>
                            <strong
                              style={{
                                ...styles.reconMismatchCount,
                                color:
                                  log.log_type === "extra" ? "var(--dt-infoFg)" : "var(--dt-redText)",
                              }}
                            >
                              {log.log_type === "extra" ? "Extra" : "Missing"}{" "}
                              {log.mismatch_count}
                            </strong>
                          </div>
                        ),
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

// ─── Main Dashboard ───────────────────────────────────────────────────────────
export default function DashboardPage({ onOpenNav }) {
  injectDashChrome();
  const { mode, setMode, dark } = useThemeController();
  const isMobile = useIsMobile();
  const isWide = !useIsMobile(1700); // large monitor (27") — use full screen width
  const [stats, setStats] = useState(null);
  const [failures, setFailures] = useState([]);
  const [recent, setRecent] = useState([]);
  const [invoicePending, setInvoicePending] = useState([]);
  const [stockReconStatus, setStockReconStatus] = useState(null);
  const [stockReconLogs, setStockReconLogs] = useState([]);
  const [stockReconItems, setStockReconItems] = useState([]);
  const [stockReconCounts, setStockReconCounts] = useState({});
  const [stockReconLoading, setStockReconLoading] = useState(false);
  const [stockReconSubmitting, setStockReconSubmitting] = useState(false);
  const [stockReconMsg, setStockReconMsg] = useState(null);
  const [docInfo, setDocInfo] = useState(null);
  const [loading, setLoading] = useState(true);
  const [docUploading, setDocUploading] = useState(false);
  const [docMsg, setDocMsg] = useState(null);
  const [activeTab, setActiveTab] = useState("overview");
  const [invoiceUpdateValues, setInvoiceUpdateValues] = useState({});
  const [invoiceUpdateSaving, setInvoiceUpdateSaving] = useState({});
  const [invoiceUpdateMessages, setInvoiceUpdateMessages] = useState({});
  const fileRef = useRef(null);

  const loadStockRecon = useCallback(async (silent = false) => {
    if (!silent) setStockReconLoading(true);
    try {
      const status = await fetchStockReconStatus();
      const logs = await fetchStockReconLogs(24);
      setStockReconStatus(status);
      setStockReconLogs(logs);
      setStockReconItems(status?.items || []);
      if (status?.in_progress) {
        publishStockReconBanner(status.in_progress);
      } else {
        publishStockReconBanner(null);
      }
      setStockReconMsg(null);
    } catch (err) {
      console.error("Stock recon load error:", err);
      publishStockReconBanner(null);
      const detail = err?.response?.data?.detail;
      setStockReconMsg({
        type: "error",
        text:
          (typeof detail === "string" ? detail : detail?.message) ||
          "Stock recon tables are not ready or could not be loaded.",
      });
    } finally {
      setStockReconLoading(false);
    }
  }, []);

  const load = useCallback(async () => {
    try {
      const [s, f, r, i, d] = await Promise.all([
        fetchDashboardStats(),
        fetchAiFailures(30),
        fetchRecentConversations(8),
        fetchInvoicePending(50),
        fetchTrainingDocInfo(),
      ]);
      setStats(s);
      setFailures(f);
      setRecent(r);
      setInvoicePending(i);
      setDocInfo(d);
    } catch (err) {
      console.error("Dashboard load error:", err);
    } finally {
      setLoading(false);
    }
    loadStockRecon(true);
  }, [loadStockRecon]);

  // Live updates via the orders websocket (no polling). Reconnects on drop and
  // re-fetches when the tab regains focus. Re-broadcasts an `order:changed` window
  // event so the Sales Overview + Today's Orders refresh instantly too.
  useEffect(() => {
    load();
    let ws = null, retry = null, stopped = false;
    const connect = () => {
      if (stopped || typeof WebSocket === "undefined") return;
      try { ws = new WebSocket(getOrdersWsUrl()); } catch { return; }
      ws.onmessage = (e) => {
        let p; try { p = JSON.parse(e.data); } catch { return; }
        if (p.type === "orders_changed") {
          window.dispatchEvent(new CustomEvent("order:changed", { detail: p }));
          load();
        }
      };
      ws.onerror = () => { try { ws.close(); } catch { /* noop */ } };
      ws.onclose = () => { if (!stopped) retry = setTimeout(connect, 4000); };
    };
    connect();
    const onVis = () => document.visibilityState === "visible" && load();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      stopped = true;
      if (retry) clearTimeout(retry);
      if (ws) { try { ws.close(); } catch { /* noop */ } }
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [load]);

  const handleStartStockRecon = async () => {
    setStockReconSubmitting(true);
    setStockReconMsg(null);
    try {
      const res = await startStockRecon();
      setStockReconStatus((prev) => ({
        ...(prev || {}),
        in_progress: res.run,
        items: res.items || [],
      }));
      setStockReconItems(res.items || []);
      setStockReconCounts({});
      publishStockReconBanner(res.run);
      const freshStatus = await fetchStockReconStatus();
      setStockReconStatus(freshStatus);
      setStockReconItems(freshStatus?.items?.length ? freshStatus.items : res.items || []);
      setStockReconMsg({
        type: "success",
        text: "Stock recon started. Count the physical stock and submit once done.",
      });
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setStockReconMsg({
        type: "error",
        text:
          (typeof detail === "string" ? detail : detail?.message) ||
          "Could not start stock recon.",
      });
    } finally {
      setStockReconSubmitting(false);
    }
  };

  const handleStockReconCountChange = (modelName, value) => {
    setStockReconCounts((prev) => ({
      ...prev,
      [modelName]: value,
    }));
  };

  const handleStopStockRecon = async () => {
    const runId = stockReconStatus?.in_progress?.run_id;
    if (!runId) return;
    if (!window.confirm("Stop this stock recon? Current entered counts will be removed.")) {
      return;
    }

    setStockReconSubmitting(true);
    setStockReconMsg(null);
    try {
      await stopStockRecon(runId);
      publishStockReconBanner(null);
      setStockReconCounts({});
      setStockReconItems([]);
      await loadStockRecon(true);
      setStockReconMsg({
        type: "success",
        text: "Stock recon stopped. You can start a fresh recon anytime.",
      });
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setStockReconMsg({
        type: "error",
        text:
          (typeof detail === "string" ? detail : detail?.message) ||
          "Could not stop stock recon.",
      });
    } finally {
      setStockReconSubmitting(false);
    }
  };

  const handleCompleteStockRecon = async () => {
    const missingModels = stockReconItems.filter(
      (item) =>
        stockReconCounts[item.model_name] === undefined ||
        stockReconCounts[item.model_name] === "",
    );
    if (missingModels.length > 0) {
      setStockReconMsg({
        type: "error",
        text: `Please enter counts for all models. Missing: ${missingModels
          .slice(0, 3)
          .map((item) => item.model_name)
          .join(", ")}${missingModels.length > 3 ? "..." : ""}`,
      });
      return;
    }

    const runId = stockReconStatus?.in_progress?.run_id;
    if (!runId) return;

    setStockReconSubmitting(true);
    setStockReconMsg(null);
    try {
      await completeStockRecon(
        runId,
        stockReconItems.map((item) => ({
          model_name: item.model_name,
          physical_count: Number(stockReconCounts[item.model_name] || 0),
        })),
      );
      publishStockReconBanner(null);
      setStockReconCounts({});
      setStockReconItems([]);
      await loadStockRecon(true);
      setStockReconMsg({
        type: "success",
        text: "Stock recon completed and mismatch log saved.",
      });
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setStockReconMsg({
        type: "error",
        text:
          typeof detail === "string"
            ? detail
            : detail?.message || "Could not complete stock recon.",
      });
    } finally {
      setStockReconSubmitting(false);
    }
  };

  const handleFileUpload = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setDocUploading(true);
    setDocMsg(null);
    try {
      const res = await uploadTrainingDoc(file);
      setDocMsg({ type: "success", text: res.message });
      const d = await fetchTrainingDocInfo();
      setDocInfo(d);
    } catch (err) {
      setDocMsg({
        type: "error",
        text: err?.response?.data?.detail || "Upload failed.",
      });
    } finally {
      setDocUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const handleDeleteDoc = async () => {
    if (!window.confirm("Remove the current training document?")) return;
    try {
      await deleteTrainingDoc();
      setDocInfo({ exists: false });
      setDocMsg({ type: "success", text: "Training document removed." });
    } catch {
      setDocMsg({ type: "error", text: "Failed to remove document." });
    }
  };

  const handleInvoiceNumberChange = (customerKey, value) => {
    setInvoiceUpdateValues((prev) => ({ ...prev, [customerKey]: value }));
    setInvoiceUpdateMessages((prev) => {
      if (!prev[customerKey]) return prev;
      const next = { ...prev };
      delete next[customerKey];
      return next;
    });
  };

  const handleInvoicePendingUpdate = async (customer) => {
    const customerKey = customer?.customer_key;
    const invoiceNumber = (invoiceUpdateValues[customerKey] || "").trim();
    const orderIds = customer?.order_ids || [];

    if (!customerKey || orderIds.length === 0) return;
    if (!invoiceNumber) {
      setInvoiceUpdateMessages((prev) => ({
        ...prev,
        [customerKey]: {
          type: "error",
          text: "Enter an invoice number first.",
        },
      }));
      return;
    }

    setInvoiceUpdateSaving((prev) => ({ ...prev, [customerKey]: true }));
    setInvoiceUpdateMessages((prev) => ({
      ...prev,
      [customerKey]: {
        type: "success",
        text: "Updating invoice numbers...",
      },
    }));

    try {
      const result = await updateInvoiceNumberForOrders(orderIds, invoiceNumber);
      const fresh = await fetchInvoicePending(50);
      setInvoicePending(fresh);

      if (Number(result.updated_count || 0) !== orderIds.length) {
        setInvoiceUpdateMessages((prev) => ({
          ...prev,
          [customerKey]: {
            type: "error",
            text: `${result.updated_count || 0} of ${orderIds.length} orders updated. Some orders may already have an invoice.`,
          },
        }));
        return;
      }

      setInvoiceUpdateValues((prev) => {
        const next = { ...prev };
        delete next[customerKey];
        return next;
      });
      setInvoiceUpdateMessages((prev) => ({
        ...prev,
        [customerKey]: {
          type: "success",
          text: `${result.updated_count || orderIds.length} orders updated with ${invoiceNumber}.`,
        },
      }));
    } catch (err) {
      setInvoiceUpdateMessages((prev) => ({
        ...prev,
        [customerKey]: {
          type: "error",
          text:
            err?.response?.data?.detail ||
            "Could not update invoice numbers.",
        },
      }));
    } finally {
      setInvoiceUpdateSaving((prev) => ({ ...prev, [customerKey]: false }));
    }
  };

  const s = stats || {};
  const pageStyle = isMobile
    ? { ...styles.page, ...styles.pageMobile }
    : isWide
      ? { ...styles.page, maxWidth: "none" } // fill the full screen on 27"+ monitors
      : styles.page;
  const tabsStyle = isMobile ? { ...styles.tabs, ...styles.tabsMobile } : styles.tabs;
  const statGridStyle = isMobile
    ? { ...styles.statGrid, ...styles.statGridMobile }
    : styles.statGrid;
  const cardStyle = isMobile ? { ...styles.card, ...styles.cardMobile } : styles.card;
  const tableStyle = isMobile ? { ...styles.table, ...styles.tableMobile } : styles.table;

  const tabButtons = [
    { id: "overview", label: "Sales Overview" },
    { id: "failures", label: `AI Failures${failures.length ? ` (${failures.length})` : ""}` },
    { id: "invoice_pending", label: `Invoice Pending${invoicePending.length ? ` (${invoicePending.length})` : ""}` },
    { id: "stock_recon", label: `Stock Recon${stockReconStatus?.in_progress ? " (Live)" : ""}` },
    { id: "training", label: "Training Docs" },
  ].map((tab) => (
    <button
      key={tab.id}
      onClick={() => setActiveTab(tab.id)}
      style={{ ...styles.tab, ...(activeTab === tab.id ? styles.tabActive : {}) }}
    >
      {tab.label}
    </button>
  ));

  const controls = (
    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
      <ThemeToggle mode={mode} setMode={setMode} />
      <button
        onClick={load}
        style={{ ...styles.refreshBtn, marginLeft: 0 }}
        disabled={loading}
        title="Refresh dashboard data"
      >
        {loading ? "Refreshing…" : "↻ Refresh"}
      </button>
      <span style={{ display: "inline-flex", alignItems: "center", marginLeft: 2 }}>
        <UserButton afterSignOutUrl="/" />
      </span>
    </div>
  );

  const hamburger = onOpenNav ? (
    <button
      onClick={onOpenNav}
      aria-label="Open navigation"
      style={{ ...styles.refreshBtn, marginLeft: 0, padding: "6px 9px", lineHeight: 0 }}
      title="Menu"
    >
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        <path d="M3 6h18M3 12h18M3 18h18" />
      </svg>
    </button>
  ) : null;

  return (
    <DashThemeContext.Provider value={dark}>
      <div className="fol-dash" data-theme={dark ? "dark" : "light"}>
        {dark && <DashFx />}
        <div
          style={{
            ...pageStyle,
            position: "relative",
            zIndex: 1,
            boxSizing: "border-box",
            maxWidth: pageStyle.maxWidth ? pageStyle.maxWidth : "100%",
            overflowX: "hidden",
            padding: isMobile ? "12px 12px 28px" : "18px 24px 30px",
          }}
        >
      {/* ── Header ──
          Mobile: a dedicated top bar (hamburger + controls) ABOVE the scrollable
          tab slider, so the nav button is clearly separate from the tabs.
          Desktop: a single row (tabs + controls on the right). */}
      {isMobile ? (
        <>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              marginBottom: 10,
            }}
          >
            {hamburger || <span />}
            {controls}
          </div>
          <div style={tabsStyle}>{tabButtons}</div>
        </>
      ) : (
        <div style={tabsStyle}>
          {tabButtons}
          <div style={{ marginLeft: "auto" }}>{controls}</div>
        </div>
      )}

      {/* ══════════ SALES OVERVIEW TAB ══════════ */}
      {activeTab === "overview" && (
        <div>
          <SalesOverviewSection />
          <div style={{ height: 22 }} />
          <TodaysOrders />
        </div>
      )}

      {/* Old overview body retired — Sales Overview only shows the merged KPIs,
          charts and today's orders. */}
      {/* eslint-disable-next-line no-constant-binary-expression */}
      {false && (
        <div>
          {/* KPI row */}
          <div style={statGridStyle}>
            <StatCard
              label="Leads Received Today"
              value={s.leads_today}
              sub="Orders created today"
              sparkData={s.weekly_leads}
              sparkColor="#6ee7b7"
              accent="var(--dt-green)"
              icon="📦"
              loading={loading}
            />
            <StatCard
              label="Conversations Initiated"
              value={s.conversations_total?.toLocaleString()}
              sub={`${s.conversations_today ?? "—"} started today`}
              sparkData={s.weekly_conversations}
              sparkColor="#93c5fd"
              accent="#3b82f6"
              icon="💬"
              loading={loading}
            />
            <StatCard
              label="Customers Not Responded"
              value={s.no_response_count}
              sub="No AI reply in last 24h"
              accent="#f59e0b"
              icon="⚠️"
              loading={loading}
            />
            <StatCard
              label="Orders Converted"
              value={s.orders_converted}
              sub="Sessions with order collected"
              accent="#8b5cf6"
              icon="🛒"
              loading={loading}
            />
            <StatCard
              label="Dispatched"
              value={s.orders_dispatched}
              sub="Orders with AWB/shipped"
              accent="#06b6d4"
              icon="🚚"
              loading={loading}
            />
            <StatCard
              label="AI Failures Today"
              value={s.ai_failures_today}
              sub={
                s.avg_response_time_s
                  ? `Avg response: ${s.avg_response_time_s}s`
                  : "No errors detected"
              }
              accent={s.ai_failures_today > 0 ? "#ef4444" : "var(--dt-green)"}
              icon="🤖"
              loading={loading}
            />
            <StatCard
              label="Offline Channel"
              value={s.channel_offline_today?.toLocaleString()}
              sub={`${(s.channel_offline_total ?? 0).toLocaleString()} total offline orders`}
              accent="#2563eb"
              icon="🏬"
              loading={loading}
            />
            <StatCard
              label="Wix Channel"
              value={s.channel_wix_today?.toLocaleString()}
              sub={`${(s.channel_wix_total ?? 0).toLocaleString()} total Wix orders`}
              accent="#0891b2"
              icon="🌐"
              loading={loading}
            />
          </div>

          {/* Recent conversations */}
          <div style={cardStyle}>
            <SectionHeader title="Recent Conversations" />
            {loading ? (
              <div style={styles.emptyState}>Loading…</div>
            ) : recent.length === 0 ? (
              <div style={styles.emptyState}>No conversations yet.</div>
            ) : (
              <div style={styles.tableScroll}>
                <table style={tableStyle}>
                  <thead>
                    <tr>
                      {[
                        "Customer",
                        "Phone",
                        "Status",
                        "Messages",
                        "Last Message",
                        "Started",
                      ].map((h) => (
                        <th key={h} style={styles.th}>
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {recent.map((conv) => (
                      <tr key={conv.id} style={styles.tr}>
                        <td style={styles.td}>
                          <strong style={{ fontSize: 13 }}>
                            {conv.wa_contact_name || "—"}
                          </strong>
                        </td>
                        <td style={styles.tdMono}>{conv.phone_number}</td>
                        <td style={styles.td}>
                          <Badge
                            label={conv.status || "active"}
                            variant={
                              conv.status === "resolved"
                                ? "success"
                                : conv.status === "active"
                                  ? "info"
                                  : "warning"
                            }
                          />
                        </td>
                        <td style={styles.td}>
                          <span style={styles.msgCount}>
                            {conv.user_msgs}↑ {conv.ai_msgs}↓
                          </span>
                        </td>
                        <td
                          style={{
                            ...styles.td,
                            maxWidth: 220,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                            fontSize: 12,
                            color: "var(--dt-text4)",
                          }}
                        >
                          {conv.last_message || "—"}
                        </td>
                        <td
                          style={{ ...styles.td, fontSize: 11, color: "var(--dt-text5)" }}
                        >
                          {conv.created_at
                            ? new Date(conv.created_at).toLocaleDateString([], {
                                day: "numeric",
                                month: "short",
                              })
                            : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}

      {/* ══════════ FAILURES TAB ══════════ */}
      {activeTab === "failures" && (
        <div style={cardStyle}>
          <SectionHeader
            title="AI Failure Log"
            action={
              <span style={{ fontSize: 12, color: "var(--dt-text5)" }}>
                Messages where Aria returned an error
              </span>
            }
          />
          {loading ? (
            <div style={styles.emptyState}>Loading…</div>
          ) : failures.length === 0 ? (
            <div style={{ ...styles.emptyState, color: "var(--dt-green)" }}>
              ✅ No AI failures detected
            </div>
          ) : (
            <div style={styles.tableScroll}>
              <table style={tableStyle}>
                <thead>
                  <tr>
                    {["Time", "Customer", "Phone", "Exact Response"].map((h) => (
                      <th key={h} style={styles.th}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {failures.map((f) => (
                    <tr
                      key={f.id}
                      style={{ ...styles.tr, background: "var(--dt-errRowBg)" }}
                    >
                      <td
                        style={{
                          ...styles.td,
                          fontSize: 11,
                          color: "var(--dt-text5)",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {f.timestamp
                          ? new Date(f.timestamp).toLocaleString([], {
                              day: "numeric",
                              month: "short",
                              hour: "2-digit",
                              minute: "2-digit",
                            })
                          : "—"}
                      </td>
                      <td style={styles.td}>{f.wa_contact_name || "Unknown"}</td>
                      <td style={styles.tdMono}>{f.phone_number}</td>
                      <td
                        style={{
                          ...styles.td,
                          color: "var(--dt-danger)",
                          fontSize: 12,
                          maxWidth: 520,
                        }}
                      >
                        <pre style={styles.errorText}>
                          {f.error_response || f.error_detail || f.message}
                        </pre>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* ══════════ INVOICE PENDING TAB ══════════ */}
      {activeTab === "invoice_pending" && (
        <InvoicePendingSection
          items={invoicePending}
          loading={loading}
          isMobile={isMobile}
          invoiceValues={invoiceUpdateValues}
          invoiceSaving={invoiceUpdateSaving}
          invoiceMessages={invoiceUpdateMessages}
          onInvoiceChange={handleInvoiceNumberChange}
          onInvoiceSave={handleInvoicePendingUpdate}
        />
      )}

      {/* ══════════ STOCK RECON TAB ══════════ */}
      {activeTab === "stock_recon" && (
        <StockReconSection
          status={stockReconStatus}
          logs={stockReconLogs}
          items={stockReconItems}
          counts={stockReconCounts}
          loading={stockReconLoading}
          submitting={stockReconSubmitting}
          message={stockReconMsg}
          onStart={handleStartStockRecon}
          onCountChange={handleStockReconCountChange}
          onStop={handleStopStockRecon}
          onComplete={handleCompleteStockRecon}
          isMobile={isMobile}
        />
      )}

      {/* ══════════ TRAINING TAB ══════════ */}
      {activeTab === "training" && (
        <div>
          <div style={cardStyle}>
            <SectionHeader title="Training Document" />

            <div style={styles.trainingInfo}>
              <div style={styles.trainingStatus}>
                {docInfo?.exists ? (
                  <>
                    <div style={styles.docIcon}>📄</div>
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 14 }}>
                        {docInfo.filename}
                      </div>
                      <div
                        style={{ fontSize: 12, color: "var(--dt-text4)", marginTop: 2 }}
                      >
                        {docInfo.size_bytes
                          ? `${(docInfo.size_bytes / 1024).toFixed(1)} KB`
                          : ""}
                        {docInfo.updated_at && (
                          <>
                            {" "}
                            · Updated{" "}
                            {new Date(docInfo.updated_at).toLocaleString([], {
                              day: "numeric",
                              month: "short",
                              hour: "2-digit",
                              minute: "2-digit",
                            })}
                          </>
                        )}
                      </div>
                    </div>
                  </>
                ) : (
                  <>
                    <div
                      style={{
                        ...styles.docIcon,
                        background: "var(--dt-surface2)",
                        color: "var(--dt-text5)",
                      }}
                    >
                      📭
                    </div>
                    <div>
                      <div
                        style={{
                          fontWeight: 500,
                          fontSize: 14,
                          color: "var(--dt-text4)",
                        }}
                      >
                        No training document uploaded
                      </div>
                      <div
                        style={{ fontSize: 12, color: "var(--dt-text5)", marginTop: 2 }}
                      >
                        Aria will use only the base system prompt.
                      </div>
                    </div>
                  </>
                )}
              </div>

              <div style={styles.trainingActions}>
                <input
                  ref={fileRef}
                  type="file"
                  accept=".txt,.docx,.doc"
                  style={{ display: "none" }}
                  onChange={handleFileUpload}
                />
                <button
                  style={styles.uploadBtn}
                  onClick={() => fileRef.current?.click()}
                  disabled={docUploading}
                >
                  {docUploading ? "Uploading…" : "⬆ Upload Document"}
                </button>
                {docInfo?.exists && (
                  <button style={styles.deleteBtn} onClick={handleDeleteDoc}>
                    🗑 Remove
                  </button>
                )}
              </div>
            </div>

            {docMsg && (
              <div
                style={{
                  ...styles.docMsg,
                  background: docMsg.type === "success" ? "var(--dt-okBg)" : "var(--dt-errBg)",
                  color: docMsg.type === "success" ? "var(--dt-successFg)" : "var(--dt-dangerFg)",
                  border: `1px solid ${docMsg.type === "success" ? "var(--dt-successBorder)" : "var(--dt-dangerBorder)"}`,
                }}
              >
                {docMsg.type === "success" ? "✅ " : "❌ "}
                {docMsg.text}
              </div>
            )}
          </div>

          {/* How it works */}
          <div style={cardStyle}>
            <SectionHeader title="How Training Works" />
            <div style={styles.trainingHow}>
              {[
                {
                  step: "1",
                  title: "Upload a document",
                  body: "Upload a .txt or .docx file containing product catalogue, pricing, FAQs, or return policies.",
                },
                {
                  step: "2",
                  title: "Auto-injected into every AI call",
                  body: "The document content is appended to Aria's system prompt for every new conversation and reply — no restart needed.",
                },
                {
                  step: "3",
                  title: "Replace anytime",
                  body: "Upload a new document to replace the existing one instantly. The AI picks it up on the next message.",
                },
              ].map((item) => (
                <div key={item.step} style={styles.howStep}>
                  <div style={styles.howStepNum}>{item.step}</div>
                  <div>
                    <div
                      style={{ fontWeight: 600, fontSize: 13, marginBottom: 4 }}
                    >
                      {item.title}
                    </div>
                    <div
                      style={{
                        fontSize: 12,
                        color: "var(--dt-text4)",
                        lineHeight: 1.6,
                      }}
                    >
                      {item.body}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
        </div>
      </div>
    </DashThemeContext.Provider>
  );
}

// ─── Styles ───────────────────────────────────────────────────────────────────
const styles = {
  page: {
    fontFamily: "'IBM Plex Sans', sans-serif",
    maxWidth: 1440,
    margin: "0 auto",
    width: "100%",
    minWidth: 0,
  },
  pageMobile: {
    maxWidth: "none",
  },
  header: {
    display: "flex",
    alignItems: "flex-start",
    justifyContent: "space-between",
    background: "linear-gradient(120deg, #0b1220 0%, #15233b 55%, var(--dt-text2) 100%)",
    color: "#f7f9ff",
    borderRadius: 16,
    padding: "22px 26px",
    marginBottom: 22,
    boxShadow: "0 10px 30px -12px rgba(15,23,42,0.45)",
    border: "1px solid rgba(148,163,184,0.12)",
  },
  headerMobile: {
    flexDirection: "column",
    gap: 14,
    padding: "16px",
    borderRadius: 10,
    marginBottom: 14,
  },
  headerTitle: {
    fontSize: 21,
    fontWeight: 800,
    letterSpacing: "-0.4px",
    marginBottom: 4,
  },
  headerSub: {
    fontSize: 12,
    color: "var(--dt-text5)",
    fontFamily: "'IBM Plex Mono', monospace",
    display: "flex",
    alignItems: "center",
    gap: 4,
    flexWrap: "wrap",
  },
  refreshBtn: {
    marginLeft: "auto",
    alignSelf: "center",
    marginBottom: 6,
    fontSize: 12,
    fontWeight: 600,
    padding: "7px 15px",
    borderRadius: 9,
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface)",
    color: "var(--dt-text3)",
    cursor: "pointer",
    fontFamily: "inherit",
    whiteSpace: "nowrap",
    boxShadow: "0 1px 2px rgba(16,24,40,0.04)",
  },
  tabs: {
    display: "flex",
    alignItems: "center",
    gap: 4,
    marginTop: 4,
    marginBottom: 22,
    borderBottom: "1.5px solid var(--dt-border)",
    paddingBottom: 0,
  },
  tabsMobile: {
    overflowX: "auto",
    WebkitOverflowScrolling: "touch",
    paddingBottom: 2,
    marginBottom: 14,
  },
  tab: {
    fontSize: 13,
    fontWeight: 600,
    padding: "9px 18px",
    border: "none",
    background: "transparent",
    color: "var(--dt-text4)",
    cursor: "pointer",
    borderBottom: "2px solid transparent",
    marginBottom: -1.5,
    fontFamily: "inherit",
    borderRadius: "8px 8px 0 0",
    transition: "all 0.15s",
    whiteSpace: "nowrap",
  },
  tabActive: {
    color: "var(--dt-accent)",
    borderBottom: "2.5px solid var(--dt-accent)",
    background: "linear-gradient(180deg, rgba(79,70,229,0.06) 0%, rgba(79,70,229,0) 100%)",
  },
  statGrid: {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))",
    gap: 14,
    marginBottom: 20,
  },
  statGridMobile: {
    gridTemplateColumns: "1fr",
    gap: 10,
    marginBottom: 14,
  },
  statCard: {
    background: "var(--dt-surface)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    padding: "18px 20px",
    boxShadow: "0 1px 2px rgba(16,24,40,0.04), 0 6px 18px -10px rgba(16,24,40,0.12)",
  },
  statCardTop: {
    display: "flex",
    alignItems: "flex-start",
    gap: 14,
  },
  statIcon: {
    width: 42,
    height: 42,
    borderRadius: 12,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    fontSize: 18,
    flexShrink: 0,
  },
  statLabel: {
    fontSize: 11,
    fontWeight: 600,
    color: "var(--dt-text4)",
    textTransform: "uppercase",
    letterSpacing: "0.05em",
    marginBottom: 4,
  },
  statValue: {
    fontSize: 28,
    fontWeight: 700,
    color: "var(--dt-text)",
    lineHeight: 1,
    letterSpacing: "-0.5px",
  },
  statSub: {
    fontSize: 11,
    color: "var(--dt-text5)",
    marginTop: 5,
  },
  skeleton: {
    color: "var(--dt-border2)",
  },
  card: {
    background: "var(--dt-surface)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    padding: "22px 24px",
    marginBottom: 18,
    boxShadow: "0 1px 2px rgba(16,24,40,0.04), 0 8px 24px -14px rgba(16,24,40,0.12)",
  },
  cardMobile: {
    padding: "14px 12px",
    borderRadius: 10,
    marginBottom: 12,
    overflow: "hidden",
  },
  sectionHeader: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 16,
    gap: 10,
    flexWrap: "wrap",
  },
  sectionTitle: {
    fontSize: 14.5,
    fontWeight: 800,
    color: "var(--dt-text)",
    letterSpacing: "-0.2px",
    borderLeft: "3px solid var(--dt-accent)",
    paddingLeft: 10,
    lineHeight: 1.2,
  },
  sectionMeta: {
    fontSize: 12,
    color: "var(--dt-text4)",
    fontWeight: 500,
  },
  invoiceList: {
    display: "flex",
    flexDirection: "column",
    gap: 10,
  },
  invoiceRow: {
    display: "flex",
    flexDirection: "column",
    gap: 12,
    border: "1px solid var(--dt-border)",
    borderRadius: 12,
    padding: "16px 18px",
    background: "var(--dt-surface)",
    boxShadow: "0 1px 2px rgba(16,24,40,0.04)",
  },
  invoiceHeaderRow: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "flex-start",
    gap: 14,
    flexWrap: "wrap",
  },
  invoiceCustomer: {
    minWidth: 0,
    flex: "1 1 260px",
  },
  invoiceName: {
    display: "block",
    fontSize: 14,
    color: "var(--dt-text)",
    marginBottom: 3,
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
  },
  invoiceNameMobile: {
    whiteSpace: "normal",
    overflowWrap: "anywhere",
  },
  invoiceSub: {
    fontSize: 12,
    color: "var(--dt-text4)",
  },
  orderPills: {
    display: "flex",
    flexWrap: "wrap",
    gap: 6,
  },
  orderPill: {
    fontFamily: "'IBM Plex Mono', monospace",
    fontSize: 10,
    fontWeight: 600,
    color: "var(--dt-text2)",
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border2)",
    borderRadius: 6,
    padding: "3px 7px",
  },
  invoiceBulkBox: {
    display: "grid",
    gridTemplateColumns: "minmax(190px, 1fr) minmax(160px, 220px) auto",
    alignItems: "center",
    gap: 10,
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border2)",
    borderRadius: 9,
    padding: "10px 12px",
  },
  invoiceBulkBoxMobile: {
    gridTemplateColumns: "1fr",
    alignItems: "stretch",
  },
  invoiceBulkText: {
    display: "flex",
    flexDirection: "column",
    gap: 2,
    minWidth: 0,
    fontSize: 12,
    color: "var(--dt-text2)",
  },
  invoiceBulkInput: {
    width: "100%",
    minWidth: 0,
    boxSizing: "border-box",
    border: "1px solid var(--dt-border3)",
    borderRadius: 8,
    padding: "9px 10px",
    outline: "none",
    fontSize: 14,
    color: "var(--dt-text)",
    background: "var(--dt-surface)",
  },
  invoiceBulkBtn: {
    border: "none",
    borderRadius: 10,
    background: "linear-gradient(135deg, #0f766e 0%, #0d9488 100%)",
    color: "#f7f9ff",
    padding: "10px 16px",
    fontSize: 12,
    fontWeight: 800,
    cursor: "pointer",
    whiteSpace: "nowrap",
    boxShadow: "0 6px 16px -8px rgba(13,148,136,0.6)",
  },
  invoiceBulkBtnDisabled: {
    opacity: 0.55,
    cursor: "not-allowed",
  },
  invoiceBulkMsg: {
    gridColumn: "1 / -1",
    fontSize: 12,
    fontWeight: 700,
    borderRadius: 8,
    padding: "8px 10px",
  },
  invoiceBulkMsgSuccess: {
    background: "var(--dt-okBg)",
    color: "var(--dt-successFg)",
    border: "1px solid var(--dt-successBorder)",
  },
  invoiceBulkMsgError: {
    background: "var(--dt-errBg)",
    color: "var(--dt-dangerFg)",
    border: "1px solid var(--dt-dangerBorder)",
  },
  invoiceTotals: {
    display: "flex",
    flexDirection: "column",
    alignItems: "flex-end",
    gap: 2,
    minWidth: 130,
  },
  invoiceTotalsMobile: {
    alignItems: "flex-start",
    width: "100%",
    minWidth: 0,
  },
  totalQtyLabel: {
    fontSize: 11,
    color: "var(--dt-text4)",
    fontWeight: 600,
    textTransform: "uppercase",
  },
  totalQtyValue: {
    fontSize: 22,
    color: "var(--dt-text)",
    fontWeight: 800,
    lineHeight: 1.1,
  },
  totalAmount: {
    fontSize: 12,
    color: "var(--dt-text4)",
    fontWeight: 600,
  },
  deviceBreakdown: {
    border: "1px solid var(--dt-border2)",
    borderRadius: 8,
    overflow: "hidden",
  },
  deviceBreakdownHeader: {
    display: "grid",
    gridTemplateColumns: "48px minmax(0, 1fr) minmax(92px, 0.65fr)",
    gap: 10,
    padding: "7px 10px",
    background: "var(--dt-surface2)",
    color: "var(--dt-text4)",
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
  },
  deviceBreakdownHeaderMobile: {
    display: "none",
  },
  deviceLine: {
    display: "grid",
    gridTemplateColumns: "48px minmax(0, 1fr) minmax(92px, 0.65fr)",
    gap: 10,
    alignItems: "center",
    padding: "9px 10px",
    borderTop: "1px solid var(--dt-surface2)",
  },
  deviceLineMobile: {
    gridTemplateColumns: "42px minmax(0, 1fr)",
    alignItems: "start",
    gap: 8,
  },
  deviceQty: {
    fontSize: 14,
    color: "var(--dt-text)",
  },
  deviceNameWrap: {
    display: "flex",
    flexDirection: "column",
    gap: 2,
    minWidth: 0,
  },
  deviceName: {
    fontSize: 13,
    color: "var(--dt-text2)",
    fontWeight: 600,
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
  },
  deviceSku: {
    fontFamily: "'IBM Plex Mono', monospace",
    fontSize: 10,
    color: "var(--dt-text4)",
  },
  deviceOrders: {
    fontFamily: "'IBM Plex Mono', monospace",
    fontSize: 11,
    color: "var(--dt-text3)",
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
  },
  deviceOrdersMobile: {
    gridColumn: "1 / -1",
    whiteSpace: "normal",
    overflow: "visible",
    textOverflow: "clip",
    wordBreak: "break-word",
    paddingLeft: 50,
  },
  emptyInline: {
    fontSize: 12,
    color: "var(--dt-text5)",
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border2)",
    borderRadius: 8,
    padding: "10px 12px",
  },
  reconMsg: {
    fontSize: 12,
    fontWeight: 600,
    borderRadius: 8,
    padding: "10px 12px",
    marginBottom: 12,
  },
  reconMsgSuccess: {
    background: "var(--dt-okBg)",
    color: "var(--dt-successFg)",
    border: "1px solid var(--dt-successBorder)",
  },
  reconMsgError: {
    background: "var(--dt-errBg)",
    color: "var(--dt-dangerFg)",
    border: "1px solid var(--dt-dangerBorder)",
  },
  reconStartPanel: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 14,
    flexWrap: "wrap",
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border2)",
    borderRadius: 10,
    padding: "14px 16px",
  },
  reconStartText: {
    display: "flex",
    flexDirection: "column",
    gap: 4,
    color: "var(--dt-text2)",
    fontSize: 12,
    lineHeight: 1.45,
    minWidth: 0,
    flex: "1 1 260px",
  },
  reconPrimaryBtn: {
    border: "none",
    background: "linear-gradient(135deg, var(--dt-accent) 0%, var(--dt-accent2) 100%)",
    color: "#f7f9ff",
    borderRadius: 10,
    padding: "10px 18px",
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 700,
    cursor: "pointer",
    boxShadow: "0 6px 16px -8px rgba(79,70,229,0.6)",
  },
  reconStopBtn: {
    border: "1px solid var(--dt-dangerBorder)",
    background: "var(--dt-surface)",
    color: "var(--dt-redText)",
    borderRadius: 8,
    padding: "10px 16px",
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 700,
    cursor: "pointer",
  },
  reconLivePanel: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 12,
    border: "1px solid var(--dt-warnBorder)",
    background: "var(--dt-warnBg)",
    color: "var(--dt-warnFg)",
    borderRadius: 10,
    padding: "12px 14px",
    marginBottom: 12,
    fontSize: 12,
    flexWrap: "wrap",
  },
  reconProgressText: {
    fontFamily: "'IBM Plex Mono', monospace",
    fontWeight: 700,
    color: "var(--dt-warnDeep)",
  },
  reconInputGrid: {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))",
    gap: 10,
  },
  reconInputRow: {
    display: "grid",
    gridTemplateColumns: "minmax(0, 1fr) 94px",
    alignItems: "center",
    gap: 10,
    border: "1px solid var(--dt-border2)",
    borderRadius: 9,
    padding: "10px 12px",
    background: "var(--dt-surface)",
  },
  reconInputRowMobile: {
    gridTemplateColumns: "1fr",
    alignItems: "start",
  },
  reconModelName: {
    fontSize: 13,
    fontWeight: 700,
    color: "var(--dt-text)",
    overflowWrap: "anywhere",
  },
  reconCountInput: {
    width: "100%",
    boxSizing: "border-box",
    border: "1px solid var(--dt-border3)",
    borderRadius: 8,
    padding: "9px 10px",
    fontSize: 14,
    fontFamily: "inherit",
    color: "var(--dt-text)",
    outline: "none",
  },
  reconFooter: {
    display: "flex",
    justifyContent: "flex-end",
    gap: 10,
    flexWrap: "wrap",
    marginTop: 14,
  },
  reconEmptyWarning: {
    border: "1px solid var(--dt-warnBorder)",
    background: "var(--dt-warnBg)",
    color: "var(--dt-warnFg)",
    borderRadius: 8,
    padding: "12px",
    fontSize: 12,
    fontWeight: 600,
    lineHeight: 1.5,
  },
  reconLogList: {
    display: "flex",
    flexDirection: "column",
    gap: 10,
  },
  reconLogCard: {
    border: "1px solid var(--dt-border)",
    borderRadius: 12,
    padding: "14px 16px",
    background: "var(--dt-surface)",
    boxShadow: "0 1px 2px rgba(16,24,40,0.04)",
  },
  reconLogHeader: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "flex-start",
    gap: 10,
    flexWrap: "wrap",
    marginBottom: 10,
  },
  reconWeekTitle: {
    display: "block",
    color: "var(--dt-text)",
    fontSize: 13,
  },
  reconLogSub: {
    fontSize: 11,
    color: "var(--dt-text4)",
    marginTop: 3,
  },
  reconCleanState: {
    border: "1px solid var(--dt-successBorder)",
    background: "var(--dt-okBg)",
    color: "var(--dt-successFg)",
    borderRadius: 8,
    padding: "9px 10px",
    fontSize: 12,
    fontWeight: 700,
  },
  reconMismatchList: {
    display: "flex",
    flexDirection: "column",
    gap: 7,
  },
  reconMismatchLine: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "center",
    gap: 12,
    border: "1px solid var(--dt-surface2)",
    borderRadius: 8,
    padding: "8px 10px",
    background: "var(--dt-surface2)",
  },
  reconMismatchModel: {
    fontSize: 12,
    fontWeight: 700,
    color: "var(--dt-text2)",
    overflowWrap: "anywhere",
  },
  reconMismatchCount: {
    fontSize: 12,
    whiteSpace: "nowrap",
  },
  reconMissedLine: {
    border: "1px solid var(--dt-dangerBorder)",
    background: "var(--dt-errBg)",
    color: "var(--dt-dangerFg)",
    borderRadius: 8,
    padding: "9px 10px",
    fontSize: 12,
    fontWeight: 700,
  },
  table: {
    width: "100%",
    borderCollapse: "collapse",
    fontSize: 13,
  },
  tableScroll: {
    width: "100%",
    overflowX: "auto",
    WebkitOverflowScrolling: "touch",
  },
  tableMobile: {
    minWidth: 680,
  },
  th: {
    textAlign: "left",
    padding: "10px 12px",
    fontSize: 11,
    fontWeight: 700,
    color: "var(--dt-text4)",
    textTransform: "uppercase",
    letterSpacing: "0.05em",
    borderBottom: "1px solid var(--dt-border)",
    background: "var(--dt-surfaceAlt)",
  },
  tr: {
    borderBottom: "1px solid var(--dt-surface2)",
  },
  td: {
    padding: "10px 12px",
    verticalAlign: "middle",
    color: "var(--dt-text2)",
  },
  tdMono: {
    padding: "10px 12px",
    verticalAlign: "middle",
    fontFamily: "'IBM Plex Mono', monospace",
    fontSize: 12,
    color: "var(--dt-text3)",
  },
  badge: {
    display: "inline-block",
    fontSize: 10,
    fontWeight: 600,
    padding: "2px 8px",
    borderRadius: 20,
    textTransform: "uppercase",
    letterSpacing: "0.04em",
  },
  msgCount: {
    fontFamily: "'IBM Plex Mono', monospace",
    fontSize: 11,
    color: "var(--dt-text4)",
    background: "var(--dt-surface2)",
    padding: "2px 7px",
    borderRadius: 6,
    border: "1px solid var(--dt-border2)",
  },
  errorText: {
    margin: 0,
    whiteSpace: "pre-wrap",
    wordBreak: "break-word",
    fontFamily: "'IBM Plex Mono', monospace",
    fontSize: 11,
    lineHeight: 1.5,
    color: "var(--dt-redText)",
  },
  emptyState: {
    textAlign: "center",
    padding: "32px 0",
    fontSize: 13,
    color: "var(--dt-text5)",
  },
  trainingInfo: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 16,
    flexWrap: "wrap",
    background: "var(--dt-surface2)",
    borderRadius: 10,
    padding: "16px 20px",
    border: "1px solid var(--dt-border2)",
    marginBottom: 12,
  },
  trainingStatus: {
    display: "flex",
    alignItems: "center",
    gap: 14,
  },
  docIcon: {
    width: 44,
    height: 44,
    background: "var(--dt-infoBg)",
    borderRadius: 10,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    fontSize: 22,
    flexShrink: 0,
  },
  trainingActions: {
    display: "flex",
    gap: 10,
    flexShrink: 0,
  },
  uploadBtn: {
    fontSize: 13,
    fontWeight: 700,
    padding: "10px 18px",
    borderRadius: 10,
    border: "none",
    background: "linear-gradient(135deg, var(--dt-accent) 0%, var(--dt-accent2) 100%)",
    color: "#f7f9ff",
    cursor: "pointer",
    fontFamily: "inherit",
    boxShadow: "0 6px 16px -8px rgba(79,70,229,0.6)",
  },
  deleteBtn: {
    fontSize: 13,
    padding: "9px 16px",
    borderRadius: 8,
    border: "1px solid var(--dt-dangerBorder)",
    background: "transparent",
    color: "var(--dt-danger)",
    cursor: "pointer",
    fontFamily: "inherit",
  },
  docMsg: {
    fontSize: 13,
    padding: "10px 16px",
    borderRadius: 8,
    marginTop: 4,
  },
  trainingHow: {
    display: "flex",
    flexDirection: "column",
    gap: 16,
  },
  howStep: {
    display: "flex",
    gap: 16,
    alignItems: "flex-start",
  },
  howStepNum: {
    width: 28,
    height: 28,
    borderRadius: "50%",
    background: "linear-gradient(135deg, var(--dt-accent) 0%, var(--dt-accent2) 100%)",
    color: "#f7f9ff",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    fontSize: 13,
    fontWeight: 700,
    flexShrink: 0,
    marginTop: 1,
  },
};
