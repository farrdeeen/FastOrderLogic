// src/marketing/AdsTab.jsx
// Campaigns, budget authorisation and performance.
//
// The ROAS card leads with its caveat rather than burying it. Account-level ROAS
// (period revenue ÷ period ad spend) is a real number, but it is not per-campaign
// attribution, and a bare "3.4×" would be read as though it were. The backend
// returns that distinction explicitly; this shows it.
//
// "Approve" on a campaign is a budget authorisation, so it is labelled as one and
// states the daily figure — approving something called "Meta — website purchases"
// without seeing ₹1,500/day is how surprises happen.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Box, Paper, Typography, Stack, Chip, Button, Alert, CircularProgress,
  Table, TableBody, TableCell, TableHead, TableRow, Tooltip, Divider,
  TextField, Collapse,
} from "@mui/material";
import {
  Check as ApproveIcon, Close as RejectIcon, Refresh as RefreshIcon,
  TrendingUp as RoasIcon, CloudSync as SyncIcon,
  Campaign as BriefIcon, ExpandMore as ChevronIcon,
} from "@mui/icons-material";
import ProductPicker from "./ProductPicker";
import CampaignEditor from "./CampaignEditor";
import useMarketingLive from "./useMarketingLive";
import {
  listWork, approveWork, rejectWork, getRoas, refreshInsights, runAgent,
  STATUS_LABELS, statusColor, rupees,
} from "./marketingApi";

