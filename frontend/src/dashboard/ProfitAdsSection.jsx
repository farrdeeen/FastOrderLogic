// src/dashboard/ProfitAdsSection.jsx
//
// Profit & Ads tab (super admin only; the API enforces it). Backend: routes/profit.py.
// Purchase prices are edited here; every other number is read from the shared DB.
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import {
  exportSqlXlsx,
  fetchProfitProducts,
  fetchProfitReport,
  savePurchasePrice,
  saveUnitCost,
} from "./dashboardApi";
import { saveBlob } from "../components/orders/helpers";
import { BarRows, ChartCard, ColumnChart, ROLE, Waterfall, useChartTheme } from "./profitCharts";

const VIEWS = [
  ["report", "Profit report"],
  ["ads", "Ads performance"],
  ["usecases", "Use cases"],
  ["prices", "Purchase prices"],
];

const errText = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return (typeof d === "string" ? d : d?.message) || err?.message || fallback;
};

const inr = (v) =>
  v === null || v === undefined || v === ""
    ? "—"
    : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2, minimumFractionDigits: 0 });
const rs = (v) => `₹${Math.round(Number(v) || 0).toLocaleString("en-IN")}`;
const pct = (num, den) => (den ? `${((num / den) * 100).toFixed(1)}%` : "—");
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

