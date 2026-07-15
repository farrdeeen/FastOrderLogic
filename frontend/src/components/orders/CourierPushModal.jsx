import { useState } from "react";
import api from "../../api/axiosInstance";
import { toast } from "./ToastSystem";
import { fmtCurrency } from "./helpers";
import { COURIERS, courierTheme, formatTat } from "./courierTheme";

function formatApiError(err, fallback = "Failed to push order") {
  const detail = err?.response?.data?.detail;
  if (!detail) return fallback;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) =>
        typeof item === "string" ? item : item?.msg || item?.message || JSON.stringify(item),
      )
      .filter(Boolean)
      .join(" | ");
  }
  return detail.message || detail.error || JSON.stringify(detail);
}

/* ─── One courier's quote ─────────────────────────────────────────────────────
   Renders serviceable / not serviceable / errored, and is selectable only when
   it can actually carry the parcel.
   ─────────────────────────────────────────────────────────────────────────── */
function QuoteCard({ courierKey, quote, selected, recommended, onSelect }) {
  const theme = courierTheme(courierKey);
  const serviceable = !!quote?.serviceable;
  const errored = !!quote?.error;

  return (
    <button
      type="button"
      onClick={() => serviceable && onSelect(courierKey)}
      disabled={!serviceable}
      className={`cp-quote-card${selected ? " is-selected" : ""}`}
      // Hand the courier's accent to CSS as a custom property. The card's colours
      // are then derived in the stylesheet, which is what lets dark mode re-point
      // them — an inline literal here could not be overridden by a theme rule.
      style={{
        "--cp-accent": theme.cssVar,
        "--cp-tint": theme.tint,
        cursor: serviceable ? "pointer" : "not-allowed",
        opacity: serviceable ? 1 : 0.6,
      }}
    >
      <div className="cp-quote-head">
        <span className="cp-quote-name">
          {theme.icon} {theme.label}
        </span>
        {recommended && serviceable && (
          <span className="badge badge-green cp-quote-tag">Cheapest</span>
        )}
        {selected && (
          <span className="cp-quote-tick" aria-label="Selected">
            ✓
          </span>
        )}
      </div>

      {serviceable ? (
        <>
          <div className="cp-quote-cost">
            {quote.cost > 0 ? fmtCurrency(quote.cost) : "Not quoted"}
          </div>
          <div className="cp-quote-row">
            <span className="cp-quote-label">Delivery</span>
            <span className="cp-quote-val">{formatTat(quote.tat_min, quote.tat_max)}</span>
          </div>
          {quote.courier_group && (
            <div className="cp-quote-row">
              <span className="cp-quote-label">Via</span>
              <span className="cp-quote-val">{quote.courier_group}</span>
            </div>
          )}
          {(quote.city || quote.state) && (
            <div className="cp-quote-row">
              <span className="cp-quote-label">Destination</span>
              <span className="cp-quote-val">
                {[quote.city, quote.state].filter(Boolean).join(", ")}
              </span>
            </div>
          )}
          {/* Delhivery's price is approximate by their own docs and its transit days
              are our zone heuristic; Ekart returns a real quote. Say so rather than
              let the two read as equally firm. */}
          <div className="cp-quote-note">
            {quote.estimate_quality === "quoted"
              ? "Quoted by courier"
              : "Approximate — cost and days are estimates"}
          </div>
        </>
      ) : (
        <div className="cp-quote-unavailable">
          <div style={{ fontWeight: 600, marginBottom: 3 }}>
            {errored ? "Could not get a quote" : "Not serviceable"}
          </div>
          <div style={{ fontSize: 11, color: "var(--text3)", lineHeight: 1.5 }}>
            {quote?.error || quote?.message || "This partner cannot deliver to this pincode."}
          </div>
        </div>
      )}
    </button>
  );
}

