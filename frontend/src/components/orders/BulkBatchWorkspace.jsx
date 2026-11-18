/* ─── Batch workspace — everything after the orders exist ─────────────────────
   Two screens. The list is a tile per batch plus a "pending work" panel: what
   is still unpushed and unbilled across every batch, counted per PO and
   expandable to the handful of rows behind each count — the question the
   dispatch desk actually opens this page with. Picking a tile opens the batch.

   The batch itself is one table (one bulk_po) carrying the whole
   post-confirmation workflow: serial numbers in, a dispatch remark per order,
   courier chosen, pushed, slips printed, invoice number stamped, sheet
   exported.

   Courier choice is a batch default with a per-row override, not a per-order
   comparison. Comparing quotes for 50 consignees is 100 external API calls to
   answer a question a dispatch desk has usually already answered by contract —
   and when a pincode turns out not to be serviceable the push fails on that row
   alone, which the operator fixes by flipping that row to the other partner and
   retrying. The per-order compare screen (CourierPushModal) is still there for
   anyone who wants it, from the main orders table.

   Pushing runs one order at a time from the browser against the existing
   /couriers/push endpoint rather than a batch endpoint on the server: 50 courier
   API calls inside one request would sit far past any gateway timeout, and this
   way progress is visible and a partial run is simply resumed.
   ───────────────────────────────────────────────────────────────────────────── */

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import api from "../../api/axiosInstance";
import { toast } from "./ToastSystem";
import { fmtCurrency } from "./helpers";
import { COURIERS, courierTheme } from "./courierTheme";
import { printBulkSlips } from "./bulkSlipHtml";

function errText(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => d.msg || JSON.stringify(d)).join(" · ");
  if (detail && typeof detail === "object") return detail.message || JSON.stringify(detail);
  return err?.message || fallback;
}

/* The states endpoint does not answer in one shape. /states/list is served by
   routes/address_routes.py (registered before routes/states.py, so it wins the
   path) and returns {id, name}; /dropdowns/states/list returns {state_id, name}.
   Reading only s.state_id therefore yielded undefined, React dropped the option's
   value attribute, and the browser substituted the option's TEXT — so the form
   posted state_id: Number("Andhra Pradesh") = NaN and the server answered
   "State is not set". forms/CreateOrderForm.jsx carries the same normaliser for
   the same reason. */
function normaliseStates(raw = []) {
  return (Array.isArray(raw) ? raw : (raw?.data ?? []))
    .map((s) => ({
      state_id: s.state_id ?? s.id ?? s.value ?? null,
      name: s.name ?? s.label ?? s.state_name ?? "",
    }))
    .filter((s) => s.state_id !== null && s.state_id !== undefined && s.name);
}

/* Serial slots are derived from quantity, never stored short: an item for 3
   units always shows 3 boxes so a half-filled order is visible at a glance. */
function slotsFor(item) {
  const filled = item.serials || [];
  return Array.from({ length: item.quantity }, (_, i) => filled[i] || "");
}

