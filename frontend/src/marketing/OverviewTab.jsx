// src/marketing/OverviewTab.jsx
// The team at a glance: four agent cards, the approval queue, and the Top
// Manager's latest report.
//
// The approval queue is deliberately the first thing under the agents: when an
// agent is set to "needs approval", its work stops here, and an item nobody
// notices is an agent that appears broken.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Box, Paper, Typography, Stack, Button, Chip, Alert, CircularProgress,
  Divider, TextField, Dialog, DialogTitle, DialogContent, DialogActions,
  Tooltip, IconButton,
} from "@mui/material";
import {
  Settings as SettingsIcon, PlayArrow as RunIcon, Refresh as RefreshIcon,
  Check as ApproveIcon, Close as RejectIcon, Bolt as BoltIcon,
  GppGood as ShieldIcon, PowerSettingsNew as OffIcon,
  Visibility as PreviewIcon, SensorsOutlined as LiveIcon,
} from "@mui/icons-material";
import { useThemeController } from "../dashboard/theme";
import AgentSettingsDrawer from "./AgentSettingsDrawer";
import ProductPicker from "./ProductPicker";
import PostPreviewDialog from "./PostPreviewDialog";
import AgentConstellation from "./AgentConstellation";
import useMarketingLive from "./useMarketingLive";
import {
  listAgents, listWork, approveWork, rejectWork, runAgent, runDailyReview,
  AUTONOMY_LABELS, STATUS_LABELS, KIND_LABELS, statusColor, rupees,
} from "./marketingApi";

// Must match AGENT_COLOR in AgentConstellation.jsx — the legend below the scene
// is only useful if the dots are the same colours as the nodes.
const AGENT_DOT = {
  manager: "#8b5cf6",
  social: "#38bdf8",
  content: "#f59e0b",
  ads: "#f43f5e",
};

const AUTONOMY_CHIP = {
  approve: { color: "info", icon: <ShieldIcon sx={{ fontSize: 14 }} /> },
  auto: { color: "warning", icon: <BoltIcon sx={{ fontSize: 14 }} /> },
  off: { color: "default", icon: <OffIcon sx={{ fontSize: 14 }} /> },
};

