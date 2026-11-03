// src/dashboard/SalesOverviewSection.jsx
// Merged "Sales Overview": top KPIs + Sales-by-Channel bar chart + Total-Orders
// stacked bar chart (approved vs pending, with new/repeat trend lines), filtered
// by 15 days / 3 / 6 / 12 months. Pure inline-SVG, mobile-safe (no chart dep).

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  fetchSalesOverview,
  fetchChatSummaryLatest,
  fetchAbandonedCarts,
  fetchPaymentDropouts,
} from "./dashboardApi";
import { useDashDark, chartTheme } from "./theme";
import { useFeature } from "../auth/AccessContext";
import { openChatPeek } from "../chat/chatPeekBus";

// Channel order/colours now come from chartTheme().CH (theme-aware — the near-
// black "AI Assistant" swatch becomes legible in dark mode). See ./theme.js.
// Chronological — ordered by how far back each window reaches, nearest first.
// "This Month"/"Last Month" are calendar months bucketed day-wise (this one runs
// 1st → today; last month is closed at both ends). This array IS the dropdown
// order; keep it sorted by reach when adding a period.
const PERIODS = [
  { id: "today", label: "Today" },
  { id: "month", label: "This Month" },
  { id: "15d", label: "15 Days" },
  { id: "last_month", label: "Last Month" },
  { id: "3m", label: "3 Months" },
  { id: "6m", label: "6 Months" },
  { id: "12m", label: "12 Months" },
];
const inr = (n) =>
  "₹" + Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: 0 });
const num = (n) => Number(n || 0).toLocaleString("en-IN");
// "12 Jul, 18:04" — timestamps in the drop-off lists.
const fmtWhen = (iso) => {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? "—"
    : d.toLocaleString([], {
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      });
};

/* ── CHART TWEAKS (2026-06) — see CHART_CHANGES_NOTES.md to revert ──
   Helpers added for: MMM-DD x-axis labels + numeric "Orders" Y-axis. */
const MON = [
  "JAN",
  "FEB",
  "MAR",
  "APR",
  "MAY",
  "JUN",
  "JUL",
  "AUG",
  "SEP",
  "OCT",
  "NOV",
  "DEC",
];
// "2026-06-19" → "JUN-19" (day) ; "2026-06" → "JUN-26" (month)
const fmtBucketLabel = (b, bucket) => {
  const [Y, M, D] = String(b).split("-");
  const mi = (parseInt(M, 10) || 1) - 1;
  return bucket === "day"
    ? `${MON[mi]}-${D}`
    : `${MON[mi]}-${(Y || "").slice(2)}`;
};
// Compact axis tick: 1240 → "1.2k", keeps Y labels narrow.
const axisTick = (v) => {
  const r = Math.round(v);
  return r >= 1000
    ? (r / 1000).toFixed(r >= 10000 ? 0 : 1).replace(/\.0$/, "") + "k"
    : String(r);
};
// "Nice" rounded axis max (multiple of a 1/2/5/10 step ×4) — gives clean ticks
// AND a little headroom above the tallest bar so the growth % label never clips.
const niceMax = (m) => {
  if (!(m > 0)) return 1;
  const raw = m / 4;
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const n = raw / pow;
  const step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * pow;
  return step * 4;
};
// Conversion rate for a bucket = approved ÷ received (total orders). Shown on top
// of each bar so the chart reads "tall bar = orders received, % = converted".
const conversionPct = (approved, total) => {
  const t = Number(total) || 0;
  if (t <= 0) return null;
  return Math.round((Number(approved || 0) / t) * 100);
};
// Colour-coded by health so the rate is readable at a glance.
const convColor = (ct, pct) =>
  pct >= 60 ? ct.convHigh : pct >= 30 ? ct.convMid : ct.convLow;
// Same green/amber/red for the Items Ordered success rate (paid ÷ ordered).
// 0 stays muted: on a period where nothing has settled yet, a column of red
// zeroes shouts about timing, not about a problem with the item.
const rateColor = (pct, muted) =>
  pct >= 60 ? "#10b981" : pct >= 30 ? "#f59e0b" : pct > 0 ? "#ef4444" : muted;
// Reusable left Y-axis: 0/¼/½/¾/max numeric ticks. Colour reuses the existing
// #94a3b8 axis grey (no new colours introduced). The rotated "Orders" title was
// removed — it ate horizontal space on both mobile and desktop.
function YAxis({ PL, max, y, fs, fill }) {
  return (
    <g>
      {[0, 0.25, 0.5, 0.75, 1].map((f) => (
        <text
          key={f}
          x={PL - 6}
          y={y(max * f) + fs * 0.34}
          textAnchor="end"
          style={{ fontSize: fs, fill }}
        >
          {axisTick(max * f)}
        </text>
      ))}
    </g>
  );
}

const card = {
  background: "#fff",
  border: "1px solid #e8eaf0",
  borderRadius: 16,
  padding: 16,
  minWidth: 0,
  boxShadow: "0 1px 3px rgba(16,24,40,0.04)",
};
const lab = {
  fontSize: 11,
  fontWeight: 800,
  letterSpacing: 0.4,
  textTransform: "uppercase",
  color: "#94a3b8",
};
// Theme overlays for the card/label so dark mode gets glassy surfaces.
const themedCard = (ct) => ({
  ...card,
  background: ct.cardBg,
  border: ct.cardBorder,
  boxShadow: ct.cardShadow,
});
const themedLab = (ct) => ({ ...lab, color: ct.labMuted });

