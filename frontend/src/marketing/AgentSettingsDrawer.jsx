// src/marketing/AgentSettingsDrawer.jsx
// Per-agent settings: which OpenRouter model it runs on, how much autonomy it
// has, its daily rupee cap, and its charter prompt.
//
// The autonomy dial is the important control on this screen, so it is explained
// in words rather than left as a three-way switch the reader has to interpret.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Drawer, Box, Typography, Stack, TextField, MenuItem, Button, Switch,
  FormControlLabel, Alert, Chip, Divider, CircularProgress, InputAdornment,
  ToggleButton, ToggleButtonGroup, Tooltip,
} from "@mui/material";
import {
  Close as CloseIcon, RestartAlt as ResetIcon, Bolt as BoltIcon,
  GppGood as ApproveIcon, PowerSettingsNew as OffIcon,
} from "@mui/icons-material";
import {
  listModels, updateAgent, resetAgent, AUTONOMY_HELP, AUTONOMY_LABELS,
} from "./marketingApi";

const AUTONOMY_ICONS = {
  approve: <ApproveIcon fontSize="small" />,
  auto: <BoltIcon fontSize="small" />,
  off: <OffIcon fontSize="small" />,
};

export default function AgentSettingsDrawer({ agent, open, onClose, onSaved, t }) {
  const [models, setModels] = useState([]);
  const [modelsError, setModelsError] = useState("");
  const [loadingModels, setLoadingModels] = useState(false);
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!agent) return;
    setForm({
      model: agent.model || "",
      autonomy: agent.autonomy || "approve",
      enabled: agent.enabled !== false,
      system_prompt: agent.system_prompt || "",
      daily_cap_inr: agent.daily_cap_inr ?? 0,
    });
    setError("");
  }, [agent]);

  // `fetched` is a ref, not `models.length`, deliberately: keying the effect on
  // the models array meant setModels() re-ran it, the cleanup flipped `alive`
  // false, and the .finally() never cleared the loading flag — so the field sat
  // on "Loading…" forever even though the list had arrived.
  const fetched = useRef(false);
  useEffect(() => {
    if (!open || fetched.current) return;
    fetched.current = true;
    let alive = true;
    setLoadingModels(true);
    listModels()
      .then((rows) => {
        if (alive) setModels(rows);
      })
      .catch((err) => {
        if (!alive) return;
        fetched.current = false; // let a reopen retry
        setModelsError(
          err?.response?.data?.detail ||
            "Could not load the model list from OpenRouter. You can still type a slug by hand.",
        );
      })
      .finally(() => {
        if (alive) setLoadingModels(false);
      });
    return () => {
      alive = false;
    };
  }, [open]);

  const set = useCallback((patch) => setForm((f) => ({ ...f, ...patch })), []);

  // A model that can't call tools can't be an agent — it would read its tool list
  // and then hallucinate the results. Surface that before it's chosen, not after.
  const toolCapable = useMemo(
    () => models.filter((m) => m.supports_tools),
    [models],
  );
  const selectedModel = useMemo(
    () => models.find((m) => m.id === form?.model),
    [models, form],
  );

  const save = async () => {
    if (!form) return;
    setSaving(true);
    setError("");
    try {
      const saved = await updateAgent(agent.id, form);
      onSaved?.(agent.id, saved);
      onClose?.();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not save the settings.");
    } finally {
      setSaving(false);
    }
  };

  const doReset = async () => {
    setSaving(true);
    try {
      const saved = await resetAgent(agent.id);
      onSaved?.(agent.id, saved);
      onClose?.();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not reset the agent.");
    } finally {
      setSaving(false);
    }
  };

  if (!agent || !form) return null;

  return (
    <Drawer anchor="right" open={open} onClose={onClose}
            PaperProps={{ sx: { width: { xs: "100%", sm: 520 }, p: 3 } }}>
      <Stack direction="row" alignItems="center" justifyContent="space-between" mb={1}>
        <Typography variant="h6" sx={{ fontWeight: 700 }}>
          {agent.emoji} {agent.name}
        </Typography>
        <Button size="small" onClick={onClose} startIcon={<CloseIcon />}>Close</Button>
      </Stack>
      <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
        {agent.summary}
      </Typography>

      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}

      <Stack spacing={2.5}>
        <FormControlLabel
          control={
            <Switch checked={form.enabled}
                    onChange={(e) => set({ enabled: e.target.checked })} />
          }
          label={form.enabled ? "Agent is on" : "Agent is off"}
        />

        <Box>
          <Typography variant="subtitle2" sx={{ mb: 1, fontWeight: 700 }}>
            Autonomy
          </Typography>
          <ToggleButtonGroup
            exclusive fullWidth size="small" value={form.autonomy}
            onChange={(_, v) => v && set({ autonomy: v })}
          >
            {["approve", "auto", "off"].map((level) => (
              <ToggleButton key={level} value={level} sx={{ gap: 0.75 }}>
                {AUTONOMY_ICONS[level]} {AUTONOMY_LABELS[level]}
              </ToggleButton>
            ))}
          </ToggleButtonGroup>
          <Alert
            severity={form.autonomy === "auto" ? "warning" : "info"}
            sx={{ mt: 1.5 }}
            icon={false}
          >
            {AUTONOMY_HELP[form.autonomy]}
          </Alert>
        </Box>

        <Box>
          <TextField
            select={toolCapable.length > 0}
            fullWidth
            label="Model"
            value={form.model}
            onChange={(e) => set({ model: e.target.value })}
            helperText={
              loadingModels
                ? "Loading the OpenRouter catalogue…"
                : selectedModel && !selectedModel.supports_tools
                ? "⚠ This model cannot call tools on OpenRouter, so this agent will fail every run."
                : !selectedModel && form.model && models.length > 0
                // A saved slug that isn't in the tool-capable list at all is the
                // shape the Hermes outage took: the picker showed nothing wrong
                // because the value simply wasn't among the options.
                ? `⚠ "${form.model}" is not in OpenRouter's tool-capable list. Pick one below.`
                : "Only models that can call tools are listed — an agent that cannot call tools cannot read the catalogue or queue work."
            }
            InputProps={
              loadingModels
                ? { endAdornment: <InputAdornment position="end"><CircularProgress size={16} /></InputAdornment> }
                : undefined
            }
          >
            {toolCapable.map((m) => (
              <MenuItem key={m.id} value={m.id}>
                <Stack direction="row" spacing={1} alignItems="center" sx={{ width: "100%" }}>
                  <Typography variant="body2" sx={{ flex: 1 }}>{m.name}</Typography>
                  {m.is_hermes && <Chip size="small" label="Hermes" color="primary" />}
                  {m.prompt_usd_per_m != null && (
                    <Typography variant="caption" sx={{ color: t.sub }}>
                      ${m.prompt_usd_per_m}/M
                    </Typography>
                  )}
                </Stack>
              </MenuItem>
            ))}
          </TextField>
          {modelsError && (
            <Alert severity="warning" sx={{ mt: 1 }}>{modelsError}</Alert>
          )}
        </Box>

        <TextField
          fullWidth type="number" label="Daily cap"
          value={form.daily_cap_inr}
          onChange={(e) => set({ daily_cap_inr: Number(e.target.value) })}
          InputProps={{ startAdornment: <InputAdornment position="start">₹</InputAdornment> }}
          helperText="0 means uncapped — the shared wallet ceiling still applies."
        />

        <TextField
          fullWidth multiline minRows={8} label="Charter"
          value={form.system_prompt}
          onChange={(e) => set({ system_prompt: e.target.value })}
          helperText="What this agent is for and how it should behave."
        />

        <Divider />

        <Stack direction="row" spacing={1.5}>
          <Button variant="contained" onClick={save} disabled={saving} sx={{ flex: 1 }}>
            {saving ? "Saving…" : "Save"}
          </Button>
          <Tooltip title="Back to the shipped defaults">
            <Button variant="outlined" color="inherit" onClick={doReset}
                    disabled={saving} startIcon={<ResetIcon />}>
              Reset
            </Button>
          </Tooltip>
        </Stack>
        <Typography variant="caption" sx={{ color: t.sub }}>
          Changes take effect on this agent's next run — no restart needed.
        </Typography>
      </Stack>
    </Drawer>
  );
}
