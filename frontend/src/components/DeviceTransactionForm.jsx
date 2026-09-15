import { useState, useRef, useCallback, useEffect } from "react";
import axiosInstance from "../api/axiosInstance";
import { useAccess } from "../auth/AccessContext";

export default function DeviceTransactionForm() {
  const { isSuperAdmin } = useAccess();

  const [vendor, setVendor] = useState("");
  // 1 = In, 2 = Out, 3 = Return. Stock in is the super admin's: staff only
  // ever scan serials against a pending task (see the pending list below).
  const [inOut, setInOut] = useState(isSuperAdmin ? 1 : 2);
  const [modelName, setModelName] = useState("");
  const [price, setPrice] = useState("");
  const [remarks, setRemarks] = useState("");
  const [orderId, setOrderId] = useState("");
  const [quantity, setQuantity] = useState("");
  const [serials, setSerials] = useState([""]);
  const [submitting, setSubmitting] = useState(false);
  const [toast, setToast] = useState(null);

  // Pending IN tasks: the super admin records the receipt, anyone with this
  // page scans the serials later. `task` is the one currently loaded into the
  // form — mode "assign" (fields locked, serials editable) or "edit" (super
  // admin fixing the details, no serials).
  const [pending, setPending] = useState([]);
  const [task, setTask] = useState(null);
  const assignMode = task?.mode === "assign";
  const editMode = task?.mode === "edit";

  const inputRefs = useRef([]);

  const scannedCount = serials.filter((s) => s.trim().length > 0).length;

  const showToast = (type, msg, ms = 3500) => {
    setToast({ type, msg });
    setTimeout(() => setToast(null), ms);
  };

  const loadPending = useCallback(async () => {
    try {
      const res = await axiosInstance.get("/device-transactions/pending");
      setPending(res.data || []);
    } catch (err) {
      console.warn("Pending tasks load failed:", err?.message);
    }
  }, []);

  useEffect(() => {
    loadPending();
  }, [loadPending]);

  const resetForm = () => {
    setVendor("");
    setModelName("");
    setPrice("");
    setRemarks("");
    setOrderId("");
    setQuantity("");
    setSerials([""]);
    setInOut(isSuperAdmin ? 1 : 2);
    setTask(null);
  };

  const loadTask = (row, mode) => {
    setVendor(row.vendor || "");
    setModelName(row.model_name || "");
    setPrice(row.price != null ? String(row.price) : "");
    setRemarks(row.remarks || "");
    setOrderId(row.order_id || "");
    setQuantity(String(row.quantity || ""));
    setInOut(1);
    setSerials([""]);
    setTask({ ...row, mode });
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const handleSerialKeyDown = useCallback(
    (e, index) => {
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();

        const rawValue = serials[index].trim();
        if (!rawValue) return;

        // 🔥 Split by comma (and clean spaces)
        const parts = rawValue
          .split(",")
          .map((s) => s.trim())
          .filter((s) => s.length > 0);

        setSerials((prev) => {
          const updated = [...prev];

          // Replace current index with first value
          updated[index] = parts[0];

          // Insert remaining values after current index
          if (parts.length > 1) {
            updated.splice(index + 1, 0, ...parts.slice(1));
          }

          // Always ensure one empty input at end
          if (updated[updated.length - 1] !== "") {
            updated.push("");
          }

          return updated;
        });

        // Focus next field properly
        setTimeout(() => {
          inputRefs.current[index + parts.length]?.focus();
        }, 50);
      }
    },
    [serials],
  );

  const updateSerial = (index, value) => {
    setSerials((prev) => {
      const next = [...prev];
      next[index] = value;
      return next;
    });
  };

  const removeSerial = (index) => {
    if (serials.length === 1) {
      setSerials([""]);
      return;
    }
    setSerials((prev) => prev.filter((_, i) => i !== index));
    inputRefs.current = inputRefs.current.filter((_, i) => i !== index);
  };

  const taskPayload = () => ({
    vendor: vendor.trim(),
    model_name: modelName.trim(),
    quantity: parseInt(quantity, 10),
    price: price ? parseFloat(price) : null,
    order_id: orderId.trim() || null,
    remarks: remarks.trim() || null,
  });

  /* Super admin: record the receipt now, serials later. Also the "edit" save. */
  const handleSaveTask = async () => {
    if (!vendor.trim() || !modelName.trim() || !(parseInt(quantity, 10) > 0)) {
      showToast("error", "Vendor, Item Name and Quantity are required for a pending task.");
      return;
    }
    setSubmitting(true);
    try {
      if (editMode) {
        await axiosInstance.put(`/device-transactions/pending/${task.auto_id}`, taskPayload());
        showToast("success", "Task updated.", 3000);
      } else {
        await axiosInstance.post("/device-transactions/pending", taskPayload());
        showToast("success", "Saved — serial entry is now pending. Add the next item from the same invoice, if any.", 3000);
      }
      const sameInvoice = !editMode;
      resetForm();
      if (sameInvoice) {
        // One purchase invoice usually has several item lines: keep the
        // vendor / invoice / remarks so the next line is item + price + qty.
        setVendor(vendor);
        setOrderId(orderId);
        setRemarks(remarks);
      }
      loadPending();
    } catch (err) {
      showToast("error", err?.response?.data?.detail || "Could not save the task.", 4000);
      if (err?.response?.status === 404) {
        resetForm();
        loadPending();
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteTask = async (row) => {
    if (!window.confirm(`Delete the pending task for ${row.model_name} (${row.quantity} pcs from ${row.vendor})?`)) return;
    try {
      await axiosInstance.delete(`/device-transactions/pending/${row.auto_id}`);
      if (task?.auto_id === row.auto_id) resetForm();
      showToast("success", "Task deleted.", 3000);
    } catch (err) {
      showToast("error", err?.response?.data?.detail || "Could not delete the task.", 4000);
    }
    loadPending();
  };

  const handleSubmit = async () => {
    const validSerials = serials.filter((s) => s.trim().length > 0);

    if (assignMode) {
      if (validSerials.length === 0) {
        showToast("error", "Scan at least one serial number.");
        return;
      }
      if (
        validSerials.length !== task.quantity &&
        !window.confirm(`${validSerials.length} scanned but ${task.quantity} expected. Assign anyway?`)
      )
        return;
      setSubmitting(true);
      try {
        await axiosInstance.post(`/device-transactions/pending/${task.auto_id}/assign`, {
          serials: validSerials,
        });
        showToast("success", `${validSerials.length} serial(s) assigned.`, 3000);
        resetForm();
      } catch (err) {
        showToast("error", err?.response?.data?.detail || "Assignment failed. Please try again.", 4000);
        if ([404, 409].includes(err?.response?.status)) resetForm();
      } finally {
        setSubmitting(false);
        loadPending();
      }
      return;
    }

    if (!vendor.trim() || !modelName.trim() || validSerials.length === 0) {
      showToast("error", "Vendor, Item Name, and at least one serial number are required.");
      return;
    }

    if (inOut === 3 && !orderId.trim()) {
      showToast("error", "Order ID is required when marking devices as returned.");
      return;
    }

    setSubmitting(true);
    try {
      await axiosInstance.post("/device-transactions/bulk", {
        vendor: vendor.trim(),
        in_out: inOut,
        model_name: modelName.trim(),
        price: price ? parseFloat(price) : null,
        serials: validSerials,
        order_id: orderId.trim() || null,
        remarks: remarks.trim() || null,
      });
      showToast("success", `${validSerials.length} device(s) saved successfully.`, 3000);
      resetForm();
    } catch (err) {
      showToast("error", err?.response?.data?.detail || "Submission failed. Please try again.", 4000);
    } finally {
      setSubmitting(false);
    }
  };

  const fieldsLocked = assignMode;
  const showQuantity = editMode || (isSuperAdmin && inOut === 1 && !assignMode);

  return (
    <div style={styles.page}>
      {/* ── Top bar ── */}
      <div style={styles.topBar}>
        <div>
          <h1 style={styles.pageTitle}>
            {assignMode
              ? "Assign Serial Numbers"
              : editMode
                ? "Edit Pending Task"
                : "New Device Transaction"}
          </h1>
          <p style={styles.pageSubtitle}>
            {assignMode
              ? `${task.model_name} · ${task.quantity} pcs from ${task.vendor}`
              : editMode
                ? "Details only — serials are scanned by staff later"
                : "Scan serial numbers with a barcode scanner"}
          </p>
        </div>
        <div style={styles.topActions}>
          {task && (
            <button style={styles.ghostBtn} onClick={resetForm} disabled={submitting}>
              Cancel
            </button>
          )}
          {editMode ? (
            <button
              style={{ ...styles.submitBtn, opacity: submitting ? 0.6 : 1 }}
              onClick={handleSaveTask}
              disabled={submitting}
            >
              {submitting ? "Saving…" : "Update task"}
            </button>
          ) : (
            <>
              {!assignMode && isSuperAdmin && inOut === 1 && (
                <button
                  style={{ ...styles.secondaryBtn, opacity: submitting ? 0.6 : 1 }}
                  onClick={handleSaveTask}
                  disabled={submitting}
                  title="Record the receipt now; serials get scanned later"
                >
                  Save for serial entry later
                </button>
              )}
              <button
                style={{ ...styles.submitBtn, opacity: submitting ? 0.6 : 1 }}
                onClick={handleSubmit}
                disabled={submitting}
              >
                {submitting
                  ? "Saving…"
                  : assignMode
                    ? `Assign ${scannedCount} serial${scannedCount === 1 ? "" : "s"} →`
                    : "Submit →"}
              </button>
            </>
          )}
        </div>
      </div>

      {/* ── Toast ── */}
      {toast && (
        <div
          style={{
            ...styles.toast,
            background: toast.type === "error" ? "#FCEBEB" : "#EAF3DE",
            color: toast.type === "error" ? "#501313" : "#173404",
            border: `0.5px solid ${toast.type === "error" ? "#A32D2D" : "#3B6D11"}`,
          }}
        >
          {toast.msg}
        </div>
      )}

      {/* ── Pending serial assignment ── */}
      {pending.length > 0 && !task && (
        <div style={styles.card}>
          <div style={styles.srHeader}>
            <p style={styles.cardTitle}>Serial Number Assignment Pending</p>
            <span style={{ ...styles.badge, background: "#FEF3C7", color: "#78350F" }}>
              {pending.length} task{pending.length === 1 ? "" : "s"}
            </span>
          </div>
          <div style={styles.taskList}>
            {pending.map((row) => (
              <div key={row.auto_id} style={styles.taskCard}>
                <div style={styles.taskMain}>
                  <div style={styles.taskTitle}>
                    {row.model_name}
                    <span style={styles.taskQty}>× {row.quantity}</span>
                  </div>
                  <div style={styles.taskMeta}>
                    {row.vendor}
                    {isSuperAdmin && row.price != null && ` · ₹${row.price}`}
                    {row.order_id && ` · ${row.order_id}`}
                    {` · ${row.create_date}`}
                  </div>
                  {row.remarks && <div style={styles.taskRemarks}>{row.remarks}</div>}
                </div>
                <div style={styles.taskActions}>
                  <button style={styles.assignBtn} onClick={() => loadTask(row, "assign")}>
                    Assign serials
                  </button>
                  {isSuperAdmin && (
                    <>
                      <button style={styles.ghostBtn} onClick={() => loadTask(row, "edit")}>
                        Edit
                      </button>
                      <button style={styles.dangerBtn} onClick={() => handleDeleteTask(row)}>
                        Delete
                      </button>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ── Transaction details card ── */}
      <div style={styles.card}>
        <p style={styles.cardTitle}>Transaction Details</p>
        <div style={styles.fieldsGrid}>
          {/* Vendor */}
          <div style={styles.field}>
            <label style={styles.label}>Vendor / Customer</label>
            <input
              style={styles.input}
              type="text"
              placeholder="e.g. Reliance Retail"
              value={vendor}
              disabled={fieldsLocked}
              onChange={(e) => setVendor(e.target.value)}
            />
          </div>

          {/* In / Out — a pending task is always In */}
          {!task && (
            <div style={styles.field}>
              <label style={styles.label}>Direction</label>
              <div style={styles.inOutGroup}>
                {isSuperAdmin && (
                  <button
                    style={{
                      ...styles.inOutBtn,
                      ...(inOut === 1 ? styles.inOutBtnIn : {}),
                    }}
                    onClick={() => setInOut(1)}
                  >
                    ↓ In
                  </button>
                )}
                <button
                  style={{
                    ...styles.inOutBtn,
                    ...(inOut === 2 ? styles.inOutBtnOut : {}),
                  }}
                  onClick={() => setInOut(2)}
                >
                  ↑ Out
                </button>
                <button
                  style={{
                    ...styles.inOutBtn,
                    ...(inOut === 3 ? styles.inOutBtnReturn : {}),
                  }}
                  onClick={() => setInOut(3)}
                >
                  Return
                </button>
              </div>
            </div>
          )}

          {/* Model name */}
          <div style={styles.field}>
            <label style={styles.label}>Item / Model Name</label>
            <input
              style={styles.input}
              type="text"
              placeholder="e.g. iPhone 15 Pro"
              value={modelName}
              disabled={fieldsLocked}
              onChange={(e) => setModelName(e.target.value)}
            />
          </div>

          {/* Price — the purchase price of a task is not for staff eyes */}
          {(isSuperAdmin || !assignMode) && (
          <div style={styles.field}>
            <label style={styles.label}>Price (₹)</label>
            <input
              style={styles.input}
              type="number"
              placeholder="0.00"
              step="0.01"
              min="0"
              value={price}
              disabled={fieldsLocked}
              onChange={(e) => setPrice(e.target.value)}
            />
          </div>
          )}

          {/* Quantity — only meaningful for a pending task */}
          {showQuantity && (
            <div style={styles.field}>
              <label style={styles.label}>Qty received (for pending task)</label>
              <input
                style={styles.input}
                type="number"
                inputMode="numeric"
                placeholder="e.g. 50"
                min="1"
                step="1"
                value={quantity}
                onChange={(e) => setQuantity(e.target.value)}
              />
            </div>
          )}

          {/* Remarks */}
          <div style={styles.field}>
            <label style={styles.label}>Remarks</label>
            <input
              style={styles.input}
              type="text"
              placeholder="Optional notes..."
              value={remarks}
              disabled={fieldsLocked}
              onChange={(e) => setRemarks(e.target.value)}
            />
          </div>

          {/* Order ID */}
          <div style={styles.field}>
            <label style={styles.label}>Order ID / Invoice No.</label>
            <input
              style={styles.input}
              type="text"
              placeholder={inOut === 3 ? "Required for returns" : "Optional"}
              value={orderId}
              disabled={fieldsLocked}
              onChange={(e) => setOrderId(e.target.value)}
            />
          </div>
        </div>
      </div>

      {/* ── Serial numbers card ── */}
      {!editMode && (
        <div style={styles.card}>
          <div style={styles.srHeader}>
            <p style={styles.cardTitle}>Serial Numbers</p>
            <span
              style={{
                ...styles.badge,
                ...(assignMode && scannedCount !== task.quantity
                  ? { background: "#FEF3C7", color: "#78350F" }
                  : {}),
              }}
            >
              {assignMode ? `${scannedCount} / ${task.quantity} scanned` : `${scannedCount} scanned`}
            </span>
          </div>

          {/* Desktop: horizontal wrap grid | Mobile: single column */}
          <div style={styles.srGrid}>
            {serials.map((serial, i) => (
              <div key={i} style={styles.srItem}>
                <span style={styles.srNum}>
                  #{String(i + 1).padStart(2, "0")}
                </span>
                <input
                  ref={(el) => (inputRefs.current[i] = el)}
                  style={{
                    ...styles.srInput,
                    ...(serial.trim() ? styles.srInputFilled : {}),
                  }}
                  type="text"
                  placeholder="Scan or type…"
                  autoComplete="off"
                  spellCheck={false}
                  value={serial}
                  onChange={(e) => updateSerial(i, e.target.value)}
                  onKeyDown={(e) => handleSerialKeyDown(e, i)}
                  autoFocus={i === 0}
                />
                {serials.length > 1 && (
                  <button
                    style={styles.srRemove}
                    onClick={() => removeSerial(i)}
                    title="Remove"
                  >
                    ✕
                  </button>
                )}
              </div>
            ))}
          </div>

          <p style={styles.scanHint}>
            <span style={styles.scanDot} />
            Scanner fires Enter/Tab — each scan auto-adds the next field
          </p>
        </div>
      )}
    </div>
  );
}

/* ── Inline styles (no Tailwind dependency) ── */
const styles = {
  page: {
    fontFamily: "'Segoe UI', system-ui, sans-serif",
    padding: "1.5rem",
    maxWidth: 900,
    margin: "0 auto",
  },
  topBar: {
    display: "flex",
    alignItems: "flex-start",
    justifyContent: "space-between",
    marginBottom: "1.5rem",
    gap: 12,
    flexWrap: "wrap",
  },
  topActions: { display: "flex", gap: 8, flexWrap: "wrap", flex: "1 1 auto", justifyContent: "flex-end" },
  pageTitle: {
    fontSize: 20,
    fontWeight: 700,
    color: "var(--color-text-primary, #111)",
    margin: 0,
  },
  pageSubtitle: {
    fontSize: 13,
    color: "var(--color-text-secondary, #666)",
    margin: "4px 0 0",
  },
  submitBtn: {
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 600,
    padding: "10px 24px",
    borderRadius: 8,
    border: "none",
    background: "#111",
    color: "#fff",
    cursor: "pointer",
    transition: "opacity 0.15s",
    whiteSpace: "nowrap",
    flex: "1 1 auto",
  },
  secondaryBtn: {
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 600,
    padding: "10px 18px",
    borderRadius: 8,
    border: "0.5px solid #639922",
    background: "#EAF3DE",
    color: "#27500A",
    cursor: "pointer",
    whiteSpace: "nowrap",
    flex: "1 1 auto",
  },
  ghostBtn: {
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 600,
    padding: "9px 16px",
    borderRadius: 8,
    border: "0.5px solid rgba(0,0,0,0.18)",
    background: "#f9f9f9",
    color: "#555",
    cursor: "pointer",
    whiteSpace: "nowrap",
  },
  dangerBtn: {
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 600,
    padding: "9px 16px",
    borderRadius: 8,
    border: "0.5px solid #A32D2D",
    background: "#FCEBEB",
    color: "#501313",
    cursor: "pointer",
    whiteSpace: "nowrap",
  },
  assignBtn: {
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 600,
    padding: "9px 16px",
    borderRadius: 8,
    border: "none",
    background: "#111",
    color: "#fff",
    cursor: "pointer",
    whiteSpace: "nowrap",
    flex: "1 1 auto",
  },
  toast: {
    padding: "10px 16px",
    borderRadius: 8,
    fontSize: 13,
    fontWeight: 500,
    marginBottom: "1rem",
  },
  card: {
    background: "#fff",
    border: "0.5px solid rgba(0,0,0,0.1)",
    borderRadius: 12,
    padding: "1.25rem 1.5rem",
    marginBottom: "1rem",
  },
  cardTitle: {
    fontSize: 11,
    fontWeight: 600,
    letterSpacing: "0.8px",
    textTransform: "uppercase",
    color: "#999",
    marginBottom: "1rem",
  },
  taskList: { display: "flex", flexDirection: "column", gap: 10 },
  taskCard: {
    display: "flex",
    flexWrap: "wrap",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 10,
    padding: "12px 14px",
    borderRadius: 10,
    border: "0.5px solid #D97706",
    background: "#FFFBEB",
  },
  taskMain: { flex: "1 1 220px", minWidth: 0 },
  taskTitle: { fontSize: 14, fontWeight: 600, color: "#111", display: "flex", gap: 8, alignItems: "baseline" },
  taskQty: { fontFamily: "monospace", fontSize: 12, color: "#78350F" },
  taskMeta: { fontSize: 12, color: "#666", marginTop: 2, overflowWrap: "anywhere" },
  taskRemarks: { fontSize: 12, color: "#888", marginTop: 2, fontStyle: "italic" },
  taskActions: { display: "flex", gap: 6, flexWrap: "wrap", flex: "0 1 auto" },
  fieldsGrid: {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
    gap: 14,
  },
  field: { display: "flex", flexDirection: "column", gap: 5 },
  label: { fontSize: 12, fontWeight: 600, color: "#555" },
  input: {
    fontFamily: "inherit",
    fontSize: 14,
    padding: "9px 12px",
    borderRadius: 8,
    border: "0.5px solid rgba(0,0,0,0.18)",
    background: "#f9f9f9",
    color: "#111",
    outline: "none",
    transition: "border-color 0.15s",
  },
  inOutGroup: { display: "flex", gap: 8 },
  inOutBtn: {
    flex: 1,
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 600,
    padding: "9px 0",
    borderRadius: 8,
    border: "0.5px solid rgba(0,0,0,0.18)",
    background: "#f9f9f9",
    color: "#777",
    cursor: "pointer",
    transition: "all 0.15s",
  },
  inOutBtnIn: {
    background: "#EAF3DE",
    border: "0.5px solid #639922",
    color: "#27500A",
  },
  inOutBtnOut: {
    background: "#FCEBEB",
    border: "0.5px solid #A32D2D",
    color: "#501313",
  },
  inOutBtnReturn: {
    background: "#FEF3C7",
    border: "0.5px solid #D97706",
    color: "#78350F",
  },
  srHeader: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: "1rem",
  },
  badge: {
    fontFamily: "monospace",
    fontSize: 11,
    fontWeight: 500,
    background: "#E6F1FB",
    color: "#185FA5",
    borderRadius: 20,
    padding: "3px 10px",
    whiteSpace: "nowrap",
  },
  srGrid: {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fill, 160px)",
    gap: 10,
    justifyContent: "flex-start",
  },
  srItem: { position: "relative", display: "flex", alignItems: "center" },
  srNum: {
    fontFamily: "monospace",
    fontSize: 10,
    color: "#aaa",
    position: "absolute",
    left: 9,
    pointerEvents: "none",
    userSelect: "none",
    zIndex: 1,
  },
  srInput: {
    fontFamily: "monospace",
    fontSize: 13,
    padding: "9px 28px",
    width: "100%",
    borderRadius: 8,
    border: "0.5px solid rgba(0,0,0,0.15)",
    background: "#f9f9f9",
    color: "#111",
    outline: "none",
    transition: "border-color 0.15s, background 0.15s",
  },
  srInputFilled: {
    background: "#EAF3DE",
    border: "0.5px solid #639922",
    color: "#173404",
  },
  srRemove: {
    position: "absolute",
    right: 6,
    width: 16,
    height: 16,
    borderRadius: "50%",
    border: "none",
    background: "rgba(0,0,0,0.1)",
    color: "#666",
    fontSize: 9,
    cursor: "pointer",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
  },
  scanHint: {
    fontSize: 12,
    color: "#aaa",
    marginTop: 10,
    display: "flex",
    alignItems: "center",
    gap: 6,
  },
  scanDot: {
    width: 6,
    height: 6,
    borderRadius: "50%",
    background: "#639922",
    animation: "pulse 1.5s ease-in-out infinite",
    flexShrink: 0,
  },
};