// Last 12 calendar months; the current one runs to today.
function monthOptions() {
  const now = new Date();
  return Array.from({ length: 12 }, (_, back) => {
    const first = new Date(now.getFullYear(), now.getMonth() - back, 1);
    const last = new Date(first.getFullYear(), first.getMonth() + 1, 0);
    const name = first.toLocaleString("en-IN", { month: "long", year: "numeric" });
    return { label: back === 0 ? `${name} (to date)` : name, start: iso(first), end: iso(back === 0 ? now : last) };
  });
}
const fmtDay = (s) => new Date(`${s}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

// CSV + Excel of whatever table is on screen. Excel goes through the existing
// /sql/export writer (super admins hold that grant), so no new export code.
function ExportButtons({ name, columns, rows }) {
  const csv = () => {
    const cell = (v) => {
      const s = v === null || v === undefined ? "" : String(v);
      return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const body = [columns, ...rows].map((r) => r.map(cell).join(",")).join("\n");
    saveBlob(new Blob([body], { type: "text/csv;charset=utf-8" }), `${name}.csv`);
  };
  const xlsx = async () => saveBlob(await exportSqlXlsx({ columns, rows, name }), `${name}.xlsx`);
  return (
    <span style={{ display: "inline-flex", gap: 6 }}>
      <button type="button" style={st.btn} onClick={csv}>CSV</button>
      <button type="button" style={st.btn} onClick={xlsx}>Excel</button>
    </span>
  );
}

const Flags = ({ flags }) =>
  (flags || []).map((f) => (
    <span key={f} style={st.flag}>{f === "no_unit_cost" ? "no cost" : "no freight"}</span>
  ));

export default function ProfitAdsSection({ isMobile }) {
  const months = useMemo(monthOptions, []);
  const [view, setView] = useState("report");
  const [month, setMonth] = useState(months[1].start);
  const [range, setRange] = useState({ start: months[1].start, end: months[1].end });
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setReport(await fetchProfitReport(range.start, range.end));
    } catch (err) {
      setError(errText(err, "Could not load the report."));
    } finally {
      setLoading(false);
    }
  }, [range]);

  useEffect(() => {
    if (view !== "prices") load();
  }, [load, view]);

  const pickMonth = (v) => {
    setMonth(v);
    const m = months.find((x) => x.start === v);
    if (m) setRange({ start: m.start, end: m.end });
  };

  const card = isMobile ? { ...st.card, padding: 12 } : st.card;

  return (
    <div>
      <div style={{ ...card, padding: isMobile ? 14 : "20px 22px" }}>
        <div style={st.hero}>
          <div style={{ minWidth: 0 }}>
            <div style={st.kicker}>Profit &amp; Ads</div>
            <div style={st.h1}>
              {view === "prices" ? "Purchase prices" : `${fmtDay(range.start)} – ${fmtDay(range.end)}`}
            </div>
            {view !== "prices" && (
              <div style={st.meta}>
                Approved orders only: paid, shipped (AWB), not rejected, not a replacement, over ₹100 ·
                mtm-store, website, affiliate and AI assistant
              </div>
            )}
          </div>
          {view !== "prices" && (
            <div style={st.rangeRow}>
              <label style={st.fieldLabel}>
                Month
                <select style={st.select} value={month} onChange={(e) => pickMonth(e.target.value)}>
                  {months.map((m) => <option key={m.start} value={m.start}>{m.label}</option>)}
                  <option value="custom">Custom range…</option>
                </select>
              </label>
              {month === "custom" && (
                <>
                  <label style={st.fieldLabel}>
                    From
                    <input type="date" style={st.select} value={range.start}
                      onChange={(e) => setRange((r) => ({ ...r, start: e.target.value }))} />
                  </label>
                  <label style={st.fieldLabel}>
                    To
                    <input type="date" style={st.select} value={range.end}
                      onChange={(e) => setRange((r) => ({ ...r, end: e.target.value }))} />
                  </label>
                </>
              )}
            </div>
          )}
        </div>
        <div style={st.tabs}>
          {VIEWS.map(([id, label]) => (
            <button key={id} type="button" onClick={() => setView(id)}
              style={{ ...st.tab, ...(view === id ? st.tabActive : {}) }}>{label}</button>
          ))}
          {loading && <span style={{ ...st.meta, alignSelf: "center", marginLeft: "auto" }}>Loading…</span>}
        </div>
        {error && <div style={st.err}>{error}</div>}
      </div>

      {view === "prices" && <PurchasePrices card={card} />}
      {view !== "prices" && report && (
        <div style={{ opacity: loading ? 0.55 : 1, transition: "opacity .2s" }}>
          {view === "report" && <ProfitReport card={card} r={report} onReload={load} isMobile={isMobile} />}
          {view === "ads" && <AdsPerformance card={card} r={report} isMobile={isMobile} />}
          {view === "usecases" && <UseCases card={card} r={report} />}
        </div>
      )}
    </div>
  );
}

// ── Purchase prices ──────────────────────────────────────────────────────────
function PurchasePrices({ card }) {
  const [rows, setRows] = useState(null);
  const [onlyMissing, setOnlyMissing] = useState(false);
  const [q, setQ] = useState("");
  const [edits, setEdits] = useState({});
  const [busy, setBusy] = useState(null);
  const [msg, setMsg] = useState("");

  const load = useCallback(async () => {
    try {
      setRows(await fetchProfitProducts());
    } catch (err) {
      setMsg(errText(err, "Could not load products."));
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  const save = async (p) => {
    const raw = edits[p.product_id];
    const value = raw === "" ? null : Number(raw);
    if (value !== null && (Number.isNaN(value) || value < 0)) {
      setMsg("Enter a number ≥ 0, or leave blank to clear.");
      return;
    }
    setBusy(p.product_id);
    setMsg("");
    try {
      const res = await savePurchasePrice(p.product_id, value);
      setEdits((x) => {
        const next = { ...x };
        delete next[p.product_id];
        return next;
      });
      setMsg(`Saved ${p.name}. ${res.frozen_lines} order line(s) got this cost.`);
      await load();
    } catch (err) {
      setMsg(errText(err, "Could not save."));
    } finally {
      setBusy(null);
    }
  };

  const shown = (rows || []).filter(
    (p) =>
      (!onlyMissing || p.purchase_price === null) &&
      (!q || (p.name || "").toLowerCase().includes(q.toLowerCase())),
  );
  const missing = (rows || []).filter((p) => p.purchase_price === null).length;

  return (
    <div style={card}>
      <div style={st.head}>
        <span style={st.title}>Purchase prices</span>
        <span style={st.meta}>
          Saving a price also stamps it onto order lines with no cost yet. Existing line costs never change.
        </span>
      </div>
      <div style={st.rangeRow}>
        <input style={{ ...st.input, minWidth: 220 }} placeholder="Search product" value={q}
          onChange={(e) => setQ(e.target.value)} />
        <label style={st.meta}>
          <input type="checkbox" checked={onlyMissing} onChange={(e) => setOnlyMissing(e.target.checked)} />{" "}
          Only missing purchase price ({missing})
        </label>
      </div>
      {msg && <div style={st.ok}>{msg}</div>}
      <div style={st.scroll}>
        <table style={st.table}>
          <thead>
            <tr>
              <th style={st.th}>Product</th>
              <th style={st.thR}>Selling price</th>
              <th style={st.thR}>Purchase price</th>
              <th style={st.th}>Last updated</th>
              <th style={st.th} />
            </tr>
          </thead>
          <tbody>
            {shown.map((p) => {
              const dirty = edits[p.product_id] !== undefined;
              return (
                <tr key={p.product_id}>
                  <td style={st.td}>{p.name}</td>
                  <td style={st.tdR}>
                    {p.price_min === null ? "—" : p.price_min === p.price_max ? inr(p.price_min)
                      : `${inr(p.price_min)} – ${inr(p.price_max)}`}
                  </td>
                  <td style={st.tdR}>
                    <input style={{ ...st.input, width: 110, textAlign: "right" }} inputMode="decimal"
                      value={dirty ? edits[p.product_id] : p.purchase_price ?? ""}
                      placeholder="not set"
                      onChange={(e) => setEdits((x) => ({ ...x, [p.product_id]: e.target.value }))}
                      onKeyDown={(e) => e.key === "Enter" && dirty && save(p)} />
                  </td>
                  <td style={st.td}>{p.purchase_updated_at || "—"}</td>
                  <td style={st.td}>
                    {dirty && (
                      <button type="button" style={{ ...st.btn, ...st.btnPrimary }} disabled={busy === p.product_id}
                        onClick={() => save(p)}>{busy === p.product_id ? "Saving…" : "Save"}</button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ── Profit report ────────────────────────────────────────────────────────────
function ProfitReport({ card, r, onReload, isMobile }) {
  const [level, setLevel] = useState("items");
  const [costEdit, setCostEdit] = useState({});
  const [msg, setMsg] = useState("");
  const t = r.totals;
  const a = r.ad_spend;
  const gap = t.orders_total_amount - t.revenue;
  const profitAfter = t.profit - a.unallocated;
  const th = useChartTheme();

  const daily = useMemo(() => {
    const by = {};
    for (const o of r.orders) {
      const d = o.date.slice(0, 10);
      by[d] = by[d] || { revenue: 0, profit: 0 };
      by[d].revenue += o.revenue;
      by[d].profit += o.profit;
    }
    const out = [];
    for (let d = new Date(`${r.range.start}T00:00:00`); iso(d) <= r.range.end; d.setDate(d.getDate() + 1)) {
      out.push({ day: iso(d), ...(by[iso(d)] || { revenue: 0, profit: 0 }) });
    }
    return out;
  }, [r]);

  const products = useMemo(() => {
    const by = {};
    for (const l of r.lines) {
      const p = (by[l.product_id] = by[l.product_id] || { name: l.product || `#${l.product_id}`, revenue: 0, profit: 0, qty: 0, noCost: false });
      p.revenue += l.revenue;
      p.profit += l.profit;
      p.qty += l.qty;
      if (l.flags.includes("no_unit_cost")) p.noCost = true;
    }
    return Object.values(by).sort((x, y) => y.revenue - x.revenue).slice(0, 10);
  }, [r]);

  const saveCost = async (line) => {
    const raw = costEdit[line.item_id];
    const value = raw === "" ? null : Number(raw);
    if (value !== null && (Number.isNaN(value) || value < 0)) return setMsg("Enter a number ≥ 0.");
    try {
      await saveUnitCost(line.item_id, value);
      setCostEdit((x) => {
        const next = { ...x };
        delete next[line.item_id];
        return next;
      });
      setMsg(`Unit cost saved for order ${line.order_id}.`);
      onReload();
    } catch (err) {
      setMsg(errText(err, "Could not save."));
    }
  };

  const itemCols = ["Order", "Date", "Channel", "Use case", "Product", "Qty", "Revenue", "Unit cost",
    "Line cost", "Freight share", "Ad cost", "Profit", "Margin %", "Flags"];
  const itemRows = r.lines.map((l) => [l.order_id, l.date, l.channel, l.use_case, l.product, l.qty, l.revenue,
    l.unit_cost, l.line_cost, l.freight_share, l.ad_cost, l.profit, pct(l.profit, l.revenue), l.flags.join(" ")]);
  const orderCols = ["Order", "Date", "Channel", "Use case", "Qty", "Revenue", "Line cost", "Freight",
    "Ad cost", "Profit", "Margin %", "Platform", "Campaign", "Ad set", "Ad", "Flags"];
  const orderRows = r.orders.map((o) => [o.order_id, o.date, o.channel, o.use_case, o.qty, o.revenue, o.line_cost,
    o.freight_share, o.ad_cost, o.profit, pct(o.profit, o.revenue), o.ad_platform, o.ad_campaign_id,
    o.ad_adset_id, o.ad_id, o.flags.join(" ")]);

  return (
    <>
      <div style={st.statGrid}>
        <Stat label="Revenue" value={rs(t.revenue)} sub={`${t.orders} orders · ${t.qty} units`} />
        <Stat label="Purchase cost" value={rs(t.line_cost)} sub={`${t.lines_missing_unit_cost} of ${t.lines} lines have no cost`} warn={t.lines_missing_unit_cost} />
        <Stat label="Courier freight" value={rs(t.freight)} sub={`${t.orders_missing_freight} of ${t.orders} orders not billed yet`} warn={t.orders_missing_freight} />
        <Stat label="Ad spend" value={rs(a.total)} sub={`₹${inr(a.allocated)} on paid orders · ₹${inr(a.unallocated)} unallocated`} />
        <Stat label="Profit after ads" value={rs(profitAfter)} sub={`${pct(profitAfter, t.revenue)} margin`} tone={profitAfter < 0 ? "bad" : "good"} hero />
      </div>

      {(t.lines_missing_unit_cost > 0 || t.orders_missing_freight > 0) && (
        <div style={st.warn}>
          <b>Profit is overstated until costs are complete.</b> {t.lines_missing_unit_cost} line(s) have no unit cost and{" "}
          {t.orders_missing_freight} order(s) have no courier freight yet; those are left out, not counted as zero.
          They are flagged in the table below.
        </div>
      )}
      {Math.abs(gap) > 0.01 && (
        <div style={st.note}>
          Line revenue is ₹{inr(gap)} {gap > 0 ? "below" : "above"} the order totals (₹{inr(t.orders_total_amount)}): some orders
          carry a delivery charge that isn&apos;t in their line prices.
        </div>
      )}

      <div style={{ ...st.chartGrid, gridTemplateColumns: isMobile ? "1fr" : "minmax(0, 1fr) minmax(0, 1fr)" }}>
        <ChartCard title="Where the revenue went"
          note="Each bar takes its share out of revenue; the last bar is what is left."
          legend={[
            { label: "Revenue", color: th.c[ROLE.revenue] }, { label: "Purchase cost", color: th.c[ROLE.cost] },
            { label: "Freight", color: th.c[ROLE.freight] }, { label: "Ads on paid orders", color: th.c[ROLE.ads] },
            { label: "Unallocated ads", color: th.c[ROLE.unallocated] }, { label: "Profit after ads", color: th.c[ROLE.profit] },
          ]}>
          <Waterfall steps={[
            { label: "Revenue", value: t.revenue, total: true, slot: ROLE.revenue },
            { label: "Cost", value: t.line_cost, slot: ROLE.cost, sub: pct(t.line_cost, t.revenue) },
            { label: "Freight", value: t.freight, slot: ROLE.freight, sub: pct(t.freight, t.revenue) },
            { label: "Ads", value: t.ad_cost, slot: ROLE.ads, sub: pct(t.ad_cost, t.revenue) },
            { label: "Unalloc.", value: a.unallocated, slot: ROLE.unallocated, sub: pct(a.unallocated, t.revenue) },
            { label: "Profit", value: profitAfter, total: true, slot: ROLE.profit, sub: pct(profitAfter, t.revenue) },
          ]} />
        </ChartCard>
        <ChartCard title="Revenue and profit by day"
          note="Profit after the ad cost charged to each order. Unallocated spend is not split by day."
          legend={[{ label: "Revenue", color: th.c[ROLE.revenue] }, { label: "Profit after ads", color: th.c[ROLE.profit] }]}>
          <ColumnChart cats={daily.map((d) => ({ key: d.day, label: d.day.slice(8), full: fmtDay(d.day) }))}
            series={[
              { label: "Revenue", slot: ROLE.revenue, values: daily.map((d) => d.revenue) },
              { label: "Profit after ads", slot: ROLE.profit, values: daily.map((d) => d.profit) },
            ]} />
        </ChartCard>
      </div>

      <ChartCard style={{ marginBottom: 16 }} title="Top 10 products by revenue"
        note="Products marked “no cost” have lines without a purchase price, so their profit is overstated."
        legend={[{ label: "Revenue", color: th.c[ROLE.revenue] }, { label: "Profit after ads", color: th.c[ROLE.profit] }]}>
        <BarRows labelWidth={isMobile ? 120 : 260}
          series={[{ label: "Revenue", slot: ROLE.revenue }, { label: "Profit after ads", slot: ROLE.profit }]}
          rows={products.map((p) => ({
            label: p.name, sub: `${p.qty} units${p.noCost ? " · no cost" : ""}`, values: [p.revenue, p.profit],
          }))} />
      </ChartCard>

      <div style={card}>
        <div style={st.head}>
          <span style={st.chips}>
            <button type="button" onClick={() => setLevel("items")} style={{ ...st.chip, ...(level === "items" ? st.chipActive : {}) }}>Per item</button>
            <button type="button" onClick={() => setLevel("orders")} style={{ ...st.chip, ...(level === "orders" ? st.chipActive : {}) }}>Per order</button>
          </span>
          <ExportButtons name={`profit-${level}-${r.range.start}_${r.range.end}`}
            columns={level === "items" ? itemCols : orderCols} rows={level === "items" ? itemRows : orderRows} />
        </div>
        {msg && <div style={st.ok}>{msg}</div>}
        <div style={st.scroll}>
          {level === "items" ? (
            <table style={st.table}>
              <thead><tr>{itemCols.map((c, i) => <th key={c} style={i >= 5 && i <= 12 ? st.thR : st.th}>{c}</th>)}</tr></thead>
              <tbody>
                {r.lines.map((l) => {
                  const dirty = costEdit[l.item_id] !== undefined;
                  return (
                    <tr key={l.item_id} style={l.flags.length ? st.rowFlag : undefined}>
                      <td style={st.td}>{l.order_id}</td>
                      <td style={st.tdNo}>{l.date?.slice(0, 10)}</td>
                      <td style={st.td}>{l.channel}</td>
                      <td style={st.tdWrap}>{l.use_case || ""}</td>
                      <td style={st.tdWrap}>{l.product}</td>
                      <td style={st.tdR}>{l.qty}</td>
                      <td style={st.tdR}>{inr(l.revenue)}</td>
                      <td style={st.tdR}>
                        <input style={{ ...st.input, width: 84, textAlign: "right" }} inputMode="decimal"
                          value={dirty ? costEdit[l.item_id] : l.unit_cost ?? ""} placeholder="—"
                          onChange={(e) => setCostEdit((x) => ({ ...x, [l.item_id]: e.target.value }))}
                          onKeyDown={(e) => e.key === "Enter" && dirty && saveCost(l)}
                          onBlur={() => dirty && saveCost(l)} />
                      </td>
                      <td style={st.tdR}>{inr(l.line_cost)}</td>
                      <td style={st.tdR}>{inr(l.freight_share)}</td>
                      <td style={st.tdR}>{inr(l.ad_cost)}</td>
                      <td style={st.tdR}>{inr(l.profit)}</td>
                      <td style={st.tdR}>{pct(l.profit, l.revenue)}</td>
                      <td style={st.td}><Flags flags={l.flags} /></td>
                    </tr>
                  );
                })}
                <tr style={st.totalRow}>
                  <td style={st.td} colSpan={5}>Total</td>
                  <td style={st.tdR}>{t.qty}</td>
                  <td style={st.tdR}>{inr(t.revenue)}</td>
                  <td style={st.tdR} />
                  <td style={st.tdR}>{inr(t.line_cost)}</td>
                  <td style={st.tdR}>{inr(t.freight)}</td>
                  <td style={st.tdR}>{inr(t.ad_cost)}</td>
                  <td style={st.tdR}>{inr(t.profit)}</td>
                  <td style={st.tdR}>{pct(t.profit, t.revenue)}</td>
                  <td style={st.td} />
                </tr>
                <UnallocatedRow a={a} span={10} />
              </tbody>
            </table>
          ) : (
            <table style={st.table}>
              <thead><tr>{orderCols.map((c, i) => <th key={c} style={i >= 4 && i <= 10 ? st.thR : st.th}>{c}</th>)}</tr></thead>
              <tbody>
                {r.orders.map((o) => (
                  <tr key={o.order_id} style={o.flags.length ? st.rowFlag : undefined}>
                    <td style={st.td}>{o.order_id}</td>
                    <td style={st.tdNo}>{o.date?.slice(0, 10)}</td>
                    <td style={st.td}>{o.channel}</td>
                    <td style={st.tdWrap}>{o.use_case || ""}</td>
                    <td style={st.tdR}>{o.qty}</td>
                    <td style={st.tdR}>{inr(o.revenue)}</td>
                    <td style={st.tdR}>{inr(o.line_cost)}</td>
                    <td style={st.tdR}>{inr(o.freight_share)}</td>
                    <td style={st.tdR}>{inr(o.ad_cost)}</td>
                    <td style={st.tdR}>{inr(o.profit)}</td>
                    <td style={st.tdR}>{pct(o.profit, o.revenue)}</td>
                    <td style={st.td}>{o.ad_platform || ""}</td>
                    <td style={st.td}>{o.ad_campaign_id || ""}</td>
                    <td style={st.td}>{o.ad_adset_id || ""}</td>
                    <td style={st.td}>{o.ad_id || ""}</td>
                    <td style={st.td}><Flags flags={o.flags} /></td>
                  </tr>
                ))}
                <tr style={st.totalRow}>
                  <td style={st.td} colSpan={4}>Total</td>
                  <td style={st.tdR}>{t.qty}</td>
                  <td style={st.tdR}>{inr(t.revenue)}</td>
                  <td style={st.tdR}>{inr(t.line_cost)}</td>
                  <td style={st.tdR}>{inr(t.freight)}</td>
                  <td style={st.tdR}>{inr(t.ad_cost)}</td>
                  <td style={st.tdR}>{inr(t.profit)}</td>
                  <td style={st.tdR}>{pct(t.profit, t.revenue)}</td>
                  <td style={st.td} colSpan={5} />
                </tr>
                <UnallocatedRow a={a} span={8} />
              </tbody>
            </table>
          )}
        </div>
      </div>
    </>
  );
}

