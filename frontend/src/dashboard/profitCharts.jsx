// src/dashboard/profitCharts.jsx
//
// Small chart kit for the Profit & Ads tab. Plain SVG/HTML, no chart library.
// Colours: one fixed categorical order, validated for colour-blind separation in
// both modes (dataviz validate_palette: light on #fff, dark on the dashboard's
// dark surface). Each money role keeps its colour on every chart.
/* eslint-disable react-refresh/only-export-components -- chart kit: components plus their palette/format helpers */
import { useLayoutEffect, useRef, useState } from "react";
import { useDashDark } from "./theme";

const PAL = {
  light: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"],
  dark: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23"],
};
// Money roles → palette slot. Same role, same colour, every chart.
export const ROLE = { revenue: 0, cost: 1, freight: 2, ads: 3, unallocated: 4, profit: 5 };

export function useChartTheme() {
  const dark = useDashDark();
  return {
    dark,
    c: dark ? PAL.dark : PAL.light,
    grid: dark ? "rgba(148,163,184,0.16)" : "#e7e7e7",
    base: dark ? "rgba(148,163,184,0.40)" : "#c2c2c2",
    ink2: dark ? "#b3bed4" : "#666666",
  };
}

export const money = (v) => {
  const n = Number(v) || 0;
  const a = Math.abs(n);
  const s = n < 0 ? "−₹" : "₹";
  if (a >= 1e7) return `${s}${(a / 1e7).toFixed(2)}Cr`;
  if (a >= 1e5) return `${s}${(a / 1e5).toFixed(2)}L`;
  if (a >= 1e3) return `${s}${(a / 1e3).toFixed(1)}K`;
  return `${s}${Math.round(a)}`;
};

function useWidth() {
  const ref = useRef(null);
  const [w, setW] = useState(600);
  useLayoutEffect(() => {
    if (!ref.current) return undefined;
    const ro = new ResizeObserver(([e]) => setW(Math.max(260, e.contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

function niceTicks(lo, hi, n = 4) {
  const span = hi - lo || 1;
  const raw = span / n;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw);
  const ticks = [];
  const top = Math.ceil(hi / step - 1e-9) * step;
  for (let v = Math.floor(lo / step) * step; v <= top + step * 0.001; v += step) ticks.push(Math.round(v * 100) / 100);
  return ticks;
}

export function Legend({ items }) {
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: "6px 16px", margin: "2px 0 10px" }}>
      {items.map((it) => (
        <span key={it.label} style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12.5, color: "var(--dt-text3)" }}>
          <span style={{ width: 10, height: 10, borderRadius: 3, background: it.color, flex: "none" }} />
          {it.label}
        </span>
      ))}
    </div>
  );
}

export function ChartCard({ title, note, legend, children, style }) {
  return (
    <div style={{ background: "var(--dt-surface)", border: "1px solid var(--dt-border2)", borderRadius: 14, padding: "16px 18px", minWidth: 0, ...style }}>
      <div style={{ fontSize: 14, fontWeight: 800, color: "var(--dt-text)", letterSpacing: 0.1 }}>{title}</div>
      {note && <div style={{ fontSize: 12.5, color: "var(--dt-text4)", margin: "3px 0 8px" }}>{note}</div>}
      {legend && <Legend items={legend} />}
      {children}
    </div>
  );
}

// Vertical grouped bars over categories (e.g. days). Handles negatives.
export function ColumnChart({ cats, series, height = 230, labelEvery }) {
  const th = useChartTheme();
  const [ref, W] = useWidth();
  const PL = 56, PR = 8, PT = 10, PB = 26;
  const vals = series.flatMap((s) => s.values);
  const ticks = niceTicks(Math.min(0, ...vals), Math.max(1, ...vals));
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const ih = height - PT - PB;
  const y = (v) => PT + ih - ((v - lo) / (hi - lo)) * ih;
  const band = (W - PL - PR) / Math.max(1, cats.length);
  const gap = Math.max(2, band * 0.22);
  const bw = Math.max(2, (band - gap) / series.length - 2);
  const every = labelEvery || Math.ceil(cats.length / Math.max(4, Math.floor(W / 70)));
  return (
    <div ref={ref}>
      <svg width={W} height={height} role="img">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PL} x2={W - PR} y1={y(t)} y2={y(t)} stroke={t === 0 ? th.base : th.grid} />
            <text x={PL - 8} y={y(t) + 4} fontSize={11} textAnchor="end" fill={th.ink2} style={{ fontVariantNumeric: "tabular-nums" }}>{money(t)}</text>
          </g>
        ))}
        {cats.map((c, i) => (
          <g key={c.key}>
            {series.map((s, j) => {
              const v = s.values[i];
              const x = PL + i * band + gap / 2 + j * (bw + 2);
              const top = y(Math.max(0, v)), bot = y(Math.min(0, v));
              return (
                <rect key={s.label} x={x} y={top} width={bw} height={Math.max(v ? 1 : 0, bot - top)} rx={Math.min(3, bw / 2)} fill={th.c[s.slot]}>
                  <title>{`${c.full || c.label} · ${s.label}: ${money(v)}`}</title>
                </rect>
              );
            })}
            {i % every === 0 && (
              <text x={PL + i * band + band / 2} y={height - 8} fontSize={11} textAnchor="middle" fill={th.ink2}>{c.label}</text>
            )}
          </g>
        ))}
      </svg>
    </div>
  );
}

