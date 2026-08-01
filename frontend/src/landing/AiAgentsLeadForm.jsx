// src/landing/AiAgentsLeadForm.jsx
// ─────────────────────────────────────────────────────────────────────────────
// "Interested? Book a call" — the conversion point of the /ai-agents page.
//
// Posts to POST /leads/book-call, which emails the sales team the same way a new
// order does (services/email_service.py), plus sends the visitor an acknowledgement.
//
// Uses a bare axios call rather than the shared api instance: that instance
// attaches a Clerk token, and this form is for signed-out visitors. It still
// resolves VITE_API_URL the same way so the production "/api" proxy is honoured.
//
// The `company_website` input is a honeypot. It is hidden from people (and from
// screen readers via aria-hidden + tabIndex -1) but visible to a scraping bot,
// which fills every field it finds. The server silently drops any submission
// that has it filled.
// ─────────────────────────────────────────────────────────────────────────────

import { useState } from "react";
import axios from "axios";

const API = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

const BUSINESS_TYPES = [
  "E-commerce brand",
  "Wholesale supplier / distributor",
  "Retailer with a WhatsApp counter",
  "Manufacturer",
  "Other",
];

const ORDER_BANDS = [
  "Under 100 / month",
  "100 – 500 / month",
  "500 – 2,000 / month",
  "2,000+ / month",
];

const EMPTY = {
  name: "", company: "", email: "", phone: "",
  business_type: "", monthly_orders: "", message: "",
  company_website: "", // honeypot
};

export default function AiAgentsLeadForm() {
  const [form, setForm] = useState(EMPTY);
  const [state, setState] = useState("idle"); // idle | sending | done | error
  const [error, setError] = useState("");

  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));

  const submit = async (e) => {
    e.preventDefault();
    if (state === "sending") return;

    // Mirror the server's rule so the common mistake is caught without a round trip.
    if (!form.name.trim()) { setError("Please tell us your name."); return; }
    if (!form.email.trim() && !form.phone.trim()) {
      setError("Please leave an email address or a phone number.");
      return;
    }

    setState("sending");
    setError("");
    try {
      const { data } = await axios.post(`${API}/leads/book-call`, {
        ...form,
        source: "ai-agents page",
      });
      if (data?.ok) {
        setState("done");
        setForm(EMPTY);
      } else {
        setState("error");
        setError(data?.error || "Something went wrong. Please try again.");
      }
    } catch {
      setState("error");
      setError("Could not reach the server. Please try again, or message us on WhatsApp.");
    }
  };

  if (state === "done") {
    return (
      <div className="ag-card ag-glow ag-form ag-r in" role="status">
        <div className="ag-done">
          <span className="ag-done-tick">✓</span>
          <h3>Request received.</h3>
          <p>
            Our team will reach out shortly to set up a live walkthrough on your own catalogue.
            Check your inbox for a confirmation.
          </p>
          <button type="button" className="ag-ghost" onClick={() => setState("idle")}>
            Send another request
          </button>
        </div>
      </div>
    );
  }

  return (
    <form className="ag-card ag-glow ag-form ag-r" onSubmit={submit} noValidate>
      <h3>Interested? Book a call.</h3>
      <p className="ag-note">
        Tell us a little about your business. No obligation, no sales script.
      </p>

      <div className="ag-field-row">
        <label className="ag-field">
          <span>Your name *</span>
          <input value={form.name} onChange={set("name")} autoComplete="name" required />
        </label>
        <label className="ag-field">
          <span>Company</span>
          <input value={form.company} onChange={set("company")} autoComplete="organization" />
        </label>
      </div>

      <div className="ag-field-row">
        <label className="ag-field">
          <span>Email</span>
          <input type="email" value={form.email} onChange={set("email")} autoComplete="email" inputMode="email" />
        </label>
        <label className="ag-field">
          <span>Phone / WhatsApp</span>
          <input type="tel" value={form.phone} onChange={set("phone")} autoComplete="tel" inputMode="tel" />
        </label>
      </div>

      <div className="ag-field-row">
        <label className="ag-field">
          <span>Business type</span>
          <select value={form.business_type} onChange={set("business_type")}>
            <option value="">Select…</option>
            {BUSINESS_TYPES.map((b) => <option key={b} value={b}>{b}</option>)}
          </select>
        </label>
        <label className="ag-field">
          <span>Monthly orders</span>
          <select value={form.monthly_orders} onChange={set("monthly_orders")}>
            <option value="">Select…</option>
            {ORDER_BANDS.map((b) => <option key={b} value={b}>{b}</option>)}
          </select>
        </label>
      </div>

      <label className="ag-field">
        <span>Anything specific you want to see?</span>
        <textarea rows={3} value={form.message} onChange={set("message")} maxLength={2000} />
      </label>

      {/* Honeypot — off-screen, never announced, never tabbable. */}
      <div className="ag-hp" aria-hidden="true">
        <label>
          Company website
          <input
            type="text"
            tabIndex={-1}
            autoComplete="off"
            value={form.company_website}
            onChange={set("company_website")}
          />
        </label>
      </div>

      {error && <p className="ag-err" role="alert">{error}</p>}

      <button type="submit" className="ag-primary full" disabled={state === "sending"}>
        {state === "sending" ? "Sending…" : "Book a call"}
      </button>
      <p className="ag-note">
        We reply from our sales desk, usually the same working day. Your details are used only to
        contact you about FastOrderLogic.
      </p>

      <style>{FORM_CSS}</style>
    </form>
  );
}