// Measure a container's px width so charts fill it crisply at a fixed height
// (1 svg unit = 1px) instead of scaling the whole viewBox taller on big screens.
function useMeasure() {
  const ref = useRef(null);
  const [w, setW] = useState(760);
  // Seed from the real container BEFORE the first paint. Starting at the 760
  // default and letting the observer correct it a frame later drew every chart
  // at desktop width first — on a 390px phone that is a visible jump each time
  // the section mounts.
  useLayoutEffect(() => {
    const cw = ref.current?.getBoundingClientRect().width;
    if (cw) setW(cw);
  }, []);
  useEffect(() => {
    if (!ref.current || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((es) => {
      const cw = es[0]?.contentRect?.width;
      if (cw) setW(cw);
    });
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, Math.max(280, w)];
}

// True on large monitors (≈24"+/1800px) — bump fonts/heights for readability.
function useBig() {
  const [b, setB] = useState(
    () => typeof window !== "undefined" && window.innerWidth >= 1800,
  );
  useEffect(() => {
    const q = window.matchMedia("(min-width:1800px)");
    const f = (e) => setB(e.matches);
    q.addEventListener("change", f);
    return () => q.removeEventListener("change", f);
  }, []);
  return b;
}

// Phone-sized viewport — desktop always paints the on-bar % (no tooltip needed),
// phones fall back to the tap tooltip when columns are too tight.
function useIsMobile() {
  const [m, setM] = useState(
    () =>
      typeof window !== "undefined" &&
      window.matchMedia("(max-width:768px)").matches,
  );
  useEffect(() => {
    const q = window.matchMedia("(max-width:768px)");
    const f = (e) => setM(e.matches);
    q.addEventListener("change", f);
    return () => q.removeEventListener("change", f);
  }, []);
  return m;
}

function KpiCard({
  title,
  value,
  accent = "#6366f1",
  rows = [],
  children,
  big = false,
}) {
  const ct = chartTheme(useDashDark());
  return (
    <div
      style={{
        ...themedCard(ct),
        padding: big ? 22 : 16,
        display: "flex",
        flexDirection: "column",
        gap: big ? 11 : 8,
      }}
    >
      <span style={{ ...themedLab(ct), fontSize: big ? 13 : 11 }}>{title}</span>
      {value != null && (
        <span
          style={{
            fontSize: big ? 32 : 24,
            fontWeight: 800,
            color: ct.kpiValue,
            lineHeight: 1,
          }}
        >
          {value}
        </span>
      )}
      {rows.map((r, i) => (
        <div
          key={i}
          style={{
            display: "flex",
            justifyContent: "space-between",
            fontSize: big ? 15 : 12.5,
          }}
        >
          <span style={{ color: ct.kpiRow }}>{r.k}</span>
          <span style={{ fontWeight: 800, color: r.c || accent }}>{r.v}</span>
        </div>
      ))}
      {children}
    </div>
  );
}

/* Items Ordered — compact top-5 leaderboard on the card; "View all" opens the
   lightbox with the full list. Deliberately mirrors the KpiCard footprint (same
   surface, padding, label + row styling) so it slots into the KPI grid without
   growing taller or wider than its siblings. `labels` lets the Orders by State
   card reuse it: there each row is a state and qty/qty_paid are order counts. */
const ITEM_LABELS = {
  title: "Items Ordered Online", name: "Item", qty: "Units", unit: "units",
  noun: "items", nounPl: "products", empty: "No items ordered",
  paidTip: "Units on completed orders — paid and shipped (not rejected)",
  rateTip: "Paid units ÷ ordered units for this item",
};
const STATE_LABELS = {
  title: "Orders by State", name: "State", qty: "Orders", unit: "orders",
  noun: "states", nounPl: "states", empty: "No orders",
  paidTip: "Completed orders — paid and shipped (not rejected)",
  rateTip: "Paid orders ÷ total orders for this state",
};
function ItemsOrderedCard({ items = [], periodLabel = "", big = false, labels = ITEM_LABELS }) {
  const ct = chartTheme(useDashDark());
  const [open, setOpen] = useState(false);
  const list = items || [];
  const top = list.slice(0, 5);
  const units = list.reduce((s, r) => s + (Number(r.qty) || 0), 0);
  // Units on orders that actually completed: paid and shipped (an AWB exists).
  // No invoice is required — invoicing happens after shipping here.
  // See _converted() in routes/dashboard.py.
  const paidUnits = list.reduce((s, r) => s + (Number(r.qty_paid) || 0), 0);

  const Row = (r, i) => (
    <div
      key={`${r.name}-${i}`}
      style={{
        display: "flex",
        justifyContent: "space-between",
        gap: 10,
        fontSize: big ? 15 : 12.5,
        minWidth: 0,
      }}
    >
      <span
        style={{
          color: ct.kpiRow,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
          minWidth: 0,
        }}
      >
        {r.name}
      </span>
      <span
        style={{
          fontWeight: 800,
          color: ct.hover,
          whiteSpace: "nowrap",
          flexShrink: 0,
        }}
      >
        {num(r.qty)}
      </span>
    </div>
  );

  return (
    <div
      style={{
        ...themedCard(ct),
        padding: big ? 22 : 16,
        display: "flex",
        flexDirection: "column",
        gap: big ? 11 : 8,
        minWidth: 0,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "baseline",
          justifyContent: "space-between",
          gap: 8,
        }}
      >
        <span style={{ ...themedLab(ct), fontSize: big ? 13 : 11 }}>
          {labels.title}
        </span>
        {units > 0 && (
          <span
            style={{
              fontSize: big ? 12 : 10.5,
              fontWeight: 700,
              color: ct.labMuted,
              whiteSpace: "nowrap",
            }}
          >
            {num(units)} {labels.unit}
          </span>
        )}
      </div>
      {top.length === 0 ? (
        <span style={{ fontSize: big ? 14 : 12.5, color: ct.labMuted }}>
          {labels.empty}.
        </span>
      ) : (
        top.map(Row)
      )}
      {list.length > 5 && (
        <button
          type="button"
          onClick={() => setOpen(true)}
          style={{
            marginTop: "auto",
            alignSelf: "flex-start",
            background: "none",
            border: "none",
            padding: "2px 0",
            color: ct.hover,
            fontWeight: 800,
            fontSize: big ? 13 : 11.5,
            cursor: "pointer",
            fontFamily: "inherit",
          }}
        >
          View all {list.length} {labels.noun} →
        </button>
      )}
      {open && (
        <ItemsLightbox
          items={list}
          periodLabel={periodLabel}
          units={units}
          paidUnits={paidUnits}
          onClose={() => setOpen(false)}
          ct={ct}
          big={big}
          labels={labels}
        />
      )}
    </div>
  );
}

/* Full items list — lightbox/modal. Theme-aware, scrollable, closes on backdrop
   click or Esc. Caps at min(560px,90vw) / 80vh so it stays usable on mobile. */
function ItemsLightbox({
  items = [],
  periodLabel = "",
  units = 0,
  paidUnits = 0,
  onClose,
  ct,
  big = false,
  labels = ITEM_LABELS,
}) {
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prevOverflow;
    };
  }, [onClose]);

  return (
    <div
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 1000,
        background: "rgba(15,23,42,0.55)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 16,
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          ...themedCard(ct),
          width: "min(560px, 100%)",
          maxHeight: "80vh",
          display: "flex",
          flexDirection: "column",
          padding: 0,
          overflow: "hidden",
          boxShadow: "0 24px 60px rgba(0,0,0,0.4)",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "flex-start",
            justifyContent: "space-between",
            gap: 12,
            padding: big ? "18px 20px" : "14px 16px",
            borderBottom: ct.cardBorder,
          }}
        >
          <div style={{ minWidth: 0 }}>
            <div
              style={{
                fontSize: big ? 17 : 15,
                fontWeight: 800,
                color: ct.heading,
              }}
            >
              {labels.title}
            </div>
            <div
              style={{
                fontSize: big ? 12.5 : 11.5,
                color: ct.labMuted,
                marginTop: 2,
              }}
            >
              {periodLabel ? `${periodLabel} · ` : ""}
              {num(items.length)} {labels.nounPl} · {num(units)} ordered ·{" "}
              <b style={{ color: "#10b981", fontWeight: 800 }}>
                {num(paidUnits)} paid
              </b>
              {units > 0 && (
                <>
                  {" · "}
                  <b
                    style={{
                      color: rateColor(pctOf(paidUnits, units), ct.labMuted),
                      fontWeight: 800,
                    }}
                  >
                    {pctOf(paidUnits, units)}% success
                  </b>
                </>
              )}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            style={{
              flexShrink: 0,
              width: 30,
              height: 30,
              borderRadius: 8,
              border: ct.cardBorder,
              background: "transparent",
              color: ct.kpiRow,
              fontSize: 18,
              lineHeight: 1,
              cursor: "pointer",
              fontFamily: "inherit",
            }}
          >
            ×
          </button>
        </div>
        <div
          style={{
            overflowY: "auto",
            padding: big ? "6px 20px 16px" : "4px 16px 14px",
          }}
        >
          {items.length === 0 ? (
            <div
              style={{
                padding: 24,
                textAlign: "center",
                color: ct.labMuted,
                fontSize: 13,
              }}
            >
              {labels.empty} in this period.
            </div>
          ) : (
            <>
              {/* Column header — without it "12  3" reads as two mystery numbers.
                  Gaps tighten on phones so four number columns + the name still
                  fit inside min(560px, 100vw − 32). */}
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: big ? 12 : 8,
                  position: "sticky",
                  top: 0,
                  zIndex: 1,
                  background: ct.cardBg,
                  padding: big ? "8px 0 6px" : "6px 0 5px",
                  borderBottom: ct.cardBorder,
                  fontSize: big ? 11 : 10,
                  fontWeight: 800,
                  letterSpacing: 0.4,
                  textTransform: "uppercase",
                  color: ct.labMuted,
                }}
              >
                <span style={{ flexShrink: 0, width: 24 }} />
                <span style={{ flex: 1, minWidth: 0 }}>{labels.name}</span>
                <span
                  style={{
                    flexShrink: 0,
                    minWidth: big ? 52 : 46,
                    textAlign: "right",
                  }}
                >
                  {labels.qty}
                </span>
                <span
                  style={{
                    flexShrink: 0,
                    minWidth: big ? 52 : 42,
                    textAlign: "right",
                    color: "#10b981",
                  }}
                  title={labels.paidTip}
                >
                  Paid
                </span>
                <span
                  style={{
                    flexShrink: 0,
                    minWidth: big ? 56 : 44,
                    textAlign: "right",
                  }}
                  title={labels.rateTip}
                >
                  Success
                </span>
              </div>
              {items.map((r, i) => (
                <div
                  key={`${r.name}-${i}`}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: big ? 12 : 8,
                    padding: big ? "10px 0" : "8px 0",
                    borderBottom: i < items.length - 1 ? ct.cardBorder : "none",
                  }}
                >
                  <span
                    style={{
                      flexShrink: 0,
                      width: 24,
                      fontSize: big ? 13 : 11.5,
                      fontWeight: 700,
                      color: ct.labMuted,
                      textAlign: "right",
                    }}
                  >
                    {i + 1}
                  </span>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div
                      style={{
                        fontSize: big ? 15 : 13,
                        color: ct.kpiValue,
                        overflowWrap: "anywhere",
                      }}
                    >
                      {r.name}
                    </div>
                    {r.orders != null && (
                    <div
                      style={{
                        fontSize: big ? 12 : 11,
                        color: ct.labMuted,
                        marginTop: 1,
                      }}
                    >
                      {num(r.orders)}{" "}
                      {Number(r.orders) === 1 ? "order" : "orders"}
                      {" · "}
                      {num(r.orders_paid)} paid
                    </div>
                    )}
                  </div>
                  <span
                    style={{
                      flexShrink: 0,
                      minWidth: big ? 52 : 46,
                      textAlign: "right",
                      fontSize: big ? 15 : 13,
                      fontWeight: 800,
                      color: ct.hover,
                      whiteSpace: "nowrap",
                    }}
                  >
                    {num(r.qty)}
                  </span>
                  {/* Paid units — greyed at 0 so a wall of green zeroes doesn't
                      shout on periods where nothing settled yet. */}
                  <span
                    style={{
                      flexShrink: 0,
                      minWidth: big ? 52 : 42,
                      textAlign: "right",
                      fontSize: big ? 15 : 13,
                      fontWeight: 800,
                      color: Number(r.qty_paid) > 0 ? "#10b981" : ct.labMuted,
                      whiteSpace: "nowrap",
                    }}
                  >
                    {num(r.qty_paid)}
                  </span>
                  {/* Success rate — how much of what was ordered actually got
                      paid for. "—" when nothing was ordered, so the column never
                      shows a 0% that is really a divide-by-zero. */}
                  <span
                    style={{
                      flexShrink: 0,
                      minWidth: big ? 56 : 44,
                      textAlign: "right",
                      fontSize: big ? 15 : 13,
                      fontWeight: 800,
                      color: rateColor(pctOf(r.qty_paid, r.qty), ct.labMuted),
                      whiteSpace: "nowrap",
                    }}
                  >
                    {Number(r.qty) > 0 ? `${pctOf(r.qty_paid, r.qty)}%` : "—"}
                  </span>
                </div>
              ))}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

