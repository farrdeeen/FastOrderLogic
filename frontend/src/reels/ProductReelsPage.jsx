// src/reels/ProductReelsPage.jsx
// Super-admin-only workspace for the AI Product Intro Video (reel) feature.
// One component, four flow states: list → create → processing → playback (with an
// in-place single-segment edit). Granular per-segment progress is shown during
// generation (acceptance criterion #7), never a single opaque spinner.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box, Paper, Typography, Button, TextField, MenuItem, Chip, IconButton,
  Stack, CircularProgress, LinearProgress, Divider, Tooltip, Alert,
  Switch, FormControlLabel, ThemeProvider, createTheme,
} from "@mui/material";
import {
  Movie as MovieIcon, CloudUpload as UploadIcon, Add as AddIcon,
  Delete as DeleteIcon, PlayCircle as PlayIcon, Edit as EditIcon,
  Refresh as RefreshIcon, ArrowBack as BackIcon, CheckCircle as CheckIcon,
  ReportProblem as WarnIcon, PowerSettingsNew as PowerIcon,
  TextFields as TextIcon,
} from "@mui/icons-material";
import { useThemeController } from "../dashboard/theme";
import {
  getReelsConfig, getMotionTemplates, listReels, getReel, getReelStatus,
  createReel, regenerateSegment, resolveMediaUrl, statusLabel, isTerminal,
  getKillSwitch, setKillSwitch, listOverlays, addOverlay, updateOverlay,
  deleteOverlay, listStyles,
} from "./reelsApi";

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
          components: { MuiPaper: { styleOverrides: { root: { backgroundImage: "none" } } } },
        }
      : {},
  );

const tokens = (dark) =>
  dark
    ? { text: "#e9eef8", sub: "#aab6cf", border: "rgba(148,163,184,0.18)", card: "#111a2c", slot: "rgba(148,163,184,0.06)" }
    : { text: "#1e293b", sub: "#64748b", border: "#e5e7eb", card: "#ffffff", slot: "#f8fafc" };

const uid = () => Math.random().toString(36).slice(2);

function statusColor(status) {
  if (status === "ready") return "success";
  if (status === "failed" || status === "halted") return "error";
  if (status === "needs_review") return "warning";
  return "primary";
}

const POSITIONS = [
  "top-left", "top-center", "top-right",
  "center",
  "bottom-left", "bottom-center", "bottom-right",
];

// ── Per-photo upload slot ─────────────────────────────────────────────────────
function UploadSlot({ slot, index, templates, t, onChange, onRemove, removable }) {
  const previewUrl = useMemo(
    () => (slot.file ? URL.createObjectURL(slot.file) : ""),
    [slot.file],
  );
  useEffect(() => () => previewUrl && URL.revokeObjectURL(previewUrl), [previewUrl]);

  return (
    <Paper
      variant="outlined"
      sx={{ p: 1.5, borderRadius: 2, borderColor: t.border, background: t.slot }}
    >
      <Stack direction="row" spacing={1.5} alignItems="flex-start">
        <Box sx={{ position: "relative" }}>
          <Box
            component="label"
            sx={{
              width: 96, height: 96, borderRadius: 2, overflow: "hidden",
              border: `1px dashed ${t.border}`, display: "flex", alignItems: "center",
              justifyContent: "center", cursor: "pointer", background: t.card,
            }}
          >
            {previewUrl ? (
              <img src={previewUrl} alt={`Product ${index + 1}`} style={{ width: "100%", height: "100%", objectFit: "cover" }} />
            ) : (
              <Stack alignItems="center" spacing={0.5} sx={{ color: t.sub }}>
                <UploadIcon fontSize="small" />
                <Typography sx={{ fontSize: 11 }}>Photo {index + 1}</Typography>
              </Stack>
            )}
            <input
              type="file"
              accept="image/png,image/jpeg,image/webp"
              hidden
              onChange={(e) => onChange(slot.key, { file: e.target.files?.[0] || null })}
            />
          </Box>
        </Box>

        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Stack direction="row" alignItems="center" justifyContent="space-between">
            <Typography sx={{ fontSize: 13, fontWeight: 700, color: t.text }}>
              Segment {index + 1}
            </Typography>
            {removable && (
              <IconButton size="small" onClick={() => onRemove(slot.key)} sx={{ color: t.sub }}>
                <DeleteIcon fontSize="small" />
              </IconButton>
            )}
          </Stack>
          <TextField
            select fullWidth size="small" label="Camera motion" value={slot.template}
            onChange={(e) => onChange(slot.key, { template: e.target.value })}
            sx={{ mt: 1 }}
          >
            {templates.map((tm) => (
              <MenuItem key={tm.id} value={tm.id}>{tm.label}</MenuItem>
            ))}
          </TextField>
          <TextField
            fullWidth size="small" label="Scene notes (optional)" value={slot.flavor}
            onChange={(e) => onChange(slot.key, { flavor: e.target.value })}
            placeholder="soft light, wooden desk" sx={{ mt: 1 }}
          />
          <TextField
            fullWidth size="small" label="Hindi voiceover line" value={slot.scriptLine}
            onChange={(e) => onChange(slot.key, { scriptLine: e.target.value })}
            multiline maxRows={3} sx={{ mt: 1 }}
          />
        </Box>
      </Stack>
    </Paper>
  );
}

