/* ─── Bulk orders ─────────────────────────────────────────────────────────────
   Two tabs behind one page:

     Upload    a dispatch sheet is parsed server-side into drafts, shown in an
               editable review grid, and only becomes real orders when the admin
               presses Create. Nothing is written before that.
     Batch     everything after confirmation, in BulkBatchWorkspace: serial
               numbers, courier choice, the push, slips, batch invoice number
               and the export.

   Rows the parser could not fully resolve arrive with an `issues` list and are
   excluded from the batch until they are fixed or explicitly skipped — an
   unmatched product would otherwise become an order with a missing line.
   ───────────────────────────────────────────────────────────────────────────── */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import api from "../../api/axiosInstance";
import { injectFormStyles } from "../forms/styles";
// Two stylesheets on purpose: the form controls come from forms/styles, the
// toast container from the orders stylesheet. Both injections are idempotent.
import { injectStyles } from "./styles";
import { ToastContainer, toast } from "./ToastSystem";
import { fmtCurrency } from "./helpers";
import BulkBatchWorkspace from "./BulkBatchWorkspace";

const money = (n) => Number(n || 0).toFixed(2);

const oneLine = (v) => String(v || "").replace(/\s+/g, " ").trim();

/* Mirrors customer_name_for() in routes/bulk_orders.py — the consignee with the
   batch's party appended, which is what gets stored as the customer name.
   Shown live under each consignee so the reviewer sees the real name before
   committing, not after. The server composes it again; this is only the preview. */
function composedName(consignee, party) {
  const name = oneLine(consignee);
  const p = oneLine(party);
  if (!p || name.toLowerCase().endsWith(p.toLowerCase())) return name.slice(0, 150);
  return `${name} ${p}`.slice(0, 150);
}

/* Mirrors remarks_for() — PO number, PO date and the row's KO/bank code. */
function composedRemarks(poNumber, poDate, koCode) {
  return [
    oneLine(poNumber) && `PO ${oneLine(poNumber)}`,
    oneLine(poDate),
    oneLine(koCode) && `KO: ${oneLine(koCode)}`,
  ]
    .filter(Boolean)
    .join(" | ")
    .slice(0, 255);
}

function errText(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => d.msg).join(" · ");
  return err?.message || fallback;
}

/* What still stops this row from becoming an order.

   Derived on every render rather than stored, so fixing a field clears its
   message immediately and the message never goes stale against the row it
   describes. Mirrors the checks _create_one() runs server-side — the server is
   still the gate; this only decides what the reviewer sees and can submit. */
function draftIssues(draft) {
  const issues = [];
  if (!String(draft.name || "").trim()) issues.push("Consignee name is blank");
  if (String(draft.mobile || "").length !== 10) issues.push("Mobile must be 10 digits");
  if (!String(draft.address_line || "").trim()) issues.push("Address is blank");
  if (String(draft.pincode || "").length !== 6) issues.push("Pincode must be 6 digits");
  if (!draft.state_id) issues.push(`State “${draft.state_name || "—"}” not matched`);
  draft.items
    .filter((i) => !i.product_id)
    .forEach((i) => issues.push(`No product for “${i.raw_name}”`));
  if (!draft.items.some((i) => i.product_id)) issues.push("No items on this row");
  draft.items
    .filter((i) => i.product_id && (i.unit_price === "" || i.unit_price == null))
    .forEach((i) => issues.push(`No rate for “${i.product_name || i.raw_name}”`));
  return issues;
}

/* The above, plus what can only be seen across rows.
 *
 * offline_customer.mobile is UNIQUE, so two rows carrying the same number are
 * one customer — and committing both would give that customer two orders out of
 * one batch. Dispatch sheets do produce this: a fallback number gets pasted onto
 * several consignees, and only one of them owns it.
 *
 * Flagged rather than silently merged or silently dropped. Both consignees have
 * a real parcel to ship, so the fix is to correct the number in the grid (which
 * clears the flag), not to lose one of them.
 *
 * None of that applies once a master customer is chosen: nothing is looked up
 * by mobile then, so a number repeated down the whole sheet is the expected
 * shape rather than a collision. */
function rowIssues(draft, allDrafts, hasMaster) {
  const issues = draftIssues(draft);
  const mobile = oneLine(draft.mobile);
  if (mobile.length === 10 && !hasMaster) {
    const others = allDrafts.filter(
      (d) => d !== draft && oneLine(d.mobile) === mobile,
    );
    if (others.length) {
      issues.push(
        `Mobile ${mobile} is also on row ${others.map((o) => o.row).join(", ")}` +
          " — one customer cannot take two orders in a batch",
      );
    }
  }
  return issues;
}

const draftBlocked = (draft) => draftIssues(draft).length > 0;

