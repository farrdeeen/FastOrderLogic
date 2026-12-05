// src/inbox/mail/MailSettings.jsx — Gmail's Settings, for the shared sales@
// mailbox: General · Labels · Filters and blocked addresses · Vacation responder.
// Everything here is shared by every super admin (it is one mailbox), except
// desktop notifications, which are per browser.
import React, { useEffect, useState } from "react";
import {
  Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, Divider, FormControlLabel,
  IconButton, MenuItem, Radio, RadioGroup, Select, Switch, Tab, Tabs, TextField, Tooltip, Typography, useMediaQuery,
} from "@mui/material";
import { Close as CloseIcon, Delete as DeleteIcon, Edit as EditIcon, Visibility, VisibilityOff } from "@mui/icons-material";
import {
  errText, mailBlock, mailCreateFilter, mailCreateLabel, mailDeleteFilter, mailDeleteLabel, mailFilters,
  mailUpdateFilter, mailUpdateLabel,
} from "../inboxApi";
import { RichEditor } from "./Composer";

const Row = ({ label, children, t }) => (
  <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "220px 1fr" }, gap: { xs: 0.5, sm: 2 }, py: 1.5, borderBottom: `1px solid ${t.border}` }}>
    <Typography sx={{ fontWeight: 650, fontSize: 14, color: t.text }}>{label}</Typography>
    <Box sx={{ minWidth: 0, typography: "body2", color: t.text }}>{children}</Box>
  </Box>
);

const ACTION_LABELS = {
  skip_inbox: "Skip the Inbox (Archive it)", mark_read: "Mark as read", star: "Star it", important: "Always mark it as important",
  not_important: "Never mark it as important", never_spam: "Never send it to Spam", delete: "Delete it",
};

export function FilterDialog({ open, onClose, t, labels, initial, onSaved }) {
  const [c, setC] = useState({});
  const [a, setA] = useState({});
  const [applyExisting, setApplyExisting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (open) {
      setC(initial?.criteria || {});
      setA(initial?.actions || {});
      setApplyExisting(false);
      setErr("");
    }
  }, [open, initial]);
  const save = async () => {
    setBusy(true);
    setErr("");
    try {
      const body = { criteria: c, actions: a, apply_existing: applyExisting };
      const r = initial?.id ? await mailUpdateFilter(initial.id, body) : await mailCreateFilter(body);
      onSaved?.(r);
      onClose();
    } catch (e) {
      setErr(errText(e, "Could not save the filter"));
    } finally {
      setBusy(false);
    }
  };
  const field = (k, label) => (
    <TextField size="small" fullWidth label={label} value={c[k] || ""} onChange={(e) => setC((p) => ({ ...p, [k]: e.target.value }))} sx={{ mb: 1.25 }} />
  );
  return (
    <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle>{initial?.id ? "Edit filter" : "Create a filter"}</DialogTitle>
      <DialogContent dividers>
        <Typography sx={{ fontSize: 13, color: t.sub, mb: 1.5 }}>Matches new mail as it arrives in the Inbox (checked every 30 seconds).</Typography>
        {field("from", "From")}
        {field("to", "To")}
        {field("subject", "Subject")}
        {field("has_words", "Has the words")}
        {field("doesnt_have", "Doesn't have")}
        <FormControlLabel control={<Checkbox checked={Boolean(c.has_attachment)} onChange={(e) => setC((p) => ({ ...p, has_attachment: e.target.checked }))} />} label="Has attachment" />
        <Divider sx={{ my: 1.5 }} />
        <Typography sx={{ fontWeight: 650, fontSize: 14, mb: 0.5 }}>When a message matches:</Typography>
        {Object.entries(ACTION_LABELS).map(([k, label]) => (
          <FormControlLabel key={k} sx={{ display: "flex" }}
            control={<Checkbox size="small" checked={Boolean(a[k])} onChange={(e) => setA((p) => ({ ...p, [k]: e.target.checked }))} />} label={label} />
        ))}
        <Box sx={{ display: "flex", alignItems: "center", gap: 1, mt: 1, flexWrap: "wrap" }}>
          <Typography sx={{ fontSize: 14 }}>Apply the label:</Typography>
          <Select size="small" value={a.label || ""} displayEmpty onChange={(e) => setA((p) => ({ ...p, label: e.target.value }))} sx={{ minWidth: 200 }}>
            <MenuItem value="">Choose label…</MenuItem>
            {labels.map((l) => <MenuItem key={l.id} value={l.id}>{l.name}</MenuItem>)}
          </Select>
        </Box>
        <TextField size="small" fullWidth label="Forward it to (email)" value={a.forward_to || ""} sx={{ mt: 1.5 }}
          onChange={(e) => setA((p) => ({ ...p, forward_to: e.target.value }))} />
        {!initial?.id && (
          <FormControlLabel sx={{ mt: 1 }} control={<Checkbox checked={applyExisting} onChange={(e) => setApplyExisting(e.target.checked)} />}
            label="Also apply filter to matching conversations" />
        )}
        {err && <Alert severity="error" sx={{ mt: 1 }}>{err}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" onClick={save} disabled={busy}>{initial?.id ? "Update filter" : "Create filter"}</Button>
      </DialogActions>
    </Dialog>
  );
}

