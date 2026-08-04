// src/marketing/AgentControlDrawer.jsx
// Everything you can do to one agent, opened by clicking its node.
//
// The Team page used to be a stack of sections — cards, an approval queue, a
// report — and the constellation was a picture above them. Now the constellation
// IS the page, so every control those sections carried has to live here instead:
// brief the agent, change how it runs, and clear whatever it has stopped for.
//
// Three panes rather than three screens, because the reason you open an agent is
// usually "it is waiting for me" and that has to be one click away, not three.

import { useCallback, useEffect, useState } from "react";
import {
  Box, Dialog, Stack, Typography, IconButton, Tabs, Tab, TextField, Button,
  Alert, Chip, Divider, Switch, FormControlLabel, ToggleButton, MenuItem,
  ToggleButtonGroup, InputAdornment, CircularProgress, Tooltip,
} from "@mui/material";
import {
  Close as CloseIcon, PlayArrow as RunIcon, Check as ApproveIcon,
  Close as RejectIcon, Visibility as PreviewIcon, Bolt as BoltIcon,
  GppGood as ShieldIcon, PowerSettingsNew as OffIcon,
  RestartAlt as ResetIcon,
} from "@mui/icons-material";
import ProductPicker from "./ProductPicker";
import {
  runAgent, updateAgent, resetAgent, listModels, approveWork, rejectWork,
  AUTONOMY_LABELS, AUTONOMY_HELP, KIND_LABELS,
} from "./marketingApi";

const AUTONOMY_ICONS = {
  approve: <ShieldIcon fontSize="small" />,
  auto: <BoltIcon fontSize="small" />,
  off: <OffIcon fontSize="small" />,
};

