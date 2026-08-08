// src/dashboard/IndiaMartSection.jsx
// The IndiaMART lead worklist, hosted on the main dashboard for every user group.
//
// A thin adapter rather than a second copy of the tab. Two things have to be
// supplied that MarketingPage was providing implicitly:
//
//   1. A MUI ThemeProvider. IndiaMartTab is built from MUI components, and the
//      dashboard has none — without a provider MUI falls back to its default
//      LIGHT theme, so in dark mode the tab renders near-white on near-black.
//   2. The `t` colour tokens. These are the dashboard's own CSS variables rather
//      than the marketing page's fixed hex values, so the tab inherits whatever
//      theme the dashboard is in and flips with it for free.
//
// This module is loaded lazily by DashboardPage (React.lazy), which is the whole
// point of it being a separate file: the dashboard is the app's landing page for
// every user, and the tab's code — the worklist, the product picker, the
// marketing API client — has no business being in the bundle of someone who
// never opens it.

import { useMemo } from "react";
import { ThemeProvider } from "@mui/material";
import { makeMarketingMuiTheme } from "../marketing/marketingTheme";
import IndiaMartTab from "../marketing/IndiaMartTab";

// Deliberately CSS variables, not resolved colours: the dashboard already flips
// these on its own theme toggle, so the tab follows without re-rendering on it.
const DASH_TOKENS = {
  text: "var(--dt-text)",
  sub: "var(--dt-text4)",
  border: "var(--dt-border)",
  card: "var(--dt-surface)",
  slot: "var(--dt-surface2)",
};

export default function IndiaMartSection({ dark }) {
  const theme = useMemo(() => makeMarketingMuiTheme(dark), [dark]);
  return (
    <ThemeProvider theme={theme}>
      <IndiaMartTab t={DASH_TOKENS} />
    </ThemeProvider>
  );
}
