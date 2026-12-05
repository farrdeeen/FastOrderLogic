import { useState, useEffect, useCallback, useRef } from "react";
import api from "../../api/axiosInstance";
import {
  PaymentBadge,
  DeliveryBadge,
  FulfillmentBadge,
  SerialBadge,
  InvoiceButton,
  QuoteButton,
} from "./Badges";
import { fmtCurrency, fmtDateTime, downloadOrderSerials, paidVia } from "./helpers";
import { toast } from "./ToastSystem";
import AddAddressForm from "./AddAddressForm";
import AddProductPanel from "./AddProductPanel";
import ProductSearchInput from "./ProductSearchInput";
import OfflinePOD from "./OfflinePOD";
import CourierPushModal from "./CourierPushModal";
import TrackingModal from "./TrackingModal";
import { courierTheme, DEFAULT_COURIER } from "./courierTheme";
import { printBulkSlips } from "./bulkSlipHtml";

/* ─── Pick a branding template, then print ───────────────────────────────────
   The templated slip is the one the bulk page prints: template logo, from
   address, to address, barcode, item details — no mtm-store.com branding. This
   makes it reachable for a single order too, without touching Print POD, which
   still prints the standard slip exactly as before.
   ─────────────────────────────────────────────────────────────────────────── */
function TemplatePickModal({ open, templates, onClose, onPrint }) {
  const [templateId, setTemplateId] = useState("");
  const [size, setSize] = useState("A5");

  useEffect(() => {
    if (open && templates.length) setTemplateId((c) => c || String(templates[0].template_id));
  }, [open, templates]);

  if (!open) return null;

  const chosen = templates.find((t) => String(t.template_id) === String(templateId));

  return (
    <div className="track-modal-overlay" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="track-modal" style={{ maxWidth: 460 }}>
        <div className="track-modal-header">
          <div style={{ fontWeight: 600, fontSize: 14 }}>🏷️ Print with Template</div>
          <button className="lb-close" onClick={onClose}>✕</button>
        </div>
        <div style={{ padding: 18 }}>
          {templates.length === 0 ? (
            <div style={{ fontSize: 12.5, color: "var(--text3)", lineHeight: 1.6 }}>
              No templates yet. Create one under <strong>Bulk Orders → Batch
              Workspace → ⚙ Templates</strong> (logo + warehouse address), then
              come back here.
            </div>
          ) : (
            <>
              <div className="form-field" style={{ marginBottom: 12 }}>
                <label className="form-label">Template</label>
                <select
                  className="form-select"
                  value={templateId}
                  onChange={(e) => setTemplateId(e.target.value)}
                >
                  {templates.map((t) => (
                    <option key={t.template_id} value={t.template_id}>{t.name}</option>
                  ))}
                </select>
              </div>
              <div className="form-field" style={{ marginBottom: 12 }}>
                <label className="form-label">Paper size</label>
                <select
                  className="form-select"
                  value={size}
                  onChange={(e) => setSize(e.target.value)}
                >
                  <option value="A5">A5 — full slip with item details</option>
                  <option value="A6">A6 — compact label, stops after addresses</option>
                </select>
              </div>
              {chosen?.warehouse_address && (
                <div
                  style={{
                    fontSize: 11.5,
                    color: "var(--text3)",
                    whiteSpace: "pre-line",
                    background: "var(--surface2)",
                    border: "1px solid var(--border)",
                    borderRadius: "var(--radius)",
                    padding: "8px 10px",
                  }}
                >
                  <strong>From:</strong>{"\n"}{chosen.warehouse_address}
                </div>
              )}
            </>
          )}
        </div>
        <div
          style={{
            display: "flex",
            gap: 8,
            justifyContent: "flex-end",
            padding: "12px 18px",
            borderTop: "1px solid var(--border)",
          }}
        >
          <button className="lb-btn lb-btn-secondary" onClick={onClose}>Cancel</button>
          <button
            className="lb-btn lb-btn-primary"
            disabled={!chosen}
            onClick={() => onPrint(chosen, size)}
          >
            🖨️ Print
          </button>
        </div>
      </div>
    </div>
  );
}

/* ─── Derive order lifecycle status automatically ──────────────────────────
   Rules (checked in order):
   1. Has invoice_number  → FULFILLED  (all edits locked)
   2. Has awb_number      → SHIPPED
   3. payment_status paid → PAID / awaiting shipment (a UTR alone is NOT paid —
                            accounts confirms it on WhatsApp first)
   4. Has serials in DB   → PACKED / ready to ship
   5. Default             → PENDING
   ───────────────────────────────────────────────────────────────────────── */
function deriveStatus({
  invoice_number,
  awb_number,
  paid,
  serial_status,
}) {
  if (invoice_number && invoice_number !== "NA" && invoice_number.trim() !== "")
    return "FULFILLED";
  if (awb_number && awb_number !== "To be assigned" && awb_number.trim() !== "")
    return "SHIPPED";
  if (paid) return "PAID";
  if (serial_status === "complete" || serial_status === "partial")
    return "PACKED";
  return "PENDING";
}

const STATUS_BADGE = {
  FULFILLED: { label: "Fulfilled", cls: "badge-green" },
  SHIPPED: { label: "Shipped", cls: "badge-blue" },
  PAID: { label: "Paid — Awaiting Shipment", cls: "badge-amber" },
  PACKED: { label: "Packed", cls: "badge-purple" },
  PENDING: { label: "Pending", cls: "badge-gray" },
};

// mTm/2026-27/2227 — same rule as the chat's Send invoice button.
const INVOICE_NO_RE = /\bmTm\/\d{4}-\d{2}\/\d+\b/i;

const serialInputKey = (itemId, index) => `${itemId}-${index}`;

const normalizeSerialSlots = (item) => {
  const quantity = Math.max(0, Number(item.quantity) || 0);
  const existing = Array.isArray(item.serials) ? item.serials : [];
  const padded = [
    ...existing,
    ...Array(Math.max(0, quantity - existing.length)).fill(""),
  ];
  return { ...item, quantity, serials: padded.slice(0, quantity) };
};

