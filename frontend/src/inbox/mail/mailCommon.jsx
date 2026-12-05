// src/inbox/mail/mailCommon.jsx — components shared by the mail list, reader and
// composer: the time picker menu and the sandboxed email body.
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, Divider, ListItemIcon, ListItemText,
  Menu, MenuItem, TextField, Typography,
} from "@mui/material";
import { AccessTime as SnoozeIcon, CalendarMonth as CalendarIcon, Image as ImageIcon } from "@mui/icons-material";
import { buildDoc, hasRemoteImages, toLocalInput } from "./mailUtils";

// ── time presets (snooze + schedule send) ────────────────────────────────────
// A menu of presets + "Pick date & time". onPick(date).
export function WhenMenu({ anchorEl, open, onClose, title, presets, onPick, icon = SnoozeIcon }) {
  const [custom, setCustom] = useState(false);
  const [value, setValue] = useState(() => toLocalInput(new Date(Date.now() + 3600e3)));
  const pick = (d) => { onClose(); onPick(d); };
  return (
    <>
      <Menu anchorEl={anchorEl} open={open && !custom} onClose={onClose}>
        <Typography sx={{ px: 2, py: 0.5, fontSize: 13, fontWeight: 650 }}>{title}</Typography>
        <Divider />
        {presets.map((p) => (
          <MenuItem key={p.label} onClick={() => pick(p.when)} sx={{ minWidth: 260 }}>
            <ListItemText primary={p.label} />
            <Typography sx={{ fontSize: 12.5, opacity: 0.7, ml: 2 }}>{p.hint}</Typography>
          </MenuItem>
        ))}
        <Divider />
        <MenuItem onClick={() => setCustom(true)}>
          <ListItemIcon><CalendarIcon fontSize="small" /></ListItemIcon>
          <ListItemText primary="Pick date & time" />
        </MenuItem>
      </Menu>
      <Dialog open={open && custom} onClose={() => { setCustom(false); onClose(); }}>
        <DialogTitle sx={{ display: "flex", alignItems: "center", gap: 1 }}>{React.createElement(icon)} {title}</DialogTitle>
        <DialogContent>
          <TextField type="datetime-local" value={value} onChange={(e) => setValue(e.target.value)}
            inputProps={{ min: toLocalInput(new Date()) }} sx={{ mt: 1, minWidth: 260 }} fullWidth />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => { setCustom(false); onClose(); }}>Cancel</Button>
          <Button variant="contained" onClick={() => { const d = new Date(value); setCustom(false); if (!Number.isNaN(d.getTime())) pick(d); }}>
            Save
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}

// ── HTML body in a locked-down iframe ─────────────────────────────────────────
// No allow-scripts, so allow-same-origin only lets US measure height and print;
// the email itself can run nothing. CSP blocks remote loads until "Show images".
export function HtmlBody({ html, t, alwaysImages, frameRef, extraCss = "" }) {
  const ref = useRef(null);
  const [height, setHeight] = useState(120);
  const [showImages, setShowImages] = useState(Boolean(alwaysImages));
  const remote = useMemo(() => hasRemoteImages(html), [html]);
  const doc = useMemo(() => buildDoc(html, showImages, extraCss), [html, showImages, extraCss]);
  const measure = useCallback(() => {
    const d = ref.current?.contentDocument;
    if (d?.documentElement) setHeight(Math.max(60, d.documentElement.scrollHeight + 2));
  }, []);
  useEffect(() => {
    const timers = [150, 600, 1500, 3000].map((ms) => setTimeout(measure, ms));
    return () => timers.forEach(clearTimeout);
  }, [doc, measure]);
  useEffect(() => { if (frameRef) frameRef.current = ref.current; });

  return (
    <Box>
      {remote && !showImages && (
        <Box sx={{ display: "flex", alignItems: "center", gap: 1, px: 1.5, py: 0.75, mb: 1, borderRadius: 2, bgcolor: t.cardAlt, border: `1px solid ${t.border}` }}>
          <ImageIcon fontSize="small" sx={{ color: t.sub }} />
          <Typography variant="body2" sx={{ color: t.sub, flex: 1 }}>Images are hidden to block tracking.</Typography>
          <Button size="small" onClick={() => setShowImages(true)}>Show images</Button>
        </Box>
      )}
      <Box sx={{ borderRadius: 2, overflow: "hidden", border: `1px solid ${t.border}`, bgcolor: "#fff" }}>
        <iframe ref={ref} title="Email body" srcDoc={doc} onLoad={measure}
          sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox"
          style={{ width: "100%", height, border: 0, display: "block", background: "#fff" }} />
      </Box>
    </Box>
  );
}