// ── Create flow ───────────────────────────────────────────────────────────────
function CreateView({ cfg, templates, t, onCreated, onCancel }) {
  const defaultTemplate = templates[0]?.id || "gentle_push_in";
  const makeSlot = () => ({ key: uid(), file: null, template: defaultTemplate, flavor: "", scriptLine: "" });
  const [title, setTitle] = useState("");
  const [script, setScript] = useState("");
  const [slots, setSlots] = useState(() => Array.from({ length: cfg?.min_photos || 5 }, makeSlot));
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const maxPhotos = cfg?.max_photos || 6;
  const minPhotos = cfg?.min_photos || 5;
  const withPhotos = slots.filter((s) => s.file).length;

  const updateSlot = (key, patch) =>
    setSlots((prev) => prev.map((s) => (s.key === key ? { ...s, ...patch } : s)));
  const removeSlot = (key) => setSlots((prev) => prev.filter((s) => s.key !== key));
  const addSlot = () => setSlots((prev) => (prev.length < maxPhotos ? [...prev, makeSlot()] : prev));

  const submit = async () => {
    setError("");
    const filled = slots.filter((s) => s.file);
    if (filled.length < minPhotos) {
      setError(`Add at least ${minPhotos} product photos (${filled.length} added).`);
      return;
    }
    setSubmitting(true);
    try {
      const data = await createReel({
        title,
        script,
        segments: filled.map((s) => ({
          file: s.file, template: s.template, flavor: s.flavor, scriptLine: s.scriptLine,
        })),
      });
      onCreated(data.reel.id);
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not start generation.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Box>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 2 }}>
        <IconButton onClick={onCancel} sx={{ color: t.sub }}><BackIcon /></IconButton>
        <Typography sx={{ fontSize: 20, fontWeight: 800, color: t.text }}>New product reel</Typography>
      </Stack>

      <Stack direction={{ xs: "column", sm: "row" }} spacing={1.5} sx={{ mb: 2 }}>
        <TextField fullWidth size="small" label="Reel title" value={title} onChange={(e) => setTitle(e.target.value)} />
      </Stack>
      <TextField
        fullWidth size="small" label="Full Hindi script (optional — for your reference)"
        value={script} onChange={(e) => setScript(e.target.value)} multiline minRows={2} sx={{ mb: 2 }}
      />

      <Typography sx={{ fontSize: 13, fontWeight: 700, color: t.sub, mb: 1 }}>
        Product photos — {withPhotos}/{maxPhotos} added (min {minPhotos}). Each photo becomes one ~{cfg?.segment_seconds || 10}s segment.
      </Typography>
      <Stack spacing={1.25}>
        {slots.map((slot, i) => (
          <UploadSlot
            key={slot.key} slot={slot} index={i} templates={templates} t={t}
            onChange={updateSlot} onRemove={removeSlot} removable={slots.length > minPhotos}
          />
        ))}
      </Stack>
      {slots.length < maxPhotos && (
        <Button startIcon={<AddIcon />} onClick={addSlot} sx={{ mt: 1.5 }}>Add another segment</Button>
      )}

      {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}

      <Divider sx={{ my: 2, borderColor: t.border }} />
      <Stack direction="row" spacing={1.5} justifyContent="flex-end">
        <Button onClick={onCancel} disabled={submitting}>Cancel</Button>
        <Button
          variant="contained" onClick={submit} disabled={submitting}
          startIcon={submitting ? <CircularProgress size={16} color="inherit" /> : <MovieIcon />}
        >
          {submitting ? "Starting…" : "Generate reel"}
        </Button>
      </Stack>
    </Box>
  );
}

