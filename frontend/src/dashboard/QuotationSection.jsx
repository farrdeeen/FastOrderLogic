// src/dashboard/QuotationSection.jsx
//
// Quotation tab — pick store products (with their variants and add-ons), adjust
// prices, optionally add the client, and download a corporate PDF. Quotations
// are saved by subject so they can be reloaded and re-sent.
//
// The backend (routes/quotation.py) prints exactly the prices sent from here;
// editing a price never changes the store. Picking a variant option resets the
// device price to base + that option's surcharge — type over it after if needed.
//
// Ticked add-ons are bundled INTO the item: one line, priced device + add-ons.
// To offer alternatives (GPS + DaSh antenna vs GPS + Raivens antenna), use
// "Duplicate" and tick a different add-on. There is no grand total on purpose:
// the customer may take only some of the lines. Shipping & packaging is one
// sentence in the terms (single address, per set, or left out).
import { useCallback, useEffect, useState } from "react";
import {
  searchQuoteProducts, fetchQuoteProduct, downloadQuotePdf,
  fetchSavedQuotes, fetchSavedQuote, saveQuote, deleteSavedQuote,
} from "./dashboardApi";
import { saveBlob } from "../components/orders/helpers";

const errText = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return (typeof d === "string" ? d : d?.message) || err?.message || fallback;
};
const rs = (v) => `₹${Number(v || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
const num = (v) => (v === "" ? "" : Number(v));

const CLIENT_FIELDS = [
  ["name", "Company name"], ["contact_person", "Contact person"], ["address", "Address", true],
  ["phone", "Phone"], ["email", "Email"], ["gstin", "GSTIN"],
];
const SHIPPING_MODES = [
  ["", "Leave out"],
  ["single", "Single address (one charge)"],
  ["per_set", "Multiple addresses (charge per set)"],
];
const EMPTY = {
  id: null, heading: "Quotation", subject: "", valid_until: "", client: {}, items: [],
  notes: "Prices are inclusive of GST.\nDelivery within 7-10 working days from the date of confirmed order.",
  shipping: { mode: "", charge: "", method: "" },
};
const HEADINGS = ["Quotation", "Price List", "Proforma Invoice", "Estimate", "Rate Card"];
const fmtDate = (iso) =>
  iso ? new Date(`${iso}T00:00:00`).toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" }) : "";

function priceFor(item, variants) {
  return variants.reduce((sum, v) => {
    const g = (item.variant_groups || []).find((x) => x.name === v.name);
    return sum + (g?.options.find((o) => o.label === v.option)?.price || 0);
  }, item.base_price || 0);
}

const setPrice = (it) =>
  (Number(it.unit_price) || 0) + it.addons.reduce((s, a) => s + (Number(a.unit_price) || 0), 0);

export default function QuotationSection({ isMobile }) {
  const [q, setQ] = useState(EMPTY);
  const [saved, setSaved] = useState([]);
  const [savedFilter, setSavedFilter] = useState("");
  const [search, setSearch] = useState("");
  const [results, setResults] = useState([]);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");

  const subject = q.subject.trim() || "Quotation";

  const loadSaved = useCallback(() => {
    fetchSavedQuotes(savedFilter).then(setSaved).catch((e) => setMsg(errText(e, "Could not load saved")));
  }, [savedFilter]);
  useEffect(loadSaved, [loadSaved]);

  useEffect(() => {
    const t = setTimeout(() => {
      if (!search.trim()) return setResults([]);
      searchQuoteProducts(search).then(setResults).catch((e) => setMsg(errText(e, "Search failed")));
    }, 250);
    return () => clearTimeout(t);
  }, [search]);

  const setItem = (i, patch) =>
    setQ((cur) => ({ ...cur, items: cur.items.map((it, n) => (n === i ? { ...it, ...patch } : it)) }));
  const setShipping = (patch) => setQ((cur) => ({ ...cur, shipping: { ...cur.shipping, ...patch } }));

  const addProduct = async (pid) => {
    setBusy("add");
    try {
      const d = await fetchQuoteProduct(pid);
      const variants = d.variant_groups.map((g) => ({ name: g.name, option: g.options[0]?.label || "" }));
      const item = { ...d, qty: 1, variants, addons: [], available_addons: d.addons };
      item.unit_price = priceFor(item, variants);
      setQ((cur) => ({ ...cur, items: [...cur.items, item] }));
      setSearch("");
    } catch (e) {
      setMsg(errText(e, "Could not add product"));
    } finally {
      setBusy("");
    }
  };

  const duplicate = (i) =>
    setQ((cur) => ({ ...cur, items: [...cur.items.slice(0, i + 1), { ...cur.items[i], addons: [] }, ...cur.items.slice(i + 1)] }));

  const pickVariant = (i, name, option) => {
    const it = q.items[i];
    const variants = it.variants.map((v) => (v.name === name ? { ...v, option } : v));
    setItem(i, { variants, unit_price: priceFor(it, variants) });
  };

  const toggleAddon = (i, a) => {
    const it = q.items[i];
    const on = it.addons.some((x) => x.product_id === a.product_id);
    setItem(i, {
      addons: on
        ? it.addons.filter((x) => x.product_id !== a.product_id)
        : [...it.addons, { product_id: a.product_id, name: a.name, image_url: a.image_url, unit_price: a.price }],
    });
  };

  // One price per add-on, editable whether or not it is ticked.
  const setAddonPrice = (i, pid, price) => {
    const it = q.items[i];
    setItem(i, {
      available_addons: (it.available_addons || []).map((a) => (a.product_id === pid ? { ...a, price } : a)),
      addons: it.addons.map((a) => (a.product_id === pid ? { ...a, unit_price: price } : a)),
    });
  };

  const payload = () => ({
    heading: q.heading.trim() || "Quotation", subject: q.subject.trim(), notes: q.notes, client: q.client,
    ref: q.id ? `MTM/Q/${q.id}` : "",
    valid_until: fmtDate(q.valid_until), valid_until_iso: q.valid_until,
    shipping: { ...q.shipping, charge: Number(q.shipping.charge) || 0 },
    items: q.items.map((it) => ({
      ...it, qty: Number(it.qty) || 0, unit_price: Number(it.unit_price) || 0,
      addons: it.addons.map((a) => ({ ...a, unit_price: Number(a.unit_price) || 0 })),
    })),
  });

  const pdf = async () => {
    setBusy("pdf");
    setMsg("");
    try {
      saveBlob(await downloadQuotePdf(payload()), `${subject}${q.client.name ? ` - ${q.client.name}` : ""}.pdf`);
    } catch (e) {
      setMsg(errText(e, "PDF failed"));
    } finally {
      setBusy("");
    }
  };

  const save = async (asNew) => {
    if (!q.subject.trim()) return setMsg("Add a subject to save");
    setBusy("save");
    try {
      const { id } = await saveQuote({ id: asNew ? null : q.id, name: q.subject.trim(), payload: payload() });
      setQ((cur) => ({ ...cur, id }));
      setMsg("Saved");
      loadSaved();
    } catch (e) {
      setMsg(errText(e, "Save failed"));
    } finally {
      setBusy("");
    }
  };

  const open = async (id) => {
    try {
      const r = await fetchSavedQuote(id);
      const p = r.payload;
      setQ({
        ...EMPTY, id: r.id, heading: p.heading || "Quotation", subject: p.subject || r.name, notes: p.notes ?? EMPTY.notes,
        client: p.client || {}, items: (p.items || []).map((it) => ({ ...it, addons: it.addons || [] })),
        valid_until: p.valid_until_iso || "", shipping: { ...EMPTY.shipping, ...(p.shipping || {}) },
      });
      setMsg("");
    } catch (e) {
      setMsg(errText(e, "Could not open"));
    }
  };

  const remove = async (id) => {
    if (!window.confirm("Delete this saved quotation?")) return;
    await deleteSavedQuote(id).catch((e) => setMsg(errText(e, "Delete failed")));
    if (q.id === id) setQ((cur) => ({ ...cur, id: null }));
    loadSaved();
  };

  const card = isMobile ? { ...st.card, padding: "14px 12px" } : st.card;

  return (
    <div style={{ display: "grid", gridTemplateColumns: isMobile ? "1fr" : "260px 1fr", gap: 16, alignItems: "start" }}>
      {/* ── Saved ── */}
      <div style={card}>
        <div style={st.title}>Saved quotations</div>
        <input style={st.input} placeholder="Filter by subject" value={savedFilter}
          onChange={(e) => setSavedFilter(e.target.value)} />
        <button style={{ ...st.btn, width: "100%", margin: "8px 0" }} onClick={() => setQ(EMPTY)}>+ New quotation</button>
        {saved.length === 0 && <div style={st.muted}>Nothing saved yet.</div>}
        {saved.map((s) => (
          <div key={s.id} style={{ ...st.savedRow, ...(s.id === q.id ? st.savedActive : null) }}>
            <button style={st.linkBtn} onClick={() => open(s.id)}>
              <b>{s.name}</b>
              <div style={st.muted}>{s.updated_at ? new Date(s.updated_at).toLocaleDateString("en-GB") : ""}</div>
            </button>
            <button style={st.x} onClick={() => remove(s.id)} aria-label={`Delete ${s.name}`}>×</button>
          </div>
        ))}
      </div>

      <div>
        {/* ── Quotation details ── */}
        <div style={card}>
          <div style={st.title}>Quotation details</div>
          <div style={st.grid}>
            <label style={st.label}>Document heading
              <input style={st.input} list="quote-headings" value={q.heading} placeholder="Quotation"
                onChange={(e) => setQ({ ...q, heading: e.target.value })} />
              <datalist id="quote-headings">{HEADINGS.map((h) => <option key={h} value={h} />)}</datalist>
            </label>
            <label style={{ ...st.label, gridColumn: isMobile ? "1 / -1" : "span 2" }}>Subject
              <input style={st.input} value={q.subject} placeholder="e.g. SBI Kit"
                onChange={(e) => setQ({ ...q, subject: e.target.value })} />
            </label>
            <label style={st.label}>Valid until (optional)<input type="date" style={st.input} value={q.valid_until}
              onChange={(e) => setQ({ ...q, valid_until: e.target.value })} /></label>
          </div>
          <details style={{ marginTop: 10 }}>
            <summary style={st.summary}>Client details (optional, blanks are left off the PDF)</summary>
            <div style={st.grid}>
              {CLIENT_FIELDS.map(([k, label, multi]) => (
                <label key={k} style={{ ...st.label, ...(multi ? { gridColumn: "1 / -1" } : null) }}>{label}
                  {multi ? (
                    <textarea rows={3} style={st.input} value={q.client[k] || ""}
                      onChange={(e) => setQ({ ...q, client: { ...q.client, [k]: e.target.value } })} />
                  ) : (
                    <input style={st.input} value={q.client[k] || ""}
                      onChange={(e) => setQ({ ...q, client: { ...q.client, [k]: e.target.value } })} />
                  )}
                </label>
              ))}
            </div>
          </details>
        </div>

        {/* ── Terms + shipping ── */}
        <div style={card}>
          <div style={st.title}>Terms &amp; shipping</div>
          <label style={st.label}>Terms (one per line, keep to 2 so page 1 holds everything)
            <textarea rows={2} style={st.input} value={q.notes} onChange={(e) => setQ({ ...q, notes: e.target.value })} />
          </label>
          <div style={st.grid}>
            <label style={st.label}>Shipping &amp; packaging
              <select style={st.input} value={q.shipping.mode} onChange={(e) => setShipping({ mode: e.target.value })}>
                {SHIPPING_MODES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>
            </label>
            {q.shipping.mode && (
              <>
                <label style={st.label}>{q.shipping.mode === "per_set" ? "Charge per set (₹)" : "Total charge (₹)"}
                  <input type="number" min="0" step="0.01" style={st.input} value={q.shipping.charge}
                    onChange={(e) => setShipping({ charge: num(e.target.value) })} /></label>
                <label style={st.label}>Method (optional)<input style={st.input} value={q.shipping.method}
                  placeholder="e.g. Courier (Delhivery)" onChange={(e) => setShipping({ method: e.target.value })} /></label>
              </>
            )}
          </div>
        </div>

        {/* ── Product picker ── */}
        <div style={card}>
          <div style={st.title}>Add products</div>
          <input style={st.input} placeholder="Search products by name or SKU…" value={search}
            onChange={(e) => setSearch(e.target.value)} />
          {results.map((r) => (
            <button key={r.product_id} style={st.result} disabled={busy === "add"} onClick={() => addProduct(r.product_id)}>
              {r.image_url ? <img src={r.image_url} alt="" style={st.thumb} /> : <span style={st.thumb} />}
              <span style={{ flex: 1, textAlign: "left" }}>{r.name}{r.hidden && <span style={st.tag}>hidden</span>}</span>
              <b>{rs(r.price)}</b>
            </button>
          ))}
        </div>

        {/* ── Items ── */}
        {q.items.map((it, i) => (
          <div key={`${it.product_id}-${i}`} style={card}>
            <div style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
              {it.image_url && <img src={it.image_url} alt="" style={{ ...st.thumb, width: 64, height: 64 }} />}
              <div style={{ flex: 1, fontWeight: 700, color: "var(--dt-text)" }}>
                {i + 1}. {it.name}
                {it.addons.length > 0 && (
                  <div style={{ ...st.muted, fontWeight: 500 }}>With {it.addons.map((a) => a.name).join(", ")}</div>
                )}
              </div>
              <button style={st.smallBtn} onClick={() => duplicate(i)} title="Add this device again, e.g. with a different add-on">
                Duplicate
              </button>
              <button style={st.x} onClick={() => setQ({ ...q, items: q.items.filter((_, n) => n !== i) })}
                aria-label="Remove product">×</button>
            </div>
            <div style={st.grid}>
              <label style={st.label}>Category<input style={st.input} value={it.category || ""}
                onChange={(e) => setItem(i, { category: e.target.value })} /></label>
              {(it.variant_groups || []).map((g) => (
                <label key={g.name} style={st.label}>{g.name}
                  <select style={st.input} value={it.variants.find((v) => v.name === g.name)?.option || ""}
                    onChange={(e) => pickVariant(i, g.name, e.target.value)}>
                    {g.options.map((o) => (
                      <option key={o.label} value={o.label}>{o.label}{o.price ? ` (+${rs(o.price)})` : ""}</option>
                    ))}
                  </select>
                </label>
              ))}
              <label style={st.label}>Qty<input type="number" min="1" style={st.input} value={it.qty}
                onChange={(e) => setItem(i, { qty: num(e.target.value) })} /></label>
              <label style={st.label}>Device price (₹)<input type="number" min="0" step="0.01" style={st.input}
                value={it.unit_price} onChange={(e) => setItem(i, { unit_price: num(e.target.value) })} /></label>
            </div>
            {(it.available_addons || []).length > 0 && (
              <div style={{ marginTop: 10 }}>
                <div style={st.muted}>Add-ons (ticked ones are bundled into this item's price)</div>
                {it.available_addons.map((a) => {
                  const sel = it.addons.some((x) => x.product_id === a.product_id);
                  return (
                    <div key={a.product_id} style={st.addon}>
                      <label style={{ display: "flex", gap: 8, alignItems: "center", flex: 1, minWidth: 180 }}>
                        <input type="checkbox" checked={sel} onChange={() => toggleAddon(i, a)} />
                        {a.image_url && <img src={a.image_url} alt="" style={st.thumb} />}
                        {a.name}
                      </label>
                      <input type="number" min="0" step="0.01" style={{ ...st.input, width: 110 }} value={a.price}
                        aria-label={`${a.name} price`} onChange={(e) => setAddonPrice(i, a.product_id, num(e.target.value))} />
                    </div>
                  );
                })}
              </div>
            )}
            <div style={{ textAlign: "right", marginTop: 8, color: "var(--dt-text)" }}>
              {it.addons.length > 0 ? "Price per set " : "Unit price "}<b>{rs(setPrice(it))}</b>
              {Number(it.qty) > 1 && <span style={st.muted}> × {it.qty} = {rs(setPrice(it) * Number(it.qty))}</span>}
            </div>
          </div>
        ))}

        {/* ── Actions ── */}
        <div style={{ ...card, display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
          <div style={{ flex: 1, color: "var(--dt-text)", fontWeight: 700 }}>
            {q.items.length} item{q.items.length === 1 ? "" : "s"}
          </div>
          {msg && <span style={st.muted}>{msg}</span>}
          <button style={st.btn} disabled={!!busy || !q.items.length} onClick={() => save(false)}>
            {q.id ? "Save" : "Save quotation"}
          </button>
          {q.id && <button style={st.btn} disabled={!!busy} onClick={() => save(true)}>Save as new</button>}
          <button style={{ ...st.btn, ...st.primary }} disabled={!!busy || !q.items.length} onClick={pdf}>
            {busy === "pdf" ? "Building PDF…" : "Download PDF"}
          </button>
        </div>
      </div>
    </div>
  );
}

const st = {
  card: {
    background: "var(--dt-surface)", border: "1px solid var(--dt-border)", borderRadius: 16,
    padding: "18px 20px", marginBottom: 16,
    boxShadow: "0 1px 2px rgba(16,24,40,0.04), 0 8px 24px -14px rgba(16,24,40,0.12)",
  },
  title: {
    fontSize: 14.5, fontWeight: 800, color: "var(--dt-text)", borderLeft: "3px solid var(--dt-accent)",
    paddingLeft: 10, marginBottom: 12,
  },
  grid: { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))", gap: 10, marginTop: 8 },
  label: { display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--dt-text4)" },
  input: {
    fontSize: 16, padding: "8px 10px", borderRadius: 8, border: "1px solid var(--dt-border)",
    background: "var(--dt-surface)", color: "var(--dt-text)", boxSizing: "border-box", width: "100%",
    fontFamily: "inherit",
  },
  summary: { cursor: "pointer", fontSize: 13, fontWeight: 600, color: "var(--dt-text)" },
  muted: { fontSize: 12, color: "var(--dt-text4)" },
  btn: {
    minHeight: 40, padding: "8px 16px", borderRadius: 10, border: "1px solid var(--dt-border)",
    background: "var(--dt-surface)", color: "var(--dt-text)", fontWeight: 600, cursor: "pointer",
  },
  smallBtn: {
    minHeight: 32, padding: "4px 10px", borderRadius: 8, border: "1px solid var(--dt-border)",
    background: "var(--dt-surface)", color: "var(--dt-text)", fontSize: 12, fontWeight: 600, cursor: "pointer",
  },
  primary: { background: "var(--dt-accent)", color: "#fff", borderColor: "var(--dt-accent)" },
  result: {
    display: "flex", gap: 10, alignItems: "center", width: "100%", padding: "8px 6px", marginTop: 6,
    border: "none", borderBottom: "1px solid var(--dt-border)", background: "transparent",
    color: "var(--dt-text)", cursor: "pointer", fontSize: 14,
  },
  thumb: { width: 40, height: 40, objectFit: "contain", borderRadius: 6, background: "#fff", flexShrink: 0 },
  tag: { marginLeft: 8, fontSize: 10, padding: "1px 6px", borderRadius: 6, background: "var(--dt-warnBg)", color: "var(--dt-warnFg)" },
  addon: { display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", padding: "6px 0", borderBottom: "1px solid var(--dt-border)", fontSize: 14, color: "var(--dt-text)" },
  savedRow: { display: "flex", alignItems: "center", borderRadius: 10, padding: "4px 6px", marginTop: 4 },
  savedActive: { background: "var(--dt-warnBg)" },
  linkBtn: { flex: 1, textAlign: "left", background: "transparent", border: "none", padding: 6, cursor: "pointer", color: "var(--dt-text)", fontSize: 14 },
  x: { border: "none", background: "transparent", fontSize: 20, lineHeight: 1, cursor: "pointer", color: "var(--dt-text4)", padding: "4px 8px" },
};