/* ─── One order's serial inputs ─────────────────────────────────────────────── */
function SerialEditor({ order, draft, onChange }) {
  const refs = useRef({});

  /* Scanners emit the code then a Return. Treat Enter as "next box" so a whole
     order can be scanned without touching the keyboard, and accept a paste of
     many codes at once by splitting it across the remaining boxes. */
  const handleKey = (event, itemId, index, slotCount) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const next = index + 1 < slotCount ? `${itemId}-${index + 1}` : null;
    if (next) refs.current[next]?.focus();
  };

  const handlePaste = (event, itemId, index, slots) => {
    const text = event.clipboardData?.getData("text") || "";
    const parts = text.split(/[\s,;\n\r\t]+/).filter(Boolean);
    if (parts.length < 2) return;
    event.preventDefault();
    const next = [...slots];
    parts.forEach((part, offset) => {
      if (index + offset < next.length) next[index + offset] = part;
    });
    onChange(itemId, next);
  };

  return (
    <div style={{ padding: "6px 0" }}>
      {order.items.map((item) => {
        const slots = draft[item.item_id] || slotsFor(item);
        const done = slots.filter((s) => s.trim()).length;
        return (
          <div key={item.item_id} style={{ marginBottom: 8 }}>
            <div style={{ fontSize: 11, marginBottom: 3 }}>
              <strong>{item.product_name}</strong>{" "}
              <span style={{ color: "var(--f-ink3,#98a2b3)" }}>
                {item.sku_id ? `· ${item.sku_id} ` : ""}· {done}/{item.quantity}
              </span>
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
              {slots.map((value, index) => (
                <input
                  key={index}
                  ref={(el) => (refs.current[`${item.item_id}-${index}`] = el)}
                  className="f-input mono"
                  style={{ width: 150 }}
                  value={value}
                  placeholder={`#${index + 1}`}
                  onChange={(e) => {
                    const next = [...slots];
                    next[index] = e.target.value;
                    onChange(item.item_id, next);
                  }}
                  onKeyDown={(e) => handleKey(e, item.item_id, index, slots.length)}
                  onPaste={(e) => handlePaste(e, item.item_id, index, slots)}
                />
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/* ─── Add one order the automated sheet commit missed ──────────────────────────
   Goes through the same /bulk-orders/batch/{po}/order endpoint the sheet commit
   itself uses (routes.bulk_orders._create_one) — same validation, same
   offline_customer reuse by mobile, same address/order creation — so the result
   lands in this batch indistinguishable from a row that came off the sheet. */
function blankAddItem() {
  return { product_id: "", qty: 1, unit_price: "", gst_percent: 18 };
}

/* Type to find a product instead of scrolling a select with the whole
   catalogue in it. Filters the list already loaded for this form — no request
   per keystroke — and matches on name or SKU, since the dispatch desk knows
   items by both. */
function ProductPicker({ products, value, onChange }) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const chosen = products.find((p) => String(p.product_id) === String(value));

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const pool = needle
      ? products.filter((p) =>
          `${p.name} ${p.sku_id || ""}`.toLowerCase().includes(needle),
        )
      : products;
    return pool.slice(0, 12);
  }, [products, query]);

  if (chosen) {
    return (
      <div className="bw-pick">
        <div className="bw-pick-chosen">
          <span title={chosen.name}>
            {chosen.name}
            {chosen.sku_id ? <span className="bw-pick-sku"> · {chosen.sku_id}</span> : null}
          </span>
          <button
            type="button"
            className="f-btn f-btn-secondary f-btn-sm"
            onClick={() => {
              onChange("");
              setQuery("");
              setOpen(true);
            }}
            title="Pick a different product"
          >
            ✕
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="bw-pick">
      <input
        className="f-input"
        value={query}
        placeholder="Search product or SKU…"
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        // Blur fires before a click on an option registers, so the list is only
        // torn down on the next tick; the option itself uses onMouseDown.
        onBlur={() => setTimeout(() => setOpen(false), 120)}
      />
      {open && (
        <div className="bw-pick-list">
          {matches.length === 0 ? (
            <div className="bw-pick-opt" style={{ color: "var(--f-ink2)" }}>
              No product matches “{query.trim()}”
            </div>
          ) : (
            matches.map((p) => (
              <div
                key={p.product_id}
                className="bw-pick-opt"
                onMouseDown={() => {
                  onChange(String(p.product_id));
                  setOpen(false);
                }}
              >
                {p.name}
                {p.sku_id ? <div className="bw-pick-sku">{p.sku_id}</div> : null}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}

function AddOrderForm({ poNumber, products, states, onCreated, onClose }) {
  const [form, setForm] = useState({
    name: "", mobile: "", address_line: "", locality: "", city: "",
    state_id: "", pincode: "", landmark: "", amount: "", ko_code: "",
    payment_type: "cod", send_whatsapp: false,
  });
  const [items, setItems] = useState([blankAddItem()]);
  const [saving, setSaving] = useState(false);

  const setField = (key, value) => setForm((f) => ({ ...f, [key]: value }));
  const setItemField = (index, key, value) =>
    setItems((rows) => rows.map((r, i) => (i === index ? { ...r, [key]: value } : r)));

  const submit = async () => {
    if (!form.name.trim()) return toast.error("Consignee name is required");
    const stateId = parseInt(form.state_id, 10);
    if (!Number.isFinite(stateId) || stateId <= 0) return toast.error("Pick a state");
    const draftItems = items
      .filter((r) => r.product_id && Number(r.qty) > 0)
      .map((r) => ({
        product_id: Number(r.product_id),
        qty: Number(r.qty),
        unit_price: parseFloat(r.unit_price) || 0,
        gst_percent: parseFloat(r.gst_percent) || 0,
      }));
    if (!draftItems.length) return toast.error("Add at least one item");

    setSaving(true);
    try {
      const res = await api.post(`/bulk-orders/batch/${encodeURIComponent(poNumber)}/order`, {
        payment_type: form.payment_type,
        send_whatsapp: form.send_whatsapp,
        draft: {
          name: form.name,
          mobile: form.mobile,
          address_line: form.address_line,
          locality: form.locality,
          city: form.city,
          state_id: stateId,
          pincode: form.pincode,
          landmark: form.landmark,
          amount: parseFloat(form.amount) || 0,
          ko_code: form.ko_code,
          items: draftItems,
        },
      });
      toast.success(`Order ${res.data.order_id} created`);
      if (res.data.note) toast.error(res.data.note);
      onCreated?.();
      onClose?.();
    } catch (err) {
      toast.error(errText(err, "Could not create the order"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      style={{
        border: "1px dashed var(--f-border,#e5e7eb)",
        borderRadius: 8,
        padding: 12,
        marginBottom: 10,
      }}
    >
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <div className="f-field" style={{ flex: "1 1 160px" }}>
          <label className="f-label">Consignee name</label>
          <input className="f-input" value={form.name} onChange={(e) => setField("name", e.target.value)} />
        </div>
        <div className="f-field" style={{ flex: "0 1 130px" }}>
          <label className="f-label">Mobile</label>
          <input className="f-input mono" value={form.mobile} onChange={(e) => setField("mobile", e.target.value)} />
        </div>
        <div className="f-field" style={{ flex: "0 1 110px" }}>
          <label className="f-label">DS/KO code</label>
          <input className="f-input" value={form.ko_code} onChange={(e) => setField("ko_code", e.target.value)} />
        </div>
        <div className="f-field" style={{ flex: "0 1 120px" }}>
          <label className="f-label">Packet amount</label>
          <input
            className="f-input mono right"
            placeholder="auto"
            value={form.amount}
            onChange={(e) => setField("amount", e.target.value)}
          />
        </div>
      </div>

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 6 }}>
        <div className="f-field" style={{ flex: "1 1 220px" }}>
          <label className="f-label">Address</label>
          <input
            className="f-input"
            value={form.address_line}
            onChange={(e) => setField("address_line", e.target.value)}
          />
        </div>
        <div className="f-field" style={{ flex: "0 1 140px" }}>
          <label className="f-label">Locality</label>
          <input className="f-input" value={form.locality} onChange={(e) => setField("locality", e.target.value)} />
        </div>
        <div className="f-field" style={{ flex: "0 1 140px" }}>
          <label className="f-label">City</label>
          <input className="f-input" value={form.city} onChange={(e) => setField("city", e.target.value)} />
        </div>
        <div className="f-field" style={{ flex: "0 1 150px" }}>
          <label className="f-label">State</label>
          <select className="f-select" value={form.state_id} onChange={(e) => setField("state_id", e.target.value)}>
            <option value="">Select…</option>
            {states.map((s) => (
              <option key={String(s.state_id)} value={String(s.state_id)}>
                {s.name}
              </option>
            ))}
          </select>
        </div>
        <div className="f-field" style={{ flex: "0 1 90px" }}>
          <label className="f-label">Pincode</label>
          <input className="f-input mono" value={form.pincode} onChange={(e) => setField("pincode", e.target.value)} />
        </div>
        <div className="f-field" style={{ flex: "0 1 140px" }}>
          <label className="f-label">Landmark</label>
          <input className="f-input" value={form.landmark} onChange={(e) => setField("landmark", e.target.value)} />
        </div>
      </div>

      <div style={{ marginTop: 8 }}>
        <div className="f-rail-label" style={{ marginBottom: 4 }}>
          Items
        </div>
        {items.map((row, index) => (
          <div key={index} style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 4 }}>
            <ProductPicker
              products={products}
              value={row.product_id}
              onChange={(id) => setItemField(index, "product_id", id)}
            />
            <input
              className="f-input mono right"
              style={{ width: 56 }}
              type="number"
              min="1"
              value={row.qty}
              onChange={(e) => setItemField(index, "qty", e.target.value)}
              placeholder="Qty"
            />
            <input
              className="f-input mono right"
              style={{ width: 90 }}
              value={row.unit_price}
              onChange={(e) => setItemField(index, "unit_price", e.target.value)}
              placeholder="Unit ₹"
            />
            <input
              className="f-input mono right"
              style={{ width: 56 }}
              value={row.gst_percent}
              onChange={(e) => setItemField(index, "gst_percent", e.target.value)}
              placeholder="GST%"
            />
            <button
              className="f-btn f-btn-secondary f-btn-sm"
              onClick={() => setItems((rows) => rows.filter((_, i) => i !== index))}
              disabled={items.length === 1}
            >
              ✕
            </button>
          </div>
        ))}
        <button
          className="f-btn f-btn-secondary f-btn-sm"
          onClick={() => setItems((rows) => [...rows, blankAddItem()])}
        >
          + Add item
        </button>
      </div>

      <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 10 }}>
        <select
          className="f-select"
          style={{ width: 120 }}
          value={form.payment_type}
          onChange={(e) => setField("payment_type", e.target.value)}
        >
          <option value="cod">COD</option>
          <option value="prepaid">Prepaid</option>
          <option value="credit">Credit</option>
          <option value="upi">UPI</option>
          <option value="pending">Pending</option>
        </select>
        <label style={{ fontSize: 12, display: "flex", gap: 4, alignItems: "center" }}>
          <input
            type="checkbox"
            checked={form.send_whatsapp}
            onChange={(e) => setField("send_whatsapp", e.target.checked)}
          />
          Send WhatsApp
        </label>
        <button className="f-btn f-btn-primary f-btn-sm" onClick={submit} disabled={saving}>
          {saving ? "Creating…" : "Create order"}
        </button>
        <button className="f-btn f-btn-secondary f-btn-sm" onClick={onClose}>
          Cancel
        </button>
      </div>
    </div>
  );
}

/* ─── Batch list ─────────────────────────────────────────────────────────────
   A batch has state worth seeing before it is opened — how much of it is out
   the door, how much is billed — which a dropdown cannot show. One tile per
   bulk_po, two progress bars each. ─────────────────────────────────────────── */
function Bar({ label, n, total }) {
  const pct = total ? Math.round((n / total) * 100) : 0;
  return (
    <div className={`bw-bar${total && n >= total ? " done" : ""}`}>
      <span style={{ width: 42 }}>{label}</span>
      <div className="bw-bar-track">
        <div className="bw-bar-fill" style={{ width: `${pct}%` }} />
      </div>
      <span className="bw-bar-n">
        {n}/{total}
      </span>
    </div>
  );
}

function BatchTiles({ list, onOpen }) {
  if (!list.length) {
    return (
      <div className="f-empty" style={{ padding: 24 }}>
        <div className="f-empty-icon">📦</div>
        No batches for this party yet — upload a sheet on the Upload tab.
      </div>
    );
  }
  return (
    <div className="bw-tiles">
      {list.map((p) => (
        <button
          type="button"
          key={p.bulk_po}
          className="bw-tile"
          onClick={() => onOpen(p.bulk_po)}
          title={`Open batch ${p.bulk_po}`}
        >
          <div className="bw-tile-po">PO {p.bulk_po}</div>
          <div className="bw-tile-party">
            {p.bulk_party || "no party"}
            {p.po_date ? ` · ${p.po_date}` : ""}
          </div>
          <div className="bw-tile-nums">
            <span>
              <b>{p.orders}</b> orders
            </span>
            {p.units ? (
              <span>
                <b>{p.units}</b> units
              </span>
            ) : null}
            <span>
              <b>{fmtCurrency(p.amount || 0)}</b>
            </span>
          </div>
          <div className="bw-tile-bars">
            <Bar label="Pushed" n={p.pushed || 0} total={p.orders} />
            <Bar label="Billed" n={p.invoiced || 0} total={p.orders} />
          </div>
        </button>
      ))}
    </div>
  );
}

/* What the desk still owes, across every batch: not pushed, and not billed.
   Counts up front because that is the daily question; the rows behind them are
   what a finished batch leaves over — two or three stragglers, not a list. */
function PendingPanel({ rows, onOpen }) {
  const [open, setOpen] = useState(() => new Set());
  const toggle = (po) =>
    setOpen((prev) => {
      const next = new Set(prev);
      next.has(po) ? next.delete(po) : next.add(po);
      return next;
    });

  const totalPush = rows.reduce((sum, r) => sum + r.pending_push, 0);
  const totalInvoice = rows.reduce((sum, r) => sum + r.pending_invoice, 0);
  const totalRto = rows.reduce((sum, r) => sum + (r.pending_rto || 0), 0);

  return (
    <div className="bw-card" style={{ marginBottom: 12 }}>
      <div className="bw-card-title" style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <span style={{ marginRight: "auto" }}>Pending work</span>
        {rows.length > 0 && (
          <>
            <span className="bw-chip warn">🚚 {totalPush} to push</span>
            <span className="bw-chip info">🧾 {totalInvoice} to bill</span>
            {totalRto > 0 && <span className="bw-chip bad">↩ {totalRto} RTO</span>}
          </>
        )}
      </div>

      {rows.length === 0 ? (
        <div className="bw-hint ok">✓ Every batch is pushed and billed, with nothing returned.</div>
      ) : (
        rows.map((row) => {
          const isOpen = open.has(row.bulk_po);
          return (
            <Fragment key={row.bulk_po}>
              <div className="bw-pend-row">
                <span className="bw-pend-po">PO {row.bulk_po}</span>
                <span className="bw-pend-party">{row.bulk_party || "no party"}</span>
                {row.pending_push > 0 && (
                  <span className="bw-chip warn">🚚 {row.pending_push}</span>
                )}
                {row.pending_invoice > 0 && (
                  <span className="bw-chip info">🧾 {row.pending_invoice}</span>
                )}
                {row.pending_rto > 0 && <span className="bw-chip bad">↩ {row.pending_rto}</span>}
                <button
                  className="f-btn f-btn-secondary f-btn-sm"
                  onClick={() => toggle(row.bulk_po)}
                  title="Show the orders behind these counts"
                >
                  {isOpen ? "▾ Hide" : "▸ Details"}
                </button>
                <button className="f-btn f-btn-secondary f-btn-sm" onClick={() => onOpen(row.bulk_po)}>
                  Open
                </button>
              </div>
              {isOpen && (
                <div className="bw-pend-detail">
                  {row.orders.length === 0 ? (
                    <div className="bw-hint">
                      Too many pending rows to list here — open the batch to work through them.
                    </div>
                  ) : (
                    row.orders.map((o) => (
                      <div className="bw-pend-line" key={o.order_id}>
                        <span className="mono">{o.order_id}</span>
                        <span style={{ flex: 1, minWidth: 120 }}>
                          {o.customer_name}
                          {o.city ? ` · ${o.city}` : ""}
                        </span>
                        {o.pending_push && <span className="bw-chip warn">not pushed</span>}
                        {o.pending_invoice && <span className="bw-chip info">not billed</span>}
                        {o.rto && (
                          <span className="bw-chip bad" title="Returned — key the re-dispatch AWB to clear">
                            RTO
                          </span>
                        )}
                        {o.bulk_remark ? (
                          <span className="bw-pend-note">“{o.bulk_remark}”</span>
                        ) : null}
                      </div>
                    ))
                  )}
                </div>
              )}
            </Fragment>
          );
        })
      )}
    </div>
  );
}

/* ─── Page ──────────────────────────────────────────────────────────────────── */
export default function BulkBatchWorkspace({
  poNumber,
  onPoChange,
  poList,
  templates = [],
  onOrdersChanged,
  onReloadPoList,
}) {
  const [batch, setBatch] = useState(null);
  // Batch list view
  const [partyFilter, setPartyFilter] = useState("");
  const [pending, setPending] = useState([]);
  // orderId -> unsaved remark text. Absent means "what the server has".
  const [remarkDrafts, setRemarkDrafts] = useState({});
  const [loading, setLoading] = useState(false);
  const [expanded, setExpanded] = useState(() => new Set());
  const [serialDrafts, setSerialDrafts] = useState({}); // orderId -> {itemId: [..]}
  const [rowCourier, setRowCourier] = useState({}); // orderId -> courier override
  const [defaultCourier, setDefaultCourier] = useState("delhivery");
  const [selected, setSelected] = useState(() => new Set());
  const [pushProgress, setPushProgress] = useState(null);
  const [savingSerials, setSavingSerials] = useState(false);
  const [invoice, setInvoice] = useState("");
  const [savingInvoice, setSavingInvoice] = useState(false);
  // Zoho individual billing: one matched contact for the whole batch, an
  // optional per-item price override, and progress for the one-at-a-time push.
  const [zohoEmail, setZohoEmail] = useState("");
  // Invoice reference_number, same on every invoice in the batch. Defaults to
  // the bare PO; ops usually want the "074/07-08-2026" form.
  const [zohoRef, setZohoRef] = useState("");
  const [salespersons, setSalespersons] = useState([]);
  const [salespersonId, setSalespersonId] = useState("");
  const [zohoContact, setZohoContact] = useState(null); // {contact_id, contact_name}
  const [matchingContact, setMatchingContact] = useState(false);
  const [itemPrices, setItemPrices] = useState({}); // productId -> string unit-price override
  const [zohoProgress, setZohoProgress] = useState(null);
  const [templateId, setTemplateId] = useState("");
  const [slipSize, setSlipSize] = useState("A5");
  const [pkg, setPkg] = useState({ weight: "0.5", length: "10", breadth: "10", height: "10" });
  // Manual "order the sheet missed" form — products/states loaded lazily,
  // only once the form is actually opened.
  const [showAddOrder, setShowAddOrder] = useState(false);
  const [addOrderOptions, setAddOrderOptions] = useState({ products: [], states: [] });

  const reloadList = useRef(onReloadPoList);
  reloadList.current = onReloadPoList;

  const load = useCallback(async () => {
    if (!poNumber) {
      setBatch(null);
      return;
    }
    setLoading(true);
    try {
      const res = await api.get(`/bulk-orders/batch/${encodeURIComponent(poNumber)}`);
      setBatch(res.data);
      setInvoice(res.data.invoice_number || "");
      setSerialDrafts({});
      setRowCourier({});
      setSelected(new Set());
      setRemarkDrafts({});
      // Pushing and billing happen in here, so the tiles behind this view are
      // stale the moment anything succeeds. One place to refresh them.
      reloadList.current?.();
    } catch (err) {
      setBatch(null);
      toast.error(errText(err, "Could not load the batch"));
    } finally {
      setLoading(false);
    }
  }, [poNumber]);

  const loadPending = useCallback(async () => {
    try {
      const res = await api.get("/bulk-orders/pending-summary");
      setPending(res.data || []);
    } catch {
      /* the list still works without it; the tiles carry the same counts */
      setPending([]);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Only while the list is on screen — reopening it after working a batch is
  // exactly when these numbers have moved.
  useEffect(() => {
    if (!poNumber) loadPending();
  }, [poNumber, loadPending]);

  // Switching batches — not every reload within one — clears the matched Zoho
  // customer, since it was matched for the previous batch's party.
  useEffect(() => {
    setZohoEmail("");
    setZohoContact(null);
    setItemPrices({});
    setEstimateNo("");
    setZohoProgress(null);
    setZohoRef(poNumber || "");
    setSalespersonId("");
  }, [poNumber]);

  // Default the Zoho email to the master customer's, once per batch. Only
  // fills a blank field, so an email the operator typed is never replaced.
  const masterEmail =
    batch?.po_number === poNumber ? batch?.master_customer_email || "" : "";
  useEffect(() => {
    if (masterEmail) setZohoEmail((cur) => cur || masterEmail);
  }, [masterEmail]);

  // Default to the first template once the page has loaded them, but never
  // stomp a choice the operator has already made.
  useEffect(() => {
    setTemplateId((cur) => cur || (templates[0] ? String(templates[0].template_id) : ""));
  }, [templates]);

  const openAddOrder = async () => {
    setShowAddOrder(true);
    if (addOrderOptions.products.length && addOrderOptions.states.length) return;
    try {
      const [products, states] = await Promise.all([
        api.get("/dropdowns/products/list").catch(() => ({ data: [] })),
        api
          .get("/states/list")
          .catch(() => api.get("/dropdowns/states/list").catch(() => ({ data: [] }))),
      ]);
      const list = normaliseStates(states.data);
      if (!list.length) toast.error("Could not load the state list");
      setAddOrderOptions({ products: products.data || [], states: list });
    } catch (err) {
      toast.error(errText(err, "Could not load products/states"));
    }
  };

  // Memoised so the empty-array fallback isn't a fresh identity every render,
  // which would re-run every dependent hook below it.
  const orders = useMemo(() => batch?.orders || [], [batch]);

  const courierOf = useCallback(
    (orderId) => rowCourier[orderId] || defaultCourier,
    [rowCourier, defaultCourier],
  );

  /* A push with no serials recorded ships a box nobody can trace back to a
     device. Warn, don't block — stock sometimes gets scanned after handover. */
  const missingSerials = useMemo(
    () => orders.filter((o) => !o.pushed && o.serial_status !== "complete").length,
    [orders],
  );

  const setSerials = (orderId, itemId, values) =>
    setSerialDrafts((prev) => ({
      ...prev,
      [orderId]: { ...(prev[orderId] || {}), [itemId]: values },
    }));

  const toggleExpanded = (orderId) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      next.has(orderId) ? next.delete(orderId) : next.add(orderId);
      return next;
    });

  const toggleSelected = (orderId) =>
    setSelected((prev) => {
      const next = new Set(prev);
      next.has(orderId) ? next.delete(orderId) : next.add(orderId);
      return next;
    });

  const saveSerials = async () => {
    const payload = Object.entries(serialDrafts)
      .map(([orderId, items]) => ({
        order_id: orderId,
        entries: Object.entries(items).map(([itemId, serials]) => ({
          item_id: Number(itemId),
          serials: serials.filter((s) => s && s.trim()),
        })),
      }))
      .filter((o) => o.entries.length);

    if (!payload.length) return toast.error("No serial numbers entered yet");
    setSavingSerials(true);
    try {
      const res = await api.post(
        `/bulk-orders/batch/${encodeURIComponent(poNumber)}/serials`,
        { orders: payload },
      );
      toast.success(`Serials saved for ${res.data.saved.length} orders`);
      if (res.data.failed.length) {
        toast.error(`${res.data.failed.length} failed: ${res.data.failed[0].error}`);
      }
      await load();
      onOrdersChanged?.();
    } catch (err) {
      toast.error(errText(err, "Could not save serials"));
    } finally {
      setSavingSerials(false);
    }
  };

  const pushSelected = async () => {
    const targets = orders.filter((o) => selected.has(o.order_id) && !o.pushed);
    if (!targets.length) return toast.error("Select orders that have not been pushed yet");

    setPushProgress({ done: 0, total: targets.length, failed: [] });
    const failed = [];
    for (let i = 0; i < targets.length; i += 1) {
      const order = targets[i];
      const courier = courierOf(order.order_id);
      try {
        // Same endpoint the per-order ship modal uses, so a bulk push and a
        // manual one produce the same AWB, courier_partner and webhook trail.
        await api.post("/couriers/push", {
          order_id: order.order_id,
          weight: parseFloat(pkg.weight) || 0.5,
          length: parseFloat(pkg.length) || 10,
          breadth: parseFloat(pkg.breadth) || 10,
          height: parseFloat(pkg.height) || 10,
          payment_mode:
            String(order.payment_status).toLowerCase() === "paid" ? "Prepaid" : "COD",
          cod_amount:
            String(order.payment_status).toLowerCase() === "paid"
              ? 0
              : Number(order.total_amount || 0),
          courier,
        });
      } catch (err) {
        failed.push({ order_id: order.order_id, error: errText(err, "push failed") });
      }
      setPushProgress({ done: i + 1, total: targets.length, failed: [...failed] });
    }

    await load();
    onOrdersChanged?.();
    const ok = targets.length - failed.length;
    if (ok) toast.success(`${ok} orders pushed`);
    if (failed.length) toast.error(`${failed.length} failed — see the Status column`);
    setPushProgress((p) => (p ? { ...p, finished: true } : null));
  };

  const applyInvoice = async () => {
    if (!invoice.trim()) return toast.error("Enter an invoice number");
    setSavingInvoice(true);
    try {
      const res = await api.post(
        `/bulk-orders/batch/${encodeURIComponent(poNumber)}/invoice`,
        { invoice_number: invoice },
      );
      toast.success(`Invoice ${res.data.invoice_number} set on ${res.data.orders} orders`);
      await load();
      onOrdersChanged?.();
    } catch (err) {
      toast.error(errText(err, "Could not set the invoice number"));
    } finally {
      setSavingInvoice(false);
    }
  };

  /* Invoice rates from a Zoho estimate (GST-exclusive, like the inputs). An
     item the estimate does not quote is left blank, i.e. bills the order's own
     price; any rate can still be typed over afterwards. */
  const [estimateNo, setEstimateNo] = useState("");
  const [estimateBusy, setEstimateBusy] = useState(false);
  const applyEstimateRates = async () => {
    if (!estimateNo.trim()) return toast.error("Enter a Zoho estimate number");
    setEstimateBusy(true);
    try {
      const res = await api.get("/bulk-orders/estimate-rates", {
        params: { number: estimateNo.trim() },
      });
      const rates = res.data.rates || {};
      const items = batch?.summary || [];
      const next = {};
      items.forEach((s) => {
        const r = rates[String(s.product_id)];
        next[s.product_id] = r == null ? "" : String(r);
      });
      setItemPrices(next);
      const hits = items.filter((s) => rates[String(s.product_id)] != null).length;
      toast.success(`${res.data.estimate_number}: rates set for ${hits} of ${items.length} items`);
      if (hits < items.length)
        toast.warn(
          `${items.length - hits} item${items.length - hits === 1 ? "" : "s"} not on the estimate — left blank (bills the order price)`,
        );
    } catch (err) {
      toast.error(errText(err, "Could not read that estimate"));
    } finally {
      setEstimateBusy(false);
    }
  };

  const matchZohoCustomer = async () => {
    const email = zohoEmail.trim();
    if (!email) return toast.error("Enter the customer's email");
    setMatchingContact(true);
    try {
      const res = await api.get("/zoho/contacts/by-email", { params: { email } });
      setZohoContact(res.data);
      // Same moment the operator commits to a customer is when they pick who sold it.
      if (!salespersons.length) {
        try {
          const sp = await api.get("/zoho/salespersons");
          setSalespersons(sp.data?.salespersons || []);
        } catch {
          setSalespersons([]);
        }
      }
      toast.success(`Matched Zoho customer: ${res.data.contact_name}`);
    } catch (err) {
      setZohoContact(null);
      toast.error(errText(err, "No Zoho customer found for that email"));
    } finally {
      setMatchingContact(false);
    }
  };

  // Every typed override, as { productId: number }. Blank entries are left
  // out entirely so those products keep billing what the order itself charged.
  const zohoItemPrices = useMemo(() => {
    const out = {};
    for (const [pid, val] of Object.entries(itemPrices)) {
      if (val !== "" && val !== undefined && !Number.isNaN(parseFloat(val))) {
        out[pid] = parseFloat(val);
      }
    }
    return out;
  }, [itemPrices]);

  // One Zoho invoice per selected order, all billed to the matched contact but
  // shipped to each order's own address — looped one at a time from the browser
  // for the same reason pushSelected is, above (a batch endpoint would sit past
  // any gateway timeout).
  const createZohoInvoices = async () => {
    if (!zohoContact) return toast.error("Match a Zoho customer by email first");
    const targets = orders.filter((o) => selected.has(o.order_id));
    if (!targets.length) return toast.error("Select at least one order");

    setZohoProgress({ done: 0, total: targets.length, failed: [] });
    const failed = [];
    for (let i = 0; i < targets.length; i += 1) {
      const order = targets[i];
      try {
        // order_id MUST be encoded: it contains '#', which a browser reads as
        // the start of the URL fragment — "05495#05974" would reach the server
        // as just "05495" and 404 as not in the batch.
        await api.post(
          `/zoho/bulk-batch/${encodeURIComponent(poNumber)}/invoice/${encodeURIComponent(order.order_id)}`,
          {
            contact_id: zohoContact.contact_id,
            billing_address_id: zohoContact.billing_address_id || null,
            item_prices: zohoItemPrices,
            reference: zohoRef.trim() || null,
            salesperson_id: salespersonId || null,
          },
        );
      } catch (err) {
        failed.push({ order_id: order.order_id, error: errText(err, "invoice failed") });
      }
      setZohoProgress({ done: i + 1, total: targets.length, failed: [...failed] });
    }

    await load();
    onOrdersChanged?.();
    const ok = targets.length - failed.length;
    if (ok) toast.success(`${ok} Zoho invoices created`);
    if (failed.length) toast.error(`${failed.length} failed — see the Zoho progress list`);
    setZohoProgress((p) => (p ? { ...p, finished: true } : null));
  };

  /* One order's dispatch note, saved when the field loses focus — the same
     shape as a serial box, minus the batch Save button, because a remark is
     typed one at a time rather than scanned down a shelf. */
  const saveRemark = async (order) => {
    const draft = remarkDrafts[order.order_id];
    const clear = () =>
      setRemarkDrafts((prev) => {
        const next = { ...prev };
        delete next[order.order_id];
        return next;
      });
    if (draft === undefined) return;
    if (draft.trim() === (order.bulk_remark || "")) return clear();
    try {
      const res = await api.post(
        `/bulk-orders/batch/${encodeURIComponent(poNumber)}/remark`,
        { order_id: order.order_id, remark: draft },
      );
      // Patched in place rather than reloading the batch: a reload would throw
      // away serials typed but not yet saved on other rows.
      setBatch((prev) =>
        prev && {
          ...prev,
          orders: prev.orders.map((o) =>
            o.order_id === order.order_id ? { ...o, bulk_remark: res.data.bulk_remark } : o,
          ),
        },
      );
      clear();
      onOrdersChanged?.();
    } catch (err) {
      toast.error(errText(err, "Could not save the remark"));
    }
  };

  // Both exports need the Clerk header, so neither can be a plain <a href>.
  const saveBlob = (blob, filename) => {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const exportBatch = async () => {
    try {
      const res = await api.get(
        `/bulk-orders/batch/${encodeURIComponent(poNumber)}/export`,
        { responseType: "blob" },
      );
      saveBlob(res.data, `dispatch-${poNumber}.xlsx`);
    } catch (err) {
      toast.error(errText(err, "Could not build the export"));
    }
  };

  /* The short view across batches — one line per order with its PO number —
     as opposed to the per-batch export, which is the full dispatch sheet. */
  const exportReport = async () => {
    try {
      const res = await api.get("/bulk-orders/report", {
        params: partyFilter ? { party: partyFilter } : {},
        responseType: "blob",
      });
      saveBlob(res.data, `bulk-orders-${partyFilter || "all"}.xlsx`);
    } catch (err) {
      toast.error(errText(err, "Could not build the report"));
    }
  };

  const printSlips = async () => {
    const ids = orders.filter((o) => selected.has(o.order_id)).map((o) => o.order_id);
    if (!ids.length) return toast.error("Select at least one order");
    try {
      const res = await api.post("/bulk-orders/slips", { order_ids: ids });
      const template = templates.find((t) => String(t.template_id) === String(templateId));
      if (!printBulkSlips({ slips: res.data, template, size: slipSize })) {
        toast.error("Popup blocked — allow popups for this site");
      }
    } catch (err) {
      toast.error(errText(err, "Could not build the slips"));
    }
  };

  const [slipBusy, setSlipBusy] = useState(false);
  // Vector PDFs from the server, one per order. Separate = one request per
  // order (spaced, since Chrome drops back-to-back downloads); zip = one request.
  const downloadSlips = async (asZip) => {
    const ids = orders.filter((o) => selected.has(o.order_id)).map((o) => o.order_id);
    if (!ids.length) return toast.error("Select at least one order");
    const fetchPdf = async (orderIds) => {
      const res = await api.post(
        "/bulk-orders/slips/pdf",
        { order_ids: orderIds, template_id: templateId ? Number(templateId) : null, size: slipSize, zip: asZip },
        { responseType: "blob" },
      );
      const cd = res.headers["content-disposition"] || "";
      const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
      const plain = /filename="([^"]+)"/i.exec(cd);
      const name = star ? decodeURIComponent(star[1]) : plain ? plain[1] : "slips.pdf";
      saveBlob(res.data, name);
    };
    setSlipBusy(true);
    try {
      if (asZip) {
        await fetchPdf(ids);
      } else {
        for (const id of ids) {
          await fetchPdf([id]);
          await new Promise((r) => setTimeout(r, 300));
        }
      }
    } catch (err) {
      toast.error(errText(err, "Could not build the slip PDFs"));
    } finally {
      setSlipBusy(false);
    }
  };

  const allSelected = orders.length > 0 && selected.size === orders.length;

  const parties = useMemo(
    () => [...new Set(poList.map((p) => p.bulk_party).filter(Boolean))].sort(),
    [poList],
  );
  const visibleBatches = useMemo(
    () => (partyFilter ? poList.filter((p) => p.bulk_party === partyFilter) : poList),
    [poList, partyFilter],
  );
  const visiblePending = useMemo(
    () => (partyFilter ? pending.filter((p) => p.bulk_party === partyFilter) : pending),
    [pending, partyFilter],
  );

  /* ── The batch list: pending work first, then a tile per batch ── */
  if (!poNumber) {
    return (
      <div className="f-section">
        <div className="bw-head">
          <span className="bw-head-title">
            Batches
            <span className="bw-head-sub">
              {visibleBatches.length} of {poList.length}
            </span>
          </span>
          <div className="f-field" style={{ flex: "0 1 220px" }}>
            <label className="f-label">Party</label>
            <select
              className="f-select"
              value={partyFilter}
              onChange={(e) => setPartyFilter(e.target.value)}
            >
              <option value="">All parties</option>
              {parties.map((party) => (
                <option key={party} value={party}>
                  {party}
                </option>
              ))}
            </select>
          </div>
          <button
            className="f-btn f-btn-secondary f-btn-sm"
            onClick={exportReport}
            title="One line per order, across every batch shown, with its PO number"
          >
            ⬇️ Download Excel
          </button>
          <button
            className="f-btn f-btn-secondary f-btn-sm"
            onClick={() => {
              onReloadPoList?.();
              loadPending();
            }}
          >
            ↻ Refresh
          </button>
        </div>

        <PendingPanel rows={visiblePending} onOpen={onPoChange} />
        <BatchTiles list={visibleBatches} onOpen={onPoChange} />
      </div>
    );
  }

  return (
    <div className="f-section">
      <div className="bw-head">
        <button className="f-btn f-btn-secondary f-btn-sm" onClick={() => onPoChange("")}>
          ← All batches
        </button>
        <span className="bw-head-title">
          PO {poNumber}
          {batch?.party ? <span className="bw-head-sub">{batch.party}</span> : null}
        </span>
        <button className="f-btn f-btn-secondary f-btn-sm" onClick={load}>
          ↻ Refresh
        </button>
      </div>

      {loading && (
        <div className="f-empty" style={{ padding: 20 }}>
          <span className="f-spinner" /> &nbsp;Loading batch…
        </div>
      )}

      {!loading && !batch && (
        <div className="f-empty" style={{ padding: 20 }}>Batch not found.</div>
      )}

      {batch && !loading && (
        <>
          {/* ── Summary: identity, the item/price rollup, and the two
                 invoice paths. Three panels that stack on a phone. ── */}
          <div className="bw-panels">
            <div className="bw-card">
              <div className="bw-po">PO {batch.po_number}</div>
              <div className="bw-po-sub">
                {batch.party || "no party"}
                {batch.po_date ? ` · ${batch.po_date}` : ""}
              </div>
              {batch.master_customer_name && (
                <div
                  className="bw-master"
                  title="Every order here is filed under one customer, so the Consignee column shows each address's own name and number"
                >
                  👤 {batch.master_customer_name}
                </div>
              )}
              <div className="bw-stat-row">
                <div>
                  <div className="bw-stat-n">{batch.order_count}</div>
                  <div className="bw-stat-l">Orders</div>
                </div>
                <div>
                  <div className="bw-stat-n">{batch.total_qty}</div>
                  <div className="bw-stat-l">Units</div>
                </div>
                <div>
                  <div className="bw-stat-n">{fmtCurrency(batch.total_amount)}</div>
                  <div className="bw-stat-l">Packet value</div>
                </div>
                <div>
                  <div className="bw-stat-n">
                    {batch.pushed_count}/{batch.order_count}
                  </div>
                  <div className="bw-stat-l">Pushed</div>
                </div>
                <div>
                  <div className="bw-stat-n">
                    {batch.serials_done}/{batch.order_count}
                  </div>
                  <div className="bw-stat-l">Serials</div>
                </div>
              </div>
            </div>

            <div className="bw-card">
              <div className="bw-card-title">
                Items in this batch · Invoice ₹/unit (excl. GST)
              </div>
              <div className="bw-row" style={{ marginBottom: 8 }}>
                <input
                  className="f-input mono"
                  value={estimateNo}
                  onChange={(e) => setEstimateNo(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && applyEstimateRates()}
                  placeholder="Zoho estimate no. — e.g. EST NO-000767 or 767"
                />
                <button
                  className="f-btn f-btn-secondary f-btn-sm"
                  onClick={applyEstimateRates}
                  disabled={estimateBusy}
                  title="Fill each item's invoice rate from the estimate; edit any of them by hand after"
                >
                  {estimateBusy ? "…" : "Apply rates"}
                </button>
              </div>
              <div className="bw-items">
                {batch.summary.map((s) => (
                  <div className="bw-item" key={s.product_id}>
                    <div className="bw-item-name">{s.product_name}</div>
                    <div className="bw-item-meta">
                      {s.serials_assigned}/{s.quantity} serials
                      {s.sku_id ? ` · ${s.sku_id}` : ""}
                    </div>
                    <div className="bw-item-price">
                      <input
                        className="bw-price-input"
                        inputMode="decimal"
                        placeholder="order price"
                        value={itemPrices[s.product_id] ?? ""}
                        onChange={(e) =>
                          setItemPrices((p) => ({ ...p, [s.product_id]: e.target.value }))
                        }
                        title="Overwrites what Zoho bills per unit of this product across every order in this batch. The order slip amount is unaffected."
                      />
                    </div>
                  </div>
                ))}
              </div>
              <div className="bw-hint">
                Blank bills the order's own price. Entered figures are GST-exclusive,
                to match a purchase order.
              </div>
            </div>

            <div className="bw-card">
              <div className="bw-card-title">Invoicing</div>

              <div className="bw-field">
                <label className="f-label">Batch invoice number</label>
                <div className="bw-row">
                  <input
                    className="f-input mono"
                    value={invoice}
                    onChange={(e) => setInvoice(e.target.value)}
                    placeholder="INV-2026-074"
                  />
                  <button
                    className="f-btn f-btn-secondary f-btn-sm"
                    onClick={applyInvoice}
                    disabled={savingInvoice}
                  >
                    Apply
                  </button>
                </div>
                <div className="bw-hint">
                  Stamps the same number on all {batch.order_count} orders.
                </div>
              </div>

              <div className="bw-field">
                <label className="f-label">Zoho customer</label>
                <div className="bw-row">
                  <input
                    className="f-input"
                    inputMode="email"
                    value={zohoEmail}
                    onChange={(e) => setZohoEmail(e.target.value)}
                    placeholder="billing@party.com"
                  />
                  <button
                    className="f-btn f-btn-primary f-btn-sm"
                    onClick={matchZohoCustomer}
                    disabled={matchingContact}
                  >
                    {matchingContact ? "…" : "Match"}
                  </button>
                </div>
                <div className={`bw-hint${zohoContact ? " ok" : ""}`}>
                  {zohoContact
                    ? `✓ ${zohoContact.contact_name} — each selected order gets its own invoice against this customer, shipped to its own address.`
                    : masterEmail && zohoEmail.trim() === masterEmail
                      ? "Master customer's email — change it if Zoho has them under another, then Match."
                      : "Matched by email to an existing Zoho contact."}
                </div>
              </div>

              <div className="bw-field">
                <label className="f-label">Invoice reference (PO)</label>
                <input
                  className="f-input mono"
                  value={zohoRef}
                  onChange={(e) => setZohoRef(e.target.value)}
                  placeholder={poNumber}
                  title="Goes into reference_number on every invoice in this batch"
                />
              </div>

              <div className="bw-field">
                <label className="f-label">Salesperson</label>
                <select
                  className="f-select"
                  value={salespersonId}
                  onChange={(e) => setSalespersonId(e.target.value)}
                  disabled={!salespersons.length}
                >
                  <option value="">
                    {salespersons.length ? "Default (mtm-store)" : "Match a customer first…"}
                  </option>
                  {salespersons.map((s) => (
                    <option key={s.salesperson_id} value={s.salesperson_id}>
                      {s.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </div>

          {!showAddOrder ? (
            <button
              className="f-btn f-btn-secondary f-btn-sm"
              style={{ marginBottom: 10 }}
              onClick={openAddOrder}
            >
              + Add an order the sheet missed
            </button>
          ) : (
            <AddOrderForm
              poNumber={poNumber}
              products={addOrderOptions.products}
              states={addOrderOptions.states}
              onClose={() => setShowAddOrder(false)}
              onCreated={async () => {
                await load();
                onOrdersChanged?.();
              }}
            />
          )}

          {/* ── Toolbar ── */}
          <div className="bw-toolbar">
            <div className="f-field" style={{ flex: "0 1 150px" }}>
              <label className="f-label">Courier (default)</label>
              <select
                className="f-select"
                value={defaultCourier}
                onChange={(e) => setDefaultCourier(e.target.value)}
              >
                {Object.values(COURIERS).map((c) => (
                  <option key={c.key} value={c.key}>
                    {c.icon} {c.label}
                  </option>
                ))}
              </select>
            </div>
            <div className="bw-pkg">
              {[
                ["weight", "Wt kg"],
                ["length", "L cm"],
                ["breadth", "B cm"],
                ["height", "H cm"],
              ].map(([key, label]) => (
                <div className="f-field" key={key}>
                  <label className="f-label">{label}</label>
                  <input
                    className="f-input mono right"
                    inputMode="decimal"
                    value={pkg[key]}
                    onChange={(e) => setPkg((p) => ({ ...p, [key]: e.target.value }))}
                  />
                </div>
              ))}
            </div>

            <button
              className="f-btn f-btn-secondary f-btn-sm"
              onClick={saveSerials}
              disabled={savingSerials}
            >
              {savingSerials ? "Saving…" : "💾 Save serials"}
            </button>
            <button
              className="f-btn f-btn-primary f-btn-sm"
              onClick={pushSelected}
              disabled={!!pushProgress && !pushProgress.finished}
              title="Pushes each selected order to its courier, one at a time"
            >
              🚚 Push {selected.size || ""} to courier
            </button>
            <button className="f-btn f-btn-secondary f-btn-sm" onClick={exportBatch}>
              ⬇️ Download Excel
            </button>
            <button
              className="f-btn f-btn-primary f-btn-sm"
              onClick={createZohoInvoices}
              disabled={!zohoContact || (!!zohoProgress && !zohoProgress.finished)}
              title="Creates one Zoho invoice per selected order against the matched customer"
            >
              🧾 Bill {selected.size || ""} in Zoho
            </button>

            <div className="f-field" style={{ flex: "0 1 170px" }}>
              <label className="f-label">Slip template</label>
              <select
                className="f-select"
                value={templateId}
                onChange={(e) => setTemplateId(e.target.value)}
              >
                <option value="">No branding</option>
                {templates.map((t) => (
                  <option key={t.template_id} value={t.template_id}>
                    {t.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="f-field" style={{ flex: "0 1 74px" }}>
              <label className="f-label">Size</label>
              <select
                className="f-select"
                value={slipSize}
                onChange={(e) => setSlipSize(e.target.value)}
              >
                <option value="A5">A5</option>
                <option value="A6">A6</option>
              </select>
            </div>
            <button className="f-btn f-btn-secondary f-btn-sm" onClick={printSlips}>
              🖨️ Print {selected.size || ""} slips
            </button>
            <button
              className="f-btn f-btn-secondary f-btn-sm"
              onClick={() => downloadSlips(false)}
              disabled={slipBusy}
              title="Saves each selected slip as its own PDF, named by order id and ship-to name"
            >
              ⬇️ Save {selected.size || ""} slip PDFs
            </button>
            <button
              className="f-btn f-btn-secondary f-btn-sm"
              onClick={() => downloadSlips(true)}
              disabled={slipBusy}
              title="The same per-order PDFs, packed into one zip"
            >
              {slipBusy ? "⏳ Building PDFs…" : `🗜️ Zip ${selected.size || ""} slip PDFs`}
            </button>
          </div>

          {missingSerials > 0 && (
            <div
              style={{
                fontSize: 12,
                color: "var(--f-amber,#b45309)",
                background: "var(--f-amber-lt, rgba(180,83,9,.08))",
                borderRadius: 6,
                padding: "6px 10px",
                marginBottom: 10,
              }}
            >
              ⚠ {missingSerials} unpushed order{missingSerials === 1 ? "" : "s"} still have
              serial numbers missing. Pushing is allowed, but the dispatch will not be
              traceable to a device.
            </div>
          )}

          {pushProgress && (
            <div style={{ fontSize: 12, marginBottom: 10 }}>
              Pushing {pushProgress.done}/{pushProgress.total}…
              {pushProgress.failed.length > 0 && (
                <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "var(--f-red,#dc2626)" }}>
                  {pushProgress.failed.map((f) => (
                    <li key={f.order_id}>
                      {f.order_id}: {f.error}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {zohoProgress && (
            <div style={{ fontSize: 12, marginBottom: 10 }}>
              Billing in Zoho {zohoProgress.done}/{zohoProgress.total}…
              {zohoProgress.failed.length > 0 && (
                <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "var(--f-red,#dc2626)" }}>
                  {zohoProgress.failed.map((f) => (
                    <li key={f.order_id}>
                      {f.order_id}: {f.error}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {/* ── The table ── */}
          <div className="bw-scroll">
            <table className="bw-table">
              <thead>
                <tr>
                  <th style={{ width: 32 }}>
                    <input
                      type="checkbox"
                      checked={allSelected}
                      onChange={() =>
                        setSelected(
                          allSelected ? new Set() : new Set(orders.map((o) => o.order_id)),
                        )
                      }
                      title="Select all"
                    />
                  </th>
                  <th>Order ID</th>
                  <th>Consignee</th>
                  <th>Items</th>
                  <th>Serials</th>
                  <th>Courier</th>
                  <th>AWB / Tracking</th>
                  <th>Invoice</th>
                  <th>Remark</th>
                </tr>
              </thead>
              <tbody>
                {orders.map((order) => {
                  const courier = courierOf(order.order_id);
                  const theme = courierTheme(order.pushed ? order.courier_partner : courier);
                  const open = expanded.has(order.order_id);
                  const drafted = serialDrafts[order.order_id] || {};
                  const done = order.items.reduce(
                    (sum, item) =>
                      sum +
                      (drafted[item.item_id] || slotsFor(item)).filter((s) => s.trim()).length,
                    0,
                  );
                  return (
                    <Fragment key={order.order_id}>
                      <tr className={selected.has(order.order_id) ? "is-selected" : ""}>
                        <td>
                          <input
                            type="checkbox"
                            checked={selected.has(order.order_id)}
                            onChange={() => toggleSelected(order.order_id)}
                          />
                        </td>
                        <td style={{ fontFamily: "var(--f-mono,monospace)", whiteSpace: "nowrap" }}>
                          {order.order_id}
                        </td>
                        <td>
                          {order.customer_name}
                          <div style={{ fontSize: 10.5, color: "var(--f-ink3,#98a2b3)" }}>
                            {order.city} · {order.pincode}
                          </div>
                        </td>
                        <td style={{ fontSize: 11.5 }}>
                          {order.items.map((i) => (
                            <div key={i.item_id}>
                              {i.product_name} × {i.quantity}
                            </div>
                          ))}
                        </td>
                        <td>
                          <button
                            className="f-btn f-btn-secondary f-btn-sm"
                            onClick={() => toggleExpanded(order.order_id)}
                            style={{
                              color:
                                done >= order.serials_required
                                  ? "var(--f-green,#15803d)"
                                  : undefined,
                            }}
                          >
                            {open ? "▾" : "▸"} {done}/{order.serials_required}
                          </button>
                        </td>
                        <td>
                          {order.pushed ? (
                            <span style={{ color: theme?.cssVar, fontWeight: 600 }}>
                              {theme?.label}
                            </span>
                          ) : (
                            <select
                              className="f-select"
                              style={{ width: 116 }}
                              value={courier}
                              onChange={(e) =>
                                setRowCourier((p) => ({
                                  ...p,
                                  [order.order_id]: e.target.value,
                                }))
                              }
                            >
                              {Object.values(COURIERS).map((c) => (
                                <option key={c.key} value={c.key}>
                                  {c.label}
                                </option>
                              ))}
                            </select>
                          )}
                        </td>
                        <td style={{ fontSize: 11 }}>
                          {order.pushed ? (
                            <>
                              <div style={{ fontFamily: "'DM Mono',monospace" }}>
                                {order.awb_number}
                              </div>
                              {order.tracking?.link && (
                                <a
                                  href={order.tracking.link}
                                  target="_blank"
                                  rel="noreferrer"
                                  style={{ fontSize: 10.5 }}
                                >
                                  track ↗
                                </a>
                              )}
                            </>
                          ) : (
                            <span style={{ color: "var(--f-ink3,#98a2b3)" }}>not pushed</span>
                          )}
                        </td>
                        <td style={{ fontSize: 11 }}>
                          {order.invoice_number || (
                            <span style={{ color: "var(--f-ink3,#98a2b3)" }}>—</span>
                          )}
                        </td>
                        <td className="bw-remark-cell">
                          <input
                            className="f-input"
                            value={remarkDrafts[order.order_id] ?? order.bulk_remark ?? ""}
                            placeholder="Add a note…"
                            maxLength={255}
                            onChange={(e) =>
                              setRemarkDrafts((prev) => ({
                                ...prev,
                                [order.order_id]: e.target.value,
                              }))
                            }
                            onBlur={() => saveRemark(order)}
                            onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
                            title="Saved when you click away or press Enter"
                          />
                        </td>
                      </tr>
                      {open && (
                        <tr>
                          <td />
                          <td colSpan={8} style={{ padding: "0 6px 10px" }}>
                            <SerialEditor
                              order={order}
                              draft={drafted}
                              onChange={(itemId, values) =>
                                setSerials(order.order_id, itemId, values)
                              }
                            />
                            <div style={{ fontSize: 10.5, color: "var(--f-ink3,#98a2b3)" }}>
                              Enter jumps to the next box; pasting a list of codes fills
                              several at once. Press “Save serials” when the batch is done.
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
