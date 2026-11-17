// src/dashboard/ReviewsSection.jsx
//
// Reviews tab — approve or reject buyer reviews before mtm-store shows them
// (`review-moderation`). Backend: routes/review_moderation.py.
//
// Reject only spam, abuse, personal data or off-topic text. An honest low rating
// is approved and followed up instead — hiding bad reviews breaks Google's policy.
import { useCallback, useEffect, useState } from "react";
import { fetchReviews, decideReview, fetchReviewFlow, saveReviewFlow, editReviewTemplate } from "./dashboardApi";

const FILTERS = [
  ["pending", "Pending"],
  ["approved", "Approved"],
  ["rejected", "Rejected"],
  ["all", "All"],
];

const errText = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return (typeof d === "string" ? d : d?.message) || err?.message || fallback;
};

const stars = (n) => "★".repeat(Math.max(0, n || 0)) + "☆".repeat(Math.max(0, 5 - (n || 0)));

export default function ReviewsSection({ isMobile }) {
  const [filter, setFilter] = useState("pending");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(null);

  const load = useCallback(async () => {
    setError("");
    try {
      setData(await fetchReviews(filter));
    } catch (err) {
      setError(errText(err, "Could not load reviews."));
    }
  }, [filter]);

  useEffect(() => {
    load();
  }, [load]);

  const decide = async (id, status) => {
    setBusy(id);
    setError("");
    try {
      await decideReview(id, status);
      await load();
    } catch (err) {
      setError(errText(err, "Could not save."));
    } finally {
      setBusy(null);
    }
  };

  const card = isMobile ? { ...st.card, ...st.cardMobile } : st.card;
  const ready = data?.ready;

  return (
    <div>
      <MessageFlow card={card} />
      <div style={card}>
        <div style={st.head}>
          <span style={st.title}>Buyer reviews</span>
          <span style={st.meta}>Reject only spam, abuse, personal data or off-topic text</span>
        </div>
        {data && !ready && (
          <div style={st.warn}>
            Approval is off until mtm-store adds <code>reviews.status</code>. Until then every review is
            already live on the site; this list is read-only.
          </div>
        )}
        <div style={st.chips}>
          {FILTERS.map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setFilter(id)}
              style={{ ...st.chip, ...(filter === id ? st.chipActive : {}) }}
            >
              {label}
              {ready && id !== "all" && data?.counts?.[id] != null && <span style={st.count}>{data.counts[id]}</span>}
            </button>
          ))}
        </div>
        {error && <div style={st.error}>{error}</div>}
      </div>

      {data && data.items.length === 0 && <div style={{ ...card, ...st.empty }}>Nothing here.</div>}

      {data?.items.map((r) => (
        <div key={r.review_id} style={card}>
          <div style={st.row}>
            <span style={{ ...st.stars, color: r.needs_follow_up ? "var(--dt-redText)" : "var(--dt-accent)" }}>
              {stars(r.rating)}
            </span>
            {r.needs_follow_up && <span style={st.followTag}>Follow up</span>}
            {r.status && <span style={st.statusTag}>{r.status}</span>}
            <span style={st.meta}>{r.created_at ? new Date(r.created_at).toLocaleString("en-IN") : ""}</span>
          </div>
          <div style={st.product}>
            {r.page_url ? (
              <a href={r.page_url} target="_blank" rel="noreferrer" style={st.link}>
                {r.product_name || `Product ${r.product_id}`} ↗
              </a>
            ) : (
              r.product_name || `Product ${r.product_id}`
            )}
          </div>
          <div style={st.text}>{r.description || <i style={st.meta}>No written review</i>}</div>
          <div style={st.meta}>
            {[r.customer_name, r.mobile, r.order_id && `Order ${r.order_id}`, r.source].filter(Boolean).join(" · ")}
          </div>
          {ready && (
            <div style={st.actions}>
              <button
                type="button"
                disabled={busy === r.review_id || r.status === "approved"}
                onClick={() => decide(r.review_id, "approved")}
                style={{ ...st.btn, ...st.btnPrimary, ...(r.status === "approved" ? st.btnOff : {}) }}
              >
                Approve
              </button>
              <button
                type="button"
                disabled={busy === r.review_id || r.status === "rejected"}
                onClick={() => decide(r.review_id, "rejected")}
                style={{ ...st.btn, ...st.btnDanger, ...(r.status === "rejected" ? st.btnOff : {}) }}
              >
                Reject
              </button>
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

// ── Message flow: every message the buyer gets, in order, with its words ─────

function EditText({ label, value, onSave, rows = 4, saveLabel = "Save", note }) {
  const [draft, setDraft] = useState(value);
  const [editing, setEditing] = useState(false);
  const [msg, setMsg] = useState("");
  useEffect(() => setDraft(value), [value]);

  const save = async () => {
    setMsg("");
    try {
      await onSave(draft);
      setEditing(false);
    } catch (err) {
      setMsg(errText(err, "Could not save."));
    }
  };

  return (
    <div style={st.msgBox}>
      <div style={st.msgLabel}>
        <span>{label}</span>
        {!editing && onSave && (
          <button type="button" style={st.linkBtn} onClick={() => setEditing(true)}>
            Edit
          </button>
        )}
      </div>
      {editing ? (
        <>
          <textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={rows} style={st.textarea} />
          {note && <div style={st.meta}>{note}</div>}
          <div style={st.actions}>
            <button type="button" style={{ ...st.btn, ...st.btnPrimary }} onClick={save}>
              {saveLabel}
            </button>
            <button type="button" style={st.btn} onClick={() => { setDraft(value); setEditing(false); }}>
              Cancel
            </button>
          </div>
        </>
      ) : (
        <div style={st.msgText}>{value || <i style={st.meta}>(not set)</i>}</div>
      )}
      {msg && <div style={st.error}>{msg}</div>}
    </div>
  );
}

function NumberSetting({ label, value, onSave }) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  return (
    <label style={st.numRow}>
      <span>{label}</span>
      <input
        type="number"
        min="0"
        max="23"
        value={v}
        onChange={(e) => setV(e.target.value)}
        onBlur={() => String(v) !== String(value) && onSave(v)}
        style={st.num}
      />
    </label>
  );
}

function TemplateText({ tpl, lang, onEdit }) {
  if (!tpl) return <div style={st.meta}>Not on Meta yet ({lang}).</div>;
  const text = [tpl.body, tpl.footer, tpl.buttons?.length ? tpl.buttons.map((b) => `[${b}]`).join("  ") : ""]
    .filter(Boolean)
    .join("\n\n");
  return (
    <div>
      <span style={st.statusTag}>{tpl.status}</span>{" "}
      {tpl.rejected_reason && tpl.rejected_reason !== "NONE" && <span style={st.followTag}>{tpl.rejected_reason}</span>}
      {onEdit ? (
        <EditText
          label={lang === "hi" ? "Hindi" : "English"}
          value={tpl.body}
          onSave={onEdit}
          rows={9}
          saveLabel="Submit to Meta"
          note="Keep {{1}} (name) and {{2}} (product). It goes back to Meta for approval; Meta allows about one edit a day."
        />
      ) : (
        <div style={st.msgBox}>
          <div style={st.msgLabel}>{lang === "hi" ? "Hindi" : "English"}</div>
          <div style={st.msgText}>{text}</div>
        </div>
      )}
    </div>
  );
}

function Step({ n, when, children }) {
  return (
    <div style={st.step}>
      <div style={st.stepDot}>{n}</div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={st.stepWhen}>{when}</div>
        {children}
      </div>
    </div>
  );
}

function MessageFlow({ card }) {
  const [flow, setFlow] = useState(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(true);

  const load = useCallback(async () => {
    try {
      setFlow(await fetchReviewFlow());
    } catch (err) {
      setError(errText(err, "Could not load the message flow."));
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  const save = async (key, value) => {
    const res = await saveReviewFlow({ [key]: value });
    setFlow((f) => ({ ...f, settings: res.settings }));
  };
  const editTpl = (lang) => async (body) => {
    await editReviewTemplate(lang, body);
    await load();
  };

  const s = flow?.settings || {};
  const rq = flow?.templates?.review_request || {};
  const dsp = flow?.templates?.order_dispatched || {};

  return (
    <div style={card}>
      <div style={st.head}>
        <span style={st.title}>Message flow</span>
        <button type="button" style={st.linkBtn} onClick={() => setOpen((o) => !o)}>
          {open ? "Hide" : "Show"}
        </button>
      </div>
      {error && <div style={st.error}>{error}</div>}
      {flow && open && (
        <>
          <div style={flow.enabled ? st.ok : st.warn}>
            Review requests are {flow.enabled ? "ON" : "OFF (REVIEW_REQUESTS_ENABLED on the server)"} · orders from{" "}
            {flow.start}
          </div>
          {flow.template_error && <div style={st.error}>{flow.template_error}</div>}

          <Step n={1} when="Dispatch · customer wrote to us in the last 24 hours">
            <div style={st.meta}>Tracking text + dispatch slip PDF, then:</div>
            <EditText label="Support message · English" value={s.support_en} onSave={(v) => save("support_en", v)} />
            <EditText label="Support message · Hindi" value={s.support_hi} onSave={(v) => save("support_hi", v)} />
          </Step>

          <Step n={2} when="Dispatch · chat closed (no message from the customer in 24 hours)">
            <div style={st.meta}>Template order_dispatched with the slip PDF. Edit it in WhatsApp Manager.</div>
            <TemplateText tpl={dsp.en} lang="en" />
          </Step>

          <Step n={3} when="After delivery · 3 days after the order if delivered, 7 if only shipped (mtm-store decides)">
            <div style={st.numWrap}>
              <NumberSetting label="Send from (hour, IST)" value={s.send_start_hour} onSave={(v) => save("send_start_hour", v)} />
              <NumberSetting label="Until (hour, IST)" value={s.send_end_hour} onSave={(v) => save("send_end_hour", v)} />
            </div>
            <div style={st.meta}>Template review_request · Hindi when the customer writes in Hindi, else English.</div>
            <TemplateText tpl={rq.en} lang="en" onEdit={editTpl("en")} />
            <TemplateText tpl={rq.hi} lang="hi" onEdit={editTpl("hi")} />
          </Step>

          <Step n={4} when={`Reminder · once, ${s.reminder_days} days later, only if no review yet`}>
            <div style={st.numWrap}>
              <NumberSetting label="Days after the first ask" value={s.reminder_days} onSave={(v) => save("reminder_days", v)} />
            </div>
            <div style={st.meta}>Same review_request template. Never more than one reminder.</div>
          </Step>

          <Step n={5} when="Customer replies STOP / band karo / मत भेजो">
            <div style={st.meta}>No more review messages to that number. Order updates continue.</div>
            <EditText label="Reply · English" value={s.optout_en} onSave={(v) => save("optout_en", v)} rows={2} />
            <EditText label="Reply · Hindi" value={s.optout_hi} onSave={(v) => save("optout_hi", v)} rows={2} />
          </Step>

          <Step n={6} when="Customer rates 1 or 2 stars">
            <div style={st.meta}>No message is sent. The review shows below with a Follow up tag — call the customer.</div>
          </Step>
        </>
      )}
    </div>
  );
}

const st = {
  card: {
    background: "var(--dt-surface)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    padding: "18px 20px",
    marginBottom: 16,
    boxShadow: "0 1px 2px rgba(16,24,40,0.04), 0 8px 24px -14px rgba(16,24,40,0.12)",
  },
  cardMobile: { padding: "14px 12px", borderRadius: 12, marginBottom: 12 },
  head: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap", marginBottom: 12 },
  title: {
    fontSize: 14.5,
    fontWeight: 800,
    color: "var(--dt-text)",
    borderLeft: "3px solid var(--dt-accent)",
    paddingLeft: 10,
  },
  meta: { fontSize: 12, color: "var(--dt-text4)", overflowWrap: "anywhere" },
  warn: {
    fontSize: 13,
    color: "var(--dt-warnFg)",
    background: "var(--dt-warnBg)",
    borderRadius: 10,
    padding: "10px 12px",
    marginBottom: 12,
  },
  chips: { display: "flex", flexWrap: "wrap", gap: 8 },
  chip: {
    display: "inline-flex",
    alignItems: "center",
    gap: 8,
    minHeight: 40,
    padding: "8px 14px",
    borderRadius: 999,
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface2)",
    color: "var(--dt-text2)",
    fontSize: 13,
    fontWeight: 600,
    cursor: "pointer",
  },
  chipActive: { borderColor: "var(--dt-accent)", color: "var(--dt-accent)", background: "var(--dt-surface)" },
  count: { fontSize: 11, color: "var(--dt-text4)" },
  error: { marginTop: 12, fontSize: 13, color: "var(--dt-redText)" },
  empty: { fontSize: 13, color: "var(--dt-text4)" },
  row: { display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 6 },
  stars: { fontSize: 18, letterSpacing: 1 },
  followTag: {
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
    color: "var(--dt-redText)",
    border: "1px solid var(--dt-dangerBorder)",
    borderRadius: 6,
    padding: "2px 6px",
  },
  statusTag: {
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
    color: "var(--dt-infoFg)",
    background: "var(--dt-infoBg)",
    borderRadius: 6,
    padding: "2px 6px",
  },
  product: { fontSize: 14, fontWeight: 700, color: "var(--dt-text)", marginBottom: 6 },
  link: { color: "var(--dt-accent)", textDecoration: "none" },
  text: { fontSize: 14, color: "var(--dt-text2)", whiteSpace: "pre-wrap", overflowWrap: "anywhere", marginBottom: 8 },
  actions: { display: "flex", gap: 8, marginTop: 12 },
  btn: {
    flex: "0 0 auto",
    minHeight: 40,
    padding: "8px 18px",
    borderRadius: 10,
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface)",
    color: "var(--dt-text2)",
    fontSize: 13.5,
    fontWeight: 700,
    cursor: "pointer",
  },
  btnPrimary: {
    color: "#fff",
    border: "none",
    background: "linear-gradient(135deg, var(--dt-accent) 0%, var(--dt-accent2) 100%)",
  },
  btnDanger: { color: "var(--dt-redText)", borderColor: "var(--dt-dangerBorder)" },
  btnOff: { opacity: 0.45, cursor: "default" },
  ok: {
    fontSize: 13,
    color: "var(--dt-infoFg)",
    background: "var(--dt-infoBg)",
    borderRadius: 10,
    padding: "10px 12px",
    marginBottom: 12,
  },
  step: { display: "flex", gap: 12, padding: "12px 0", borderTop: "1px solid var(--dt-border)" },
  stepDot: {
    flex: "0 0 26px",
    height: 26,
    borderRadius: 999,
    background: "var(--dt-accent)",
    color: "#fff",
    fontSize: 13,
    fontWeight: 800,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
  },
  stepWhen: { fontSize: 13.5, fontWeight: 700, color: "var(--dt-text)", marginBottom: 6 },
  msgBox: {
    marginTop: 8,
    border: "1px solid var(--dt-border2)",
    borderRadius: 10,
    padding: "10px 12px",
    background: "var(--dt-surface2)",
  },
  msgLabel: {
    display: "flex",
    justifyContent: "space-between",
    fontSize: 11.5,
    fontWeight: 700,
    color: "var(--dt-text4)",
    textTransform: "uppercase",
    marginBottom: 6,
  },
  msgText: { fontSize: 13.5, color: "var(--dt-text2)", whiteSpace: "pre-wrap", overflowWrap: "anywhere" },
  linkBtn: {
    border: "none",
    background: "none",
    color: "var(--dt-accent)",
    fontSize: 12.5,
    fontWeight: 700,
    cursor: "pointer",
    padding: 0,
  },
  textarea: {
    width: "100%",
    boxSizing: "border-box",
    fontSize: 16,
    fontFamily: "inherit",
    padding: 10,
    borderRadius: 8,
    border: "1px solid var(--dt-border3)",
    background: "var(--dt-surface)",
    color: "var(--dt-text)",
  },
  numWrap: { display: "flex", gap: 12, flexWrap: "wrap", margin: "4px 0 8px" },
  numRow: { display: "flex", alignItems: "center", gap: 8, fontSize: 13, color: "var(--dt-text2)" },
  num: {
    width: 64,
    fontSize: 16,
    padding: "6px 8px",
    borderRadius: 8,
    border: "1px solid var(--dt-border3)",
    background: "var(--dt-surface)",
    color: "var(--dt-text)",
  },
};