/* ═══════════════════════ Review grid ═══════════════════════════════════════ */
function ReviewRow({
  draft, index, products, states, party, poNumber, poDate, issues, onChange, onToggle,
}) {
  const set = (patch) => onChange(index, { ...draft, ...patch });
  const setItem = (i, patch) =>
    set({ items: draft.items.map((it, n) => (n === i ? { ...it, ...patch } : it)) });
  // A sheet line that names something we do not sell (packaging, a freebie, a
  // typo) used to block the whole consignee. Drop the line, keep the dispatch.
  const removeItem = (i) => set({ items: draft.items.filter((_, n) => n !== i) });

  const computed = draft.items.reduce(
    (sum, it) => sum + Number(it.unit_price || 0) * Number(it.qty || 0),
    0,
  );
  const blocked = issues.length > 0;
  const mismatch = draft.amount > 0 && Math.abs(computed - draft.amount) > 1;

  return (
    <tr
      style={{
        background: draft.skip ? "var(--f-surface2, #f6f7f9)" : "transparent",
        opacity: draft.skip ? 0.5 : 1,
        borderBottom: "1px solid var(--f-border, #e5e7eb)",
      }}
    >
      <td style={{ padding: 6, verticalAlign: "top", textAlign: "center" }}>
        <input
          type="checkbox"
          // Blocked wins over the stored skip flag: a cross-row problem (a
          // duplicate mobile) can appear after parse, and a ticked box on a row
          // the commit will drop is a lie.
          checked={!draft.skip && !blocked}
          disabled={blocked}
          onChange={() => onToggle(index)}
          title={blocked ? "Fix the highlighted fields to include this row" : "Include in batch"}
        />
        <div style={{ fontSize: 10, color: "var(--f-ink3,#98a2b3)", marginTop: 2 }}>
          {draft.row}
        </div>
      </td>

      <td style={{ padding: 6, verticalAlign: "top", minWidth: 190 }}>
        <input
          className="f-input"
          style={{ marginBottom: 4 }}
          value={draft.name}
          onChange={(e) => set({ name: e.target.value })}
          placeholder="Consignee name"
        />
        <input
          className={`f-input mono ${String(draft.mobile).length === 10 ? "" : "error"}`}
          value={draft.mobile}
          maxLength={10}
          onChange={(e) => set({ mobile: e.target.value.replace(/\D/g, "") })}
          placeholder="10-digit mobile"
        />
        <div
          style={{ fontSize: 10.5, marginTop: 3, color: "var(--f-accent,#007a64)" }}
          title="Saved as the customer name"
        >
          → {composedName(draft.name, party) || "—"}
        </div>
      </td>

      <td style={{ padding: 6, verticalAlign: "top", minWidth: 260 }}>
        <textarea
          className="f-textarea"
          rows={2}
          style={{ marginBottom: 4 }}
          value={draft.address_line}
          onChange={(e) => set({ address_line: e.target.value })}
          placeholder="Address"
        />
        <div style={{ display: "flex", gap: 4 }}>
          <input
            className="f-input"
            style={{ flex: 1 }}
            value={draft.city}
            onChange={(e) => set({ city: e.target.value })}
            placeholder="City"
          />
          <select
            className={`f-select ${draft.state_id ? "" : "error"}`}
            style={{ flex: 1 }}
            value={draft.state_id ?? ""}
            onChange={(e) =>
              set({ state_id: e.target.value ? Number(e.target.value) : null })
            }
          >
            <option value="">{draft.state_name || "Select state"}</option>
            {states.map((s) => (
              <option key={s.state_id} value={s.state_id}>
                {s.name}
              </option>
            ))}
          </select>
          <input
            className={`f-input mono ${String(draft.pincode).length === 6 ? "" : "error"}`}
            style={{ width: 78 }}
            maxLength={6}
            value={draft.pincode}
            onChange={(e) => set({ pincode: e.target.value.replace(/\D/g, "") })}
            placeholder="Pincode"
          />
        </div>
        {/* Never block a row, but both print in the slip's To block, so a bad
            parse here has to be fixable in the same place as everything else. */}
        <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
          <input
            className="f-input"
            style={{ flex: 1 }}
            value={draft.locality || ""}
            onChange={(e) => set({ locality: e.target.value })}
            placeholder="Post office / locality"
          />
          <input
            className="f-input"
            style={{ flex: 1 }}
            value={draft.landmark || ""}
            onChange={(e) => set({ landmark: e.target.value })}
            placeholder="Landmark"
          />
        </div>
      </td>

      <td style={{ padding: 6, verticalAlign: "top", minWidth: 320 }}>
        {draft.items.map((item, i) => (
          <div key={i} style={{ marginBottom: 6 }}>
          <div style={{ display: "flex", gap: 4 }}>
            <select
              className={`f-select ${item.product_id ? "" : "error"}`}
              style={{ flex: 1, minWidth: 0 }}
              value={item.product_id ?? ""}
              onChange={(e) => {
                const id = e.target.value ? Number(e.target.value) : null;
                const picked = products.find((p) => p.id === id);
                setItem(i, { product_id: id, product_name: picked?.name || "" });
              }}
              title={`Sheet says: ${item.raw_name}`}
            >
              {/* The sheet's own wording stays visible as the empty option, so a
                  line that needs a decision reads as one instead of looking like
                  a product that happens to be selected. */}
              <option value="">⚠ {item.raw_name}</option>
              {item.suggestions?.length > 0 && (
                <optgroup label="Closest matches">
                  {item.suggestions.map((s) => (
                    <option key={`s-${s.product_id}`} value={s.product_id}>
                      {s.name}
                      {s.sku_id ? ` · ${s.sku_id}` : ""}
                    </option>
                  ))}
                </optgroup>
              )}
              <optgroup label="All products">
                {products.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </optgroup>
            </select>
            <input
              className="f-input mono right"
              style={{ width: 48 }}
              type="number"
              min={1}
              value={item.qty}
              onChange={(e) => setItem(i, { qty: Math.max(1, Number(e.target.value) || 1) })}
              title="Quantity"
            />
            <input
              style={{ width: 78 }}
              type="number"
              min={0}
              step="0.01"
              value={item.unit_price}
              onChange={(e) =>
                setItem(i, { unit_price: e.target.value === "" ? "" : Number(e.target.value) || 0 })
              }
              className={`f-input mono right ${item.unit_price === "" ? "error" : ""}`}
              placeholder="rate"
              title="Unit price"
            />
            <button
              type="button"
              className="f-btn f-btn-danger f-btn-sm"
              style={{ padding: "2px 7px" }}
              onClick={() => removeItem(i)}
              title="Remove this line from the order"
            >
              ✕
            </button>
          </div>
          {/* The sheet's own wording, always shown beside the resolved product.
              Matching is exact-after-normalisation, so a difference here is a
              difference in punctuation or case — but it is the reviewer's only
              way to catch a line that was pointed at the wrong product by hand. */}
          <div
            style={{
              fontSize: 10,
              color: "var(--f-ink3,#98a2b3)",
              fontFamily: "var(--f-mono, monospace)",
              paddingLeft: 2,
              marginTop: 1,
            }}
          >
            sheet: {item.raw_name} × {item.qty}
          </div>
          </div>
        ))}
      </td>

      <td style={{ padding: 6, verticalAlign: "top", width: 130 }}>
        <input
          className="f-input mono right"
          type="number"
          min={0}
          step="0.01"
          value={draft.amount}
          onChange={(e) => set({ amount: Number(e.target.value) || 0 })}
          title="Amount on packet — this becomes the order total"
        />
        <div
          style={{
            fontSize: 10.5,
            marginTop: 3,
            textAlign: "right",
            color: mismatch ? "var(--f-amber,#b45309)" : "var(--f-ink3,#98a2b3)",
          }}
          title="Sum of the item lines above"
        >
          items ₹{money(computed)}
        </div>
      </td>

      <td style={{ padding: 6, verticalAlign: "top", width: 150 }}>
        {issues.length ? (
          <ul style={{ margin: 0, paddingLeft: 14, fontSize: 10.5, color: "var(--f-red,#dc2626)" }}>
            {issues.map((issue, i) => (
              <li key={i}>{issue}</li>
            ))}
          </ul>
        ) : (
          <span style={{ fontSize: 11, color: "var(--f-green,#059669)" }}>✓ ready</span>
        )}
        {!issues.length && mismatch && (
          <div style={{ fontSize: 10.5, color: "var(--f-amber,#b45309)", marginTop: 3 }}>
            item total differs from the packet amount
          </div>
        )}
        <div
          style={{
            fontSize: 10,
            color: "var(--f-ink3,#98a2b3)",
            marginTop: 4,
            fontFamily: "var(--f-mono, monospace)",
          }}
          title="Saved to the order's remarks"
        >
          {composedRemarks(poNumber, poDate, draft.ko_code) || "no remarks"}
        </div>
      </td>
    </tr>
  );
}

/* ═══════════════════════ Template manager ══════════════════════════════════ */
function TemplateModal({ open, templates, onClose, onSaved }) {
  const [editing, setEditing] = useState(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef(null);

  useEffect(() => {
    if (open) setEditing(null);
  }, [open]);

  if (!open) return null;

  const blank = { template_id: null, name: "", logo_url: "", warehouse_address: "" };
  const draft = editing || blank;
  const set = (patch) => setEditing({ ...draft, ...patch });

  const uploadLogo = async (file) => {
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    setBusy(true);
    try {
      const res = await api.post("/bulk-orders/templates/logo", body);
      set({ logo_url: res.data.logo_url });
    } catch (err) {
      toast.error(errText(err, "Logo upload failed"));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const save = async () => {
    if (!draft.name.trim()) return toast.error("Give the template a name");
    setBusy(true);
    try {
      await api.post("/bulk-orders/templates", {
        name: draft.name,
        logo_url: draft.logo_url || null,
        warehouse_address: draft.warehouse_address || null,
      }, { params: draft.template_id ? { template_id: draft.template_id } : {} });
      toast.success("Template saved");
      setEditing(null);
      onSaved();
    } catch (err) {
      toast.error(errText(err, "Could not save template"));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (id) => {
    setBusy(true);
    try {
      await api.delete(`/bulk-orders/templates/${id}`);
      onSaved();
    } catch (err) {
      toast.error(errText(err, "Could not delete template"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="f-modal-overlay" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="f-modal f-modal-lg" style={{ maxWidth: 720 }}>
        <div className="f-modal-head">
          <span style={{ fontSize: 15 }}>🏷️</span>
          <span className="f-modal-title">Slip Templates</span>
          <button className="f-modal-close" onClick={onClose}>✕</button>
        </div>

        <div className="f-modal-body">
          <div className="f-grid-2" style={{ marginBottom: 12 }}>
            <div className="f-field">
              <label className="f-label required">Template name</label>
              <input
                className="f-input"
                value={draft.name}
                onChange={(e) => set({ name: e.target.value })}
                placeholder="e.g. Hardware Dispatch — Delhi WH"
              />
            </div>
            <div className="f-field">
              <label className="f-label">Logo</label>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <input
                  ref={fileRef}
                  type="file"
                  accept="image/*"
                  style={{ fontSize: 12, flex: 1, minWidth: 0 }}
                  onChange={(e) => uploadLogo(e.target.files?.[0])}
                />
                {draft.logo_url && (
                  <img
                    src={draft.logo_url}
                    alt="logo"
                    style={{ height: 34, maxWidth: 90, objectFit: "contain" }}
                  />
                )}
              </div>
            </div>
          </div>

          <div className="f-field" style={{ marginBottom: 12 }}>
            <label className="f-label">Warehouse / From address</label>
            <textarea
              className="f-textarea"
              rows={3}
              value={draft.warehouse_address}
              onChange={(e) => set({ warehouse_address: e.target.value })}
              placeholder={"Company name\nStreet, area\nCity, State — PIN"}
            />
          </div>

          <div style={{ display: "flex", gap: 8, marginBottom: 16 }}>
            <button className="f-btn f-btn-primary f-btn-sm" onClick={save} disabled={busy}>
              {draft.template_id ? "Update template" : "Add template"}
            </button>
            {editing && (
              <button className="f-btn f-btn-secondary f-btn-sm" onClick={() => setEditing(null)}>
                Cancel edit
              </button>
            )}
          </div>

          {templates.length === 0 ? (
            <div className="f-empty" style={{ padding: 14 }}>No templates yet</div>
          ) : (
            templates.map((t) => (
              <div
                key={t.template_id}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  padding: "8px 10px",
                  border: "1px solid var(--f-border,#e5e7eb)",
                  borderRadius: 6,
                  marginBottom: 6,
                }}
              >
                {t.logo_url ? (
                  <img src={t.logo_url} alt="" style={{ height: 28, maxWidth: 70, objectFit: "contain" }} />
                ) : (
                  <span style={{ fontSize: 11, color: "var(--f-ink3,#98a2b3)" }}>no logo</span>
                )}
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 13, fontWeight: 600 }}>{t.name}</div>
                  <div
                    style={{
                      fontSize: 11,
                      color: "var(--f-ink3,#98a2b3)",
                      whiteSpace: "pre-line",
                    }}
                  >
                    {t.warehouse_address || "—"}
                  </div>
                </div>
                <button className="f-btn f-btn-secondary f-btn-sm" onClick={() => setEditing(t)}>
                  Edit
                </button>
                <button
                  className="f-btn f-btn-danger f-btn-sm"
                  onClick={() => remove(t.template_id)}
                  disabled={busy}
                >
                  ✕
                </button>
              </div>
            ))
          )}
        </div>

        <div className="f-modal-foot">
          <button className="f-btn f-btn-secondary" onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  );
}

/* ═══════════════════════ Page ══════════════════════════════════════════════ */
export default function BulkOrdersPage({ onBack, onOrdersCreated }) {
  injectFormStyles();
  injectStyles();

  const [tab, setTab] = useState("upload");
  const [products, setProducts] = useState([]);
  const [states, setStates] = useState([]);

  // Upload tab
  const [drafts, setDrafts] = useState([]);
  const [poNumber, setPoNumber] = useState("");
  const [poDate, setPoDate] = useState("");
  const [party, setParty] = useState("");
  const [knownParties, setKnownParties] = useState([]);
  // Master customer: every consignee in the batch filed under one account,
  // for buyers who put a single contact number on the whole sheet.
  const [masterCustomer, setMasterCustomer] = useState(null);
  const [masterQuery, setMasterQuery] = useState("");
  const [masterResults, setMasterResults] = useState([]);
  const [paymentType, setPaymentType] = useState("cod");
  const [sendWhatsApp, setSendWhatsApp] = useState(false);
  const [parsing, setParsing] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [result, setResult] = useState(null);
  const [estimateNo, setEstimateNo] = useState("");
  const [estimateBusy, setEstimateBusy] = useState(false);
  const fileRef = useRef(null);

  // Batch tab — the workspace owns its own state; the page only picks the batch.
  const [poFilter, setPoFilter] = useState("");
  const [poList, setPoList] = useState([]);
  const [templates, setTemplates] = useState([]);
  const [manageOpen, setManageOpen] = useState(false);

  useEffect(() => {
    api.get("/dropdowns/products/list").then((r) => setProducts(r.data || [])).catch(() => {});
    api
      .get("/states/list")
      .catch(() => api.get("/dropdowns/states/list"))
      .then((r) => setStates(r?.data || []))
      .catch(() => {});
    // Parties from earlier batches — offered back so the same buyer is spelled
    // one way across uploads. Free text either way; this is only a shortlist.
    api.get("/bulk-orders/parties").then((r) => setKnownParties(r.data || [])).catch(() => {});
  }, []);

  const loadTemplates = useCallback(async () => {
    try {
      const res = await api.get("/bulk-orders/templates");
      setTemplates(res.data || []);
    } catch {
      /* the tab still works without templates — the slip just prints unbranded */
    }
  }, []);

  const loadBatches = useCallback(async () => {
    try {
      const res = await api.get("/bulk-orders/po-numbers");
      setPoList(res.data || []);
    } catch (err) {
      toast.error(errText(err, "Could not load batches"));
    }
  }, []);

  useEffect(() => {
    if (tab !== "batch") return;
    loadTemplates();
    loadBatches();
  }, [tab, loadTemplates, loadBatches]);

  /* ── Upload ── */
  const handleFile = async (file) => {
    if (!file) return;
    setParsing(true);
    setResult(null);
    const body = new FormData();
    body.append("file", file);
    try {
      const res = await api.post("/bulk-orders/parse", body);
      const parsed = (res.data.drafts || []).map((d) => ({ ...d, skip: draftBlocked(d) }));
      setDrafts(parsed);
      setPoNumber(res.data.po_number || "");
      setPoDate(res.data.po_date || "");
      const bad = parsed.filter((d) => d.skip).length;
      toast.success(
        bad
          ? `Parsed ${parsed.length} rows — ${bad} need attention before they can be created`
          : `Parsed ${parsed.length} rows, all clean`,
      );
    } catch (err) {
      toast.error(errText(err, "Could not parse that file"));
    } finally {
      setParsing(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  /* The upload format, as a file. Server-built from the parser's own header
     list, so it cannot drift from what /parse accepts. Same blob dance as the
     batch export — the endpoint needs the auth header, so no plain <a href>. */
  const downloadTemplate = async () => {
    try {
      const res = await api.get("/bulk-orders/template", { responseType: "blob" });
      const url = URL.createObjectURL(res.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = "dispatch-sheet-format.xlsx";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(errText(err, "Could not build the format sheet"));
    }
  };

  /* Unit prices from a Zoho estimate, for every line whose product it quotes.
     Only overwrites those lines — the rest, and any later hand edit, stay. */
  const applyEstimateRates = async () => {
    if (!estimateNo.trim()) return toast.error("Enter a Zoho estimate number");
    setEstimateBusy(true);
    try {
      const res = await api.get("/bulk-orders/estimate-rates", {
        params: { number: estimateNo.trim() },
      });
      const rates = res.data.rates || {};
      const hits = drafts.flatMap((d) => d.items).filter((it) => rates[String(it.product_id)] != null).length;
      setDrafts((prev) =>
        prev.map((d) => ({
          ...d,
          // A line the estimate does not quote is left blank, not at the sheet's
          // price, so it reads as "needs a rate" and blocks its row until typed.
          items: d.items.map((it) => ({ ...it, unit_price: rates[String(it.product_id)] ?? "" })),
        })),
      );
      const total = drafts.flatMap((d) => d.items).length;
      toast.success(
        `${res.data.estimate_number}: rates applied to ${hits} line${hits === 1 ? "" : "s"}`,
      );
      if (hits < total)
        toast.warn(`${total - hits} line${total - hits === 1 ? "" : "s"} not on the estimate — rate left blank, type it in`);
      if (res.data.unmatched?.length)
        toast.warn(`Not in our catalogue: ${res.data.unmatched.join(", ")}`);
    } catch (err) {
      toast.error(errText(err, "Could not read that estimate"));
    } finally {
      setEstimateBusy(false);
    }
  };

  const updateDraft = useCallback((index, next) => {
    setDrafts((prev) =>
      prev.map((d, i) =>
        // A row that is still short of something stays out of the batch no
        // matter what the checkbox said; fixing the last field lets the admin
        // tick it back in.
        i === index ? { ...next, skip: draftBlocked(next) ? true : next.skip } : d,
      ),
    );
  }, []);

  const toggleDraft = useCallback((index) => {
    setDrafts((prev) => prev.map((d, i) => (i === index ? { ...d, skip: !d.skip } : d)));
  }, []);

  // Keyed by row so ReviewRow and the commit guard read the same verdict.
  const issuesByRow = useMemo(() => {
    const map = new Map();
    drafts.forEach((d) => map.set(d.row, rowIssues(d, drafts, !!masterCustomer)));
    return map;
  }, [drafts, masterCustomer]);

  const includedDrafts = useMemo(
    () => drafts.filter((d) => !d.skip && !(issuesByRow.get(d.row) || []).length),
    [drafts, issuesByRow],
  );

  /* Offline customers only — a bulk order's orders.offline_customer_id and the
     address rows both point at that table, so an online customer cannot be the
     account these consignees are filed under. */
  const searchMaster = async (q) => {
    setMasterQuery(q);
    if (q.trim().length < 2) return setMasterResults([]);
    try {
      const res = await api.get("/dropdowns/customers/search", {
        params: { q: q.trim(), limit: 25 },
      });
      setMasterResults((res.data || []).filter((c) => c.type === "offline"));
    } catch {
      setMasterResults([]);
    }
  };

  const commit = async () => {
    if (!includedDrafts.length) return toast.error("No rows selected");
    // The party is part of every customer name this batch writes, so it cannot
    // be an afterthought — get it before anything is created, not after.
    if (!oneLine(party)) return toast.error("Enter the party name for this batch");
    setCommitting(true);
    try {
      const res = await api.post("/bulk-orders/commit", {
        po_number: poNumber,
        po_date: poDate,
        party,
        payment_type: paymentType,
        send_whatsapp: sendWhatsApp,
        master_customer_id: masterCustomer?.id ?? null,
        drafts: includedDrafts.map((d) => ({
          row: d.row,
          name: d.name,
          mobile: d.mobile,
          address_line: d.address_line,
          locality: d.locality || "",
          city: d.city || "",
          state_id: d.state_id,
          pincode: d.pincode,
          landmark: d.landmark || "",
          amount: d.amount,
          ko_code: d.ko_code || "",
          items: d.items
            .filter((i) => i.product_id)
            .map((i) => ({
              product_id: i.product_id,
              qty: i.qty,
              unit_price: i.unit_price,
              gst_percent: i.gst_percent,
            })),
        })),
      });
      setResult(res.data);
      // Rows that landed leave the grid; the failures stay so they can be retried.
      const done = new Set(res.data.created.map((c) => c.row));
      const remaining = drafts.filter((d) => !done.has(d.row));
      setDrafts(remaining);
      toast.success(`${res.data.created.length} orders created`);
      if (res.data.failed.length) toast.error(`${res.data.failed.length} rows failed`);
      onOrdersCreated?.();

      // Confirmation hands straight over to the batch workspace — serials,
      // courier, push and export all happen there. Only once the whole sheet is
      // in, so a partial run stays on the review grid with its failures.
      if (res.data.created.length && !remaining.length) {
        setPoFilter(res.data.po_number);
        setTab("batch");
      }
    } catch (err) {
      toast.error(errText(err, "Bulk create failed"));
    } finally {
      setCommitting(false);
    }
  };


  const tabBtn = (id, label) => (
    <button
      className={`f-btn ${tab === id ? "f-btn-primary" : "f-btn-secondary"} f-btn-sm`}
      onClick={() => setTab(id)}
    >
      {label}
    </button>
  );

  return (
    <div style={{ width: "100%", minWidth: 0 }}>
      <ToastContainer />
      <TemplateModal
        open={manageOpen}
        templates={templates}
        onClose={() => setManageOpen(false)}
        onSaved={loadTemplates}
      />

      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          flexWrap: "wrap",
          marginBottom: 14,
        }}
      >
        {onBack && (
          <button className="f-btn f-btn-secondary f-btn-sm" onClick={onBack}>
            ← Back
          </button>
        )}
        <span style={{ fontSize: 16, fontWeight: 600 }}>Bulk Orders</span>
        <div style={{ flex: 1 }} />
        {tab === "batch" && (
          <button
            className="f-btn f-btn-secondary f-btn-sm"
            onClick={() => setManageOpen(true)}
          >
            ⚙ Templates
          </button>
        )}
        {tabBtn("upload", "📥 Upload & Review")}
        {tabBtn("batch", "🚚 Batch Workspace")}
      </div>

      {tab === "upload" ? (
        <div className="f-section">
          <div
            style={{
              display: "flex",
              gap: 10,
              alignItems: "flex-end",
              flexWrap: "wrap",
              marginBottom: 12,
            }}
          >
            <div className="f-field" style={{ flex: "2 1 260px" }}>
              <label className="f-label">Dispatch sheet (.xlsx)</label>
              <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <input
                  ref={fileRef}
                  type="file"
                  accept=".xlsx,.xlsm"
                  disabled={parsing}
                  onChange={(e) => handleFile(e.target.files?.[0])}
                  style={{ fontSize: 12, flex: 1, minWidth: 0 }}
                />
                <button
                  type="button"
                  className="f-btn f-btn-secondary f-btn-sm"
                  onClick={downloadTemplate}
                  style={{ whiteSpace: "nowrap" }}
                  title="Download a blank sheet in the exact format this page reads, with one example row"
                >
                  ⬇ Format
                </button>
              </div>
            </div>
            <div className="f-field" style={{ flex: "2 1 220px" }}>
              <label className="f-label required">Party (this batch)</label>
              <input
                className={`f-input ${oneLine(party) ? "" : "error"}`}
                list="bulk-party-list"
                value={party}
                onChange={(e) => setParty(e.target.value)}
                placeholder="e.g. Vakrangee Limited"
              />
              <datalist id="bulk-party-list">
                {knownParties.map((p) => (
                  <option key={p} value={p} />
                ))}
              </datalist>
            </div>
            <div className="f-field" style={{ flex: "2 1 240px", position: "relative" }}>
              <label className="f-label">Master customer (optional)</label>
              {masterCustomer ? (
                <div
                  style={{
                    display: "flex", alignItems: "center", gap: 8, minHeight: 38,
                    padding: "6px 10px", borderRadius: 6,
                    border: "1px solid var(--f-border,#e5e7eb)",
                    background: "var(--f-accent-lt, rgba(0,122,100,.08))",
                  }}
                >
                  <span style={{ fontSize: 12.5, flex: 1, minWidth: 0 }}>
                    <strong>{masterCustomer.name}</strong>
                    {masterCustomer.mobile ? ` · ${masterCustomer.mobile}` : ""}
                  </span>
                  <button
                    className="f-btn f-btn-secondary f-btn-sm"
                    onClick={() => {
                      setMasterCustomer(null);
                      setMasterQuery("");
                      setMasterResults([]);
                    }}
                  >
                    ✕
                  </button>
                </div>
              ) : (
                <input
                  className="f-input"
                  value={masterQuery}
                  onChange={(e) => searchMaster(e.target.value)}
                  placeholder="Search name or mobile…"
                />
              )}
              {!masterCustomer && masterResults.length > 0 && (
                <div
                  style={{
                    position: "absolute", top: "100%", left: 0, right: 0, zIndex: 20,
                    maxHeight: 220, overflowY: "auto",
                    background: "var(--f-surface,#fff)",
                    border: "1px solid var(--f-border,#e5e7eb)",
                    borderRadius: 6, boxShadow: "0 6px 18px rgba(0,0,0,.10)",
                  }}
                >
                  {masterResults.map((c) => (
                    <div
                      key={c.id}
                      onClick={() => {
                        setMasterCustomer(c);
                        setMasterResults([]);
                      }}
                      style={{ padding: "6px 10px", fontSize: 12.5, cursor: "pointer" }}
                    >
                      {c.name}
                      <span style={{ color: "var(--f-ink3,#98a2b3)" }}>
                        {c.mobile ? ` · ${c.mobile}` : ""}
                      </span>
                    </div>
                  ))}
                </div>
              )}
              <div style={{ fontSize: 10.5, color: "var(--f-ink3,#98a2b3)", marginTop: 3 }}>
                {masterCustomer
                  ? "All rows file under this account; each address keeps its own name and number."
                  : "Leave blank for the usual one-customer-per-mobile behaviour."}
              </div>
            </div>
            <div className="f-field" style={{ flex: "1 1 110px" }}>
              <label className="f-label">PO number</label>
              <input
                className="f-input mono"
                value={poNumber}
                onChange={(e) => setPoNumber(e.target.value)}
                placeholder="074"
              />
            </div>
            <div className="f-field" style={{ flex: "1 1 110px" }}>
              <label className="f-label">PO date</label>
              <input
                className="f-input mono"
                value={poDate}
                onChange={(e) => setPoDate(e.target.value)}
                placeholder="11.08.2026"
              />
            </div>
            <div className="f-field" style={{ flex: "1 1 140px" }}>
              <label className="f-label">Payment</label>
              <select
                className="f-select"
                value={paymentType}
                onChange={(e) => setPaymentType(e.target.value)}
              >
                <option value="cod">Cash on Delivery</option>
                <option value="prepaid">Prepaid</option>
                <option value="credit">Credit</option>
                <option value="upi">UPI</option>
                <option value="pending">Pending</option>
              </select>
            </div>
            <div
              className={`f-check-row ${sendWhatsApp ? "checked" : ""}`}
              style={{ padding: "7px 10px", cursor: "pointer" }}
              onClick={() => setSendWhatsApp((v) => !v)}
              title="Send the order-placed WhatsApp for every order in this batch"
            >
              <div className="f-checkbox">✓</div>
              <span className="f-check-label">WhatsApp</span>
            </div>
          </div>

          {parsing && (
            <div className="f-empty" style={{ padding: 20 }}>
              <span className="f-spinner" /> &nbsp;Reading the sheet…
            </div>
          )}

          {result && (
            <div
              style={{
                border: "1px solid var(--f-border,#e5e7eb)",
                borderRadius: 6,
                padding: "8px 12px",
                marginBottom: 12,
                fontSize: 12.5,
              }}
            >
              <strong>{result.created.length}</strong> orders created
              {result.party ? ` for ${result.party}` : ""}
              {result.po_number ? ` under PO ${result.po_number}` : ""}.
              {result.failed.length > 0 && (
                <ul style={{ margin: "6px 0 0", paddingLeft: 18, color: "var(--f-red,#dc2626)" }}>
                  {result.failed.map((f, i) => (
                    <li key={i}>
                      Row {f.row} ({f.name}): {f.error}
                    </li>
                  ))}
                </ul>
              )}
              {/* Created, but worth knowing: the mobile was already on file
                  under a different name, so the customer record is shared. */}
              {result.created.some((c) => c.note) && (
                <ul style={{ margin: "6px 0 0", paddingLeft: 18, color: "var(--f-amber,#b45309)" }}>
                  {result.created
                    .filter((c) => c.note)
                    .map((c, i) => (
                      <li key={i}>
                        Row {c.row} ({c.name}): {c.note}
                      </li>
                    ))}
                </ul>
              )}
            </div>
          )}

          {drafts.length > 0 && (
            <>
              <div
                style={{ display: "flex", gap: 6, alignItems: "flex-end", marginBottom: 10, flexWrap: "wrap" }}
              >
                <div className="f-field" style={{ flex: "0 1 260px" }}>
                  <label className="f-label">Unit rates from Zoho estimate</label>
                  <input
                    className="f-input mono"
                    value={estimateNo}
                    onChange={(e) => setEstimateNo(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && applyEstimateRates()}
                    placeholder="e.g. EST NO-000767 or 767"
                  />
                </div>
                <button
                  className="f-btn f-btn-secondary f-btn-sm"
                  onClick={applyEstimateRates}
                  disabled={estimateBusy}
                  title="Fill each line's unit price (incl. GST) from the estimate; edit any of them by hand after"
                >
                  {estimateBusy ? <span className="f-spinner" /> : "Apply rates"}
                </button>
              </div>
              <div style={{ overflowX: "auto" }}>
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                  <thead>
                    <tr style={{ textAlign: "left", borderBottom: "2px solid var(--f-border,#e5e7eb)" }}>
                      <th style={{ padding: 6, width: 46 }}>Row</th>
                      <th style={{ padding: 6 }}>Consignee</th>
                      <th style={{ padding: 6 }}>Address</th>
                      <th style={{ padding: 6 }}>Items · qty · unit ₹</th>
                      <th style={{ padding: 6, textAlign: "right" }}>Packet ₹</th>
                      <th style={{ padding: 6 }}>Status &amp; remarks</th>
                    </tr>
                  </thead>
                  <tbody>
                    {drafts.map((draft, index) => (
                      <ReviewRow
                        key={draft.row ?? index}
                        draft={draft}
                        index={index}
                        products={products}
                        states={states}
                        party={party}
                        poNumber={poNumber}
                        poDate={poDate}
                        issues={issuesByRow.get(draft.row) || []}
                        onChange={updateDraft}
                        onToggle={toggleDraft}
                      />
                    ))}
                  </tbody>
                </table>
              </div>

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 12,
                  marginTop: 14,
                  flexWrap: "wrap",
                }}
              >
                <button
                  className="f-btn f-btn-primary"
                  onClick={commit}
                  disabled={committing || includedDrafts.length === 0}
                >
                  {committing ? (
                    <>
                      <span className="f-spinner" /> Creating…
                    </>
                  ) : (
                    `✓ Create ${includedDrafts.length} Orders`
                  )}
                </button>
                <button
                  className="f-btn f-btn-secondary"
                  onClick={() => {
                    setDrafts([]);
                    setResult(null);
                  }}
                  disabled={committing}
                >
                  Discard
                </button>
                <span style={{ fontSize: 12, color: "var(--f-ink3,#98a2b3)" }}>
                  {drafts.length - includedDrafts.length} skipped ·{" "}
                  {fmtCurrency(includedDrafts.reduce((s, d) => s + Number(d.amount || 0), 0))} total
                </span>
              </div>
            </>
          )}
        </div>
      ) : (
        <BulkBatchWorkspace
          poNumber={poFilter}
          onPoChange={setPoFilter}
          poList={poList}
          templates={templates}
          onOrdersChanged={onOrdersCreated}
          onReloadPoList={loadBatches}
        />
      )}
    </div>
  );
}
