// src/dashboard/TodaysOrders.jsx
// Live table of today's orders (item, qty, amount, AWB, invoice). Polls every 15s
// + refetches on focus / chat events — no page reload. Table on desktop, cards on
// mobile.

import { useEffect, useState, useCallback, useMemo } from "react";
import { fetchTodaysOrders } from "./dashboardApi";
import { openChatPeek } from "../chat/chatPeekBus";
import { useAccess } from "../auth/AccessContext";
import { demoVisibleOrders } from "../auth/accessControl";

const inr = (n) => "₹" + Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: 0 });
const PAID = ["paid", "success", "accepted"];

function useIsMobile(bp = 720) {
  const [m, setM] = useState(() => (typeof window !== "undefined" ? window.innerWidth <= bp : false));
  useEffect(() => {
    const q = window.matchMedia(`(max-width:${bp}px)`);
    const f = (e) => setM(e.matches);
    q.addEventListener("change", f);
    return () => q.removeEventListener("change", f);
  }, [bp]);
  return m;
}

const card = { background: "var(--dt-surface)", border: "1px solid var(--dt-border2)", borderRadius: 16, minWidth: 0, boxShadow: "0 1px 3px rgba(16,24,40,0.04)" };

function payChip(o) {
  const status = (o.payment_status || "").toLowerCase();
  const paid = PAID.includes(status);
  const c = status === "cancelled" ? { bg: "var(--dt-dangerBg)", fg: "var(--dt-dangerFg)", t: "Cancelled" } : paid ?{ bg: "var(--dt-okBg)", fg: "var(--dt-successFg)", t: "Paid" } : { bg: "var(--dt-warnBg)", fg: "var(--dt-warnFg)", t: "Pending" };
  return <span style={{ fontSize: 10.5, fontWeight: 800, padding: "2px 8px", borderRadius: 99, background: c.bg, color: c.fg }}>{c.t}</span>;
}
const itemsText = (o) => (o.items || []).map((i) => `${i.name} ×${i.qty}`).join(", ") || "—";
const qtyTotal = (o) => (o.items || []).reduce((s, i) => s + (i.qty || 0), 0) || "—";

// Opens the chat peek drawer. The session is resolved from the number on click,
// so rendering the link costs nothing.
function PhoneLink({ phone, name }) {
  if (!phone) return <span style={{ color: "var(--dt-border3)" }}>—</span>;
  return (
    <button
      type="button"
      onClick={() => openChatPeek({ phone, name })}
      title="Read this WhatsApp chat"
      style={{
        background: "none",
        border: "none",
        padding: 0,
        font: "inherit",
        fontFamily: "ui-monospace,monospace",
        fontWeight: 700,
        color: "var(--dt-green)",
        textDecoration: "underline",
        cursor: "pointer",
      }}
    >
      {phone}
    </button>
  );
}

