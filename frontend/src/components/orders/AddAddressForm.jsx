import { useState, useEffect } from "react";
import api from "../../api/axiosInstance";
import { toast } from "./ToastSystem";
import { seedFrom } from "./addressForm";

function normaliseStates(raw = []) {
  return raw
    .map((s) => ({
      state_id: s.state_id ?? s.id ?? s.value ?? null,
      name: s.name ?? s.label ?? s.state_name ?? "",
    }))
    .filter((s) => s.state_id !== null && s.state_id !== undefined && s.name);
}

// `address` present = edit that row in place; absent = create a new one. Editing
// is the common case for a typo, and retyping a whole address to fix a pincode
// left a near-duplicate in the customer's list every time.
export default function AddAddressForm({ order, address = null, onSaved, onCancel }) {
  const isEdit = !!address?.address_id;
  const [states, setStates] = useState([]);
  const [loadingStates, setLoadingStates] = useState(true);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState(() => seedFrom(address));

  useEffect(() => {
    const tryFetch = (url) =>
      api.get(url).then((r) => {
        const raw = Array.isArray(r.data) ? r.data : (r.data?.data ?? []);
        const normalised = normaliseStates(raw);
        if (normalised.length === 0) throw new Error("No states loaded");
        return normalised;
      });

    tryFetch("/states/list")
      .catch(() => tryFetch("/dropdowns/states/list"))
      .catch(() => tryFetch("/orders/states/list"))
      .then((normalised) => setStates(normalised))
      .catch(() => setStates([]))
      .finally(() => setLoadingStates(false));
  }, []);

  const set = (field, val) => setForm((p) => ({ ...p, [field]: val }));

  const handleSave = async () => {
    const parsedStateId =
      form.state_id !== "" ? parseInt(form.state_id, 10) : null;

    if (
      !form.name ||
      !form.mobile ||
      !form.pincode ||
      !form.address_line ||
      !form.city ||
      form.state_id === "" ||
      !Number.isFinite(parsedStateId)
    ) {
      toast.warn("Please fill in all required fields");
      return;
    }
    setSaving(true);
    // The owner is sent on an edit too: the server checks the address really
    // belongs to this customer before writing, so a stale picker cannot rewrite
    // someone else's address.
    const body = {
      ...form,
      state_id: parsedStateId,
      customer_id: order.customer_id || null,
      offline_customer_id: order.offline_customer_id || null,
    };
    try {
      const res = isEdit
        ? await api.put(
            `/orders/addresses/${encodeURIComponent(address.address_id)}`,
            body,
          )
        : await api.post("/orders/addresses/create", body);
      toast.success(
        isEdit ? "Address updated" : "Address saved and applied to order",
      );
      onSaved(res.data);
    } catch (err) {
      toast.error(
        err?.response?.data?.detail ||
          (isEdit
            ? "Failed to update address. Please check all fields."
            : "Failed to create address. Please check all fields."),
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      style={{
        border: "1px solid var(--border)",
        borderRadius: "var(--radius)",
        padding: 16,
        background: "var(--surface2)",
        display: "flex",
        flexDirection: "column",
        gap: 12,
      }}
    >
      <div style={{ fontWeight: 600, fontSize: 13 }}>
        {isEdit ? "✏️ Edit Address" : "➕ New Address"}
      </div>
      {isEdit && (
        <div style={{ fontSize: 11.5, color: "var(--text3)", lineHeight: 1.5 }}>
          This corrects the saved address itself, so any other order using it
          shows the corrected version too. Add a new address instead if this one
          should stay as it is.
        </div>
      )}
      <div className="form-grid-2">
        <div className="form-field">
          <label className="form-label">Full Name *</label>
          <input
            className="form-input"
            value={form.name}
            onChange={(e) => set("name", e.target.value)}
            placeholder="Recipient name"
          />
        </div>
        <div className="form-field">
          <label className="form-label">Mobile *</label>
          <input
            className="form-input"
            value={form.mobile}
            onChange={(e) => set("mobile", e.target.value.replace(/\D/g, ""))}
            placeholder="10-digit mobile"
            maxLength={10}
          />
        </div>
      </div>
      <div className="form-field">
        <label className="form-label">Address Line *</label>
        <input
          className="form-input"
          value={form.address_line}
          onChange={(e) => set("address_line", e.target.value)}
          placeholder="House / Flat / Street"
        />
      </div>
      <div className="form-field">
        <label className="form-label">Locality *</label>
        <input
          className="form-input"
          value={form.locality}
          onChange={(e) => set("locality", e.target.value)}
          placeholder="Area / Locality"
        />
      </div>
      <div className="form-grid-3">
        <div className="form-field">
          <label className="form-label">City *</label>
          <input
            className="form-input"
            value={form.city}
            onChange={(e) => set("city", e.target.value)}
            placeholder="City"
          />
        </div>
        <div className="form-field">
          <label className="form-label">Pincode *</label>
          <input
            className="form-input"
            value={form.pincode}
            onChange={(e) => set("pincode", e.target.value.replace(/\D/g, ""))}
            placeholder="6-digit"
            maxLength={6}
          />
        </div>
        <div className="form-field">
          <label className="form-label">State *</label>
          <select
            className="form-select"
            value={form.state_id}
            onChange={(e) => set("state_id", e.target.value)}
            disabled={loadingStates}
          >
            <option value="">
              {loadingStates ? "Loading states…" : "Select state"}
            </option>
            {states.map((s) => (
              <option key={String(s.state_id)} value={String(s.state_id)}>
                {s.name}
              </option>
            ))}
          </select>
        </div>
      </div>
      <div className="form-grid-2">
        <div className="form-field">
          <label className="form-label">Landmark</label>
          <input
            className="form-input"
            value={form.landmark}
            onChange={(e) => set("landmark", e.target.value)}
            placeholder="Near / Opposite…"
          />
        </div>
        <div className="form-field">
          <label className="form-label">Alternate Phone</label>
          <input
            className="form-input"
            value={form.alternate_phone}
            onChange={(e) => set("alternate_phone", e.target.value)}
            placeholder="Optional"
            maxLength={15}
          />
        </div>
      </div>
      <div className="form-grid-2">
        <div className="form-field">
          <label className="form-label">Email</label>
          <input
            className="form-input"
            type="email"
            value={form.email}
            onChange={(e) => set("email", e.target.value)}
            placeholder="Optional"
          />
        </div>
        <div className="form-field">
          <label className="form-label">Address Type</label>
          <select
            className="form-select"
            value={form.address_type}
            onChange={(e) => set("address_type", e.target.value)}
          >
            <option value="HOME">Home</option>
            <option value="WORK">Work</option>
            <option value="OTHER">Other</option>
          </select>
        </div>
      </div>
      <div className="form-field">
        <label className="form-label">GST Number</label>
        <input
          className="form-input"
          value={form.gst}
          onChange={(e) => set("gst", e.target.value)}
          placeholder="Optional"
        />
      </div>
      <div
        style={{
          display: "flex",
          gap: 8,
          justifyContent: "flex-end",
          marginTop: 4,
        }}
      >
        <button
          className="lb-btn lb-btn-secondary"
          onClick={onCancel}
          disabled={saving}
        >
          Cancel
        </button>
        <button
          className="lb-btn lb-btn-primary"
          onClick={handleSave}
          disabled={saving}
        >
          {saving ? "Saving…" : isEdit ? "Save Changes" : "Save Address"}
        </button>
      </div>
    </div>
  );
}
