// src/marketing/marketingTheme.js
// The MUI theme the marketing components render against.
//
// Pulled out of MarketingPage once the IndiaMART tab gained a second home on the
// main dashboard. Both hosts have to hand it the same palette or the tab looks
// like a different application depending on which door you came through — and a
// copied theme object would drift the first time either side is touched.

import { createTheme } from "@mui/material";

export const makeMarketingMuiTheme = (dark) =>
  createTheme(
    dark
      ? {
          palette: {
            mode: "dark",
            background: { default: "#0a0f1e", paper: "#111a2c" },
            text: { primary: "#e9eef8", secondary: "#aab6cf" },
            primary: { main: "#818cf8" },
            success: { main: "#34d399" },
            warning: { main: "#fbbf24" },
            error: { main: "#fb7185" },
          },
          components: {
            MuiPaper: { styleOverrides: { root: { backgroundImage: "none" } } },
          },
        }
      : {},
  );

// The non-MUI colours the tabs take as a `t` prop.
export const marketingTokens = (dark) =>
  dark
    ? {
        text: "#e9eef8", sub: "#aab6cf", border: "rgba(148,163,184,0.18)",
        card: "#111a2c", slot: "rgba(148,163,184,0.06)",
      }
    : {
        text: "#1e293b", sub: "#64748b", border: "#e5e7eb",
        card: "#ffffff", slot: "#f8fafc",
      };
