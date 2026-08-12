// src/reels/ProductReelsPage.jsx
// Super-admin-only workspace for the AI Product Reels feature. Five flow states:
// list → create (pick products/photos, write the narration) → review (the exact
// Seedance prompt, editable, approve = spend) → processing (poll) → playback
// (with an in-place revise-and-regenerate).
//
// Creating a reel never spends money — it only preprocesses reference photos and
// drafts a prompt. Generation is Seedance's single call: it composes every shot
// itself from the reference photos and narrates the script itself
// (generate_audio=true), so there is no per-segment progress list and no fixed
// intro/outro to manage — just one video coming back.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box, Paper, Typography, Button, TextField, MenuItem, Chip, IconButton,
  Stack, CircularProgress, LinearProgress, Divider, Tooltip, Alert,
  Switch, FormControlLabel, ThemeProvider, createTheme,
} from "@mui/material";
import {
  Movie as MovieIcon, CloudUpload as UploadIcon, Add as AddIcon,
  Delete as DeleteIcon, PlayCircle as PlayIcon, Edit as EditIcon,
  Refresh as RefreshIcon, ArrowBack as BackIcon,
  PowerSettingsNew as PowerIcon, TextFields as TextIcon,
  Check as ApproveIcon, Close as RejectIcon,
  Download as DownloadIcon, OpenInNew as OpenIcon,
} from "@mui/icons-material";
import { useThemeController } from "../dashboard/theme";
import ProductPicker from "../marketing/ProductPicker";
import {
  getReelsConfig, listReels, getReel, getReelStatus, createReel, patchReel,
  approveReel, rejectReel, resolveMediaUrl, downloadUrl, statusLabel, isTerminal,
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

function statusColor(status) {
  if (status === "ready") return "success";
  if (status === "failed" || status === "halted" || status === "rejected") return "error";
  if (status === "needs_review") return "warning";
  if (status === "pending_approval") return "info";
  return "primary";
}

const POSITIONS = [
  "top-left", "top-center", "top-right",
  "center",
  "bottom-left", "bottom-center", "bottom-right",
];

// ── Extra screenshot uploads (no per-photo metadata — Seedance owns the shots) ─
function PhotoUploadGrid({ files, onChange, t, max }) {
  const urls = useMemo(() => files.map((f) => URL.createObjectURL(f)), [files]);
  useEffect(() => () => urls.forEach((u) => URL.revokeObjectURL(u)), [urls]);

  const addFiles = (fileList) => onChange([...files, ...Array.from(fileList)].slice(0, Math.max(files.length, max)));
  const remove = (idx) => onChange(files.filter((_, i) => i !== idx));

  return (
    <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
      {files.map((f, i) => (
        <Box key={i} sx={{ position: "relative", width: 84, height: 84 }}>
          <Box component="img" src={urls[i]} alt={`Screenshot ${i + 1}`}
               sx={{ width: "100%", height: "100%", objectFit: "cover", borderRadius: 2, border: `1px solid ${t.border}` }} />
          <IconButton size="small" onClick={() => remove(i)}
                      sx={{ position: "absolute", top: -8, right: -8, width: 22, height: 22,
                            bgcolor: t.card, border: `1px solid ${t.border}`,
                            "&:hover": { bgcolor: t.card } }}>
            <DeleteIcon sx={{ fontSize: 13 }} />
          </IconButton>
        </Box>
      ))}
      {files.length < max && (
        <Box component="label" sx={{
          width: 84, height: 84, borderRadius: 2, border: `1px dashed ${t.border}`,
          display: "flex", alignItems: "center", justifyContent: "center",
          cursor: "pointer", color: t.sub, background: t.slot,
        }}>
          <UploadIcon fontSize="small" />
          <input type="file" accept="image/png,image/jpeg,image/webp" multiple hidden
                 onChange={(e) => e.target.files?.length && addFiles(e.target.files)} />
        </Box>
      )}
    </Stack>
  );
}

// ── Create flow (draft only — no spend) ────────────────────────────────────────
function CreateView({ cfg, t, onCreated, onCancel }) {
  const [title, setTitle] = useState("");
  const [script, setScript] = useState("");
  const [prompt, setPrompt] = useState("");
  const [language, setLanguage] = useState(cfg?.default_language || "hi");
  const [quality, setQuality] = useState(cfg?.default_quality || "720p");
  const [productIds, setProductIds] = useState([]);
  const [photos, setPhotos] = useState([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const maxPhotos = cfg?.max_photos || 10;
  const minPhotos = cfg?.min_photos || 1;
  const photoSlotsLeft = Math.max(0, maxPhotos - productIds.length);

  const submit = async () => {
    setError("");
    if (!script.trim()) {
      setError("Add the narration line the video should speak.");
      return;
    }
    if (productIds.length === 0 && photos.length === 0) {
      setError(`Pick at least one product and/or upload a screenshot (min ${minPhotos} reference photo).`);
      return;
    }
    setSubmitting(true);
    try {
      const data = await createReel({
        title, script, narrationLanguage: language, videoQuality: quality,
        productIds, prompt, photos,
      });
      onCreated(data.reel.id);
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not create the reel.");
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

      <TextField fullWidth size="small" label="Reel title (optional)" value={title}
                 onChange={(e) => setTitle(e.target.value)} sx={{ mb: 2.5 }} />

      <ProductPicker
        t={t} selected={productIds} onChange={setProductIds}
        title="Products for this reel"
        hint="Picked products' own catalogue photos become Seedance's reference images, so the video is anchored to the real product — same as the Content Creator's picker."
      />

      <Typography sx={{ fontSize: 13, fontWeight: 700, color: t.sub, mt: 2.5, mb: 1 }}>
        Extra screenshots (optional) — {photos.length}/{photoSlotsLeft}
      </Typography>
      <PhotoUploadGrid files={photos} onChange={setPhotos} t={t} max={photoSlotsLeft} />

      <TextField
        fullWidth multiline minRows={2} sx={{ mt: 2.5 }}
        label="Narration — exactly what the video should say"
        value={script} onChange={(e) => setScript(e.target.value)}
        placeholder="e.g. Meet the DaSh Smart Printer — fast, reliable billing for every counter."
      />
      <TextField
        fullWidth multiline minRows={3} sx={{ mt: 2 }}
        label="Creative brief (optional — leave blank and we'll draft one)"
        value={prompt} onChange={(e) => setPrompt(e.target.value)}
        placeholder="Seedance decides the shots either way — describe a mood, setting or angle only if you have one in mind."
      />

      <Stack direction={{ xs: "column", sm: "row" }} spacing={1.5} sx={{ mt: 2 }}>
        <TextField select fullWidth size="small" label="Narration language" value={language}
                   onChange={(e) => setLanguage(e.target.value)}>
          {(cfg?.language_options || []).map((l) => (
            <MenuItem key={l.id} value={l.id}>{l.label}</MenuItem>
          ))}
        </TextField>
        <TextField select fullWidth size="small" label="Video quality" value={quality}
                   onChange={(e) => setQuality(e.target.value)}>
          {(cfg?.quality_options || []).map((q) => (
            <MenuItem key={q.id} value={q.id}>{q.label}</MenuItem>
          ))}
        </TextField>
      </Stack>

      {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}

      <Divider sx={{ my: 2, borderColor: t.border }} />
      <Stack direction="row" spacing={1.5} justifyContent="flex-end">
        <Button onClick={onCancel} disabled={submitting}>Cancel</Button>
        <Button
          variant="contained" onClick={submit} disabled={submitting}
          startIcon={submitting ? <CircularProgress size={16} color="inherit" /> : <MovieIcon />}
        >
          {submitting ? "Preparing…" : "Continue to review"}
        </Button>
      </Stack>
    </Box>
  );
}

// ── The prompt review/approve card (shown fresh, and again on "Revise") ───────
// Approving is the moment money is spent, so the exact instruction Seedance will
// generate from — and the exact line it will narrate — has to be readable and
// fixable right here, not summarised. Mirrors marketing/CreativePromptEditor.
function ReviewCard({ reel, photos, cfg, t, onSaved, onApproved, onRejected }) {
  const [script, setScript] = useState(reel.script || "");
  const [prompt, setPrompt] = useState(reel.prompt || "");
  const [language, setLanguage] = useState(reel.narration_language || cfg?.default_language || "hi");
  const [quality, setQuality] = useState(reel.video_quality || cfg?.default_quality || "720p");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setScript(reel.script || "");
    setPrompt(reel.prompt || "");
    setLanguage(reel.narration_language || cfg?.default_language || "hi");
    setQuality(reel.video_quality || cfg?.default_quality || "720p");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reel.id]);

  const dirty =
    script !== (reel.script || "") ||
    prompt !== (reel.prompt || "") ||
    language !== (reel.narration_language || "") ||
    quality !== (reel.video_quality || "");

  const currentPatch = { script, prompt, narration_language: language, video_quality: quality };

  const save = async () => {
    setBusy(true);
    setError("");
    try {
      const data = await patchReel(reel.id, currentPatch);
      onSaved(data.reel);
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not save changes.");
    } finally {
      setBusy(false);
    }
  };

  const approve = async () => {
    setBusy(true);
    setError("");
    try {
      if (dirty) await patchReel(reel.id, currentPatch);
      const data = await approveReel(reel.id);
      onApproved(data.reel);
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not start generation.");
    } finally {
      setBusy(false);
    }
  };

  const reject = async () => {
    setBusy(true);
    setError("");
    try {
      const data = await rejectReel(reel.id);
      onRejected(data.reel);
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not reject.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Paper variant="outlined" sx={{ p: 2, borderRadius: 2, borderColor: t.border, bgcolor: t.card }}>
      {photos?.length > 0 && (
        <Stack direction="row" spacing={1} sx={{ overflowX: "auto", pb: 1.5 }}>
          {photos.map((p) => (
            <Box key={p.id} component="img" src={resolveMediaUrl(p.source_photo_url)} alt=""
                 sx={{ width: 64, height: 64, objectFit: "cover", borderRadius: 1.5, flexShrink: 0,
                       border: `1px solid ${t.border}` }} />
          ))}
        </Stack>
      )}

      <Typography variant="caption" sx={{ color: t.sub, display: "block", mb: 1.5 }}>
        {reel.editable
          ? "This is the exact instruction Seedance will generate from, and the exact line it will narrate. Change anything that looks wrong before you approve — nothing is spent until then."
          : "This reel has already been generated; its prompt is kept as the record of what produced the video."}
      </Typography>

      <TextField
        fullWidth multiline minRows={4} maxRows={12} label="Creative prompt"
        value={prompt} disabled={!reel.editable || busy}
        onChange={(e) => setPrompt(e.target.value)}
        sx={{ mb: 1.5, "& textarea": { fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", fontSize: 12.5, lineHeight: 1.6 } }}
      />
      <TextField
        fullWidth multiline minRows={2} label="Narration"
        value={script} disabled={!reel.editable || busy}
        onChange={(e) => setScript(e.target.value)} sx={{ mb: 1.5 }}
      />

      <Stack direction={{ xs: "column", sm: "row" }} spacing={1.5} sx={{ mb: 1.5 }}>
        <TextField select fullWidth size="small" label="Narration language" value={language}
                   disabled={!reel.editable || busy} onChange={(e) => setLanguage(e.target.value)}>
          {(cfg?.language_options || []).map((l) => (
            <MenuItem key={l.id} value={l.id}>{l.label}</MenuItem>
          ))}
        </TextField>
        <TextField select fullWidth size="small" label="Video quality" value={quality}
                   disabled={!reel.editable || busy} onChange={(e) => setQuality(e.target.value)}>
          {(cfg?.quality_options || []).map((q) => (
            <MenuItem key={q.id} value={q.id}>{q.label}</MenuItem>
          ))}
        </TextField>
      </Stack>

      {error && <Alert severity="error" sx={{ mb: 1.5 }}>{error}</Alert>}

      {reel.editable && (
        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
          <Button size="small" variant="outlined" disabled={!dirty || busy} onClick={save}>
            Save changes
          </Button>
          {reel.approvable && (
            <Button size="small" variant="contained" color="success" startIcon={<ApproveIcon />}
                    disabled={busy} onClick={approve}>
              Approve &amp; generate · ~₹{(cfg?.estimated_cost_inr || 0).toFixed(2)}
            </Button>
          )}
          {reel.status === "pending_approval" && (
            <Button size="small" variant="outlined" color="error" startIcon={<RejectIcon />}
                    disabled={busy} onClick={reject}>
              Reject
            </Button>
          )}
          {dirty && (
            <Typography variant="caption" sx={{ color: "warning.main" }}>
              Unsaved — approving now will also save these changes.
            </Typography>
          )}
        </Stack>
      )}
    </Paper>
  );
}

function ReviewView({ reelId, cfg, t, onBack, onApproved }) {
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setDetail(await getReel(reelId));
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not load the reel.");
    }
  }, [reelId]);
  useEffect(() => { load(); }, [load]);

  return (
    <Box>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 2 }}>
        <IconButton onClick={onBack} sx={{ color: t.sub }}><BackIcon /></IconButton>
        <Typography sx={{ fontSize: 20, fontWeight: 800, color: t.text }}>Review before generating</Typography>
      </Stack>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {!detail ? (
        <Stack alignItems="center" py={6}><CircularProgress /></Stack>
      ) : (
        <ReviewCard
          reel={detail.reel} photos={detail.photos} cfg={cfg} t={t}
          onSaved={(r) => setDetail((d) => ({ ...d, reel: r }))}
          onApproved={() => onApproved(reelId)}
          onRejected={onBack}
        />
      )}
    </Box>
  );
}

// ── Processing flow (one job, no per-segment list) ─────────────────────────────
// A generation genuinely can take several minutes, but the loading screen must
// never just hang silently if something's actually wrong — a server restart or
// crash kills the backend worker mid-flight with no chance to report an error
// (that happened live 2026-08-13). So this tracks two failure modes on its own,
// independent of what the backend reports: repeated poll failures (can't even
// reach the server to check), and elapsed time (the backend's own worst-case
// bound, so past this the reel is either done or the server-side sweep will
// mark it failed on its next restart — either way, sitting on this screen isn't
// telling the reader anything true anymore).
const POLL_FAIL_WARNING_AT = 3;
const STILL_WORKING_AFTER_MS = 4 * 60 * 1000;   // reassure, keep polling
const GIVE_UP_POLLING_AFTER_MS = 32 * 60 * 1000; // stop hammering the server

function ProcessingView({ reelId, t, onReady, onBack }) {
  const [status, setStatus] = useState(null);
  const [pollError, setPollError] = useState("");
  const [elapsedMs, setElapsedMs] = useState(0);
  const timer = useRef(null);
  const tickTimer = useRef(null);
  const startedAt = useRef(Date.now());
  const failures = useRef(0);

  const poll = useCallback(async () => {
    try {
      const s = await getReelStatus(reelId);
      failures.current = 0;
      setPollError("");
      setStatus(s);
      if (isTerminal(s.status)) {
        clearInterval(timer.current);
        clearInterval(tickTimer.current);
        onReady(s.status);
      }
    } catch (e) {
      failures.current += 1;
      if (failures.current >= POLL_FAIL_WARNING_AT) {
        setPollError(
          e?.response?.data?.detail ||
          "Can't reach the server to check progress right now.",
        );
      }
    }
  }, [reelId, onReady]);

  useEffect(() => {
    poll();
    timer.current = setInterval(poll, 4000);
    tickTimer.current = setInterval(() => {
      const ms = Date.now() - startedAt.current;
      setElapsedMs(ms);
      if (ms >= GIVE_UP_POLLING_AFTER_MS) {
        clearInterval(timer.current);
        clearInterval(tickTimer.current);
      }
    }, 1000);
    return () => { clearInterval(timer.current); clearInterval(tickTimer.current); };
  }, [poll]);

  const stillWorking = elapsedMs >= STILL_WORKING_AFTER_MS && elapsedMs < GIVE_UP_POLLING_AFTER_MS;
  const gaveUp = elapsedMs >= GIVE_UP_POLLING_AFTER_MS;
  const elapsedMin = Math.floor(elapsedMs / 60000);

  return (
    <Box>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 2 }}>
        <IconButton onClick={onBack} sx={{ color: t.sub }}><BackIcon /></IconButton>
        <Typography sx={{ fontSize: 20, fontWeight: 800, color: t.text }}>Generating…</Typography>
      </Stack>
      <Paper variant="outlined" sx={{ p: 4, borderRadius: 2, borderColor: t.border, textAlign: "center" }}>
        {!gaveUp && <CircularProgress sx={{ mb: 2 }} />}
        <Typography sx={{ fontSize: 15, fontWeight: 700, color: t.text }}>
          {gaveUp ? "Still not done" : statusLabel(status?.status)}
        </Typography>
        <Typography variant="caption" sx={{ color: t.sub, display: "block", mt: 0.5 }}>
          Seedance composes every shot and the narration itself — this usually takes a few minutes.
        </Typography>
        {elapsedMin > 0 && (
          <Typography variant="caption" sx={{ color: t.sub, display: "block", mt: 0.5 }}>
            {elapsedMin} minute{elapsedMin === 1 ? "" : "s"} elapsed
          </Typography>
        )}
        {status?.drift_score != null && (
          <Chip sx={{ mt: 1.5 }} size="small" variant="outlined"
                label={`fidelity ${Math.round(status.drift_score * 100)}%`} />
        )}
      </Paper>

      {pollError && (
        <Alert severity="warning" sx={{ mt: 2 }}>
          {pollError} Still trying in the background — you can also come back to this reel from the
          list later; nothing here is lost by leaving.
        </Alert>
      )}
      {!pollError && stillWorking && (
        <Alert severity="info" sx={{ mt: 2 }}>
          This is taking longer than usual. It can still finish normally — but if a generation is ever
          truly interrupted (a server restart, for instance), it's automatically marked failed rather
          than spinning forever, so it's always safe to check back later instead of waiting here.
        </Alert>
      )}
      {gaveUp && (
        <Alert severity="warning" sx={{ mt: 2 }}>
          This has run far longer than a generation ever legitimately takes, so this page has stopped
          checking. Go back to the list and reopen the reel — if it's stuck, it will already show (or
          shortly show) as failed, ready to revise and try again.
        </Alert>
      )}
      {status?.error && <Alert severity="warning" sx={{ mt: 2 }}>{status.error}</Alert>}
    </Box>
  );
}

