// src/marketing/ContentTab.jsx
// The Content Creator's output: every creative the agent has produced or queued,
// newest first, with the generated image shown rather than described.
//
// Pending-approval creatives are surfaced at the top with their arguments
// visible, because that is the moment a human decides whether to spend money
// generating the asset — the approval happens BEFORE generation, not after.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Box, Paper, Typography, Stack, Chip, Button, Alert, CircularProgress,
  Dialog, DialogContent, IconButton, Tooltip,
} from "@mui/material";
import {
  Check as ApproveIcon, Close as RejectIcon, Refresh as RefreshIcon,
  Image as ImageIcon, Movie as VideoIcon, OpenInFull as ExpandIcon,
} from "@mui/icons-material";
import {
  listWork, approveWork, rejectWork, resolveMediaUrl,
  STATUS_LABELS, statusColor,
} from "./marketingApi";

export default function ContentTab({ t }) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(null);

  const load = useCallback(async () => {
    try {
      const data = await listWork({ kind: "creative", limit: 100 });
      setRows(data.work || []);
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load creatives.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const act = async (fn) => {
    setBusy(true);
    try {
      await fn();
      await load();
    } catch (err) {
      setError(err?.response?.data?.detail || "That didn't work.");
    } finally {
      setBusy(false);
    }
  };

  const pending = useMemo(
    () => rows.filter((r) => r.status === "pending_approval"),
    [rows],
  );
  const made = useMemo(
    () => rows.filter((r) => r.status !== "pending_approval"),
    [rows],
  );

  if (loading) {
    return <Stack alignItems="center" py={6}><CircularProgress /></Stack>;
  }

  return (
    <Stack spacing={2.5}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}

      {pending.length > 0 && (
        <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
          <Typography variant="h6" sx={{ fontWeight: 700, mb: 0.5 }}>
            Waiting to be made
          </Typography>
          <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
            Nothing has been generated or charged yet — approving is what starts it.
          </Typography>
          <Stack spacing={1.5}>
            {pending.map((r) => {
              const args = r.payload?.arguments || r.payload || {};
              return (
                <Paper key={r.id} variant="outlined"
                       sx={{ p: 2, borderColor: t.border, bgcolor: t.slot }}>
                  <Stack direction={{ xs: "column", md: "row" }} spacing={1.5}
                         alignItems={{ md: "center" }}>
                    <Box sx={{ flex: 1, minWidth: 0 }}>
                      <Stack direction="row" spacing={1} alignItems="center">
                        {args.format === "video" ? <VideoIcon fontSize="small" />
                                                 : <ImageIcon fontSize="small" />}
                        <Typography sx={{ fontWeight: 600 }}>
                          {args.product || r.title}
                        </Typography>
                        {args.format === "video" && (
                          <Chip size="small" color="warning" label="Video — costs more" />
                        )}
                      </Stack>
                      {args.angle && (
                        <Typography variant="caption" sx={{ color: t.sub }}>
                          {args.angle}
                        </Typography>
                      )}
                    </Box>
                    <Stack direction="row" spacing={1}>
                      <Button size="small" variant="contained" color="success"
                              startIcon={<ApproveIcon />} disabled={busy}
                              onClick={() => act(() => approveWork(r.id))}>
                        Approve &amp; generate
                      </Button>
                      <Button size="small" variant="outlined" color="error"
                              startIcon={<RejectIcon />} disabled={busy}
                              onClick={() => act(() => rejectWork(r.id, "Rejected in Content"))}>
                        Reject
                      </Button>
                    </Stack>
                  </Stack>
                </Paper>
              );
            })}
          </Stack>
        </Paper>
      )}

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" mb={1.5}>
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Creatives
          </Typography>
          <Button size="small" startIcon={<RefreshIcon />} onClick={load}>Refresh</Button>
        </Stack>

        {made.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub }}>
            Nothing made yet. Give the Content Creator a task from the Team tab.
          </Typography>
        ) : (
          <Box sx={{
            display: "grid", gap: 2,
            gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr", lg: "repeat(3, 1fr)" },
          }}>
            {made.map((r) => {
              const p = r.payload || {};
              const src = resolveMediaUrl(p.image_url);
              return (
                <Paper key={r.id} variant="outlined"
                       sx={{ borderColor: t.border, bgcolor: t.slot, overflow: "hidden" }}>
                  <Box sx={{
                    position: "relative", aspectRatio: "1 / 1", bgcolor: t.slot,
                    display: "flex", alignItems: "center", justifyContent: "center",
                  }}>
                    {src ? (
                      <>
                        <img src={src} alt={r.title || "creative"}
                             style={{ width: "100%", height: "100%", objectFit: "cover" }} />
                        <IconButton size="small"
                                    onClick={() => setPreview({ src, row: r })}
                                    sx={{ position: "absolute", top: 8, right: 8,
                                          bgcolor: "rgba(0,0,0,0.55)", color: "#fff",
                                          "&:hover": { bgcolor: "rgba(0,0,0,0.75)" } }}>
                          <ExpandIcon fontSize="small" />
                        </IconButton>
                      </>
                    ) : p.video_url ? (
                      <video src={resolveMediaUrl(p.video_url)} controls
                             style={{ width: "100%", height: "100%", objectFit: "cover" }} />
                    ) : (
                      <Stack alignItems="center" spacing={1} sx={{ color: t.sub }}>
                        {r.status === "queued" ? <CircularProgress size={22} />
                                               : <ImageIcon fontSize="large" />}
                        <Typography variant="caption">
                          {r.status === "queued" ? "Generating…" : "No asset"}
                        </Typography>
                      </Stack>
                    )}
                  </Box>
                  <Box sx={{ p: 1.5 }}>
                    <Stack direction="row" spacing={1} alignItems="center" mb={0.5}>
                      <Chip size="small" color={statusColor(r.status)}
                            label={STATUS_LABELS[r.status] || r.status} />
                      <Typography variant="caption" sx={{ color: t.sub }}>
                        {new Date(r.created_at).toLocaleDateString("en-IN")}
                      </Typography>
                    </Stack>
                    <Tooltip title={r.title || ""}>
                      <Typography variant="body2" sx={{ fontWeight: 600, overflow: "hidden",
                                  textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {r.title}
                      </Typography>
                    </Tooltip>
                    {r.error && (
                      <Typography variant="caption" color="error" display="block">
                        {r.error}
                      </Typography>
                    )}
                  </Box>
                </Paper>
              );
            })}
          </Box>
        )}
      </Paper>

      <Dialog open={!!preview} onClose={() => setPreview(null)} maxWidth="md">
        <DialogContent sx={{ p: 0 }}>
          {preview && (
            <img src={preview.src} alt={preview.row?.title || ""}
                 style={{ display: "block", maxWidth: "100%", maxHeight: "80vh" }} />
          )}
        </DialogContent>
      </Dialog>
    </Stack>
  );
}