export default function AdsTab({ t }) {
  const [rows, setRows] = useState([]);
  const [metrics, setMetrics] = useState([]);
  const [roas, setRoas] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Briefing the Ad Agent: which products to advertise, and any direction.
  const [briefOpen, setBriefOpen] = useState(false);
  const [briefProducts, setBriefProducts] = useState([]);
  const [briefText, setBriefText] = useState("");

  const load = useCallback(async () => {
    try {
      const [campaigns, metricRows, r] = await Promise.all([
        listWork({ kind: "campaign", limit: 100 }),
        listWork({ kind: "metric", limit: 500 }),
        getRoas(30).catch(() => null),
      ]);
      setRows(campaigns.work || []);
      setMetrics(metricRows.work || []);
      setRoas(r);
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load campaigns.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Refresh the moment an agent finishes, instead of waiting for the reader
  // to hit Refresh. Shared socket; falls back to polling.
  useMarketingLive(() => { load(); });

  const act = async (fn, message) => {
    setBusy(true);
    try {
      await fn();
      if (message) setNotice(message);
      await load();
    } catch (err) {
      setError(err?.response?.data?.detail || "That didn't work.");
    } finally {
      setBusy(false);
    }
  };

  // Metric rows are per campaign-day; roll them up for display.
  const perCampaign = useMemo(() => {
    const acc = {};
    for (const row of metrics) {
      const p = row.payload || {};
      const id = p.campaign_id;
      if (!id) continue;
      const e = (acc[id] ||= {
        id, name: p.name || id, platform: p.platform || "",
        spend: 0, impressions: 0, clicks: 0, conversions: 0, days: 0,
      });
      e.spend += Number(p.spend_inr || 0);
      e.impressions += Number(p.impressions || 0);
      e.clicks += Number(p.clicks || 0);
      e.conversions += Number(p.conversions || 0);
      e.days += 1;
    }
    return Object.values(acc).sort((a, b) => b.spend - a.spend);
  }, [metrics]);

  const pending = useMemo(
    () => rows.filter((r) => r.status === "pending_approval"),
    [rows],
  );
  const live = useMemo(
    () => rows.filter((r) => r.status !== "pending_approval"),
    [rows],
  );

  const submitBrief = async () => {
    if (!briefProducts.length) return;
    const instruction =
      briefText.trim() ||
      "Propose an ad campaign for the selected products, with a daily budget you can justify from the numbers.";
    const count = briefProducts.length;
    setBusy(true);
    try {
      await runAgent("ads", instruction, false, briefProducts);
      setBriefProducts([]);
      setBriefText("");
      setBriefOpen(false);
      setNotice(
        `Briefed the Ad Agent on ${count} product${count > 1 ? "s" : ""}. ` +
          "Its proposal will appear below for budget authorisation.",
      );
      await load();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not brief the Ad Agent.");
    } finally {
      setBusy(false);
    }
  };

  if (loading) {
    return <Stack alignItems="center" py={6}><CircularProgress /></Stack>;
  }

  return (
    <Stack spacing={2.5}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}
      {notice && <Alert severity="success" onClose={() => setNotice("")}>{notice}</Alert>}

      {/* ── Brief the Ad Agent ── */}
      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" spacing={1}
               sx={{ cursor: "pointer" }} onClick={() => setBriefOpen((o) => !o)}>
          <BriefIcon fontSize="small" color="primary" />
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography variant="h6" sx={{ fontWeight: 700 }}>
              Advertise specific products
            </Typography>
            <Typography variant="body2" sx={{ color: t.sub }}>
              Choose what to run ads for. Nothing spends until you authorise the
              budget below.
            </Typography>
          </Box>
          {briefProducts.length > 0 && (
            <Chip size="small" color="primary" label={briefProducts.length} />
          )}
          <ChevronIcon
            fontSize="small"
            sx={{
              color: t.sub,
              transform: briefOpen ? "rotate(180deg)" : "none",
              transition: "transform 150ms",
            }}
          />
        </Stack>

        <Collapse in={briefOpen}>
          <Divider sx={{ my: 2 }} />
          <ProductPicker t={t} selected={briefProducts} onChange={setBriefProducts} />
          <TextField
            fullWidth multiline minRows={2} sx={{ mt: 2.5 }}
            label="Budget, audience or objective (optional)"
            value={briefText} onChange={(e) => setBriefText(e.target.value)}
            placeholder="e.g. ₹500/day on Meta, shop owners in Delhi NCR, optimise for leads."
          />
          <Stack direction="row" spacing={1.5} mt={2}>
            <Button variant="contained" startIcon={<BriefIcon />}
                    disabled={busy || briefProducts.length === 0}
                    onClick={submitBrief}>
              {busy ? "Sending…" : "Brief the Ad Agent"}
            </Button>
            {briefProducts.length === 0 && (
              <Typography variant="caption" sx={{ color: t.sub, alignSelf: "center" }}>
                Pick at least one product.
              </Typography>
            )}
          </Stack>
        </Collapse>
      </Paper>

      {/* ── ROAS ── */}
      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" spacing={1.5} mb={2}>
          <RoasIcon color="primary" />
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Return on ad spend — last 30 days
          </Typography>
          <Button size="small" startIcon={<SyncIcon />} disabled={busy}
                  onClick={() => act(() => refreshInsights(7), "Metrics refreshed.")}>
            Pull latest
          </Button>
        </Stack>

        <Stack direction={{ xs: "column", sm: "row" }} spacing={3} mb={1.5}>
          <Box sx={{ flex: 1 }}>
            <Typography variant="caption" sx={{ color: t.sub }}>Ad spend</Typography>
            <Typography variant="h6" sx={{ fontWeight: 700 }}>
              {rupees(roas?.ad_spend_inr)}
            </Typography>
          </Box>
          <Box sx={{ flex: 1 }}>
            <Typography variant="caption" sx={{ color: t.sub }}>Store revenue</Typography>
            <Typography variant="h6" sx={{ fontWeight: 700 }}>
              {rupees(roas?.revenue_inr)}
            </Typography>
          </Box>
          <Box sx={{ flex: 1 }}>
            <Typography variant="caption" sx={{ color: t.sub }}>ROAS</Typography>
            <Typography variant="h6" sx={{ fontWeight: 700 }}>
              {roas?.roas != null ? `${roas.roas}×` : "—"}
            </Typography>
          </Box>
        </Stack>

        {roas?.note && (
          <Alert severity={roas.roas != null ? "warning" : "info"} icon={false}>
            {roas.roas != null && (
              <strong>This is account-level, not per-campaign. </strong>
            )}
            {roas.note}
          </Alert>
        )}
      </Paper>

      {/* ── Budget authorisation ── */}
      {pending.length > 0 && (
        <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
          <Typography variant="h6" sx={{ fontWeight: 700, mb: 0.5 }}>
            Budget authorisation needed
          </Typography>
          <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
            Nothing is created or spent until you approve. Campaigns are also
            created paused, so they still need turning on in Ads Manager.
          </Typography>
          <Stack spacing={1.5}>
            {pending.map((r) => {
              const p = r.payload || {};
              const args = p.arguments || p;
              return (
                <Paper key={r.id} variant="outlined"
                       sx={{ p: 2, borderColor: t.border, bgcolor: t.slot }}>
                  <Stack direction={{ xs: "column", md: "row" }} spacing={1.5}
                         alignItems={{ md: "center" }}>
                    <Box sx={{ flex: 1, minWidth: 0 }}>
                      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                        <Typography sx={{ fontWeight: 700 }}>{r.title}</Typography>
                        <Chip size="small" label={args.platform || "—"} />
                        <Chip size="small" color="warning"
                              label={`${rupees(args.daily_budget_inr)} / day`} />
                      </Stack>
                      <Typography variant="caption" sx={{ color: t.sub, display: "block" }}>
                        {args.objective}
                        {args.audience ? ` · ${args.audience}` : ""}
                      </Typography>
                      {args.rationale && (
                        <Typography variant="body2" sx={{ mt: 0.5 }}>
                          {args.rationale}
                        </Typography>
                      )}
                      {p.draft_reason && (
                        <Typography variant="caption" sx={{ color: t.sub, display: "block", mt: 0.5 }}>
                          {p.draft_reason}
                        </Typography>
                      )}
                    </Box>
                    <Stack direction="row" spacing={1}>
                      <Tooltip title={`Authorise ${rupees(args.daily_budget_inr)} per day`}>
                        <Button size="small" variant="contained" color="success"
                                startIcon={<ApproveIcon />} disabled={busy}
                                onClick={() => act(() => approveWork(r.id),
                                                   "Budget authorised.")}>
                          Authorise budget
                        </Button>
                      </Tooltip>
                      <Button size="small" variant="outlined" color="error"
                              startIcon={<RejectIcon />} disabled={busy}
                              onClick={() => act(() => rejectWork(r.id, "Rejected in Ads"))}>
                        Reject
                      </Button>
                    </Stack>
                  </Stack>

                  {/* "Too expensive" should not cost the whole proposal. The
                      budget, objective and audience are editable here, so a
                      number the admin disagrees with is a correction rather
                      than a rejection and another agent run. */}
                  <CampaignEditor work={r} args={args} t={t} onSaved={load} />
                </Paper>
              );
            })}
          </Stack>
        </Paper>
      )}

      {/* ── Campaigns ── */}
      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" mb={1.5}>
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>Campaigns</Typography>
          <Button size="small" startIcon={<RefreshIcon />} onClick={load}>Refresh</Button>
        </Stack>
        {live.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub }}>
            No campaigns yet. Ask the Ad Agent to propose one.
          </Typography>
        ) : (
          <Stack spacing={1} divider={<Divider flexItem />}>
            {live.map((r) => {
              const p = r.payload || {};
              return (
                <Stack key={r.id} direction="row" spacing={1.5} alignItems="center" py={0.75}>
                  <Chip size="small" color={statusColor(r.status)}
                        label={STATUS_LABELS[r.status] || r.status} sx={{ minWidth: 100 }} />
                  <Box sx={{ flex: 1, minWidth: 0 }}>
                    <Typography variant="body2" sx={{ fontWeight: 600 }}>
                      {r.title}
                    </Typography>
                    <Typography variant="caption" sx={{ color: t.sub }}>
                      {p.platform} · {rupees(p.daily_budget_inr)}/day
                      {p.draft_mode ? " · draft" : ""}
                      {r.external_ref ? ` · ${r.external_ref}` : ""}
                    </Typography>
                  </Box>
                  {p.launch_detail?.status === "PAUSED" && (
                    <Chip size="small" variant="outlined" label="Created paused" />
                  )}
                </Stack>
              );
            })}
          </Stack>
        )}
      </Paper>

      {/* ── Performance ── */}
      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Typography variant="h6" sx={{ fontWeight: 700, mb: 0.5 }}>
          Performance by campaign
        </Typography>
        <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
          Conversions and cost-per-acquisition are the ad platform's own counts,
          not orders confirmed in your database.
        </Typography>
        {perCampaign.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub }}>
            No metrics ingested yet. They arrive daily once an ad account is
            connected and switched to live.
          </Typography>
        ) : (
          <Box sx={{ overflowX: "auto" }}>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Campaign</TableCell>
                  <TableCell align="right">Spend</TableCell>
                  <TableCell align="right">Impressions</TableCell>
                  <TableCell align="right">Clicks</TableCell>
                  <TableCell align="right">CTR</TableCell>
                  <TableCell align="right">CPC</TableCell>
                  <TableCell align="right">Conv.</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {perCampaign.map((c) => (
                  <TableRow key={c.id}>
                    <TableCell>
                      {c.name}
                      <Typography variant="caption" sx={{ color: t.sub, display: "block" }}>
                        {c.platform} · {c.days} day(s)
                      </Typography>
                    </TableCell>
                    <TableCell align="right">{rupees(c.spend)}</TableCell>
                    <TableCell align="right">{c.impressions.toLocaleString("en-IN")}</TableCell>
                    <TableCell align="right">{c.clicks.toLocaleString("en-IN")}</TableCell>
                    <TableCell align="right">
                      {c.impressions ? `${(c.clicks / c.impressions * 100).toFixed(2)}%` : "—"}
                    </TableCell>
                    <TableCell align="right">
                      {c.clicks ? rupees(c.spend / c.clicks) : "—"}
                    </TableCell>
                    <TableCell align="right">{c.conversions || "—"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Box>
        )}
      </Paper>
    </Stack>
  );
}