export default function AgentControlDrawer({
  agent, open, work, t, onClose, onChanged, onPreview,
}) {
  const [tab, setTab] = useState("task");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Task pane
  const [instruction, setInstruction] = useState("");
  const [products, setProducts] = useState([]);

  // Settings pane
  const [form, setForm] = useState(null);
  const [models, setModels] = useState([]);
  const [modelsError, setModelsError] = useState("");

  useEffect(() => {
    if (!agent) return;
    setTab("task");
    setInstruction("");
    setProducts([]);
    setError("");
    setNotice("");
    setForm({
      model: agent.model || "",
      autonomy: agent.autonomy || "approve",
      enabled: agent.enabled !== false,
      system_prompt: agent.system_prompt || "",
      daily_cap_inr: agent.daily_cap_inr ?? 0,
    });
  }, [agent]);

  useEffect(() => {
    if (!open || models.length) return;
    listModels()
      .then(setModels)
      .catch(() =>
        setModelsError("Could not load the model list. You can still type a slug."),
      );
  }, [open, models.length]);

  const mine = (work || []).filter((w) => w.agent === agent?.id);
  const pending = mine.filter((w) => w.status === "pending_approval");

  const act = useCallback(async (fn, message) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      if (message) setNotice(message);
      onChanged?.();
    } catch (err) {
      setError(err?.response?.data?.detail || "That didn't work.");
    } finally {
      setBusy(false);
    }
  }, [onChanged]);

  const submitTask = () =>
    act(async () => {
      await runAgent(agent.id, instruction.trim(), false, products);
      setInstruction("");
      setProducts([]);
    }, "Queued. Watch the node — it will start within a minute.");

  const saveSettings = () =>
    act(() => updateAgent(agent.id, form), "Settings saved.");

  const doReset = () =>
    act(() => resetAgent(agent.id), "Back to the shipped defaults.");

  if (!agent || !form) return null;

  const toolCapable = models.filter((m) => m.supports_tools);
  const selectedModel = models.find((m) => m.id === form.model);

  return (
    <Dialog
      open={open}
      onClose={onClose}
      fullScreen
      // A centred lightbox rather than a side panel. A drawer put the controls
      // against one edge while the constellation you clicked stayed visible and
      // half-covered behind it; filling the tab keeps attention on the one agent
      // being worked on, and behaves identically on a phone and a desktop instead
      // of being two different layouts to keep in step.
      //
      // Below the preview dialog's z-index on purpose: previewing a post from in
      // here must land ON TOP of these controls, not behind them.
      sx={{ zIndex: (theme) => theme.zIndex.modal }}
      PaperProps={{
        sx: {
          bgcolor: t.card,
          backgroundImage: "none",
          m: { xs: 0, sm: 3 },
          width: { xs: "100%", sm: "calc(100% - 48px)" },
          maxWidth: { sm: 900 },
          height: { xs: "100%", sm: "calc(100% - 48px)" },
          borderRadius: { xs: 0, sm: 2 },
        },
      }}
    >
      <Box sx={{ p: { xs: 2, sm: 3 }, overflowY: "auto" }}>
        <Stack direction="row" alignItems="flex-start" spacing={1.5} mb={1}>
          <Typography sx={{ fontSize: 30, lineHeight: 1 }}>{agent.emoji}</Typography>
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography variant="h6" sx={{ fontWeight: 700 }}>{agent.name}</Typography>
            <Typography variant="caption" sx={{ color: t.sub }}>
              {agent.summary}
            </Typography>
          </Box>
          <IconButton onClick={onClose} size="small"><CloseIcon /></IconButton>
        </Stack>

        <Stack direction="row" spacing={0.75} mb={2} flexWrap="wrap" useFlexGap>
          <Chip size="small" icon={AUTONOMY_ICONS[agent.autonomy]}
                color={agent.autonomy === "auto" ? "warning" : "info"}
                label={AUTONOMY_LABELS[agent.autonomy]} />
          {!agent.enabled && <Chip size="small" label="Switched off" />}
          {pending.length > 0 && (
            <Chip size="small" color="warning" label={`${pending.length} awaiting you`} />
          )}
        </Stack>

        {error && <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError("")}>{error}</Alert>}
        {notice && <Alert severity="success" sx={{ mb: 2 }} onClose={() => setNotice("")}>{notice}</Alert>}

        <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="fullWidth"
              sx={{ borderBottom: 1, borderColor: t.border, mb: 2.5 }}>
          <Tab value="task" label="Give a task" sx={{ textTransform: "none" }} />
          <Tab
            value="pending"
            label={pending.length ? `Waiting (${pending.length})` : "Waiting"}
            sx={{ textTransform: "none" }}
          />
          <Tab value="settings" label="Settings" sx={{ textTransform: "none" }} />
        </Tabs>

        {/* ── Give a task ── */}
        {tab === "task" && (
          <Stack spacing={2.5}>
            {agent.autonomy === "approve" && (
              <Alert severity="info" icon={false}>
                Anything this agent produces stops here for your sign-off before it
                goes anywhere.
              </Alert>
            )}
            <TextField
              autoFocus fullWidth multiline minRows={4} label="What should it do?"
              value={instruction} onChange={(e) => setInstruction(e.target.value)}
              placeholder="e.g. Announce the new passbook printer on Instagram and Facebook."
            />
            <ProductPicker t={t} selected={products} onChange={setProducts} />
            <Button variant="contained" startIcon={<RunIcon />}
                    disabled={busy || !instruction.trim() || !agent.enabled}
                    onClick={submitTask}>
              {busy ? "Queueing…" : "Queue it"}
            </Button>
            {!agent.enabled && (
              <Typography variant="caption" sx={{ color: t.sub }}>
                This agent is switched off — turn it on under Settings first.
              </Typography>
            )}
          </Stack>
        )}

        {/* ── Waiting for you ── */}
        {tab === "pending" && (
          <Stack spacing={1.5}>
            {pending.length === 0 ? (
              <Typography variant="body2" sx={{ color: t.sub }}>
                Nothing from {agent.name} needs your sign-off.
              </Typography>
            ) : (
              pending.map((w) => (
                <Box key={w.id} sx={{
                  p: 1.5, border: 1, borderColor: t.border, borderRadius: 1.5,
                  bgcolor: t.slot,
                }}>
                  <Stack direction="row" spacing={1} alignItems="center" mb={0.5}
                         flexWrap="wrap" useFlexGap>
                    <Chip size="small" label={KIND_LABELS[w.kind] || w.kind} />
                    <Typography variant="body2" sx={{ fontWeight: 600, flex: 1, minWidth: 0 }}>
                      {w.title}
                    </Typography>
                  </Stack>
                  <Stack direction="row" spacing={1} mt={1} flexWrap="wrap" useFlexGap>
                    {(w.kind === "post" || w.kind === "creative") && (
                      <Button size="small" variant="contained" startIcon={<PreviewIcon />}
                              disabled={busy} onClick={() => onPreview?.(w)}>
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
                            onClick={() => act(
                              () => rejectWork(w.id, "Rejected from the team view"),
                              "Rejected.",
                            )}>
                      Reject
                    </Button>
                  </Stack>
                </Box>
              ))
            )}
          </Stack>
        )}

        {/* ── Settings ── */}
        {tab === "settings" && (
          <Stack spacing={2.5}>
            <FormControlLabel
              control={
                <Switch checked={form.enabled}
                        onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
              }
              label={form.enabled ? "Agent is on" : "Agent is off"}
            />

            <Box>
              <Typography variant="subtitle2" sx={{ mb: 1, fontWeight: 700 }}>
                Autonomy
              </Typography>
              <ToggleButtonGroup exclusive fullWidth size="small" value={form.autonomy}
                                 onChange={(_, v) => v && setForm({ ...form, autonomy: v })}>
                {["approve", "auto", "off"].map((level) => (
                  <ToggleButton key={level} value={level} sx={{ gap: 0.75, textTransform: "none" }}>
                    {AUTONOMY_ICONS[level]} {AUTONOMY_LABELS[level]}
                  </ToggleButton>
                ))}
              </ToggleButtonGroup>
              <Alert severity={form.autonomy === "auto" ? "warning" : "info"}
                     sx={{ mt: 1.5 }} icon={false}>
                {AUTONOMY_HELP[form.autonomy]}
              </Alert>
            </Box>

            <TextField
              select={toolCapable.length > 0} fullWidth label="Model" value={form.model}
              onChange={(e) => setForm({ ...form, model: e.target.value })}
              helperText={
                selectedModel && !selectedModel.supports_tools
                  ? "⚠ This model cannot call tools, so this agent will fail every run."
                  : "Only tool-capable models are listed."
              }
            >
              {toolCapable.map((m) => (
                <MenuItem key={m.id} value={m.id}>{m.name}</MenuItem>
              ))}
            </TextField>
            {modelsError && <Alert severity="warning">{modelsError}</Alert>}

            <TextField
              fullWidth type="number" label="Daily cap" value={form.daily_cap_inr}
              onChange={(e) => setForm({ ...form, daily_cap_inr: Number(e.target.value) })}
              InputProps={{ startAdornment: <InputAdornment position="start">₹</InputAdornment> }}
              helperText="0 means uncapped — the shared wallet ceiling still applies."
            />

            <TextField
              fullWidth multiline minRows={6} label="Charter" value={form.system_prompt}
              onChange={(e) => setForm({ ...form, system_prompt: e.target.value })}
              helperText="What this agent is for and how it should behave."
            />

            <Divider />
            <Stack direction="row" spacing={1.5}>
              <Button variant="contained" onClick={saveSettings} disabled={busy} sx={{ flex: 1 }}>
                {busy ? "Saving…" : "Save"}
              </Button>
              <Tooltip title="Back to the shipped defaults">
                <Button variant="outlined" color="inherit" startIcon={<ResetIcon />}
                        onClick={doReset} disabled={busy}>
                  Reset
                </Button>
              </Tooltip>
            </Stack>
            <Typography variant="caption" sx={{ color: t.sub }}>
              Changes take effect on this agent's next run — no restart needed.
            </Typography>
          </Stack>
        )}
      </Box>
    </Dialog>
  );
}
