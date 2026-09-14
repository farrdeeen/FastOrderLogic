// src/marketing/whatsapp/templateShape.js
//
// Pure helpers over a template definition — shared by the preview, the values
// form, the Marketing tab and the chat sidebar dialog. Kept out of the
// component files so React fast-refresh stays happy.

// Normalise both input shapes to one.
export function normalizeTemplate(input) {
  if (!input) return null;
  if (Array.isArray(input.components)) {
    const out = { category: String(input.category || "MARKETING").toUpperCase(), header: { format: "none" }, body: "", footer: "", buttons: [], otp: null };
    for (const c of input.components) {
      const type = String(c.type || "").toUpperCase();
      if (type === "HEADER") {
        const fmt = String(c.format || "TEXT").toLowerCase();
        out.header = fmt === "text" ? { format: "text", text: c.text || "" } : { format: fmt };
      } else if (type === "BODY") {
        out.body = c.text || "";
        if (out.category === "AUTHENTICATION") out.otp = { ...(out.otp || {}), security_recommendation: !!c.add_security_recommendation };
      } else if (type === "FOOTER") {
        out.footer = c.text || "";
        if (c.code_expiration_minutes) out.otp = { ...(out.otp || {}), expiry_minutes: c.code_expiration_minutes };
      } else if (type === "BUTTONS") {
        out.buttons = (c.buttons || []).map((b) => ({ type: String(b.type || "URL").toLowerCase(), text: b.text || "", url: b.url || "" }));
      }
    }
    if (out.category === "AUTHENTICATION") {
      out.otp = { expiry_minutes: 10, security_recommendation: true, ...(out.otp || {}) };
      out.buttons = out.buttons.length ? out.buttons : [{ type: "otp", text: "Copy code" }];
    }
    return out;
  }
  const category = String(input.category || "MARKETING").toUpperCase();
  const otp = category === "AUTHENTICATION"
    ? { expiry_minutes: 10, security_recommendation: true, button_text: "Copy code", ...(input.otp || {}) }
    : null;
  return {
    category,
    header: otp ? { format: "none" } : input.header || { format: "none" },
    body: input.body || "",
    footer: input.footer || "",
    buttons: otp
      ? [{ type: "otp", text: otp.button_text || "Copy code" }]
      : (input.buttons || []).map((b) => ({ ...b, type: String(b.type || "url").toLowerCase() })),
    otp,
  };
}


const VAR_RE = /\{\{(\d+)\}\}/g;

export function templateNeeds(template) {
  const out = { header: null, headerText: false, bodyVars: 0, urlButtons: [], otp: false };
  if (!template) return out;
  if (String(template.category || "").toUpperCase() === "AUTHENTICATION") {
    out.otp = true;
    return out;
  }
  for (const c of template.components || []) {
    const type = String(c.type || "").toUpperCase();
    if (type === "HEADER") {
      const fmt = String(c.format || "TEXT").toLowerCase();
      if (fmt === "image" || fmt === "video") out.header = fmt;
      else if (VAR_RE.test(c.text || "")) out.headerText = true;
      VAR_RE.lastIndex = 0;
    } else if (type === "BODY") {
      out.bodyVars = new Set([...(c.text || "").matchAll(VAR_RE)].map((m) => m[1])).size;
    } else if (type === "BUTTONS") {
      (c.buttons || []).forEach((b, idx) => {
        if (String(b.type || "").toUpperCase() === "URL" && /\{\{1\}\}/.test(b.url || "")) {
          out.urlButtons.push({ idx, text: b.text, base: b.url.replace("{{1}}", "") });
        }
      });
    }
  }
  return out;
}

// Everything filled in? (Placeholders like {name} count as filled — the row supplies them.)
export function valuesComplete(template, values) {
  const n = templateNeeds(template);
  const v = values || {};
  if (n.otp) return !!(v.code || "").trim();
  if (n.header && !(v.header_media_url || "").trim()) return false;
  if (n.headerText && !(v.header_text || "").trim()) return false;
  for (let i = 0; i < n.bodyVars; i += 1) if (!((v.body || [])[i] || "").trim()) return false;
  return n.urlButtons.every((b) => ((v.buttons || {})[String(b.idx)] || "").trim());
}

