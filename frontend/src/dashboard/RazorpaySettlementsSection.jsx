// Razorpay settlements → Zoho, without the Excel round trip.
//
// Reads Razorpay's own settlement recon report (the same content as the
// spreadsheet), matches each payment to an order by its pay_ id — which we store
// on the order, so the match is exact rather than guessed from a mobile number —
// and posts the ones you tick as customer payments into the Zoho "Razorpay
// (Gateway)" account. That is the same object Zoho creates when you match an
// imported line, so the books end up identical.
//
// ⚠️ Stop uploading the settlement Excel to Zoho for any period applied here.
// Both routes create a customer payment, so running both double-counts.
import { useMemo, useState } from "react";
import api from "../api/axiosInstance";
import InvoiceEditLightbox from "./InvoiceEditLightbox";
import useOrderLightbox from "./useOrderLightbox";
import { groupSettlementsByDay } from "./settlementDays";

const BLOCK_LABEL = {
  already_posted: "Already in Zoho",
  lookup_failed: "Zoho lookup failed — rescan",
  draft: "Invoice is a draft",
  already_paid: "Already settled",
  invoice_missing: "Invoice gone from Zoho",
};

// Same scan → tick → post flow for both gateways; only the source, the Zoho
// account and the wording differ. ICICI's fee (when it keeps one) is sent as
// bank_charges so the invoice still closes at what the customer paid.
const GATEWAYS = {
  razorpay: {
    api: "/zoho/razorpay",
    title: "Razorpay Settlements",
    reading: "Reading Razorpay…",
    idHeader: "Razorpay payment",
    empty: "Press “Scan settlements” to read Razorpay.",
    blurb:
      "Reads Razorpay's settlement report directly and matches on the payment id " +
      "stored against each order — no spreadsheet, no guessing from mobile " +
      "numbers. Applying posts a customer payment into the Zoho Razorpay " +
      "(Gateway) account, which is what matching an imported row does today.",
    warn:
      "Stop uploading the settlement Excel into Zoho for any period you apply " +
      "here — both create a customer payment, so running both counts every " +
      "settlement twice.",
  },
  icici: {
    api: "/zoho/icici",
    title: "ICICI PG Settlements",
    reading: "Reading ICICI…",
    idHeader: "ICICI transaction",
    empty: "Press “Scan settlements” to read ICICI payouts from the ICICI BANK 828 feed.",
    blurb:
      "Starts from each ICICI payout credited to ICICI BANK 828 and matches it to " +
      "the paid store orders it covers, only when their total equals the credit — " +
      "so nothing is marked paid before the money arrives. Applying posts a " +
      "customer payment per invoice into the Zoho “ICICI mTm Store” account; any " +
      "charge ICICI kept is booked as bank charges, so the invoice still closes in full.",
    warn:
      "Don't also match these ICICI credits by hand or by statement import in " +
      "Zoho — both create a customer payment, so doing both counts it twice.",
  },
};