// ── Processing flow (granular per-segment) ────────────────────────────────────
function ProcessingView({ reelId, t, onReady, onBack, scopedSegmentId }) {
  const [status, setStatus] = useState(null);
  const timer = useRef(null);

  const poll = useCallback(async () => {
    try {
      const s = await getReelStatus(reelId);
      setStatus(s);
      if (isTerminal(s.status)) {
        clearInterval(timer.current);
        onReady(s.status);
      }
    } catch {
      /* transient — keep polling */
    }
  }, [reelId, onReady]);

  useEffect(() => {
    poll();
    timer.current = setInterval(poll, 4000);
    return () => clearInterval(timer.current);
  }, [poll]);

  const segments = status?.segments || [];
  const ready = status?.segments_ready || 0;
  const total = status?.segments_total || segments.length || 0;
  const pct = total ? Math.round((ready / total) * 100) : 0;

  return (
    <Box>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 2 }}>
        <IconButton onClick={onBack} sx={{ color: t.sub }}><BackIcon /></IconButton>
        <Typography sx={{ fontSize: 20, fontWeight: 800, color: t.text }}>
          {scopedSegmentId ? "Updating segment…" : "Generating reel…"}
        </Typography>
      </Stack>

      <Paper variant="outlined" sx={{ p: 2, borderRadius: 2, borderColor: t.border, mb: 2 }}>
        <Stack direction="row" justifyContent="space-between" sx={{ mb: 1 }}>
          <Typography sx={{ fontSize: 14, fontWeight: 700, color: t.text }}>
            {ready} of {total} segments ready
          </Typography>
          <Chip size="small" label={statusLabel(status?.status)} color={statusColor(status?.status)} />
        </Stack>
        <LinearProgress variant="determinate" value={pct} sx={{ height: 8, borderRadius: 4 }} />
      </Paper>

      <Stack spacing={1}>
        {segments.map((s) => (
          <Paper key={s.id} variant="outlined" sx={{ p: 1.5, borderRadius: 2, borderColor: t.border }}>
            <Stack direction="row" alignItems="center" justifyContent="space-between">
              <Stack direction="row" spacing={1.5} alignItems="center">
                {s.status === "ready" ? (
                  <CheckIcon color="success" fontSize="small" />
                ) : s.status === "failed" ? (
                  <WarnIcon color="error" fontSize="small" />
                ) : s.status === "needs_review" ? (
                  <WarnIcon color="warning" fontSize="small" />
                ) : (
                  <CircularProgress size={16} />
                )}
                <Typography sx={{ fontSize: 13, fontWeight: 700, color: t.text }}>
                  Segment {s.order + 1}
                </Typography>
              </Stack>
              <Stack direction="row" spacing={1} alignItems="center">
                {s.drift_score != null && (
                  <Tooltip title="Product-fidelity similarity vs your photo">
                    <Chip size="small" variant="outlined" label={`fidelity ${Math.round(s.drift_score * 100)}%`} />
                  </Tooltip>
                )}
                {s.retry_count > 0 && <Chip size="small" variant="outlined" label={`retry ${s.retry_count}`} />}
                <Chip size="small" label={statusLabel(s.status)} color={statusColor(s.status)} />
              </Stack>
            </Stack>
            {s.error && <Typography sx={{ fontSize: 12, color: "#f87171", mt: 0.5 }}>{s.error}</Typography>}
          </Paper>
        ))}
      </Stack>

      {status?.error && <Alert severity="warning" sx={{ mt: 2 }}>{status.error}</Alert>}
    </Box>
  );
}

