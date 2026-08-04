// src/marketing/OverviewTab.jsx
// The team page is the constellation. Nothing else.
//
// It used to be four sections stacked down the page — agent cards, an approval
// queue, the Manager's reports, a recent-activity list — with the constellation
// sitting on top as a picture. That made the picture decoration: everything you
// could actually DO lived in the lists below it.
//
// Now the scene is the interface. Each node carries its own state (busy, waiting,
// switched off) in its label and its glow, and clicking one opens that agent's
// controls — brief it, change how it runs, clear what it is waiting on. The
// approval queue is not gone, it is per-agent and one click from the node that
// owns it, which is also where you were already looking.
//
// The Manager's report section was removed outright: it restated numbers the
// dashboard already owns, and nobody read it here.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box, Paper, Typography, Stack, Alert, CircularProgress, Chip, Button,
} from "@mui/material";
import {
  Refresh as RefreshIcon, SensorsOutlined as LiveIcon,
  TouchApp as TapIcon,
} from "@mui/icons-material";
import { useThemeController } from "../dashboard/theme";
import AgentConstellation from "./AgentConstellation";
import AgentControlDrawer from "./AgentControlDrawer";
import PostPreviewDialog from "./PostPreviewDialog";
import useMarketingLive from "./useMarketingLive";
import { listAgents, listWork, approveWork } from "./marketingApi";

export default function OverviewTab({ t }) {
  const { dark } = useThemeController();
  const [agents, setAgents] = useState([]);
  const [work, setWork] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedId, setSelectedId] = useState(null);
  const [preview, setPreview] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [a, w] = await Promise.all([listAgents(), listWork({ limit: 200 })]);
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

  // Refresh the moment an agent finishes, instead of waiting for the reader to
  // hit Refresh. Shared socket; falls back to polling.
  useMarketingLive(() => { load(); });

  const selected = useMemo(
    () => agents.find((a) => a.id === selectedId) || null,
    [agents, selectedId],
  );

  const pendingCount = useMemo(
    () => work.filter((w) => w.status === "pending_approval").length,
    [work],
  );

  // Fill whatever is left of the viewport rather than a fixed height. A fixed
  // 420px left most of a desktop screen empty below the panel — and the scene is
  // the whole page now, so empty space under it is just wasted page.
  const panelRef = useRef(null);
  const [sceneHeight, setSceneHeight] = useState(420);
  useEffect(() => {
    const fit = () => {
      const top = panelRef.current?.getBoundingClientRect().top ?? 0;
      const isPhone = window.innerWidth < 600;
      // Leave a small gutter so the panel does not touch the bottom edge.
      const available = window.innerHeight - top - (isPhone ? 12 : 24);
      setSceneHeight(Math.max(isPhone ? 420 : 340, Math.round(available)));
    };
    fit();
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
    // Deliberately NOT a ResizeObserver on the panel: this effect sets the
    // panel's own height, so observing it would feed straight back into itself.
    // The header above it only reflows when the pending chip appears or goes,
    // which is exactly what the dependency covers.
  }, [loading, pendingCount]);

  if (loading) {
    return <Stack alignItems="center" py={6}><CircularProgress /></Stack>;
  }

  return (
    <Stack spacing={2}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}

      <Stack direction="row" alignItems="center" spacing={1} flexWrap="wrap" useFlexGap>
        <Typography variant="h6" sx={{ fontWeight: 700, flex: 1, minWidth: 0 }}>
          Your marketing team
        </Typography>
        {pendingCount > 0 && (
          <Chip size="small" color="warning"
                label={`${pendingCount} awaiting you`} />
        )}
        <Chip size="small" variant="outlined" icon={<LiveIcon sx={{ fontSize: 14 }} />}
              label="Live" />
        <Button size="small" startIcon={<RefreshIcon />} onClick={load}>
          Refresh
        </Button>
      </Stack>

      <Paper ref={panelRef} variant="outlined" sx={{
        borderColor: t.border, overflow: "hidden", position: "relative",
        background: dark
          ? "radial-gradient(120% 120% at 50% 0%, #16203a 0%, #0a0f1e 70%)"
          : "radial-gradient(120% 120% at 50% 0%, #f4f7ff 0%, #ffffff 70%)",
      }}>
        <AgentConstellation
          agents={agents}
          work={work}
          dark={dark}
          height={sceneHeight}
          onSelect={setSelectedId}
        />

        {/* Say what to do with it — a scene nobody realises is clickable is a
            scene that is still just decoration. */}
        <Stack direction="row" spacing={0.75} alignItems="center"
               sx={{ position: "absolute", left: 0, right: 0, bottom: 10,
                     justifyContent: "center", pointerEvents: "none" }}>
          <TapIcon sx={{ fontSize: 15, color: t.sub }} />
          <Typography variant="caption" sx={{ color: t.sub }}>
            Tap an agent to brief it, change its settings, or clear what it is
            waiting on
          </Typography>
        </Stack>
      </Paper>

      {agents.length === 0 && (
        <Alert severity="warning">
          No agents came back from the server. Check that the marketing service is
          running.
        </Alert>
      )}

      <AgentControlDrawer
        agent={selected}
        open={!!selected}
        work={work}
        t={t}
        onClose={() => setSelectedId(null)}
        onChanged={load}
        onPreview={(w) => setPreview(w)}
      />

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
          setBusy(true);
          try {
            await approveWork(w.id);
            await load();
          } catch (err) {
            setError(err?.response?.data?.detail || "Could not approve that.");
          } finally {
            setBusy(false);
          }
        }}
      />
    </Stack>
  );
}