export default function TodaysOrders() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const isMobile = useIsMobile();
  const { isDemo } = useAccess();

  const load = useCallback(async () => {
    try { setData(await fetchTodaysOrders()); } catch { /* keep last */ } finally { setLoading(false); }
  }, []);

  // Event-driven (no polling): refreshes on order websocket events + tab focus.
  useEffect(() => {
    load();
    const onFocus = () => document.visibilityState === "visible" && load();
    const onChange = () => load();
    document.addEventListener("visibilitychange", onFocus);
    window.addEventListener("order:changed", onChange);
    return () => {
      document.removeEventListener("visibilitychange", onFocus);
      window.removeEventListener("order:changed", onChange);
    };
  }, [load]);

  // Demo accounts get the same mTm-invoice-or-nothing view as the Orders page —
  // filtered here so the header count and the empty state agree with the rows.
  const orders = useMemo(
    () => demoVisibleOrders(data?.orders || [], isDemo),
    [data?.orders, isDemo],
  );
  const header = (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
      <h3 style={{ fontSize: 16, fontWeight: 800, color: "var(--dt-text)", margin: 0 }}>
        Today’s Orders <span style={{ color: "var(--dt-text5)", fontWeight: 700, fontSize: 13 }}>({orders.length})</span>
      </h3>
      <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 11.5, color: "var(--dt-green)", fontWeight: 700 }}>
        <span style={{ width: 7, height: 7, borderRadius: "50%", background: "var(--dt-green)", display: "inline-block" }} /> Live
      </span>
    </div>
  );

  if (loading && !data) return <div>{header}<div style={{ ...card, padding: 24, textAlign: "center", color: "var(--dt-text5)", fontSize: 13 }}>Loading…</div></div>;
  if (!orders.length) return <div>{header}<div style={{ ...card, padding: 24, textAlign: "center", color: "var(--dt-text5)", fontSize: 13 }}>No orders yet today.</div></div>;

  if (isMobile) {
    return (
      <div>{header}
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {orders.map((o) => (
            <div key={o.order_id} style={{ ...card, padding: 12 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <span style={{ fontFamily: "ui-monospace,monospace", fontSize: 12.5, fontWeight: 800, color: "var(--dt-text2)" }}>{o.order_id}</span>
                <span style={{ fontSize: 15, fontWeight: 800, color: "var(--dt-text)" }}>{inr(o.amount)}</span>
              </div>
              <div style={{ fontSize: 12.5, color: "var(--dt-text3)", marginTop: 4, display: "flex", flexWrap: "wrap", alignItems: "baseline", gap: 8 }}>
                <span>{o.customer}</span>
                {o.phone && <PhoneLink phone={o.phone} name={o.customer} />}
              </div>
              <div style={{ fontSize: 12.5, color: "var(--dt-text2)", marginTop: 6, lineHeight: 1.4 }}>{itemsText(o)}</div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 10, marginTop: 8, fontSize: 11.5, color: "var(--dt-text4)" }}>
                <span>Qty: <b style={{ color: "var(--dt-text2)" }}>{qtyTotal(o)}</b></span>
                <span>AWB: <b style={{ color: o.awb ? "var(--dt-text2)" : "var(--dt-border3)" }}>{o.awb || "—"}</b></span>
                <span>Inv: <b style={{ color: o.invoice ? "var(--dt-text2)" : "var(--dt-border3)" }}>{o.invoice || "—"}</b></span>
                {o.utr && <span>UTR: <b style={{ color: "var(--dt-successFg)" }}>{o.utr}</b></span>}
                <span style={{ marginLeft: "auto" }}>{payChip(o)}</span>
              </div>
              {o.remarks && (
                <div style={{ fontSize: 11.5, color: "var(--dt-text3)", marginTop: 8, paddingTop: 8, borderTop: "1px dashed var(--dt-border)", lineHeight: 1.4 }}>
                  <b style={{ color: "var(--dt-text5)", fontWeight: 700 }}>Remarks:</b> {o.remarks}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
    );
  }

  const th = { textAlign: "left", padding: "10px 12px", fontSize: 11, fontWeight: 800, letterSpacing: 0.3, textTransform: "uppercase", color: "var(--dt-text5)", borderBottom: "1px solid var(--dt-border)" };
  const td = { padding: "10px 12px", fontSize: 12.5, color: "var(--dt-text2)", borderBottom: "1px solid var(--dt-borderSoft)", verticalAlign: "top" };
  return (
    <div>{header}
      <div style={{ ...card, overflow: "hidden" }}>
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 980 }}>
            <thead><tr>
              <th style={th}>Order ID</th><th style={th}>Customer</th><th style={th}>Number</th><th style={th}>Item(s)</th>
              <th style={{ ...th, textAlign: "center" }}>Qty</th><th style={{ ...th, textAlign: "right" }}>Amount</th>
              <th style={th}>AWB</th><th style={th}>Invoice</th><th style={th}>Payment</th><th style={th}>Remarks</th>
            </tr></thead>
            <tbody>
              {orders.map((o) => (
                <tr key={o.order_id}>
                  <td style={{ ...td, fontFamily: "ui-monospace,monospace", fontWeight: 700 }}>{o.order_id}</td>
                  <td style={{ ...td, fontWeight: 600 }}>{o.customer}</td>
                  <td style={td}><PhoneLink phone={o.phone} name={o.customer} /></td>
                  <td style={{ ...td, maxWidth: 240 }}>{itemsText(o)}</td>
                  <td style={{ ...td, textAlign: "center" }}>{qtyTotal(o)}</td>
                  <td style={{ ...td, textAlign: "right", fontWeight: 800, color: "var(--dt-text)" }}>{inr(o.amount)}</td>
                  <td style={{ ...td, fontFamily: "ui-monospace,monospace", color: o.awb ? "var(--dt-text2)" : "var(--dt-border3)" }}>{o.awb || "—"}</td>
                  <td style={{ ...td, color: o.invoice ? "var(--dt-text2)" : "var(--dt-border3)" }}>{o.invoice || "—"}</td>
                  <td style={td}>
                    {payChip(o)}
                    {o.utr && <div style={{ fontFamily: "ui-monospace,monospace", fontSize: 10.5, color: "var(--dt-successFg)", marginTop: 3 }}>UTR {o.utr}</div>}
                  </td>
                  <td style={{ ...td, maxWidth: 200, whiteSpace: "normal", color: o.remarks ? "var(--dt-text3)" : "var(--dt-border3)" }} title={o.remarks || ""}>
                    {o.remarks || "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