// ── Edit one segment ──────────────────────────────────────────────────────────
function EditSegmentPanel({ reelId, segment, templates, t, onSubmitted, onCancel }) {
  const [template, setTemplate] = useState(segment.prompt_template || templates[0]?.id || "");
  const [flavor, setFlavor] = useState(segment.prompt_flavor || "");
  const [scriptLine, setScriptLine] = useState(segment.script_line || "");
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    try {
      await regenerateSegment(reelId, segment.id, { template, flavor, scriptLine, file });
      onSubmitted();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Paper variant="outlined" sx={{ p: 2, borderRadius: 2, borderColor: t.border, mt: 2 }}>
      <Typography sx={{ fontSize: 15, fontWeight: 800, color: t.text, mb: 1.5 }}>
        Edit segment {segment.order + 1} — only this segment regenerates
      </Typography>
      <Stack spacing={1.5}>
        <TextField select size="small" label="Camera motion" value={template} onChange={(e) => setTemplate(e.target.value)}>
          {templates.map((tm) => <MenuItem key={tm.id} value={tm.id}>{tm.label}</MenuItem>)}
        </TextField>
        <TextField size="small" label="Scene notes" value={flavor} onChange={(e) => setFlavor(e.target.value)} />
        <TextField size="small" label="Hindi voiceover line" value={scriptLine} onChange={(e) => setScriptLine(e.target.value)} multiline maxRows={3} />
        <Button component="label" startIcon={<UploadIcon />} variant="outlined" size="small">
          {file ? file.name : "Replace product photo (optional)"}
          <input type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Button>
      </Stack>
      <Stack direction="row" spacing={1} justifyContent="flex-end" sx={{ mt: 2 }}>
        <Button onClick={onCancel} disabled={busy}>Cancel</Button>
        <Button variant="contained" onClick={submit} disabled={busy} startIcon={busy ? <CircularProgress size={16} color="inherit" /> : <RefreshIcon />}>
          Regenerate segment
        </Button>
      </Stack>
    </Paper>
  );
}

