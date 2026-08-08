// src/marketing/MarketingPage.jsx
// Super-admin workspace for the marketing agent suite.
//
// This tab used to be "Product Reels" — a single AI-video tool. The reel
// generator is still here, now as the Content Creator's video capability, under
// its own sub-tab. Everything else is new: four agents, one shared AI wallet, one
// connections registry.
//
// Follows the reels page's styling convention: a local ThemeProvider plus a
// `tokens()` object for the handful of colours MUI doesn't cover.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Box, Tabs, Tab, ThemeProvider, createTheme, Stack, Chip, Alert,
} from "@mui/material";
import {
  Groups as TeamIcon, AccountBalanceWallet as WalletIcon,
  Hub as ConnectionsIcon, Movie as MovieIcon, Palette as ContentIcon,
  CalendarMonth as SocialIcon, Campaign as AdsIcon, Edit as ComposeIcon,
  Storefront as IndiamartIcon,
} from "@mui/icons-material";
import { useThemeController } from "../dashboard/theme";
import ProductReelsPage from "../reels/ProductReelsPage";
import OverviewTab from "./OverviewTab";
import WalletTab from "./WalletTab";
import ConnectionsTab from "./ConnectionsTab";
import ContentTab from "./ContentTab";
import SocialTab from "./SocialTab";
import AdsTab from "./AdsTab";
import ComposeTab from "./ComposeTab";
import IndiaMartTab from "./IndiaMartTab";
import useMarketingLive from "./useMarketingLive";
import { getMarketingConfig, listWork, listIndiamartLeads } from "./marketingApi";

const makeMuiTheme = (dark) =>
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

const tokens = (dark) =>
  dark
    ? {
        text: "#e9eef8", sub: "#aab6cf", border: "rgba(148,163,184,0.18)",
        card: "#111a2c", slot: "rgba(148,163,184,0.06)",
      }
    : {
        text: "#1e293b", sub: "#64748b", border: "#e5e7eb",
        card: "#ffffff", slot: "#f8fafc",
      };

const TABS = [
  { id: "overview", label: "Team", icon: <TeamIcon fontSize="small" /> },
  // Second, deliberately: this is the only tab holding work that goes stale on a
  // clock the store does not control. An unanswered enquiry is a lost order.
  { id: "indiamart", label: "IndiaMART", icon: <IndiamartIcon fontSize="small" /> },
  { id: "compose", label: "Compose", icon: <ComposeIcon fontSize="small" /> },
  { id: "content", label: "Content", icon: <ContentIcon fontSize="small" /> },
  { id: "social", label: "Social", icon: <SocialIcon fontSize="small" /> },
  { id: "ads", label: "Ads", icon: <AdsIcon fontSize="small" /> },
  { id: "wallet", label: "AI Wallet", icon: <WalletIcon fontSize="small" /> },
  { id: "connections", label: "Connections", icon: <ConnectionsIcon fontSize="small" /> },
  { id: "reels", label: "Product Reels", icon: <MovieIcon fontSize="small" /> },
];

export default function MarketingPage() {
  const { dark } = useThemeController();
  const theme = useMemo(() => makeMuiTheme(dark), [dark]);
  const t = useMemo(() => tokens(dark), [dark]);

  const [tab, setTab] = useState("overview");
  const [config, setConfig] = useState(null);
  const [pendingCount, setPendingCount] = useState(0);
  const [newLeads, setNewLeads] = useState(0);

  useEffect(() => {
    getMarketingConfig().then(setConfig).catch(() => setConfig(null));
  }, []);

  // Only the approval count, not the whole board — an item nobody notices is an
  // agent that looks broken, so the badge has to stay current even when the
  // reader is on another sub-tab. The 30s timer is now just a backstop: the live
  // subscription below moves it the moment anything is queued for approval.
  const refreshBadge = useCallback(() => {
    listWork({ status: "pending_approval", limit: 1 })
      .then((d) => setPendingCount(d.pending_approval || 0))
      .catch(() => {});
    // Same argument, different queue: an IndiaMART enquiry nobody has touched is
    // the most time-sensitive thing in this workspace, and it arrives while the
    // reader is looking at another tab.
    listIndiamartLeads({ status: "new", limit: 1 })
      .then((d) => setNewLeads((d.counts || {}).new || 0))
      .catch(() => {});
  }, []);

  useEffect(() => {
    refreshBadge();
    const id = setInterval(refreshBadge, 30000);
    return () => clearInterval(id);
  }, [refreshBadge, tab]);

  useMarketingLive(refreshBadge);

  return (
    <ThemeProvider theme={theme}>
      {/* Full bleed. The 1180px cap left a wide screen with empty gutters either
          side, which the constellation felt worst — it is a horizontal scene and
          was being squeezed into the middle of the display. */}
      <Box sx={{ width: "100%", maxWidth: "100%", mx: "auto", color: t.text,
                 px: { xs: 0, sm: 0.5 } }}>
        {config && !config.openrouter_configured && (
          <Alert severity="error" sx={{ mb: 2 }}>
            <strong>OPENROUTER_API_KEY is not set on the server.</strong> No agent
            can run until it is.
          </Alert>
        )}

        <Tabs
          value={tab}
          onChange={(_, v) => setTab(v)}
          variant="scrollable"
          scrollButtons="auto"
          sx={{ borderBottom: 1, borderColor: t.border, mb: 2.5 }}
        >
          {TABS.map((x) => (
            <Tab
              key={x.id}
              value={x.id}
              iconPosition="start"
              icon={x.icon}
              label={
                (x.id === "overview" && pendingCount > 0) ||
                (x.id === "indiamart" && newLeads > 0) ? (
                  <Stack direction="row" spacing={1} alignItems="center">
                    <span>{x.label}</span>
                    <Chip size="small" color="warning"
                          label={x.id === "overview" ? pendingCount : newLeads} />
                  </Stack>
                ) : (
                  x.label
                )
              }
              sx={{ minHeight: 48, textTransform: "none", fontWeight: 600 }}
            />
          ))}
        </Tabs>

        {tab === "overview" && <OverviewTab t={t} />}
        {tab === "indiamart" && <IndiaMartTab t={t} />}
        {tab === "compose" && <ComposeTab t={t} />}
        {tab === "content" && <ContentTab t={t} config={config} />}
        {tab === "social" && <SocialTab t={t} />}
        {tab === "ads" && <AdsTab t={t} />}
        {tab === "wallet" && <WalletTab t={t} />}
        {tab === "connections" && <ConnectionsTab t={t} />}
        {/* The original AI-video tool, unchanged — it brings its own ThemeProvider. */}
        {tab === "reels" && <ProductReelsPage />}
      </Box>
    </ThemeProvider>
  );
}