export default function OrderLightbox({
  order,
  details,
  loading,
  onClose,
  onAction,
  invoiceLoading,
}) {
  const [serialOpen, setSerialOpen] = useState(false);
  const [serialItems, setSerialItems] = useState([]);
  const [serialLoading, setSerialLoading] = useState(false);
  const [serialDownloading, setSerialDownloading] = useState(false);
  const serialInputRefs = useRef({});

  const [remarksVal, setRemarksVal] = useState(details?.remarks || "");
  const [remarksEditing, setRemarksEditing] = useState(false);

  // UTR field (standalone, not tied to mark-paid)
  const [utrFieldVal, setUtrFieldVal] = useState(
    details?.utr_number || order.utr_number || "",
  );
  const [utrFieldEditing, setUtrFieldEditing] = useState(false);
  // "Full amount received" — saving the UTR with this ticked posts the payment
  // line into the accounts chat; the accountant's "received" marks the order
  // paid. Part payments are typed into that chat by hand instead.
  const [utrNotifyAccounts, setUtrNotifyAccounts] = useState(false);

  // AWB field (manual update)
  const [awbFieldVal, setAwbFieldVal] = useState(order.awb_number || "");
  const [awbFieldEditing, setAwbFieldEditing] = useState(false);

  // Invoice number field (manual update)
  const [invoiceFieldVal, setInvoiceFieldVal] = useState(
    details?.invoice_number ?? order.invoice_number ?? "",
  );
  const [invoiceFieldEditing, setInvoiceFieldEditing] = useState(false);
  // Saving with this ticked also sends the Zoho PDF to the customer on WhatsApp.
  const [invoiceSendWa, setInvoiceSendWa] = useState(false);

  const [localPayStatus, setLocalPayStatus] = useState(order.payment_status);
  const [localOrderStatus, setLocalOrderStatus] = useState(
    order.order_status || "",
  );
  const [confirmReject, setConfirmReject] = useState(false);

  // GST details — an order can arrive from any channel without them, and the
  // buyer only asks for a GST invoice later. Editable until the invoice exists.
  const [gstEditing, setGstEditing] = useState(false);
  const [gstValue, setGstValue] = useState("");
  const [businessName, setBusinessName] = useState("");
  const [gstSaving, setGstSaving] = useState(false);

  const [emailEditing, setEmailEditing] = useState(false);
  const [emailValue, setEmailValue] = useState("");
  const [mobileEditing, setMobileEditing] = useState(false);
  const [mobileValue, setMobileValue] = useState("");

  const [editingItemId, setEditingItemId] = useState(null);
  const [editingPrice, setEditingPrice] = useState("");
  const [editingQuantityItemId, setEditingQuantityItemId] = useState(null);
  const [editingQuantity, setEditingQuantity] = useState("");
  const [serialRemovalPrompt, setSerialRemovalPrompt] = useState(null);
  const [selectedSerialsToRemove, setSelectedSerialsToRemove] = useState([]);
  const [localOrderTotal, setLocalOrderTotal] = useState(
    details?.total_amount ?? order.total_amount ?? 0,
  );

  const [addressMode, setAddressMode] = useState("view");
  const [selectedAddressId, setSelectedAddressId] = useState(null);
  const [availableAddresses, setAvailableAddresses] = useState([]);
  const [loadingAddresses, setLoadingAddresses] = useState(false);

  const [editingProductItemId, setEditingProductItemId] = useState(null);
  const [availableProducts, setAvailableProducts] = useState([]);
  const [selectedProductForEdit, setSelectedProductForEdit] = useState(null);

  const [showAddProduct, setShowAddProduct] = useState(false);
  const [confirmDeleteItemId, setConfirmDeleteItemId] = useState(null);

  const [showPOD, setShowPOD] = useState(false);
  const [podData, setPodData] = useState(null);

  // Templated slip — a second print path beside Print POD, not a replacement.
  const [showTemplatePick, setShowTemplatePick] = useState(false);
  const [slipTemplates, setSlipTemplates] = useState([]);
  const [templatePrinting, setTemplatePrinting] = useState(false);

  // Courier push / track modals
  const [showPush, setShowPush] = useState(false);
  const [showTrack, setShowTrack] = useState(false);
  // Which partner carried this order. Orders shipped before the multi-courier
  // rollout have no courier recorded, and all of those went via Delhivery.
  const [courierPartner, setCourierPartner] = useState(
    order.courier_partner || null,
  );

  // WhatsApp notifications toggle — defaults from the order's channel-set value,
  // but the admin can flip it ON/OFF here at any time after placement.
  const [whatsappOn, setWhatsappOn] = useState(
    (details?.send_whatsapp ?? order.send_whatsapp ?? true) ? true : false,
  );
  const [whatsappSaving, setWhatsappSaving] = useState(false);

  // Sync fields when details arrive
  useEffect(() => {
    if (details?.remarks != null) setRemarksVal(details.remarks);
    if (details?.utr_number != null) setUtrFieldVal(details.utr_number || "");
    if (details?.invoice_number != null)
      setInvoiceFieldVal(details.invoice_number || "");
    if (details?.send_whatsapp != null) setWhatsappOn(!!details.send_whatsapp);
    if (details?.customer && !gstEditing) {
      setGstValue(details.customer.gst_number || "");
      // With a GSTIN on file the customer's name IS the legal entity name —
      // that is the whole convention, so seed the field from it.
      if (details.customer.gst_number)
        setBusinessName(details.customer.name || "");
    }
  }, [details]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setLocalOrderTotal(details?.total_amount ?? order.total_amount ?? 0);
  }, [details?.total_amount, order.order_id, order.total_amount]);

  useEffect(() => {
    const cust = order.customer;
    if (cust) {
      setEmailValue(cust.email || "");
      setMobileValue(cust.mobile || "");
    }
    setAwbFieldVal(order.awb_number || "");
    setInvoiceFieldVal(order.invoice_number || "");
    setCourierPartner(order.courier_partner || null);
    setLocalPayStatus(order.payment_status);
  }, [order]);

  useEffect(() => {
    loadProducts();
  }, []);

  /* ── Derived lifecycle status ── */
  const lifecycleStatus = deriveStatus({
    invoice_number: invoiceFieldVal,
    awb_number: awbFieldVal,
    paid: localPayStatus === "paid",
    serial_status: details?.serial_status,
  });
  const isFulfilled = lifecycleStatus === "FULFILLED";
  const statusInfo = STATUS_BADGE[lifecycleStatus];

  const loadProducts = async () => {
    try {
      const res = await api
        .get("/dropdowns/products/list", {
          params: { include_price: 1, include_image: 1 },
        })
        .catch(() => api.get("/orders/products/list"));
      setAvailableProducts(res.data || []);
    } catch {
      setAvailableProducts([]);
    }
  };

  const loadAddresses = async () => {
    setLoadingAddresses(true);
    try {
      const custType = order.customer_id ? "online" : "offline";
      const custId = order.customer_id || order.offline_customer_id;
      const res = await api.get(
        `/dropdowns/customers/${custType}/${custId}/addresses`,
      );
      setAvailableAddresses(res.data || []);
      setSelectedAddressId(order.address_id);
      setAddressMode("select");
    } catch {
      toast.error("Failed to load addresses");
    } finally {
      setLoadingAddresses(false);
    }
  };

  const saveAddress = async () => {
    try {
      await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-address`,
        {
          address_id: selectedAddressId,
        },
      );
      setAddressMode("view");
      toast.success("Delivery address updated");
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to update address");
    }
  };

  // A freshly created address is applied to the order; so is an edited one,
  // because reaching the form at all means the staffer is settling THIS order's
  // delivery address. Applying the one they just corrected is a no-op when it
  // was already the order's own.
  const applyAddressToOrder = async (addressId, { createdNew }) => {
    try {
      await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-address`,
        { address_id: addressId },
      );
    } catch {
      toast.warn(
        createdNew
          ? "Address created but could not be applied. Please select it manually."
          : "Address saved but could not be applied to this order.",
      );
    } finally {
      setAddressMode("view");
      onAction && onAction(order.order_id, "refresh");
    }
  };

  const handleAddressCreated = (newAddress) =>
    applyAddressToOrder(newAddress.address_id, { createdNew: true });

  const handleAddressEdited = (updated) => {
    // Keep the picker's copy in step, so reopening it does not show the stale
    // label for the row that was just corrected.
    setAvailableAddresses((prev) =>
      prev.map((a) =>
        a.address_id === updated.address_id ? { ...a, ...updated } : a,
      ),
    );
    return applyAddressToOrder(updated.address_id, { createdNew: false });
  };

  // The picker holds every editable column (see dropdowns.get_customer_addresses),
  // so the form can be seeded without another round trip.
  const addressBeingEdited = availableAddresses.find(
    (a) => Number(a.address_id) === Number(selectedAddressId),
  );

  const saveProduct = async (itemId) => {
    if (!selectedProductForEdit) return;
    try {
      await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-item-product`,
        {
          item_id: itemId,
          product_id: selectedProductForEdit.id,
        },
      );
      toast.success(`Product updated to ${selectedProductForEdit.name}`);
      setEditingProductItemId(null);
      setSelectedProductForEdit(null);
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to update product");
    }
  };

  const handleDeleteItem = async (itemId) => {
    try {
      const res = await api.delete(
        `/orders/${encodeURIComponent(order.order_id)}/items/${itemId}`,
      );
      if (res.data?.order_total != null) {
        setLocalOrderTotal(res.data.order_total);
      }
      toast.success("Item removed from order");
      setConfirmDeleteItemId(null);
      onAction && onAction(order.order_id, "refresh");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Failed to remove item");
      setConfirmDeleteItemId(null);
    }
  };

  const handleItemAdded = () => {
    setShowAddProduct(false);
    onAction && onAction(order.order_id, "refresh");
  };

  const openSerials = async () => {
    setSerialLoading(true);
    try {
      const res = await api.get(
        `/orders/${encodeURIComponent(order.order_id)}/serial_numbers`,
      );
      const normalized = (res.data || []).map(normalizeSerialSlots);
      setSerialItems(normalized);
      setSerialOpen(true);
    } catch {
      toast.error("Failed to load serial numbers");
    } finally {
      setSerialLoading(false);
    }
  };

  /* Every slot filled — the panel has nothing left to assign, so the button
     becomes the export instead. Icon-only: the full label does not fit. */
  const serialsComplete = details?.serial_status === "complete";

  /* The download is gated on there being something to download, NOT on
     completeness. An invoiced order that is one serial short would otherwise
     lose both buttons — the assign panel to isFulfilled, the export to a
     "partial" status — and its serials would be unreachable for good.
     serial_items only carries items that actually hold serials (see
     get_order_details in routes/orders.py). */
  const hasSerials = (details?.serial_items?.length || 0) > 0;

  const downloadSerials = async () => {
    setSerialDownloading(true);
    try {
      await downloadOrderSerials(order.order_id);
    } catch {
      toast.error("Could not build the serial export");
    } finally {
      setSerialDownloading(false);
    }
  };

  const updateSerialAt = useCallback((itemIndex, serialIndex, value) => {
    setSerialItems((prev) =>
      prev.map((item, idx) =>
        idx === itemIndex
          ? {
              ...item,
              serials: item.serials.map((serial, sIdx) =>
                sIdx === serialIndex ? value : serial,
              ),
            }
          : item,
      ),
    );
  }, []);

  const handleSerialAdvance = useCallback((itemIndex, serialIndex, rawValue) => {
    const parts = String(rawValue || "")
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean);

    if (parts.length === 0) return;

    let nextFocusKey = null;

    setSerialItems((prev) => {
      const next = prev.map((item) => ({
        ...item,
        serials: [...item.serials],
      }));
      const positions = next.flatMap((item, idx) =>
        item.serials.map((_, sIdx) => ({
          itemIndex: idx,
          serialIndex: sIdx,
          key: serialInputKey(item.item_id, sIdx),
        })),
      );
      const start = positions.findIndex(
        (pos) =>
          pos.itemIndex === itemIndex && pos.serialIndex === serialIndex,
      );

      if (start === -1) return prev;

      parts.forEach((part, offset) => {
        const pos = positions[start + offset];
        if (!pos) return;
        next[pos.itemIndex].serials[pos.serialIndex] = part;
      });

      nextFocusKey = positions[start + parts.length]?.key || null;
      return next;
    });

    window.setTimeout(() => {
      if (nextFocusKey) serialInputRefs.current[nextFocusKey]?.focus();
    }, 50);
  }, []);

  const handleSerialKeyDown = useCallback(
    (event, itemIndex, serialIndex) => {
      if (event.key !== "Enter" && event.key !== "Tab") return;
      event.preventDefault();
      handleSerialAdvance(itemIndex, serialIndex, event.currentTarget.value);
    },
    [handleSerialAdvance],
  );

  const saveSerials = async () => {
    try {
      await api.post(
        `/orders/${encodeURIComponent(order.order_id)}/serial_numbers/save`,
        {
          entries: serialItems,
        },
      );
      toast.success("Serial numbers saved");
      setSerialOpen(false);
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to save serial numbers");
    }
  };

  const resizeSerialSlots = useCallback((itemId, quantity, removedSerials = []) => {
    const removed = new Set(removedSerials.map((serial) => String(serial).trim()));
    setSerialItems((prev) =>
      prev.map((item) => {
        if (item.item_id !== itemId) return item;
        const keptSerials = (item.serials || []).filter(
          (serial) => !removed.has(String(serial).trim()),
        );
        return normalizeSerialSlots({ ...item, quantity, serials: keptSerials });
      }),
    );
  }, []);

  const getAssignedSerialsForItem = useCallback(
    (itemId) => {
      const openItem = serialItems.find((item) => item.item_id === itemId);
      const detailItem = details?.serial_items?.find(
        (item) => item.item_id === itemId,
      );
      const openSerials = openItem?.serials || [];
      const detailSerials = detailItem?.serials || [];
      const source = openSerials.some((serial) => String(serial || "").trim())
        ? openSerials
        : detailSerials;
      return source
        .map((serial) => String(serial || "").trim())
        .filter(Boolean);
    },
    [details?.serial_items, serialItems],
  );

  const loadAssignedSerialsForItem = useCallback(
    async (itemId) => {
      const localSerials = getAssignedSerialsForItem(itemId);
      if (localSerials.length > 0) return localSerials;

      try {
        const res = await api.get(
          `/orders/${encodeURIComponent(order.order_id)}/serial_numbers`,
        );
        const normalized = (res.data || []).map(normalizeSerialSlots);
        if (serialOpen) setSerialItems(normalized);
        const item = normalized.find((entry) => entry.item_id === itemId);
        return (item?.serials || [])
          .map((serial) => String(serial || "").trim())
          .filter(Boolean);
      } catch {
        return localSerials;
      }
    },
    [getAssignedSerialsForItem, order.order_id, serialOpen],
  );

  const requiredSerialRemovals = (item, quantity, assignedSerials) => {
    const decreaseBy = Math.max(0, Number(item.quantity) - quantity);
    return Math.max(
      Math.min(decreaseBy, assignedSerials.length),
      Math.max(0, assignedSerials.length - quantity),
    );
  };

  const applyItemQuantity = async (item, quantity, removeSerials = []) => {
    try {
      const res = await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-item-quantity`,
        {
          item_id: item.item_id,
          quantity,
          remove_serials: removeSerials,
        },
      );
      if (res.data?.order_total != null) {
        setLocalOrderTotal(res.data.order_total);
      }
      resizeSerialSlots(item.item_id, quantity, removeSerials);
      setEditingQuantityItemId(null);
      setEditingQuantity("");
      setSerialRemovalPrompt(null);
      setSelectedSerialsToRemove([]);
      toast.success("Quantity updated");
      onAction && onAction(order.order_id, "refresh");
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (err?.response?.status === 409 && detail?.serials?.length) {
        const required = detail.required_remove_count || 1;
        setSerialRemovalPrompt({
          item,
          newQuantity: quantity,
          required,
          serials: detail.serials,
        });
        setSelectedSerialsToRemove(detail.serials.slice(-required));
        return;
      }
      toast.error(detail?.message || detail || "Failed to update quantity");
    }
  };

  const saveItemQuantity = async (item) => {
    const quantity = Number.parseInt(editingQuantity, 10);
    if (!Number.isFinite(quantity) || quantity < 1) {
      toast.warn("Quantity must be at least 1");
      return;
    }

    if (quantity === Number(item.quantity)) {
      setEditingQuantityItemId(null);
      setEditingQuantity("");
      return;
    }

    const assignedSerials = await loadAssignedSerialsForItem(item.item_id);
    const required = requiredSerialRemovals(item, quantity, assignedSerials);
    if (quantity < Number(item.quantity) && required > 0) {
      setSerialRemovalPrompt({
        item,
        newQuantity: quantity,
        required,
        serials: assignedSerials,
      });
      setSelectedSerialsToRemove(assignedSerials.slice(-required));
      return;
    }

    await applyItemQuantity(item, quantity);
  };

  const toggleSerialRemoval = (serial) => {
    setSelectedSerialsToRemove((prev) => {
      if (prev.includes(serial)) {
        return prev.filter((value) => value !== serial);
      }
      if (serialRemovalPrompt && prev.length >= serialRemovalPrompt.required) {
        return prev;
      }
      return [...prev, serial];
    });
  };

  const confirmQuantityDecrease = async () => {
    if (!serialRemovalPrompt) return;
    await applyItemQuantity(
      serialRemovalPrompt.item,
      serialRemovalPrompt.newQuantity,
      selectedSerialsToRemove,
    );
  };

  const saveUtrField = async () => {
    try {
      const res = await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-utr`,
        {
          utr_number: utrFieldVal,
          notify_accounts: utrNotifyAccounts && !!utrFieldVal.trim(),
        },
      );
      if (res.data?.mac_request_id) {
        toast.success(
          `UTR sent for verification — the Mac will match ${fmtCurrency(localOrderTotal)} against the bank SMS`,
        );
      } else if (res.data?.accounts_notified) {
        toast.success(
          `UTR saved — accounts asked to confirm ${fmtCurrency(localOrderTotal)}`,
        );
      } else if (res.data?.accounts_error) {
        toast.warn(
          `UTR saved, but WhatsApp to accounts failed: ${res.data.accounts_error}`,
        );
      } else {
        toast.success("UTR number updated");
      }
      setUtrFieldEditing(false);
      setUtrNotifyAccounts(false);
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to update UTR number");
    }
  };

  const saveAwbField = async () => {
    try {
      await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-awb`,
        {
          awb_number: awbFieldVal,
        },
      );
      toast.success("AWB number updated");
      setAwbFieldEditing(false);
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to update AWB number");
    }
  };

  const saveInvoiceField = async () => {
    try {
      await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-invoice-number`,
        {
          invoice_number: invoiceFieldVal,
        },
      );
      toast.success("Invoice number updated");
      setInvoiceFieldEditing(false);
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to update invoice number");
      return;
    }
    const invoiceNo = invoiceFieldVal.match(INVOICE_NO_RE)?.[0];
    if (!invoiceSendWa || !invoiceNo) return;
    setInvoiceSendWa(false);
    const c = details?.customer || order.customer;
    try {
      const res = await api.post(
        "/chat/send-invoice",
        { invoice_number: invoiceNo, phone: c?.mobile || "", name: c?.name || "" },
        { timeout: 60000 },
      );
      if (res.data?.success) toast.success(`Invoice ${invoiceNo} sent on WhatsApp`);
      else toast.warn(res.data?.detail || "Invoice not sent on WhatsApp");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Invoice saved, but WhatsApp send failed");
    }
  };

  const toggleWhatsapp = async () => {
    const next = !whatsappOn;
    setWhatsappOn(next); // optimistic
    setWhatsappSaving(true);
    try {
      await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-whatsapp`,
        { send_whatsapp: next },
      );
      toast.success(
        next ? "WhatsApp notifications ON" : "WhatsApp notifications OFF",
      );
      // Refresh row + details (WS also broadcasts to other clients).
      onAction && onAction(order.order_id, "refresh");
    } catch {
      setWhatsappOn(!next); // revert
      toast.error("Failed to update WhatsApp setting");
    } finally {
      setWhatsappSaving(false);
    }
  };

  const handleInvoice = () =>
    onAction && onAction(order.order_id, "create-invoice");

  // ── Print invoice — opens the Zoho PDF in a new tab ──
  const handlePrintInvoice = () =>
    onAction && onAction(order.order_id, "download-invoice");

  const saveRemarks = async () => {
    try {
      await onAction(order.order_id, "update-remarks", remarksVal);
      toast.success("Remarks saved");
      setRemarksEditing(false);
    } catch {
      toast.error("Failed to save remarks");
    }
  };

  const saveEmail = async () => {
    try {
      await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-email`,
        {
          email: emailValue.trim(),
        },
      );
      toast.success("Email updated");
      setEmailEditing(false);
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to update email");
    }
  };

  const saveGst = async () => {
    const gst = gstValue.trim().toUpperCase();
    const legalName = businessName.trim();
    if (gst && !/^[0-9A-Z]{15}$/.test(gst)) {
      toast.warn("GSTIN must be exactly 15 letters/digits");
      return;
    }
    if (gst && !legalName) {
      toast.warn("Enter the business legal name — the invoice is raised to it");
      return;
    }
    setGstSaving(true);
    try {
      await api.put(`/orders/${encodeURIComponent(order.order_id)}/update-gst`, {
        gst_number: gst,
        business_name: legalName,
      });
      setGstValue(gst);
      toast.success(
        gst ? "GST details saved — invoice will use the business name" : "GST cleared",
      );
      setGstEditing(false);
      onAction && onAction(order.order_id, "refresh");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Failed to save GST details");
    } finally {
      setGstSaving(false);
    }
  };

  const saveMobile = async () => {
    try {
      await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-mobile`,
        {
          mobile: mobileValue.trim(),
        },
      );
      toast.success("Mobile updated");
      setMobileEditing(false);
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to update mobile");
    }
  };

  const saveItemPrice = async (itemId) => {
    try {
      const newPrice = parseFloat(editingPrice);
      if (isNaN(newPrice) || newPrice < 0) {
        toast.warn("Invalid price");
        return;
      }
      const res = await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/update-item-price`,
        {
          item_id: itemId,
          unit_price: newPrice,
        },
      );
      if (res.data?.order_total != null) {
        setLocalOrderTotal(res.data.order_total);
      }
      toast.success("Price updated");
      setEditingItemId(null);
      setEditingPrice("");
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to update item price");
    }
  };

  const handleReject = async () => {
    try {
      await api.put(`/orders/${encodeURIComponent(order.order_id)}/reject`);
      toast.success("Order rejected");
      setLocalOrderStatus("REJECTED");
      setConfirmReject(false);
      onAction && onAction(order.order_id, "refresh");
      onClose();
    } catch {
      toast.error("Failed to reject order");
    }
  };

  const handleUnreject = async () => {
    try {
      const res = await api.put(
        `/orders/${encodeURIComponent(order.order_id)}/unreject`,
      );
      toast.success("Order restored");
      setLocalOrderStatus(res.data?.order_status || "PEND");
      onAction && onAction(order.order_id, "refresh");
    } catch {
      toast.error("Failed to unreject order");
    }
  };

  const [cloning, setCloning] = useState(false);
  const handleClone = async () => {
    if (
      !window.confirm(
        `Place ${order.order_id} again for ${cust?.name || "this customer"}, dated today?`,
      )
    )
      return;
    setCloning(true);
    try {
      const res = await api.post(
        `/orders/${encodeURIComponent(order.order_id)}/clone`,
      );
      toast.success(`Order ${res.data.order_id} created`);
      onAction && onAction(order.order_id, "refresh");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Failed to clone order");
    } finally {
      setCloning(false);
    }
  };

  const handlePrintOfflinePOD = async () => {
    try {
      const res = await api.get(
        `/delhivery/pod-data/${encodeURIComponent(order.order_id)}`,
      );
      setPodData(res.data);
      setShowPOD(true);
    } catch {
      setPodData({
        order_id: order.order_id,
        created_at: order.created_at,
        items: [],
        address: {},
        seller: {},
      });
      setShowPOD(true);
    }
  };

  /* Templates are fetched when the button is pressed, not on open — most times
     this lightbox opens nobody is printing a branded slip. */
  const openTemplatePick = async () => {
    setTemplatePrinting(true);
    try {
      const res = await api.get("/bulk-orders/templates");
      setSlipTemplates(res.data || []);
    } catch {
      setSlipTemplates([]);
      toast.error("Could not load slip templates");
    } finally {
      setTemplatePrinting(false);
      setShowTemplatePick(true);
    }
  };

  const printWithTemplate = async (template, size) => {
    try {
      const res = await api.get(
        `/delhivery/pod-data/${encodeURIComponent(order.order_id)}`,
      );
      if (!printBulkSlips({ slips: [res.data], template, size })) {
        toast.error("Popup blocked — allow popups for this site");
        return;
      }
      setShowTemplatePick(false);
    } catch {
      toast.error("Could not load the slip data for this order");
    }
  };

  const hasAwb = !!(awbFieldVal && awbFieldVal !== "To be assigned");
  // Only resolve a courier once a shipment actually exists — an unshipped order
  // has no partner yet, and defaulting it to Delhivery would mislabel the button.
  const activeCourier = hasAwb
    ? (courierPartner || details?.courier_partner || DEFAULT_COURIER).toLowerCase()
    : null;
  const activeTheme = courierTheme(activeCourier);

  const cust = details?.customer || order.customer;
  // Offline orders get rejected because staff mis-keyed them, so rejecting one
  // also zeroes its value server-side (routes/orders.py reject_order).
  const isOfflineOrder =
    String(details?.channel ?? order.channel ?? "").trim().toLowerCase() ===
    "offline";
  const currentInvoice =
    invoiceFieldVal || details?.invoice_number || order.invoice_number;
  const currentOrderStatus = details?.order_status ?? localOrderStatus;

  // Whether a printable Zoho invoice exists.
  // We check the invoice number is a real value (not blank / "NA" / placeholder).
  // We do NOT gate on invoice_id because it is typically not included in the
  // orders list or lightbox details payload sent to the frontend.
  const hasZohoInvoice = !!(
    currentInvoice &&
    currentInvoice.trim() !== "" &&
    currentInvoice.trim().toUpperCase() !== "NA"
  );

  /* ── Reusable inline field renderer ── */
  const InlineField = ({
    label,
    value,
    editing,
    onEdit,
    onSave,
    onCancel,
    onChange,
    mono = false,
    placeholder = "",
    extra = null,
  }) => (
    <div className="form-field">
      <label className="form-label">{label}</label>
      {editing ? (
        <>
          <input
            className="form-input"
            style={
              mono ? { fontFamily: "'DM Mono',monospace", fontSize: 12.5 } : {}
            }
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={placeholder}
            onKeyDown={(e) => {
              if (e.key === "Enter") onSave();
              if (e.key === "Escape") onCancel();
            }}
            autoFocus
          />
          {extra}
          <div style={{ display: "flex", gap: 7, marginTop: 5 }}>
            <button
              className="lb-btn lb-btn-primary lb-btn-sm"
              onClick={onSave}
            >
              Save
            </button>
            <button
              className="lb-btn lb-btn-secondary lb-btn-sm"
              onClick={onCancel}
            >
              Cancel
            </button>
          </div>
        </>
      ) : (
        <div
          onClick={isFulfilled ? undefined : onEdit}
          style={{
            padding: "9px 11px",
            background: "var(--surface2)",
            border: "1px solid var(--border)",
            borderRadius: "var(--radius)",
            fontSize: mono ? 12.5 : 13,
            cursor: isFulfilled ? "default" : "pointer",
            fontFamily: mono ? "'DM Mono',monospace" : "inherit",
            color: value
              ? mono
                ? "var(--green)"
                : "var(--text)"
              : "var(--text3)",
            minHeight: 40,
            display: "flex",
            alignItems: "center",
            opacity: isFulfilled ? 0.7 : 1,
          }}
        >
          {value ||
            (isFulfilled ? "—" : `Click to add ${label.toLowerCase()}…`)}
        </div>
      )}
    </div>
  );

  return (
    <>
      {serialRemovalPrompt && (
        <div className="serial-remove-overlay">
          <div className="serial-remove-modal">
            <div className="serial-remove-title">Select Serials to Remove</div>
            <div className="serial-remove-copy">
              Quantity will become {serialRemovalPrompt.newQuantity}. Select{" "}
              {serialRemovalPrompt.required} assigned serial
              {serialRemovalPrompt.required > 1 ? "s" : ""} to remove from{" "}
              {serialRemovalPrompt.item.product_name}.
            </div>
            <div className="serial-remove-list">
              {serialRemovalPrompt.serials.map((serial) => (
                <label className="serial-remove-option" key={serial}>
                  <input
                    type="checkbox"
                    checked={selectedSerialsToRemove.includes(serial)}
                    onChange={() => toggleSerialRemoval(serial)}
                  />
                  <span>{serial}</span>
                </label>
              ))}
            </div>
            <div className="serial-remove-footer">
              <span className="serial-remove-count">
                {selectedSerialsToRemove.length}/{serialRemovalPrompt.required}{" "}
                selected
              </span>
              <button
                className="lb-btn lb-btn-secondary lb-btn-sm"
                onClick={() => {
                  setSerialRemovalPrompt(null);
                  setSelectedSerialsToRemove([]);
                }}
              >
                Cancel
              </button>
              <button
                className="lb-btn lb-btn-primary lb-btn-sm"
                disabled={
                  selectedSerialsToRemove.length !== serialRemovalPrompt.required
                }
                onClick={confirmQuantityDecrease}
              >
                Update Quantity
              </button>
            </div>
          </div>
        </div>
      )}
      <div
        className="lb-overlay"
        onClick={(e) => e.target === e.currentTarget && onClose()}
      >
        <div className="lb-panel">
          {/* ── HEADER ── */}
          <div className="lb-header">
            <div>
              <div className="lb-title">Order Details</div>
              <div className="lb-subtitle">{order.order_id}</div>
            </div>
            <div
              style={{
                display: "flex",
                gap: 8,
                alignItems: "center",
                flexWrap: "wrap",
              }}
            >
              {/* Auto-derived lifecycle badge */}
              <span className={`badge ${statusInfo.cls}`}>
                {statusInfo.label}
              </span>
              <PaymentBadge status={localPayStatus} />
              {currentOrderStatus === "REJECTED" && (
                <span className="badge badge-red">Rejected</span>
              )}
              {hasAwb && (
                <>
                  {activeTheme && (
                    <span
                      className={`badge ${activeTheme.badgeClass}`}
                      title={`Shipped via ${activeTheme.label}`}
                    >
                      {activeTheme.icon} {activeTheme.label}
                    </span>
                  )}
                  <span
                    style={{
                      fontFamily: "'DM Mono',monospace",
                      fontSize: 11,
                      color: activeTheme?.cssVar || "var(--accent)",
                      fontWeight: 600,
                    }}
                  >
                    AWB: {awbFieldVal}
                  </span>
                </>
              )}
              <button className="lb-close" onClick={onClose}>
                ✕
              </button>
            </div>
          </div>

          <div className="lb-body">
            {/* ── LEFT COLUMN ── */}
            <div className="lb-section">
              {/* Customer & Order */}
              <div>
                <div className="lb-section-title">Customer & Order</div>
                <div className="lb-info-grid">
                  <div className="lb-info-card">
                    <div className="lb-info-label">Customer</div>
                    <div className="lb-info-value">
                      {cust?.name || "—"}
                      {gstValue && (
                        <span
                          className="badge badge-blue"
                          style={{ fontSize: 10, marginLeft: 6 }}
                          title="GST buyer — this is the business legal name"
                        >
                          GST
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="lb-info-card">
                    <div className="lb-info-label">Mobile</div>
                    <div className="lb-info-value">
                      {mobileEditing ? (
                        <input
                          className="inline-edit-input"
                          value={mobileValue}
                          onChange={(e) => setMobileValue(e.target.value)}
                          onBlur={saveMobile}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") saveMobile();
                            if (e.key === "Escape") {
                              setMobileEditing(false);
                              setMobileValue(cust?.mobile || "");
                            }
                          }}
                          autoFocus
                        />
                      ) : (
                        <>
                          <span style={{ fontFamily: "'DM Mono',monospace" }}>
                            {cust?.mobile || "—"}
                          </span>
                          {!isFulfilled && (
                            <span
                              className="edit-icon"
                              onClick={() => setMobileEditing(true)}
                              title="Edit mobile"
                            >
                              ✏️
                            </span>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                  <div className="lb-info-card">
                    <div className="lb-info-label">Email</div>
                    <div className="lb-info-value">
                      {emailEditing ? (
                        <input
                          className="inline-edit-input"
                          type="email"
                          value={emailValue}
                          onChange={(e) => setEmailValue(e.target.value)}
                          onBlur={saveEmail}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") saveEmail();
                            if (e.key === "Escape") {
                              setEmailEditing(false);
                              setEmailValue(cust?.email || "");
                            }
                          }}
                          autoFocus
                        />
                      ) : (
                        <>
                          <span>{cust?.email || "—"}</span>
                          {!isFulfilled && (
                            <span
                              className="edit-icon"
                              onClick={() => setEmailEditing(true)}
                              title="Edit email"
                            >
                              ✏️
                            </span>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                  <div className="lb-info-card">
                    <div className="lb-info-label">Channel</div>
                    <div className="lb-info-value">{order.channel || "—"}</div>
                  </div>
                  {details?.affiliate_name && (
                    <div className="lb-info-card">
                      <div className="lb-info-label">Affiliate</div>
                      <div className="lb-info-value">
                        {details.affiliate_name}
                      </div>
                    </div>
                  )}
                  <div className="lb-info-card">
                    <div className="lb-info-label">Created</div>
                    {/* Date AND time — staff reconciling a counter sale need to
                        tell apart two orders placed the same day. fmtDateTime
                        already exists in ./helpers for exactly this. */}
                    <div className="lb-info-value">
                      {fmtDateTime(order.created_at)}
                    </div>
                  </div>
                  <div className="lb-info-card">
                    <div className="lb-info-label">Amount</div>
                    <div className="lb-info-value">
                      {fmtCurrency(localOrderTotal)}
                    </div>
                  </div>
                  <div className="lb-info-card">
                    <div className="lb-info-label">Payment Type</div>
                    <div className="lb-info-value">
                      {order.payment_type || "—"}
                    </div>
                  </div>
                  <div className="lb-info-card">
                    <div className="lb-info-label">Paid via</div>
                    <div className="lb-info-value">{paidVia(order)}</div>
                  </div>
                  {details?.fulfillment_status != null && (
                    <div className="lb-info-card">
                      <div className="lb-info-label">Fulfillment</div>
                      <div className="lb-info-value">
                        <FulfillmentBadge status={details.fulfillment_status} />
                      </div>
                    </div>
                  )}
                </div>

                {/* ── GST invoicing ──
                    Orders arrive from channels that never ask for GST, and the
                    buyer asks for a GST invoice afterwards. Zoho invoices the
                    customer's name, so a GST buyer's name has to become the
                    legal entity name — set both here BEFORE pressing Invoice. */}
                <div style={{ marginTop: 10 }}>
                  {gstEditing ? (
                    <div
                      style={{
                        border: "1px solid var(--border)",
                        borderRadius: "var(--radius)",
                        padding: 12,
                        background: "var(--surface2)",
                      }}
                    >
                      <div className="remarks-utr-row" style={{ marginBottom: 8 }}>
                        <div className="form-field">
                          <label className="form-label">GSTIN</label>
                          <input
                            className="form-input"
                            style={{
                              fontFamily: "'DM Mono',monospace",
                              fontSize: 12.5,
                            }}
                            value={gstValue}
                            maxLength={15}
                            placeholder="15 characters — blank to clear"
                            onChange={(e) =>
                              setGstValue(e.target.value.toUpperCase())
                            }
                            autoFocus
                          />
                        </div>
                        <div className="form-field">
                          <label className="form-label">Business Legal Name</label>
                          <input
                            className="form-input"
                            value={businessName}
                            placeholder="As printed on the GST certificate"
                            onChange={(e) => setBusinessName(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") saveGst();
                              if (e.key === "Escape") setGstEditing(false);
                            }}
                          />
                        </div>
                      </div>
                      <div
                        style={{
                          fontSize: 11,
                          color: "var(--text3)",
                          marginBottom: 8,
                        }}
                      >
                        The invoice is raised to the business name — it replaces
                        the customer's own name. The delivery address keeps the
                        person.
                      </div>
                      <div style={{ display: "flex", gap: 7 }}>
                        <button
                          className="lb-btn lb-btn-primary lb-btn-sm"
                          onClick={saveGst}
                          disabled={gstSaving}
                        >
                          {gstSaving ? "Saving…" : "Save"}
                        </button>
                        <button
                          className="lb-btn lb-btn-secondary lb-btn-sm"
                          onClick={() => {
                            setGstEditing(false);
                            setGstValue(details?.customer?.gst_number || "");
                            setBusinessName(
                              details?.customer?.gst_number
                                ? details?.customer?.name || ""
                                : "",
                            );
                          }}
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div
                      onClick={isFulfilled ? undefined : () => setGstEditing(true)}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                        padding: "9px 11px",
                        background: "var(--surface2)",
                        border: "1px solid var(--border)",
                        borderRadius: "var(--radius)",
                        fontSize: 12.5,
                        cursor: isFulfilled ? "default" : "pointer",
                        opacity: isFulfilled ? 0.7 : 1,
                      }}
                      title={
                        isFulfilled
                          ? "Invoice already raised — change it in Zoho"
                          : "Set GSTIN and business legal name before invoicing"
                      }
                    >
                      <span
                        style={{ color: "var(--text3)", fontSize: 11.5 }}
                      >
                        GST Invoice
                      </span>
                      {gstValue ? (
                        <span
                          style={{
                            fontFamily: "'DM Mono',monospace",
                            color: "var(--green)",
                          }}
                        >
                          {gstValue}
                        </span>
                      ) : (
                        <span style={{ color: "var(--text3)" }}>
                          {isFulfilled ? "—" : "Not set — click to add GSTIN"}
                        </span>
                      )}
                      {!isFulfilled && (
                        <span className="edit-icon" style={{ marginLeft: "auto" }}>
                          ✏️
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </div>

              {loading && (
                <div style={{ color: "var(--text3)", fontSize: 12.5 }}>
                  Loading details…
                </div>
              )}

              {/* ── DELIVERY ADDRESS ── */}
              {(details?.address || !loading) && (
                <div>
                  <div
                    className="lb-section-title"
                    style={{ display: "flex", alignItems: "center", gap: 8 }}
                  >
                    Delivery Address
                    {addressMode === "view" && !isFulfilled && (
                      <div style={{ display: "flex", gap: 6 }}>
                        <span
                          className="edit-icon"
                          onClick={loadAddresses}
                          title="Change address"
                          style={{ cursor: "pointer" }}
                        >
                          ✏️
                        </span>
                        <button
                          className="lb-btn lb-btn-secondary lb-btn-sm"
                          onClick={() => setAddressMode("add")}
                          style={{ fontSize: 11, padding: "2px 8px" }}
                        >
                          ➕ New
                        </button>
                      </div>
                    )}
                  </div>
                  {addressMode === "view" && details?.address && (
                    <div
                      className="lb-info-card"
                      style={{ lineHeight: 1.6, fontSize: 13 }}
                    >
                      <strong>{details.address.name}</strong> ·{" "}
                      {details.address.mobile}
                      <br />
                      {details.address.address_line}, {details.address.city},{" "}
                      {details.address.state_name} — {details.address.pincode}
                      {details.address.landmark && (
                        <span> ({details.address.landmark})</span>
                      )}
                    </div>
                  )}
                  {addressMode === "select" && (
                    <div
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        gap: 8,
                      }}
                    >
                      {loadingAddresses ? (
                        <div style={{ color: "var(--text3)", fontSize: 12.5 }}>
                          Loading addresses…
                        </div>
                      ) : (
                        <>
                          <select
                            value={selectedAddressId || ""}
                            onChange={(e) =>
                              setSelectedAddressId(parseInt(e.target.value))
                            }
                            className="form-select"
                          >
                            <option value="">Select Address</option>
                            {availableAddresses.map((addr) => (
                              <option
                                key={addr.address_id}
                                value={addr.address_id}
                              >
                                {addr.label ||
                                  `${addr.address_line}, ${addr.city}`}
                              </option>
                            ))}
                          </select>
                          {/* Preview of the highlighted row, so the staffer can
                              see what they are about to apply or correct — the
                              dropdown label is only the first line of it. */}
                          {addressBeingEdited && (
                            <div
                              className="lb-info-card"
                              style={{ lineHeight: 1.6, fontSize: 12.5 }}
                            >
                              {addressBeingEdited.name && (
                                <>
                                  <strong>{addressBeingEdited.name}</strong>
                                  {addressBeingEdited.mobile
                                    ? ` · ${addressBeingEdited.mobile}`
                                    : ""}
                                  <br />
                                </>
                              )}
                              {addressBeingEdited.address_line}
                              {addressBeingEdited.locality
                                ? `, ${addressBeingEdited.locality}`
                                : ""}
                              , {addressBeingEdited.city},{" "}
                              {addressBeingEdited.state_name} —{" "}
                              {addressBeingEdited.pincode}
                              {addressBeingEdited.landmark && (
                                <span> ({addressBeingEdited.landmark})</span>
                              )}
                            </div>
                          )}
                          <div
                            style={{ display: "flex", gap: 7, flexWrap: "wrap" }}
                          >
                            <button
                              className="lb-btn lb-btn-primary lb-btn-sm"
                              onClick={saveAddress}
                              disabled={!selectedAddressId}
                            >
                              Save
                            </button>
                            <button
                              className="lb-btn lb-btn-secondary lb-btn-sm"
                              onClick={() => setAddressMode("edit")}
                              disabled={!addressBeingEdited}
                              title={
                                addressBeingEdited
                                  ? "Correct this address instead of retyping it"
                                  : "Pick an address first"
                              }
                            >
                              ✏️ Edit This
                            </button>
                            <button
                              className="lb-btn lb-btn-secondary lb-btn-sm"
                              onClick={() => setAddressMode("add")}
                            >
                              ➕ Add New Instead
                            </button>
                            <button
                              className="lb-btn lb-btn-secondary lb-btn-sm"
                              onClick={() => setAddressMode("view")}
                            >
                              Cancel
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  )}
                  {addressMode === "edit" && addressBeingEdited && (
                    <AddAddressForm
                      order={order}
                      address={addressBeingEdited}
                      onSaved={handleAddressEdited}
                      onCancel={() => setAddressMode("select")}
                    />
                  )}
                  {addressMode === "add" && (
                    <AddAddressForm
                      order={order}
                      onSaved={handleAddressCreated}
                      onCancel={() => setAddressMode("view")}
                    />
                  )}
                </div>
              )}

              {/* ── NOTES: Remarks + UTR + AWB + Invoice Number ── */}
              <div>
                <div className="lb-section-title">Notes & References</div>

                {/* Row 1: Remarks + UTR */}
                <div className="remarks-utr-row" style={{ marginBottom: 10 }}>
                  {/* Remarks */}
                  <div className="form-field">
                    <label className="form-label">Remarks</label>
                    {remarksEditing ? (
                      <>
                        <textarea
                          className="remarks-input"
                          value={remarksVal}
                          onChange={(e) => setRemarksVal(e.target.value)}
                          placeholder="Add a remark…"
                        />
                        <div style={{ display: "flex", gap: 7, marginTop: 5 }}>
                          <button
                            className="lb-btn lb-btn-primary lb-btn-sm"
                            onClick={saveRemarks}
                          >
                            Save
                          </button>
                          <button
                            className="lb-btn lb-btn-secondary lb-btn-sm"
                            onClick={() => setRemarksEditing(false)}
                          >
                            Cancel
                          </button>
                        </div>
                      </>
                    ) : (
                      <div
                        onClick={
                          isFulfilled
                            ? undefined
                            : () => setRemarksEditing(true)
                        }
                        style={{
                          padding: "9px 11px",
                          background: "var(--surface2)",
                          border: "1px solid var(--border)",
                          borderRadius: "var(--radius)",
                          fontSize: 13,
                          cursor: isFulfilled ? "default" : "pointer",
                          color: remarksVal ? "var(--text)" : "var(--text3)",
                          minHeight: 54,
                          opacity: isFulfilled ? 0.7 : 1,
                        }}
                      >
                        {remarksVal ||
                          (isFulfilled ? "—" : "Click to add a remark…")}
                      </div>
                    )}
                  </div>

                  {/* UTR */}
                  <InlineField
                    label="UTR / Ref No."
                    value={utrFieldVal}
                    editing={utrFieldEditing}
                    onEdit={() => setUtrFieldEditing(true)}
                    onSave={saveUtrField}
                    onCancel={() => {
                      setUtrFieldEditing(false);
                      setUtrNotifyAccounts(false);
                    }}
                    onChange={setUtrFieldVal}
                    mono
                    placeholder="Transaction reference…"
                    extra={
                      // Offline orders are created "paid" before any money is
                      // seen, so they still need the Mac/accounts check. The
                      // server skips it if a payment is already recorded.
                      (localPayStatus !== "paid" || isOfflineOrder) && (
                        <label
                          style={{
                            display: "flex",
                            alignItems: "flex-start",
                            gap: 7,
                            marginTop: 7,
                            fontSize: 12,
                            lineHeight: 1.45,
                            color: "var(--text2)",
                            cursor: "pointer",
                          }}
                        >
                          <input
                            type="checkbox"
                            checked={utrNotifyAccounts}
                            onChange={(e) => setUtrNotifyAccounts(e.target.checked)}
                            style={{ marginTop: 2 }}
                          />
                          <span>
                            Full amount <strong>{fmtCurrency(localOrderTotal)}</strong>{" "}
                            received — send this UTR for verification. The Mac
                            matches it against the bank SMS (accounts can still
                            confirm on WhatsApp). Part payment? Type it in the
                            accounts chat instead.
                          </span>
                        </label>
                      )
                    }
                  />
                </div>

                {/* Row 2: AWB + Invoice Number */}
                <div className="remarks-utr-row">
                  <InlineField
                    label="AWB / Waybill No."
                    value={awbFieldVal}
                    editing={awbFieldEditing}
                    onEdit={() => setAwbFieldEditing(true)}
                    onSave={saveAwbField}
                    onCancel={() => setAwbFieldEditing(false)}
                    onChange={setAwbFieldVal}
                    mono
                    placeholder="Courier tracking number…"
                  />
                  <InlineField
                    label="Invoice Number"
                    value={invoiceFieldVal}
                    editing={invoiceFieldEditing}
                    onEdit={() => setInvoiceFieldEditing(true)}
                    onSave={saveInvoiceField}
                    onCancel={() => {
                      setInvoiceFieldEditing(false);
                      setInvoiceSendWa(false);
                    }}
                    onChange={setInvoiceFieldVal}
                    mono
                    placeholder="e.g. INV-20240101-001…"
                    extra={
                      INVOICE_NO_RE.test(invoiceFieldVal) && (
                        <label
                          style={{
                            display: "flex",
                            alignItems: "flex-start",
                            gap: 7,
                            marginTop: 7,
                            fontSize: 12,
                            lineHeight: 1.45,
                            color: "var(--text2)",
                            cursor: "pointer",
                          }}
                        >
                          <input
                            type="checkbox"
                            checked={invoiceSendWa}
                            onChange={(e) => setInvoiceSendWa(e.target.checked)}
                            style={{ marginTop: 2 }}
                          />
                          <span>
                            Also send the invoice PDF to{" "}
                            <strong>{cust?.mobile || "the customer"}</strong> on WhatsApp.
                          </span>
                        </label>
                      )
                    }
                  />
                </div>
              </div>

            </div>

            {/* ── RIGHT COLUMN ── */}
            <div className="lb-section">
              {/* Items list */}
              {details?.items?.length > 0 && (
                <div>
                  <div
                    className="lb-section-title"
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                    }}
                  >
                    <span>Items ({details.items.length})</span>
                    {!isFulfilled && (
                      <button
                        className="lb-btn lb-btn-secondary lb-btn-sm"
                        onClick={() => setShowAddProduct((v) => !v)}
                        style={{ fontSize: 11 }}
                      >
                        {showAddProduct ? "✕ Cancel" : "➕ Add Product"}
                      </button>
                    )}
                  </div>
                  <div className="lb-items-table-wrap">
                    <table className="lb-items-table">
                      <thead>
                        <tr>
                          <th>Product</th>
                          <th>Qty</th>
                          <th>Unit Price</th>
                          <th>Total</th>
                          {!isFulfilled && <th></th>}
                        </tr>
                      </thead>
                      <tbody>
                        {details.items.map((it) => (
                          <tr key={it.item_id} style={{ overflow: "visible" }}>
                            <td
                              style={{
                                overflow: "visible",
                                position: "relative",
                              }}
                            >
                              {!isFulfilled &&
                              editingProductItemId === it.item_id ? (
                                <div
                                  style={{
                                    display: "flex",
                                    gap: 6,
                                    alignItems: "center",
                                    overflow: "visible",
                                  }}
                                >
                                  <div
                                    style={{
                                      flex: 1,
                                      position: "relative",
                                      overflow: "visible",
                                    }}
                                  >
                                    <ProductSearchInput
                                      products={availableProducts}
                                      value={selectedProductForEdit?.id}
                                      onChange={(p) =>
                                        setSelectedProductForEdit(p)
                                      }
                                      placeholder="Search product…"
                                    />
                                  </div>
                                  <button
                                    className="lb-btn lb-btn-primary lb-btn-sm"
                                    onClick={() => saveProduct(it.item_id)}
                                    disabled={!selectedProductForEdit}
                                  >
                                    ✓
                                  </button>
                                  <button
                                    className="lb-btn lb-btn-secondary lb-btn-sm"
                                    onClick={() => {
                                      setEditingProductItemId(null);
                                      setSelectedProductForEdit(null);
                                    }}
                                  >
                                    ✕
                                  </button>
                                </div>
                              ) : (
                                <div
                                  style={{
                                    display: "flex",
                                    alignItems: "center",
                                    gap: 6,
                                  }}
                                >
                                  <span>{it.product_name}</span>
                                  {!isFulfilled && (
                                    <span
                                      className="edit-icon"
                                      onClick={() => {
                                        setEditingProductItemId(it.item_id);
                                        setSelectedProductForEdit(null);
                                      }}
                                      title="Edit product"
                                    >
                                      ✏️
                                    </span>
                                  )}
                                </div>
                              )}
                            </td>
                            <td>
                              {!isFulfilled &&
                              editingQuantityItemId === it.item_id ? (
                                <div className="inline-qty-editor">
                                  <input
                                    className="inline-edit-input qty-edit-input"
                                    type="number"
                                    min="1"
                                    step="1"
                                    value={editingQuantity}
                                    onChange={(e) =>
                                      setEditingQuantity(e.target.value)
                                    }
                                    onKeyDown={(e) => {
                                      if (e.key === "Enter")
                                        saveItemQuantity(it);
                                      if (e.key === "Escape") {
                                        setEditingQuantityItemId(null);
                                        setEditingQuantity("");
                                      }
                                    }}
                                    autoFocus
                                  />
                                  <button
                                    className="lb-btn lb-btn-primary lb-btn-sm"
                                    onClick={() => saveItemQuantity(it)}
                                  >
                                    ✓
                                  </button>
                                  <button
                                    className="lb-btn lb-btn-secondary lb-btn-sm"
                                    onClick={() => {
                                      setEditingQuantityItemId(null);
                                      setEditingQuantity("");
                                    }}
                                  >
                                    ✕
                                  </button>
                                </div>
                              ) : (
                                <div
                                  style={{
                                    display: "flex",
                                    alignItems: "center",
                                    gap: 6,
                                  }}
                                >
                                  <span>{it.quantity}</span>
                                  {!isFulfilled && (
                                    <span
                                      className="edit-icon"
                                      onClick={() => {
                                        setEditingQuantityItemId(it.item_id);
                                        setEditingQuantity(String(it.quantity));
                                      }}
                                      title="Edit quantity"
                                    >
                                      ✏️
                                    </span>
                                  )}
                                </div>
                              )}
                            </td>
                            <td>
                              {!isFulfilled && editingItemId === it.item_id ? (
                                <input
                                  className="inline-edit-input"
                                  type="number"
                                  step="0.01"
                                  value={editingPrice}
                                  onChange={(e) =>
                                    setEditingPrice(e.target.value)
                                  }
                                  onBlur={() => saveItemPrice(it.item_id)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter")
                                      saveItemPrice(it.item_id);
                                    if (e.key === "Escape") {
                                      setEditingItemId(null);
                                      setEditingPrice("");
                                    }
                                  }}
                                  autoFocus
                                  style={{ width: "110px" }}
                                />
                              ) : (
                                <div
                                  style={{
                                    display: "flex",
                                    alignItems: "center",
                                    gap: 6,
                                  }}
                                >
                                  <span>{fmtCurrency(it.unit_price)}</span>
                                  {!isFulfilled && (
                                    <span
                                      className="edit-icon"
                                      onClick={() => {
                                        setEditingItemId(it.item_id);
                                        setEditingPrice(it.unit_price);
                                      }}
                                      title="Edit price"
                                    >
                                      ✏️
                                    </span>
                                  )}
                                </div>
                              )}
                            </td>
                            <td>{fmtCurrency(it.total_price)}</td>
                            {!isFulfilled && (
                              <td style={{ width: 32, textAlign: "center" }}>
                                {confirmDeleteItemId === it.item_id ? (
                                  <div style={{ display: "flex", gap: 4 }}>
                                    <button
                                      className="lb-btn lb-btn-danger lb-btn-sm"
                                      onClick={() =>
                                        handleDeleteItem(it.item_id)
                                      }
                                      style={{
                                        padding: "2px 7px",
                                        fontSize: 11,
                                      }}
                                    >
                                      Yes
                                    </button>
                                    <button
                                      className="lb-btn lb-btn-secondary lb-btn-sm"
                                      onClick={() =>
                                        setConfirmDeleteItemId(null)
                                      }
                                      style={{
                                        padding: "2px 7px",
                                        fontSize: 11,
                                      }}
                                    >
                                      No
                                    </button>
                                  </div>
                                ) : (
                                  <span
                                    className="del-icon"
                                    title="Remove item"
                                    onClick={() =>
                                      setConfirmDeleteItemId(it.item_id)
                                    }
                                  >
                                    🗑
                                  </span>
                                )}
                              </td>
                            )}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {showAddProduct && !isFulfilled && (
                    <AddProductPanel
                      orderId={order.order_id}
                      products={availableProducts}
                      onAdded={handleItemAdded}
                      onCancel={() => setShowAddProduct(false)}
                    />
                  )}
                </div>
              )}

              {/* Empty items state */}
              {!loading &&
                details &&
                (!details.items || details.items.length === 0) && (
                  <div>
                    <div
                      className="lb-section-title"
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                      }}
                    >
                      <span>Items</span>
                      {!isFulfilled && (
                        <button
                          className="lb-btn lb-btn-secondary lb-btn-sm"
                          onClick={() => setShowAddProduct((v) => !v)}
                          style={{ fontSize: 11 }}
                        >
                          {showAddProduct ? "✕ Cancel" : "➕ Add Product"}
                        </button>
                      )}
                    </div>
                    {showAddProduct && !isFulfilled && (
                      <AddProductPanel
                        orderId={order.order_id}
                        products={availableProducts}
                        onAdded={handleItemAdded}
                        onCancel={() => setShowAddProduct(false)}
                      />
                    )}
                  </div>
                )}

              {/* ── SERIAL STATUS BADGE ── */}
              {details?.serial_status && (
                <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                  <div className="lb-section-title" style={{ marginBottom: 0 }}>
                    Serial Status:
                  </div>
                  <SerialBadge status={details.serial_status} />
                </div>
              )}

              {/* ── SERIAL NUMBERS READ VIEW ── */}
              {details?.serial_items?.length > 0 && !serialOpen && (
                <div>
                  <div className="lb-section-title">
                    Assigned Serial Numbers
                  </div>
                  <div
                    style={{
                      border: "1px solid var(--border)",
                      borderRadius: "var(--radius)",
                      overflow: "hidden",
                    }}
                  >
                    {details.serial_items.map(
                      (item) =>
                        item.serials?.length > 0 && (
                          <div
                            key={item.item_id}
                            style={{
                              padding: "10px 12px",
                              borderBottom: "1px solid var(--border)",
                            }}
                          >
                            <div
                              style={{
                                fontSize: 11.5,
                                fontWeight: 600,
                                color: "var(--text2)",
                                marginBottom: 6,
                              }}
                            >
                              {item.product_name}
                            </div>
                            <div
                              style={{
                                display: "flex",
                                flexWrap: "wrap",
                                gap: 6,
                              }}
                            >
                              {item.serials.map((sn, i) => (
                                <span
                                  key={i}
                                  style={{
                                    fontFamily: "'DM Mono',monospace",
                                    fontSize: 11,
                                    background: "var(--surface2)",
                                    border: "1px solid var(--border)",
                                    borderRadius: 5,
                                    padding: "2px 8px",
                                    color: "var(--text)",
                                  }}
                                >
                                  {sn}
                                </span>
                              ))}
                            </div>
                          </div>
                        ),
                    )}
                  </div>
                </div>
              )}

              {/* Serial entry / edit panel */}
              {serialOpen && (
                <div
                  style={{
                    border: "1px solid var(--border)",
                    borderRadius: "var(--radius)",
                    overflow: "hidden",
                  }}
                >
                  <div
                    style={{
                      padding: "11px 14px",
                      background: "var(--surface2)",
                      borderBottom: "1px solid var(--border)",
                      fontWeight: 600,
                      fontSize: 13,
                    }}
                  >
                    Assign Serial Numbers
                  </div>
                  <div style={{ padding: 14 }}>
                    {serialItems.map((item, itemIndex) => (
                      <div className="serial-item" key={item.item_id}>
                        <h4>
                          {item.product_name} — Qty {item.quantity}
                        </h4>
                        {item.serials.map((sn, i) => {
                          const inputKey = serialInputKey(item.item_id, i);
                          return (
                            <input
                              key={inputKey}
                              ref={(el) => {
                                if (el) serialInputRefs.current[inputKey] = el;
                                else delete serialInputRefs.current[inputKey];
                              }}
                              className="serial-input"
                              type="text"
                              value={sn}
                              placeholder={`Serial ${i + 1}`}
                              autoComplete="off"
                              spellCheck={false}
                              autoFocus={itemIndex === 0 && i === 0}
                              onChange={(e) =>
                                updateSerialAt(itemIndex, i, e.target.value)
                              }
                              onKeyDown={(e) =>
                                handleSerialKeyDown(e, itemIndex, i)
                              }
                            />
                          );
                        })}
                      </div>
                    ))}
                    <div
                      style={{
                        display: "flex",
                        gap: 7,
                        justifyContent: "flex-end",
                      }}
                    >
                      <button
                        className="lb-btn lb-btn-secondary"
                        onClick={() => setSerialOpen(false)}
                      >
                        Cancel
                      </button>
                      <button
                        className="lb-btn lb-btn-primary"
                        onClick={saveSerials}
                      >
                        Save Serials
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* ── ACTION BAR ── */}
          <div className="lb-actions">
            {!isFulfilled && (
              <>
                {/* No "Mark as Paid" here: only the accountant's WhatsApp
                    confirmation marks an order paid. Save the UTR above with
                    the "full amount received" box ticked to start that. */}
                {localPayStatus === "paid" && (
                  <span
                    className="badge badge-green"
                    style={{ fontSize: 11.5 }}
                  >
                    ✓ Payment Received
                  </span>
                )}

                {!serialsComplete && (
                  <button
                    className="lb-btn lb-btn-secondary"
                    onClick={
                      serialOpen ? () => setSerialOpen(false) : openSerials
                    }
                    disabled={serialLoading}
                  >
                    {serialLoading ? "…" : "🔢 Serials"}
                  </button>
                )}

                <InvoiceButton
                  orderId={order.order_id}
                  invoiceNumber={order.invoice_number}
                  detailsInvoice={currentInvoice}
                  onGenerate={handleInvoice}
                  loading={invoiceLoading}
                  orderStatus={currentOrderStatus}
                />

                <QuoteButton
                  orderId={order.order_id}
                  orderStatus={currentOrderStatus}
                />
              </>
            )}

            {isFulfilled && (
              <span className="badge badge-green" style={{ fontSize: 12 }}>
                🔒 Order Fulfilled — editing disabled
              </span>
            )}

            {hasSerials && (
              <button
                className="lb-btn lb-btn-secondary"
                onClick={downloadSerials}
                disabled={serialDownloading}
                title="Download this order's serial numbers as Excel"
                aria-label="Download serial numbers as Excel"
              >
                {serialDownloading ? "…" : "🔢⬇️"}
              </button>
            )}

            {/* ── POD buttons ── */}
            <button
              className="lb-btn lb-btn-orange"
              onClick={handlePrintOfflinePOD}
            >
              🖨️ Print POD
            </button>
            <button
              className="lb-btn lb-btn-secondary"
              onClick={handlePrintOfflinePOD}
            >
              ⬇️ Download POD
            </button>
            <button
              className="lb-btn lb-btn-secondary"
              onClick={openTemplatePick}
              disabled={templatePrinting}
              title="Pick a branding template (logo + warehouse address), then print"
            >
              {templatePrinting ? "…" : "🏷️ Print with Template"}
            </button>

            {/* ── Courier: Push (no AWB) or Track (has AWB) ── */}
            {hasAwb ? (
              <button
                className="lb-btn lb-btn-secondary"
                onClick={() => setShowTrack(true)}
                title={`Track ${awbFieldVal} with ${activeTheme?.label || "courier"}`}
                style={
                  activeTheme
                    ? { color: activeTheme.cssVar, borderColor: activeTheme.cssVar }
                    : undefined
                }
              >
                📡 Track {activeTheme?.label || "Shipment"}
              </button>
            ) : (
              <button
                className="lb-btn lb-btn-orange"
                onClick={() => setShowPush(true)}
                disabled={currentOrderStatus === "REJECTED"}
                title="Compare couriers and ship this order"
              >
                🚚 Push to Courier
              </button>
            )}

            {/* ── WhatsApp notifications toggle (manual override) ── */}
            <button
              className={`lb-btn ${whatsappOn ? "lb-btn-success" : "lb-btn-secondary"}`}
              onClick={toggleWhatsapp}
              disabled={whatsappSaving}
              title={
                whatsappOn
                  ? "WhatsApp notifications are ON — click to turn OFF"
                  : "WhatsApp notifications are OFF — click to turn ON"
              }
              style={{ display: "flex", alignItems: "center", gap: 5 }}
            >
              💬 WhatsApp: {whatsappOn ? "ON" : "OFF"}
            </button>

            {/*
              ── PRINT INVOICE ──
              Only shown when a Zoho invoice has been generated for this order
              (i.e. invoice_id is present on the order record). Calls the
              /zoho/orders/{order_id}/invoice/print route which streams the PDF.
            */}
            {hasZohoInvoice && (
              <button
                className="lb-btn lb-btn-primary"
                onClick={handlePrintInvoice}
                title={`Print invoice ${currentInvoice}`}
                style={{ display: "flex", alignItems: "center", gap: 5 }}
              >
                🧾 Print Invoice
                <span
                  style={{
                    fontFamily: "'DM Mono',monospace",
                    fontSize: 10,
                    opacity: 0.8,
                    fontWeight: 400,
                  }}
                >
                  {currentInvoice}
                </span>
              </button>
            )}

            <button
              className="lb-btn lb-btn-secondary"
              onClick={handleClone}
              disabled={cloning}
              title="Place this same order again, dated today"
            >
              {cloning ? "…" : "📋 Clone Order"}
            </button>

            <div style={{ flex: 1 }} />

            {!isFulfilled &&
              (confirmReject ? (
                <>
                  {/* Rejecting an offline order also zeroes its value, so say
                      so before the click rather than after — it is the one part
                      of rejecting that Unreject cannot put back exactly. */}
                  <span style={{ fontSize: 12, color: "var(--red)" }}>
                    {isOfflineOrder
                      ? `Reject this order and set its value to ₹0? (was ${fmtCurrency(localOrderTotal)})`
                      : "Reject this order?"}
                  </span>
                  <button
                    className="lb-btn lb-btn-danger"
                    onClick={handleReject}
                  >
                    Yes, Reject
                  </button>
                  <button
                    className="lb-btn lb-btn-secondary"
                    onClick={() => setConfirmReject(false)}
                  >
                    Cancel
                  </button>
                </>
              ) : currentOrderStatus === "REJECTED" ? (
                <button
                  className="lb-btn lb-btn-success"
                  onClick={handleUnreject}
                  title="Restore this order — e.g. the customer paid after the rejection"
                >
                  ↩️ Unreject
                </button>
              ) : (
                <button
                  className="lb-btn lb-btn-danger"
                  onClick={() => setConfirmReject(true)}
                >
                  ⛔ Reject
                </button>
              ))}
          </div>
        </div>
      </div>

      {showPOD && podData && (
        <OfflinePOD data={podData} onClose={() => setShowPOD(false)} />
      )}

      <TemplatePickModal
        open={showTemplatePick}
        templates={slipTemplates}
        onClose={() => setShowTemplatePick(false)}
        onPrint={printWithTemplate}
      />

      {showPush && (
        <CourierPushModal
          order={order}
          onClose={() => setShowPush(false)}
          onSuccess={(waybill, courier) => {
            setAwbFieldVal(waybill);
            setCourierPartner(courier);
            setShowPush(false);
            onAction && onAction(order.order_id, "refresh");
          }}
        />
      )}

      {showTrack && (
        <TrackingModal
          waybill={awbFieldVal}
          orderId={order.order_id}
          courier={activeCourier}
          onClose={() => setShowTrack(false)}
          onPrintPOD={handlePrintOfflinePOD}
        />
      )}
    </>
  );
}
