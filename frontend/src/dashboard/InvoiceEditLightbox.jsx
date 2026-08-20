// Edit a Zoho invoice's lines from a reconciliation row.
//
// Reconciliation is where wrong invoices surface — the wrong item, or a total
// that does not match what actually landed in the bank. Rather than sending
// staff into Zoho and back, this edits the invoice in place and shows the
// payment being reconciled alongside, so "make these agree" is one screen.
//
// AMOUNTS ARE GROSS. Zoho stores `rate` net of GST with tax as a separate
// per-line percentage, but staff think in the figure the customer paid. The API
// converts using each line's own tax rate, so an IGST18 line and an untaxed one
// both behave correctly.
//
// This edits the Zoho invoice only — it does not touch the order.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import api from "../api/axiosInstance";

const fmtMoney = (n) =>
  `₹${Number(n || 0).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;

let keySeq = 0;
const nextKey = () => `line-${++keySeq}`;

export default function InvoiceEditLightbox({
  invoiceId,
  paymentAmount,
  onClose,
  onSaved,
  isMobile,
}) {
  const [invoice, setInvoice] = useState(null);
  const [lines, setLines] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const [itemQuery, setItemQuery] = useState("");
  const [itemOptions, setItemOptions] = useState([]);
  const [itemsLoading, setItemsLoading] = useState(false);
  const searchTimer = useRef(null);

  // ── Load the invoice ──
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError("");
      try {
        const res = await api.get(`/zoho/invoice-lines/${invoiceId}`);
        if (cancelled) return;
        setInvoice(res.data);
        setLines(
          (res.data.line_items || []).map((li) => ({
            key: nextKey(),
            line_item_id: li.line_item_id,
            item_id: li.item_id,
            name: li.name,
            description: li.description,
            quantity: String(li.quantity ?? 1),
            amount: String(li.amount ?? 0),
            tax_percentage: li.tax_percentage,
          })),
        );
      } catch (err) {
        if (!cancelled) setError(readError(err, "Could not load the invoice."));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [invoiceId]);

  // ── Item search, debounced ──
  const searchItems = useCallback(async (q) => {
    setItemsLoading(true);
    try {
      const res = await api.get("/zoho/items", { params: { search: q } });
      setItemOptions(res.data.items || []);
    } catch {
      setItemOptions([]);
    } finally {
      setItemsLoading(false);
    }
  }, []);

  useEffect(() => {
    searchItems("");
  }, [searchItems]);

  useEffect(() => {
    if (searchTimer.current) clearTimeout(searchTimer.current);
    searchTimer.current = setTimeout(() => searchItems(itemQuery), 350);
    return () => clearTimeout(searchTimer.current);
  }, [itemQuery, searchItems]);

  // The item currently on a line may not be in the search results, and a select
  // whose value is missing from its options silently shows blank — so every
  // line's own item is always merged into its option list.
  const optionsFor = (line) => {
    const opts = [...itemOptions];
    if (line.item_id && !opts.some((o) => o.item_id === line.item_id)) {
      opts.unshift({
        item_id: line.item_id,
        name: line.name || "(current item)",
        sku: null,
      });
    }
    return opts;
  };

  const patch = (key, changes) =>
    setLines((prev) =>
      prev.map((l) => (l.key === key ? { ...l, ...changes } : l)),
    );

  const total = useMemo(
    () => lines.reduce((sum, l) => sum + (parseFloat(l.amount) || 0), 0),
    [lines],
  );

  const paymentDelta =
    paymentAmount != null ? Number((paymentAmount - total).toFixed(2)) : null;

  const addLine = () =>
    setLines((prev) => [
      ...prev,
      {
        key: nextKey(),
        line_item_id: null,
        item_id: itemOptions[0]?.item_id || "",
        name: itemOptions[0]?.name || "",
        quantity: "1",
        amount: "0",
      },
    ]);

  const removeLine = (key) =>
    setLines((prev) => prev.filter((l) => l.key !== key));

  const save = async () => {
    const bad = lines.find(
      (l) => !l.item_id || !(parseFloat(l.quantity) > 0),
    );
    if (bad) {
      setError("Every line needs an item and a quantity above zero.");
      return;
    }

    setSaving(true);
    setError("");
    try {
      const res = await api.put(`/zoho/invoice-lines/${invoiceId}`, {
        line_items: lines.map((l) => ({
          line_item_id: l.line_item_id || null,
          item_id: l.item_id,
          // Zoho keeps the line's existing name unless one is sent, so without
          // this a changed item left the old product printed on the invoice.
          name: l.name || null,
          quantity: parseFloat(l.quantity),
          amount: parseFloat(l.amount) || 0,
          description: l.description ?? null,
        })),
      });
      setInvoice(res.data);
      onSaved?.();
      onClose?.();
    } catch (err) {
      setError(readError(err, "Could not save the invoice."));
    } finally {
      setSaving(false);
    }
  };

  const sheetStyle = isMobile ? { ...S.sheet, ...S.sheetMobile } : S.sheet;
  const locked = invoice && !invoice.editable;

  return (
    <div
      style={S.overlay}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <div style={sheetStyle} role="dialog" aria-modal="true" aria-label="Edit invoice">
        <div style={S.sheetHead}>
          <div style={{ minWidth: 0 }}>
            <div style={S.sheetTitle}>
              {invoice ? invoice.invoice_number : "Invoice"}
            </div>
            <div style={S.sheetSub}>
              {invoice?.customer_name && <span>{invoice.customer_name}</span>}
              {invoice?.reference_number && (
                <span style={S.mono}>{invoice.reference_number}</span>
              )}
              {invoice?.status && <span style={S.statusChip}>{invoice.status}</span>}
            </div>
          </div>
          <button style={S.closeBtn} onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>

        <div style={S.sheetBody}>
          {loading ? (
            <div style={S.empty}>Loading invoice…</div>
          ) : (
            <>
              {locked && (
                <div style={S.warnBox}>{invoice.uneditable_reason}</div>
              )}
              {!locked && invoice?.partially_paid && (
                <div style={S.warnBox}>
                  This invoice is partly paid. Zoho will reject a total below what
                  has already been settled.
                </div>
              )}
              {error && <div style={S.errorBox}>{error}</div>}

              <p style={S.hint}>
                Amounts are GST inclusive — the figure the customer pays. Editing
                here changes the Zoho invoice, not the order.
              </p>

              <input
                style={S.search}
                placeholder="Search Zoho items to pick from…"
                value={itemQuery}
                onChange={(e) => setItemQuery(e.target.value)}
                disabled={locked}
              />
              {itemsLoading && <div style={S.searching}>Searching…</div>}

              {lines.map((line, idx) => (
                <div key={line.key} style={S.lineCard}>
                  <div style={S.lineHead}>
                    <span style={S.lineNum}>Line {idx + 1}</span>
                    {lines.length > 1 && !locked && (
                      <button
                        style={S.removeBtn}
                        onClick={() => removeLine(line.key)}
                      >
                        Remove
                      </button>
                    )}
                  </div>

                  <label style={S.label}>Item</label>
                  <select
                    style={S.select}
                    value={line.item_id}
                    disabled={locked}
                    onChange={(e) => {
                      const picked = optionsFor(line).find(
                        (o) => o.item_id === e.target.value,
                      );
                      patch(line.key, {
                        item_id: e.target.value,
                        name: picked?.name || line.name,
                        // The description was written for the product being
                        // replaced — it names it and carries ITS serial
                        // numbers, so it must not ride along onto a different
                        // item. It is not editable here, so drop it.
                        ...(e.target.value !== line.item_id
                          ? { description: "" }
                          : {}),
                      });
                    }}
                  >
                    {optionsFor(line).map((o) => (
                      <option key={o.item_id} value={o.item_id}>
                        {o.name}
                        {o.sku ? ` · ${o.sku}` : ""}
                      </option>
                    ))}
                  </select>

                  <div style={S.fieldRow}>
                    <div style={S.field}>
                      <label style={S.label}>Qty</label>
                      <input
                        style={S.input}
                        type="number"
                        inputMode="decimal"
                        min="0"
                        step="1"
                        value={line.quantity}
                        disabled={locked}
                        onChange={(e) =>
                          patch(line.key, { quantity: e.target.value })
                        }
                      />
                    </div>
                    <div style={{ ...S.field, flex: 2 }}>
                      <label style={S.label}>
                        Amount incl. GST
                        {line.tax_percentage ? ` (${line.tax_percentage}%)` : ""}
                      </label>
                      <input
                        style={S.input}
                        type="number"
                        inputMode="decimal"
                        min="0"
                        step="0.01"
                        value={line.amount}
                        disabled={locked}
                        onChange={(e) =>
                          patch(line.key, { amount: e.target.value })
                        }
                      />
                    </div>
                  </div>
                </div>
              ))}

              {!locked && (
                <button style={S.addBtn} onClick={addLine}>
                  + Add line
                </button>
              )}
            </>
          )}
        </div>

        <div style={S.sheetFoot}>
          <div style={S.totals}>
            <div style={S.totalRow}>
              <span>Invoice total</span>
              <strong>{fmtMoney(total)}</strong>
            </div>
            {paymentAmount != null && (
              <>
                <div style={S.totalRow}>
                  <span>Payment received</span>
                  <strong>{fmtMoney(paymentAmount)}</strong>
                </div>
                <div
                  style={{
                    ...S.totalRow,
                    ...(Math.abs(paymentDelta) <= 1 ? S.matched : S.mismatched),
                  }}
                >
                  <span>
                    {Math.abs(paymentDelta) <= 1
                      ? "Matches the payment"
                      : paymentDelta > 0
                        ? "Payment exceeds invoice by"
                        : "Invoice exceeds payment by"}
                  </span>
                  <strong>
                    {Math.abs(paymentDelta) <= 1 ? "✓" : fmtMoney(Math.abs(paymentDelta))}
                  </strong>
                </div>
              </>
            )}
          </div>

          <div style={S.actions}>
            <button style={S.cancelBtn} onClick={onClose} disabled={saving}>
              Cancel
            </button>
            <button
              style={{ ...S.saveBtn, ...(locked || saving ? S.disabled : {}) }}
              onClick={save}
              disabled={locked || saving || loading}
            >
              {saving ? "Saving…" : "Save to Zoho"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function readError(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.message) return detail.message;
  return fallback;
}

// Every input and select carries an explicit 16px font size, below which iOS
// zooms the page on focus. src/mobileInputZoom.js now enforces this app-wide
// with !important, which does outrank these inline styles — this stays as the
// local, self-evident default rather than relying on a global rule.
const INPUT_BASE = {
  width: "100%",
  fontSize: 16,
  padding: "10px 12px",
  borderRadius: 8,
  border: "1px solid var(--dt-border)",
  background: "var(--dt-surface)",
  color: "var(--dt-text)",
  boxSizing: "border-box",
};

const S = {
  overlay: {
    position: "fixed",
    inset: 0,
    background: "rgba(8,12,20,0.55)",
    backdropFilter: "blur(2px)",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    padding: 12,
    zIndex: 1200,
  },
  sheet: {
    width: "100%",
    maxWidth: 560,
    maxHeight: "90vh",
    display: "flex",
    flexDirection: "column",
    background: "var(--dt-surface)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    boxShadow: "0 24px 60px -20px rgba(8,12,20,0.6)",
    overflow: "hidden",
  },
  sheetMobile: {
    maxWidth: "none",
    maxHeight: "100dvh",
    height: "100dvh",
    borderRadius: 0,
    border: "none",
  },
  sheetHead: {
    display: "flex",
    alignItems: "flex-start",
    justifyContent: "space-between",
    gap: 10,
    padding: "16px 16px 12px",
    borderBottom: "1px solid var(--dt-border2)",
  },
  sheetTitle: { fontSize: 15, fontWeight: 800, color: "var(--dt-text)", lineHeight: 1.3 },
  sheetSub: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    marginTop: 5,
    fontSize: 11.5,
    color: "var(--dt-text4)",
    flexWrap: "wrap",
  },
  statusChip: {
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border)",
    borderRadius: 999,
    padding: "1px 8px",
    fontWeight: 700,
    textTransform: "uppercase",
    fontSize: 10,
  },
  mono: { fontFamily: "'DM Mono', monospace" },
  closeBtn: {
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface)",
    color: "var(--dt-text3)",
    borderRadius: 8,
    width: 34,
    height: 34,
    fontSize: 15,
    cursor: "pointer",
    flexShrink: 0,
  },
  sheetBody: { padding: "14px 16px", overflowY: "auto", flex: 1 },
  hint: { fontSize: 12, color: "var(--dt-text4)", margin: "0 0 12px", lineHeight: 1.5 },
  search: { ...INPUT_BASE, marginBottom: 6 },
  searching: { fontSize: 11.5, color: "var(--dt-text4)", marginBottom: 8 },
  lineCard: {
    border: "1px solid var(--dt-border)",
    borderRadius: 12,
    padding: 12,
    marginBottom: 10,
    background: "var(--dt-surface2)",
  },
  lineHead: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 8,
  },
  lineNum: {
    fontSize: 10.5,
    fontWeight: 700,
    textTransform: "uppercase",
    letterSpacing: "0.05em",
    color: "var(--dt-text4)",
  },
  removeBtn: {
    background: "none",
    border: "none",
    color: "#c5221f",
    fontSize: 12,
    fontWeight: 600,
    cursor: "pointer",
    padding: 0,
  },
  label: {
    display: "block",
    fontSize: 11,
    fontWeight: 700,
    color: "var(--dt-text4)",
    marginBottom: 4,
    marginTop: 8,
  },
  select: { ...INPUT_BASE, appearance: "auto" },
  input: INPUT_BASE,
  fieldRow: { display: "flex", gap: 10 },
  field: { flex: 1, minWidth: 0 },
  addBtn: {
    width: "100%",
    padding: "10px 12px",
    fontSize: 13,
    fontWeight: 700,
    borderRadius: 8,
    border: "1px dashed var(--dt-border)",
    background: "none",
    color: "var(--dt-accent)",
    cursor: "pointer",
  },
  sheetFoot: {
    borderTop: "1px solid var(--dt-border2)",
    padding: "12px 16px",
    background: "var(--dt-surface)",
  },
  totals: { marginBottom: 10 },
  totalRow: {
    display: "flex",
    justifyContent: "space-between",
    fontSize: 12.5,
    color: "var(--dt-text3)",
    padding: "3px 0",
  },
  matched: { color: "#0f9d58", fontWeight: 700 },
  mismatched: { color: "#b26a00", fontWeight: 700 },
  actions: { display: "flex", gap: 10 },
  cancelBtn: {
    flex: 1,
    padding: "11px 14px",
    fontSize: 13.5,
    fontWeight: 700,
    borderRadius: 8,
    border: "1px solid var(--dt-border)",
    background: "var(--dt-surface2)",
    color: "var(--dt-text)",
    cursor: "pointer",
  },
  saveBtn: {
    flex: 2,
    padding: "11px 14px",
    fontSize: 13.5,
    fontWeight: 700,
    borderRadius: 8,
    border: "none",
    background: "var(--dt-accent)",
    color: "#fff",
    cursor: "pointer",
  },
  disabled: { opacity: 0.45, cursor: "not-allowed" },
  empty: { padding: "26px 6px", textAlign: "center", color: "var(--dt-text4)", fontSize: 13 },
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
};
