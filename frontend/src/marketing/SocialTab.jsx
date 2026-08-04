// src/marketing/SocialTab.jsx
// The posting calendar: what is going out, where, and when.
//
// Posts are grouped by upcoming vs already out rather than shown as one list,
// because the question a reader has here is almost always "what is about to be
// published in my name?" — and that is also the last moment to stop it.
//
// Per-platform outcomes are shown individually. A post can succeed on Instagram
// and fail on Facebook, and collapsing that into one status would hide which.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Box, Paper, Typography, Stack, Chip, Button, Alert, CircularProgress,
  Divider, Link, Tooltip,
} from "@mui/material";
import {
  Check as ApproveIcon, Close as RejectIcon, Refresh as RefreshIcon,
  Schedule as ScheduleIcon, Launch as LaunchIcon,
  CheckCircle as OkIcon, ErrorOutline as FailIcon,
  Visibility as PreviewIcon,
} from "@mui/icons-material";
import useMarketingLive from "./useMarketingLive";
import PostPreviewDialog from "./PostPreviewDialog";
import {
  listWork, approveWork, rejectWork, getWhatsappTemplates, resolveMediaUrl,
  STATUS_LABELS, statusColor, PLATFORM_LABELS,
} from "./marketingApi";

const OUT_STATUSES = new Set(["done", "failed", "rejected"]);

export default function SocialTab({ t }) {
  const [rows, setRows] = useState([]);
  const [wa, setWa] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const data = await listWork({ kind: "post", limit: 100 });
      setRows(data.work || []);
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load the calendar.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    // Best-effort: WhatsApp isn't always connected, and that's not an error here.
    getWhatsappTemplates().then(setWa).catch(() => setWa(null));
  }, [load]);

  // Refresh the moment an agent finishes, instead of waiting for the reader
  // to hit Refresh. Shared socket; falls back to polling.
  useMarketingLive(() => { load(); });

  const [preview, setPreview] = useState(null);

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

  const upcoming = useMemo(
    () => rows.filter((r) => !OUT_STATUSES.has(r.status)),
    [rows],
  );
  const published = useMemo(
    () => rows.filter((r) => OUT_STATUSES.has(r.status)),
    [rows],
  );

  if (loading) {
    return <Stack alignItems="center" py={6}><CircularProgress /></Stack>;
  }

  const PostCard = ({ r }) => {
    const p = r.payload || {};
    const results = p.results || {};
    const media = resolveMediaUrl(p.image_url || "");
    const when = r.scheduled_for
      ? new Date(r.scheduled_for).toLocaleString("en-IN")
      : null;
    return (
      <Paper variant="outlined" sx={{ p: 2, borderColor: t.border, bgcolor: t.slot }}>
        <Stack direction={{ xs: "column", md: "row" }} spacing={2}>
          {media && (
            <Box component="img" src={media} alt=""
                 sx={{ width: 84, height: 84, objectFit: "cover", borderRadius: 1.5 }} />
          )}
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap>
              <Chip size="small" color={statusColor(r.status)}
                    label={STATUS_LABELS[r.status] || r.status} />
              {(p.platforms || []).map((plat) => {
                const res = results[plat];
                return (
                  <Chip
                    key={plat} size="small" variant="outlined"
                    label={PLATFORM_LABELS[plat] || plat}
                    color={res ? (res.ok ? "success" : "error") : "default"}
                    icon={res ? (res.ok ? <OkIcon /> : <FailIcon />) : undefined}
                  />
                );
              })}
              {when && (
                <Chip size="small" variant="outlined" icon={<ScheduleIcon />} label={when} />
              )}
            </Stack>

            <Typography variant="body2" sx={{ mt: 1, whiteSpace: "pre-wrap" }}>
              {p.caption || r.title}
            </Typography>

            {Object.entries(results).map(([plat, res]) => (
              <Typography key={plat} variant="caption" display="block"
                          sx={{ color: res.ok ? t.sub : undefined, mt: 0.5 }}
                          color={res.ok ? undefined : "error"}>
                {PLATFORM_LABELS[plat] || plat}:{" "}
                {res.ok ? (
                  res.permalink ? (
                    <Link href={res.permalink} target="_blank" rel="noopener">
                      view post <LaunchIcon sx={{ fontSize: 11 }} />
                    </Link>
                  ) : (
                    `sent${res.sent_count ? ` to ${res.sent_count} recipients` : ""}`
                  )
                ) : (
                  res.error
                )}
              </Typography>
            ))}

            {r.error && !Object.keys(results).length && (
              <Typography variant="caption" color="error" display="block" sx={{ mt: 0.5 }}>
                {r.error}
              </Typography>
            )}
          </Box>

          {r.status === "pending_approval" && (
            <Stack direction="row" spacing={1} alignItems="flex-start">
              {/* Preview leads: a caption is most of a post, and approving from a
                  one-line summary is approving something you have not read. */}
              <Button size="small" variant="contained" startIcon={<PreviewIcon />}
                      disabled={busy} onClick={() => setPreview(r)}>
                Preview
              </Button>
              <Button size="small" variant="outlined" color="success"
                      startIcon={<ApproveIcon />} disabled={busy}
                      onClick={() => act(() => approveWork(r.id))}>
                Approve
              </Button>
              <Button size="small" variant="outlined" color="error"
                      startIcon={<RejectIcon />} disabled={busy}
                      onClick={() => act(() => rejectWork(r.id, "Rejected in Social"))}>
                Reject
              </Button>
            </Stack>
          )}
        </Stack>
      </Paper>
    );
  };

  return (
    <Stack spacing={2.5}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}

      {wa && (
        <Alert severity={wa.templates?.length ? "info" : "warning"}>
          <strong>WhatsApp marketing:</strong>{" "}
          {wa.templates?.length ? (
            <>
              {wa.templates.length} approved template(s) —{" "}
              {wa.templates.map((x) => x.name).join(", ")}. Audience is{" "}
              {wa.audience_size} customer(s) who messaged you in the last{" "}
              {wa.opt_in_window_days} days (capped at {wa.max_audience}).
            </>
          ) : (
            <>
              {wa.message || "No approved templates."} Agents cannot write WhatsApp
              marketing copy — a template has to be created and approved by Meta first.
            </>
          )}
        </Alert>
      )}

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" mb={1.5}>
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Going out
          </Typography>
          <Button size="small" startIcon={<RefreshIcon />} onClick={load}>Refresh</Button>
        </Stack>
        {upcoming.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub }}>
            Nothing scheduled. Ask the Social Media Manager to plan some posts.
          </Typography>
        ) : (
          <Stack spacing={1.5}>
            {upcoming.map((r) => <PostCard key={r.id} r={r} />)}
          </Stack>
        )}
      </Paper>

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Typography variant="h6" sx={{ fontWeight: 700, mb: 1.5 }}>
          Already out
        </Typography>
        {published.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub }}>
            Nothing published yet.
          </Typography>
        ) : (
          <Stack spacing={1.5} divider={<Divider flexItem />}>
            {published.slice(0, 25).map((r) => <PostCard key={r.id} r={r} />)}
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
          await act(() => approveWork(w.id));
        }}
      />

    </Stack>
  );
}