export default function OverviewTab({ t }) {
  const { dark } = useThemeController();
  const [agents, setAgents] = useState([]);
  const [work, setWork] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [editing, setEditing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [askAgent, setAskAgent] = useState(null);
  const [instruction, setInstruction] = useState("");
  const [taskProducts, setTaskProducts] = useState([]);
  const [preview, setPreview] = useState(null);

  const load = useCallback(async () => {
    try {
      const [a, w] = await Promise.all([listAgents(), listWork({ limit: 100 })]);
      setAgents(a);
      setWork(w.work || []);
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load the marketing team.");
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

  const pending = useMemo(
    () => work.filter((w) => w.status === "pending_approval"),
    [work],
  );
  const reports = useMemo(
    () => work.filter((w) => w.kind === "report").slice(0, 3),
    [work],
  );
  const recent = useMemo(
    () => work.filter((w) => w.status !== "pending_approval").slice(0, 12),
    [work],
  );

  const act = async (fn, message) => {
    setBusy(true);
    try {
      await fn();
      setNotice(message);
      await load();
    } catch (err) {
      setError(err?.response?.data?.detail || "That didn't work.");
    } finally {
      setBusy(false);
    }
  };

  const openTaskDialog = (agent) => {
    setAskAgent(agent);
    setInstruction("");
    setTaskProducts([]);
  };

  const submitInstruction = async () => {
    if (!instruction.trim()) return;
    const agentId = askAgent.id;
    const text = instruction;
    const productIds = taskProducts;
    setAskAgent(null);
    setInstruction("");
    setTaskProducts([]);
    await act(
      () => runAgent(agentId, text, false, productIds),
      productIds.length
        ? `Queued with ${productIds.length} product${productIds.length > 1 ? "s" : ""}. The agent will pick it up within a minute.`
        : "Queued. The agent will pick it up within a minute.",
    );
  };

  if (loading) {
    return <Stack alignItems="center" py={6}><CircularProgress /></Stack>;
  }

  return (
    <Stack spacing={2.5}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}
      {notice && <Alert severity="success" onClose={() => setNotice("")}>{notice}</Alert>}

      {/* ── The team ── */}
      <Box>
        <Stack direction="row" alignItems="center" mb={1.5}>
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Your marketing team
          </Typography>
          <Chip size="small" variant="outlined" icon={<LiveIcon sx={{ fontSize: 14 }} />}
                label="Live" sx={{ mr: 1 }} />
          <Button size="small" startIcon={<RefreshIcon />} onClick={load}>Refresh</Button>
        </Stack>

        {/* The constellation carries the relationships the cards below cannot:
            who delegates to whom, and who is working right now. The cards stay
            because they carry the words — this is the picture, not a replacement. */}
        <Paper variant="outlined" sx={{
          mb: 2, borderColor: t.border, overflow: "hidden",
          background: dark
            ? "radial-gradient(120% 120% at 50% 0%, #16203a 0%, #0a0f1e 70%)"
            : "radial-gradient(120% 120% at 50% 0%, #f4f7ff 0%, #ffffff 70%)",
        }}>
          <AgentConstellation agents={agents} work={work} dark={dark} height={280} />
          <Stack direction="row" spacing={2} flexWrap="wrap" useFlexGap
                 sx={{ px: 2, pb: 1.5, mt: -1 }}>
            {agents.map((a) => (
              <Stack key={a.id} direction="row" spacing={0.75} alignItems="center">
                <Box sx={{
                  width: 9, height: 9, borderRadius: "50%",
                  bgcolor: AGENT_DOT[a.id] || "#94a3b8",
                  opacity: a.enabled ? 1 : 0.35,
                }} />
                <Typography variant="caption" sx={{ color: t.sub }}>
                  {a.name}
                </Typography>
              </Stack>
            ))}
          </Stack>
        </Paper>
        <Box sx={{
          display: "grid", gap: 2,
          gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr", lg: "repeat(4, 1fr)" },
        }}>
          {agents.map((a) => {
            const chip = AUTONOMY_CHIP[a.autonomy] || AUTONOMY_CHIP.approve;
            const queued = work.filter(
              (w) => w.agent === a.id && ["queued", "running", "scheduled"].includes(w.status),
            ).length;
            return (
              <Paper key={a.id} variant="outlined"
                     sx={{ p: 2, borderColor: t.border, bgcolor: t.card,
                           opacity: a.enabled ? 1 : 0.6 }}>
                <Stack direction="row" alignItems="flex-start" spacing={1}>
                  <Typography sx={{ fontSize: 26, lineHeight: 1 }}>{a.emoji}</Typography>
                  <Box sx={{ flex: 1, minWidth: 0 }}>
                    <Typography sx={{ fontWeight: 700 }}>{a.name}</Typography>
                    <Typography variant="caption" sx={{ color: t.sub }}>
                      {a.summary}
                    </Typography>
                  </Box>
                  <IconButton size="small" onClick={() => setEditing(a)}>
                    <SettingsIcon fontSize="small" />
                  </IconButton>
                </Stack>

                <Stack direction="row" spacing={0.75} mt={1.5} flexWrap="wrap" useFlexGap>
                  <Chip size="small" color={chip.color} icon={chip.icon}
                        label={AUTONOMY_LABELS[a.autonomy]} />
                  {queued > 0 && <Chip size="small" label={`${queued} in progress`} />}
                </Stack>

                <Tooltip title={a.model}>
                  <Typography variant="caption"
                              sx={{ color: t.sub, display: "block", mt: 1,
                                    overflow: "hidden", textOverflow: "ellipsis",
                                    whiteSpace: "nowrap" }}>
                    {a.model}
                  </Typography>
                </Tooltip>

                <Button fullWidth size="small" variant="outlined" sx={{ mt: 1.5 }}
                        startIcon={<RunIcon />} disabled={!a.enabled || busy}
                        onClick={() => openTaskDialog(a)}>
                  Give it a task
                </Button>
              </Paper>
            );
          })}
        </Box>
      </Box>

      {/* ── Approval queue ── */}
      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" spacing={1} mb={1}>
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Waiting for you
          </Typography>
          {pending.length > 0 && (
            <Chip size="small" color="warning" label={`${pending.length} to review`} />
          )}
        </Stack>
        {pending.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub }}>
            Nothing needs your sign-off right now.
          </Typography>
        ) : (
          <Stack spacing={1.5} mt={1}>
            {pending.map((w) => (
              <Paper key={w.id} variant="outlined"
                     sx={{ p: 2, borderColor: t.border, bgcolor: t.slot }}>
                <Stack direction={{ xs: "column", md: "row" }} spacing={1.5}
                       alignItems={{ md: "center" }}>
                  <Box sx={{ flex: 1, minWidth: 0 }}>
                    <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                      <Chip size="small" label={KIND_LABELS[w.kind] || w.kind} />
                      <Typography sx={{ fontWeight: 600 }}>{w.title}</Typography>
                    </Stack>
                    {w.payload?.arguments && (
                      <Typography variant="caption"
                                  sx={{ color: t.sub, display: "block", mt: 0.5 }}>
                        {Object.entries(w.payload.arguments)
                          .map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(", ") : v}`)
                          .join(" · ")}
                      </Typography>
                    )}
                  </Box>
                  <Stack direction="row" spacing={1}>
                    {/* Posts and creatives are worth looking at before signing
                        off; campaigns and tasks have nothing visual to show. */}
                    {(w.kind === "post" || w.kind === "creative") && (
                      <Button size="small" variant="contained"
                              startIcon={<PreviewIcon />} disabled={busy}
                              onClick={() => setPreview(w)}>
                        Preview
                      </Button>
                    )}
                    <Button size="small" variant="outlined" color="success"
                            startIcon={<ApproveIcon />} disabled={busy}
                            onClick={() => act(() => approveWork(w.id), "Approved.")}>
                      Approve
                    </Button>
                    <Button size="small" variant="outlined" color="error"
                            startIcon={<RejectIcon />} disabled={busy}
                            onClick={() => act(() => rejectWork(w.id, "Rejected from the Overview tab"), "Rejected.")}>
                      Reject
                    </Button>
                  </Stack>
                </Stack>
              </Paper>
            ))}
          </Stack>
        )}
      </Paper>

      {/* ── Latest report ── */}
      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" mb={1}>
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Top Manager's reports
          </Typography>
          <Button size="small" disabled={busy}
                  onClick={() => act(runDailyReview, "Review queued.")}>
            Run one now
          </Button>
        </Stack>
        {reports.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub }}>
            No reports yet. The Top Manager writes one each morning, or run one now.
          </Typography>
        ) : (
          <Stack spacing={2} mt={1} divider={<Divider />}>
            {reports.map((r) => (
              <Box key={r.id}>
                <Typography variant="caption" sx={{ color: t.sub }}>
                  {new Date(r.created_at).toLocaleString("en-IN")}
                </Typography>
                <Typography sx={{ fontWeight: 600 }}>{r.title}</Typography>
                <Typography variant="body2" sx={{ mt: 0.5, whiteSpace: "pre-wrap" }}>
                  {r.payload?.summary}
                </Typography>
                {!!r.payload?.metrics && Object.keys(r.payload.metrics).length > 0 && (
                  <Stack direction="row" spacing={1} mt={1} flexWrap="wrap" useFlexGap>
                    {Object.entries(r.payload.metrics).map(([k, v]) => (
                      <Chip key={k} size="small" variant="outlined"
                            label={`${k.replace(/_/g, " ")}: ${
                              k.includes("inr") ? rupees(v) : v
                            }`} />
                    ))}
                  </Stack>
                )}
                {r.payload?.recommendations?.length > 0 && (
                  <Box component="ul" sx={{ mt: 1, mb: 0, pl: 2.5 }}>
                    {r.payload.recommendations.map((rec, i) => (
                      <li key={i}>
                        <Typography variant="body2">{rec}</Typography>
                      </li>
                    ))}
                  </Box>
                )}
              </Box>
            ))}
          </Stack>
        )}
      </Paper>

      {/* ── Recent activity ── */}
      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Typography variant="h6" sx={{ fontWeight: 700, mb: 1 }}>
          Recent activity
        </Typography>
        {recent.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub }}>
            The team hasn't done anything yet.
          </Typography>
        ) : (
          <Stack spacing={1} mt={1}>
            {recent.map((w) => (
              <Stack key={w.id} direction="row" spacing={1.5} alignItems="center">
                <Chip size="small" color={statusColor(w.status)}
                      label={STATUS_LABELS[w.status] || w.status} sx={{ minWidth: 108 }} />
                <Typography variant="body2" sx={{ flex: 1, minWidth: 0,
                            overflow: "hidden", textOverflow: "ellipsis",
                            whiteSpace: "nowrap" }}>
                  {w.title}
                </Typography>
                <Typography variant="caption" sx={{ color: t.sub }}>
                  {new Date(w.created_at).toLocaleDateString("en-IN")}
                </Typography>
              </Stack>
            ))}
          </Stack>
        )}
      </Paper>

      <PostPreviewDialog
        open={!!preview}
        work={preview}
        assetUrl={preview?.payload?.image_url || ""}
        t={t}
        busy={busy}
        onClose={() => setPreview(null)}
        onChanged={load}
        onApprove={async (w) => {
          setPreview(null);
          await act(() => approveWork(w.id), "Approved.");
        }}
      />

      <AgentSettingsDrawer
        agent={editing} open={!!editing} t={t}
        onClose={() => setEditing(null)}
        onSaved={() => load()}
      />

      <Dialog open={!!askAgent} onClose={() => setAskAgent(null)} fullWidth maxWidth="md">
        <DialogTitle>
          {askAgent?.emoji} Give {askAgent?.name} a task
        </DialogTitle>
        <DialogContent>
          {askAgent?.autonomy === "approve" && (
            <Alert severity="info" sx={{ mb: 2 }}>
              This agent needs approval, so anything it produces will come back
              here for you to sign off before it goes anywhere.
            </Alert>
          )}
          <TextField
            autoFocus fullWidth multiline minRows={3} label="What should it do?"
            value={instruction} onChange={(e) => setInstruction(e.target.value)}
            placeholder="e.g. Plan next week's Instagram posts around our best-selling scanner."
          />

          <Divider sx={{ my: 2.5 }} />

          <ProductPicker t={t} selected={taskProducts} onChange={setTaskProducts} />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setAskAgent(null)}>Cancel</Button>
          <Button variant="contained" onClick={submitInstruction}
                  disabled={!instruction.trim()}>
            Queue it
          </Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
