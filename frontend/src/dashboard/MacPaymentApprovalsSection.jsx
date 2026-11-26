// Mac Payment Approvals — Super Admin switch for the bank-SMS worker
// (backend/services/mac_payment_service.py, mac_worker/). The server enforces
// Super Admin on every call; hiding this card is only the UI half.
import { useCallback, useEffect, useState } from "react";
import api from "../api/axiosInstance";
import { useAccess } from "../auth/AccessContext";

const STALE_MS = 5 * 60 * 1000;

const when = (v) => (v ? new Date(v).toLocaleString("en-IN") : "never");

export default function MacPaymentApprovalsSection({ isMobile }) {
  const { isSuperAdmin } = useAccess();
  const [st, setSt] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [token, setToken] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      setSt((await api.get("/mac-payments/status")).data);
    } catch (err) {
      const d = err?.response?.data?.detail;
      setError(typeof d === "string" ? d : "Could not load Mac approvals.");
    }
  }, []);

  useEffect(() => {
    if (isSuperAdmin) load();
  }, [isSuperAdmin, load]);

  if (!isSuperAdmin) return null;

  const act = async (fn) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      await load();
    } catch (err) {
      const d = err?.response?.data?.detail;
      setError(typeof d === "string" ? d : "Request failed.");
    } finally {
      setBusy(false);
    }
  };

  const toggle = () => {
    const on = !st?.enabled;
    if (
      on &&
      !window.confirm(
        "Turn ON Mac Payment Approvals? Only UTRs submitted from now on will be auto-approved; manual WhatsApp approval keeps working.",
      )
    )
      return;
    act(() => api.put("/mac-payments/switch", { enabled: on }));
  };

  const issue = () => {
    if (
      st?.worker_registered &&
      !window.confirm("Issue a new credential? The Mac's current one stops working immediately.")
    )
      return;
    act(async () => setToken((await api.post("/mac-payments/token")).data.token));
  };

  const seen = st?.last_seen_at ? new Date(st.last_seen_at).getTime() : 0;
  const stale = st?.enabled && (!seen || Date.now() - seen > STALE_MS);

  return (
    <div style={isMobile ? { ...S.card, ...S.cardMobile } : S.card}>
      <div style={S.header}>
        <span style={S.title}>Mac Payment Approvals</span>
        <label style={S.switchLabel}>
          <input
            type="checkbox"
            role="switch"
            aria-label="Mac Payment Approvals"
            checked={!!st?.enabled}
            disabled={!st || busy}
            onChange={toggle}
            style={{ width: 18, height: 18, cursor: "pointer" }}
          />
          <b style={{ color: st?.enabled ? "#087A3E" : "var(--dt-text3)" }}>
            {st ? (st.enabled ? "ON" : "OFF") : "…"}
          </b>
          <button style={S.btn} onClick={load} disabled={busy} aria-label="Refresh">
            ⟳
          </button>
        </label>
      </div>

      <p style={S.blurb}>
        When ON, the registered Mac approves a “Full amount received” UTR only if
        a bank credit SMS matches the UTR and amount exactly. Anything else stays
        with the accountant’s WhatsApp “received”, which always works.
      </p>

      {error && <div style={S.errorBox}>{error}</div>}

      {st && (
        <div style={S.grid}>
          <div>
            <div style={S.k}>Switch</div>
            {st.enabled ? `ON since ${when(st.enabled_at)}` : "OFF"}
            <div style={S.sub}>
              by {st.updated_by || "—"} · {when(st.updated_at)}
            </div>
          </div>
          <div>
            <div style={S.k}>Mac last check-in</div>
            <span style={stale ? { color: "#B42318", fontWeight: 700 } : undefined}>
              {when(st.last_seen_at)}
              {stale ? " — not checking in" : ""}
            </span>
            <div style={S.sub}>{st.last_seen_info || ""}</div>
          </div>
          <div>
            <div style={S.k}>Latest</div>
            {st.last_event || "—"}
            <div style={S.sub}>{st.last_event_at ? when(st.last_event_at) : ""}</div>
          </div>
          <div>
            <div style={S.k}>Worker credential</div>
            {st.worker_registered ? `issued ${when(st.token_created_at)}` : "none"}
            <div style={{ display: "flex", gap: 6, marginTop: 4 }}>
              <button style={S.btn} onClick={issue} disabled={busy}>
                {st.worker_registered ? "Rotate" : "Issue"}
              </button>
              {st.worker_registered && (
                <button
                  style={S.btn}
                  disabled={busy}
                  onClick={() =>
                    window.confirm("Revoke the Mac's credential?") &&
                    act(() => api.delete("/mac-payments/token"))
                  }
                >
                  Revoke
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {token && (
        <div style={S.tokenBox}>
          Shown once — store it in the Mac’s Keychain (see mac_worker/README.md), then close this:
          <code style={S.code}>{token}</code>
          <button style={S.btn} onClick={() => setToken("")}>
            Done
          </button>
        </div>
      )}

      {st?.recent?.length > 0 && (
        <div style={{ overflowX: "auto", marginTop: 12 }}>
          <table style={S.table}>
            <thead>
              <tr>
                {["#", "Order", "UTR", "Status", "Via (bank SMS)", "Receipt", "Created"].map((h) => (
                  <th key={h} style={S.th}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {st.recent.map((r) => (
                <tr key={r.id}>
                  <td style={S.td}>{r.id}</td>
                  <td style={S.td}>{r.order_id}</td>
                  <td style={S.td}>{r.utr}</td>
                  <td style={S.td}>
                    {r.status}
                    {r.reason ? <div style={S.sub}>{r.reason.replaceAll("_", " ")}</div> : null}
                  </td>
                  <td style={S.td}>
                    {r.sms_sender ? `${r.sms_sender} · XX${r.sms_account}` : "—"}
                    {r.sms_at ? <div style={S.sub}>SMS {when(r.sms_at)}</div> : null}
                  </td>
                  <td style={S.td}>
                    {r.receipt_status || "—"}
                    {r.receipt_status === "failed" && (
                      <button
                        style={{ ...S.btn, marginLeft: 6 }}
                        disabled={busy}
                        onClick={() => act(() => api.post(`/mac-payments/requests/${r.id}/retry-receipt`))}
                      >
                        Retry
                      </button>
                    )}
                  </td>
                  <td style={S.td}>{when(r.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {st?.worker_log?.length > 0 && (
        <details style={{ marginTop: 12 }}>
          <summary style={{ cursor: "pointer", fontSize: 12.5, fontWeight: 700 }}>
            Mac log (latest {st.worker_log.length})
            {st.worker_log.some((l) => l.level !== "INFO") ? " ⚠️" : ""}
          </summary>
          <div style={S.log}>
            {st.worker_log.map((l, i) => (
              <div key={i} style={l.level === "INFO" ? undefined : { color: "#B42318" }}>
                {when(l.at)} {l.level === "INFO" ? "" : `${l.level} `}
                {l.msg}
              </div>
            ))}
          </div>
        </details>
      )}

      {st?.audit?.length > 0 && (
        <div style={{ ...S.sub, marginTop: 10 }}>
          Audit:{" "}
          {st.audit
            .slice(0, 5)
            .map((a) => `${a.action.replaceAll("_", " ")} by ${a.actor} (${when(a.at)})`)
            .join(" · ")}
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
    color: "var(--dt-text)",
    fontSize: 13,
  },
  cardMobile: { padding: "14px 12px", borderRadius: 10, marginBottom: 12, overflow: "hidden" },
  header: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap", marginBottom: 8 },
  title: {
    fontSize: 14.5, fontWeight: 800, letterSpacing: "-0.2px",
    borderLeft: "3px solid var(--dt-accent)", paddingLeft: 10, lineHeight: 1.2,
  },
  switchLabel: { display: "inline-flex", alignItems: "center", gap: 8, cursor: "pointer" },
  btn: {
    background: "var(--dt-surface2)", border: "1px solid var(--dt-border)",
    color: "var(--dt-text3)", borderRadius: 8, padding: "4px 10px", fontSize: 12, cursor: "pointer",
  },
  blurb: { fontSize: 12.5, color: "var(--dt-text3)", margin: "0 0 12px", lineHeight: 1.5 },
  grid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 14 },
  k: { fontSize: 11, fontWeight: 700, color: "var(--dt-text4)", textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 3 },
  sub: { fontSize: 11, color: "var(--dt-text4)", marginTop: 2 },
  tokenBox: {
    marginTop: 12, padding: 10, borderRadius: 8, border: "1px dashed var(--dt-accent)",
    display: "flex", flexDirection: "column", gap: 6, fontSize: 12,
  },
  log: {
    fontFamily: "'DM Mono', monospace", fontSize: 11.5, lineHeight: 1.6, marginTop: 6,
    maxHeight: 260, overflowY: "auto", padding: 8, borderRadius: 8,
    background: "var(--dt-surface2)", border: "1px solid var(--dt-border)", wordBreak: "break-word",
  },
  code: { fontFamily: "'DM Mono', monospace", wordBreak: "break-all", userSelect: "all" },
  table: { width: "100%", borderCollapse: "collapse", fontSize: 12.5 },
  th: {
    textAlign: "left", padding: "8px 10px", fontSize: 11, fontWeight: 700,
    color: "var(--dt-text4)", textTransform: "uppercase", borderBottom: "1px solid var(--dt-border)", whiteSpace: "nowrap",
  },
  td: { padding: "8px 10px", borderBottom: "1px solid var(--dt-border)", verticalAlign: "top" },
  errorBox: {
    background: "rgba(197,34,31,0.1)", color: "#c5221f",
    border: "1px solid rgba(197,34,31,0.25)", borderRadius: 8,
    padding: "8px 12px", fontSize: 12.5, marginBottom: 10,
  },
};
