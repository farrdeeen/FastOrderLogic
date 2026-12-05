// src/inbox/mail/mailUtils.js — non-component helpers shared by the mail UI.
import {
  AccessTime as SnoozeIcon, AllInbox as AllInboxIcon, Delete as DeleteIcon, Drafts as DraftsIcon,
  Inbox as InboxIcon, Label as LabelIcon, LabelImportant as ImportantIcon, Report as SpamIcon,
  ScheduleSend as ScheduleSendIcon, Send as SendIcon, Star as StarIcon,
} from "@mui/icons-material";

export const DRAG_TYPE = "application/x-fol-mail";

export const KIND_ICON = {
  inbox: InboxIcon, starred: StarIcon, snoozed: SnoozeIcon, important: ImportantIcon, sent: SendIcon,
  scheduled: ScheduleSendIcon, drafts: DraftsIcon, all: AllInboxIcon, spam: SpamIcon, trash: DeleteIcon,
  label: LabelIcon,
};

// What dropping onto a folder means (null = not a drop target, like Gmail).
export const dropFor = (f) => {
  switch (f.kind) {
    case "inbox": return { action: "restore" };
    case "spam": return { action: "spam" };
    case "trash": return { action: "trash" };
    case "all": return { action: "archive" };
    case "starred": return { action: "star" };
    case "important": return { action: "important" };
    case "label": return { action: "move", target: f.id };
    default: return null;
  }
};
export const REMOVES = new Set(["move", "restore", "spam", "notspam", "trash", "archive", "delete_forever"]);

export const CATEGORY_TABS = [
  { id: "primary", label: "Primary" },
  { id: "promotions", label: "Promotions" },
  { id: "social", label: "Social" },
  { id: "updates", label: "Updates" },
  { id: "forums", label: "Forums" },
];

export const addrText = (a) => (a ? (a.name ? `${a.name} <${a.email}>` : a.email) : "");
export const escapeHtml = (s) =>
  String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

export const labelColor = (f, t) => f?.color || t.sub;

const at = (d, h, m = 0) => { const x = new Date(d); x.setHours(h, m, 0, 0); return x; };
const addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
const nextDow = (dow) => { const now = new Date(); const diff = (dow - now.getDay() + 7) % 7 || 7; return addDays(now, diff); };
const fmt = (d) => d.toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });

export function snoozePresets() {
  const now = new Date();
  const out = [];
  const laterToday = at(now, 18);
  if (laterToday - now > 3600e3) out.push({ label: "Later today", when: laterToday });
  out.push({ label: "Tomorrow", when: at(addDays(now, 1), 8) });
  if (now.getDay() !== 6 && now.getDay() !== 0) out.push({ label: "This weekend", when: at(nextDow(6), 8) });
  out.push({ label: "Next week", when: at(nextDow(1), 8) });
  return out.map((p) => ({ ...p, hint: fmt(p.when) }));
}

export function schedulePresets() {
  const now = new Date();
  return [
    { label: "Tomorrow morning", when: at(addDays(now, 1), 8) },
    { label: "Tomorrow afternoon", when: at(addDays(now, 1), 13) },
    { label: "Monday morning", when: at(nextDow(1), 8) },
  ].map((p) => ({ ...p, hint: fmt(p.when) }));
}

export const secondsUntil = (date) => Math.round((date.getTime() - Date.now()) / 1000);

export const toLocalInput = (d) => {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
};

export function buildDoc(html, showImages, extraCss = "") {
  const remote = showImages ? " https: http:" : "";
  const clean = String(html || "").replace(/<meta[^>]+http-equiv[^>]*>/gi, "").replace(/<base[^>]*>/gi, "");
  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:${remote}; style-src 'unsafe-inline'${remote}; font-src data:${remote}; media-src data:"><base target="_blank"><style>html,body{margin:0;background:#fff;color:#202124;font:14px/1.55 Arial,Helvetica,sans-serif;overflow-wrap:anywhere}body{padding:12px 14px}img{max-width:100%;height:auto}table{max-width:100%!important}pre{white-space:pre-wrap}blockquote{margin:0 0 0 .8ex;border-left:1px solid #ccc;padding-left:1ex}${extraCss}</style></head><body>${clean}</body></html>`;
}

export const hasRemoteImages = (html) => /<img[^>]+src\s*=\s*["']?\s*(https?:)?\/\/|url\(\s*["']?\s*https?:/i.test(html || "");

// Print one message through a throwaway sandboxed frame (modals allowed, still no scripts).
export function printMessage(m) {
  const header = `<div style="font:13px Arial;color:#555;border-bottom:1px solid #ddd;padding-bottom:8px;margin-bottom:12px">
    <div style="font-size:18px;color:#000;margin-bottom:6px">${escapeHtml(m.subject)}</div>
    <b>From:</b> ${escapeHtml(addrText(m.from))}<br><b>To:</b> ${escapeHtml((m.to || []).map(addrText).join(", "))}<br>
    <b>Date:</b> ${escapeHtml(new Date(m.date).toLocaleString())}</div>`;
  const body = m.html || `<pre>${escapeHtml(m.text)}</pre>`;
  const f = document.createElement("iframe");
  f.setAttribute("sandbox", "allow-same-origin allow-modals");
  f.style.cssText = "position:fixed;right:0;bottom:0;width:0;height:0;border:0";
  f.srcdoc = buildDoc(header + body, true);
  f.onload = () => { try { f.contentWindow.print(); } finally { setTimeout(() => f.remove(), 1000); } };
  document.body.appendChild(f);
}