const describeActions = (a, labels) => Object.entries(a).map(([k, v]) => (
  k === "label" ? `Apply label "${labels.find((l) => l.id === v)?.name || v}"` : k === "forward_to" ? `Forward to ${v}` : ACTION_LABELS[k] || k
)).join(", ");

export default function MailSettings({ open, onClose, t, settings, onSave, folders, labelColors, onFoldersChanged, notify, initialTab = 0 }) {
  const full = useMediaQuery("(max-width:768px)");
  const [tab, setTab] = useState(initialTab);
  const [s, setS] = useState(settings);
  const [busy, setBusy] = useState(false);
  const [filters, setFilters] = useState({ filters: [], blocked: [] });
  const [filterDlg, setFilterDlg] = useState(null);
  const [newLabel, setNewLabel] = useState({ name: "", parent: "" });
  const [notif, setNotif] = useState(typeof Notification !== "undefined" ? Notification.permission : "unsupported");
  const labels = folders.filter((f) => f.kind === "label" || f.kind === "snoozed");
  const system = folders.filter((f) => !["label", "inbox", "snoozed"].includes(f.kind));

  const loadFilters = () => mailFilters().then(setFilters).catch(() => {});
  useEffect(() => { if (open && tab === 2) loadFilters(); }, [open, tab]);

  const set = (k, v) => setS((p) => ({ ...p, [k]: v }));
  const setV = (k, v) => setS((p) => ({ ...p, vacation: { ...p.vacation, [k]: v } }));
  const save = async () => {
    setBusy(true);
    try {
      await onSave(s);
      notify("Settings saved");
      onClose();
    } catch (e) {
      notify(errText(e, "Could not save settings"));
    } finally {
      setBusy(false);
    }
  };
  const labelOp = async (fn, msg) => {
    try { await fn(); onFoldersChanged(); if (msg) notify(msg); } catch (e) { notify(errText(e)); }
  };

  return (
    <Dialog open={open} onClose={onClose} fullScreen={full} maxWidth="md" fullWidth PaperProps={{ sx: { bgcolor: t.card, height: full ? "100%" : "86vh" } }}>
      <DialogTitle sx={{ display: "flex", alignItems: "center", pb: 0 }}>
        <Typography sx={{ flex: 1, fontSize: 20 }}>Settings</Typography>
        <IconButton onClick={onClose} aria-label="Close settings"><CloseIcon /></IconButton>
      </DialogTitle>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" sx={{ px: 2, borderBottom: `1px solid ${t.border}` }}>
        <Tab label="General" /><Tab label="Labels" /><Tab label="Filters and blocked addresses" /><Tab label="Vacation responder" />
      </Tabs>
      <DialogContent sx={{ px: { xs: 2, sm: 3 } }}>
        {tab === 0 && (
          <>
            <Row t={t} label="Conversation view">
              <RadioGroup value={s.conversation_view ? "on" : "off"} onChange={(e) => set("conversation_view", e.target.value === "on")}>
                <FormControlLabel value="on" control={<Radio size="small" />} label="Conversation view on" />
                <FormControlLabel value="off" control={<Radio size="small" />} label="Conversation view off" />
              </RadioGroup>
            </Row>
            <Row t={t} label="Reading pane">
              <RadioGroup value={s.reading_pane} onChange={(e) => set("reading_pane", e.target.value)}>
                <FormControlLabel value="none" control={<Radio size="small" />} label="No split" />
                <FormControlLabel value="right" control={<Radio size="small" />} label="Right of inbox (when there is room)" />
              </RadioGroup>
            </Row>
            <Row t={t} label="Display density">
              <RadioGroup row value={s.density} onChange={(e) => set("density", e.target.value)}>
                {["default", "comfortable", "compact"].map((d) => <FormControlLabel key={d} value={d} control={<Radio size="small" />} label={d[0].toUpperCase() + d.slice(1)} />)}
              </RadioGroup>
            </Row>
            <Row t={t} label="Maximum page size">
              Show <Select size="small" value={s.page_size} onChange={(e) => set("page_size", e.target.value)} sx={{ mx: 1 }}>
                {[25, 50, 100].map((n) => <MenuItem key={n} value={n}>{n}</MenuItem>)}
              </Select> conversations per page
            </Row>
            <Row t={t} label="Undo Send">
              Send cancellation period: <Select size="small" value={s.undo_seconds} onChange={(e) => set("undo_seconds", e.target.value)} sx={{ mx: 1 }}>
                {[5, 10, 20, 30].map((n) => <MenuItem key={n} value={n}>{n}</MenuItem>)}
              </Select> seconds
            </Row>
            <Row t={t} label="Default reply behaviour">
              <RadioGroup row value={s.reply_default} onChange={(e) => set("reply_default", e.target.value)}>
                <FormControlLabel value="reply" control={<Radio size="small" />} label="Reply" />
                <FormControlLabel value="replyAll" control={<Radio size="small" />} label="Reply all" />
              </RadioGroup>
            </Row>
            <Row t={t} label="Images">
              <RadioGroup value={s.images} onChange={(e) => set("images", e.target.value)}>
                <FormControlLabel value="always" control={<Radio size="small" />} label="Always display external images" />
                <FormControlLabel value="ask" control={<Radio size="small" />} label="Ask before displaying external images" />
              </RadioGroup>
            </Row>
            <Row t={t} label="Inbox categories">
              <FormControlLabel control={<Switch checked={s.inbox_tabs} onChange={(e) => set("inbox_tabs", e.target.checked)} />}
                label="Show Primary, Promotions, Social, Updates and Forums tabs" />
            </Row>
            <Row t={t} label="Keyboard shortcuts">
              <FormControlLabel control={<Switch checked={s.shortcuts} onChange={(e) => set("shortcuts", e.target.checked)} />} label="Keyboard shortcuts on (press ? for the list)" />
            </Row>
            <Row t={t} label="Desktop notifications">
              {notif === "granted" ? <Typography sx={{ fontSize: 14 }}>On in this browser — new Inbox mail notifies you.</Typography>
                : notif === "unsupported" ? <Typography sx={{ fontSize: 14 }}>Not supported by this browser.</Typography>
                  : <Button size="small" variant="outlined" onClick={() => Notification.requestPermission().then(setNotif)}>
                    {notif === "denied" ? "Blocked — allow notifications in the browser's site settings" : "Enable desktop notifications"}
                  </Button>}
            </Row>
            <Row t={t} label="Signature">
              <Box sx={{ border: `1px solid ${t.border}`, borderRadius: 2, minHeight: 160, display: "flex", flexDirection: "column" }}>
                <RichEditor html={s.signature_html} onChange={(v) => set("signature_html", v)} onFiles={() => {}} t={t} minHeight={110} />
              </Box>
              <FormControlLabel sx={{ mt: 1 }} control={<Checkbox size="small" checked={s.signature_on_replies} onChange={(e) => set("signature_on_replies", e.target.checked)} />}
                label="Add this signature to replies and forwards too" />
            </Row>
          </>
        )}

        {tab === 1 && (
          <>
            <Typography sx={{ fontWeight: 650, mt: 2, mb: 1 }}>System labels</Typography>
            {system.map((f) => (
              <Box key={f.id} sx={{ display: "flex", alignItems: "center", py: 0.75, borderBottom: `1px solid ${t.border}` }}>
                <Typography sx={{ flex: 1, fontSize: 14 }}>{f.name}</Typography>
                <Button size="small" startIcon={f.hidden ? <VisibilityOff /> : <Visibility />}
                  onClick={() => labelOp(() => mailUpdateLabel({ id: f.id, hidden: !f.hidden }))}>{f.hidden ? "Show" : "Hide"}</Button>
              </Box>
            ))}
            <Typography sx={{ fontWeight: 650, mt: 3, mb: 1 }}>Labels</Typography>
            <Box sx={{ display: "flex", gap: 1, flexWrap: "wrap", mb: 1.5 }}>
              <TextField size="small" label="New label name" value={newLabel.name} onChange={(e) => setNewLabel((p) => ({ ...p, name: e.target.value }))} sx={{ flex: "1 1 200px" }} />
              <Select size="small" value={newLabel.parent} displayEmpty onChange={(e) => setNewLabel((p) => ({ ...p, parent: e.target.value }))} sx={{ minWidth: 180 }}>
                <MenuItem value="">No parent (top level)</MenuItem>
                {labels.map((l) => <MenuItem key={l.id} value={l.name}>Nest under: {l.name}</MenuItem>)}
              </Select>
              <Button variant="contained" disabled={!newLabel.name.trim()} onClick={() => labelOp(async () => {
                await mailCreateLabel(newLabel.parent ? `${newLabel.parent}/${newLabel.name.trim()}` : newLabel.name.trim());
                setNewLabel({ name: "", parent: "" });
              }, "Label created")}>Create</Button>
            </Box>
            {labels.length === 0 && <Typography sx={{ color: t.sub, fontSize: 14 }}>No labels yet.</Typography>}
            {labels.map((f) => (
              <Box key={f.id} sx={{ display: "flex", alignItems: "center", gap: 1, py: 0.75, borderBottom: `1px solid ${t.border}`, flexWrap: "wrap" }}>
                <Box sx={{ width: 12, height: 12, borderRadius: 0.5, bgcolor: f.color || t.faint, flexShrink: 0 }} />
                <Typography sx={{ flex: "1 1 160px", fontSize: 14, pl: (f.name.split("/").length - 1) * 2 }}>{f.name.split("/").pop()}</Typography>
                <Box sx={{ display: "flex", gap: 0.25 }}>
                  {labelColors.map((c) => (
                    <Box key={c} role="button" aria-label={`Colour ${c}`} onClick={() => labelOp(() => mailUpdateLabel({ id: f.id, color: f.color === c ? "" : c }))}
                      sx={{ width: 16, height: 16, borderRadius: "50%", bgcolor: c, cursor: "pointer", outline: f.color === c ? `2px solid ${t.text}` : "none", outlineOffset: 1 }} />
                  ))}
                </Box>
                <Tooltip title={f.hidden ? "Show in label list" : "Hide from label list"}>
                  <IconButton size="small" onClick={() => labelOp(() => mailUpdateLabel({ id: f.id, hidden: !f.hidden }))}>{f.hidden ? <VisibilityOff fontSize="small" /> : <Visibility fontSize="small" />}</IconButton>
                </Tooltip>
                {f.kind === "label" && (
                  <>
                    <Tooltip title="Rename"><IconButton size="small" onClick={() => {
                      const name = window.prompt("Rename label", f.name);
                      if (name && name !== f.name) labelOp(() => mailUpdateLabel({ id: f.id, name }), "Label renamed");
                    }}><EditIcon fontSize="small" /></IconButton></Tooltip>
                    <Tooltip title="Remove label (messages stay in All Mail)"><IconButton size="small" onClick={() => {
                      if (window.confirm(`Delete the label "${f.name}"? Conversations with it are not deleted.`)) labelOp(() => mailDeleteLabel(f.id), "Label deleted");
                    }}><DeleteIcon fontSize="small" /></IconButton></Tooltip>
                  </>
                )}
              </Box>
            ))}
          </>
        )}

        {tab === 2 && (
          <>
            <Box sx={{ display: "flex", alignItems: "center", mt: 2, mb: 1 }}>
              <Typography sx={{ fontWeight: 650, flex: 1 }}>Filters</Typography>
              <Button variant="outlined" size="small" onClick={() => setFilterDlg({})}>Create a new filter</Button>
            </Box>
            {filters.filters.length === 0 && <Typography sx={{ color: t.sub, fontSize: 14 }}>No filters yet.</Typography>}
            {filters.filters.map((f) => (
              <Box key={f.id} sx={{ display: "flex", alignItems: "flex-start", gap: 1, py: 1, borderBottom: `1px solid ${t.border}` }}>
                <Box sx={{ flex: 1, minWidth: 0 }}>
                  <Typography sx={{ fontSize: 14, fontWeight: 600, overflowWrap: "anywhere" }}>Matches: {f.query}</Typography>
                  <Typography sx={{ fontSize: 13, color: t.sub }}>Do this: {describeActions(f.actions, labels)}</Typography>
                </Box>
                <Button size="small" onClick={() => setFilterDlg(f)}>Edit</Button>
                <Button size="small" color="error" onClick={async () => { await mailDeleteFilter(f.id); loadFilters(); notify("Filter deleted"); }}>Delete</Button>
              </Box>
            ))}
            <Typography sx={{ fontWeight: 650, mt: 3, mb: 1 }}>Blocked addresses</Typography>
            <Typography sx={{ fontSize: 13, color: t.sub, mb: 1 }}>Messages from these addresses go to Spam.</Typography>
            {filters.blocked.length === 0 && <Typography sx={{ color: t.sub, fontSize: 14 }}>You haven't blocked anyone.</Typography>}
            <Box sx={{ display: "flex", flexWrap: "wrap", gap: 1 }}>
              {filters.blocked.map((b) => (
                <Chip key={b} label={b} onDelete={async () => { await mailBlock(b, false); loadFilters(); notify(`Unblocked ${b}`); }} />
              ))}
            </Box>
          </>
        )}

        {tab === 3 && (
          <Box sx={{ mt: 2 }}>
            <RadioGroup value={s.vacation?.enabled ? "on" : "off"} onChange={(e) => setV("enabled", e.target.value === "on")}>
              <FormControlLabel value="off" control={<Radio size="small" />} label="Vacation responder off" />
              <FormControlLabel value="on" control={<Radio size="small" />} label="Vacation responder on" />
            </RadioGroup>
            <Box sx={{ display: "flex", gap: 2, flexWrap: "wrap", my: 1.5 }}>
              <TextField size="small" type="date" label="First day" InputLabelProps={{ shrink: true }} value={s.vacation?.start || ""} onChange={(e) => setV("start", e.target.value)} />
              <TextField size="small" type="date" label="Last day (optional)" InputLabelProps={{ shrink: true }} value={s.vacation?.end || ""} onChange={(e) => setV("end", e.target.value)} />
            </Box>
            <TextField size="small" fullWidth label="Subject" value={s.vacation?.subject || ""} onChange={(e) => setV("subject", e.target.value)} sx={{ mb: 1.5 }} />
            <Box sx={{ border: `1px solid ${t.border}`, borderRadius: 2, minHeight: 180, display: "flex", flexDirection: "column" }}>
              <RichEditor html={s.vacation?.body_html || ""} onChange={(v) => setV("body_html", v)} onFiles={() => {}} t={t} minHeight={130} />
            </Box>
            <FormControlLabel sx={{ mt: 1 }} control={<Checkbox size="small" checked={Boolean(s.vacation?.only_contacts)} onChange={(e) => setV("only_contacts", e.target.checked)} />}
              label="Only send a response to people I've emailed" />
            <Typography sx={{ fontSize: 12.5, color: t.sub, mt: 1 }}>Each sender gets the reply at most once every 4 days. Mailing lists and automated mail are skipped.</Typography>
          </Box>
        )}
      </DialogContent>
      {(tab === 0 || tab === 3) && (
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="contained" onClick={save} disabled={busy}>Save changes</Button>
        </DialogActions>
      )}
      <FilterDialog open={Boolean(filterDlg)} onClose={() => setFilterDlg(null)} t={t} labels={labels} initial={filterDlg}
        onSaved={(r) => { loadFilters(); notify(r.applied != null ? `Filter created · applied to ${r.applied} message(s)` : "Filter saved"); }} />
    </Dialog>
  );
}
