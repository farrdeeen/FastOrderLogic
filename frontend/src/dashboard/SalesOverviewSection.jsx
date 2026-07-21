// src/dashboard/SalesOverviewSection.jsx
// Merged "Sales Overview": top KPIs + Sales-by-Channel bar chart + Total-Orders
// stacked bar chart (approved vs pending, with new/repeat trend lines), filtered
// by 15 days / 3 / 6 / 12 months. Pure inline-SVG, mobile-safe (no chart dep).

import { useEffect, useMemo, useRef, useState } from "react";
import { fetchSalesOverview, fetchChatSummaryLatest } from "./dashboardApi";
import { useDashDark, chartTheme } from "./theme";
import { useFeature } from "../auth/AccessContext";

// Channel order/colours now come from chartTheme().CH (theme-aware — the near-
// black "AI Assistant" swatch becomes legible in dark mode). See ./theme.js.
const PERIODS = [
  { id: "today", label: "Today" },
  { id: "15d", label: "15 Days" },
  { id: "3m", label: "3 Months" },
  { id: "6m", label: "6 Months" },
  { id: "12m", label: "12 Months" },
];
const inr = (n) =>
  "₹" + Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: 0 });
const num = (n) => Number(n || 0).toLocaleString("en-IN");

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
   growing taller or wider than its siblings. */