// ── Text-overlay editor (zero-cost compositing layer, Addendum 8) ─────────────
function OverlayEditor({ reelId, t, overlays, styles, compositing, onChange }) {
  const [draft, setDraft] = useState({ text_content: "", position: "bottom-center", style_id: "", start_time_ms: 0, end_time_ms: 0 });
  const [busy, setBusy] = useState(false);

  const run = async (fn) => { setBusy(true); try { await fn(); await onChange(); } finally { setBusy(false); } };
  const submitNew = () => {
    if (!draft.text_content.trim()) return;
    run(async () => {
      await addOverlay(reelId, {
        text_content: draft.text_content.trim(),
        position: draft.position,
        style_id: draft.style_id || null,
        start_time_ms: Number(draft.start_time_ms) || 0,
        end_time_ms: Number(draft.end_time_ms) || 0,
      });
      setDraft((d) => ({ ...d, text_content: "" }));
    });
  };

  const disabled = busy || compositing;
  return (
    <Paper variant="outlined" sx={{ p: 2, borderRadius: 2, borderColor: t.border, mt: 2 }}>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 1 }}>
        <TextIcon fontSize="small" sx={{ color: t.sub }} />
        <Typography sx={{ fontSize: 15, fontWeight: 800, color: t.text }}>On-screen text</Typography>
        {compositing && <Chip size="small" color="primary" icon={<CircularProgress size={12} color="inherit" />} label="Updating…" />}
      </Stack>
      <Typography sx={{ fontSize: 12, color: t.sub, mb: 1.5 }}>
        Text is composited on top of the finished video — editing it is instant and costs nothing (no AI regeneration).
      </Typography>

      {overlays.map((o) => (
        <Stack key={o.id} direction={{ xs: "column", sm: "row" }} spacing={1} alignItems={{ sm: "center" }} sx={{ mb: 1 }}>
          <TextField
            size="small" defaultValue={o.text_content} sx={{ flex: 1 }} disabled={disabled}
            onBlur={(e) => { const v = e.target.value.trim(); if (v && v !== o.text_content) run(() => updateOverlay(reelId, o.id, { text_content: v })); }}
          />
          <TextField select size="small" value={o.position} sx={{ minWidth: 140 }} disabled={disabled}
            onChange={(e) => run(() => updateOverlay(reelId, o.id, { position: e.target.value }))}>
            {POSITIONS.map((p) => <MenuItem key={p} value={p}>{p}</MenuItem>)}
          </TextField>
          <TextField select size="small" value={o.style_id || ""} sx={{ minWidth: 130 }} disabled={disabled}
            onChange={(e) => run(() => updateOverlay(reelId, o.id, { style_id: e.target.value || null }))}>
            <MenuItem value="">Default</MenuItem>
            {styles.map((st) => <MenuItem key={st.id} value={st.id}>{st.name}</MenuItem>)}
          </TextField>
          <IconButton size="small" disabled={disabled} onClick={() => run(() => deleteOverlay(reelId, o.id))} sx={{ color: t.sub }}>
            <DeleteIcon fontSize="small" />
          </IconButton>
        </Stack>
      ))}

      <Divider sx={{ my: 1.5, borderColor: t.border }} />
      <Stack direction={{ xs: "column", sm: "row" }} spacing={1} alignItems={{ sm: "center" }}>
        <TextField size="small" label="Add text (name, price, CTA…)" value={draft.text_content}
          onChange={(e) => setDraft((d) => ({ ...d, text_content: e.target.value }))} sx={{ flex: 1 }} disabled={disabled} />
        <TextField select size="small" label="Position" value={draft.position} sx={{ minWidth: 140 }} disabled={disabled}
          onChange={(e) => setDraft((d) => ({ ...d, position: e.target.value }))}>
          {POSITIONS.map((p) => <MenuItem key={p} value={p}>{p}</MenuItem>)}
        </TextField>
        <TextField select size="small" label="Style" value={draft.style_id} sx={{ minWidth: 130 }} disabled={disabled}
          onChange={(e) => setDraft((d) => ({ ...d, style_id: e.target.value }))}>
          <MenuItem value="">Default</MenuItem>
          {styles.map((st) => <MenuItem key={st.id} value={st.id}>{st.name}</MenuItem>)}
        </TextField>
        <Button variant="contained" size="small" startIcon={<AddIcon />} onClick={submitNew} disabled={disabled}>Add</Button>
      </Stack>
    </Paper>
  );
}

