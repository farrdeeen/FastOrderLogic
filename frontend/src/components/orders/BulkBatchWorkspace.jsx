/* ─── Batch workspace — everything after the orders exist ─────────────────────
   One table per batch (one bulk_po) carrying the whole post-confirmation
   workflow: serial numbers in, courier chosen, pushed, slips printed, invoice
   number stamped, sheet exported.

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
                  style={{ width: 150, fontSize: 11, padding: "4px 6px" }}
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
    if (!form.state_id) return toast.error("Pick a state");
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
          state_id: Number(form.state_id),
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
              <option key={s.state_id} value={s.state_id}>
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
            <select
              className="f-select"
              style={{ flex: "1 1 220px" }}
              value={row.product_id}
              onChange={(e) => setItemField(index, "product_id", e.target.value)}
            >
              <option value="">Select product…</option>
              {products.map((p) => (
                <option key={p.product_id} value={p.product_id}>
                  {p.name}
                  {p.sku_id ? ` (${p.sku_id})` : ""}
                </option>
              ))}
            </select>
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

/* ─── Page ──────────────────────────────────────────────────────────────────── */
export default function BulkBatchWorkspace({
  poNumber,
  onPoChange,
  poList,
  templates = [],
  onOrdersChanged,
}) {
  const [batch, setBatch] = useState(null);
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
    } catch (err) {
      setBatch(null);
      toast.error(errText(err, "Could not load the batch"));
    } finally {
      setLoading(false);
    }
  }, [poNumber]);

  useEffect(() => {
    load();
  }, [load]);

  // Switching batches — not every reload within one — clears the matched Zoho
  // customer, since it was matched for the previous batch's party.
  useEffect(() => {
    setZohoEmail("");
    setZohoContact(null);
    setItemPrices({});
    setZohoProgress(null);
    setZohoRef(poNumber || "");
    setSalespersonId("");
  }, [poNumber]);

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
        api.get("/dropdowns/products/list"),
        api.get("/states/list"),
      ]);
      setAddOrderOptions({ products: products.data || [], states: states.data || [] });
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

  const exportBatch = async () => {
    try {
      const res = await api.get(
        `/bulk-orders/batch/${encodeURIComponent(poNumber)}/export`,
        { responseType: "blob" },
      );
      // The endpoint needs the Clerk header, so it cannot be a plain <a href>.
      const url = URL.createObjectURL(res.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `dispatch-${poNumber}.xlsx`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(errText(err, "Could not build the export"));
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

  const allSelected = orders.length > 0 && selected.size === orders.length;

  return (
    <div className="f-section">
      {/* ── Batch picker + summary ── */}
      <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
        <div className="f-field" style={{ flex: "1 1 240px" }}>
          <label className="f-label">Batch</label>
          <select
            className="f-select"
            value={poNumber || ""}
            onChange={(e) => onPoChange(e.target.value)}
          >
            <option value="">Select a batch…</option>
            {poList.map((p) => (
              <option key={p.bulk_po} value={p.bulk_po}>
                PO {p.bulk_po}
                {p.bulk_party ? ` — ${p.bulk_party}` : ""} ({p.orders})
              </option>
            ))}
          </select>
        </div>
        <button className="f-btn f-btn-secondary f-btn-sm" onClick={load} disabled={!poNumber}>
          ↻ Refresh
        </button>
      </div>

      {loading && (
        <div className="f-empty" style={{ padding: 20 }}>
          <span className="f-spinner" /> &nbsp;Loading batch…
        </div>
      )}

      {!loading && !batch && poNumber && (
        <div className="f-empty" style={{ padding: 20 }}>Batch not found.</div>
      )}

      {!loading && !poNumber && (
        <div className="f-empty" style={{ padding: 20 }}>
          <div className="f-empty-icon">📦</div>
          Pick a batch, or upload a sheet on the Upload tab.
        </div>
      )}

      {batch && !loading && (
        <>
          {/* ── Summary card: counts, item/qty rollup, invoice ── */}
          <div
            style={{
              display: "flex",
              gap: 16,
              flexWrap: "wrap",
              border: "1px solid var(--f-border,#e5e7eb)",
              borderRadius: 8,
              padding: "10px 14px",
              margin: "12px 0",
            }}
          >
            <div style={{ minWidth: 170 }}>
              <div style={{ fontSize: 15, fontWeight: 700 }}>
                PO {batch.po_number}
              </div>
              <div style={{ fontSize: 12, color: "var(--f-ink3,#98a2b3)" }}>
                {batch.party || "no party"} {batch.po_date ? `· ${batch.po_date}` : ""}
              </div>
              <div style={{ fontSize: 12, marginTop: 6 }}>
                {batch.order_count} orders · {batch.total_qty} units ·{" "}
                {fmtCurrency(batch.total_amount)}
              </div>
              <div style={{ fontSize: 12, color: "var(--f-ink3,#98a2b3)" }}>
                {batch.pushed_count}/{batch.order_count} pushed ·{" "}
                {batch.serials_done}/{batch.order_count} serials done
              </div>
              {batch.master_customer_name && (
                <div
                  style={{ fontSize: 11, marginTop: 4, color: "var(--f-accent,#007a64)" }}
                  title="Every order in this batch is filed under one customer, so the Consignee column shows each address's own name and number"
                >
                  👤 Master customer: {batch.master_customer_name}
                </div>
              )}
            </div>

            <div style={{ flex: "1 1 300px", minWidth: 0 }}>
              <div className="f-rail-label" style={{ marginBottom: 4 }}>
                Items in this batch
              </div>
              <table style={{ width: "100%", fontSize: 11.5, borderCollapse: "collapse" }}>
                <thead>
                  <tr>
                    <th style={{ padding: "1px 0", textAlign: "left", fontWeight: 400 }} />
                    <th style={{ padding: "1px 0", textAlign: "right", fontWeight: 400 }} />
                    <th
                      style={{ padding: "1px 4px", textAlign: "right", fontWeight: 400 }}
                      title="Overwrites what Zoho bills per unit of this product across every order in this batch (excl. GST, to match a purchase order) — the order slip amount is unaffected"
                    >
                      Invoice ₹/unit (excl. GST)
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {batch.summary.map((s) => (
                    <tr key={s.product_id}>
                      <td style={{ padding: "1px 0" }}>{s.product_name}</td>
                      <td
                        style={{
                          padding: "1px 0",
                          textAlign: "right",
                          fontFamily: "var(--f-mono,monospace)",
                        }}
                      >
                        {s.serials_assigned}/{s.quantity}
                      </td>
                      <td style={{ padding: "1px 0 1px 4px", textAlign: "right" }}>
                        <input
                          className="f-input mono right"
                          style={{ width: 74, fontSize: 11, padding: "2px 5px" }}
                          placeholder="excl. GST"
                          value={itemPrices[s.product_id] ?? ""}
                          onChange={(e) =>
                            setItemPrices((p) => ({ ...p, [s.product_id]: e.target.value }))
                          }
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div style={{ flex: "0 1 220px" }}>
              <div className="f-field">
                <label className="f-label">Batch invoice number</label>
                <div style={{ display: "flex", gap: 5 }}>
                  <input
                    className="f-input mono"
                    style={{ flex: 1, minWidth: 0 }}
                    value={invoice}
                    onChange={(e) => setInvoice(e.target.value)}
                    placeholder="INV-2026-074"
                  />
                  <button
                    className="f-btn f-btn-primary f-btn-sm"
                    onClick={applyInvoice}
                    disabled={savingInvoice}
                  >
                    Apply
                  </button>
                </div>
                <div style={{ fontSize: 10.5, color: "var(--f-ink3,#98a2b3)", marginTop: 3 }}>
                  Sets the same invoice number on all {batch.order_count} orders.
                </div>
              </div>
            </div>

            <div style={{ flex: "0 1 260px" }}>
              <div className="f-field">
                <label className="f-label">Zoho customer (individual invoices)</label>
                <div style={{ display: "flex", gap: 5 }}>
                  <input
                    className="f-input"
                    style={{ flex: 1, minWidth: 0 }}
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
                <label className="f-label" style={{ marginTop: 6 }}>
                  Invoice reference (PO)
                </label>
                <input
                  className="f-input mono"
                  style={{ width: "100%" }}
                  value={zohoRef}
                  onChange={(e) => setZohoRef(e.target.value)}
                  placeholder={poNumber}
                  title="Goes into reference_number on every invoice in this batch"
                />
                <label className="f-label" style={{ marginTop: 6 }}>
                  Salesperson
                </label>
                <select
                  className="f-select"
                  style={{ width: "100%" }}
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
                <div style={{ fontSize: 10.5, marginTop: 3 }}>
                  {zohoContact ? (
                    <span style={{ color: "var(--f-green,#15803d)" }}>
                      ✓ {zohoContact.contact_name} — every selected order gets its own
                      invoice against this customer, shipped to its own address.
                    </span>
                  ) : (
                    <span style={{ color: "var(--f-ink3,#98a2b3)" }}>
                      Matched by email to an existing Zoho contact. Set "Invoice ₹/unit
                      (excl. GST)" on the items list to the left to overwrite what Zoho
                      bills for that product — the order slip amount is unaffected.
                    </span>
                  )}
                </div>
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
          <div
            style={{
              display: "flex",
              gap: 8,
              alignItems: "flex-end",
              flexWrap: "wrap",
              marginBottom: 10,
            }}
          >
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
            {[
              ["weight", "Wt kg"],
              ["length", "L cm"],
              ["breadth", "B cm"],
              ["height", "H cm"],
            ].map(([key, label]) => (
              <div className="f-field" key={key} style={{ flex: "0 1 68px" }}>
                <label className="f-label">{label}</label>
                <input
                  className="f-input mono right"
                  value={pkg[key]}
                  onChange={(e) => setPkg((p) => ({ ...p, [key]: e.target.value }))}
                />
              </div>
            ))}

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
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
              <thead>
                <tr
                  style={{ textAlign: "left", borderBottom: "2px solid var(--f-border,#e5e7eb)" }}
                >
                  <th style={{ padding: 6, width: 32 }}>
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
                  <th style={{ padding: 6 }}>Order ID</th>
                  <th style={{ padding: 6 }}>Consignee</th>
                  <th style={{ padding: 6 }}>Items</th>
                  <th style={{ padding: 6 }}>Serials</th>
                  <th style={{ padding: 6 }}>Courier</th>
                  <th style={{ padding: 6 }}>AWB / Tracking</th>
                  <th style={{ padding: 6 }}>Invoice</th>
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
                      <tr
                        style={{
                          borderBottom: open
                            ? "none"
                            : "1px solid var(--f-border,#e5e7eb)",
                          background: selected.has(order.order_id)
                            ? "var(--f-accent-lt, rgba(0,122,100,.08))"
                            : "transparent",
                        }}
                      >
                        <td style={{ padding: 6 }}>
                          <input
                            type="checkbox"
                            checked={selected.has(order.order_id)}
                            onChange={() => toggleSelected(order.order_id)}
                          />
                        </td>
                        <td style={{ padding: 6, fontFamily: "'DM Mono',monospace" }}>
                          {order.order_id}
                        </td>
                        <td style={{ padding: 6 }}>
                          {order.customer_name}
                          <div style={{ fontSize: 10.5, color: "var(--f-ink3,#98a2b3)" }}>
                            {order.city} · {order.pincode}
                          </div>
                        </td>
                        <td style={{ padding: 6, fontSize: 11.5 }}>
                          {order.items.map((i) => (
                            <div key={i.item_id}>
                              {i.product_name} × {i.quantity}
                            </div>
                          ))}
                        </td>
                        <td style={{ padding: 6 }}>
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
                        <td style={{ padding: 6 }}>
                          {order.pushed ? (
                            <span style={{ color: theme?.cssVar, fontWeight: 600 }}>
                              {theme?.label}
                            </span>
                          ) : (
                            <select
                              className="f-select"
                              style={{ width: 110, fontSize: 11.5, padding: "3px 6px" }}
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
                        <td style={{ padding: 6, fontSize: 11 }}>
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
                        <td style={{ padding: 6, fontSize: 11 }}>
                          {order.invoice_number || (
                            <span style={{ color: "var(--f-ink3,#98a2b3)" }}>—</span>
                          )}
                        </td>
                      </tr>
                      {open && (
                        <tr style={{ borderBottom: "1px solid var(--f-border,#e5e7eb)" }}>
                          <td />
                          <td colSpan={7} style={{ padding: "0 6px 8px" }}>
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