function ItemsOrderedCard({ items = [], periodLabel = "", big = false }) {
  const ct = chartTheme(useDashDark());
  const [open, setOpen] = useState(false);
  const list = items || [];
  const top = list.slice(0, 5);
  const units = list.reduce((s, r) => s + (Number(r.qty) || 0), 0);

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
          Items Ordered Online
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
            {num(units)} units
          </span>
        )}
      </div>
      {top.length === 0 ? (
        <span style={{ fontSize: big ? 14 : 12.5, color: ct.labMuted }}>
          No items ordered.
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
          View all {list.length} items →
        </button>
      )}
      {open && (
        <ItemsLightbox
          items={list}
          periodLabel={periodLabel}
          units={units}
          onClose={() => setOpen(false)}
          ct={ct}
          big={big}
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
  onClose,
  ct,
  big = false,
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
              Items Ordered Online
            </div>
            <div
              style={{
                fontSize: big ? 12.5 : 11.5,
                color: ct.labMuted,
                marginTop: 2,
              }}
            >
              {periodLabel ? `${periodLabel} · ` : ""}
              {num(items.length)} products · {num(units)} units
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
              No items ordered in this period.
            </div>
          ) : (
            items.map((r, i) => (
              <div
                key={`${r.name}-${i}`}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 12,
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
                <span
                  style={{
                    flex: 1,
                    minWidth: 0,
                    fontSize: big ? 15 : 13,
                    color: ct.kpiValue,
                    overflowWrap: "anywhere",
                  }}
                >
                  {r.name}
                </span>
                <span
                  style={{
                    flexShrink: 0,
                    fontSize: big ? 12 : 11,
                    color: ct.labMuted,
                    whiteSpace: "nowrap",
                  }}
                >
                  {num(r.orders)} {Number(r.orders) === 1 ? "order" : "orders"}
                </span>
                <span
                  style={{
                    flexShrink: 0,
                    minWidth: 46,
                    textAlign: "right",
                    fontSize: big ? 15 : 13,
                    fontWeight: 800,
                    color: ct.hover,
                    whiteSpace: "nowrap",
                  }}
                >
                  {num(r.qty)}
                </span>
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
  const max = Math.max(
    1,
    ...series.flatMap((s) => CHt.map((ch) => s.ch?.[ch.k]?.orders || 0)),
  );
  const axisMax = niceMax(max); // clean ticks + headroom (matches OrdersChart)
  const innerW = W - PL - PR,
    innerH = H - PT - PB;
  const colW = innerW / n;
  const groupW = Math.min(colW * 0.82, big ? 80 : 48);
  const bw = Math.max(2, groupW / CHt.length - 1);
  const x0 = (i) => PL + colW * i + (colW - groupW) / 2;
  const y = (v) => PT + innerH - (v / axisMax) * innerH;
  const fmt = (b) => fmtBucketLabel(b, bucket);
  const showEvery = Math.ceil(n / (big ? 12 : 6));
  const tmap = Object.fromEntries((totals || []).map((t) => [t.channel, t]));
  const periodRevenue = (totals || []).reduce((s, t) => s + (Number(t.revenue) || 0), 0);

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
  const hbRevenue = hb ? CHt.reduce((s, ch) => s + (hb.ch?.[ch.k]?.revenue || 0), 0) : 0;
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
        {CHt.map((ch) => (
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
              ({num(tmap[ch.k]?.orders || 0)} · {inr(tmap[ch.k]?.revenue || 0)})
            </span>
          </span>
        ))}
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
              const v = s.ch?.[ch.k]?.orders || 0;
              const h = (v / axisMax) * innerH;
              return (
                <rect
                  key={ch.k}
                  x={x0(i) + j * (bw + 1)}
                  y={PT + innerH - h}
                  width={bw}
                  height={h}
                  rx="1.5"
                  fill={ch.c}
                />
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
            left: Math.min(Math.max(hover.x - 70, 0), W - (big ? 210 : 165)),
            top: Math.max(hover.y - (big ? 132 : 112), 0),
            width: big ? 200 : 160,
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
          {CHt.map((ch) => (
            <div
              key={ch.k}
              style={{
                display: "flex",
                justifyContent: "space-between",
                gap: 8,
                opacity: hb.ch?.[ch.k]?.orders || 0 ? 1 : 0.5,
              }}
            >
              <span
                style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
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
              <span style={{ fontWeight: 700 }}>
                {num(hb.ch?.[ch.k]?.orders || 0)} ·{" "}
                {inr(hb.ch?.[ch.k]?.revenue || 0)}
              </span>
            </div>
          ))}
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
const slash = (a, b) => `${num(a)} / ${num(b)}`;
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
  return isNaN(dt) ? "" : dt.toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
};
const scoreColor = (s) => (s >= 70 ? "#10b981" : s >= 45 ? "#f59e0b" : "#ef4444");

/* AI daily chat summary — generated once/day at 8 PM (services/chat_summary_
   scheduler.py), shown only on the "Today" filter in place of the (irrelevant
   for a single day) trend charts. Digest-based: the narrative/score/
   recommendations come from a compact SQL digest, never raw transcripts. */
// Reuses the exact deep-link mechanism ChatNotificationListener.jsx uses for
// notification clicks: switch the SPA to the chat tab, then hand off the
// session id via both the pending-global (fresh mount) and the live event
// (already-mounted ChatPage) so it opens regardless of current app state.
function openChatSession(sessionId) {
  if (!sessionId) return;
  window.__folPendingChatSessionId = sessionId;
  window.dispatchEvent(new CustomEvent("app:navigate", { detail: { page: "chat" } }));
  window.dispatchEvent(
    new CustomEvent("chat:open-session-by-id", { detail: { session_id: sessionId } }),
  );
}

function ChatSummaryCard({ data, loading, big }) {
  const ct = chartTheme(useDashDark());
  const isMobile = useIsMobile();
  const boxStyle = { ...themedCard(ct), textAlign: "center", color: ct.labMuted, fontSize: 13, padding: 28 };

  if (loading) return <div style={boxStyle}>Loading chat summary…</div>;
  if (!data || !data.summary_date)
    return <div style={boxStyle}>No AI chat summary yet — the first one generates today at 8 PM.</div>;
  if (data.status === "failed")
    return (
      <div style={boxStyle}>
        Chat summary generation failed for {data.summary_date}. It'll retry at the next scheduled run.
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
    <div style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}>
      <span style={{ fontSize: big ? 12 : 10.5, color: ct.labMuted, whiteSpace: "nowrap" }}>{label}</span>
      <span style={{ fontSize: big ? 20 : 16, fontWeight: 800, color: c || ct.kpiValue }}>{value}</span>
    </div>
  );

  return (
    <div style={{ ...themedCard(ct), display: "flex", flexDirection: "column", gap: big ? 16 : 12 }}>
      <div style={{ display: "flex", flexDirection: isMobile ? "column" : "row", alignItems: isMobile ? "stretch" : "flex-start", justifyContent: "space-between", gap: 12 }}>
        <div>
          <div style={{ ...themedLab(ct), fontSize: big ? 13 : 11 }}>Today's Chat Intelligence — AI Generated</div>
          <div style={{ fontSize: big ? 12.5 : 11, color: ct.labMuted, marginTop: 3 }}>
            {data.summary_date} · generated {fmtTime(data.generated_at)}
          </div>
        </div>
        {data.score != null && (
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <div
              style={{
                display: "flex", alignItems: "center", justifyContent: "center",
                width: big ? 60 : 48, height: big ? 60 : 48, borderRadius: "50%",
                border: `3px solid ${scoreColor(data.score)}`, flexShrink: 0,
              }}
            >
              <span style={{ fontSize: big ? 20 : 16, fontWeight: 800, color: scoreColor(data.score) }}>
                {data.score}
              </span>
            </div>
            {data.score_reason && (
              <span style={{ fontSize: big ? 12.5 : 11, color: ct.kpiRow, flex: "1 1 160px", minWidth: 0 }}>
                {data.score_reason}
              </span>
            )}
          </div>
        )}
      </div>

      <div style={{ display: "flex", gap: isMobile ? "10px 16px" : big ? 28 : 18, flexWrap: "wrap" }}>
        <Chip label="Sessions" value={num(stats.total_sessions)} />
        <Chip label="Orders placed & paid" value={num(stats.orders_placed_paid)} c="#10b981" />
        <Chip label="Resolved (dispatched)" value={num(stats.resolved)} c="#10b981" />
        <Chip label="Needs attention" value={num(stats.needs_attention)} c={stats.needs_attention > 0 ? "#f59e0b" : ct.kpiValue} />
        <Chip label="COD requests (policy)" value={num(stats.cod_requests)} c={stats.cod_requests > 0 ? "#ef4444" : ct.kpiValue} />
        <Chip label="Escalated" value={num(stats.escalated)} c="#f59e0b" />
        <Chip label="AI failures" value={num(stats.ai_failures)} c={stats.ai_failures > 0 ? "#ef4444" : ct.kpiValue} />
        <Chip label="Awaiting reply" value={num(stats.awaiting_reply)} />
      </div>

      {sbTotal > 0 && (
        <div>
          <div style={{ fontSize: big ? 12 : 10.5, fontWeight: 700, letterSpacing: 0.3, textTransform: "uppercase", color: ct.labMuted, marginBottom: 6 }}>
            How chats started
          </div>
          <div style={{ display: "flex", height: big ? 10 : 8, borderRadius: 99, overflow: "hidden", background: ct.track }}>
            <div style={{ width: `${(sb.customer / sbTotal) * 100}%`, background: "#6366f1" }} title={`Customer-initiated: ${sb.customer}`} />
            <div style={{ width: `${(sb.template / sbTotal) * 100}%`, background: "#8b5cf6" }} title={`Template/business-initiated: ${sb.template}`} />
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "4px 12px", marginTop: 7, fontSize: big ? 12 : 11 }}>
            <span style={{ color: ct.kpiRow }}>
              Customer messaged first <b style={{ color: ct.kpiValue }}>{sb.customer}</b>
            </span>
            <span style={{ color: ct.kpiRow }}>
              WhatsApp template (business-initiated) <b style={{ color: ct.kpiValue }}>{sb.template}</b>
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
        <div style={{ fontSize: big ? 14.5 : 13, lineHeight: 1.55, color: ct.kpiRow }}>
          {paragraphs.map((p, i) => (
            <p key={i} style={{ margin: i === 0 ? "0 0 8px" : "8px 0 0" }}>{p}</p>
          ))}
        </div>
      )}

      {recs.length > 0 && (
        <div>
          <div style={{ fontSize: big ? 12 : 10.5, fontWeight: 700, letterSpacing: 0.3, textTransform: "uppercase", color: ct.labMuted, marginBottom: 6 }}>
            Suggestions to improve conversion (no COD)
          </div>
          <ul style={{ margin: 0, paddingLeft: big ? 20 : 18, fontSize: big ? 13.5 : 12, lineHeight: 1.6, color: ct.kpiRow }}>
            {recs.map((r, i) => <li key={i}>{r}</li>)}
          </ul>
        </div>
      )}

      {notable.length > 0 && (
        <div>
          <div style={{ fontSize: big ? 12 : 10.5, fontWeight: 700, letterSpacing: 0.3, textTransform: "uppercase", color: ct.labMuted, marginBottom: 6 }}>
            Needs attention — pick up next morning
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
            {notable.map((n) => (
              <div key={n.session_id} style={{ display: "flex", gap: 8, fontSize: big ? 13 : 11.5, flexWrap: "wrap", alignItems: "baseline" }}>
                <button
                  type="button"
                  onClick={() => openChatSession(n.session_id)}
                  title="Open this chat"
                  style={{
                    background: "none", border: "none", padding: 0, margin: 0,
                    cursor: "pointer", fontFamily: "inherit", fontSize: "inherit",
                    fontWeight: 800, color: ct.hover, textDecoration: "underline",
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
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {periods.map((p) => (
            <button
              key={p.id}
              onClick={() => selectPeriod(p.id)}
              style={{
                fontSize: big ? 14 : 12,
                fontWeight: 700,
                padding: big ? "8px 16px" : "6px 12px",
                borderRadius: 8,
                cursor: "pointer",
                border:
                  "1px solid " +
                  (period === p.id ? ct.periodActiveBorder : ct.periodBorder),
                background: period === p.id ? ct.periodActiveBg : ct.cardBg,
                color: period === p.id ? ct.periodActiveText : ct.periodText,
              }}
            >
              {p.label}
            </button>
          ))}
        </div>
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
        >
          <div
            style={{
              marginTop: big ? 6 : 4,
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
              {num(cu.total)}
            </span>
          </div>
        </KpiCard>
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
                  ? 100 - pctOf(o.approved, o.total) - pctOf(o.rejected, o.total)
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
        <KpiCard
          big={big}
          title="New Customers"
          value={slash(nc.placed, nc.approved)}
          accent="#6366f1"
          rows={[{ k: "placed / approved", v: "1 order ever", c: "#94a3b8" }]}
        />
        <KpiCard
          big={big}
          title="Repeat Customers"
          value={slash(rc.placed, rc.approved)}
          accent="#8b5cf6"
          rows={[{ k: "placed / approved", v: "2+ orders ever", c: "#94a3b8" }]}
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
        />
        <ItemsOrderedCard
          big={big}
          items={d?.items_ordered || []}
          periodLabel={PERIODS.find((p) => p.id === period)?.label || ""}
        />
      </div>

      {/* ── "Today": AI chat summary instead of trend charts (a single day has no trend) ── */}
      {period === "today" ? (
        <ChatSummaryCard data={chatSummary} loading={chatSummaryLoading} big={big} />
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
