import { useState, useRef, useCallback, useEffect } from "react";
import axiosInstance from "../api/axiosInstance";
import { useAccess } from "../auth/AccessContext";

export default function DeviceTransactionForm() {
  const { isSuperAdmin } = useAccess();

  const [vendor, setVendor] = useState("");
  // 1 = In, 2 = Out, 3 = Return.
  const [inOut, setInOut] = useState(1);
  const [modelName, setModelName] = useState("");
  const [price, setPrice] = useState("");
  const [remarks, setRemarks] = useState("");
  const [orderId, setOrderId] = useState("");
  const [serials, setSerials] = useState([""]);
  const [submitting, setSubmitting] = useState(false);
  const [toast, setToast] = useState(null);

  // Staff IN: staff scan the item + serials and the stock is in at once; the
  // super admin approves the batch later with vendor / invoice / price — which
  // staff never see. `batch` is the one loaded into the form for approval.
  const [awaiting, setAwaiting] = useState([]);
  const [batch, setBatch] = useState(null);
  const staffIn = inOut === 1 && !isSuperAdmin && !batch;

  const inputRefs = useRef([]);

  const scannedCount = serials.filter((s) => s.trim().length > 0).length;

  const showToast = (type, msg, ms = 3500) => {
    setToast({ type, msg });
    setTimeout(() => setToast(null), ms);
  };

  const loadAwaiting = useCallback(async () => {
    try {
      const res = await axiosInstance.get("/device-transactions/awaiting");
      setAwaiting(res.data || []);
    } catch (err) {
      console.warn("Awaiting approvals load failed:", err?.message);
    }
  }, []);

  useEffect(() => {
    loadAwaiting();
  }, [loadAwaiting]);

  const resetForm = () => {
    setVendor("");
    setModelName("");
    setPrice("");
    setRemarks("");
    setOrderId("");
    setSerials([""]);
    setInOut(1);
    setBatch(null);
  };

  // Vendor and invoice are left as they are: one purchase invoice usually
  // covers several batches, approved one after another.
  const loadBatch = (b) => {
    setModelName(b.model_name || "");
    setRemarks(b.remarks || "");
    setPrice("");
    setBatch(b);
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

  const handleApprove = async () => {
    if (!vendor.trim() || !modelName.trim()) {
      showToast("error", "Vendor and Item Name are required to approve.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await axiosInstance.post(`/device-transactions/awaiting/${batch.batch}/approve`, {
        vendor: vendor.trim(),
        model_name: modelName.trim(),
        price: price ? parseFloat(price) : null,
        order_id: orderId.trim() || null,
        remarks: remarks.trim() || null,
      });
      showToast("success", `${res.data.approved} serial(s) booked in.`, 3000);
      resetForm();
      setVendor(vendor);
      setOrderId(orderId);
    } catch (err) {
      showToast("error", err?.response?.data?.detail || "Approval failed. Please try again.", 4000);
      if (err?.response?.status === 404) resetForm();
    } finally {
      setSubmitting(false);
      loadAwaiting();
    }
  };

  const handleReject = async (b) => {
    if (!window.confirm(`Reject ${b.model_name} (${b.serials.length} serials from ${b.create_date})? The serials are removed from stock.`)) return;
    try {
      await axiosInstance.delete(`/device-transactions/awaiting/${b.batch}`);
      if (batch?.batch === b.batch) resetForm();
      showToast("success", "Batch rejected.", 3000);
    } catch (err) {
      showToast("error", err?.response?.data?.detail || "Could not reject the batch.", 4000);
    }
    loadAwaiting();
  };

  const handleSubmit = async () => {
    const validSerials = serials.filter((s) => s.trim().length > 0);

    if (!modelName.trim() || validSerials.length === 0 || (!staffIn && !vendor.trim())) {
      showToast(
        "error",
        staffIn
          ? "Item Name and at least one serial number are required."
          : "Vendor, Item Name, and at least one serial number are required.",
      );
      return;
    }

    if (inOut === 3 && !orderId.trim()) {
      showToast("error", "Order ID is required when marking devices as returned.");
      return;
    }

    setSubmitting(true);
    try {
      await axiosInstance.post("/device-transactions/bulk", {
        vendor: staffIn ? null : vendor.trim(),
        in_out: inOut,
        model_name: modelName.trim(),
        price: !staffIn && price ? parseFloat(price) : null,
        serials: validSerials,
        order_id: (!staffIn && orderId.trim()) || null,
        remarks: remarks.trim() || null,
      });
      showToast(
        "success",
        staffIn
          ? `${validSerials.length} device(s) stocked in — vendor and price pending admin approval.`
          : `${validSerials.length} device(s) saved successfully.`,
        3000,
      );
      resetForm();
      if (staffIn) loadAwaiting();
    } catch (err) {
      showToast("error", err?.response?.data?.detail || "Submission failed. Please try again.", 4000);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div style={styles.page}>
      {/* ── Top bar ── */}
      <div style={styles.topBar}>
        <div>
          <h1 style={styles.pageTitle}>{batch ? "Approve Stock In" : "New Device Transaction"}</h1>
          <p style={styles.pageSubtitle}>
            {batch
              ? `${batch.model_name} · ${batch.serials.length} serials received ${batch.create_date}`
              : staffIn
                ? "Scan the serials — stock updates now, vendor and price are added on approval"
                : "Scan serial numbers with a barcode scanner"}
          </p>
        </div>
        <div style={styles.topActions}>
          {batch && (
            <button style={styles.ghostBtn} onClick={resetForm} disabled={submitting}>
              Cancel
            </button>
          )}
          <button
            style={{ ...styles.submitBtn, opacity: submitting ? 0.6 : 1 }}
            onClick={batch ? handleApprove : handleSubmit}
            disabled={submitting}
          >
            {submitting
              ? "Saving…"
              : batch
                ? `Approve ${batch.serials.length} serial${batch.serials.length === 1 ? "" : "s"} →`
                : "Submit →"}
          </button>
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

      {/* ── Stock in awaiting vendor / price ── */}
      {awaiting.length > 0 && !batch && (
        <div style={styles.card}>
          <div style={styles.srHeader}>
            <p style={styles.cardTitle}>Stock In — Vendor &amp; Price Pending</p>
            <span style={{ ...styles.badge, background: "#FEF3C7", color: "#78350F" }}>
              {awaiting.length} batch{awaiting.length === 1 ? "" : "es"}
            </span>
          </div>
          <div style={styles.taskList}>
            {awaiting.map((b) => (
              <div key={b.batch} style={styles.taskCard}>
                <div style={styles.taskMain}>
                  <div style={styles.taskTitle}>
                    {b.model_name}
                    <span style={styles.taskQty}>× {b.serials.length}</span>
                  </div>
                  <div style={styles.taskMeta}>
                    {b.create_date} · {b.serials.slice(0, 4).join(", ")}
                    {b.serials.length > 4 && ` +${b.serials.length - 4} more`}
                  </div>
                  {b.remarks && <div style={styles.taskRemarks}>{b.remarks}</div>}
                </div>
                {isSuperAdmin && (
                  <div style={styles.taskActions}>
                    <button style={styles.assignBtn} onClick={() => loadBatch(b)}>
                      Approve
                    </button>
                    <button style={styles.dangerBtn} onClick={() => handleReject(b)}>
                      Reject
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ── Transaction details card ── */}
      <div style={styles.card}>
        <p style={styles.cardTitle}>Transaction Details</p>
        <div style={styles.fieldsGrid}>
          {/* Vendor — on a staff IN the super admin fills it on approval */}
          {!staffIn && (
            <div style={styles.field}>
              <label style={styles.label}>Vendor / Customer</label>
              <input
                style={styles.input}
                type="text"
                placeholder="e.g. Reliance Retail"
                value={vendor}
                onChange={(e) => setVendor(e.target.value)}
              />
            </div>
          )}

          {/* In / Out — an approval is always In */}
          {!batch && (
            <div style={styles.field}>
              <label style={styles.label}>Direction</label>
              <div style={styles.inOutGroup}>
                <button
                  style={{
                    ...styles.inOutBtn,
                    ...(inOut === 1 ? styles.inOutBtnIn : {}),
                  }}
                  onClick={() => setInOut(1)}
                >
                  ↓ In
                </button>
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
              onChange={(e) => setModelName(e.target.value)}
            />
          </div>

          {/* Price — the purchase price is not for staff eyes */}
          {!staffIn && (
            <div style={styles.field}>
              <label style={styles.label}>Price (₹)</label>
              <input
                style={styles.input}
                type="number"
                placeholder="0.00"
                step="0.01"
                min="0"
                value={price}
                onChange={(e) => setPrice(e.target.value)}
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
              onChange={(e) => setRemarks(e.target.value)}
            />
          </div>

          {/* Order ID */}
          {!staffIn && (
            <div style={styles.field}>
              <label style={styles.label}>Order ID / Invoice No.</label>
              <input
                style={styles.input}
                type="text"
                placeholder={inOut === 3 ? "Required for returns" : "Optional"}
                value={orderId}
                onChange={(e) => setOrderId(e.target.value)}
              />
            </div>
          )}
        </div>
      </div>

      {/* ── Serial numbers card ── */}
      {batch ? (
        <div style={styles.card}>
          <div style={styles.srHeader}>
            <p style={styles.cardTitle}>Serial Numbers</p>
            <span style={styles.badge}>{batch.serials.length} received</span>
          </div>
          <div style={styles.srGrid}>
            {batch.serials.map((s) => (
              <span key={s} style={{ ...styles.srInput, ...styles.srInputFilled, padding: "9px 12px", boxSizing: "border-box", overflowWrap: "anywhere" }}>
                {s}
              </span>
            ))}
          </div>
        </div>
      ) : (
        <div style={styles.card}>
          <div style={styles.srHeader}>
            <p style={styles.cardTitle}>Serial Numbers</p>
            <span style={styles.badge}>{scannedCount} scanned</span>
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
