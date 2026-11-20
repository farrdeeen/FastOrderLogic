// Payment Recon — match Zoho bank-feed lines to the invoices we raised.
//
// Two clicks by design. "Scan feeds" only reads: it proposes matches and writes
// nothing. "Apply" pushes the ticked rows into Zoho, and an applied match has to
// be unpicked by hand in Zoho if it is wrong — so nothing is ever applied that
// the operator has not seen on screen.
//
// Refresh the bank feeds inside Zoho first; this reads whatever Zoho already has.
import { useMemo, useState } from "react";
import api from "../api/axiosInstance";
import InvoiceEditLightbox from "./InvoiceEditLightbox";
import OrderLightbox from "../components/orders/OrderLightbox";
import { injectStyles } from "../components/orders/styles";
import { ToastContainer } from "../components/orders/ToastSystem";

const API_URL = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

const BLOCK_LABEL = {
  draft: "Invoice is a draft",
  already_paid: "Already settled",
  invoice_missing: "Invoice gone from Zoho",
};

const fmtMoney = (n) =>
  `₹${Number(n || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

export default function PaymentReconSection({ isMobile }) {
  const [data, setData] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(() => new Set());
  const [markSent, setMarkSent] = useState(false);
  const [result, setResult] = useState(null);
  const [showUnmatched, setShowUnmatched] = useState(false);
  // { invoiceId, paymentAmount } while the invoice editor is open.
  const [editing, setEditing] = useState(null);
  // { order, details } while the order lightbox is open. /details carries the
  // row fields too, so it is the only fetch needed.
  const [openOrder, setOpenOrder] = useState(null);

  const loadOrder = async (orderId) => {
    const res = await api.get(`/orders/${encodeURIComponent(orderId)}/details`);
    setOpenOrder({ order: { order_id: orderId, ...res.data }, details: res.data });
  };

  const showOrder = (orderId) => {
    injectStyles();
    loadOrder(orderId).catch(() => setError(`Could not open order ${orderId}.`));
  };

  // Recon orders are already invoiced, so the lightbox is mostly read-only;
  // these are the actions it can still raise.
  const handleOrderAction = async (orderId, action, payload) => {
    if (action === "download-invoice") {
      window.open(`${API_URL}/zoho/orders/${encodeURIComponent(orderId)}/invoice/print`);
      return;
    }
    if (action === "update-remarks") {
      await api.put(`/orders/${encodeURIComponent(orderId)}/remarks`, { remarks: payload });
    }
    await loadOrder(orderId).catch(() => {});
  };

  // A draft invoice is only selectable once the operator opts into marking it
  // sent, because Zoho will not apply a payment to a draft at all.
  const isSelectable = (p) =>
    !p.blocked || (p.blocked === "draft" && markSent);

  const proposals = data?.proposals || [];

  const selectableIds = useMemo(
    () => proposals.filter(isSelectable).map((p) => p.transaction_id),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [proposals, markSent],
  );

  const runScan = async () => {
    setScanning(true);
    setError("");
    setResult(null);
    try {
      const res = await api.post("/zoho/reconcile/scan");
      setData(res.data);
      // Pre-tick only the unambiguous, unblocked rows. Everything else is an
      // explicit decision.
      setSelected(
        new Set(
          (res.data.proposals || [])
            .filter((p) => p.confidence === "high" && !p.blocked)
            .map((p) => p.transaction_id),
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
      (p) => selected.has(p.transaction_id) && isSelectable(p),
    );
    if (!picked.length) return;

    setApplying(true);
    setError("");
    try {
      const res = await api.post("/zoho/reconcile/apply", {
        selections: picked.map((p) => ({
          transaction_id: p.transaction_id,
          invoice_id: p.invoice_id,
          amount: p.amount,
          date: p.date,
          reference_number: p.matched_key,
          account_id: p.account_id,
        })),
        mark_sent: markSent,
      });
      setResult(res.data);
      // The applied rows are no longer uncategorized in Zoho, so re-scan to get
      // an honest picture rather than mutating the list locally.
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
    (p) => selected.has(p.transaction_id) && isSelectable(p),
  ).length;

  const summary = data?.summary;

  // Instalments against one invoice arrive adjacent from the backend; the first
  // of a group carries the shared banner so it is not repeated per row.
  const isGroupLead = (p, idx) =>
    p.split_group &&
    (idx === 0 || proposals[idx - 1].invoice_id !== p.invoice_id);

  const StateCell = ({ p }) => (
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
      {p.split_group && (
        <span style={{ ...S.pill, ...S.pillBlue, marginLeft: 4 }}>
          split ×{p.split_group.size}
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
        <span style={S.sectionTitle}>Payment Recon</span>
        {data && (
          <span style={S.sectionMeta}>
            scanned {new Date(data.scanned_at).toLocaleString("en-IN")} ·{" "}
            {data.orders_indexed} invoiced orders indexed
          </span>
        )}
      </div>

      <p style={S.blurb}>
        Matches uncategorized bank-feed lines to invoices — by UTR on Axis and
        ICICI, by payer mobile on Razorpay. Refresh the feeds inside Zoho first,
        then scan. Scanning changes nothing; only Apply writes to Zoho.
      </p>

      {/* On a phone the controls stack full-width; `marginLeft: auto` on Apply
          would otherwise strand it beside a wrapped row. */}
      <div style={isMobile ? { ...S.toolbar, ...S.toolbarMobile } : S.toolbar}>
        <button
          style={isMobile ? { ...S.primaryBtn, ...S.btnMobile } : S.primaryBtn}
          onClick={runScan}
          disabled={scanning || applying}
        >
          {scanning ? "Scanning…" : "⟳ Scan feeds"}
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
              {allSelected ? "Clear all" : "Select all matchable"}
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
              {applying ? "Applying…" : `Apply ${selectedCount} match${selectedCount === 1 ? "" : "es"}`}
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
          Applied {result.applied} match{result.applied === 1 ? "" : "es"}
          {result.failed ? `, ${result.failed} failed` : ""}.
          {result.results
            ?.filter((r) => !r.ok)
            .map((r) => (
              <div key={r.transaction_id} style={S.failLine}>
                {r.transaction_id}: {r.message || "no message"}
              </div>
            ))}
          {/* A failed apply that had already marked an invoice sent leaves it
              issued with no payment, so the invoice is put back to draft. Say
              so — the operator would otherwise wonder why its status moved. */}
          {(result.reverted_to_draft || []).map((r) => (
            <div key={r.invoice_id} style={S.failLine}>
              {r.ok
                ? `Invoice ${r.invoice_id} put back to draft — nothing was half-applied.`
                : `⚠ Invoice ${r.invoice_id} is still marked sent with no payment — fix it in Zoho by hand.`}
            </div>
          ))}
        </div>
      )}

      {summary && (
        <div style={S.statRow}>
          <Stat label="Ready" value={summary.high_confidence} tone="green" />
          <Stat label="Needs review" value={summary.needs_review} tone="amber" />
          <Stat label="Blocked" value={summary.blocked} tone="red" />
          <Stat label="Unmatched" value={summary.unmatched} tone="gray" />
          {summary.split_invoices > 0 && (
            <Stat label="Split-paid" value={summary.split_invoices} tone="blue" />
          )}
        </div>
      )}

      {data && (
        <div style={S.accountRow}>
          {data.accounts.map((a) => (
            <span key={a.key} style={S.accountChip}>
              <strong>{a.name}</strong> · {a.inbound_considered} inbound of{" "}
              {a.uncategorized_total} · by {a.matched_by}
              {/* Zoho has no API to trigger a feed refresh, so the next best
                  thing is showing how stale it is — refresh in Zoho, re-scan. */}
              {a.feeds_last_refresh_date ? (
                <span style={S.refreshChip}>
                  feeds synced {a.feeds_last_refresh_date}
                </span>
              ) : (
                <span style={S.refreshChip}>no auto feed</span>
              )}
            </span>
          ))}
        </div>
      )}

      {!data && !scanning && (
        <div style={S.emptyState}>Press “Scan feeds” to look for matches.</div>
      )}

      {data && proposals.length === 0 && (
        <div style={S.emptyState}>No feed line matched an invoiced order.</div>
      )}

      {/* ── Mobile: one card per feed line. A nine-column table cannot be read
             on a phone, and horizontal scrolling hides the checkbox you need. ── */}
      {proposals.length > 0 && isMobile && (
        <div style={S.cardList}>
          {proposals.map((p, idx) => {
            const selectable = isSelectable(p);
            return (
              <div key={p.transaction_id}>
                {isGroupLead(p, idx) && (
                  <div style={S.groupBanner}>
                    {p.split_group.size} payments toward {p.invoice_number}
                  </div>
                )}
                <div
                  style={{
                    ...S.propCard,
                    ...(p.blocked && !selectable ? S.blockedRow : {}),
                  }}
                >
                  <label style={S.cardTop}>
                    <input
                      type="checkbox"
                      style={S.checkbox}
                      checked={selected.has(p.transaction_id) && selectable}
                      onChange={() => toggle(p.transaction_id)}
                      disabled={!selectable || applying}
                    />
                    <span style={S.cardAmount}>{fmtMoney(p.amount)}</span>
                    <span style={S.cardDate}>{p.date}</span>
                  </label>

                  <div style={S.cardMeta}>
                    {p.account_name} · matched on {p.matched_by}{" "}
                    <span style={S.mono}>{p.matched_key}</span>
                  </div>

                  <div style={{ ...S.mono, ...S.cardDesc }}>{p.description}</div>

                  <div style={S.cardSplit}>
                    <div>
                      <div style={S.cardLabel}>Order / Invoice</div>
                      <button style={S.orderLink} onClick={() => showOrder(p.order_id)}>
                        {p.order_id}
                      </button>
                      <div style={S.subtle}>{p.invoice_number}</div>
                      {(p.invoice_items || []).map((li, i) => (
                        <div key={i} style={S.lineItem}>
                          {li.quantity}× {li.name}
                        </div>
                      ))}
                    </div>
                    <div style={{ textAlign: "right" }}>
                      <div style={S.cardLabel}>Outstanding</div>
                      <div style={{ fontWeight: 700 }}>
                        {fmtMoney(
                          p.invoice_balance != null
                            ? p.invoice_balance
                            : p.order_total,
                        )}
                      </div>
                      {p.balance_delta != null &&
                        Math.abs(p.balance_delta) > 1 && (
                          <div style={S.delta}>
                            {p.balance_delta > 0 ? "+" : ""}
                            {fmtMoney(p.balance_delta)}
                          </div>
                        )}
                    </div>
                  </div>

                  <div style={S.cardFoot}>
                    <div style={{ flex: 1 }}>
                      <StateCell p={p} />
                    </div>
                    <button
                      style={S.editBtn}
                      onClick={() =>
                        setEditing({
                          invoiceId: p.invoice_id,
                          paymentAmount: p.amount,
                        })
                      }
                    >
                      Edit invoice
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* ── Desktop: the full table ── */}
      {proposals.length > 0 && !isMobile && (
        <div style={S.tableWrap}>
          <table style={S.table}>
            <thead>
              <tr>
                <th style={{ ...S.th, width: 34 }} />
                <th style={S.th}>Date</th>
                <th style={S.th}>Bank</th>
                <th style={{ ...S.th, textAlign: "right" }}>Credited</th>
                <th style={S.th}>Feed line</th>
                <th style={S.th}>Matched on</th>
                <th style={S.th}>Order / Invoice</th>
                <th style={{ ...S.th, textAlign: "right" }}>Outstanding</th>
                <th style={S.th}>State</th>
                <th style={S.th} />
              </tr>
            </thead>
            <tbody>
              {proposals.map((p, idx) => {
                const selectable = isSelectable(p);
                return (
                  <tr
                    key={p.transaction_id}
                    style={{
                      ...(p.blocked && !selectable ? S.blockedRow : {}),
                      ...(isGroupLead(p, idx) ? S.groupStart : {}),
                    }}
                  >
                    <td style={S.td}>
                      <input
                        type="checkbox"
                        style={S.checkbox}
                        checked={selected.has(p.transaction_id) && selectable}
                        onChange={() => toggle(p.transaction_id)}
                        disabled={!selectable || applying}
                        title={
                          selectable
                            ? "Apply this match"
                            : BLOCK_LABEL[p.blocked] || "Not matchable"
                        }
                      />
                    </td>
                    <td style={S.td}>{p.date}</td>
                    <td style={S.td}>{p.account_name}</td>
                    <td style={{ ...S.td, textAlign: "right", fontWeight: 600 }}>
                      {fmtMoney(p.amount)}
                    </td>
                    <td style={{ ...S.td, ...S.mono, maxWidth: 260 }} title={p.description}>
                      {p.description}
                    </td>
                    <td style={{ ...S.td, ...S.mono }}>
                      <span style={S.keyChip}>{p.matched_by}</span>
                      <div>{p.matched_key}</div>
                    </td>
                    <td style={S.td}>
                      <button style={S.orderLink} onClick={() => showOrder(p.order_id)}>
                        {p.order_id}
                      </button>
                      <div style={S.subtle}>{p.invoice_number}</div>
                      {/* The invoice's own lines, so "is this the right invoice
                          and are the items right?" is answerable from the list
                          without opening the editor. */}
                      {(p.invoice_items || []).map((li, i) => (
                        <div key={i} style={S.lineItem}>
                          {li.quantity}× {li.name}
                          <span style={S.lineAmt}>{fmtMoney(li.amount)}</span>
                        </div>
                      ))}
                    </td>
                    {/* The invoice balance is what Zoho settles against; the
                        order total is only shown when there is no balance. */}
                    <td style={{ ...S.td, textAlign: "right" }}>
                      {fmtMoney(
                        p.invoice_balance != null ? p.invoice_balance : p.order_total,
                      )}
                      {p.balance_delta != null && Math.abs(p.balance_delta) > 1 && (
                        <div style={S.delta}>
                          {p.balance_delta > 0 ? "+" : ""}
                          {fmtMoney(p.balance_delta)}
                        </div>
                      )}
                    </td>
                    <td style={S.td}>
                      <StateCell p={p} />
                    </td>
                    <td style={S.td}>
                      <button
                        style={S.editBtn}
                        onClick={() =>
                          setEditing({
                            invoiceId: p.invoice_id,
                            paymentAmount: p.amount,
                          })
                        }
                        title="View or change this invoice's items and amounts"
                      >
                        Edit
                      </button>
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
          <button
            style={S.linkBtn}
            onClick={() => setShowUnmatched((v) => !v)}
          >
            {showUnmatched ? "▾" : "▸"} {data.unmatched.length} inbound line
            {data.unmatched.length === 1 ? "" : "s"} matched nothing
          </button>

          {showUnmatched && isMobile && (
            <div style={S.cardList}>
              {data.unmatched.map((u) => (
                <div key={u.transaction_id} style={S.propCard}>
                  <div style={S.cardTop}>
                    <span style={S.cardAmount}>{fmtMoney(u.amount)}</span>
                    <span style={S.cardDate}>{u.date}</span>
                  </div>
                  <div style={S.cardMeta}>{u.account}</div>
                  <div style={{ ...S.mono, ...S.cardDesc }}>{u.description}</div>
                  {u.reference_number && (
                    <div style={S.subtle}>ref {u.reference_number}</div>
                  )}
                </div>
              ))}
            </div>
          )}

          {showUnmatched && !isMobile && (
            <div style={S.tableWrap}>
              <table style={S.table}>
                <thead>
                  <tr>
                    <th style={S.th}>Date</th>
                    <th style={S.th}>Account</th>
                    <th style={{ ...S.th, textAlign: "right" }}>Amount</th>
                    <th style={S.th}>Description</th>
                    <th style={S.th}>Reference</th>
                  </tr>
                </thead>
                <tbody>
                  {data.unmatched.map((u) => (
                    <tr key={u.transaction_id}>
                      <td style={S.td}>{u.date}</td>
                      <td style={S.td}>{u.account}</td>
                      <td style={{ ...S.td, textAlign: "right" }}>{fmtMoney(u.amount)}</td>
                      <td style={{ ...S.td, ...S.mono }}>{u.description}</td>
                      <td style={{ ...S.td, ...S.mono }}>{u.reference_number}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {openOrder && (
        <div className="ot-wrap">
          <ToastContainer />
          <OrderLightbox
            order={openOrder.order}
            details={openOrder.details}
            loading={false}
            onClose={() => setOpenOrder(null)}
            onAction={handleOrderAction}
          />
        </div>
      )}

      {editing && (
        <InvoiceEditLightbox
          invoiceId={editing.invoiceId}
          paymentAmount={editing.paymentAmount}
          isMobile={isMobile}
          onClose={() => setEditing(null)}
          // Balances and statuses move when an invoice is edited, so the whole
          // scan is re-run rather than patching one row's numbers by hand.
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
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 8,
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
  sectionMeta: { fontSize: 12, color: "var(--dt-text4)", fontWeight: 500 },
  blurb: { fontSize: 12.5, color: "var(--dt-text3)", margin: "0 0 14px", lineHeight: 1.5 },
  toolbar: { display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginBottom: 12 },
  toolbarMobile: { flexDirection: "column", alignItems: "stretch", gap: 8 },
  btnMobile: { width: "100%", padding: "12px 14px", fontSize: 14 },
  primaryBtn: {
    background: "var(--dt-accent)",
    color: "#fff",
    border: "none",
    borderRadius: 8,
    padding: "8px 14px",
    fontSize: 12.5,
    fontWeight: 700,
    cursor: "pointer",
  },
  secondaryBtn: {
    background: "var(--dt-surface2)",
    color: "var(--dt-text)",
    border: "1px solid var(--dt-border)",
    borderRadius: 8,
    padding: "8px 12px",
    fontSize: 12.5,
    fontWeight: 600,
    cursor: "pointer",
  },
  applyBtn: {
    background: "#0f9d58",
    color: "#fff",
    border: "none",
    borderRadius: 8,
    padding: "8px 14px",
    fontSize: 12.5,
    fontWeight: 700,
    cursor: "pointer",
    marginLeft: "auto",
  },
  disabledBtn: { opacity: 0.45, cursor: "not-allowed" },
  linkBtn: {
    background: "none",
    border: "none",
    color: "var(--dt-accent)",
    fontSize: 12.5,
    fontWeight: 600,
    cursor: "pointer",
    padding: 0,
  },
  checkLabel: {
    display: "inline-flex",
    alignItems: "center",
    gap: 6,
    fontSize: 12.5,
    color: "var(--dt-text3)",
  },
  statRow: { display: "flex", gap: 10, flexWrap: "wrap", margin: "4px 0 12px" },
  stat: {
    border: "1px solid var(--dt-border)",
    borderRadius: 10,
    padding: "8px 14px",
    minWidth: 92,
    background: "var(--dt-surface2)",
  },
  statValue: { fontSize: 18, fontWeight: 800, lineHeight: 1.1 },
  statLabel: { fontSize: 11, color: "var(--dt-text4)", fontWeight: 600, marginTop: 2 },
  tone: {
    green: { color: "#0f9d58" },
    amber: { color: "#b26a00" },
    red: { color: "#c5221f" },
    gray: { color: "var(--dt-text4)" },
    blue: { color: "#2563eb" },
  },
  accountRow: { display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 },
  refreshChip: {
    marginLeft: 6,
    paddingLeft: 6,
    borderLeft: "1px solid var(--dt-border)",
    color: "var(--dt-text4)",
    fontSize: 10.5,
  },
  accountChip: {
    fontSize: 11.5,
    color: "var(--dt-text3)",
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border)",
    borderRadius: 999,
    padding: "4px 10px",
  },
  // ── Mobile cards ──
  cardList: { display: "flex", flexDirection: "column", gap: 10, marginTop: 8 },
  propCard: {
    border: "1px solid var(--dt-border)",
    borderRadius: 12,
    padding: 12,
    background: "var(--dt-surface2)",
  },
  cardTop: {
    display: "flex",
    alignItems: "center",
    gap: 10,
    marginBottom: 6,
    cursor: "pointer",
  },
  cardAmount: { fontSize: 17, fontWeight: 800, color: "var(--dt-text)", flex: 1 },
  cardDate: { fontSize: 11.5, color: "var(--dt-text4)" },
  cardMeta: { fontSize: 11.5, color: "var(--dt-text3)", marginBottom: 4 },
  cardDesc: {
    fontSize: 11,
    color: "var(--dt-text4)",
    marginBottom: 8,
    wordBreak: "break-word",
  },
  cardSplit: {
    display: "flex",
    justifyContent: "space-between",
    gap: 10,
    paddingTop: 8,
    borderTop: "1px solid var(--dt-border)",
  },
  cardLabel: {
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
    letterSpacing: "0.04em",
    color: "var(--dt-text4)",
    marginBottom: 2,
  },
  cardFoot: {
    display: "flex",
    alignItems: "flex-start",
    gap: 10,
    marginTop: 10,
    paddingTop: 8,
    borderTop: "1px solid var(--dt-border)",
  },
  // 20px so it is a real touch target, not a 13px desktop checkbox.
  checkbox: { width: 20, height: 20, flexShrink: 0, accentColor: "var(--dt-accent)" },
  editBtn: {
    background: "var(--dt-surface)",
    color: "var(--dt-accent)",
    border: "1px solid var(--dt-border)",
    borderRadius: 8,
    padding: "8px 12px",
    fontSize: 12.5,
    fontWeight: 700,
    cursor: "pointer",
    whiteSpace: "nowrap",
    flexShrink: 0,
  },
  groupBanner: {
    fontSize: 11,
    fontWeight: 700,
    color: "var(--dt-accent)",
    padding: "2px 4px 6px",
  },
  groupStart: { borderTop: "2px solid var(--dt-accent)" },
  tableWrap: { overflowX: "auto", marginTop: 8 },
  table: { width: "100%", borderCollapse: "collapse", fontSize: 12.5 },
  th: {
    textAlign: "left",
    padding: "8px 10px",
    fontSize: 11,
    fontWeight: 700,
    color: "var(--dt-text4)",
    textTransform: "uppercase",
    letterSpacing: "0.04em",
    borderBottom: "1px solid var(--dt-border)",
    whiteSpace: "nowrap",
  },
  td: {
    padding: "9px 10px",
    borderBottom: "1px solid var(--dt-border)",
    color: "var(--dt-text)",
    verticalAlign: "top",
  },
  blockedRow: { opacity: 0.55 },
  mono: { fontFamily: "'DM Mono', monospace", fontSize: 11.5, wordBreak: "break-word" },
  orderLink: {
    background: "none",
    border: "none",
    padding: 0,
    cursor: "pointer",
    color: "var(--dt-accent)",
    textDecoration: "underline",
    fontFamily: "'DM Mono', monospace",
    fontSize: 11.5,
    textAlign: "left",
  },
  subtle: { fontSize: 11, color: "var(--dt-text4)", marginTop: 2 },
  lineItem: {
    fontSize: 10.5, color: "var(--dt-text3)", marginTop: 3, maxWidth: 260,
    display: "flex", justifyContent: "space-between", gap: 8,
    borderTop: "1px dotted var(--dt-border)", paddingTop: 2,
  },
  lineAmt: { color: "var(--dt-text4)", whiteSpace: "nowrap" },
  delta: { fontSize: 11, color: "#b26a00", marginTop: 2 },
  note: { fontSize: 10.5, color: "var(--dt-text4)", marginTop: 3, maxWidth: 220 },
  keyChip: {
    fontSize: 9.5,
    fontWeight: 700,
    textTransform: "uppercase",
    color: "var(--dt-text4)",
    letterSpacing: "0.05em",
  },
  pill: {
    display: "inline-block",
    fontSize: 10.5,
    fontWeight: 700,
    borderRadius: 999,
    padding: "2px 8px",
    whiteSpace: "nowrap",
  },
  pillGreen: { background: "rgba(15,157,88,0.13)", color: "#0f9d58" },
  pillAmber: { background: "rgba(178,106,0,0.13)", color: "#b26a00" },
  pillRed: { background: "rgba(197,34,31,0.12)", color: "#c5221f" },
  pillBlue: { background: "rgba(37,99,235,0.13)", color: "#2563eb" },
  emptyState: {
    padding: "22px 6px",
    textAlign: "center",
    color: "var(--dt-text4)",
    fontSize: 12.5,
  },
  errorBox: {
    background: "rgba(197,34,31,0.1)",
    color: "#c5221f",
    border: "1px solid rgba(197,34,31,0.25)",
    borderRadius: 8,
    padding: "8px 12px",
    fontSize: 12.5,
    marginBottom: 10,
  },
  warnBox: {
    background: "rgba(178,106,0,0.1)",
    color: "#b26a00",
    border: "1px solid rgba(178,106,0,0.25)",
    borderRadius: 8,
    padding: "8px 12px",
    fontSize: 12.5,
    marginBottom: 10,
  },
  okBox: {
    background: "rgba(15,157,88,0.1)",
    color: "#0f9d58",
    border: "1px solid rgba(15,157,88,0.25)",
    borderRadius: 8,
    padding: "8px 12px",
    fontSize: 12.5,
    marginBottom: 10,
  },
  failLine: { fontSize: 11.5, marginTop: 4, opacity: 0.9 },
};