// ── Playback flow ─────────────────────────────────────────────────────────────
function PlaybackView({ reelId, t, templates, onBack, onEditStart }) {
  const [detail, setDetail] = useState(null);
  const [editing, setEditing] = useState(null);
  const [overlays, setOverlays] = useState([]);
  const [styles, setStyles] = useState([]);
  const [compositing, setCompositing] = useState(false);
  const [videoVersion, setVideoVersion] = useState(0);

  const load = useCallback(async () => setDetail(await getReel(reelId)), [reelId]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    (async () => {
      try { setOverlays(await listOverlays(reelId)); setStyles(await listStyles()); } catch { /* ignore */ }
    })();
  }, [reelId]);

  // After any overlay change: refresh the list, wait for the fast compositing
  // pass, then reload the (same-path) video with a cache-busting version.
  const afterOverlayChange = useCallback(async () => {
    try { setOverlays(await listOverlays(reelId)); } catch { /* ignore */ }
    setCompositing(true);
    const deadline = Date.now() + 20000;
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 1500));
      try { const s = await getReelStatus(reelId); if (s.status !== "compositing") break; } catch { /* keep waiting */ }
    }
    try { setDetail(await getReel(reelId)); } catch { /* ignore */ }
    setVideoVersion((v) => v + 1);
    setCompositing(false);
  }, [reelId]);

  if (!detail) {
    return <Box sx={{ display: "flex", justifyContent: "center", py: 6 }}><CircularProgress /></Box>;
  }
  const { reel, segments } = detail;
  const finalUrl = reel.final_video_url
    ? resolveMediaUrl(reel.final_video_url) + (videoVersion ? `?v=${videoVersion}` : "")
    : "";

  return (
    <Box>
      <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ mb: 2 }}>
        <Stack direction="row" alignItems="center" spacing={1}>
          <IconButton onClick={onBack} sx={{ color: t.sub }}><BackIcon /></IconButton>
          <Typography sx={{ fontSize: 20, fontWeight: 800, color: t.text }}>{reel.title || "Product reel"}</Typography>
        </Stack>
        <Stack direction="row" spacing={1} alignItems="center">
          <Chip size="small" label={statusLabel(reel.status)} color={statusColor(reel.status)} />
          <Tooltip title="Total OpenRouter spend for this reel (video + Hindi VO)">
            <Chip
              size="small" variant="outlined"
              color={reel.over_budget ? "error" : "default"}
              label={`₹${reel.total_cost.toFixed(2)}${reel.budget_ceiling ? ` / ₹${reel.budget_ceiling}` : ""}`}
            />
          </Tooltip>
        </Stack>
      </Stack>

      {finalUrl ? (
        <Box sx={{ borderRadius: 2, overflow: "hidden", background: "#000", mb: 2 }}>
          <video src={finalUrl} controls style={{ width: "100%", maxHeight: 460, display: "block" }} />
        </Box>
      ) : (
        <Alert severity="info" sx={{ mb: 2 }}>
          {reel.error || "The assembled reel is not available yet."}
        </Alert>
      )}

      <Typography sx={{ fontSize: 13, fontWeight: 700, color: t.sub, mb: 1 }}>
        Segments — edit any one to regenerate just that part
      </Typography>
      <Stack direction="row" spacing={1} sx={{ overflowX: "auto", pb: 1 }}>
        {segments.map((s) => (
          <Paper
            key={s.id} variant="outlined"
            sx={{ p: 1, borderRadius: 2, borderColor: editing?.id === s.id ? "primary.main" : t.border, minWidth: 132, flexShrink: 0 }}
          >
            <Box sx={{ width: 116, height: 116, borderRadius: 1.5, overflow: "hidden", background: t.slot, position: "relative" }}>
              {s.source_photo_url ? (
                <img src={resolveMediaUrl(s.source_photo_url)} alt={`Segment ${s.order + 1}`} style={{ width: "100%", height: "100%", objectFit: "cover" }} />
              ) : null}
              {s.muxed_video_url && (
                <PlayIcon sx={{ position: "absolute", top: "50%", left: "50%", transform: "translate(-50%,-50%)", color: "#fff", fontSize: 34, opacity: 0.85 }} />
              )}
            </Box>
            <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ mt: 0.5 }}>
              <Typography sx={{ fontSize: 12, fontWeight: 700, color: t.text }}>#{s.order + 1}</Typography>
              <IconButton size="small" onClick={() => { setEditing(s); onEditStart?.(); }} sx={{ color: t.sub }}>
                <EditIcon fontSize="small" />
              </IconButton>
            </Stack>
            <Chip size="small" sx={{ mt: 0.25 }} label={statusLabel(s.status)} color={statusColor(s.status)} />
          </Paper>
        ))}
      </Stack>

      {editing && (
        <EditSegmentPanel
          reelId={reelId} segment={editing} templates={templates} t={t}
          onCancel={() => setEditing(null)}
          onSubmitted={() => { const seg = editing; setEditing(null); onEditStart?.(seg.id); }}
        />
      )}

      {reel.pre_overlay_url && (
        <OverlayEditor
          reelId={reelId} t={t} overlays={overlays} styles={styles}
          compositing={compositing} onChange={afterOverlayChange}
        />
      )}
    </Box>
  );
}

