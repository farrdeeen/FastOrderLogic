// Invoices still sitting as drafts.
//
// Zoho refuses to apply a payment to a draft, so these are precisely the
// invoices that block reconciliation. Seeing them as a worklist beats meeting
// them one at a time as blocked rows in a scan — the mobile is here so the
// customer can be chased without going and looking the order up.
import { useCallback, useEffect, useState } from "react";
import api from "../api/axiosInstance";

const fmtMoney = (n) =>
  `₹${Number(n || 0).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;

export default function DraftInvoicesSection({ isMobile }) {
  const [drafts, setDrafts] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await api.get("/zoho/draft-invoices");
      setDrafts(res.data.drafts || []);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Could not load drafts.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const itemsOf = (d) =>
    (d.items || []).map((li) => `${li.quantity}× ${li.name}`).join(", ") || "—";

  return (
    <div style={isMobile ? { ...S.card, ...S.cardMobile } : S.card}>
      <div style={S.sectionHeader}>
        <span style={S.sectionTitle}>Draft Invoices</span>
        <span style={S.sectionMeta}>
          {loading ? "Loading…" : `${drafts?.length ?? 0} awaiting send`}
          <button style={S.refreshBtn} onClick={load} disabled={loading}>
            ⟳
          </button>
        </span>
      </div>

      <p style={S.blurb}>
        Zoho will not accept a payment against a draft, so anything listed here
        cannot be reconciled until it is sent.
      </p>

      {error && <div style={S.errorBox}>{error}</div>}

      {!loading && drafts?.length === 0 && (
        <div style={S.emptyState}>No draft invoices — nothing is blocked.</div>
      )}

      {drafts?.length > 0 && isMobile && (
        <div style={S.cardList}>
          {drafts.map((d) => (
            <div key={d.invoice_id} style={S.draftCard}>
              <div style={S.cardTop}>
                <span style={S.cardAmount}>{fmtMoney(d.total)}</span>
                <span style={S.cardDate}>{d.date}</span>
              </div>
              <div style={S.custName}>{d.customer_name || "—"}</div>
              <div style={S.itemLine}>{itemsOf(d)}</div>
              <div style={S.cardFoot}>
                {d.mobile ? (
                  <a href={`tel:${d.mobile}`} style={S.mobileLink}>
                    📞 {d.mobile}
                  </a>
                ) : (
                  <span style={S.subtle}>no mobile</span>
                )}
                <span style={S.mono}>{d.invoice_number}</span>
              </div>
            </div>
          ))}
        </div>
      )}

      {drafts?.length > 0 && !isMobile && (
        <div style={S.tableWrap}>
          <table style={S.table}>
            <thead>
              <tr>
                <th style={S.th}>Date</th>
                <th style={S.th}>Invoice</th>
                <th style={S.th}>Item</th>
                <th style={S.th}>Customer</th>
                <th style={S.th}>Mobile</th>
                <th style={{ ...S.th, textAlign: "right" }}>Amount</th>
              </tr>
            </thead>
            <tbody>
              {drafts.map((d) => (
                <tr key={d.invoice_id}>
                  <td style={S.td}>{d.date}</td>
                  <td style={{ ...S.td, ...S.mono }}>
                    {d.invoice_number}
                    <div style={S.subtle}>{d.order_id}</div>
                  </td>
                  <td style={S.td}>{itemsOf(d)}</td>
                  <td style={S.td}>{d.customer_name || "—"}</td>
                  <td style={{ ...S.td, ...S.mono }}>
                    {d.mobile ? (
                      <a href={`tel:${d.mobile}`} style={S.mobileLink}>
                        {d.mobile}
                      </a>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td style={{ ...S.td, textAlign: "right", fontWeight: 600 }}>
                    {fmtMoney(d.total)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const S = {
  card: {
    background: "var(--dt-surface)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    padding: "22px 24px",
    marginBottom: 18,
    boxShadow: "0 1px 2px rgba(16,24,40,0.04), 0 8px 24px -14px rgba(16,24,40,0.12)",
  },
  cardMobile: { padding: "14px 12px", borderRadius: 10, marginBottom: 12, overflow: "hidden" },
  sectionHeader: {
    display: "flex", alignItems: "center", justifyContent: "space-between",
    marginBottom: 8, gap: 10, flexWrap: "wrap",
  },
  sectionTitle: {
    fontSize: 14.5, fontWeight: 800, color: "var(--dt-text)", letterSpacing: "-0.2px",
    borderLeft: "3px solid var(--dt-accent)", paddingLeft: 10, lineHeight: 1.2,
  },
  sectionMeta: {
    fontSize: 12, color: "var(--dt-text4)", fontWeight: 500,
    display: "inline-flex", alignItems: "center", gap: 8,
  },
  refreshBtn: {
    background: "var(--dt-surface2)", border: "1px solid var(--dt-border)",
    color: "var(--dt-text3)", borderRadius: 8, width: 30, height: 30,
    fontSize: 13, cursor: "pointer",
  },
  blurb: { fontSize: 12.5, color: "var(--dt-text3)", margin: "0 0 12px", lineHeight: 1.5 },
  cardList: { display: "flex", flexDirection: "column", gap: 10, marginTop: 8 },
  draftCard: {
    border: "1px solid var(--dt-border)", borderRadius: 12, padding: 12,
    background: "var(--dt-surface2)",
  },
  cardTop: { display: "flex", alignItems: "center", gap: 10, marginBottom: 4 },
  cardAmount: { fontSize: 17, fontWeight: 800, color: "var(--dt-text)", flex: 1 },
  cardDate: { fontSize: 11.5, color: "var(--dt-text4)" },
  custName: { fontSize: 13, fontWeight: 600, color: "var(--dt-text)" },
  itemLine: { fontSize: 11.5, color: "var(--dt-text3)", marginTop: 3 },
  cardFoot: {
    display: "flex", justifyContent: "space-between", alignItems: "center",
    gap: 10, marginTop: 8, paddingTop: 8, borderTop: "1px solid var(--dt-border)",
  },
  mobileLink: { color: "var(--dt-accent)", fontWeight: 700, textDecoration: "none", fontSize: 13 },
  tableWrap: { overflowX: "auto", marginTop: 8 },
  table: { width: "100%", borderCollapse: "collapse", fontSize: 12.5 },
  th: {
    textAlign: "left", padding: "8px 10px", fontSize: 11, fontWeight: 700,
    color: "var(--dt-text4)", textTransform: "uppercase", letterSpacing: "0.04em",
    borderBottom: "1px solid var(--dt-border)", whiteSpace: "nowrap",
  },
  td: {
    padding: "9px 10px", borderBottom: "1px solid var(--dt-border)",
    color: "var(--dt-text)", verticalAlign: "top",
  },
  mono: { fontFamily: "'DM Mono', monospace", fontSize: 11.5, wordBreak: "break-word" },
  subtle: { fontSize: 11, color: "var(--dt-text4)", marginTop: 2 },
  emptyState: { padding: "22px 6px", textAlign: "center", color: "var(--dt-text4)", fontSize: 12.5 },
  errorBox: {
    background: "rgba(197,34,31,0.1)", color: "#c5221f",
    border: "1px solid rgba(197,34,31,0.25)", borderRadius: 8,
    padding: "8px 12px", fontSize: 12.5, marginBottom: 10,
  },
};