// ── Text-overlay editor (zero-cost compositing layer, unchanged) ──────────────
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

// ── Playback flow, with an in-place revise-and-regenerate ─────────────────────
function PlaybackView({ reelId, cfg, t, onBack, onRevised }) {
  const [detail, setDetail] = useState(null);
  const [revising, setRevising] = useState(false);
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
  const { reel, photos } = detail;
  const finalUrl = reel.final_video_url
    ? resolveMediaUrl(reel.final_video_url) + (videoVersion ? `?v=${videoVersion}` : "")
    : "";

  return (
    <Box>
      <Stack
        direction={{ xs: "column", sm: "row" }}
        alignItems={{ xs: "flex-start", sm: "center" }}
        justifyContent="space-between" spacing={1} sx={{ mb: 2 }}
      >
        <Stack direction="row" alignItems="center" spacing={1} sx={{ minWidth: 0, maxWidth: "100%" }}>
          <IconButton onClick={onBack} sx={{ color: t.sub, flexShrink: 0 }}><BackIcon /></IconButton>
          <Typography sx={{
            fontSize: { xs: 17, sm: 20 }, fontWeight: 800, color: t.text,
            overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
          }}>
            {reel.title || "Product reel"}
          </Typography>
        </Stack>
        <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
          <Chip size="small" label={statusLabel(reel.status)} color={statusColor(reel.status)} />
          <Tooltip title="Total OpenRouter spend for this reel">
            <Chip
              size="small" variant="outlined"
              color={reel.over_budget ? "error" : "default"}
              label={`₹${reel.total_cost.toFixed(2)}${reel.budget_ceiling ? ` / ₹${reel.budget_ceiling}` : ""}`}
            />
          </Tooltip>
          {reel.drift_score != null && (
            <Tooltip title="Product-fidelity similarity vs your reference photos">
              <Chip size="small" variant="outlined" label={`fidelity ${Math.round(reel.drift_score * 100)}%`} />
            </Tooltip>
          )}
        </Stack>
      </Stack>

      {finalUrl ? (
        <>
          {/* 9:16 footage is tall — a full-width vertical video on a phone is
              taller than the screen, pushing the controls and the buttons below
              out of reach. Capped against the viewport on xs, fixed on desktop.
              The rule lives in sx (not the style prop) so it can be responsive. */}
          <Box sx={{
            borderRadius: 2, overflow: "hidden", background: "#000", mb: 1.5,
            display: "flex", justifyContent: "center",
            "& video": {
              width: "100%", display: "block", objectFit: "contain",
              maxHeight: { xs: "60vh", sm: 560, md: 640 },
            },
          }}>
            <video src={finalUrl} controls playsInline preload="metadata" />
          </Box>
          <Stack direction={{ xs: "column", sm: "row" }} spacing={1} sx={{ mb: 2 }}>
            <Button
              variant="contained" startIcon={<DownloadIcon />}
              href={downloadUrl(reel.final_video_url, reel.title || "reel")}
              // Same-origin file served with Content-Disposition: attachment —
              // no new tab, straight to the browser's downloads.
              download
            >
              Download video
            </Button>
            <Button
              variant="outlined" startIcon={<OpenIcon />}
              href={finalUrl} target="_blank" rel="noopener noreferrer"
            >
              Open in new tab
            </Button>
          </Stack>
        </>
      ) : (
        <Alert severity="info" sx={{ mb: 2 }}>{reel.error || "The video is not available yet."}</Alert>
      )}
      {reel.status === "needs_review" && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          The product-fidelity check came back below threshold — check the video actually matches your
          product before using it.
        </Alert>
      )}

      <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 1 }}>
        <Typography sx={{ fontSize: 13, fontWeight: 700, color: t.sub, flex: 1 }}>Reference photos</Typography>
        {reel.editable && (
          <Button size="small" startIcon={<EditIcon />} onClick={() => setRevising((v) => !v)}>
            {revising ? "Hide" : "Revise & regenerate"}
          </Button>
        )}
      </Stack>
      <Stack direction="row" spacing={1} sx={{ overflowX: "auto", pb: 1 }}>
        {photos.map((p) => (
          <Box key={p.id} component="img" src={resolveMediaUrl(p.source_photo_url)} alt=""
               sx={{ width: 72, height: 72, objectFit: "cover", borderRadius: 1.5, flexShrink: 0,
                     border: `1px solid ${t.border}` }} />
        ))}
      </Stack>

      {revising && (
        <Box sx={{ mt: 1.5 }}>
          <ReviewCard
            reel={reel} photos={photos} cfg={cfg} t={t}
            onSaved={(r) => setDetail((d) => ({ ...d, reel: r }))}
            onApproved={() => { setRevising(false); onRevised(); }}
            onRejected={() => setRevising(false)}
          />
        </Box>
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

// ── Spend kill switch (global, super-admin — unchanged) ────────────────────────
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
  const [reels, setReels] = useState([]);
  const [killState, setKillState] = useState(null);
  const [loading, setLoading] = useState(true);
  const [view, setView] = useState("list"); // list | create | review | processing | playback
  const [activeReelId, setActiveReelId] = useState(null);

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
        setCfg(await getReelsConfig());
        await Promise.all([refreshList(), refreshKill()]);
      } finally {
        setLoading(false);
      }
    })();
  }, [refreshList, refreshKill]);

  const openReel = (id) => { setActiveReelId(id); setView("playback"); };
  const goReview = (id) => { setActiveReelId(id); setView("review"); };
  const goProcessing = (id) => { setActiveReelId(id); setView("processing"); };

  if (loading) {
    return (
      <ThemeProvider theme={muiTheme}>
        <Box sx={{ display: "flex", justifyContent: "center", py: 8 }}><CircularProgress /></Box>
      </ThemeProvider>
    );
  }

  return (
    <ThemeProvider theme={muiTheme}>
      {/* minWidth:0 + overflowX hidden so nothing inside (a long product name,
          the reference-photo strip) can push the page wider than the phone. */}
      <Box sx={{ maxWidth: 960, mx: "auto", pb: 6, minWidth: 0, overflowX: "hidden" }}>
        <KillSwitchPanel t={t} state={killState} onChange={changeKill} />
        {killState?.kill_switch && (
          <Alert severity="warning" sx={{ mb: 2 }}>
            New reels and regenerations are blocked while the kill switch is engaged.
          </Alert>
        )}

        {view === "list" && (
          <Box>
            <Stack
              direction={{ xs: "column", sm: "row" }}
              alignItems={{ xs: "stretch", sm: "center" }}
              justifyContent="space-between" spacing={1.5} sx={{ mb: 2 }}
            >
              <Stack direction="row" spacing={1.25} alignItems="flex-start" sx={{ minWidth: 0 }}>
                <MovieIcon sx={{ color: "primary.main", mt: 0.25, flexShrink: 0 }} />
                <Box sx={{ minWidth: 0 }}>
                  <Typography sx={{ fontSize: { xs: 18, sm: 20 }, fontWeight: 800, color: t.text }}>
                    AI Product Reels
                  </Typography>
                  <Typography sx={{ fontSize: 13, color: t.sub }}>
                    {cfg?.duration_seconds || 30}-second product reels · voiceover in Hindi or
                    English · nothing is generated until you approve it
                  </Typography>
                </Box>
              </Stack>
              <Stack direction="row" spacing={1} sx={{ flexShrink: 0 }}>
                <IconButton onClick={refreshList} sx={{ color: t.sub }}><RefreshIcon /></IconButton>
                <Button fullWidth variant="contained" startIcon={<AddIcon />}
                        onClick={() => setView("create")} sx={{ whiteSpace: "nowrap" }}>
                  New reel
                </Button>
              </Stack>
            </Stack>

            {reels.length === 0 ? (
              <Paper variant="outlined" sx={{ p: 4, borderRadius: 2, borderColor: t.border, textAlign: "center" }}>
                <MovieIcon sx={{ fontSize: 42, color: t.sub, mb: 1 }} />
                <Typography sx={{ fontSize: 15, fontWeight: 700, color: t.text }}>No reels yet</Typography>
                <Typography sx={{ fontSize: 13, color: t.sub, mb: 2 }}>
                  Pick a product and/or upload screenshots to draft your first reel.
                </Typography>
                <Button variant="contained" startIcon={<AddIcon />} onClick={() => setView("create")}>New reel</Button>
              </Paper>
            ) : (
              <Stack spacing={1}>
                {reels.map((r) => (
                  <Paper
                    key={r.id} variant="outlined"
                    sx={{
                      p: 1.5, borderRadius: 2, borderColor: t.border, display: "flex",
                      alignItems: "center", justifyContent: "space-between",
                      gap: 1, cursor: "pointer",
                    }}
                    onClick={() => (r.status === "pending_approval" ? goReview(r.id) : openReel(r.id))}
                  >
                    <Stack direction="row" spacing={1.5} alignItems="center" sx={{ minWidth: 0, flex: 1 }}>
                      <PlayIcon sx={{ color: "primary.main", flexShrink: 0 }} />
                      <Box sx={{ minWidth: 0 }}>
                        <Typography sx={{ fontSize: 14, fontWeight: 700, color: t.text, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {r.title || "Untitled reel"}
                        </Typography>
                        {/* Date only on wider screens — the full locale string
                            plus the cost squeezes the title to nothing on a phone. */}
                        <Typography sx={{ fontSize: 12, color: t.sub, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          <Box component="span" sx={{ display: { xs: "none", sm: "inline" } }}>
                            {new Date(r.created_at).toLocaleString()} ·{" "}
                          </Box>
                          <Box component="span" sx={{ display: { xs: "inline", sm: "none" } }}>
                            {new Date(r.created_at).toLocaleDateString()} ·{" "}
                          </Box>
                          ₹{r.total_cost.toFixed(2)}
                        </Typography>
                      </Box>
                    </Stack>
                    <Chip size="small" label={statusLabel(r.status)} color={statusColor(r.status)}
                          sx={{ flexShrink: 0, maxWidth: { xs: 120, sm: "none" } }} />
                  </Paper>
                ))}
              </Stack>
            )}
          </Box>
        )}

        {view === "create" && (
          <CreateView
            cfg={cfg} t={t}
            onCancel={() => setView("list")}
            onCreated={(id) => { refreshList(); goReview(id); }}
          />
        )}

        {view === "review" && activeReelId && (
          <ReviewView
            reelId={activeReelId} cfg={cfg} t={t}
            onBack={() => { setView("list"); refreshList(); }}
            onApproved={() => { goProcessing(activeReelId); refreshList(); }}
          />
        )}

        {view === "processing" && activeReelId && (
          <ProcessingView
            reelId={activeReelId} t={t}
            onBack={() => { setView("list"); refreshList(); }}
            onReady={() => { openReel(activeReelId); refreshList(); }}
          />
        )}

        {view === "playback" && activeReelId && (
          <PlaybackView
            reelId={activeReelId} cfg={cfg} t={t}
            onBack={() => { setView("list"); refreshList(); }}
            onRevised={() => goProcessing(activeReelId)}
          />
        )}
      </Box>
    </ThemeProvider>
  );
}