// Revenue → costs → profit, each step floating where the last one ended.
export function Waterfall({ steps, height = 250 }) {
  const th = useChartTheme();
  const [ref, W] = useWidth();
  const PL = 56, PR = 8, PT = 22, PB = 40;
  const bars = [];
  let run = 0;
  for (const s of steps) {
    if (s.total) {
      bars.push({ ...s, from: 0, to: s.value });
      run = s.value;
    } else {
      bars.push({ ...s, from: run, to: run - s.value });
      run -= s.value;
    }
  }
  const all = bars.flatMap((b) => [b.from, b.to]);
  const ticks = niceTicks(Math.min(0, ...all), Math.max(1, ...all));
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const ih = height - PT - PB;
  const y = (v) => PT + ih - ((v - lo) / (hi - lo)) * ih;
  const band = (W - PL - PR) / bars.length;
  const bw = Math.min(72, band * 0.62);
  return (
    <div ref={ref}>
      <svg width={W} height={height} role="img">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PL} x2={W - PR} y1={y(t)} y2={y(t)} stroke={t === 0 ? th.base : th.grid} />
            <text x={PL - 8} y={y(t) + 4} fontSize={11} textAnchor="end" fill={th.ink2}>{money(t)}</text>
          </g>
        ))}
        {bars.map((b, i) => {
          const x = PL + i * band + (band - bw) / 2;
          const top = y(Math.max(b.from, b.to)), bot = y(Math.min(b.from, b.to));
          const next = bars[i + 1];
          return (
            <g key={b.label}>
              <rect x={x} y={top} width={bw} height={Math.max(1, bot - top)} rx={3} fill={th.c[b.slot]}>
                <title>{`${b.label}: ${money(b.total ? b.value : -b.value)}`}</title>
              </rect>
              {next && <line x1={x + bw} x2={x + band} y1={y(b.to)} y2={y(b.to)} stroke={th.base} strokeDasharray="3 3" />}
              <text x={x + bw / 2} y={top - 6} fontSize={11.5} fontWeight={700} textAnchor="middle" fill="var(--dt-text)">
                {b.total ? money(b.value) : money(-b.value)}
              </text>
              <text x={x + bw / 2} y={height - 22} fontSize={11.5} textAnchor="middle" fill={th.ink2}>{b.label}</text>
              {b.sub && <text x={x + bw / 2} y={height - 8} fontSize={10.5} textAnchor="middle" fill={th.ink2}>{b.sub}</text>}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

// Horizontal bars in HTML. mode "group": one bar per series per row (handles
// negatives); mode "stack": series stacked to the row total.
export function BarRows({ rows, series, mode = "group", fmt = money, labelWidth = 200 }) {
  const th = useChartTheme();
  const totals = rows.map((r) => r.values.reduce((a, b) => a + Math.max(0, b), 0));
  const vals = mode === "stack" ? totals : rows.flatMap((r) => r.values);
  const lo = Math.min(0, ...vals), hi = Math.max(1, ...vals);
  const pos = (v) => ((v - lo) / (hi - lo)) * 100;
  return (
    <div style={{ display: "grid", gap: mode === "stack" ? 10 : 12 }}>
      {rows.map((r, i) => (
        <div key={r.label} style={{ display: "grid", gridTemplateColumns: `minmax(90px, ${labelWidth}px) 1fr`, gap: 12, alignItems: "center" }}>
          <div title={r.label} style={{ fontSize: 12.5, color: "var(--dt-text2)", fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {r.label}
            {r.sub && <div style={{ fontSize: 11, fontWeight: 500, color: "var(--dt-text4)" }}>{r.sub}</div>}
          </div>
          {mode === "stack" ? (
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <div style={{ display: "flex", gap: 2, height: 18, width: `${pos(totals[i])}%`, minWidth: 4 }}>
                {r.values.map((v, j) => v > 0 && (
                  <div key={j} title={`${r.label} · ${series[j].label}: ${fmt(v)}`}
                    style={{ flex: v, background: th.c[series[j].slot], borderRadius: 3 }} />
                ))}
              </div>
              <span style={{ fontSize: 12, fontWeight: 700, color: "var(--dt-text2)", whiteSpace: "nowrap" }}>{fmt(totals[i])}</span>
            </div>
          ) : (
            <div style={{ display: "grid", gap: 3, marginRight: 64 }}>
              {r.values.map((v, j) => (
                <div key={j} style={{ position: "relative", height: 14, display: "flex", alignItems: "center" }}>
                  {lo < 0 && <div style={{ position: "absolute", left: `${pos(0)}%`, top: -2, bottom: -2, width: 1, background: th.base }} />}
                  <div title={`${r.label} · ${series[j].label}: ${fmt(v)}`} style={{
                    position: "absolute", left: `${pos(Math.min(0, v))}%`, width: `${Math.max(0.4, pos(Math.max(0, v)) - pos(Math.min(0, v)))}%`,
                    height: 12, background: th.c[series[j].slot], borderRadius: 3,
                  }} />
                  <span style={{ position: "absolute", left: `calc(${pos(Math.max(0, v))}% + 6px)`, fontSize: 11.5, fontWeight: 600, color: "var(--dt-text3)", whiteSpace: "nowrap" }}>
                    {fmt(v)}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
