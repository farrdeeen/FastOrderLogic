// src/marketing/AdMetricsStrip.jsx
// Meta and Google account performance, on the Team tab.
//
// This is the Ad Agent's evidence made visible. The agent reads the same numbers
// through get_ad_account_metrics before it proposes a budget; showing them here
// means a human authorising ₹X/day can see the CPM that figure was reasoned from
// rather than taking the proposal on trust.
//
// Account-level, not per-campaign: it covers everything ever run on the account,
// which is the only data that exists before the first campaign of ours launches
// — and that is exactly when a budget is hardest to justify.
//
// A platform that is missing or not live is shown SAYING so rather than omitted.
// "Google is not connected" and "Google spent nothing" look identical if the
// absent one is dropped, and they need different actions from the reader.

import { useCallback, useEffect, useState } from "react";
import {
  Box, Paper, Stack, Typography, Chip, CircularProgress, Tooltip, Button,
  Divider, Alert,
} from "@mui/material";
import {
  Insights as MetricsIcon, Refresh as RefreshIcon,
} from "@mui/icons-material";
import { getAdMetrics } from "./marketingApi";

const PLATFORM_LABEL = { meta: "Meta", google: "Google" };

// value === null means "not computable from what we have" (no impressions to
// divide by, say). That is different from zero and must not render as "₹0.00".
function Metric({ label, value, hint, t }) {
  const shown = value === null || value === undefined ? "—" : value;
  return (
    <Tooltip title={hint || ""}>
      <Box sx={{ minWidth: 92 }}>
        <Typography variant="caption" sx={{ color: t.sub, display: "block" }}>
          {label}
        </Typography>
        <Typography sx={{ fontWeight: 700, fontSize: 17, lineHeight: 1.3 }}>
          {shown}
        </Typography>
      </Box>
    </Tooltip>
  );
}

const rupees = (v) =>
  v === null || v === undefined ? null : `₹${Number(v).toLocaleString("en-IN")}`;
const count = (v) =>
  v === null || v === undefined ? null : Number(v).toLocaleString("en-IN");
const pct = (v) => (v === null || v === undefined ? null : `${v}%`);

export default function AdMetricsStrip({ t, days = 30 }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await getAdMetrics(days));
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not read ad metrics.");
    } finally {
      setLoading(false);
    }
  }, [days]);

  useEffect(() => {
    load();
  }, [load]);

  const combined = data?.combined || {};

  return (
    <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
      <Stack direction="row" alignItems="center" spacing={1} mb={0.5}>
        <MetricsIcon fontSize="small" color="primary" />
        <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
          Ad performance · last {days} days
        </Typography>
        <Button size="small" startIcon={<RefreshIcon />} onClick={load}
                disabled={loading}>
          Refresh
        </Button>
      </Stack>
      <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
        Account-level figures from Meta and Google — everything run on those
        accounts, not just campaigns these agents created. This is what the Ad
        Agent designs a budget against.
      </Typography>

      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}

      {loading && !data ? (
        <Stack alignItems="center" py={3}><CircularProgress size={26} /></Stack>
      ) : (
        <>
          {data?.has_data ? (
            <Stack direction="row" spacing={3} flexWrap="wrap" useFlexGap mb={2}>
              <Metric t={t} label="Spend" value={rupees(combined.spend_inr)}
                      hint="Total across every live ad account in the window" />
              <Metric t={t} label="Impressions" value={count(combined.impressions)}
                      hint="Times an ad was shown" />
              <Metric t={t} label="Clicks" value={count(combined.clicks)} />
              <Metric t={t} label="CTR" value={pct(combined.ctr_pct)}
                      hint="Clicks ÷ impressions" />
              <Metric t={t} label="CPC" value={rupees(combined.cpc_inr)}
                      hint="What one click costs" />
              <Metric t={t} label="CPM" value={rupees(combined.cpm_inr)}
                      hint="Cost per 1,000 impressions — turns a budget into an expected audience size" />
              <Metric t={t} label="Conversions" value={count(combined.conversions)}
                      hint="The platform's own count, not orders confirmed in our database" />
            </Stack>
          ) : (
            <Alert severity="info" sx={{ mb: 2 }}>
              Nothing has been spent on either platform in this window, so there
              are no benchmarks yet. The Ad Agent is told to say so rather than
              invent a CPM.
            </Alert>
          )}

          <Divider sx={{ mb: 1.5 }} />

          <Stack spacing={1}>
            {(data?.platforms || []).map((p, i) => (
              <Stack key={`${p.platform}-${i}`} direction="row" spacing={1.5}
                     alignItems="center" flexWrap="wrap" useFlexGap>
                <Typography sx={{ fontWeight: 600, minWidth: 62 }}>
                  {PLATFORM_LABEL[p.platform] || p.platform}
                </Typography>
                {!p.connected ? (
                  <Chip size="small" variant="outlined" label="not connected" />
                ) : !p.live ? (
                  <Chip size="small" color="warning" variant="outlined"
                        label="connected, not live" />
                ) : (
                  <Chip size="small" color="success" variant="outlined" label="live" />
                )}
                {p.live && p.impressions !== undefined && (
                  <Typography variant="body2" sx={{ color: t.sub }}>
                    {rupees(p.spend_inr)} · {count(p.impressions)} impressions
                    {p.reach ? ` · ${count(p.reach)} reached` : ""}
                    {p.cpm_inr ? ` · ${rupees(p.cpm_inr)} CPM` : ""}
                    {p.ctr_pct ? ` · ${pct(p.ctr_pct)} CTR` : ""}
                  </Typography>
                )}
                {p.note && (
                  <Typography variant="caption" sx={{ color: t.sub }}>
                    {p.note}
                  </Typography>
                )}
              </Stack>
            ))}
          </Stack>
        </>
      )}
    </Paper>
  );
}