// ── Spend kill switch (global, super-admin) ───────────────────────────────────
function KillSwitchPanel({ t, state, onChange }) {
  const [ceiling, setCeiling] = useState(state?.spend_ceiling_inr ?? "");
  const [busy, setBusy] = useState(false);
  useEffect(() => { setCeiling(state?.spend_ceiling_inr ?? ""); }, [state?.spend_ceiling_inr]);

  if (!state) return null;
  const engaged = !!state.kill_switch;
  const spend = state.total_spend_inr || 0;
  const cap = state.spend_ceiling_inr;
  const pct = cap ? Math.min(100, Math.round((spend / cap) * 100)) : 0;

  const apply = async (patch) => { setBusy(true); try { await onChange(patch); } finally { setBusy(false); } };

  return (
    <Paper variant="outlined" sx={{ p: 2, borderRadius: 2, borderColor: engaged ? "#ef4444" : t.border, mb: 2 }}>
      <Stack direction="row" alignItems="center" justifyContent="space-between" flexWrap="wrap" gap={1}>
        <Stack direction="row" spacing={1} alignItems="center">
          <PowerIcon fontSize="small" sx={{ color: engaged ? "#ef4444" : t.sub }} />
          <Typography sx={{ fontSize: 14, fontWeight: 800, color: t.text }}>Spend kill switch</Typography>
        </Stack>
        <FormControlLabel
          control={<Switch checked={engaged} color="error" disabled={busy} onChange={(e) => apply({ kill_switch: e.target.checked })} />}
          label={<Typography sx={{ fontSize: 13, fontWeight: 700, color: engaged ? "#ef4444" : t.sub }}>{engaged ? "Generation halted" : "Halt all generation"}</Typography>}
        />
      </Stack>

      {engaged && (
        <Alert severity="error" sx={{ mt: 1 }}>
          Generation is halted{state.kill_reason ? ` — ${state.kill_reason}` : ""}. Turn the switch off (and/or raise the ceiling) to resume.
        </Alert>
      )}

      <Box sx={{ mt: 1.5 }}>
        <Stack direction="row" justifyContent="space-between" sx={{ mb: 0.5 }}>
          <Typography sx={{ fontSize: 12, color: t.sub }}>Total spend</Typography>
          <Typography sx={{ fontSize: 12, fontWeight: 700, color: pct >= 100 ? "#ef4444" : t.text }}>
            ₹{spend.toFixed(2)}{cap ? ` / ₹${cap.toFixed(2)}` : " (no ceiling)"}
          </Typography>
        </Stack>
        {cap ? <LinearProgress variant="determinate" value={pct} color={pct >= 100 ? "error" : "primary"} sx={{ height: 6, borderRadius: 3 }} /> : null}
      </Box>

      <Stack direction="row" spacing={1} alignItems="center" sx={{ mt: 1.5 }}>
        <TextField
          size="small" type="number" label="Spend ceiling (₹)" value={ceiling}
          onChange={(e) => setCeiling(e.target.value)} sx={{ maxWidth: 200 }} disabled={busy}
        />
        <Button variant="outlined" size="small" disabled={busy} onClick={() => apply({ spend_ceiling_inr: Number(ceiling) || 0 })}>
          Save ceiling
        </Button>
      </Stack>
    </Paper>
  );
}

