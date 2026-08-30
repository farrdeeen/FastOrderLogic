// src/calling/callingTheme.js
// One palette for everything the Calling module draws.
//
// It lives in its own file because the sitewide ring bar is mounted in App.jsx,
// outside CallingPage's provider — two components, one look. A copied colour ramp
// drifts the first time either side is touched.
//
// Same shape as marketing/marketingTheme.js: a MUI theme for the components plus
// a plain token object for the hand-styled parts.

import { createTheme } from "@mui/material";

export const callTokens = (dark) =>
  dark
    ? {
        bg: "#070b16",
        card: "#0e1526",
        cardAlt: "#131c31",
        border: "rgba(148,163,184,0.16)",
        borderStrong: "rgba(148,163,184,0.34)",
        text: "#e8eefb",
        sub: "#93a3c0",
        faint: "#6b7c99",
        accent: "#7c8cff",
        accentSoft: "rgba(124,140,255,0.15)",
        ok: "#2dd4a0",
        okSoft: "rgba(45,212,160,0.15)",
        danger: "#fb6f8a",
        dangerSoft: "rgba(251,111,138,0.15)",
        warn: "#f7b955",
        warnSoft: "rgba(247,185,85,0.15)",
        scheme: "dark",
        shadow: "0 24px 64px rgba(0,0,0,0.62)",
        glow: "0 0 0 1px rgba(124,140,255,0.35), 0 18px 46px rgba(124,140,255,0.22)",
        bubbleAi: "rgba(124,140,255,0.14)",
        bubbleCustomer: "rgba(148,163,184,0.11)",
        bubbleStaff: "rgba(45,212,160,0.14)",
      }
    : {
        bg: "#f7f6f3",
        card: "#ffffff",
        cardAlt: "#f5f7fb",
        border: "#e5e8ef",
        borderStrong: "#c9d2e0",
        text: "#121a2b",
        sub: "#5a6a86",
        faint: "#93a1b7",
        accent: "#4f46e5",
        accentSoft: "rgba(79,70,229,0.09)",
        ok: "#0e9d76",
        okSoft: "rgba(14,157,118,0.10)",
        danger: "#e11d48",
        dangerSoft: "rgba(225,29,72,0.09)",
        warn: "#b45309",
        warnSoft: "rgba(180,83,9,0.10)",
        scheme: "light",
        shadow: "0 20px 52px rgba(15,23,42,0.14)",
        glow: "0 0 0 1px rgba(79,70,229,0.25), 0 18px 44px rgba(79,70,229,0.18)",
        bubbleAi: "rgba(79,70,229,0.08)",
        bubbleCustomer: "rgba(100,116,139,0.10)",
        bubbleStaff: "rgba(14,157,118,0.10)",
      };

export const makeCallingTheme = (dark) => {
  const t = callTokens(dark);
  return createTheme({
    palette: {
      mode: dark ? "dark" : "light",
      background: { default: t.bg, paper: t.card },
      text: { primary: t.text, secondary: t.sub },
      divider: t.border,
      primary: { main: t.accent },
      secondary: { main: t.ok },
      success: { main: t.ok },
      error: { main: t.danger },
      warning: { main: t.warn },
      info: { main: t.accent },
    },
    shape: { borderRadius: 14 },
    typography: {
      fontFamily: '"IBM Plex Sans", system-ui, -apple-system, "Segoe UI", sans-serif',
      button: { textTransform: "none", fontWeight: 650 },
    },
    components: {
      MuiPaper: { styleOverrides: { root: { backgroundImage: "none" } } },
      MuiButton: {
        defaultProps: { disableElevation: true },
        styleOverrides: { root: { borderRadius: 10 } },
      },
      MuiChip: { styleOverrides: { root: { fontWeight: 600 } } },
      MuiOutlinedInput: { styleOverrides: { root: { borderRadius: 10 } } },
      MuiAlert: { styleOverrides: { root: { borderRadius: 12 } } },
      MuiTooltip: { defaultProps: { arrow: true } },
    },
  });
};
