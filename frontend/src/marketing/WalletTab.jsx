// src/marketing/WalletTab.jsx
// The single AI wallet: what every agent, the chat bot and the reel pipeline have
// spent, against one ceiling with one kill switch.
//
// Before this existed the app had two disconnected spend systems sharing one
// OpenRouter key, so neither ceiling was a real ceiling. This screen is the whole
// point of unifying them, so it shows the breakdown by spender explicitly.

import { useCallback, useEffect, useState } from "react";
import {
  Box, Paper, Typography, Stack, LinearProgress, TextField, Button, Alert,
  Switch, FormControlLabel, Chip, Divider, Table, TableBody, TableCell,
  TableHead, TableRow, InputAdornment, CircularProgress,
} from "@mui/material";
import {
  AccountBalanceWallet as WalletIcon, PowerSettingsNew as PowerIcon,
  Refresh as RefreshIcon,
} from "@mui/icons-material";
import { getWallet, updateWallet, rupees } from "./marketingApi";
import useMarketingLive from "./useMarketingLive";

const SPENDER_LABELS = {
  manager: "Top Manager",
  social: "Social Media Manager",
  content: "Content Creator",
  ads: "Ad Agent",
  chat: "Aria (WhatsApp chat)",
  reels: "Product Reels",
};

const KIND_LABELS = {
  llm: "Text",
  image: "Image",
  video: "Video",
  tts: "Voice",
  ads_spend: "Ad spend",
};

export default function WalletTab({ t }) {
  const [data, setData] = useState(null);
  const [ceiling, setCeiling] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    try {
      const w = await getWallet(30);
      setData(w);
      setCeiling(String(w.ceiling_inr ?? ""));
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load the wallet.");
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Refresh the moment an agent finishes, instead of waiting for the reader
  // to hit Refresh. Shared socket; falls back to polling.
  useMarketingLive(() => { load(); });

  const patch = async (body, message) => {
    setBusy(true);
    setNotice("");
    try {
      const w = await updateWallet(body);
      setData(w);
      setCeiling(String(w.ceiling_inr ?? ""));
      if (message) setNotice(message);
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not update the wallet.");
    } finally {
      setBusy(false);
    }
  };

  if (!data) {
    return (
      <Stack alignItems="center" py={6}>
        {error ? <Alert severity="error">{error}</Alert> : <CircularProgress />}
      </Stack>
    );
  }

  const pct = data.used_pct ?? 0;
  const overAlert = pct >= (data.policy?.alert_at_pct ?? 80);

  return (
    <Stack spacing={2.5}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}
      {notice && <Alert severity="success" onClose={() => setNotice("")}>{notice}</Alert>}

      {data.halted && (
        <Alert severity="error" icon={<PowerIcon />}>
          <strong>Spending is stopped.</strong>{" "}
          {data.halt_reason || "The kill switch is engaged."} No agent, chat reply
          or reel will make a paid call until you switch it back on.
        </Alert>
      )}

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" spacing={1.5} mb={2}>
          <WalletIcon color="primary" />
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Shared AI wallet
          </Typography>
          <Button size="small" startIcon={<RefreshIcon />} onClick={load}>
            Refresh
          </Button>
        </Stack>

        <Stack direction={{ xs: "column", sm: "row" }} spacing={3} mb={2}>
          {[
            ["Spent today", rupees(data.spend.today_inr)],
            ["Last 30 days", rupees(data.spend.period_inr)],
            ["All time", rupees(data.spend.total_inr)],
            ["Remaining", data.remaining_inr == null ? "No ceiling" : rupees(data.remaining_inr)],
          ].map(([label, value]) => (
            <Box key={label} sx={{ flex: 1 }}>
              <Typography variant="caption" sx={{ color: t.sub }}>{label}</Typography>
              <Typography variant="h6" sx={{ fontWeight: 700 }}>{value}</Typography>
            </Box>
          ))}
        </Stack>

        {data.ceiling_inr > 0 && (
          <Box mb={2}>
            <Stack direction="row" justifyContent="space-between" mb={0.5}>
              <Typography variant="caption" sx={{ color: t.sub }}>
                {pct?.toFixed(1)}% of {rupees(data.ceiling_inr)}
              </Typography>
              {overAlert && !data.halted && (
                <Chip size="small" color="warning" label="Approaching the ceiling" />
              )}
            </Stack>
            <LinearProgress
              variant="determinate"
              value={Math.min(100, pct || 0)}
              color={data.halted ? "error" : overAlert ? "warning" : "primary"}
              sx={{ height: 8, borderRadius: 4 }}
            />
          </Box>
        )}

        <Divider sx={{ my: 2 }} />

        <Stack direction={{ xs: "column", sm: "row" }} spacing={2} alignItems="flex-start">
          <TextField
            size="small" type="number" label="Ceiling"
            value={ceiling} onChange={(e) => setCeiling(e.target.value)}
            InputProps={{ startAdornment: <InputAdornment position="start">₹</InputAdornment> }}
            helperText="Reaching this stops all AI spend automatically. 0 = no ceiling."
          />
          <Button
            variant="outlined" disabled={busy} sx={{ mt: 0.5 }}
            onClick={() => patch({ ceiling_inr: Number(ceiling) }, "Ceiling updated.")}
          >
            Save ceiling
          </Button>
          <Box sx={{ flex: 1 }} />
          <FormControlLabel
            sx={{ mt: 0.5 }}
            control={
              <Switch
                color="error"
                checked={!!data.halted}
                disabled={busy}
                onChange={(e) =>
                  patch(
                    { kill_switch: e.target.checked },
                    e.target.checked ? "All AI spending stopped." : "Spending resumed.",
                  )
                }
              />
            }
            label={data.halted ? "Stopped" : "Stop all AI spending"}
          />
        </Stack>
      </Paper>

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 700, mb: 0.5 }}>
          Where it went — last 30 days
        </Typography>
        <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
          Chat and reel spend appear here too. One key funds all of it, so one
          ceiling governs all of it.
        </Typography>
        {data.by_agent?.length ? (
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>Spender</TableCell>
                <TableCell>Type</TableCell>
                <TableCell align="right">Calls</TableCell>
                <TableCell align="right">Tokens</TableCell>
                <TableCell align="right">Cost</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {data.by_agent.map((row, i) => (
                <TableRow key={`${row.agent}-${row.kind}-${i}`}>
                  <TableCell>{SPENDER_LABELS[row.agent] || row.agent}</TableCell>
                  <TableCell>
                    <Chip size="small" label={KIND_LABELS[row.kind] || row.kind} />
                  </TableCell>
                  <TableCell align="right">{row.events}</TableCell>
                  <TableCell align="right">
                    {row.tokens_in + row.tokens_out
                      ? (row.tokens_in + row.tokens_out).toLocaleString("en-IN")
                      : "—"}
                  </TableCell>
                  <TableCell align="right">{rupees(row.cost_inr)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <Typography variant="body2" sx={{ color: t.sub }}>
            Nothing spent yet in this window.
          </Typography>
        )}
      </Paper>
    </Stack>
  );
}