// ── Root ──────────────────────────────────────────────────────────────────────
export default function ProductReelsPage() {
  const { dark } = useThemeController();
  const t = tokens(dark);
  const muiTheme = useMemo(() => makeMuiTheme(dark), [dark]);

  const [cfg, setCfg] = useState(null);
  const [templates, setTemplates] = useState([]);
  const [reels, setReels] = useState([]);
  const [killState, setKillState] = useState(null);
  const [loading, setLoading] = useState(true);
  const [view, setView] = useState("list"); // list | create | processing | playback
  const [activeReelId, setActiveReelId] = useState(null);
  const [scopedSegmentId, setScopedSegmentId] = useState(null);

  const refreshList = useCallback(async () => {
    try { setReels(await listReels()); } catch { /* ignore */ }
  }, []);
  const refreshKill = useCallback(async () => {
    try { setKillState(await getKillSwitch()); } catch { /* ignore */ }
  }, []);
  const changeKill = useCallback(async (patch) => {
    try { setKillState(await setKillSwitch(patch)); } catch { /* ignore */ }
  }, []);

  useEffect(() => {
    (async () => {
      try {
        const [c, tm] = await Promise.all([getReelsConfig(), getMotionTemplates()]);
        setCfg(c);
        setTemplates(tm.templates || []);
        await Promise.all([refreshList(), refreshKill()]);
      } finally {
        setLoading(false);
      }
    })();
  }, [refreshList, refreshKill]);

  const openReel = (id) => { setActiveReelId(id); setView("playback"); };
  const goProcessing = (id, segId = null) => { setActiveReelId(id); setScopedSegmentId(segId); setView("processing"); };

  if (loading) {
    return (
      <ThemeProvider theme={muiTheme}>
        <Box sx={{ display: "flex", justifyContent: "center", py: 8 }}><CircularProgress /></Box>
      </ThemeProvider>
    );
  }

  return (
    <ThemeProvider theme={muiTheme}>
      <Box sx={{ maxWidth: 960, mx: "auto", pb: 6 }}>
        <KillSwitchPanel t={t} state={killState} onChange={changeKill} />
        {killState?.kill_switch && (
          <Alert severity="warning" sx={{ mb: 2 }}>
            New reels and segment regenerations are blocked while the kill switch is engaged.
          </Alert>
        )}

        {view === "list" && (
          <Box>
            <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ mb: 2 }}>
              <Stack direction="row" spacing={1.25} alignItems="center">
                <MovieIcon sx={{ color: "primary.main" }} />
                <Box>
                  <Typography sx={{ fontSize: 20, fontWeight: 800, color: t.text }}>AI Product Reels</Typography>
                  <Typography sx={{ fontSize: 13, color: t.sub }}>
                    60-second product intros with Hindi voiceover · 720p · fixed intro/outro reused
                  </Typography>
                </Box>
              </Stack>
              <Stack direction="row" spacing={1}>
                <IconButton onClick={refreshList} sx={{ color: t.sub }}><RefreshIcon /></IconButton>
                <Button variant="contained" startIcon={<AddIcon />} onClick={() => setView("create")}>New reel</Button>
              </Stack>
            </Stack>

            {reels.length === 0 ? (
              <Paper variant="outlined" sx={{ p: 4, borderRadius: 2, borderColor: t.border, textAlign: "center" }}>
                <MovieIcon sx={{ fontSize: 42, color: t.sub, mb: 1 }} />
                <Typography sx={{ fontSize: 15, fontWeight: 700, color: t.text }}>No reels yet</Typography>
                <Typography sx={{ fontSize: 13, color: t.sub, mb: 2 }}>Upload 5–6 product photos to generate your first reel.</Typography>
                <Button variant="contained" startIcon={<AddIcon />} onClick={() => setView("create")}>New reel</Button>
              </Paper>
            ) : (
              <Stack spacing={1}>
                {reels.map((r) => (
                  <Paper
                    key={r.id} variant="outlined"
                    sx={{ p: 1.5, borderRadius: 2, borderColor: t.border, display: "flex", alignItems: "center", justifyContent: "space-between", cursor: "pointer" }}
                    onClick={() => openReel(r.id)}
                  >
                    <Stack direction="row" spacing={1.5} alignItems="center" sx={{ minWidth: 0 }}>
                      <PlayIcon sx={{ color: "primary.main" }} />
                      <Box sx={{ minWidth: 0 }}>
                        <Typography sx={{ fontSize: 14, fontWeight: 700, color: t.text, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {r.title || "Untitled reel"}
                        </Typography>
                        <Typography sx={{ fontSize: 12, color: t.sub }}>
                          {new Date(r.created_at).toLocaleString()} · ₹{r.total_cost.toFixed(2)}
                        </Typography>
                      </Box>
                    </Stack>
                    <Chip size="small" label={statusLabel(r.status)} color={statusColor(r.status)} />
                  </Paper>
                ))}
              </Stack>
            )}
          </Box>
        )}

        {view === "create" && (
          <CreateView
            cfg={cfg} templates={templates} t={t}
            onCancel={() => setView("list")}
            onCreated={(id) => { refreshList(); goProcessing(id); }}
          />
        )}

        {view === "processing" && activeReelId && (
          <ProcessingView
            reelId={activeReelId} t={t} scopedSegmentId={scopedSegmentId}
            onBack={() => { setScopedSegmentId(null); setView("list"); refreshList(); }}
            onReady={() => { setScopedSegmentId(null); openReel(activeReelId); refreshList(); }}
          />
        )}

        {view === "playback" && activeReelId && (
          <PlaybackView
            reelId={activeReelId} t={t} templates={templates}
            onBack={() => { setView("list"); refreshList(); }}
            onEditStart={(segId) => { if (segId) goProcessing(activeReelId, segId); }}
          />
        )}
      </Box>
    </ThemeProvider>
  );
}
