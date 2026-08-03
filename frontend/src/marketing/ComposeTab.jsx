// src/marketing/ComposeTab.jsx
// Post to Instagram and Facebook by hand.
//
// This exists so a channel can be proven before the agents are let near it — and
// it stays useful afterwards for the posts you'd rather write yourself. It runs
// through the same adapters the Social Media Manager uses, so what works here
// works there.
//
// Accounts that are NOT Live still appear: "Live" means agents may act, and a
// person clicking Post has already said so directly. Blocking manual posts on it
// would defeat the point of the tab.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box, Paper, Typography, Stack, Button, Chip, Alert, TextField, Checkbox,
  FormControlLabel, CircularProgress, LinearProgress, Divider, Link, Tooltip,
} from "@mui/material";
import {
  Send as SendIcon, CloudUpload as UploadIcon, Delete as DeleteIcon,
  Refresh as RefreshIcon, Launch as LaunchIcon, CheckCircle as OkIcon,
  ErrorOutline as FailIcon,
} from "@mui/icons-material";
import {
  getComposeTargets, uploadComposeMedia, publishNow, resolveMediaUrl,
  PLATFORM_LABELS,
} from "./marketingApi";

const IG_CAPTION_LIMIT = 2200;

export default function ComposeTab({ t }) {
  const [targets, setTargets] = useState([]);
  const [selected, setSelected] = useState([]);
  const [caption, setCaption] = useState("");
  const [media, setMedia] = useState(null);
  const [uploadPct, setUploadPct] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [posting, setPosting] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);
  const fileRef = useRef(null);

  const load = useCallback(async () => {
    try {
      const data = await getComposeTargets();
      setTargets(data.targets || []);
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load your accounts.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const toggle = (id) =>
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));

  const chosen = useMemo(
    () => targets.filter((x) => selected.includes(x.connection_id)),
    [targets, selected],
  );

  // Instagram has no text-only post, so selecting one without media is a
  // guaranteed failure. Catch it here rather than after a round trip.
  const needsMedia = chosen.some((c) => c.requires_media);
  const igSelected = chosen.some((c) => c.platform === "instagram");
  const captionTooLong = igSelected && caption.length > IG_CAPTION_LIMIT;

  const blocker = !chosen.length
    ? "Pick at least one account."
    : needsMedia && !media
    ? "Instagram needs a photo or video."
    : !caption.trim() && !media
    ? "Add a caption or a photo/video."
    : captionTooLong
    ? `Instagram captions max out at ${IG_CAPTION_LIMIT} characters.`
    : "";

  const onPick = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setUploadPct(0);
    setError("");
    try {
      setMedia(await uploadComposeMedia(file, setUploadPct));
    } catch (err) {
      setError(err?.response?.data?.detail || "Upload failed.");
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const post = async () => {
    setPosting(true);
    setError("");
    setResult(null);
    try {
      const res = await publishNow({
        connection_ids: selected,
        caption,
        media_url: media?.url || null,
        media_kind: media?.kind || "none",
      });
      setResult(res);
      if (res.all_ok) {
        setCaption("");
        setMedia(null);
        setSelected([]);
      }
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not post.");
    } finally {
      setPosting(false);
    }
  };

  if (loading) {
    return <Stack alignItems="center" py={6}><CircularProgress /></Stack>;
  }

  return (
    <Stack spacing={2.5}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}

      {result && (
        <Alert severity={result.all_ok ? "success" : "warning"}
               onClose={() => setResult(null)}>
          <Stack spacing={0.5}>
            {Object.entries(result.results || {}).map(([platform, r]) => (
              <Stack key={platform} direction="row" spacing={1} alignItems="center">
                {r.ok ? <OkIcon fontSize="small" color="success" />
                      : <FailIcon fontSize="small" color="error" />}
                <Typography variant="body2">
                  <strong>{PLATFORM_LABELS[platform] || platform}</strong>
                  {r.connection ? ` (${r.connection})` : ""}:{" "}
                  {r.ok ? (
                    r.permalink ? (
                      <Link href={r.permalink} target="_blank" rel="noopener">
                        posted — view <LaunchIcon sx={{ fontSize: 11 }} />
                      </Link>
                    ) : "posted"
                  ) : r.error}
                </Typography>
              </Stack>
            ))}
          </Stack>
        </Alert>
      )}

      {targets.length === 0 && (
        <Alert severity="info">
          No Instagram or Facebook accounts connected yet. Add one on the
          Connections tab, then come back here.
        </Alert>
      )}

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" mb={1.5}>
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Post to
          </Typography>
          <Button size="small" startIcon={<RefreshIcon />} onClick={load}>Refresh</Button>
        </Stack>

        <Stack spacing={1}>
          {targets.map((x) => (
            <Paper key={x.connection_id} variant="outlined"
                   sx={{ px: 2, py: 1, borderColor: t.border, bgcolor: t.slot,
                         opacity: x.can_post ? 1 : 0.55 }}>
              <Stack direction="row" alignItems="center" spacing={1} flexWrap="wrap" useFlexGap>
                <FormControlLabel
                  sx={{ flex: 1, mr: 0 }}
                  control={
                    <Checkbox
                      size="small"
                      checked={selected.includes(x.connection_id)}
                      disabled={!x.can_post}
                      onChange={() => toggle(x.connection_id)}
                    />
                  }
                  label={
                    <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                      <Typography sx={{ fontWeight: 600 }}>{x.label}</Typography>
                      <Chip size="small" label={x.platform_label} />
                      {!x.live_enabled && (
                        <Tooltip title="Agents can't post here yet, but you can.">
                          <Chip size="small" variant="outlined" label="draft" />
                        </Tooltip>
                      )}
                    </Stack>
                  }
                />
                {!x.can_post && (
                  <Typography variant="caption" color="error">{x.reason}</Typography>
                )}
              </Stack>
            </Paper>
          ))}
        </Stack>
      </Paper>

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Typography variant="h6" sx={{ fontWeight: 700, mb: 1.5 }}>
          Photo or video
        </Typography>

        {media ? (
          <Stack direction={{ xs: "column", sm: "row" }} spacing={2} alignItems="flex-start">
            <Box sx={{ width: 180, borderRadius: 1.5, overflow: "hidden",
                       bgcolor: t.slot, flexShrink: 0 }}>
              {media.kind === "video" ? (
                <video src={resolveMediaUrl(media.url)} controls
                       style={{ width: "100%", display: "block" }} />
              ) : (
                <img src={resolveMediaUrl(media.url)} alt="preview"
                     style={{ width: "100%", display: "block" }} />
              )}
            </Box>
            <Box sx={{ flex: 1 }}>
              <Typography variant="body2" sx={{ fontWeight: 600 }}>
                {media.kind === "video" ? "Video" : "Image"} ready
              </Typography>
              <Typography variant="caption" sx={{ color: t.sub, display: "block" }}>
                {(media.bytes / 1048576).toFixed(2)} MB
              </Typography>
              <Button size="small" color="error" startIcon={<DeleteIcon />}
                      sx={{ mt: 1 }} onClick={() => setMedia(null)}>
                Remove
              </Button>
            </Box>
          </Stack>
        ) : (
          <>
            <Button variant="outlined" component="label" startIcon={<UploadIcon />}
                    disabled={uploading}>
              {uploading ? "Uploading…" : "Choose a file"}
              <input ref={fileRef} hidden type="file"
                     accept="image/jpeg,image/png,image/webp,video/mp4,video/quicktime"
                     onChange={onPick} />
            </Button>
            <Typography variant="caption" sx={{ color: t.sub, display: "block", mt: 1 }}>
              JPG, PNG, WebP, MP4 or MOV. Facebook can post text on its own;
              Instagram always needs an image or video.
            </Typography>
          </>
        )}
        {uploading && (
          <LinearProgress variant="determinate" value={uploadPct} sx={{ mt: 2 }} />
        )}
      </Paper>

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Typography variant="h6" sx={{ fontWeight: 700, mb: 1.5 }}>
          Caption
        </Typography>
        <TextField
          fullWidth multiline minRows={5} value={caption}
          onChange={(e) => setCaption(e.target.value)}
          placeholder="What do you want to say?"
          error={captionTooLong}
          helperText={
            igSelected
              ? `${caption.length} / ${IG_CAPTION_LIMIT} characters (Instagram limit)`
              : `${caption.length} characters`
          }
        />
      </Paper>

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction={{ xs: "column", sm: "row" }} spacing={2} alignItems="center">
          <Box sx={{ flex: 1 }}>
            <Typography variant="body2" sx={{ color: t.sub }}>
              {blocker || (
                <>
                  Posting to <strong>{chosen.map((c) => c.label).join(", ")}</strong>
                  {" "}— this goes out immediately.
                </>
              )}
            </Typography>
          </Box>
          <Button
            variant="contained" size="large" startIcon={<SendIcon />}
            disabled={!!blocker || posting || uploading}
            onClick={post}
            sx={{ minWidth: 180 }}
          >
            {posting ? "Posting…" : "Post now"}
          </Button>
        </Stack>
      </Paper>
    </Stack>
  );
}