export default function CourierPushModal({ order, onClose, onSuccess }) {
  const isPaidOrder =
    String(order.payment_status || "").toLowerCase() === "paid" || Boolean(order.utr_number);

  const [form, setForm] = useState({
    weight: "0.5",
    length: "10",
    breadth: "10",
    height: "10",
    payment_mode:
      !isPaidOrder && order.payment_type?.toUpperCase() === "COD" ? "COD" : "Prepaid",
    cod_amount: order.total_amount || 0,
    hsn_code: "",
    e_waybill: "",
  });

  const [quotes, setQuotes] = useState(null);
  const [recommended, setRecommended] = useState(null);
  const [selected, setSelected] = useState(null);
  const [comparing, setComparing] = useState(false);
  const [pushing, setPushing] = useState(false);

  const set = (k, v) => {
    setForm((p) => ({ ...p, [k]: v }));
    // Dimensions drive the price, so a stale quote is a wrong quote. Force a
    // re-compare rather than let someone push against a number that no longer holds.
    setQuotes(null);
    setSelected(null);
  };

  const packageArgs = () => ({
    order_id: order.order_id,
    weight: parseFloat(form.weight) || 0.5,
    length: parseFloat(form.length) || 10,
    breadth: parseFloat(form.breadth) || 10,
    height: parseFloat(form.height) || 10,
    payment_mode: form.payment_mode,
    cod_amount: parseFloat(form.cod_amount) || 0,
  });

  const handleCompare = async () => {
    setComparing(true);
    try {
      const res = await api.post("/couriers/compare", packageArgs());
      setQuotes(res.data?.quotes || {});
      setRecommended(res.data?.recommended || null);
      // Preselect the cheapest serviceable option, but leave the choice open.
      setSelected(res.data?.recommended || null);
      if (!res.data?.recommended) {
        toast.warn("Neither courier returned a usable quote for this parcel.");
      }
    } catch (err) {
      toast.error(formatApiError(err, "Failed to compare couriers"));
    } finally {
      setComparing(false);
    }
  };

  const handlePush = async () => {
    if (!selected) return;
    setPushing(true);
    try {
      const res = await api.post("/couriers/push", {
        ...packageArgs(),
        courier: selected,
        hsn_code: form.hsn_code || undefined,
        e_waybill: form.e_waybill || undefined,
      });
      const label = COURIERS[selected]?.label || selected;
      const awb = res.data.waybill || res.data.tracking_id;
      toast.success(`Pushed to ${label}! AWB: ${awb}`);
      onSuccess(awb, selected, res.data);
      onClose();
    } catch (err) {
      toast.error(formatApiError(err));
    } finally {
      setPushing(false);
    }
  };

  const selectedTheme = selected ? courierTheme(selected) : null;

  return (
    <div className="dlv-modal-overlay" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="dlv-modal cp-modal">
        <div className="dlv-modal-header">
          <div>
            <div className="dlv-modal-title">🚚 Ship Order</div>
            <div
              style={{
                fontSize: 11.5,
                color: "var(--text3)",
                fontFamily: "'DM Mono',monospace",
                marginTop: 2,
              }}
            >
              {order.order_id}
            </div>
          </div>
          <button className="lb-close" onClick={onClose}>
            ✕
          </button>
        </div>

        <div className="dlv-modal-body">
          {/* ── Step 1: package ── */}
          <div className="cp-step-label">
            <span className="cp-step-num">1</span> Package details
          </div>

          <div className="form-grid-2">
            <div className="form-field">
              <label className="form-label">Payment Mode</label>
              <select
                className="form-select"
                value={form.payment_mode}
                onChange={(e) => set("payment_mode", e.target.value)}
              >
                <option value="Prepaid">Prepaid</option>
                <option value="COD">COD</option>
              </select>
            </div>
            {form.payment_mode === "COD" && (
              <div className="form-field">
                <label className="form-label">COD Amount (₹)</label>
                <input
                  className="form-input"
                  type="number"
                  value={form.cod_amount}
                  onChange={(e) => set("cod_amount", e.target.value)}
                />
                {/* Ekart hard-caps COD at ₹49,999; warn before the API rejects it. */}
                {parseFloat(form.cod_amount) > 49999 && (
                  <div style={{ fontSize: 11, color: "var(--red)", marginTop: 4 }}>
                    Over Ekart's ₹49,999 COD limit — Delhivery only.
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="form-grid-2">
            {[
              ["weight", "Weight (kg)", "0.1", "0.1"],
              ["length", "Length (cm)", "", ""],
              ["breadth", "Breadth (cm)", "", ""],
              ["height", "Height (cm)", "", ""],
            ].map(([k, l, step, min]) => (
              <div className="form-field" key={k}>
                <label className="form-label">{l}</label>
                <input
                  className="form-input"
                  type="number"
                  step={step || undefined}
                  min={min || undefined}
                  value={form[k]}
                  onChange={(e) => set(k, e.target.value)}
                />
              </div>
            ))}
          </div>

          <div className="form-grid-2">
            <div className="form-field">
              <label className="form-label">HSN Code (optional)</label>
              <input
                className="form-input"
                placeholder="e.g. 85171290"
                value={form.hsn_code}
                onChange={(e) => setForm((p) => ({ ...p, hsn_code: e.target.value }))}
              />
            </div>
            <div className="form-field">
              <label className="form-label">E-Waybill (if &gt;₹50k)</label>
              <input
                className="form-input"
                placeholder="E-waybill number"
                value={form.e_waybill}
                onChange={(e) => setForm((p) => ({ ...p, e_waybill: e.target.value }))}
              />
            </div>
          </div>

          {/* ── Step 2: compare ── */}
          <div className="cp-step-label" style={{ marginTop: 6 }}>
            <span className="cp-step-num">2</span> Compare couriers
          </div>

          {!quotes && !comparing && (
            <div className="cp-compare-prompt">
              <div style={{ fontSize: 12.5, color: "var(--text2)", marginBottom: 9 }}>
                Check serviceability, cost and delivery time for both partners before shipping.
              </div>
              <button className="lb-btn lb-btn-primary" onClick={handleCompare}>
                ⚖️ Compare Delhivery &amp; Ekart
              </button>
            </div>
          )}

          {comparing && (
            <div className="cp-compare-prompt" style={{ color: "var(--text3)", fontSize: 12.5 }}>
              Checking serviceability and fetching rates from both couriers…
            </div>
          )}

          {quotes && !comparing && (
            <>
              <div className="cp-quote-grid">
                {["delhivery", "ekart"].map((key) => (
                  <QuoteCard
                    key={key}
                    courierKey={key}
                    quote={quotes[key]}
                    selected={selected === key}
                    recommended={recommended === key}
                    onSelect={setSelected}
                  />
                ))}
              </div>
              <button className="cp-recheck" onClick={handleCompare}>
                ↻ Re-check rates
              </button>
            </>
          )}
        </div>

        <div className="dlv-modal-footer">
          <button className="lb-btn lb-btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button
            className="lb-btn lb-btn-primary"
            onClick={handlePush}
            disabled={!selected || pushing}
            title={
              selected
                ? `Push this order to ${selectedTheme?.label}`
                : "Compare couriers and pick one first"
            }
            style={
              selected
                ? {
                    background: selectedTheme.cssVar,
                    borderColor: selectedTheme.cssVar,
                    color: "#fff",
                  }
                : undefined
            }
          >
            {pushing
              ? "Pushing…"
              : selected
                ? `🚀 Push to ${selectedTheme.label}`
                : "🚀 Push Order"}
          </button>
        </div>
      </div>
    </div>
  );
}