/* Customers — the old "New Customers" + "Repeat Customers" cards merged into one.
   Each half shows that segment's ORDER count and how many of those were approved,
   and the freed-up footer carries Total Customers (moved off the AI Wallet card).
   Same footprint as any other KPI card — the merge fills the box, it doesn't grow it. */
function CustomersCard({ nc = {}, rc = {}, total = 0, big = false }) {
  const ct = chartTheme(useDashDark());

  const Half = ({ label, sub, orders, approved, color }) => (
    <div
      style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 2 }}
    >
      <span
        style={{
          fontSize: big ? 12.5 : 11,
          fontWeight: 800,
          color,
          letterSpacing: 0.2,
        }}
      >
        {label}
      </span>
      <span
        style={{
          fontSize: big ? 26 : 20,
          fontWeight: 800,
          color: ct.kpiValue,
          lineHeight: 1.05,
        }}
      >
        {num(orders)}
        <span
          style={{
            fontSize: big ? 12 : 10.5,
            fontWeight: 700,
            color: ct.labMuted,
            marginLeft: 4,
          }}
        >
          orders
        </span>
      </span>
      <span style={{ fontSize: big ? 12.5 : 11, fontWeight: 800, color }}>
        {pctOf(approved, orders)}% approved
      </span>
      <span style={{ fontSize: big ? 11.5 : 10, color: ct.labMuted }}>
        {sub}
      </span>
    </div>
  );

  return (
    <div
      style={{
        ...themedCard(ct),
        padding: big ? 22 : 16,
        display: "flex",
        flexDirection: "column",
        gap: big ? 11 : 8,
        minWidth: 0,
      }}
    >
      <span style={{ ...themedLab(ct), fontSize: big ? 13 : 11 }}>
        Customers
      </span>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr 1fr",
          gap: big ? 14 : 10,
          alignItems: "start",
        }}
      >
        {/* Segments are lifetime CONVERTED orders (paid + shipped, not
            rejected) — not "orders placed ever". See the `life` CTE and
            _converted() in routes/dashboard.py. */}
        <Half
          label="New"
          sub="≤1 completed order ever"
          orders={nc.orders}
          approved={nc.orders_approved}
          color="#6366f1"
        />
        <Half
          label="Repeat"
          sub="2+ completed orders ever"
          orders={rc.orders}
          approved={rc.orders_approved}
          color="#8b5cf6"
        />
      </div>
      <div
        style={{
          marginTop: "auto",
          paddingTop: big ? 12 : 10,
          borderTop: ct.cardBorder,
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
        }}
      >
        <span style={{ ...themedLab(ct), fontSize: big ? 13 : 11 }}>
          Total Customers
        </span>
        <span
          style={{
            fontSize: big ? 22 : 17,
            fontWeight: 800,
            color: ct.kpiValue,
          }}
        >
          {num(total)}
        </span>
      </div>
    </div>
  );
}

/* Drop-offs — one KPI card split into two tappable halves: carts abandoned before
   an order was ever created, and orders that got a Razorpay link but were never
   paid. Either half opens the customers + items behind the number. */
function DropoffCard({ dropoffs = {}, period, periodLabel = "", big = false }) {
  const ct = chartTheme(useDashDark());
  const [open, setOpen] = useState(null); // "cart" | "payment" | null
  // Payment dropouts come from the Razorpay API, so they are fetched HERE rather
  // than arriving with the overview payload — a slow Razorpay now delays one
  // number instead of every KPI on the page. null = still loading.
  const [payDrop, setPayDrop] = useState(null);

  useEffect(() => {
    let live = true;
    setPayDrop(null);
    // limit=1 — we want `count`, not the rows; the lightbox fetches those.
    fetchPaymentDropouts(period, 1)
      .then((r) => live && setPayDrop(r || {}))
      .catch(() => live && setPayDrop({ available: false }));
    return () => {
      live = false;
    };
  }, [period]);

  const Half = ({ id, label, hint, value, color, loading = false }) => (
    <button
      type="button"
      onClick={() => setOpen(id)}
      title={hint}
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "flex-start",
        gap: 2,
        minWidth: 0,
        // No padding/negative margins: the halves sit flush with the card label,
        // and the whole block is the tap target (it fills its grid column).
        padding: 0,
        border: "none",
        background: "transparent",
        cursor: "pointer",
        fontFamily: "inherit",
        textAlign: "left",
        width: "100%",
      }}
    >
      <span
        style={{
          fontSize: big ? 12.5 : 11,
          fontWeight: 800,
          color,
          letterSpacing: 0.2,
        }}
      >
        {label}
      </span>
      <span
        style={{
          fontSize: big ? 28 : 22,
          fontWeight: 800,
          color: ct.kpiValue,
          lineHeight: 1.05,
        }}
      >
        {/* "…" while the number is still in flight; "—" when the source is
            unreachable (Razorpay down / keys missing) — either beats showing 0,
            which would read as "nobody dropped out". */}
        {loading ? "…" : value == null ? "—" : num(value)}
      </span>
      <span
        style={{
          fontSize: big ? 11.5 : 10,
          color: ct.labMuted,
          overflowWrap: "anywhere",
        }}
      >
        {hint}
      </span>
      <span
        style={{
          fontSize: big ? 12 : 10.5,
          fontWeight: 800,
          color: ct.hover,
          marginTop: 2,
        }}
      >
        View list →
      </span>
    </button>
  );

  return (
    <div
      style={{
        ...themedCard(ct),
        padding: big ? 22 : 16,
        display: "flex",
        flexDirection: "column",
        gap: big ? 11 : 8,
        minWidth: 0,
      }}
    >
      <span style={{ ...themedLab(ct), fontSize: big ? 13 : 11 }}>
        Drop-offs
      </span>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr 1fr",
          gap: big ? 14 : 10,
          alignItems: "start",
        }}
      >
        <Half
          id="cart"
          label="Abandoned carts"
          hint="Items left in cart, never ordered"
          value={dropoffs.abandoned_carts}
          color="#f59e0b"
        />
        <Half
          id="payment"
          label="Payment dropouts"
          hint={
            // Anything that came back without available:true — an error payload,
            // a 403, a bare {} — is "we could not ask", not "zero dropouts".
            payDrop && !payDrop.available
              ? "Razorpay unreachable"
              : "Reached payment screen, didn't pay"
          }
          value={payDrop?.available ? payDrop.count : null}
          loading={payDrop === null}
          color="#ef4444"
        />
      </div>
      {open && (
        <DropoffLightbox
          kind={open}
          period={period}
          periodLabel={periodLabel}
          onClose={() => setOpen(null)}
          ct={ct}
          big={big}
        />
      )}
    </div>
  );
}

/* The list behind a drop-off number — customers + the items they were buying.
   Carts come from the store's `carts`/`cart_items` tables; payment dropouts come
   from the Razorpay API. Either side can be missing customer details, so a row
   always leads with whatever identifies it and still lists the items. */
