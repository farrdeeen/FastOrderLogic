// src/inbox/mail/MailPane.jsx — the Gmail-like client for the sales@ mailbox.
// Orchestrates sidebar · search · list · reader · composers · settings.
//
// Gmail itself stores the mail (IMAP). What IMAP can't do — snooze, scheduled
// and undo send, filters, blocked senders, mute, vacation responder, label
// colours, contacts — is kept in MySQL by the backend (services/mail_store.py).
//
// Layout follows the PANE's width (the split divider can squeeze it):
//   wide    sidebar | list (reader replaces it, or sits right of it if enabled)
//   compact sidebar becomes an overlay, two-line rows, swipe to archive
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert, Avatar, Badge, Box, Button, Checkbox, Collapse, Dialog, DialogActions, DialogContent, DialogTitle, Divider,
  FormControlLabel, IconButton, InputBase, LinearProgress, ListItemIcon, Menu, MenuItem, Paper, Popover, Select,
  Snackbar, TextField, Tooltip, Typography,
} from "@mui/material";
import {
  Add as AddIcon, Close as CloseIcon, Edit as EditIcon, ExpandLess, ExpandMore, Keyboard as KeyboardIcon,
  Label as LabelIcon, MailOutline as MailIcon, Menu as MenuIcon, MoreVert as MoreIcon, Search as SearchIcon,
  Settings as SettingsIcon, Tune as TuneIcon, DriveFileMove as MoveIcon, ScheduleSend as ScheduleSendIcon,
} from "@mui/icons-material";
import {
  errText, mailAction, mailBlock, mailCancelSend, mailCreateLabel, mailDeleteLabel, mailFolders, mailMessage,
  mailMessages, mailMute, mailOutbox, mailReschedule, mailSaveSettings, mailScheduled, mailSettings, mailSnooze,
  mailStatus, mailUndo, mailUnsnooze, mailUpdateLabel,
} from "../inboxApi";
import { useElementWidth, usePolling } from "../inboxUtils";
import { WhenMenu } from "./mailCommon";
import {
  DRAG_TYPE, KIND_ICON, REMOVES, addrText, dropFor, escapeHtml, schedulePresets, secondsUntil, snoozePresets,
} from "./mailUtils";
import MailList from "./MailList";
import MailReader from "./MailReader";
import Composer from "./Composer";
import MailSettings, { FilterDialog } from "./MailSettings";

const SCHEDULED = "__scheduled";
const PRIMARY_KINDS = ["inbox", "starred", "snoozed", "important", "sent", "scheduled", "drafts"];
const longDateFmt = (d) => d.toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

// ── setup card (no app password on the server yet) ──────────────────────────
function MailSetup({ t, message }) {
  return (
    <Box sx={{ p: { xs: 2, sm: 3 }, overflow: "auto", height: "100%" }}>
      <Box sx={{ maxWidth: 560, mx: "auto", p: { xs: 2, sm: 3 }, borderRadius: 3, border: `1px solid ${t.border}`, bgcolor: t.card }}>
        <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, mb: 1.5 }}>
          <Avatar sx={{ bgcolor: t.accentSoft, color: t.accent }}><MailIcon /></Avatar>
          <Box>
            <Typography sx={{ fontWeight: 700, color: t.text }}>Connect sales@mtm-store.com</Typography>
            <Typography variant="body2" sx={{ color: t.sub }}>Google Workspace mail over IMAP with an app password</Typography>
          </Box>
        </Box>
        {message && <Alert severity="warning" sx={{ mb: 2 }}>{message}</Alert>}
        <Box component="ol" sx={{ pl: 2.5, m: 0, color: t.text, typography: "body2", "& li": { mb: 1.2, lineHeight: 1.55 } }}>
          <li>Sign in to Google as <b>sales@mtm-store.com</b> and turn on <b>2-Step Verification</b> (myaccount.google.com → Security).</li>
          <li>Open <b>myaccount.google.com/apppasswords</b>, create one named “FOL Inbox” and copy the 16-character password.
            If app passwords are unavailable, a Workspace admin must allow 2-Step Verification for the account.</li>
          <li>On the server, add to <code>backend/.env</code>:
            <Box component="pre" sx={{ mt: 1, p: 1.2, borderRadius: 1.5, bgcolor: t.cardAlt, border: `1px solid ${t.border}`, fontSize: 12.5, overflowX: "auto", color: t.text }}>
{`MAIL_INBOX_USER=sales@mtm-store.com
MAIL_INBOX_APP_PASSWORD=xxxx xxxx xxxx xxxx
MAIL_INBOX_FROM_NAME=mTm Store Sales`}
            </Box>
          </li>
          <li>Restart the backend service. This pane connects on its own after that.</li>
        </Box>
      </Box>
    </Box>
  );
}

// ── advanced search (Gmail's "Show search options") ──────────────────────────
const WITHIN = [["", "Any time"], ["1d", "1 day"], ["3d", "3 days"], ["7d", "1 week"], ["14d", "2 weeks"], ["1m", "1 month"], ["2m", "2 months"], ["6m", "6 months"], ["1y", "1 year"]];
function buildAdvanced(a) {
  const p = [];
  const term = (v) => (/\s/.test(v) ? `(${v})` : v);
  if (a.from) p.push(`from:${term(a.from)}`);
  if (a.to) p.push(`to:${term(a.to)}`);
  if (a.subject) p.push(`subject:${term(a.subject)}`);
  if (a.words) p.push(a.words);
  if (a.without) p.push(`-${term(a.without)}`);
  if (a.size) p.push(`${a.sizeOp === "smaller" ? "smaller" : "larger"}:${a.size}M`);
  if (a.within) p.push(`newer_than:${a.within}`);
  if (a.attachment) p.push("has:attachment");
  return p.join(" ");
}