const FORM_CSS = `
.ag-form{display:flex;flex-direction:column;gap:13px}
.ag-form h3{margin-bottom:2px}
.ag-field-row{display:grid;gap:13px;grid-template-columns:1fr 1fr}
.ag-field{display:flex;flex-direction:column;gap:6px}
.ag-field > span{font-size:12px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;color:var(--ink4)}
.ag-field input,.ag-field select,.ag-field textarea{
  font:inherit;font-size:15px;color:var(--ink);
  background:color-mix(in srgb,var(--band) 60%,transparent);
  border:1px solid var(--line2);border-radius:10px;padding:11px 13px;width:100%;
  transition:border-color .18s,box-shadow .18s;
  /* 16px on iOS stops Safari zooming the whole page on focus */
}
.ag-field textarea{resize:vertical;min-height:76px}
.ag-field input:focus,.ag-field select:focus,.ag-field textarea:focus{
  outline:none;border-color:var(--indigo);
  box-shadow:0 0 0 3px color-mix(in srgb,var(--indigo) 22%,transparent)}
.ag-field select{appearance:none;cursor:pointer;
  background-image:linear-gradient(45deg,transparent 50%,currentColor 50%),linear-gradient(135deg,currentColor 50%,transparent 50%);
  background-position:calc(100% - 18px) 50%,calc(100% - 13px) 50%;
  background-size:5px 5px,5px 5px;background-repeat:no-repeat;padding-right:36px}
.ag[data-theme="dark"] .ag-field select option{background:#0f1526;color:#eef2fb}
.ag-hp{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}
.ag-err{font-size:13.5px;color:var(--rose);font-weight:650}
.ag-primary.full{width:100%;margin-top:4px}
.ag-primary:disabled{opacity:.6;cursor:not-allowed;transform:none}
.ag-ghost{margin-top:14px;font:inherit;font-size:14px;font-weight:650;cursor:pointer;
  background:none;border:1px solid var(--line2);color:var(--ink2);padding:10px 18px;border-radius:9px}
.ag-done{text-align:center;padding:14px 0}
.ag-done-tick{display:grid;place-items:center;width:52px;height:52px;margin:0 auto 16px;
  border-radius:50%;font-size:25px;font-weight:900;color:var(--green);
  background:color-mix(in srgb,var(--green) 14%,transparent);
  border:1.5px solid color-mix(in srgb,var(--green) 50%,transparent)}
.ag-done p{font-size:15px;line-height:1.6;color:var(--ink2);margin-top:8px}
@media (max-width:680px){
  .ag-field-row{grid-template-columns:1fr}
  .ag-field input,.ag-field select,.ag-field textarea{font-size:16px}
}
`;