const fmtMoney = (n) =>
  `₹${Number(n || 0).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;

export default function RazorpaySettlementsSection({ isMobile, gateway = "razorpay" }) {
  const G = GATEWAYS[gateway];
  const [data, setData] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(() => new Set());
  const [markSent, setMarkSent] = useState(false);
  const [result, setResult] = useState(null);
  const [showUnmatched, setShowUnmatched] = useState(false);
  const [editing, setEditing] = useState(null);
  const { showOrder, lightbox } = useOrderLightbox(setError);
  // Cutover date: everything settled before this was reconciled from the
  // spreadsheet. Defaults to today, which is the day the Excel upload stops.
  const [fromDate, setFromDate] = useState(() =>
    new Date().toLocaleDateString("en-CA"),
  );

  const proposals = data?.proposals || [];
  const summary = data?.summary;

  const isSelectable = (p) => !p.blocked || (p.blocked === "draft" && markSent);

  const selectableIds = useMemo(
    () => proposals.filter(isSelectable).map((p) => p.payment_id),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [proposals, markSent],
  );

  const runScan = async () => {
    setScanning(true);
    setError("");
    setResult(null);
    try {
      const res = await api.post(`${G.api}/scan`, null, {
        params: fromDate ? { from_date: fromDate } : {},
      });
      setData(res.data);
      setSelected(
        new Set(
          (res.data.proposals || [])
            .filter((p) => p.confidence === "high" && !p.blocked)
            .map((p) => p.payment_id),
        ),
      );
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Scan failed.");
    } finally {
      setScanning(false);
    }
  };

  const applySelected = async () => {
    const picked = proposals.filter(
      (p) => selected.has(p.payment_id) && isSelectable(p),
    );
    if (!picked.length) return;

    setApplying(true);
    setError("");
    try {
      const res = await api.post(`${G.api}/apply`, {
        selections: picked.map((p) => ({
          payment_id: p.payment_id,
          invoice_id: p.invoice_id,
          credited: p.credited,
          settled_on: p.settled_on,
          settlement_utr: p.settlement_utr,
          bank_charges: p.bank_charges || 0,
        })),
        mark_sent: markSent,
      });
      setResult(res.data);
      await runScan();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Apply failed.");
    } finally {
      setApplying(false);
    }
  };

  const toggle = (id) =>
    setSelected((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  const allSelected =
    selectableIds.length > 0 && selectableIds.every((id) => selected.has(id));
  const selectedCount = proposals.filter(
    (p) => selected.has(p.payment_id) && isSelectable(p),
  ).length;

  const settledDays = useMemo(
    () => groupSettlementsByDay(data?.proposals || [], data?.unmatched || []),
    [data],
  );

  const State = ({ p }) => (
    <>
      {p.blocked ? (
        <span style={{ ...S.pill, ...S.pillRed }}>
          {BLOCK_LABEL[p.blocked] || p.blocked}
        </span>
      ) : (
        <span
          style={{
            ...S.pill,
            ...(p.confidence === "high" ? S.pillGreen : S.pillAmber),
          }}
        >
          {p.confidence === "high" ? "Ready" : "Review"}
        </span>
      )}
      {(p.notes || []).map((n) => (
        <div key={n} style={S.note}>
          {n}
        </div>
      ))}
    </>
  );

  return (
    <div style={isMobile ? { ...S.card, ...S.cardMobile } : S.card}>
      <div style={S.sectionHeader}>
        <span style={S.sectionTitle}>{G.title}</span>
        {data && (
          <span style={S.sectionMeta}>
            {data.summary.recon_rows} settled payments over{" "}
            {data.months_covered != null
              ? `${data.months_covered} month${data.months_covered === 1 ? "" : "s"}`
              : `${data.days_covered} day${data.days_covered === 1 ? "" : "s"}`}
          </span>
        )}
      </div>

      <p style={S.blurb}>{G.blurb}</p>

      <div style={S.warnBox}>{G.warn}</div>

      <div style={isMobile ? { ...S.toolbar, ...S.toolbarMobile } : S.toolbar}>
        <label style={S.checkLabel}>
          Only settled on or after
          <input
            type="date"
            style={S.dateInput}
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
            disabled={scanning || applying}
            title="Settlements before this date are hidden — they were reconciled some other way"
          />
        </label>
        <button
          style={isMobile ? { ...S.primaryBtn, ...S.btnMobile } : S.primaryBtn}
          onClick={runScan}
          disabled={scanning || applying}
        >
          {scanning ? G.reading : "⟳ Scan settlements"}
        </button>

        {proposals.length > 0 && (
          <>
            <button
              style={isMobile ? { ...S.secondaryBtn, ...S.btnMobile } : S.secondaryBtn}
              onClick={() =>
                setSelected(allSelected ? new Set() : new Set(selectableIds))
              }
              disabled={applying}
            >
              {allSelected ? "Clear all" : "Select all postable"}
            </button>

            <label style={S.checkLabel}>
              <input
                type="checkbox"
                style={S.checkbox}
                checked={markSent}
                onChange={(e) => setMarkSent(e.target.checked)}
                disabled={applying}
              />
              Mark draft invoices as sent first
            </label>

            <button
              style={{
                ...S.applyBtn,
                ...(isMobile ? { ...S.btnMobile, marginLeft: 0 } : {}),
                ...(selectedCount === 0 ? S.disabledBtn : {}),
              }}
              onClick={applySelected}
              disabled={applying || selectedCount === 0}
            >
              {applying
                ? "Posting…"
                : `Post ${selectedCount} payment${selectedCount === 1 ? "" : "s"} to Zoho`}
            </button>
          </>
        )}
      </div>

      {error && <div style={S.errorBox}>{error}</div>}
      {(data?.warnings || []).map((w) => (
        <div key={w} style={S.warnBox}>
          {w}
        </div>
      ))}

      {result && (
        <div style={result.failed ? S.warnBox : S.okBox}>
          Posted {result.posted}
          {result.skipped ? `, skipped ${result.skipped} already in Zoho` : ""}
          {result.failed ? `, ${result.failed} failed` : ""}.
          {result.results
            ?.filter((r) => !r.ok && !r.skipped)
            .map((r) => (
              <div key={r.payment_id} style={S.failLine}>
                {r.payment_id}: {r.error || r.message || "no message"}
              </div>
            ))}
        </div>
      )}

      {summary && (
        <div style={S.statRow}>
          <Stat label="Ready" value={summary.ready} tone="green" />
          <Stat label="Needs review" value={summary.needs_review} tone="amber" />
          <Stat label="Already in Zoho" value={summary.already_posted} tone="gray" />
          <Stat label="Unmatched" value={summary.unmatched} tone="gray" />
        </div>
      )}

      {settledDays.length > 0 && (
        <div style={S.dayBlock}>
          <div style={S.dayHeading}>Settled per day</div>
          <div style={S.dayRow}>
            {settledDays.map((d) => (
              <div key={d.day} style={S.dayCard}>
                <div style={S.dayDate}>{d.day}</div>
                <div style={S.dayTotal}>{fmtMoney(d.total)}</div>
                <div style={S.dayMeta}>
                  {d.count} payment{d.count === 1 ? "" : "s"}
                </div>
                {d.unmatched > 0 && (
                  <div style={S.dayUnmatched}>
                    {fmtMoney(d.unmatched)} unmatched
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {!data && !scanning && (
        <div style={S.emptyState}>
          {G.empty}
        </div>
      )}
      {data && proposals.length === 0 && (
        <div style={S.emptyState}>No settled payment matched an invoiced order.</div>
      )}

      {/* Mobile: cards. Desktop: table. */}
      {proposals.length > 0 && isMobile && (
        <div style={S.cardList}>
          {proposals.map((p) => {
            const selectable = isSelectable(p);
            return (
              <div
                key={p.payment_id}
                style={{ ...S.propCard, ...(p.blocked && !selectable ? S.blocked : {}) }}
              >
                <label style={S.cardTop}>
                  <input
                    type="checkbox"
                    style={S.checkbox}
                    checked={selected.has(p.payment_id) && selectable}
                    onChange={() => toggle(p.payment_id)}
                    disabled={!selectable || applying}
                  />
                  <span style={S.cardAmount}>{fmtMoney(p.credited)}</span>
                  <span style={S.cardDate}>{p.settled_on}</span>
                </label>
                <div style={{ ...S.mono, ...S.cardDesc }}>{p.payment_id}</div>
                <div style={S.cardSplit}>
                  <div>
                    <div style={S.cardLabel}>Order / Invoice</div>
                    <button style={S.orderLink} onClick={() => showOrder(p.order_id)}>
                      {p.order_id}
                    </button>
                    <div style={S.subtle}>{p.invoice_number}</div>
                    {(p.invoice_items || []).map((li, i) => (
                      <div key={i} style={S.lineItem}>{li.quantity}× {li.name}</div>
                    ))}
                  </div>
                  <div style={{ textAlign: "right" }}>
                    <div style={S.cardLabel}>Outstanding</div>
                    <div style={{ fontWeight: 700 }}>
                      {fmtMoney(p.invoice_balance)}
                    </div>
                  </div>
                </div>
                <div style={{ ...S.cardFoot, display: "flex", gap: 10, alignItems: "flex-start" }}>
                  <div style={{ flex: 1 }}><State p={p} /></div>
                  {p.invoice_id && (
                    <button
                      style={S.editBtn}
                      onClick={() => setEditing({ invoiceId: p.invoice_id, paymentAmount: p.credited })}
                    >
                      Edit invoice
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {proposals.length > 0 && !isMobile && (
        <div style={S.tableWrap}>
          <table style={S.table}>
            <thead>
              <tr>
                <th style={{ ...S.th, width: 34 }} />
                <th style={S.th}>Settled</th>
                <th style={{ ...S.th, textAlign: "right" }}>Credited</th>
                <th style={S.th}>{G.idHeader}</th>
                <th style={S.th}>Customer</th>
                <th style={S.th}>Order / Invoice</th>
                <th style={{ ...S.th, textAlign: "right" }}>Outstanding</th>
                <th style={S.th}>State</th>
                <th style={S.th} />
              </tr>
            </thead>
            <tbody>
              {proposals.map((p) => {
                const selectable = isSelectable(p);
                return (
                  <tr key={p.payment_id} style={p.blocked && !selectable ? S.blocked : undefined}>
                    <td style={S.td}>
                      <input
                        type="checkbox"
                        style={S.checkbox}
                        checked={selected.has(p.payment_id) && selectable}
                        onChange={() => toggle(p.payment_id)}
                        disabled={!selectable || applying}
                      />
                    </td>
                    <td style={S.td}>{p.settled_on}</td>
                    <td style={{ ...S.td, textAlign: "right", fontWeight: 600 }}>
                      {fmtMoney(p.credited)}
                      {p.fee > 0 && (
                        <div style={S.subtle}>fee {fmtMoney(p.fee)}</div>
                      )}
                    </td>
                    <td style={{ ...S.td, ...S.mono }}>
                      {p.payment_id}
                      <div style={S.subtle}>{p.settlement_utr}</div>
                      {/* Which key resolved the order — a bank RRN match is
                          worth seeing, since it came from a second lookup. */}
                      {p.matched_by === "utr" && (
                        <div style={S.subtle}>via bank ref {p.rrn}</div>
                      )}
                    </td>
                    <td style={S.td}>{p.customer_name || "—"}</td>
                    <td style={S.td}>
                      <button style={S.orderLink} onClick={() => showOrder(p.order_id)}>
                        {p.order_id}
                      </button>
                      <div style={S.subtle}>{p.invoice_number}</div>
                      {(p.invoice_items || []).map((li, i) => (
                        <div key={i} style={S.lineItem}>
                          {li.quantity}× {li.name}
                          <span style={S.lineAmt}>{fmtMoney(li.amount)}</span>
                        </div>
                      ))}
                    </td>
                    <td style={{ ...S.td, textAlign: "right" }}>
                      {p.invoice_balance != null ? fmtMoney(p.invoice_balance) : "—"}
                    </td>
                    <td style={S.td}>
                      <State p={p} />
                    </td>
                    <td style={S.td}>
                      {p.invoice_id && (
                        <button
                          style={S.editBtn}
                          onClick={() => setEditing({ invoiceId: p.invoice_id, paymentAmount: p.credited })}
                          title="View or change this invoice's items and amounts"
                        >
                          Edit
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {data?.unmatched?.length > 0 && (
        <div style={{ marginTop: 14 }}>
          <button style={S.linkBtn} onClick={() => setShowUnmatched((v) => !v)}>
            {showUnmatched ? "▾" : "▸"} {data.unmatched.length} settled payment
            {data.unmatched.length === 1 ? "" : "s"} could not be matched
          </button>
          {showUnmatched && (
            <div style={S.cardList}>
              {data.unmatched.map((u) => (
                <div key={u.payment_id} style={S.propCard}>
                  <div style={S.cardTop}>
                    <span style={S.cardAmount}>{fmtMoney(u.credited)}</span>
                    <span style={S.cardDate}>{u.settled_on}</span>
                  </div>
                  <div style={{ ...S.mono, ...S.cardDesc }}>{u.payment_id}</div>
                  <div style={S.subtle}>
                    {u.reason}
                    {u.order_id && (
                      <>
                        {" — "}
                        <button style={S.orderLink} onClick={() => showOrder(u.order_id)}>
                          {u.order_id}
                        </button>
                      </>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      {lightbox}
      {editing && (
        <InvoiceEditLightbox
          invoiceId={editing.invoiceId}
          paymentAmount={editing.paymentAmount}
          isMobile={isMobile}
          onClose={() => setEditing(null)}
          onSaved={runScan}
        />
      )}
    </div>
  );
}

function Stat({ label, value, tone }) {
  return (
    <div style={S.stat}>
      <div style={{ ...S.statValue, ...(S.tone[tone] || {}) }}>{value ?? 0}</div>
      <div style={S.statLabel}>{label}</div>
    </div>
  );
}

// 16px on every input: index.css sets that under 768px, but inline styles win,
// so omitting it here would let iOS zoom on focus again.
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
  sectionMeta: { fontSize: 12, color: "var(--dt-text4)", fontWeight: 500 },
  blurb: { fontSize: 12.5, color: "var(--dt-text3)", margin: "0 0 12px", lineHeight: 1.5 },
  toolbar: { display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginBottom: 12 },
  toolbarMobile: { flexDirection: "column", alignItems: "stretch", gap: 8 },
  btnMobile: { width: "100%", padding: "12px 14px", fontSize: 14 },
  primaryBtn: {
    background: "var(--dt-accent)", color: "#fff", border: "none", borderRadius: 8,
    padding: "8px 14px", fontSize: 12.5, fontWeight: 700, cursor: "pointer",
  },
  orderLink: {
    background: "none", border: "none", padding: 0, cursor: "pointer",
    color: "var(--dt-accent)", textDecoration: "underline", textAlign: "left",
    fontFamily: "'DM Mono', monospace", fontSize: 11.5, wordBreak: "break-word",
  },
  secondaryBtn: {
    background: "var(--dt-surface2)", color: "var(--dt-text)",
    border: "1px solid var(--dt-border)", borderRadius: 8, padding: "8px 12px",
    fontSize: 12.5, fontWeight: 600, cursor: "pointer",
  },
  applyBtn: {
    background: "var(--dt-green)", color: "#fff", border: "none", borderRadius: 8,
    padding: "8px 14px", fontSize: 12.5, fontWeight: 700, cursor: "pointer", marginLeft: "auto",
  },
  disabledBtn: { opacity: 0.45, cursor: "not-allowed" },
  linkBtn: {
    background: "none", border: "none", color: "var(--dt-accent)",
    fontSize: 12.5, fontWeight: 600, cursor: "pointer", padding: 0,
  },
  checkLabel: {
    display: "inline-flex", alignItems: "center", gap: 6,
    fontSize: 12.5, color: "var(--dt-text3)",
  },
  checkbox: { width: 20, height: 20, flexShrink: 0, accentColor: "var(--dt-accent)" },
  // 16px, below which iOS zooms on focus. Also enforced app-wide by
  // src/mobileInputZoom.js; kept here so the value is visible where it applies.
  dateInput: {
    fontSize: 16, padding: "7px 10px", borderRadius: 8,
    border: "1px solid var(--dt-border)", background: "var(--dt-surface)",
    color: "var(--dt-text)",
  },
  statRow: { display: "flex", gap: 10, flexWrap: "wrap", margin: "4px 0 12px" },
  stat: {
    border: "1px solid var(--dt-border)", borderRadius: 10, padding: "8px 14px",
    minWidth: 92, background: "var(--dt-surface2)",
  },
  statValue: { fontSize: 18, fontWeight: 800, lineHeight: 1.1 },
  statLabel: { fontSize: 11, color: "var(--dt-text4)", fontWeight: 600, marginTop: 2 },
  tone: {
    green: { color: "var(--dt-successFg)" }, amber: { color: "var(--dt-warnFg)" },
    red: { color: "var(--dt-danger)" }, gray: { color: "var(--dt-text4)" },
  },
  dayBlock: { margin: "0 0 12px" },
  dayHeading: {
    fontSize: 10, fontWeight: 700, textTransform: "uppercase",
    letterSpacing: "0.04em", color: "var(--dt-text4)", marginBottom: 6,
  },
  dayRow: { display: "flex", gap: 10, flexWrap: "wrap" },
  dayCard: {
    border: "1px solid var(--dt-border)", borderRadius: 10, padding: "8px 14px",
    minWidth: 130, background: "var(--dt-surface2)",
  },
  dayDate: { fontSize: 11, color: "var(--dt-text4)", fontWeight: 600 },
  dayTotal: {
    fontSize: 17, fontWeight: 800, lineHeight: 1.2,
    color: "var(--dt-text)", marginTop: 2,
  },
  dayMeta: { fontSize: 11, color: "var(--dt-text4)", marginTop: 2 },
  dayUnmatched: { fontSize: 11, fontWeight: 700, color: "var(--dt-warnFg)", marginTop: 2 },
  cardList: { display: "flex", flexDirection: "column", gap: 10, marginTop: 8 },
  propCard: {
    border: "1px solid var(--dt-border)", borderRadius: 12, padding: 12,
    background: "var(--dt-surface2)",
  },
  cardTop: { display: "flex", alignItems: "center", gap: 10, marginBottom: 6, cursor: "pointer" },
  cardAmount: { fontSize: 17, fontWeight: 800, color: "var(--dt-text)", flex: 1 },
  cardDate: { fontSize: 11.5, color: "var(--dt-text4)" },
  cardDesc: { fontSize: 11, color: "var(--dt-text4)", marginBottom: 8, wordBreak: "break-word" },
  cardSplit: {
    display: "flex", justifyContent: "space-between", gap: 10,
    paddingTop: 8, borderTop: "1px solid var(--dt-border)",
  },
  cardLabel: {
    fontSize: 10, fontWeight: 700, textTransform: "uppercase",
    letterSpacing: "0.04em", color: "var(--dt-text4)", marginBottom: 2,
  },
  cardFoot: { marginTop: 10, paddingTop: 8, borderTop: "1px solid var(--dt-border)" },
  tableWrap: { overflowX: "auto", marginTop: 8 },
  table: { width: "100%", borderCollapse: "collapse", fontSize: 12.5 },
  th: {
    textAlign: "left", padding: "8px 10px", fontSize: 11, fontWeight: 700,
    color: "var(--dt-text4)", textTransform: "uppercase", letterSpacing: "0.04em",
    borderBottom: "1px solid var(--dt-border)", whiteSpace: "nowrap",
    // index.css paints every th light grey; without this the header row
    // glows white in dark mode.
    background: "var(--dt-surface2)",
  },
  td: {
    padding: "9px 10px", borderBottom: "1px solid var(--dt-border)",
    color: "var(--dt-text)", verticalAlign: "top",
  },
  blocked: { opacity: 0.55 },
  mono: { fontFamily: "'DM Mono', monospace", fontSize: 11.5, wordBreak: "break-word" },
  subtle: { fontSize: 11, color: "var(--dt-text4)", marginTop: 2 },
  lineItem: {
    fontSize: 10.5, color: "var(--dt-text3)", marginTop: 3, maxWidth: 260,
    display: "flex", justifyContent: "space-between", gap: 8,
    borderTop: "1px dotted var(--dt-border)", paddingTop: 2,
  },
  lineAmt: { color: "var(--dt-text4)", whiteSpace: "nowrap" },
  editBtn: {
    background: "var(--dt-surface)", color: "var(--dt-accent)",
    border: "1px solid var(--dt-border)", borderRadius: 8, padding: "8px 12px",
    fontSize: 12.5, fontWeight: 700, cursor: "pointer", whiteSpace: "nowrap", flexShrink: 0,
  },
  note: { fontSize: 10.5, color: "var(--dt-text4)", marginTop: 3, maxWidth: 240 },
  pill: {
    display: "inline-block", fontSize: 10.5, fontWeight: 700,
    borderRadius: 999, padding: "2px 8px", whiteSpace: "nowrap",
  },
  pillGreen: { background: "var(--dt-okBg)", color: "var(--dt-successFg)" },
  pillAmber: { background: "var(--dt-warnBg)", color: "var(--dt-warnFg)" },
  pillRed: { background: "var(--dt-dangerBg)", color: "var(--dt-dangerFg)" },
  emptyState: { padding: "22px 6px", textAlign: "center", color: "var(--dt-text4)", fontSize: 12.5 },
  errorBox: {
    background: "var(--dt-errBg)", color: "var(--dt-dangerFg)",
    border: "1px solid var(--dt-dangerBorder)", borderRadius: 8,
    padding: "8px 12px", fontSize: 12.5, marginBottom: 10,
  },
  warnBox: {
    background: "var(--dt-warnBg)", color: "var(--dt-warnFg)",
    border: "1px solid var(--dt-warnBorder)", borderRadius: 8,
    padding: "8px 12px", fontSize: 12.5, marginBottom: 10,
  },
  okBox: {
    background: "var(--dt-okBg)", color: "var(--dt-successFg)",
    border: "1px solid var(--dt-successBorder)", borderRadius: 8,
    padding: "8px 12px", fontSize: 12.5, marginBottom: 10,
  },
  failLine: { fontSize: 11.5, marginTop: 4, opacity: 0.9 },
};
