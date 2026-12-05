// src/inbox/InboxPage.jsx
// Super-admin Inbox: sales@ mail on the left, the official WhatsApp number on
// the right. Desktop = draggable split (position remembered); phone = tabs.
// Both panes stay mounted on mobile so switching tabs keeps the open message /
// chat and the draft being typed.
//
// Theme: the Calling module's palette (one light/dark ramp for the app's
// hand-styled modules) via the shared useThemeController store.

import React, { useCallback, useMemo, useRef, useState } from "react";
import { Badge, Box, Tab, Tabs, ThemeProvider, useMediaQuery } from "@mui/material";
import { MailOutline as MailIcon, WhatsApp as WhatsAppIcon } from "@mui/icons-material";
import { useThemeController } from "../dashboard/theme";
import { callTokens, makeCallingTheme } from "../calling/callingTheme";
import MailPane from "./mail/MailPane";
import WhatsAppPane from "./WhatsAppPane";

const SPLIT_KEY = "fol_inbox_split";
const MIN_PCT = 28;
const MAX_PCT = 75;
const clamp = (v) => Math.min(MAX_PCT, Math.max(MIN_PCT, v));
const readSplit = () => {
  const v = Number(localStorage.getItem(SPLIT_KEY));
  return Number.isFinite(v) && v > 0 ? clamp(v) : 58;
};

export default function InboxPage() {
  const { dark } = useThemeController();
  const theme = useMemo(() => makeCallingTheme(dark), [dark]);
  const t = useMemo(() => callTokens(dark), [dark]);
  const isMobile = useMediaQuery("(max-width:768px)");
  const [tab, setTab] = useState(0);
  const [split, setSplit] = useState(readSplit);
  const [dragging, setDragging] = useState(false);
  const [mailUnread, setMailUnread] = useState(0);
  const [waUnread, setWaUnread] = useState(0);
  const boxRef = useRef(null);
  // A ref as well as state: the first pointermove can land before React has
  // re-rendered with dragging=true, and a fast flick would then be ignored.
  const dragRef = useRef(false);
  const splitRef = useRef(split);
  const onMailUnread = useCallback((n) => setMailUnread(n), []);
  const onWaUnread = useCallback((n) => setWaUnread(n), []);

  const save = (v) => {
    splitRef.current = v;
    setSplit(v);
    try {
      localStorage.setItem(SPLIT_KEY, String(Math.round(v)));
    } catch {
      /* private mode */
    }
  };

  const onPointerDown = (e) => {
    e.preventDefault();
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      /* synthetic or already-released pointer */
    }
    dragRef.current = true;
    setDragging(true);
  };
  const onPointerMove = (e) => {
    if (!dragRef.current || !boxRef.current) return;
    const r = boxRef.current.getBoundingClientRect();
    splitRef.current = clamp(((e.clientX - r.left) / r.width) * 100);
    setSplit(splitRef.current);
  };
  const onPointerUp = (e) => {
    if (!dragRef.current) return;
    dragRef.current = false;
    try {
      e.currentTarget.releasePointerCapture?.(e.pointerId);
    } catch {
      /* not captured */
    }
    setDragging(false);
    save(splitRef.current);
  };
  const onKeyDown = (e) => {
    if (e.key === "ArrowLeft") save(clamp(split - 3));
    if (e.key === "ArrowRight") save(clamp(split + 3));
  };

  const card = {
    bgcolor: t.card, border: `1px solid ${t.border}`, borderRadius: 3, overflow: "hidden",
    minHeight: 0, minWidth: 0, colorScheme: t.scheme, boxShadow: dark ? "none" : "0 1px 3px rgba(15,23,42,0.06)",
  };

  const mail = <MailPane t={t} isMobile={isMobile} onUnread={onMailUnread} />;
  const wa = <WhatsAppPane t={t} dark={dark} onUnread={onWaUnread} />;

  return (
    <ThemeProvider theme={theme}>
      {isMobile ? (
        <Box sx={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0, width: "100%", gap: 1 }}>
          <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="fullWidth"
            sx={{ minHeight: 44, flexShrink: 0, bgcolor: t.card, border: `1px solid ${t.border}`, borderRadius: 3,
              "& .MuiTab-root": { minHeight: 44, textTransform: "none", fontWeight: 650 } }}>
            <Tab icon={<Badge color="primary" badgeContent={mailUnread} max={99}><MailIcon /></Badge>} iconPosition="start" label="Mail" />
            <Tab icon={<Badge color="success" badgeContent={waUnread} max={99}><WhatsAppIcon /></Badge>} iconPosition="start" label="WhatsApp" />
          </Tabs>
          <Box sx={{ ...card, flex: 1, display: tab === 0 ? "flex" : "none", flexDirection: "column" }}>{mail}</Box>
          <Box sx={{ ...card, flex: 1, display: tab === 1 ? "flex" : "none", flexDirection: "column" }}>{wa}</Box>
        </Box>
      ) : (
        <Box ref={boxRef} sx={{ display: "flex", flex: 1, minHeight: 0, width: "100%", userSelect: dragging ? "none" : "auto" }}>
          <Box sx={{ ...card, width: `${split}%`, flexShrink: 0, display: "flex", flexDirection: "column" }}>{mail}</Box>
          <Box
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize mail and WhatsApp panes"
            aria-valuenow={Math.round(split)}
            aria-valuemin={MIN_PCT}
            aria-valuemax={MAX_PCT}
            tabIndex={0}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerCancel={onPointerUp}
            onKeyDown={onKeyDown}
            onDoubleClick={() => save(58)}
            title="Drag to resize · double-click to reset"
            sx={{
              width: 12, flexShrink: 0, cursor: "col-resize", display: "flex", alignItems: "center", justifyContent: "center",
              touchAction: "none", outline: "none",
              "&::after": { content: '""', width: 4, height: 44, borderRadius: 2, bgcolor: dragging ? t.accent : t.borderStrong, transition: "background-color .15s, height .15s" },
              "&:hover::after, &:focus-visible::after": { bgcolor: t.accent, height: 64 },
            }}
          />
          <Box sx={{ ...card, flex: 1, display: "flex", flexDirection: "column" }}>{wa}</Box>
          {/* While dragging, iframes (email bodies) would swallow pointer events. */}
          {dragging && <Box sx={{ position: "fixed", inset: 0, zIndex: 2000, cursor: "col-resize" }} />}
        </Box>
      )}
    </ThemeProvider>
  );
}
