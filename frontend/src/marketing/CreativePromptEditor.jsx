// src/marketing/CreativePromptEditor.jsx
// Read — and, before approving, rewrite — the instruction a creative renders from.
//
// Approving a creative is the moment money is spent, and until now the reader was
// approving a product name and a one-line angle. The actual instruction sent to
// the image model is where the faults are visible: a setting that does not suit
// the product, a label the model will fill in with an invented serial number, a
// spec that reads badly. All of that is legible in the prompt and none of it is
// legible in a summary.
//
// So the prompt is shown, and while the row is still pending it is editable. An
// empty box is not an error — it clears the override and falls back to the
// prompt the Content Creator builds itself, which is the safe default rather
// than a creative with no instruction.

import { useCallback, useEffect, useState } from "react";
import {
  Box, Stack, Typography, Button, TextField, Chip, Alert, CircularProgress,
  Collapse, Tooltip,
} from "@mui/material";
import {
  Terminal as PromptIcon, ExpandMore as ChevronIcon, Undo as ResetIcon,
} from "@mui/icons-material";
import { getImagePrompt, updateImagePrompt } from "./marketingApi";

export default function CreativePromptEditor({ workId, t, onSaved }) {
  const [open, setOpen] = useState(false);
  const [state, setState] = useState(null);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Fetched on expand rather than with the board: building one prompt runs the
  // full catalogue lookup for that product, and a list of twenty pending
  // creatives would do it twenty times over for panels nobody opened.
  const fetchPrompt = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await getImagePrompt(workId);
      setState(data);
      setDraft(data.prompt || "");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not read the prompt.");
    } finally {
      setLoading(false);
    }
  }, [workId]);

  useEffect(() => {
    if (open && !state) fetchPrompt();
  }, [open, state, fetchPrompt]);

  const save = useCallback(async () => {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const data = await updateImagePrompt(workId, draft);
      setState(data);
      setDraft(data.prompt || "");
      setNotice(
        data.edited
          ? "Saved. This is what will be drawn when you approve."
          : "Cleared — back to the prompt the Content Creator writes itself.",
      );
      onSaved?.();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not save the prompt.");
    } finally {
      setSaving(false);
    }
  }, [workId, draft, onSaved]);

  const dirty = state ? draft !== (state.prompt || "") : false;
  const editable = Boolean(state?.editable);

  // What approving this costs, or what it actually cost once it has run. The
  // ledger figure wins over the estimate the moment there is one.
  const cost = state
    ? (state.actual_cost_inr ?? state.estimated_cost_inr ?? null)
    : null;
  const costLabel = state?.actual_cost_inr
    ? `cost ₹${state.actual_cost_inr.toFixed(2)}`
    : `~₹${Number(cost || 0).toFixed(2)}`;

  return (
    <Box sx={{ mt: 1.5 }}>
      <Stack direction="row" alignItems="center" spacing={1}
             sx={{ cursor: "pointer", userSelect: "none" }}
             onClick={() => setOpen((o) => !o)}>
        <PromptIcon fontSize="small" sx={{ color: t.sub }} />
        <Typography variant="caption" sx={{ color: t.sub, fontWeight: 600 }}>
          {open ? "Hide" : "Show"} the image prompt
        </Typography>
        {state?.edited && <Chip size="small" color="primary" label="edited" />}
        {cost !== null && (
          <Tooltip title={state?.cost_basis || ""}>
            <Chip size="small" variant="outlined" label={costLabel} />
          </Tooltip>
        )}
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
          {loading && (
            <Stack alignItems="center" py={2}><CircularProgress size={22} /></Stack>
          )}
          {error && (
            <Alert severity="error" sx={{ mb: 1.5 }} onClose={() => setError("")}>
              {error}
            </Alert>
          )}
          {notice && (
            <Alert severity="success" sx={{ mb: 1.5 }} onClose={() => setNotice("")}>
              {notice}
            </Alert>
          )}

          {state && (
            <>
              <Typography variant="caption" sx={{ color: t.sub, display: "block", mb: 1 }}>
                {editable
                  ? "This is the exact instruction the image model will be given. "
                    + "Change anything that looks wrong — the setting, what the "
                    + "person is doing, a label it should leave blank — before you "
                    + "approve and it is generated."
                  : "This creative has already been generated; its prompt is kept "
                    + "as the record of what produced the picture."}
              </Typography>

              <TextField
                fullWidth multiline minRows={8} maxRows={22}
                value={draft}
                disabled={!editable || saving}
                onChange={(e) => setDraft(e.target.value)}
                sx={{
                  "& textarea": {
                    fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
                    fontSize: 12.5,
                    lineHeight: 1.6,
                  },
                }}
              />

              {editable && (
                <Stack direction="row" spacing={1} mt={1.5} alignItems="center"
                       flexWrap="wrap" useFlexGap>
                  <Button size="small" variant="contained" disabled={!dirty || saving}
                          onClick={save}>
                    {saving ? "Saving…" : "Save prompt"}
                  </Button>
                  <Tooltip title="Go back to the prompt the Content Creator writes itself">
                    <span>
                      <Button size="small" startIcon={<ResetIcon />}
                              disabled={saving || (!state.edited && !dirty)}
                              onClick={() => setDraft(state.default_prompt || "")}>
                        Reset to default
                      </Button>
                    </span>
                  </Tooltip>
                  <Typography variant="caption" sx={{ color: t.sub }}>
                    {draft.length} chars
                  </Typography>
                  {dirty && (
                    <Typography variant="caption" sx={{ color: "warning.main" }}>
                      Unsaved — approving now would use the previous prompt.
                    </Typography>
                  )}
                </Stack>
              )}
            </>
          )}
        </Box>
      </Collapse>
    </Box>
  );
}
