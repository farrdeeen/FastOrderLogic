// src/marketing/CampaignEditor.jsx
// Change a proposed campaign before authorising its budget.
//
// Approving a campaign is authorising real money on a real ad account, and the
// figure the Ad Agent proposed is a suggestion. Without this the only answer to
// "₹1,500/day is too high" was Reject — which throws away the objective, the
// audience and the product selection along with the number, and costs another
// agent run to get a proposal back that might still be wrong.
//
// This is also the one place a budget may go UP. The Ad Agent is refused
// increases in code (tools/workflow._adjust_campaign) so a persuasive prompt
// cannot raise its own ceiling; a human authorising the spend is the person that
// rule protects, not one it should constrain.

import { useCallback, useState } from "react";
import {
  Box, Stack, Typography, Button, TextField, Collapse, Alert, InputAdornment,
} from "@mui/material";
import {
  Edit as EditIcon, ExpandMore as ChevronIcon,
} from "@mui/icons-material";
import { updateCampaign } from "./marketingApi";

export default function CampaignEditor({ work, args, t, onSaved }) {
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const [budget, setBudget] = useState(String(args.daily_budget_inr ?? ""));
  const [objective, setObjective] = useState(args.objective || "");
  const [audience, setAudience] = useState(args.audience || "");
  const [name, setName] = useState(work.title || "");

  const dirty =
    String(args.daily_budget_inr ?? "") !== budget ||
    (args.objective || "") !== objective ||
    (args.audience || "") !== audience ||
    (work.title || "") !== name;

  const save = useCallback(async () => {
    const value = Number(budget);
    if (!Number.isFinite(value) || value <= 0) {
      setError("The daily budget must be a positive number of rupees.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      await updateCampaign(work.id, {
        daily_budget_inr: value,
        objective,
        audience,
        name,
      });
      setOpen(false);
      onSaved?.();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not save the campaign.");
    } finally {
      setSaving(false);
    }
  }, [work.id, budget, objective, audience, name, onSaved]);

  return (
    <Box sx={{ mt: 1.5 }}>
      <Stack direction="row" alignItems="center" spacing={1}
             sx={{ cursor: "pointer", userSelect: "none" }}
             onClick={() => setOpen((o) => !o)}>
        <EditIcon fontSize="small" sx={{ color: t.sub }} />
        <Typography variant="caption" sx={{ color: t.sub, fontWeight: 600 }}>
          {open ? "Cancel edit" : "Edit before authorising"}
        </Typography>
        <ChevronIcon
          fontSize="small"
          sx={{
            color: t.sub,
            transform: open ? "rotate(180deg)" : "none",
            transition: "transform 150ms",
          }}
        />
      </Stack>

      <Collapse in={open}>
        <Box sx={{ mt: 1.5 }}>
          {error && (
            <Alert severity="error" sx={{ mb: 1.5 }} onClose={() => setError("")}>
              {error}
            </Alert>
          )}
          <Stack spacing={1.5}>
            <Stack direction={{ xs: "column", sm: "row" }} spacing={1.5}>
              <TextField
                size="small" label="Daily budget" value={budget}
                onChange={(e) => setBudget(e.target.value)}
                disabled={saving} sx={{ maxWidth: { sm: 190 } }}
                InputProps={{
                  startAdornment: <InputAdornment position="start">₹</InputAdornment>,
                }}
                helperText="Per day, on this ad account"
              />
              <TextField
                size="small" fullWidth label="Campaign name" value={name}
                onChange={(e) => setName(e.target.value)} disabled={saving}
              />
            </Stack>
            <TextField
              size="small" fullWidth label="Objective" value={objective}
              onChange={(e) => setObjective(e.target.value)} disabled={saving}
              helperText="What it optimises for, e.g. website purchases"
            />
            <TextField
              size="small" fullWidth multiline minRows={2} label="Audience"
              value={audience} onChange={(e) => setAudience(e.target.value)}
              disabled={saving}
            />
            <Stack direction="row" spacing={1} alignItems="center">
              <Button size="small" variant="contained" disabled={!dirty || saving}
                      onClick={save}>
                {saving ? "Saving…" : "Save changes"}
              </Button>
              <Typography variant="caption" sx={{ color: t.sub }}>
                Saving does not authorise it — you still have to press
                Authorise budget.
              </Typography>
            </Stack>
          </Stack>
        </Box>
      </Collapse>
    </Box>
  );
}