function DropoffLightbox({
  kind,
  period,
  periodLabel = "",
  onClose,
  ct,
  big = false,
}) {
  const isCart = kind === "cart";
  const [rows, setRows] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prevOverflow;
    };
  }, [onClose]);

  useEffect(() => {
    let live = true;
    const load = isCart ? fetchAbandonedCarts : fetchPaymentDropouts;
    load(period)
      .then((r) => {
        if (!live) return;
        setRows(isCart ? r.carts || [] : r.orders || []);
        if (r.error) setError(r.error);
      })
      .catch(() => live && setError("Could not load this list."));
    return () => {
      live = false;
    };
  }, [isCart, period]);

  const title = isCart ? "Abandoned carts" : "Razorpay payment dropouts";
  const blurb = isCart
    ? "Carts still holding items that never became an order."
    : "Reached the Razorpay payment screen, never completed.";

  return (
    <div
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 1000,
        background: "rgba(15,23,42,0.55)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 16,
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          ...themedCard(ct),
          width: "min(640px, 100%)",
          maxHeight: "80vh",
          display: "flex",
          flexDirection: "column",
          padding: 0,
          overflow: "hidden",
          boxShadow: "0 24px 60px rgba(0,0,0,0.4)",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "flex-start",
            justifyContent: "space-between",
            gap: 12,
            padding: big ? "18px 20px" : "14px 16px",
            borderBottom: ct.cardBorder,
          }}
        >
          <div style={{ minWidth: 0 }}>
            <div
              style={{
                fontSize: big ? 17 : 15,
                fontWeight: 800,
                color: ct.heading,
              }}
            >
              {title}
            </div>
            <div
              style={{
                fontSize: big ? 12.5 : 11.5,
                color: ct.labMuted,
                marginTop: 2,
              }}
            >
              {periodLabel ? `${periodLabel} · ` : ""}
              {rows
                ? `${num(rows.length)} ${rows.length === 1 ? "entry" : "entries"} · `
                : ""}
              {blurb}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            style={{
              flexShrink: 0,
              width: 30,
              height: 30,
              borderRadius: 8,
              border: ct.cardBorder,
              background: "transparent",
              color: ct.kpiRow,
              fontSize: 18,
              lineHeight: 1,
              cursor: "pointer",
              fontFamily: "inherit",
            }}
          >
            ×
          </button>
        </div>
        <div
          style={{
            overflowY: "auto",
            padding: big ? "6px 20px 16px" : "4px 16px 14px",
          }}
        >
          {error ? (
            <div
              style={{
                padding: 24,
                textAlign: "center",
                color: "#ef4444",
                fontSize: 13,
              }}
            >
              {error}
            </div>
          ) : rows === null ? (
            <div
              style={{
                padding: 24,
                textAlign: "center",
                color: ct.labMuted,
                fontSize: 13,
              }}
            >
              Loading…
            </div>
          ) : rows.length === 0 ? (
            <div
              style={{
                padding: 24,
                textAlign: "center",
                color: ct.labMuted,
                fontSize: 13,
              }}
            >
              Nothing dropped off in this period. 🎉
            </div>
          ) : (
            rows.map((r, i) => (
              <div
                key={r.cart_id || r.payment_id || r.order_id || i}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: 4,
                  padding: big ? "12px 0" : "10px 0",
                  borderBottom: i < rows.length - 1 ? ct.cardBorder : "none",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "baseline",
                    justifyContent: "space-between",
                    gap: 10,
                    flexWrap: "wrap",
                  }}
                >
                  <span
                    style={{
                      fontSize: big ? 15 : 13,
                      fontWeight: 800,
                      color: ct.kpiValue,
                      overflowWrap: "anywhere",
                    }}
                  >
                    {/* Guest carts and raw Razorpay attempts often have no name —
                        fall back to whatever does identify the person. */}
                    {r.customer_name ||
                      r.phone ||
                      r.email ||
                      "Unknown customer"}
                  </span>
                  <span
                    style={{
                      fontSize: big ? 13 : 11.5,
                      fontWeight: 800,
                      color: isCart ? ct.kpiRow : "#ef4444",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {inr(r.amount)}
                  </span>
                </div>
                <div
                  style={{
                    display: "flex",
                    alignItems: "baseline",
                    gap: 10,
                    flexWrap: "wrap",
                    fontSize: big ? 12.5 : 11,
                    color: ct.labMuted,
                  }}
                >
                  {isCart ? (
                    <>
                      {r.customer_name && r.phone ? (
                        <span style={{ fontWeight: 700 }}>{r.phone}</span>
                      ) : null}
                      {r.email ? <span>{r.email}</span> : null}
                      <span>{fmtWhen(r.last_activity)}</span>
                    </>
                  ) : (
                    <>
                      {r.customer_name && r.phone ? (
                        <span style={{ fontWeight: 700 }}>{r.phone}</span>
                      ) : null}
                      {r.order_id ? <span>{r.order_id}</span> : null}
                      {r.method ? <span>{r.method}</span> : null}
                      {r.attempts > 1 ? (
                        <span>{r.attempts} attempts</span>
                      ) : null}
                      <span>{fmtWhen(r.created_at)}</span>
                      {r.error ? (
                        <span style={{ color: "#ef4444" }}>{r.error}</span>
                      ) : null}
                    </>
                  )}
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  {(r.items || []).length === 0 ? (
                    <span
                      style={{ fontSize: big ? 12.5 : 11, color: ct.labMuted }}
                    >
                      {isCart
                        ? "No items captured"
                        : "Items unknown — attempt not linked to an order"}
                    </span>
                  ) : (
                    (r.items || []).map((it, k) => (
                      <span
                        key={`${it.sku_id || it.name}-${k}`}
                        style={{
                          fontSize: big ? 12.5 : 11,
                          fontWeight: 700,
                          color: ct.kpiRow,
                          background: ct.track,
                          borderRadius: 6,
                          padding: "3px 8px",
                          overflowWrap: "anywhere",
                        }}
                      >
                        {it.qty > 1 ? `${it.qty}× ` : ""}
                        {it.name}
                      </span>
                    ))
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

/* Sales by channel — grouped bars per day/month (4 colored bars), hover/touch tooltip */
function GroupedChannelChart({ series, bucket, totals }) {
  const big = useBig();
  const ct = chartTheme(useDashDark());
  const CHt = ct.CH;
  const [hover, setHover] = useState(null);
  const hideTimer = useRef(null);
  const [wrapRef, W] = useMeasure();
  if (!series.length)
    return (
      <div ref={wrapRef}>
        <Empty />
      </div>
    );
  // PL widened (was 8) to fit the numeric Y-axis — see CHART_CHANGES_NOTES.md
  const H = big ? 300 : 230,
    PL = big ? 38 : 26,
    PR = 8,
    PT = 10,
    PB = big ? 30 : 24;
  const axisFs = big ? 13 : 9,
    legFs = big ? 14 : 11.5;
  const n = series.length;
  // Bars are now received-tall (faded) with the converted part solid, so the axis
  // has to cover `received`. `?? orders` keeps a cached pre-`received` payload sane.
  const max = Math.max(
    1,
    ...series.flatMap((s) =>
      CHt.map((ch) => s.ch?.[ch.k]?.received ?? s.ch?.[ch.k]?.orders ?? 0),
    ),
  );
  const axisMax = niceMax(max); // clean ticks + headroom (matches OrdersChart)
  const innerW = W - PL - PR,
    innerH = H - PT - PB;
  const colW = innerW / n;
  const groupW = Math.min(colW * 0.9, big ? 110 : 84);
  const bw = Math.max(2, groupW / CHt.length - 1);
  const x0 = (i) => PL + colW * i + (colW - groupW) / 2;
  const y = (v) => PT + innerH - (v / axisMax) * innerH;
  const fmt = (b) => fmtBucketLabel(b, bucket);
  const showEvery = Math.ceil(n / (big ? 12 : 6));
  // On-bar conversion rate — horizontal and centred, like the Total Orders chart.
  // Four bars share one column and "36%" is ~0.85em per glyph, so the font steps
  // down until a 3-glyph label clears its bar's slot; below the floor nothing is
  // drawn and the tap tooltip carries the numbers (that is the phone case). One
  // size per chart so the row reads evenly — a rare 4-glyph "100%" that still
  // doesn't fit is dropped on its own rather than shrinking every other label.
  const labFs = (big ? [11, 10, 9] : [8, 7.5, 7]).find(
    (fs) => 3 * fs * 0.85 <= bw + 1,
  );
  const labFits = (txt) => labFs && txt.length * labFs * 0.85 <= bw + 1;
  const tmap = Object.fromEntries((totals || []).map((t) => [t.channel, t]));
  const periodRevenue = (totals || []).reduce(
    (s, t) => s + (Number(t.revenue) || 0),
    0,
  );

  const onMove = (e) => {
    if (hideTimer.current) {
      clearTimeout(hideTimer.current);
      hideTimer.current = null;
    }
    const rect = wrapRef.current?.getBoundingClientRect();
    if (!rect) return;
    const cx = e.clientX ?? e.touches?.[0]?.clientX,
      cy = e.clientY ?? e.touches?.[0]?.clientY;
    if (cx == null) return;
    const px = cx - rect.left;
    const i = Math.max(
      0,
      Math.min(n - 1, Math.floor(((px / rect.width) * W - PL) / colW)),
    );
    setHover({ i, x: px, y: cy - rect.top });
  };
  // Desktop (mouse): hide immediately. Touch: keep the 2s lingering tooltip.
  const onLeave = (e) => {
    if (hideTimer.current) {
      clearTimeout(hideTimer.current);
      hideTimer.current = null;
    }
    if (e?.pointerType === "mouse") {
      setHover(null);
      return;
    }
    hideTimer.current = setTimeout(() => setHover(null), 2000);
  };

  const hb = hover != null ? series[hover.i] : null;
  const hbRevenue = hb
    ? CHt.reduce((s, ch) => s + (hb.ch?.[ch.k]?.revenue || 0), 0)
    : 0;
  const hbOrders = hb
    ? CHt.reduce((s, ch) => s + (hb.ch?.[ch.k]?.orders || 0), 0)
    : 0;
  const hbRecv = hb
    ? CHt.reduce(
        (s, ch) => s + (hb.ch?.[ch.k]?.received ?? hb.ch?.[ch.k]?.orders ?? 0),
        0,
      )
    : 0;
  const hbConv = conversionPct(hbOrders, hbRecv);
  return (
    <div
      ref={wrapRef}
      style={{ position: "relative" }}
      onPointerMove={onMove}
      onPointerDown={onMove}
      onPointerLeave={onLeave}
    >
      <div
        style={{
          display: "flex",
          gap: big ? 20 : 14,
          marginBottom: 4,
          fontSize: legFs,
          fontWeight: 700,
          flexWrap: "wrap",
        }}
      >
        {CHt.map((ch) => {
          const t = tmap[ch.k] || {};
          const recv = t.received ?? t.orders ?? 0;
          const pct = conversionPct(t.orders, recv);
          return (
            <span
              key={ch.k}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 5,
                color: ct.legend,
              }}
            >
              <span
                style={{
                  width: big ? 13 : 11,
                  height: big ? 13 : 11,
                  borderRadius: 3,
                  background: ch.c,
                }}
              />
              {ch.k}
              <span style={{ color: ct.labMuted, fontWeight: 600 }}>
                ({num(t.orders || 0)}/{num(recv)} ·{" "}
                <span
                  style={{
                    color: pct == null ? ct.labMuted : convColor(ct, pct),
                  }}
                >
                  {pct == null ? "—" : pct + "%"}
                </span>{" "}
                · {inr(t.revenue || 0)})
              </span>
            </span>
          );
        })}
      </div>
      <div
        style={{
          fontSize: big ? 13 : 11.5,
          fontWeight: 800,
          color: ct.kpiValue,
          marginBottom: 8,
        }}
      >
        Total revenue (selected period): {inr(periodRevenue)}
      </div>
      <svg
        width="100%"
        viewBox={`0 0 ${W} ${H}`}
        style={{ display: "block", touchAction: "pan-y" }}
      >
        {[0.25, 0.5, 0.75, 1].map((f) => (
          <line
            key={f}
            x1={PL}
            x2={W - PR}
            y1={y(axisMax * f)}
            y2={y(axisMax * f)}
            stroke={ct.grid}
            strokeWidth="1"
          />
        ))}
        <line
          x1={PL}
          x2={W - PR}
          y1={y(0)}
          y2={y(0)}
          stroke={ct.baseline}
          strokeWidth="1"
        />
        <YAxis PL={PL} max={axisMax} y={y} fs={axisFs} fill={ct.axis} />
        {hover != null && (
          <rect
            x={PL + colW * hover.i}
            y={PT}
            width={colW}
            height={innerH}
            fill={ct.hover}
            opacity="0.06"
          />
        )}
        {series.map((s, i) => (
          <g key={i}>
            {CHt.map((ch, j) => {
              const c = s.ch?.[ch.k] || {};
              const v = c.orders || 0;
              const recv = c.received ?? v;
              const h = (v / axisMax) * innerH;
              const hr = (recv / axisMax) * innerH;
              const bx = x0(i) + j * (bw + 1);
              const pct = conversionPct(v, recv);
              const lab = pct == null ? null : `${pct}%`;
              const fits = lab && labFits(lab);
              return (
                <g key={ch.k}>
                  <rect
                    x={bx}
                    y={PT + innerH - hr}
                    width={bw}
                    height={hr}
                    rx="1.5"
                    fill={ch.c}
                    fillOpacity="0.3"
                  />
                  <rect
                    x={bx}
                    y={PT + innerH - h}
                    width={bw}
                    height={h}
                    rx="1.5"
                    fill={ch.c}
                  />
                  {fits && (
                    <text
                      x={bx + bw / 2}
                      y={Math.max(PT + innerH - hr - 3, PT + labFs)}
                      textAnchor="middle"
                      style={{
                        fontSize: labFs,
                        fontWeight: 700,
                        fill: convColor(ct, pct),
                      }}
                    >
                      {lab}
                    </text>
                  )}
                </g>
              );
            })}
            {i % showEvery === 0 && (
              <text
                x={PL + colW * (i + 0.5)}
                y={H - 7}
                textAnchor="middle"
                style={{ fontSize: axisFs, fill: ct.axis }}
              >
                {fmt(s.bucket)}
              </text>
            )}
          </g>
        ))}
      </svg>
      {hb && (
        <div
          style={{
            position: "absolute",
            left: Math.min(Math.max(hover.x - 70, 0), W - (big ? 245 : 195)),
            top: Math.max(hover.y - (big ? 132 : 112), 0),
            width: big ? 235 : 185,
            pointerEvents: "none",
            zIndex: 5,
            background: ct.tipBg,
            color: "#fff",
            borderRadius: 10,
            padding: big ? "10px 12px" : "8px 10px",
            fontSize: big ? 13.5 : 11.5,
            boxShadow: "0 8px 24px rgba(0,0,0,0.45)",
            border: "1px solid rgba(148,163,184,0.18)",
          }}
        >
          <div style={{ fontWeight: 800, marginBottom: 5 }}>{hb.bucket}</div>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              gap: 8,
              marginBottom: 5,
              paddingBottom: 5,
              borderBottom: "1px solid rgba(148,163,184,0.22)",
            }}
          >
            <span style={{ color: "#cbd5e1" }}>Total revenue</span>
            <span style={{ fontWeight: 800 }}>{inr(hbRevenue)}</span>
          </div>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              gap: 8,
              marginBottom: 5,
              paddingBottom: 5,
              borderBottom: "1px solid rgba(148,163,184,0.22)",
            }}
          >
            <span style={{ color: "#cbd5e1" }}>Converted</span>
            <span style={{ fontWeight: 800 }}>
              {num(hbOrders)}/{num(hbRecv)}
              {hbConv == null ? "" : ` · ${hbConv}%`}
            </span>
          </div>
          {CHt.map((ch) => {
            const c = hb.ch?.[ch.k] || {};
            const recv = c.received ?? c.orders ?? 0;
            const pct = conversionPct(c.orders, recv);
            return (
              <div
                key={ch.k}
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  gap: 8,
                  opacity: recv ? 1 : 0.5,
                }}
              >
                <span
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 5,
                    whiteSpace: "nowrap",
                  }}
                >
                  <span
                    style={{
                      width: 8,
                      height: 8,
                      borderRadius: 2,
                      background: ch.c,
                    }}
                  />
                  {ch.k}
                </span>
                <span
                  style={{
                    fontWeight: 700,
                    textAlign: "right",
                    whiteSpace: "nowrap",
                  }}
                >
                  {num(c.orders || 0)}/{num(recv)}
                  {pct == null ? null : (
                    <>
                      {" · "}
                      <span style={{ color: convColor(ct, pct) }}>{pct}%</span>
                    </>
                  )}
                  <br />
                  {inr(c.revenue || 0)}
                </span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

/* Total orders — stacked bars (approved dark + rest light) + new/repeat trend lines */
function OrdersChart({ series, bucket }) {
  const big = useBig();
  const isMobile = useIsMobile();
  const ct = chartTheme(useDashDark());
  const [hover, setHover] = useState(null);
  const hideTimer = useRef(null);
  const [wrapRef, W] = useMeasure();
  if (!series.length)
    return (
      <div ref={wrapRef}>
        <Empty />
      </div>
    );
  // PL widened (was 6) to fit the numeric Y-axis — see CHART_CHANGES_NOTES.md
  const H = big ? 280 : 210,
    PL = big ? 38 : 26,
    PR = 6,
    PT = 10,
    PB = big ? 30 : 26;
  const axisFs = big ? 13 : 9,
    legFs = big ? 14 : 11.5;
  const n = series.length;
  const maxBar = Math.max(1, ...series.map((d) => d.total));
  const maxLine = Math.max(
    1,
    ...series.flatMap((d) => [d.new_orders, d.repeat_orders]),
  );
  const max = Math.max(maxBar, maxLine);
  const axisMax = niceMax(max); // headroom for the on-bar growth % labels
  const innerW = W - PL - PR,
    innerH = H - PT - PB;
  const colW = innerW / n;
  const bw = Math.min(big ? 64 : 40, Math.max(4, colW * 0.62));
  const cx = (i) => PL + colW * (i + 0.5);
  const y = (v) => PT + innerH - (v / axisMax) * innerH;
  const fmtLabel = (b) => fmtBucketLabel(b, bucket);
  const line = (key) =>
    series
      .map(
        (d, i) => `${i ? "L" : "M"}${cx(i).toFixed(1)},${y(d[key]).toFixed(1)}`,
      )
      .join(" ");
  const showEvery = Math.ceil(n / (big ? 12 : 6));
  // Desktop ALWAYS shows the on-bar conversion % (per request — no tooltip needed
  // there). Phones only paint it when columns are wide enough, else the tap
  // tooltip carries it.
  const showPct = !isMobile || colW >= 30;
  const pctFs = big ? 12 : 8.5;

  const onMove = (e) => {
    if (hideTimer.current) {
      clearTimeout(hideTimer.current);
      hideTimer.current = null;
    }
    const rect = wrapRef.current?.getBoundingClientRect();
    if (!rect) return;
    const cxp = e.clientX ?? e.touches?.[0]?.clientX,
      cyp = e.clientY ?? e.touches?.[0]?.clientY;
    if (cxp == null) return;
    const px = cxp - rect.left;
    const i = Math.max(
      0,
      Math.min(n - 1, Math.floor(((px / rect.width) * W - PL) / colW)),
    );
    setHover({ i, x: px, y: cyp - rect.top });
  };
  // Desktop (mouse): hide immediately. Touch: keep the 2s lingering tooltip.
  const onLeave = (e) => {
    if (hideTimer.current) {
      clearTimeout(hideTimer.current);
      hideTimer.current = null;
    }
    if (e?.pointerType === "mouse") {
      setHover(null);
      return;
    }
    hideTimer.current = setTimeout(() => setHover(null), 2000);
  };
  const hd = hover != null ? series[hover.i] : null;

  return (
    <div
      ref={wrapRef}
      style={{ position: "relative" }}
      onPointerMove={onMove}
      onPointerDown={onMove}
      onPointerLeave={onLeave}
    >
      <div
        style={{
          display: "flex",
          gap: big ? 20 : 14,
          marginBottom: 8,
          fontSize: legFs,
          fontWeight: 700,
          flexWrap: "wrap",
        }}
      >
        <Lg c={ct.apprBar} s text="Approved" />
        <Lg c={ct.pendBar} s text="Pending / rejected" />
        <Lg c={ct.newLine} text="New customers" />
        <Lg c={ct.repeatLine} text="Repeat customers" />
      </div>
      <svg
        width="100%"
        viewBox={`0 0 ${W} ${H}`}
        style={{ display: "block", touchAction: "pan-y" }}
      >
        {[0.25, 0.5, 0.75, 1].map((f) => (
          <line
            key={f}
            x1={PL}
            x2={W - PR}
            y1={y(axisMax * f)}
            y2={y(axisMax * f)}
            stroke={ct.grid}
            strokeWidth="1"
          />
        ))}
        <line
          x1={PL}
          x2={W - PR}
          y1={y(0)}
          y2={y(0)}
          stroke={ct.baseline}
          strokeWidth="1"
        />
        <YAxis PL={PL} max={axisMax} y={y} fs={axisFs} fill={ct.axis} />
        {hover != null && (
          <rect
            x={PL + colW * hover.i}
            y={PT}
            width={colW}
            height={innerH}
            fill={ct.hover}
            opacity="0.06"
          />
        )}
        {series.map((d, i) => {
          const x = cx(i) - bw / 2;
          const hTotal = (d.total / axisMax) * innerH;
          const hAppr = (d.approved / axisMax) * innerH;
          const conv = showPct ? conversionPct(d.approved, d.total) : null;
          return (
            <g key={i}>
              <rect
                x={x}
                y={y(d.total)}
                width={bw}
                height={hTotal}
                rx="2"
                fill={ct.pendBar}
              />
              <rect
                x={x}
                y={PT + innerH - hAppr}
                width={bw}
                height={hAppr}
                rx="2"
                fill={ct.apprBar}
              />
              {conv != null && (
                <text
                  x={cx(i)}
                  y={Math.max(y(d.total) - 5, PT + pctFs)}
                  textAnchor="middle"
                  style={{
                    fontSize: pctFs,
                    fontWeight: 700,
                    fill: convColor(ct, conv),
                  }}
                >
                  {conv}%
                </text>
              )}
              {i % showEvery === 0 && (
                <text
                  x={cx(i)}
                  y={H - 8}
                  textAnchor="middle"
                  style={{ fontSize: axisFs, fill: ct.axis }}
                >
                  {fmtLabel(d.bucket)}
                </text>
              )}
            </g>
          );
        })}
        <path
          d={line("new_orders")}
          fill="none"
          stroke={ct.newLine}
          strokeWidth="2"
        />
        <path
          d={line("repeat_orders")}
          fill="none"
          stroke={ct.repeatLine}
          strokeWidth="2"
        />
        {series.map((d, i) => (
          <g key={"p" + i}>
            <circle cx={cx(i)} cy={y(d.new_orders)} r="2.4" fill={ct.newLine} />
            <circle
              cx={cx(i)}
              cy={y(d.repeat_orders)}
              r="2.4"
              fill={ct.repeatLine}
            />
          </g>
        ))}
      </svg>
      {hd && (
        <div
          style={{
            position: "absolute",
            left: Math.min(Math.max(hover.x - 75, 0), W - (big ? 210 : 170)),
            top: Math.max(hover.y - (big ? 132 : 112), 0),
            width: big ? 200 : 162,
            pointerEvents: "none",
            zIndex: 5,
            background: ct.tipBg,
            color: "#fff",
            borderRadius: 10,
            padding: big ? "10px 12px" : "8px 10px",
            fontSize: big ? 13.5 : 11.5,
            boxShadow: "0 8px 24px rgba(0,0,0,0.45)",
            border: "1px solid rgba(148,163,184,0.18)",
          }}
        >
          <div style={{ fontWeight: 800, marginBottom: 5 }}>{hd.bucket}</div>
          {(() => {
            const conv = conversionPct(hd.approved, hd.total);
            if (conv == null) return null;
            const cc =
              conv >= 60 ? "#6ee7b7" : conv >= 30 ? "#fcd34d" : "#fca5a5";
            return (
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  gap: 8,
                  marginBottom: 5,
                  paddingBottom: 5,
                  borderBottom: "1px solid rgba(148,163,184,0.22)",
                }}
              >
                <span style={{ color: "#cbd5e1" }}>Conversion rate</span>
                <span style={{ fontWeight: 800, color: cc }}>{conv}%</span>
              </div>
            );
          })()}
          {[
            { k: "Total received", v: hd.total, c: "#fff" },
            { k: "Approved", v: hd.approved, c: "#a5b4fc" },
            {
              k: "Pending / rejected",
              v: hd.total - hd.approved,
              c: "#c7d2fe",
            },
            { k: "New customers", v: hd.new_orders, c: "#6ee7b7" },
            { k: "Repeat customers", v: hd.repeat_orders, c: "#fcd34d" },
          ].map((r) => (
            <div
              key={r.k}
              style={{
                display: "flex",
                justifyContent: "space-between",
                gap: 8,
              }}
            >
              <span style={{ color: "#cbd5e1" }}>{r.k}</span>
              <span style={{ fontWeight: 700, color: r.c }}>{num(r.v)}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

const Lg = ({ c, text, s }) => {
  const ct = chartTheme(useDashDark());
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 5,
        color: ct.legend,
      }}
    >
      <span
        style={{
          width: s ? 11 : 14,
          height: s ? 11 : 3,
          borderRadius: s ? 3 : 2,
          background: c,
        }}
      />{" "}
      {text}
    </span>
  );
};
const Empty = () => {
  const ct = chartTheme(useDashDark());
  return (
    <div
      style={{
        color: ct.labMuted,
        fontSize: 13,
        padding: 24,
        textAlign: "center",
      }}
    >
      No data in this period.
    </div>
  );
};
const pctOf = (a, b) => {
  const t = Number(b) || 0;
  return t > 0 ? Math.round((Number(a || 0) / t) * 100) : 0;
};

/* Channel-wise share, colour-coded — a thin stacked bar + a compact % legend.
   Lives inside the Total Orders KPI card. Mobile + desktop safe (it wraps). */
function ChannelDistribution({ channels = [], big = false }) {
  const ct = chartTheme(useDashDark());
  const colorOf = (name) => ct.CH.find((c) => c.k === name)?.c || ct.chOther;
  const rows = (channels || [])
    .map((c) => ({ name: c.channel, orders: Number(c.orders) || 0 }))
    .filter((c) => c.orders > 0)
    .sort((a, b) => b.orders - a.orders);
  const sum = rows.reduce((s, r) => s + r.orders, 0);
  if (sum <= 0) return null;
  return (
    <div style={{ marginTop: 6 }}>
      <div
        style={{
          fontSize: big ? 12 : 10.5,
          fontWeight: 700,
          letterSpacing: 0.3,
          textTransform: "uppercase",
          color: ct.labMuted,
          marginBottom: 6,
        }}
      >
        By channel
      </div>
      <div
        style={{
          display: "flex",
          height: big ? 10 : 8,
          borderRadius: 99,
          overflow: "hidden",
          background: ct.track,
        }}
      >
        {rows.map((r) => (
          <div
            key={r.name}
            title={`${r.name}: ${Math.round((r.orders / sum) * 100)}%`}
            style={{
              width: `${(r.orders / sum) * 100}%`,
              background: colorOf(r.name),
            }}
          />
        ))}
      </div>
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: "4px 12px",
          marginTop: 7,
          fontSize: big ? 12 : 11,
        }}
      >
        {rows.map((r) => (
          <span
            key={r.name}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 5,
              color: ct.kpiRow,
            }}
          >
            <span
              style={{
                width: 8,
                height: 8,
                borderRadius: 2,
                background: colorOf(r.name),
              }}
            />
            {r.name}{" "}
            <b style={{ color: ct.kpiValue, fontWeight: 700 }}>
              {Math.round((r.orders / sum) * 100)}%
            </b>
          </span>
        ))}
      </div>
    </div>
  );
}

const fmtTime = (iso) => {
  if (!iso) return "";
  const dt = new Date(iso);
  return isNaN(dt)
    ? ""
    : dt.toLocaleString("en-IN", {
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      });
};
const scoreColor = (s) =>
  s >= 70 ? "#10b981" : s >= 45 ? "#f59e0b" : "#ef4444";

/* AI daily chat summary — generated once/day at 8 PM (services/chat_summary_
   scheduler.py), shown only on the "Today" filter in place of the (irrelevant
   for a single day) trend charts. Digest-based: the narrative/score/
   recommendations come from a compact SQL digest, never raw transcripts. */
function ChatSummaryCard({ data, loading, big }) {
  const ct = chartTheme(useDashDark());
  const isMobile = useIsMobile();
  const boxStyle = {
    ...themedCard(ct),
    textAlign: "center",
    color: ct.labMuted,
    fontSize: 13,
    padding: 28,
  };

  if (loading) return <div style={boxStyle}>Loading chat summary…</div>;
  if (!data || !data.summary_date)
    return (
      <div style={boxStyle}>
        No AI chat summary yet — the first one generates today at 8 PM.
      </div>
    );
  if (data.status === "failed")
    return (
      <div style={boxStyle}>
        Chat summary generation failed for {data.summary_date}. It'll retry at
        the next scheduled run.
      </div>
    );

  const stats = data.stats || {};
  const sb = stats.started_by || { customer: 0, template: 0 };
  const sbTotal = (sb.customer || 0) + (sb.template || 0);
  const byChannel = stats.orders_placed_paid_by_channel || {};
  const paragraphs = (data.narrative || "").split(/\n{2,}/).filter(Boolean);
  const recs = data.recommendations || [];
  const notable = data.notable_sessions || [];

  const Chip = ({ label, value, c }) => (
    <div
      style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}
    >
      <span
        style={{
          fontSize: big ? 12 : 10.5,
          color: ct.labMuted,
          whiteSpace: "nowrap",
        }}
      >
        {label}
      </span>
      <span
        style={{
          fontSize: big ? 20 : 16,
          fontWeight: 800,
          color: c || ct.kpiValue,
        }}
      >
        {value}
      </span>
    </div>
  );

  return (
    <div
      style={{
        ...themedCard(ct),
        display: "flex",
        flexDirection: "column",
        gap: big ? 16 : 12,
      }}
    >
      <div
        style={{
          display: "flex",
          flexDirection: isMobile ? "column" : "row",
          alignItems: isMobile ? "stretch" : "flex-start",
          justifyContent: "space-between",
          gap: 12,
        }}
      >
        <div>
          <div style={{ ...themedLab(ct), fontSize: big ? 13 : 11 }}>
            Today's Chat Intelligence — AI Generated
          </div>
          <div
            style={{
              fontSize: big ? 12.5 : 11,
              color: ct.labMuted,
              marginTop: 3,
            }}
          >
            {data.summary_date} · generated {fmtTime(data.generated_at)}
          </div>
        </div>
        {data.score != null && (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 10,
              flexWrap: "wrap",
            }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                width: big ? 60 : 48,
                height: big ? 60 : 48,
                borderRadius: "50%",
                border: `3px solid ${scoreColor(data.score)}`,
                flexShrink: 0,
              }}
            >
              <span
                style={{
                  fontSize: big ? 20 : 16,
                  fontWeight: 800,
                  color: scoreColor(data.score),
                }}
              >
                {data.score}
              </span>
            </div>
            {data.score_reason && (
              <span
                style={{
                  fontSize: big ? 12.5 : 11,
                  color: ct.kpiRow,
                  flex: "1 1 160px",
                  minWidth: 0,
                }}
              >
                {data.score_reason}
              </span>
            )}
          </div>
        )}
      </div>

      <div
        style={{
          display: "flex",
          gap: isMobile ? "10px 16px" : big ? 28 : 18,
          flexWrap: "wrap",
        }}
      >
        <Chip label="Sessions" value={num(stats.total_sessions)} />
        <Chip
          label="Orders placed & paid"
          value={num(stats.orders_placed_paid)}
          c="#10b981"
        />
        <Chip
          label="Resolved (dispatched)"
          value={num(stats.resolved)}
          c="#10b981"
        />
        <Chip
          label="Needs attention"
          value={num(stats.needs_attention)}
          c={stats.needs_attention > 0 ? "#f59e0b" : ct.kpiValue}
        />
        <Chip
          label="COD requests (policy)"
          value={num(stats.cod_requests)}
          c={stats.cod_requests > 0 ? "#ef4444" : ct.kpiValue}
        />
        <Chip label="Escalated" value={num(stats.escalated)} c="#f59e0b" />
        <Chip
          label="AI failures"
          value={num(stats.ai_failures)}
          c={stats.ai_failures > 0 ? "#ef4444" : ct.kpiValue}
        />
        <Chip label="Awaiting reply" value={num(stats.awaiting_reply)} />
      </div>

      {sbTotal > 0 && (
        <div>
          <div
            style={{
              fontSize: big ? 12 : 10.5,
              fontWeight: 700,
              letterSpacing: 0.3,
              textTransform: "uppercase",
              color: ct.labMuted,
              marginBottom: 6,
            }}
          >
            How chats started
          </div>
          <div
            style={{
              display: "flex",
              height: big ? 10 : 8,
              borderRadius: 99,
              overflow: "hidden",
              background: ct.track,
            }}
          >
            <div
              style={{
                width: `${(sb.customer / sbTotal) * 100}%`,
                background: "#6366f1",
              }}
              title={`Customer-initiated: ${sb.customer}`}
            />
            <div
              style={{
                width: `${(sb.template / sbTotal) * 100}%`,
                background: "#8b5cf6",
              }}
              title={`Template/business-initiated: ${sb.template}`}
            />
          </div>
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              gap: "4px 12px",
              marginTop: 7,
              fontSize: big ? 12 : 11,
            }}
          >
            <span style={{ color: ct.kpiRow }}>
              Customer messaged first{" "}
              <b style={{ color: ct.kpiValue }}>{sb.customer}</b>
            </span>
            <span style={{ color: ct.kpiRow }}>
              WhatsApp template (business-initiated){" "}
              <b style={{ color: ct.kpiValue }}>{sb.template}</b>
            </span>
          </div>
        </div>
      )}

      {Object.keys(byChannel).length > 0 && (
        <div style={{ fontSize: big ? 12.5 : 11, color: ct.kpiRow }}>
          Paid orders by channel:{" "}
          {Object.entries(byChannel).map(([ch, n]) => (
            <span key={ch} style={{ marginRight: 12 }}>
              {ch} <b style={{ color: ct.kpiValue }}>{num(n)}</b>
            </span>
          ))}
        </div>
      )}

      {paragraphs.length > 0 && (
        <div
          style={{
            fontSize: big ? 14.5 : 13,
            lineHeight: 1.55,
            color: ct.kpiRow,
          }}
        >
          {paragraphs.map((p, i) => (
            <p key={i} style={{ margin: i === 0 ? "0 0 8px" : "8px 0 0" }}>
              {p}
            </p>
          ))}
        </div>
      )}

      {recs.length > 0 && (
        <div>
          <div
            style={{
              fontSize: big ? 12 : 10.5,
              fontWeight: 700,
              letterSpacing: 0.3,
              textTransform: "uppercase",
              color: ct.labMuted,
              marginBottom: 6,
            }}
          >
            Suggestions to improve conversion (no COD)
          </div>
          <ul
            style={{
              margin: 0,
              paddingLeft: big ? 20 : 18,
              fontSize: big ? 13.5 : 12,
              lineHeight: 1.6,
              color: ct.kpiRow,
            }}
          >
            {recs.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </div>
      )}

      {notable.length > 0 && (
        <div>
          <div
            style={{
              fontSize: big ? 12 : 10.5,
              fontWeight: 700,
              letterSpacing: 0.3,
              textTransform: "uppercase",
              color: ct.labMuted,
              marginBottom: 6,
            }}
          >
            Needs attention — pick up next morning
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
            {notable.map((n) => (
              <div
                key={n.session_id}
                style={{
                  display: "flex",
                  gap: 8,
                  fontSize: big ? 13 : 11.5,
                  flexWrap: "wrap",
                  alignItems: "baseline",
                }}
              >
                <button
                  type="button"
                  onClick={() =>
                    openChatPeek({ sessionId: n.session_id, phone: n.phone })
                  }
                  title="Read this chat"
                  style={{
                    background: "none",
                    border: "none",
                    padding: 0,
                    margin: 0,
                    cursor: "pointer",
                    fontFamily: "inherit",
                    fontSize: "inherit",
                    fontWeight: 800,
                    color: ct.hover,
                    textDecoration: "underline",
                    flexShrink: 0,
                  }}
                >
                  {n.phone || "Open chat"}
                </button>
                <span style={{ color: ct.kpiRow }}>{n.reason}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export default function SalesOverviewSection() {
  // Without `dashboard:history` only Today is available, so it is also the
  // landing period — an admin never sees (or requests) a historical range.
  const canUseHistory = useFeature("dashboard:history");
  const periods = useMemo(
    () => (canUseHistory ? PERIODS : PERIODS.filter((p) => p.id === "today")),
    [canUseHistory],
  );

  const [d, setD] = useState(null);
  const [period, setPeriod] = useState(canUseHistory ? "15d" : "today");
  const [loading, setLoading] = useState(true);
  const periodTouchedRef = useRef(false);

  // `/auth/me` resolves after the first render, so the permission can flip from
  // false to true underneath us: restore the 15-day default for super admins who
  // haven't picked a period yet, and force Today back if history is revoked.
  useEffect(() => {
    if (!canUseHistory) {
      setPeriod((p) => (p === "today" ? p : "today"));
    } else if (!periodTouchedRef.current) {
      setPeriod((p) => (p === "today" ? "15d" : p));
    }
  }, [canUseHistory]);

  const selectPeriod = (id) => {
    periodTouchedRef.current = true;
    setPeriod(id);
  };
  const [chatSummary, setChatSummary] = useState(null);
  const [chatSummaryLoading, setChatSummaryLoading] = useState(false);

  // The summary is only regenerated once/day at 8 PM server-side — fetch it
  // when the Today tab opens rather than on every order/chat event.
  useEffect(() => {
    if (period !== "today") return;
    let live = true;
    setChatSummaryLoading(true);
    fetchChatSummaryLatest()
      .then((r) => live && setChatSummary(r))
      .catch(() => {})
      .finally(() => live && setChatSummaryLoading(false));
    return () => {
      live = false;
    };
  }, [period]);

  // Event-driven (no polling): refreshes on order/chat events + tab focus.
  useEffect(() => {
    let live = true;
    const get = (showLoad) => {
      if (showLoad) setLoading(true);
      fetchSalesOverview(period)
        .then((r) => live && setD(r))
        .catch(() => {})
        .finally(() => live && setLoading(false));
    };
    get(true);
    // Debounce event-driven refreshes so chat/order bursts coalesce into ONE
    // (heavy) query instead of hammering the DB.
    let timer = null;
    const onChange = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => get(false), 3000);
    };
    const onFocus = () => document.visibilityState === "visible" && get(false);
    document.addEventListener("visibilitychange", onFocus);
    window.addEventListener("order:changed", onChange);
    window.addEventListener("chat:changed", onChange);
    return () => {
      live = false;
      if (timer) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onFocus);
      window.removeEventListener("order:changed", onChange);
      window.removeEventListener("chat:changed", onChange);
    };
  }, [period]);

  const big = useBig();
  const ct = chartTheme(useDashDark());
  const o = d?.orders || {},
    nc = d?.new_customers || {},
    rc = d?.repeat_customers || {},
    ld = d?.leads || {},
    ai = d?.ai || {},
    cu = d?.customers || {};

  return (
    <div>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: 14,
          flexWrap: "wrap",
          gap: 8,
        }}
      >
        <div style={{ minWidth: 0 }}>
          <h3
            style={{
              fontSize: big ? 24 : 17,
              fontWeight: 800,
              color: ct.heading,
              margin: 0,
            }}
          >
            Sales Overview
          </h3>
          {/* Every count, graph and revenue figure below skips orders at or
              below this value — say so, or the KPIs look like they disagree
              with the orders list. The floor lives in routes/dashboard.py
              (_MIN_ORDER_VALUE); this only echoes what the API applied. */}
          {d?.min_order_value > 0 && (
            <div
              style={{
                fontSize: big ? 12.5 : 11,
                color: ct.labMuted,
                marginTop: 3,
              }}
            >
              Orders above {inr(d.min_order_value)} only
            </div>
          )}
        </div>
        {/* One chronological dropdown rather than a row of pills — seven periods
            no longer fit on a phone without wrapping into two lines. Users
            without `dashboard:history` have exactly one period, so they get a
            static label instead of a one-option select. */}
        {periods.length > 1 ? (
          <select
            value={period}
            onChange={(e) => selectPeriod(e.target.value)}
            aria-label="Date range"
            style={{
              fontSize: big ? 14 : 12,
              fontWeight: 700,
              fontFamily: "inherit",
              padding: big ? "8px 12px" : "6px 10px",
              borderRadius: 8,
              cursor: "pointer",
              border: "1px solid " + ct.periodActiveBorder,
              background: ct.cardBg,
              color: ct.periodText,
              minWidth: big ? 150 : 128,
            }}
          >
            {periods.map((p) => (
              // Options render in the OS palette on some browsers — set the
              // colours explicitly so dark mode doesn't produce white-on-white.
              <option
                key={p.id}
                value={p.id}
                style={{ background: ct.cardBg, color: ct.periodText }}
              >
                {p.label}
              </option>
            ))}
          </select>
        ) : (
          <span
            style={{
              fontSize: big ? 14 : 12,
              fontWeight: 700,
              padding: big ? "8px 16px" : "6px 12px",
              borderRadius: 8,
              border: "1px solid " + ct.periodActiveBorder,
              background: ct.periodActiveBg,
              color: ct.periodActiveText,
            }}
          >
            {periods[0]?.label}
          </span>
        )}
      </div>

      {/* ── Top KPIs ── */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: `repeat(auto-fit,minmax(min(100%,${big ? 260 : 200}px),1fr))`,
          gap: big ? 16 : 12,
          marginBottom: 16,
        }}
      >
        <KpiCard
          big={big}
          title="AI Wallet"
          accent={ai.available && ai.balance_usd < 5 ? "#ef4444" : "#10b981"}
          rows={[
            {
              k: "Balance",
              v: ai.available
                ? `${inr(ai.balance_inr)} ($${Number(ai.balance_usd).toFixed(2)})`
                : "—",
              c: ai.available && ai.balance_usd < 5 ? "#ef4444" : "#10b981",
            },
            {
              k: "Spent (period)",
              v: `${inr(ai.spent_inr)} ($${Number(ai.spent_usd || 0).toFixed(2)})`,
              c: "#6366f1",
            },
          ]}
        />
        <KpiCard
          big={big}
          title="Total Orders"
          value={num(o.total)}
          rows={[
            {
              k: "Approved",
              v: `${num(o.approved)} · ${pctOf(o.approved, o.total)}%`,
              c: "#10b981",
            },
            {
              k: "Rejected",
              v: `${num(o.rejected)} · ${pctOf(o.rejected, o.total)}%`,
              c: "#ef4444",
            },
            {
              // Pending % = remainder, so Approved + Rejected + Pending is always 100%.
              k: "Pending",
              v: `${num(o.pending)} · ${
                Number(o.total) > 0
                  ? 100 -
                    pctOf(o.approved, o.total) -
                    pctOf(o.rejected, o.total)
                  : 0
              }%`,
              c: "#f59e0b",
            },
          ]}
        >
          <ChannelDistribution
            channels={d?.channels_kpi || d?.channels || []}
            big={big}
          />
        </KpiCard>
        <CustomersCard big={big} nc={nc} rc={rc} total={cu.total} />
        <DropoffCard
          big={big}
          dropoffs={d?.dropoffs || {}}
          period={period}
          periodLabel={PERIODS.find((p) => p.id === period)?.label || ""}
        />
        <KpiCard
          big={big}
          title="Leads (Chats)"
          value={num(ld.total)}
          rows={[
            { k: "No response", v: num(ld.no_response), c: "#ef4444" },
            { k: "New", v: num(ld.new), c: "#6366f1" },
            { k: "Repeat", v: num(ld.repeat), c: "#8b5cf6" },
          ]}
        >
          {/* Today's chats — never period-scoped, so the card always answers
              "how busy are we right now?" whatever filter is selected. */}
          <div
            style={{
              marginTop: "auto",
              paddingTop: big ? 12 : 10,
              borderTop: ct.cardBorder,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "baseline",
            }}
          >
            <span style={{ ...themedLab(ct), fontSize: big ? 13 : 11 }}>
              Chats Today
            </span>
            <span
              style={{
                fontSize: big ? 22 : 17,
                fontWeight: 800,
                color: ct.kpiValue,
              }}
            >
              {num(ld.today)}
            </span>
          </div>
        </KpiCard>
        <ItemsOrderedCard
          big={big}
          items={d?.items_ordered || []}
          periodLabel={PERIODS.find((p) => p.id === period)?.label || ""}
        />
        <ItemsOrderedCard
          big={big}
          labels={STATE_LABELS}
          items={(d?.orders_by_state || []).map((r) => ({
            name: r.state, qty: r.orders, qty_paid: r.paid,
          }))}
          periodLabel={PERIODS.find((p) => p.id === period)?.label || ""}
        />
      </div>

      {/* ── "Today": AI chat summary instead of trend charts (a single day has no trend) ── */}
      {period === "today" ? (
        <ChatSummaryCard
          data={chatSummary}
          loading={chatSummaryLoading}
          big={big}
        />
      ) : loading ? (
        <div
          style={{
            ...themedCard(ct),
            textAlign: "center",
            color: ct.labMuted,
            fontSize: 13,
            padding: 28,
          }}
        >
          Loading…
        </div>
      ) : (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit,minmax(min(100%,320px),1fr))",
            gap: 14,
          }}
        >
          <div
            className="dash-card"
            style={{ ...themedCard(ct), gridColumn: "1 / -1" }}
          >
            <div style={{ ...themedLab(ct), marginBottom: 12 }}>
              Sales by Channel — {d?.bucket === "day" ? "per day" : "per month"}{" "}
              — bar = received, solid = converted, % on bar = conversion rate
              (hover/tap for details)
            </div>
            <GroupedChannelChart
              series={d?.channel_series || []}
              bucket={d?.bucket}
              totals={d?.channels || []}
            />
          </div>
          <div
            className="dash-card"
            style={{ ...themedCard(ct), gridColumn: "1 / -1" }}
          >
            <div style={{ ...themedLab(ct), marginBottom: 8 }}>
              Total Orders {d?.bucket === "day" ? "per day" : "per month"} — bar
              = received, % on top = converted (approved ÷ received)
            </div>
            <OrdersChart series={d?.timeseries || []} bucket={d?.bucket} />
          </div>
        </div>
      )}
    </div>
  );
}