function AdvancedSearch({ anchorEl, onClose, onSearch, folders, t }) {
  const [a, setA] = useState({ sizeOp: "larger", where: "__all" });
  const set = (k) => (e) => setA((p) => ({ ...p, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));
  return (
    <Popover open={Boolean(anchorEl)} anchorEl={anchorEl} onClose={onClose} anchorOrigin={{ vertical: "bottom", horizontal: "left" }}
      slotProps={{ paper: { sx: { width: "min(560px, 96vw)", p: 2, bgcolor: t.card } } }}>
      {[["from", "From"], ["to", "To"], ["subject", "Subject"], ["words", "Has the words"], ["without", "Doesn't have"]].map(([k, l]) => (
        <TextField key={k} label={l} variant="standard" fullWidth size="small" value={a[k] || ""} onChange={set(k)} sx={{ mb: 1 }} />
      ))}
      <Box sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap", mt: 1 }}>
        <Typography sx={{ fontSize: 14 }}>Size</Typography>
        <Select size="small" variant="standard" value={a.sizeOp} onChange={set("sizeOp")}><MenuItem value="larger">greater than</MenuItem><MenuItem value="smaller">less than</MenuItem></Select>
        <TextField size="small" variant="standard" type="number" value={a.size || ""} onChange={set("size")} sx={{ width: 70 }} />
        <Typography sx={{ fontSize: 14 }}>MB</Typography>
      </Box>
      <Box sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap", mt: 1.5 }}>
        <Typography sx={{ fontSize: 14 }}>Date within</Typography>
        <Select size="small" variant="standard" value={a.within || ""} displayEmpty onChange={set("within")}>{WITHIN.map(([v, l]) => <MenuItem key={v} value={v}>{l}</MenuItem>)}</Select>
        <Typography sx={{ fontSize: 14, ml: 2 }}>Search</Typography>
        <Select size="small" variant="standard" value={a.where} onChange={set("where")}>
          <MenuItem value="__all">All Mail</MenuItem>
          {folders.filter((f) => f.kind !== "all").map((f) => <MenuItem key={f.id} value={f.id}>{f.name}</MenuItem>)}
        </Select>
      </Box>
      <FormControlLabel sx={{ mt: 1 }} control={<Checkbox size="small" checked={Boolean(a.attachment)} onChange={set("attachment")} />} label="Has attachment" />
      <Box sx={{ display: "flex", justifyContent: "flex-end", gap: 1, mt: 1 }}>
        <Button onClick={() => onSearch(buildAdvanced(a), a.where, { filter: true, a })}>Create filter</Button>
        <Button variant="contained" onClick={() => onSearch(buildAdvanced(a), a.where)}>Search</Button>
      </Box>
    </Popover>
  );
}

// ── keyboard shortcuts help ──────────────────────────────────────────────────
const SHORTCUTS = [
  ["c", "Compose"], ["/", "Search"], ["j / k", "Older / newer conversation"], ["o or Enter", "Open"], ["u", "Back to list"],
  ["e", "Archive"], ["#", "Delete"], ["!", "Report spam"], ["s", "Star / unstar"], ["x", "Select conversation"],
  ["Shift + i", "Mark as read"], ["Shift + u", "Mark as unread"], ["+ / -", "Mark important / not important"],
  ["b", "Snooze"], ["v", "Move to"], ["l", "Label as"], ["m", "Mute"], ["r", "Reply"], ["a", "Reply all"], ["f", "Forward"],
  ["z", "Undo last action"], ["g then i", "Go to Inbox"], ["g then s", "Go to Starred"], ["g then t", "Go to Sent"],
  ["g then d", "Go to Drafts"], ["g then a", "Go to All Mail"], ["Ctrl + Enter", "Send (in compose)"], ["?", "This list"],
];

// ── scheduled view ───────────────────────────────────────────────────────────
function ScheduledList({ t, items, loading, onCancel, onReschedule }) {
  const [menu, setMenu] = useState(null);
  return (
    <Box sx={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
      {loading && <LinearProgress sx={{ height: 2 }} />}
      {!loading && !items.length && <Typography sx={{ textAlign: "center", py: 8, color: t.sub, fontSize: 14 }}>No scheduled messages.</Typography>}
      {items.map((r) => (
        <Box key={r.id} sx={{ display: "flex", alignItems: "center", gap: 1, px: 2, py: 1.25, borderBottom: `1px solid ${t.border}` }}>
          <ScheduleSendIcon sx={{ color: r.status === "failed" ? t.danger : t.accent }} />
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography noWrap sx={{ fontSize: 14, color: t.text, fontWeight: 600 }}>To: {r.to_summary}</Typography>
            <Typography noWrap sx={{ fontSize: 13.5, color: t.sub }}>{r.subject || "(no subject)"}</Typography>
            {r.status === "failed" && <Typography sx={{ fontSize: 12.5, color: t.danger }}>Failed: {r.error}</Typography>}
          </Box>
          <Typography sx={{ fontSize: 12.5, color: t.sub, flexShrink: 0 }}>{longDateFmt(new Date(Date.now() + r.seconds_left * 1000))}</Typography>
          <IconButton onClick={(e) => setMenu({ el: e.currentTarget, r })} aria-label="Scheduled message options"><MoreIcon /></IconButton>
        </Box>
      ))}
      <Menu anchorEl={menu?.el} open={Boolean(menu) && !menu?.when} onClose={() => setMenu(null)}>
        <MenuItem onClick={() => { const r = menu.r; setMenu(null); onCancel(r); }}>Cancel send (back to Drafts)</MenuItem>
        <MenuItem onClick={() => setMenu((m) => ({ ...m, when: true }))}>Reschedule…</MenuItem>
      </Menu>
      <WhenMenu anchorEl={menu?.el} open={Boolean(menu?.when)} onClose={() => setMenu(null)} title="Reschedule send"
        presets={schedulePresets()} icon={ScheduleSendIcon} onPick={(d) => onReschedule(menu.r, d)} />
    </Box>
  );
}

// ── main ─────────────────────────────────────────────────────────────────────
export default function MailPane({ t, onUnread, isMobile }) {
  const [paneRef, width] = useElementWidth();
  const rootRef = useRef(null);
  const setRoot = useCallback((el) => { rootRef.current = el; paneRef(el); }, [paneRef]);
  const compact = isMobile || (width > 0 && width < 760);
  const narrow = width > 0 && width < 600;

  const [status, setStatus] = useState(null);
  const [setupMsg, setSetupMsg] = useState("");
  const [settings, setSettings] = useState(null);
  const [folders, setFolders] = useState([]);
  const [quota, setQuota] = useState(null);
  const [scheduledCount, setScheduledCount] = useState(0);
  const [view, setView] = useState({ folder: "INBOX", category: "primary", q: "", prev: null });
  const [page, setPage] = useState(0);
  const [search, setSearch] = useState("");
  const [list, setList] = useState({ total: 0, approx: false, items: [] });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(() => new Set());
  const [selectAll, setSelectAll] = useState(false);
  const [cursor, setCursor] = useState(-1);
  const [open, setOpen] = useState(null);           // {row, folder}
  const [reader, setReader] = useState({ data: null, loading: false, error: "" });
  const [inline, setInline] = useState(null);
  const [composers, setComposers] = useState([]);
  const [toast, setToast] = useState(null);         // {msg, actions:[{label, fn}], key}
  const [navOpen, setNavOpen] = useState(false);
  const [sideCollapsed, setSideCollapsed] = useState(false);
  const [showMore, setShowMore] = useState(false);
  const [dropOn, setDropOn] = useState(null);
  const [menu, setMenu] = useState(null);           // {anchor, kind: move|label, rows}
  const [snooze, setSnooze] = useState(null);       // {anchor, rows}
  const [labelMenu, setLabelMenu] = useState(null); // {anchor, f}
  const [settingsOpen, setSettingsOpen] = useState(null); // tab index
  const [filterDlg, setFilterDlg] = useState(null);
  const [advEl, setAdvEl] = useState(null);
  const [helpOpen, setHelpOpen] = useState(false);
  const [scheduled, setScheduled] = useState({ items: [], loading: false });
  const lastUndo = useRef(null);
  const listReq = useRef(0);
  const prevUnread = useRef(null);
  const searchRef = useRef(null);
  const gPending = useRef(0);

  const notify = useCallback((msg, actions = []) => setToast({ msg, actions, key: Date.now() }), []);

  // ── derived ──
  const allFolders = useMemo(() => {
    const f = [...folders];
    const at = f.findIndex((x) => x.kind === "drafts");
    f.splice(at < 0 ? f.length : at, 0, { id: SCHEDULED, name: "Scheduled", kind: "scheduled", total: scheduledCount, unread: 0 });
    return f;
  }, [folders, scheduledCount]);
  const byId = (id) => allFolders.find((f) => f.id === id);
  const current = byId(view.folder) || { id: view.folder, name: view.folder === "INBOX" ? "Inbox" : view.folder, kind: view.folder === "INBOX" ? "inbox" : "label" };
  const allMailId = folders.find((f) => f.kind === "all")?.id;
  const labels = folders.filter((f) => f.kind === "label");
  const labelColor = useCallback((name) => folders.find((f) => f.kind === "label" && f.name === name)?.color, [folders]);
  const labelIdByName = useCallback((name) => folders.find((f) => f.name === name)?.id || name, [folders]);
  const showTabs = Boolean(settings?.inbox_tabs) && current.kind === "inbox" && !view.q;
  const pageSize = settings?.page_size || 50;
  const splitReader = settings?.reading_pane === "right" && !compact && width >= 1000;
  const account = status?.account || "";
  // One-line Gmail rows need ~680px of list; below that use the two-line layout.
  const listWidth = width - (compact ? 0 : sideCollapsed ? 72 : 248);
  const listCompact = compact || splitReader || (width > 0 && listWidth < 680);

  // ── loading ──
  const loadFolders = useCallback(async () => {
    try {
      const r = await mailFolders();
      setFolders(r.folders);
      setQuota(r.quota);
      setScheduledCount(r.scheduled);
      const inbox = r.folders.find((x) => x.kind === "inbox")?.unread || 0;
      onUnread?.(inbox);
      if (prevUnread.current != null && inbox > prevUnread.current && document.hidden
        && typeof Notification !== "undefined" && Notification.permission === "granted") {
        new Notification("New mail — sales@", { body: `${inbox - prevUnread.current} new message(s) in Inbox`, tag: "fol-mail" });
      }
      prevUnread.current = inbox;
    } catch (e) {
      if (e?.response?.status === 503) { setStatus((s) => ({ ...(s || {}), configured: false })); setSetupMsg(errText(e)); }
    }
  }, [onUnread]);

  const loadList = useCallback(async (opts = {}) => {
    if (view.folder === SCHEDULED || !settings) return;
    const id = ++listReq.current;
    if (!opts.quiet) setLoading(true);
    try {
      const r = await mailMessages({
        folder: view.folder, page, q: view.q, category: showTabs ? view.category : "",
        threaded: settings.conversation_view, page_size: pageSize,
      });
      if (id !== listReq.current) return;
      setList(r);
      setError("");
    } catch (e) {
      if (id !== listReq.current) return;
      if (e?.response?.status === 503) { setStatus((s) => ({ ...(s || {}), configured: false })); setSetupMsg(errText(e)); }
      else setError(errText(e, "Could not load mail"));
    } finally {
      if (id === listReq.current) setLoading(false);
    }
  }, [view.folder, view.q, view.category, page, showTabs, settings, pageSize]);

  const loadScheduled = useCallback(async () => {
    setScheduled((s) => ({ ...s, loading: true }));
    try { setScheduled({ items: await mailScheduled(), loading: false }); } catch { setScheduled((s) => ({ ...s, loading: false })); }
  }, []);

  useEffect(() => {
    mailStatus().then(setStatus).catch((e) => setError(errText(e)));
    mailSettings().then(setSettings).catch(() => setSettings(null));
  }, []);
  const ready = Boolean(status?.configured && settings);
  useEffect(() => { if (ready) loadList(); }, [ready, loadList]);
  useEffect(() => { if (ready && view.folder === SCHEDULED) loadScheduled(); }, [ready, view.folder, loadScheduled]);
  useEffect(() => { setSelected(new Set()); setSelectAll(false); setCursor(-1); }, [view, page]);
  usePolling(() => {
    if (!ready) return;
    loadFolders();
    if (page === 0 && !open && selected.size === 0) loadList({ quiet: true });
  }, 30000, [ready, page, open, selected.size, loadList]);

  // ── navigation ──
  const go = (id, extra = {}) => {
    setView({ folder: id, category: "primary", q: "", prev: null, ...extra });
    setSearch("");
    setPage(0);
    setOpen(null);
    setInline(null);
    setNavOpen(false);
  };
  const runSearch = (q, where) => {
    const target = where && where !== "__all" ? where
      : ["spam", "trash"].includes(current.kind) ? view.folder : (allMailId || view.folder);
    setView((v) => ({ folder: target, category: "primary", q, prev: v.prev || v.folder }));
    setSearch(q);
    setPage(0);
    setOpen(null);
    setAdvEl(null);
  };
  const clearSearch = () => { const back = view.prev || "INBOX"; go(back); };

  // ── actions ──
  const rowsUids = (rows) => rows.flatMap((r) => r.uids || [r.uid]);
  const act = useCallback(async (target, action, tg = "") => {
    const rows = target.rows || [];
    const folderId = target.folder || view.folder;
    if (action === "mute") {
      for (const r of rows) await mailMute({ folder: folderId, uids: r.uids, thread_id: r.thread_id, subject: r.subject, mute: true });
      setList((l) => ({ ...l, items: l.items.filter((m) => !rows.includes(m)) }));
      notify(`Conversation${rows.length > 1 ? "s" : ""} muted`);
      return;
    }
    const keys = new Set(rows.map((r) => r.key));
    const removes = REMOVES.has(action) || (action === "unstar" && current.kind === "starred")
      || (action === "unimportant" && current.kind === "important") || (action === "unlabel" && tg === folderId);
    if (!target.all) {
      if (removes) setList((l) => ({ ...l, total: Math.max(0, l.total - rows.length), items: l.items.filter((m) => !keys.has(m.key)) }));
      else {
        const patch = { star: { starred: true }, unstar: { starred: false }, read: { unread: false }, unread: { unread: true },
          important: { important: true }, unimportant: { important: false } }[action];
        if (patch) setList((l) => ({ ...l, items: l.items.map((m) => (keys.has(m.key) ? { ...m, ...patch } : m)) }));
      }
    }
    setSelected(new Set());
    setSelectAll(false);
    try {
      const res = await mailAction(folderId, target.all ? [] : rowsUids(rows), action, tg,
        target.all ? { q: view.q, category: showTabs ? view.category : "" } : null);
      const n = target.all ? res.count : rows.length;
      const what = n === 1 ? "Conversation" : `${n} conversations`;
      const name = byId(tg)?.name || tg;
      const msg = {
        archive: `${what} archived.`, trash: `${what} moved to Trash.`, spam: `${what} marked as spam.`,
        notspam: `${what} moved to Inbox.`, restore: `${what} moved to Inbox.`, move: `${what} moved to "${name}".`,
        delete_forever: `${what} deleted forever.`, label: `${what} added to "${name}".`, unlabel: `${what} removed from "${name}".`,
        read: `${what} marked as read.`, unread: `${what} marked as unread.`, important: `${what} marked as important.`,
        unimportant: `${what} marked as not important.`, star: "", unstar: "",
      }[action];
      if (res.undo?.length) {
        const undo = async () => {
          try { await mailUndo(res.undo); notify("Action undone."); } catch (e) { notify(errText(e, "Couldn't undo")); }
          loadList({ quiet: true }); loadFolders();
        };
        lastUndo.current = undo;
        if (msg) notify(msg, [{ label: "Undo", fn: undo }]);
      } else if (msg) notify(msg);
    } catch (e) {
      notify(errText(e, "That didn't work"));
    }
    loadList({ quiet: true });
    loadFolders();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view, current.kind, showTabs, loadList, loadFolders, notify, allFolders]);

  const doSnooze = async (rows, date, folderId = view.folder) => {
    const seconds = secondsUntil(date);
    const keys = new Set(rows.map((r) => r.key));
    setList((l) => ({ ...l, items: l.items.filter((m) => !keys.has(m.key)) }));
    try {
      const r = await mailSnooze(folderId, rowsUids(rows), seconds);
      const undo = async () => { await mailUnsnooze(r.msgids); notify("Snooze cancelled."); loadList({ quiet: true }); loadFolders(); };
      lastUndo.current = undo;
      notify(`Snoozed until ${longDateFmt(date)}`, [{ label: "Undo", fn: undo }]);
    } catch (e) { notify(errText(e, "Couldn't snooze")); }
    setSelected(new Set());
    loadFolders();
    loadList({ quiet: true });
  };

  // ── open conversation / draft ──
  const openRow = useCallback(async (row, folderId = view.folder) => {
    if (current.kind === "drafts") {
      try {
        const d = await mailMessage(folderId, row.uid);
        const m = d.message;
        openCompose({
          to: (m.to || []).map(addrText).join(", "), cc: (m.cc || []).map(addrText).join(", "), bcc: (m.bcc || []).map(addrText).join(", "),
          subject: m.subject === "(no subject)" ? "" : m.subject, body_html: m.html || escapeHtml(m.text).replace(/\n/g, "<br>"),
          in_reply_to: m.in_reply_to, references: m.references,
          draft_uid: row.uid, draft_folder: folderId, src_folder: folderId, src_uid: row.uid, src_attachments: m.attachments || [],
        });
      } catch (e) { notify(errText(e, "Couldn't open the draft")); }
      return;
    }
    setOpen({ row, folder: folderId });
    setInline(null);
    setReader({ data: null, loading: true, error: "" });
    setList((l) => ({ ...l, items: l.items.map((m) => (m.key === row.key ? { ...m, unread: false } : m)) }));
    try {
      const d = await mailMessage(folderId, row.uid);
      setReader({ data: d, loading: false, error: "" });
      loadFolders();
    } catch (e) {
      setReader({ data: null, loading: false, error: errText(e, "Couldn't open the conversation") });
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view.folder, current.kind, loadFolders, notify]);

  const openIdx = open ? list.items.findIndex((r) => r.key === open.row.key) : -1;
  const nav = open && openIdx >= 0 ? {
    pos: page * pageSize + openIdx + 1, total: list.total,
    prev: openIdx > 0 ? () => openRow(list.items[openIdx - 1]) : null,
    next: openIdx < list.items.length - 1 ? () => openRow(list.items[openIdx + 1]) : null,
  } : null;

  // ── compose ──
  const sigBlock = (forReply) => {
    const sig = settings?.signature_html;
    if (!sig || (forReply && !settings.signature_on_replies)) return "";
    return `<br><div class="gmail_signature">-- <br>${sig}</div>`;
  };
  const openCompose = useCallback((spec = {}) => {
    setComposers((cs) => {
      if (cs.length >= 3) { notify("Close a draft first — up to 3 compose windows at once."); return cs; }
      return [...cs, { key: `c-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`, ...spec }];
    });
  }, [notify]);
  const newMessage = () => { openCompose({ body_html: `<br>${sigBlock(false)}` }); setNavOpen(false); };

  const makeReply = (m, mode) => {
    const subj = (m.subject || "").replace(/^((re|fwd?|fw):\s*)+/i, "");
    const quoted = m.html || `<div style="white-space:pre-wrap">${escapeHtml(m.text)}</div>`;
    if (mode === "forward") {
      const head = `<br><br>---------- Forwarded message ---------<br>From: ${escapeHtml(addrText(m.from))}<br>Date: ${escapeHtml(new Date(m.date).toLocaleString())}<br>Subject: ${escapeHtml(m.subject)}<br>To: ${escapeHtml((m.to || []).map(addrText).join(", "))}<br>`;
      return { to: "", subject: `Fwd: ${subj}`, body_html: `<br>${sigBlock(true)}${head}`, quoted_html: quoted,
        src_folder: m.folder, src_uid: m.uid, src_attachments: m.attachments || [] };
    }
    const me = account.toLowerCase();
    const primary = (m.reply_to?.length ? m.reply_to : [m.from]).filter((a) => a?.email && a.email.toLowerCase() !== me);
    const to = primary.length ? primary : (m.to || []);
    const cc = mode === "replyAll"
      ? [...(m.to || []), ...(m.cc || [])].filter((a) => a.email && a.email.toLowerCase() !== me && !to.some((x) => x.email === a.email))
      : [];
    return {
      to: to.map(addrText).join(", "), cc: cc.map(addrText).join(", "), subject: `Re: ${subj}`,
      body_html: `<br>${sigBlock(true)}`, in_reply_to: m.message_id, references: m.references,
      quoted_html: `On ${escapeHtml(new Date(m.date).toLocaleString())}, ${escapeHtml(addrText(m.from))} wrote:<br>${quoted}`,
    };
  };

  const onSent = useCallback((r, payload, scheduleAt) => {
    const undo = async () => {
      try {
        const res = await mailCancelSend(r.id);
        openCompose({ ...payload, ...res.compose, quoted_html: "", schedule_in: undefined, files: [], draft_uid: res.draft.uid, draft_folder: res.draft.folder,
          src_folder: res.draft.folder, src_uid: res.draft.uid, src_attachments: res.draft.attachments || [] });
        notify(scheduleAt ? "Scheduled send cancelled." : "Sending undone.");
      } catch (e) { notify(errText(e, "Too late to undo")); }
      loadFolders();
    };
    lastUndo.current = undo;
    if (scheduleAt) {
      notify(`Send scheduled for ${longDateFmt(scheduleAt)}`, [{ label: "Undo", fn: undo }]);
      loadFolders();
      return;
    }
    notify("Sending…", [{ label: "Undo", fn: undo }]);
    setTimeout(async () => {
      try {
        const st = await mailOutbox(r.id);
        if (st.status === "sent") notify("Message sent.");
        else if (st.status === "failed") notify(`Couldn't send: ${st.error || "unknown error"}`);
        else if (st.status === "cancelled") return;
        else setTimeout(async () => { const s2 = await mailOutbox(r.id).catch(() => null); if (s2) notify(s2.status === "sent" ? "Message sent." : s2.status === "failed" ? `Couldn't send: ${s2.error}` : "Still sending…"); }, 8000);
      } catch { /* ignore */ }
      loadList({ quiet: true });
    }, (r.seconds + 7) * 1000);
  }, [notify, openCompose, loadFolders, loadList]);

  // ── drag & drop ──
  const onDragStart = (e, row) => {
    const rows = selected.has(row.key) ? list.items.filter((r) => selected.has(r.key)) : [row];
    e.dataTransfer.setData(DRAG_TYPE, JSON.stringify({ folder: view.folder, keys: rows.map((r) => r.key) }));
    e.dataTransfer.effectAllowed = "move";
    const ghost = document.createElement("div");
    ghost.textContent = rows.length > 1 ? `Move ${rows.length} conversations` : `Move "${(row.subject || "").slice(0, 40)}"`;
    Object.assign(ghost.style, { position: "absolute", top: "-1000px", padding: "6px 12px", borderRadius: "8px", font: "600 13px system-ui", background: t.accent, color: "#fff" });
    document.body.appendChild(ghost);
    e.dataTransfer.setDragImage(ghost, 10, 10);
    setTimeout(() => ghost.remove(), 0);
  };
  const onDrop = (e, f) => {
    e.preventDefault();
    setDropOn(null);
    const raw = e.dataTransfer.getData(DRAG_TYPE);
    const d = dropFor(f);
    if (!raw || !d || f.id === view.folder) return;
    const { keys, folder } = JSON.parse(raw);
    const rows = list.items.filter((r) => keys.includes(r.key));
    if (rows.length) act({ rows, folder }, d.action, d.target || "");
  };

  // ── keyboard shortcuts ──
  useEffect(() => {
    if (!settings?.shortcuts) return undefined;
    const onKey = (e) => {
      const el = e.target;
      if (el.closest?.("input, textarea, select, [contenteditable=true], [role=dialog]") || e.ctrlKey || e.metaKey || e.altKey) return;
      if (!rootRef.current || rootRef.current.offsetParent === null) return; // pane hidden (mobile tab)
      const k = e.key;
      const rows = list.items;
      const cur = open ? open.row : rows[cursor];
      const target = selected.size ? { rows: rows.filter((r) => selected.has(r.key)) } : cur ? { rows: [cur] } : null;
      if (Date.now() - gPending.current < 1200) {
        gPending.current = 0;
        const dest = { i: "inbox", s: "starred", t: "sent", d: "drafts", a: "all" }[k];
        const f = dest && folders.find((x) => x.kind === dest);
        if (f) { e.preventDefault(); go(f.id); }
        return;
      }
      const handled = () => e.preventDefault();
      switch (k) {
        case "c": handled(); newMessage(); break;
        case "/": handled(); searchRef.current?.focus(); break;
        case "?": handled(); setHelpOpen(true); break;
        case "g": gPending.current = Date.now(); break;
        case "j": handled(); if (open) nav?.next?.(); else setCursor((c) => Math.min(rows.length - 1, c + 1)); break;
        case "k": handled(); if (open) nav?.prev?.(); else setCursor((c) => Math.max(0, c - 1)); break;
        case "o": case "Enter": if (!open && rows[cursor]) { handled(); openRow(rows[cursor]); } break;
        case "u": if (open) { handled(); setOpen(null); loadList({ quiet: true }); } break;
        case "x": if (!open && rows[cursor]) { handled(); setSelected((s) => { const n = new Set(s); const key = rows[cursor].key; n.has(key) ? n.delete(key) : n.add(key); return n; }); } break;
        case "e": if (target) { handled(); act(target, current.kind === "trash" || current.kind === "spam" ? "restore" : "archive"); if (open) setOpen(null); } break;
        case "#": if (target) { handled(); act(target, ["trash", "spam"].includes(current.kind) ? "delete_forever" : "trash"); if (open) setOpen(null); } break;
        case "!": if (target) { handled(); act(target, "spam"); if (open) setOpen(null); } break;
        case "s": if (target) { handled(); act(target, target.rows.every((r) => r.starred) ? "unstar" : "star"); } break;
        case "+": case "=": if (target) { handled(); act(target, "important"); } break;
        case "-": if (target) { handled(); act(target, "unimportant"); } break;
        case "I": if (target) { handled(); act(target, "read"); } break;
        case "U": if (target) { handled(); act(target, "unread"); if (open) setOpen(null); } break;
        case "m": if (target) { handled(); act(target, "mute"); if (open) setOpen(null); } break;
        case "b": if (target) { handled(); setSnooze({ anchor: searchRef.current, rows: target.rows }); } break;
        case "v": if (target) { handled(); setMenu({ anchor: searchRef.current, kind: "move", rows: target.rows }); } break;
        case "l": if (target) { handled(); setMenu({ anchor: searchRef.current, kind: "label", rows: target.rows }); } break;
        case "z": if (lastUndo.current) { handled(); const u = lastUndo.current; lastUndo.current = null; u(); } break;
        case "r": case "a": case "f": {
          const th = reader.data?.thread;
          if (open && th?.length) { handled(); setInline({ ...makeReply(th[th.length - 1], k === "r" ? "reply" : k === "a" ? "replyAll" : "forward"), key: `kb-${Date.now()}` }); }
          break;
        }
        case "Escape": if (open) { setOpen(null); } break;
        default: break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // ── render ──
  if (status && !status.configured) return <Box ref={setRoot} sx={{ height: "100%" }}><MailSetup t={t} message={setupMsg} /></Box>;

  const labelTree = labels.filter((f) => !f.hidden).sort((a, b) => a.name.localeCompare(b.name));
  const visibleFolders = allFolders.filter((f) => f.kind !== "label" && !f.hidden);
  const primary = visibleFolders.filter((f) => PRIMARY_KINDS.includes(f.kind));
  const more = [...visibleFolders.filter((f) => !PRIMARY_KINDS.includes(f.kind)), ...allFolders.filter((f) => f.hidden)];

  const folderRow = (f, opts = {}) => {
    const Icon = KIND_ICON[f.kind] || LabelIcon;
    const active = f.id === view.folder && !view.q;
    const droppable = Boolean(dropFor(f)) && f.id !== view.folder;
    const count = f.kind === "drafts" || f.kind === "scheduled" ? f.total : f.kind === "inbox" || f.kind === "label" || f.kind === "spam" ? f.unread : 0;
    const depth = f.kind === "label" ? f.name.split("/").length - 1 : 0;
    const name = f.kind === "label" ? f.name.split("/").pop() : f.name;
    return (
      <Box key={f.id} role="button" tabIndex={0} onClick={() => go(f.id)} onKeyDown={(e) => e.key === "Enter" && go(f.id)}
        onDragOver={(e) => { if (droppable && e.dataTransfer.types.includes(DRAG_TYPE)) { e.preventDefault(); setDropOn(f.id); } }}
        onDragLeave={() => setDropOn((d) => (d === f.id ? null : d))} onDrop={(e) => onDrop(e, f)}
        sx={{
          display: "flex", alignItems: "center", gap: 1.75, pl: 2 + depth * 1.5, pr: 0.5, height: 32, mr: 1, borderRadius: "0 16px 16px 0",
          cursor: "pointer", userSelect: "none", color: t.text, fontWeight: active || count > 0 ? 700 : 400,
          bgcolor: dropOn === f.id || active ? t.accentSoft : "transparent", outline: dropOn === f.id ? `2px dashed ${t.accent}` : "none", outlineOffset: -2,
          "&:hover": { bgcolor: active ? t.accentSoft : t.cardAlt }, "&:hover .lbl-more": { visibility: "visible" },
        }}>
        <Icon sx={{ fontSize: 19, color: f.kind === "label" && f.color ? f.color : active ? t.accent : t.sub }} />
        {!opts.mini && <Typography noWrap sx={{ flex: 1, fontSize: 14, fontWeight: "inherit", color: "inherit" }}>{name}</Typography>}
        {!opts.mini && count > 0 && <Typography sx={{ fontSize: 12, fontWeight: 700, color: "inherit", pr: f.kind === "label" ? 0 : 1 }}>{count.toLocaleString()}</Typography>}
        {!opts.mini && f.kind === "label" && (
          <IconButton className="lbl-more" size="small" sx={{ visibility: compact ? "visible" : "hidden", p: 0.25 }} aria-label={`Options for ${f.name}`}
            onClick={(e) => { e.stopPropagation(); setLabelMenu({ anchor: e.currentTarget, f }); }}><MoreIcon sx={{ fontSize: 16 }} /></IconButton>
        )}
      </Box>
    );
  };

  const mini = sideCollapsed && !compact;
  const sidebar = (
    <Box sx={{ width: mini ? 72 : 248, flexShrink: 0, display: "flex", flexDirection: "column", minHeight: 0, height: "100%", bgcolor: t.card, transition: "width .2s" }}>
      <Box sx={{ p: 1.5, pb: 1 }}>
        <Tooltip title={mini ? "Compose" : ""} placement="right">
          <Button variant="contained" onClick={newMessage} startIcon={mini ? null : <EditIcon />} aria-label="Compose"
            sx={{ borderRadius: 4, px: mini ? 0 : 2.5, minWidth: mini ? 48 : 0, height: 52, boxShadow: "none", bgcolor: t.accentSoft, color: t.text, "&:hover": { bgcolor: t.accentSoft, boxShadow: t.shadow } }}>
            {mini ? <EditIcon /> : "Compose"}
          </Button>
        </Tooltip>
      </Box>
      <Box sx={{ flex: 1, minHeight: 0, overflowY: "auto", overflowX: "hidden", pb: 2 }}>
        {primary.map((f) => folderRow(f, { mini }))}
        <Box role="button" tabIndex={0} onClick={() => setShowMore((v) => !v)} sx={{ display: "flex", alignItems: "center", gap: 1.75, pl: 2, height: 32, cursor: "pointer", color: t.text, "&:hover": { bgcolor: t.cardAlt }, mr: 1, borderRadius: "0 16px 16px 0" }}>
          {showMore ? <ExpandLess sx={{ fontSize: 19, color: t.sub }} /> : <ExpandMore sx={{ fontSize: 19, color: t.sub }} />}
          {!mini && <Typography sx={{ fontSize: 14 }}>{showMore ? "Less" : "More"}</Typography>}
        </Box>
        <Collapse in={showMore}>{more.map((f) => folderRow(f, { mini }))}</Collapse>
        {!mini && (
          <>
            <Box sx={{ display: "flex", alignItems: "center", pl: 2, pr: 1, mt: 1.5, mb: 0.5 }}>
              <Typography sx={{ flex: 1, fontSize: 15, fontWeight: 600, color: t.text }}>Labels</Typography>
              <Tooltip title="Create new label"><IconButton size="small" aria-label="Create label" onClick={async () => {
                const name = window.prompt("New label name (use / to nest, e.g. Clients/Delhi)");
                if (!name) return;
                try { await mailCreateLabel(name); notify(`Label "${name}" created`); loadFolders(); } catch (e) { notify(errText(e)); }
              }}><AddIcon fontSize="small" /></IconButton></Tooltip>
            </Box>
            {labelTree.length ? labelTree.map((f) => folderRow(f)) : <Typography sx={{ pl: 2, fontSize: 12.5, color: t.faint }}>No labels yet</Typography>}
          </>
        )}
        {mini && labelTree.map((f) => folderRow(f, { mini }))}
      </Box>
      {!mini && quota && (
        <Box sx={{ px: 2, py: 1.25, borderTop: `1px solid ${t.border}` }}>
          <LinearProgress variant="determinate" value={Math.min(100, (quota.used_kb / quota.limit_kb) * 100)} sx={{ height: 4, borderRadius: 2, mb: 0.5 }} />
          <Typography sx={{ fontSize: 12, color: t.sub }}>
            {(quota.used_kb / 1048576).toFixed(2)} GB of {(quota.limit_kb / 1048576).toFixed(0)} GB used
          </Typography>
        </Box>
      )}
    </Box>
  );

  const menuRows = menu?.rows || [];
  const menuTargets = menu?.kind === "label" ? labels : allFolders.filter((f) => dropFor(f) && f.id !== view.folder && f.kind !== "starred" && f.kind !== "important");
  const openLabels = new Set(open ? (reader.data?.thread || []).flatMap((m) => m.labels || []) : menuRows.flatMap((r) => r.labels || []));
  const moveMenuButtons = (rows) => (
    <>
      <Tooltip title="Move to (v)"><IconButton onClick={(e) => setMenu({ anchor: e.currentTarget, kind: "move", rows })} aria-label="Move to"><MoveIcon /></IconButton></Tooltip>
      <Tooltip title="Labels (l)"><IconButton onClick={(e) => setMenu({ anchor: e.currentTarget, kind: "label", rows })} aria-label="Labels"><LabelIcon /></IconButton></Tooltip>
    </>
  );
  const selRows = list.items.filter((r) => selected.has(r.key));

  const listView = view.folder === SCHEDULED ? (
    <>
      <Box sx={{ display: "flex", alignItems: "center", px: 2, minHeight: 48, borderBottom: `1px solid ${t.border}` }}>
        <Typography sx={{ fontWeight: 600, flex: 1, color: t.text }}>Scheduled</Typography>
        <Button size="small" onClick={loadScheduled}>Refresh</Button>
      </Box>
      <ScheduledList t={t} items={scheduled.items} loading={scheduled.loading}
        onCancel={async (r) => {
          try {
            const res = await mailCancelSend(r.id);
            openCompose({ ...res.compose, draft_uid: res.draft.uid, draft_folder: res.draft.folder, src_folder: res.draft.folder, src_uid: res.draft.uid, src_attachments: res.draft.attachments || [] });
            notify("Send cancelled. The message is back in Drafts.");
          } catch (e) { notify(errText(e)); }
          loadScheduled(); loadFolders();
        }}
        onReschedule={async (r, d) => {
          try { await mailReschedule(r.id, secondsUntil(d)); notify(`Rescheduled for ${longDateFmt(d)}`); } catch (e) { notify(errText(e)); }
          loadScheduled();
        }} />
    </>
  ) : (
    <MailList t={t} rows={list.items} loading={loading} error={error} setError={setError} folder={current} settings={settings || {}}
      compact={listCompact} canDrag={!isMobile} selected={selected} setSelected={setSelected} total={list.total} approx={list.approx} page={page}
      pageSize={pageSize} setPage={setPage} selectAll={selectAll} setSelectAll={setSelectAll}
      category={view.category} setCategory={(c) => { setView((v) => ({ ...v, category: c })); setPage(0); }} showTabs={showTabs} q={view.q}
      onRefresh={() => { loadList(); loadFolders(); }} onOpen={(r) => openRow(r)} cursor={cursor} status={status}
      onAct={act} onSnooze={(anchor, rows) => setSnooze({ anchor, rows })} onDragStart={onDragStart}
      moveMenuButtons={moveMenuButtons(selRows)} labelColor={labelColor}
      onEmpty={() => { if (window.confirm(`Delete all messages in ${current.name} forever? This can't be undone.`)) act({ rows: [], all: true }, "delete_forever"); }}
      onMarkAllRead={() => act({ rows: [], all: true }, "read")} />
  );

  const readerView = open && (
    <MailReader t={t} data={reader.data} loading={reader.loading} error={reader.error} conv={open.row} settings={settings || {}} account={account}
      folder={{ ...current, labelIdByName, labelColor }} compact={compact} nav={nav} moveMenu={moveMenuButtons([open.row])}
      inline={inline} setInline={setInline}
      onBack={() => { setOpen(null); setInline(null); loadList({ quiet: true }); }}
      onAct={(action, tg) => {
        act({ rows: [open.row], folder: open.folder }, action, tg);
        if (REMOVES.has(action) || action === "unread" || (action === "unlabel" && tg === open.folder)) { setOpen(null); setInline(null); }
        else if (["star", "unstar", "important", "unimportant"].includes(action)) {
          const patch = { star: { starred: true }, unstar: { starred: false }, important: { important: true }, unimportant: { important: false } }[action];
          setReader((r) => (r.data ? { ...r, data: { ...r.data, thread: r.data.thread.map((m) => ({ ...m, ...patch })) } } : r));
        } else if (action === "label" || action === "unlabel") {
          const name = byId(tg)?.name || tg;
          setReader((r) => (r.data ? { ...r, data: { ...r.data, thread: r.data.thread.map((m) => ({ ...m,
            labels: action === "label" ? [...new Set([...(m.labels || []), name])] : (m.labels || []).filter((l) => l !== name),
            in_inbox: tg === "INBOX" ? action === "label" : m.in_inbox })) } } : r));
        }
      }}
      onMsgAct={async (m, action, extra) => {
        if (action === "toast") { notify(extra); return; }
        if (action === "unread_from_here") {
          const th = reader.data.thread;
          const from = th.findIndex((x) => x === m);
          const groups = {};
          th.slice(from).forEach((x) => { (groups[x.folder] = groups[x.folder] || []).push(x.uid); });
          for (const [f, us] of Object.entries(groups)) await mailAction(f, us, "unread").catch(() => {});
          setOpen(null); loadList({ quiet: true }); loadFolders();
          return;
        }
        try {
          await mailAction(m.folder, [m.uid], action);
          if (action === "star" || action === "unstar") {
            setReader((r) => ({ ...r, data: { ...r.data, thread: r.data.thread.map((x) => (x === m ? { ...x, starred: action === "star" } : x)) } }));
          } else {
            notify(action === "trash" ? "Message moved to Trash." : "Message marked as spam.");
            const rest = reader.data.thread.filter((x) => x !== m);
            if (!rest.length) setOpen(null);
            else setReader((r) => ({ ...r, data: { ...r.data, thread: rest } }));
            loadList({ quiet: true });
          }
        } catch (e) { notify(errText(e)); }
      }}
      onSnooze={(anchor) => setSnooze({ anchor, rows: [open.row] })}
      onUnsnooze={async () => { await mailUnsnooze(open.row.msgids); notify("Unsnoozed — back in your Inbox."); setOpen(null); loadList({ quiet: true }); loadFolders(); }}
      onMute={async (on) => {
        await mailMute({ folder: open.folder, uids: on ? open.row.uids : [], thread_id: open.row.thread_id, subject: open.row.subject, mute: on });
        notify(on ? "Conversation muted." : "Conversation unmuted.");
        if (on) setOpen(null); else setReader((r) => ({ ...r, data: { ...r.data, muted: false } }));
        loadList({ quiet: true });
      }}
      onFilterLike={(m) => setFilterDlg({ criteria: { from: m.from?.email || "" }, actions: {} })}
      onBlock={async (addr, block) => {
        if (block && !window.confirm(`Block ${addr}? Their messages will go to Spam.`)) return;
        try { await mailBlock(addr, block); notify(block ? `Blocked ${addr}.` : `Unblocked ${addr}.`); } catch (e) { notify(errText(e)); }
        if (block) { setOpen(null); loadList({ quiet: true }); }
      }}
      makeReply={makeReply} onPopOut={openCompose} onSent={onSent} onSaved={loadFolders} notify={notify} />
  );

  const composeVisible = narrow || isMobile ? composers.slice(-1) : composers;
  return (
    <Box ref={setRoot} sx={{ position: "relative", display: "flex", flexDirection: "column", height: "100%", minHeight: 0, minWidth: 0, bgcolor: t.card }}>
      {/* top bar */}
      <Box sx={{ display: "flex", alignItems: "center", gap: 1, px: 1, py: 1, borderBottom: `1px solid ${t.border}`, flexShrink: 0 }}>
        <Tooltip title="Main menu">
          <IconButton onClick={() => (compact ? setNavOpen(true) : setSideCollapsed((v) => !v))} aria-label="Main menu">
            <Badge color="primary" badgeContent={compact ? folders.find((f) => f.kind === "inbox")?.unread || 0 : 0} max={999}><MenuIcon /></Badge>
          </IconButton>
        </Tooltip>
        <Box component="form" onSubmit={(e) => { e.preventDefault(); if (search.trim()) runSearch(search.trim()); else clearSearch(); }}
          sx={{ flex: 1, minWidth: 0, maxWidth: 720, display: "flex", alignItems: "center", gap: 0.5, pl: 1, pr: 0.5, height: 46, borderRadius: 6, bgcolor: t.cardAlt, border: `1px solid ${t.border}`, "&:focus-within": { bgcolor: t.card, boxShadow: t.shadow } }}>
          <IconButton size="small" type="submit" aria-label="Search"><SearchIcon sx={{ color: t.sub }} /></IconButton>
          <InputBase inputRef={searchRef} value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search mail"
            inputProps={{ "aria-label": "Search mail" }} sx={{ flex: 1, minWidth: 0, fontSize: 15, color: t.text }}
            onKeyDown={(e) => { if (e.key === "Escape") { e.currentTarget.blur(); } }} />
          {(search || view.q) && <IconButton size="small" aria-label="Clear search" onClick={clearSearch}><CloseIcon fontSize="small" /></IconButton>}
          <Tooltip title="Show search options"><IconButton size="small" onClick={(e) => setAdvEl(e.currentTarget.closest("form"))} aria-label="Show search options"><TuneIcon fontSize="small" /></IconButton></Tooltip>
        </Box>
        <Box sx={{ flex: 1, display: narrow ? "none" : "block" }} />
        {!narrow && (
          <>
            <Tooltip title="Keyboard shortcuts (?)"><IconButton onClick={() => setHelpOpen(true)} aria-label="Keyboard shortcuts"><KeyboardIcon /></IconButton></Tooltip>
            <Tooltip title="Settings"><IconButton onClick={() => setSettingsOpen(0)} aria-label="Settings"><SettingsIcon /></IconButton></Tooltip>
            <Tooltip title={account}><Avatar sx={{ width: 32, height: 32, fontSize: 14, bgcolor: t.accent }}>{(account[0] || "S").toUpperCase()}</Avatar></Tooltip>
          </>
        )}
        {narrow && <Tooltip title="Settings"><IconButton onClick={() => setSettingsOpen(0)} aria-label="Settings"><SettingsIcon /></IconButton></Tooltip>}
      </Box>

      <Box sx={{ flex: 1, minHeight: 0, display: "flex" }}>
        {!compact && sidebar}
        {compact && navOpen && (
          <>
            <Box onClick={() => setNavOpen(false)} sx={{ position: "absolute", inset: 0, zIndex: 6, bgcolor: "rgba(0,0,0,0.4)" }} />
            <Box sx={{ position: "absolute", top: 0, bottom: 0, left: 0, zIndex: 7, boxShadow: t.shadow, maxWidth: "85%" }}>{sidebar}</Box>
          </>
        )}
        <Box sx={{ flex: 1, minWidth: 0, display: "flex", minHeight: 0, borderLeft: compact ? 0 : `1px solid ${t.border}` }}>
          {splitReader ? (
            <>
              <Box sx={{ flex: "0 0 46%", minWidth: 0, display: "flex", flexDirection: "column", minHeight: 0, borderRight: `1px solid ${t.border}` }}>{listView}</Box>
              <Box sx={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", minHeight: 0 }}>
                {readerView || <Box sx={{ flex: 1, display: "grid", placeItems: "center", color: t.sub }}><Typography sx={{ fontSize: 14 }}>No conversation selected</Typography></Box>}
              </Box>
            </>
          ) : (
            <Box sx={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", minHeight: 0 }}>{readerView || listView}</Box>
          )}
        </Box>
      </Box>

      {/* move / label menu */}
      <Menu anchorEl={menu?.anchor} open={Boolean(menu)} onClose={() => setMenu(null)} slotProps={{ paper: { sx: { maxHeight: 380, minWidth: 220 } } }}>
        <Typography sx={{ px: 2, py: 0.5, fontSize: 12.5, color: t.sub }}>{menu?.kind === "label" ? "Label as:" : "Move to:"}</Typography>
        <Divider />
        {menuTargets.length === 0 && <MenuItem disabled>{menu?.kind === "label" ? "No labels yet" : "Nowhere to move"}</MenuItem>}
        {menuTargets.map((f) => {
          const Icon = KIND_ICON[f.kind] || LabelIcon;
          const has = menu?.kind === "label" && openLabels.has(f.name);
          return (
            <MenuItem key={f.id} onClick={() => {
              const kind = menu.kind;
              const rows = menuRows;
              setMenu(null);
              if (!rows.length) return;
              const folderId = open ? open.folder : view.folder;
              if (kind === "label") {
                if (open) {
                  setReader((r) => (r.data ? { ...r, data: { ...r.data, thread: r.data.thread.map((m) => ({ ...m,
                    labels: has ? (m.labels || []).filter((l) => l !== f.name) : [...new Set([...(m.labels || []), f.name])] })) } } : r));
                }
                act({ rows, folder: folderId }, has ? "unlabel" : "label", f.id);
              } else {
                const d = dropFor(f);
                act({ rows, folder: folderId }, d.action, d.target || "");
                if (open) setOpen(null);
              }
            }}>
              <ListItemIcon><Icon fontSize="small" sx={{ color: f.color || undefined }} /></ListItemIcon>
              {f.name}{has ? " ✓" : ""}
            </MenuItem>
          );
        })}
        {menu?.kind === "label" && <Divider />}
        {menu?.kind === "label" && (
          <MenuItem onClick={async () => {
            const rows = menuRows;
            setMenu(null);
            const name = window.prompt("New label name");
            if (!name) return;
            try { const l = await mailCreateLabel(name); await loadFolders(); act({ rows, folder: open ? open.folder : view.folder }, "label", l.id); } catch (e) { notify(errText(e)); }
          }}>Create new</MenuItem>
        )}
      </Menu>

      <WhenMenu anchorEl={snooze?.anchor} open={Boolean(snooze)} onClose={() => setSnooze(null)} title="Snooze until…"
        presets={snoozePresets()} onPick={(d) => { const rows = snooze.rows; const f = open ? open.folder : view.folder; setSnooze(null); if (open) setOpen(null); doSnooze(rows, d, f); }} />

      <Menu anchorEl={labelMenu?.anchor} open={Boolean(labelMenu)} onClose={() => setLabelMenu(null)}>
        <Box sx={{ px: 2, py: 1 }}>
          <Typography sx={{ fontSize: 12.5, color: t.sub, mb: 0.75 }}>Label colour</Typography>
          <Box sx={{ display: "grid", gridTemplateColumns: "repeat(6, 22px)", gap: 0.75 }}>
            {(status?.label_colors || []).map((c) => (
              <Box key={c} role="button" aria-label={`Colour ${c}`} onClick={async () => {
                const f = labelMenu.f; setLabelMenu(null);
                await mailUpdateLabel({ id: f.id, color: f.color === c ? "" : c }).catch((e) => notify(errText(e)));
                loadFolders();
              }} sx={{ width: 22, height: 22, borderRadius: "50%", bgcolor: c, cursor: "pointer", outline: labelMenu?.f.color === c ? `2px solid ${t.text}` : "none", outlineOffset: 2 }} />
            ))}
          </Box>
        </Box>
        <Divider />
        <MenuItem onClick={() => { const f = labelMenu.f; setLabelMenu(null); go(f.id); }}>Show conversations</MenuItem>
        <MenuItem onClick={async () => {
          const f = labelMenu.f; setLabelMenu(null);
          const name = window.prompt("Edit label", f.name);
          if (name && name !== f.name) { try { await mailUpdateLabel({ id: f.id, name }); notify("Label renamed"); } catch (e) { notify(errText(e)); } loadFolders(); }
        }}>Edit</MenuItem>
        <MenuItem onClick={async () => {
          const f = labelMenu.f; setLabelMenu(null);
          const name = window.prompt(`New label nested under "${f.name}"`);
          if (name) { try { await mailCreateLabel(`${f.name}/${name}`); notify("Sub-label created"); } catch (e) { notify(errText(e)); } loadFolders(); }
        }}>Add sub-label</MenuItem>
        <MenuItem onClick={async () => { const f = labelMenu.f; setLabelMenu(null); await mailUpdateLabel({ id: f.id, hidden: true }); loadFolders(); notify(`"${f.name}" hidden — show it again in Settings → Labels`); }}>Hide from label list</MenuItem>
        <MenuItem onClick={async () => {
          const f = labelMenu.f; setLabelMenu(null);
          if (!window.confirm(`Remove the label "${f.name}"? Conversations with it are not deleted.`)) return;
          try { await mailDeleteLabel(f.id); notify("Label removed"); if (view.folder === f.id) go("INBOX"); } catch (e) { notify(errText(e)); }
          loadFolders();
        }}>Remove label</MenuItem>
      </Menu>

      <AdvancedSearch anchorEl={advEl} onClose={() => setAdvEl(null)} folders={allFolders.filter((f) => f.id !== SCHEDULED)} t={t}
        onSearch={(q, where, opt) => {
          if (opt?.filter) {
            setAdvEl(null);
            setFilterDlg({ criteria: { from: opt.a.from, to: opt.a.to, subject: opt.a.subject, has_words: opt.a.words, doesnt_have: opt.a.without, has_attachment: opt.a.attachment }, actions: {} });
          } else if (q) runSearch(q, where);
        }} />

      <Dialog open={helpOpen} onClose={() => setHelpOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Keyboard shortcuts</DialogTitle>
        <DialogContent dividers>
          {!settings?.shortcuts && <Alert severity="info" sx={{ mb: 1 }}>Shortcuts are off. Turn them on in Settings → General.</Alert>}
          <Box sx={{ display: "grid", gridTemplateColumns: "auto 1fr", columnGap: 3, rowGap: 0.75 }}>
            {SHORTCUTS.map(([k, d]) => (
              <React.Fragment key={k}>
                <Box component="kbd" sx={{ fontFamily: "monospace", fontSize: 13, px: 0.75, borderRadius: 0.75, border: `1px solid ${t.border}`, bgcolor: t.cardAlt, justifySelf: "start" }}>{k}</Box>
                <Typography sx={{ fontSize: 14 }}>{d}</Typography>
              </React.Fragment>
            ))}
          </Box>
        </DialogContent>
        <DialogActions><Button onClick={() => setHelpOpen(false)}>Close</Button></DialogActions>
      </Dialog>

      {settingsOpen != null && settings && (
        <MailSettings open onClose={() => setSettingsOpen(null)} t={t} settings={settings} initialTab={settingsOpen}
          onSave={async (s) => { const saved = await mailSaveSettings(s); setSettings(saved); setPage(0); }}
          folders={folders} labelColors={status?.label_colors || []} onFoldersChanged={loadFolders} notify={notify} />
      )}
      <FilterDialog open={Boolean(filterDlg)} onClose={() => setFilterDlg(null)} t={t} labels={labels} initial={filterDlg}
        onSaved={(r) => notify(r.applied != null ? `Filter created · applied to ${r.applied} message(s)` : "Filter created")} />

      {compact && !open && composers.length === 0 && (
        <Button variant="contained" startIcon={<EditIcon />} onClick={newMessage} aria-label="Compose"
          sx={{ position: "absolute", right: 16, bottom: 16, zIndex: 5, borderRadius: 4, px: 2.5, height: 52, boxShadow: t.shadow }}>
          Compose
        </Button>
      )}
      {composeVisible.map((c, i) => (
        <Composer key={c.key} t={t} initial={c} account={account} fill={narrow || isMobile}
          rightOffset={16 + (composeVisible.length - 1 - i) * 572} notify={notify}
          onClose={() => setComposers((cs) => cs.filter((x) => x.key !== c.key))}
          onSent={onSent} onSaved={loadFolders} />
      ))}

      <Snackbar key={toast?.key} open={Boolean(toast)} autoHideDuration={toast?.actions?.length ? 8000 : 4000} onClose={(_, r) => r !== "clickaway" && setToast(null)}
        anchorOrigin={{ vertical: "bottom", horizontal: "left" }} sx={{ position: "absolute", zIndex: 20 }}>
        <Paper elevation={6} sx={{ display: "flex", alignItems: "center", gap: 1, px: 2, py: 1, bgcolor: "#323232", color: "#fff", borderRadius: 1.5, maxWidth: 520 }}>
          <Typography sx={{ fontSize: 14, flex: 1 }}>{toast?.msg}</Typography>
          {toast?.actions?.map((a) => (
            <Button key={a.label} size="small" sx={{ color: "#8ab4f8", fontWeight: 700 }} onClick={() => { setToast(null); a.fn(); }}>{a.label}</Button>
          ))}
          <IconButton size="small" onClick={() => setToast(null)} sx={{ color: "#fff" }} aria-label="Dismiss"><CloseIcon fontSize="small" /></IconButton>
        </Paper>
      </Snackbar>
    </Box>
  );
}