function UnallocatedRow({ a, span }) {
  if (!a.unallocated) return null;
  const detail = a.unallocated_rows
    .map((u) => `${u.platform} · ${u.product_id ? u.product || `#${u.product_id}` : "not tied to a product"}: ₹${inr(u.spend)}`)
    .join("; ");
  return (
    <tr style={st.totalRow}>
      <td style={st.td} colSpan={span} title={detail}>Unallocated ad spend <span style={st.meta}>(hover for breakdown)</span></td>
      <td style={st.tdR}>{inr(a.unallocated)}</td>
      <td style={st.tdR}>−{inr(a.unallocated)}</td>
      <td style={st.td} colSpan={20} />
    </tr>
  );
}

const Stat = ({ label, value, sub, warn, tone, hero }) => (
  <div style={{ ...st.stat, ...(hero ? st.statHero : {}) }}>
    <div style={st.statLabel}>{label}</div>
    <div style={{ ...st.statValue, ...(tone === "bad" ? { color: "var(--dt-redText)" } : tone === "good" ? { color: "var(--dt-successFg)" } : {}) }}>{value}</div>
    <div style={{ ...st.meta, ...(warn ? { color: "var(--dt-warnFg)" } : {}) }}>{sub}</div>
  </div>
);

// ── Ads performance ──────────────────────────────────────────────────────────
const ADS_COLS = ["Spend", "Impr.", "Clicks", "Paid orders", "Revenue", "Profit before ads", "Ad cost", "Profit after ads", "ROAS"];
const adsCells = (x) => [x.spend, x.impressions, x.clicks, x.orders, x.revenue, x.profit_before_ads, x.ad_cost, x.profit_after_ads, x.roas];

// Fixed order = fixed colour per outcome (palette slots 0..5).
const OUTCOMES = ["Paid & shipped", "Cancelled (no COD / not paid)", "Rejected", "Payment pending", "Paid, not shipped", "Replacement / under 100"];

function AdsPerformance({ card, r, isMobile }) {
  const [open, setOpen] = useState({});
  const th = useChartTheme();
  const np = r.not_paid || { by_reason: [] };
  const platforms = [...new Set([...r.ads.map((p) => p.platform), ...np.by_reason.map((g) => g.platform)])].filter(Boolean);
  const outcomeRows = platforms.map((pl) => {
    const paid = r.ads.find((p) => p.platform === pl)?.orders || 0;
    return {
      label: pl[0].toUpperCase() + pl.slice(1),
      values: OUTCOMES.map((o, i) => (i === 0 ? paid : np.by_reason.filter((g) => g.platform === pl && g.reason === o).reduce((x, g) => x + g.orders, 0))),
    };
  });
  const usedOutcomes = OUTCOMES.map((o, i) => ({ label: o, slot: i })).filter((_, i) => outcomeRows.some((row) => row.values[i] > 0));
  const allAdOrders = outcomeRows.reduce((x, row) => x + row.values.reduce((a2, b) => a2 + b, 0), 0);
  const paidAdOrders = outcomeRows.reduce((x, row) => x + row.values[0], 0);
  const spend = r.ad_spend.total || 0;
  const adRevenue = r.ads.reduce((x, p) => x + (p.revenue || 0), 0);
  const flat = [];
  r.ads.forEach((p) => {
    flat.push([p.platform, "", "", ...adsCells(p)]);
    p.campaigns.forEach((c) => {
      flat.push([p.platform, c.campaign_name || c.campaign_id, "", ...adsCells(c)]);
      c.ads.forEach((ad) => flat.push([p.platform, c.campaign_name || c.campaign_id, ad.ad_id, ...adsCells(ad)]));
    });
  });
  const num = (x) => adsCells(x).map((v, i) => (
    <td key={i} style={st.tdR}>{i === 8 ? (v === null ? "—" : `${v}×`) : i >= 1 && i <= 3 ? (v ?? 0) : inr(v)}</td>
  ));

  return (
    <>
      <div style={st.statGrid}>
        <Stat label="Ad spend" value={rs(spend)} sub={`₹${inr(r.ad_spend.unallocated)} landed on no paid order`} warn={r.ad_spend.unallocated} />
        <Stat label="Revenue from ad orders" value={rs(adRevenue)} sub={`${paidAdOrders} paid orders`} />
        <Stat label="Return on ad spend" value={spend ? `${(adRevenue / spend).toFixed(1)}×` : "—"} sub="ad-order revenue ÷ spend" />
        <Stat label="Ad orders that paid" value={pct(paidAdOrders, allAdOrders)} sub={`${paidAdOrders} of ${allAdOrders} orders from an ad click`}
          tone={allAdOrders && paidAdOrders / allAdOrders < 0.5 ? "bad" : undefined} hero />
        <Stat label="Spend per paid order" value={paidAdOrders ? rs(spend / paidAdOrders) : "—"} sub={`₹${allAdOrders ? inr(Math.round(spend / allAdOrders)) : "—"} per ad order of any kind`} />
      </div>

      <div style={{ ...st.chartGrid, gridTemplateColumns: isMobile ? "1fr" : "minmax(0, 1fr) minmax(0, 1fr)" }}>
        <ChartCard title="What ad clicks turned into"
          note="Orders from an ad click, by outcome. Only “Paid & shipped” counts toward profit; the spend behind the rest is carried by those."
          legend={usedOutcomes.map((o) => ({ label: o.label, color: th.c[o.slot] }))}>
          {outcomeRows.length ? (
            <BarRows mode="stack" labelWidth={90} fmt={(v) => `${v} orders`}
              series={OUTCOMES.map((o, i) => ({ label: o, slot: i }))} rows={outcomeRows} />
          ) : <div style={st.empty}>No ad-attributed orders in this range.</div>}
        </ChartCard>
        <ChartCard title="Spend vs revenue by platform"
          note="Revenue from paid orders attributed to the platform. Profit takes off product cost, freight and the platform's whole spend."
          legend={[{ label: "Ad spend", color: th.c[ROLE.ads] }, { label: "Revenue", color: th.c[ROLE.revenue] }, { label: "Profit after its spend", color: th.c[ROLE.profit] }]}>
          {r.ads.length ? (
            <BarRows labelWidth={90}
              series={[{ label: "Ad spend", slot: ROLE.ads }, { label: "Revenue", slot: ROLE.revenue }, { label: "Profit after its spend", slot: ROLE.profit }]}
              rows={r.ads.map((p) => ({ label: p.platform[0].toUpperCase() + p.platform.slice(1), sub: p.roas ? `ROAS ${p.roas}×` : undefined,
                values: [p.spend || 0, p.revenue || 0, (p.profit_before_ads || 0) - (p.spend || 0)] }))} />
          ) : <div style={st.empty}>No ad spend in this range.</div>}
        </ChartCard>
      </div>

      <div style={card}>
        <div style={st.head}>
          <span style={st.title}>Platform → campaign → ad</span>
          <ExportButtons name={`ads-${r.range.start}_${r.range.end}`} columns={["Platform", "Campaign", "Ad", ...ADS_COLS]} rows={flat} />
        </div>
        <div style={st.meta}>
          Ad cost = what the profit report charged these orders (per-product allocation). ROAS = revenue ÷ spend.
          Spend minus ad cost is money this campaign spent that landed on other orders or stayed unallocated.
        </div>
        {!r.ads.length && <div style={st.empty}>No ad spend or attributed orders in this range.</div>}
        <div style={st.scroll}>
          <table style={st.table}>
            <thead><tr><th style={st.th}>Platform / campaign / ad</th>{ADS_COLS.map((c) => <th key={c} style={st.thR}>{c}</th>)}</tr></thead>
            <tbody>
              {r.ads.map((p) => (
                <Fragment key={p.platform}>
                  <tr style={st.totalRow}><td style={st.td}>{p.platform}</td>{num(p)}</tr>
                  {p.campaigns.map((c) => {
                    const k = `${p.platform}|${c.campaign_id}`;
                    return (
                      <Fragment key={k}>
                        <tr style={{ cursor: "pointer" }} onClick={() => setOpen((o) => ({ ...o, [k]: !o[k] }))}>
                          <td style={{ ...st.td, paddingLeft: 20 }}>
                            {open[k] ? "▾" : "▸"} {c.campaign_name || c.campaign_id || "(no campaign id)"}
                            <span style={st.meta}> · {c.ads.length} ad(s)</span>
                          </td>
                          {num(c)}
                        </tr>
                        {open[k] && c.ads.map((ad) => (
                          <tr key={ad.ad_id}><td style={{ ...st.td, paddingLeft: 40 }}>{ad.ad_id || "(no ad id)"}</td>{num(ad)}</tr>
                        ))}
                      </Fragment>
                    );
                  })}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div style={card}>
        <div style={st.head}>
          <span style={st.title}>Per product: spend vs paid units</span>
          <ExportButtons name={`ads-by-product-${r.range.start}_${r.range.end}`}
            columns={["Platform", "Product", "Spend", "Paid units", "Spend per unit"]}
            rows={r.by_product.map((b) => [b.platform, b.product, b.spend, b.paid_units, b.cost_per_unit])} />
        </div>
        <div style={st.scroll}>
          <table style={st.table}>
            <thead><tr><th style={st.th}>Platform</th><th style={st.th}>Product</th><th style={st.thR}>Spend</th><th style={st.thR}>Paid units</th><th style={st.thR}>Spend per unit</th></tr></thead>
            <tbody>
              {r.by_product.map((b) => (
                <tr key={`${b.platform}|${b.product_id}`}>
                  <td style={st.td}>{b.platform}</td>
                  <td style={st.tdWrap}>{b.product || `#${b.product_id}`}</td>
                  <td style={st.tdR}>{inr(b.spend)}</td>
                  <td style={st.tdR}>{b.paid_units}</td>
                  <td style={st.tdR}>{inr(b.cost_per_unit)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <NotPaidOrders card={card} r={r} />
    </>
  );
}

function NotPaidOrders({ card, r }) {
  const [open, setOpen] = useState(null);
  const np = r.not_paid || { orders: [], by_reason: [] };
  return (
    <div style={card}>
      <div style={st.head}>
        <span style={st.title}>Ad orders that didn't count as paid</span>
        <ExportButtons name={`ads-not-paid-${r.range.start}_${r.range.end}`}
          columns={["Order", "Date", "Platform", "Campaign", "Ad", "Amount", "Payment", "Status", "AWB", "Reason"]}
          rows={np.orders.map((o) => [o.order_id, o.created_at, o.ad_platform, o.ad_campaign_id, o.ad_id, o.total_amount,
            o.payment_status, o.order_status, o.awb_number, o.reason])} />
      </div>
      <div style={st.meta}>
        Orders from an ad click that fail the dashboard's Approved rule. Their spend is already carried by the paid
        orders above; this shows what that spend also produced. Click a row for its orders.
      </div>
      {!np.by_reason.length && <div style={st.empty}>None in this range.</div>}
      <div style={st.scroll}>
        <table style={st.table}>
          <thead><tr><th style={st.th}>Platform</th><th style={st.th}>Reason</th><th style={st.thR}>Orders</th><th style={st.thR}>Order value</th></tr></thead>
          <tbody>
            {np.by_reason.map((g) => {
              const k = `${g.platform}|${g.reason}`;
              return (
                <Fragment key={k}>
                  <tr style={{ cursor: "pointer" }} onClick={() => setOpen(open === k ? null : k)}>
                    <td style={st.td}>{open === k ? "▾" : "▸"} {g.platform}</td>
                    <td style={st.td}>{g.reason}</td>
                    <td style={st.tdR}>{g.orders}</td>
                    <td style={st.tdR}>{inr(g.amount)}</td>
                  </tr>
                  {open === k && np.orders.filter((o) => o.ad_platform === g.platform && o.reason === g.reason).map((o) => (
                    <tr key={o.order_id}>
                      <td style={{ ...st.td, paddingLeft: 20 }}>{o.order_id}</td>
                      <td style={st.meta}>{o.created_at?.slice(0, 10)} · {o.payment_status}/{o.order_status} · {o.ad_campaign_id || "—"}</td>
                      <td style={st.tdR} />
                      <td style={st.tdR}>{inr(o.total_amount)}</td>
                    </tr>
                  ))}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ── Use cases ────────────────────────────────────────────────────────────────
function UseCases({ card, r }) {
  const [open, setOpen] = useState(null);
  return (
    <div style={card}>
      <div style={st.head}>
        <span style={st.title}>What customers use it for</span>
        <ExportButtons name={`use-cases-${r.range.start}_${r.range.end}`} columns={["Use case", "As typed", "Orders", "Revenue"]}
          rows={r.use_cases.map((u) => [u.use_case || "(none given)", u.raw.join(" | "), u.count, u.revenue])} />
      </div>
      <div style={st.meta}>Grouped ignoring case and extra spaces. Click a row for its orders.</div>
      {r.use_cases.some((u) => u.use_case) && (
        <div style={{ margin: "14px 0 6px" }}>
          <BarRows labelWidth={220} series={[{ label: "Revenue", slot: ROLE.revenue }]}
            rows={r.use_cases.filter((u) => u.use_case).slice(0, 10).map((u) => ({ label: u.use_case, sub: `${u.count} orders`, values: [u.revenue] }))} />
        </div>
      )}
      <div style={st.scroll}>
        <table style={st.table}>
          <thead><tr><th style={st.th}>Use case</th><th style={st.th}>As typed</th><th style={st.thR}>Orders</th><th style={st.thR}>Revenue</th></tr></thead>
          <tbody>
            {r.use_cases.map((u) => {
              const k = u.use_case ?? "";
              return (
                <Fragment key={k}>
                  <tr style={{ cursor: "pointer" }} onClick={() => setOpen(open === k ? null : k)}>
                    <td style={st.tdWrap}>{open === k ? "▾" : "▸"} {u.use_case || <em>(none given)</em>}</td>
                    <td style={st.tdWrap}>{u.raw.join(" · ")}</td>
                    <td style={st.tdR}>{u.count}</td>
                    <td style={st.tdR}>{inr(u.revenue)}</td>
                  </tr>
                  {open === k && u.orders.map((o) => (
                    <tr key={o.order_id} style={st.sub}>
                      <td style={{ ...st.td, paddingLeft: 28 }}>{o.order_id}</td>
                      <td style={st.td}>{o.date?.slice(0, 10)} · {o.channel}{o.use_case ? ` · “${o.use_case}”` : ""}</td>
                      <td style={st.tdR} />
                      <td style={st.tdR}>{inr(o.revenue)}</td>
                    </tr>
                  ))}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

const cellBase = { padding: "7px 10px", borderBottom: "1px solid var(--dt-border)", fontSize: 13, color: "var(--dt-text2)", verticalAlign: "top" };
const st = {
  card: { background: "var(--dt-surface)", border: "1px solid var(--dt-border2)", borderRadius: 14, padding: 18, marginBottom: 16 },
  hero: { display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: 16, flexWrap: "wrap" },
  kicker: { fontSize: 11.5, fontWeight: 800, letterSpacing: 1.2, textTransform: "uppercase", color: "var(--dt-accent)" },
  h1: { fontSize: 22, fontWeight: 800, color: "var(--dt-text)", margin: "4px 0 4px", letterSpacing: -0.2 },
  tabs: { display: "flex", gap: 2, flexWrap: "wrap", marginTop: 16, borderBottom: "1px solid var(--dt-border2)" },
  tab: { padding: "9px 14px", border: "none", borderBottom: "2px solid transparent", marginBottom: -1, background: "transparent", color: "var(--dt-text4)", fontSize: 13.5, fontWeight: 700, cursor: "pointer" },
  tabActive: { color: "var(--dt-text)", borderBottomColor: "var(--dt-accent)" },
  fieldLabel: { display: "grid", gap: 4, fontSize: 11.5, fontWeight: 700, textTransform: "uppercase", letterSpacing: 0.6, color: "var(--dt-text4)" },
  select: { fontSize: 14, fontWeight: 600, padding: "8px 10px", borderRadius: 8, border: "1px solid var(--dt-border3)", background: "var(--dt-surface)", color: "var(--dt-text)", minWidth: 190, colorScheme: "light dark" },
  head: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap", marginBottom: 10 },
  title: { fontSize: 15, fontWeight: 800, color: "var(--dt-text)" },
  meta: { fontSize: 12.5, color: "var(--dt-text4)" },
  chips: { display: "flex", gap: 6, flexWrap: "wrap" },
  chip: { padding: "6px 12px", borderRadius: 999, border: "1px solid var(--dt-border2)", background: "var(--dt-surface)", color: "var(--dt-text2)", fontSize: 13, fontWeight: 700, cursor: "pointer" },
  chipActive: { background: "var(--dt-accent)", borderColor: "var(--dt-accent)", color: "#fff" },
  rangeRow: { display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-end" },
  input: { fontSize: 14, padding: "6px 8px", borderRadius: 8, border: "1px solid var(--dt-border3)", background: "var(--dt-surface)", color: "var(--dt-text)" },
  btn: { padding: "6px 12px", borderRadius: 8, border: "1px solid var(--dt-border2)", background: "var(--dt-surface)", color: "var(--dt-text2)", fontSize: 12.5, fontWeight: 700, cursor: "pointer" },
  btnPrimary: { color: "#fff", border: "none", background: "linear-gradient(135deg, var(--dt-accent) 0%, var(--dt-accent2) 100%)" },
  err: { marginTop: 10, fontSize: 13, color: "var(--dt-redText)" },
  ok: { fontSize: 13, color: "var(--dt-infoFg)", background: "var(--dt-infoBg)", borderRadius: 10, padding: "8px 12px", margin: "8px 0" },
  warn: { fontSize: 13, lineHeight: 1.5, color: "var(--dt-warnFg)", background: "var(--dt-warnBg)", border: "1px solid var(--dt-warnBorder)", borderRadius: 10, padding: "10px 14px", marginBottom: 12 },
  note: { fontSize: 12.5, color: "var(--dt-text4)", marginBottom: 12 },
  empty: { padding: 16, textAlign: "center", color: "var(--dt-text4)", fontSize: 13 },
  scroll: { overflowX: "auto", maxHeight: 620, overflowY: "auto", marginTop: 8 },
  table: { width: "100%", borderCollapse: "collapse" },
  th: { ...cellBase, position: "sticky", top: 0, background: "var(--dt-surface2)", fontWeight: 800, color: "var(--dt-text)", textAlign: "left", whiteSpace: "nowrap" },
  thR: { ...cellBase, position: "sticky", top: 0, background: "var(--dt-surface2)", fontWeight: 800, color: "var(--dt-text)", textAlign: "right", whiteSpace: "nowrap" },
  td: { ...cellBase, whiteSpace: "nowrap" },
  tdNo: { ...cellBase, whiteSpace: "nowrap" },
  tdWrap: { ...cellBase, minWidth: 160, maxWidth: 320 },
  tdR: { ...cellBase, textAlign: "right", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" },
  rowFlag: { background: "var(--dt-warnBg)" },
  totalRow: { fontWeight: 800, background: "var(--dt-surface2)" },
  sub: { background: "var(--dt-surface2)" },
  flag: { display: "inline-block", fontSize: 11, fontWeight: 700, color: "var(--dt-warnFg)", background: "var(--dt-warnBg)", border: "1px solid var(--dt-warnBorder)", borderRadius: 6, padding: "0 6px", marginRight: 4 },
  statGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 12, marginBottom: 12 },
  stat: { background: "var(--dt-surface)", border: "1px solid var(--dt-border2)", borderRadius: 14, padding: "14px 16px" },
  statHero: { borderColor: "var(--dt-accent)", boxShadow: "inset 0 3px 0 var(--dt-accent)" },
  statLabel: { fontSize: 11.5, fontWeight: 800, letterSpacing: 0.6, textTransform: "uppercase", color: "var(--dt-text4)" },
  statValue: { fontSize: 24, fontWeight: 800, color: "var(--dt-text)", margin: "6px 0 4px", letterSpacing: -0.3 },
  chartGrid: { display: "grid", gap: 12, marginBottom: 16 },
};
