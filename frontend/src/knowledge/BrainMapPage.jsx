// src/knowledge/BrainMapPage.jsx
// ─────────────────────────────────────────────────────────────────────────────
// The AI BRAIN MAP — a graphical, click-to-edit view of everything the sales
// agent (Aria) knows and where each answer comes from. It surfaces the whole
// "brain":
//   • Core Rules      — Aria's hardcoded persona/selling rules (editable live)
//   • Products        — ChromaDB product_knowledge (from the live catalogue)
//   • FAQ & Policy    — ChromaDB faq_policy (training doc + docs + product FAQs)
//   • Team Answers    — ChromaDB admin_knowledge (curated Q→A)
//   • Gaps            — ChromaDB knowledge_gaps (unanswered questions)
//   • Customer Memory — MySQL relationship tags + thresholds
//
// The graph is a real, multi-depth neural map: the central "Aria" core wires out
// to region hubs, and expanding a hub grows its actual memories as child nodes
// around it. Pan (drag the canvas), scroll to zoom, and drag any node to
// rearrange it. Tapping a leaf opens the inspector drawer where the admin can
// edit / delete / teach / toggle — the exact same editors as before, just
// launched from an SVG node instead of a list row. A "Trace a question" tool
// auto-expands the hubs that would answer a customer message and lights up the
// specific memories (and their hub→leaf synapse) that fire.
//
// Pan/zoom/drag are implemented with native pointer + wheel events and React
// state (no external graph library). Theme-aware (shares the dashboard tokens)
// and mobile-first: on phones hubs start collapsed and the graph fits to the
// viewport; on desktop the three high-traffic regions auto-expand on load.
// ─────────────────────────────────────────────────────────────────────────────

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box, Paper, Typography, Button, TextField, Chip, IconButton, Stack,
  CircularProgress, InputAdornment, Drawer, Switch, Divider,
  ThemeProvider, createTheme, useMediaQuery,
} from "@mui/material";
import {
  Search as SearchIcon, Delete as DeleteIcon, Edit as EditIcon, Save as SaveIcon,
  Close as CloseIcon, Refresh as RefreshIcon, Psychology as BrainIcon,
  Inventory2 as ProductIcon, MenuBook as FaqIcon, School as LearnIcon,
  ReportProblem as GapIcon, Groups as PeopleIcon, Rule as RuleIcon,
  ArrowBack as BackIcon, RestartAlt as ResetIcon, Add as AddIcon,
  UploadFile as UploadIcon, Article as DocIcon, CheckCircle as ResolveIcon,
  AutoAwesome as TraceIcon, Lock as LockIcon, Bolt as BoltIcon,
  ZoomIn as ZoomInIcon, ZoomOut as ZoomOutIcon, CenterFocusStrong as FitIcon,
} from "@mui/icons-material";
import { useThemeController } from "../dashboard/theme";
import {
  fetchKnowledgeEntries, updateKnowledgeEntry, deleteKnowledgeEntry,
  teachAnswer, fetchKnowledgeGaps, resolveKnowledgeGap, dismissKnowledgeGap,
  getTrainingDoc, saveTrainingDoc, listDocuments, uploadDocument, deleteDocument,
  reseedKnowledge,
} from "./knowledgeApi";
import { fetchBrainMap, fetchCoreRules, updateCoreRule, resetCoreRule } from "./brainMapApi";

// ── Icon per region ───────────────────────────────────────────────────────────
const REGION_ICON = {
  rules: RuleIcon, product: ProductIcon, faq: FaqIcon,
  learn: LearnIcon, gap: GapIcon, people: PeopleIcon,
};
const RegionIcon = ({ name, ...p }) => {
  const C = REGION_ICON[name] || BrainIcon;
  return <C {...p} />;
};
// Emoji echoes of the region icons, drawn inside SVG hubs (MUI icons can't render
// as SVG glyphs directly).
const REGION_EMOJI = {
  rules: "⚡", product: "📦", faq: "📖", learn: "🎓", gap: "❗", people: "👥",
};

// ── Theme tokens (mirror KnowledgeBasePage so the two pages feel identical) ────
const tk = (dark) => (dark
  ? {
      text: "#e9eef8", text2: "#aab6cf", text3: "#9aa6c2", text4: "#7c89a3",
      cardBg: "#111a2c", cardBorder: "rgba(148,163,184,0.18)", cardShadow: "0 1px 2px rgba(0,0,0,0.4)",
      canvasBg:
        "radial-gradient(120% 120% at 50% 0%, rgba(124,58,237,0.16), transparent 55%)," +
        "radial-gradient(120% 120% at 50% 100%, rgba(14,165,233,0.12), transparent 55%)," +
        "linear-gradient(180deg, #0b1120 0%, #0a0f1e 100%)",
      heroGradient:
        "radial-gradient(120% 150% at 0% 0%, rgba(124,58,237,0.50), transparent 60%)," +
        "radial-gradient(120% 150% at 100% 0%, rgba(14,165,233,0.42), transparent 60%)," +
        "linear-gradient(135deg, #1b1640 0%, #2a1c5e 55%, #0b3a52 120%)",
      pillBg: "rgba(148,163,184,0.06)", pillBorder: "rgba(148,163,184,0.22)", pillText: "#aab6cf",
      chipBg: "rgba(148,163,184,0.16)",
      inputBg: "rgba(255,255,255,0.03)",
      rowBg: "rgba(148,163,184,0.06)", rowBorder: "rgba(148,163,184,0.14)",
      edge: "rgba(148,163,184,0.30)", centerText: "#fff", teachBorder: "rgba(168,85,247,0.38)",
      leafStroke: "#0b1120",
      bannerOkBg: "rgba(34,197,94,0.14)", bannerOkBorder: "rgba(34,197,94,0.32)", bannerOkText: "#5fe39a",
      bannerErrBg: "rgba(244,63,94,0.14)", bannerErrBorder: "rgba(244,63,94,0.32)", bannerErrText: "#ff8fa0",
    }
  : {
      text: "#1e293b", text2: "#475569", text3: "#64748b", text4: "#94a3b8",
      cardBg: "#fff", cardBorder: "#eceef3", cardShadow: "0 1px 3px rgba(16,24,40,0.04)",
      canvasBg:
        "radial-gradient(120% 120% at 50% 0%, rgba(124,58,237,0.10), transparent 55%)," +
        "radial-gradient(120% 120% at 50% 100%, rgba(14,165,233,0.08), transparent 55%)," +
        "linear-gradient(180deg, #f7f7fb 0%, #eef1f8 100%)",
      heroGradient: "linear-gradient(135deg, #6366f1 0%, #8b5cf6 55%, #0ea5e9 120%)",
      pillBg: "#fff", pillBorder: "#e5e7eb", pillText: "#64748b",
      chipBg: "#f1f5f9",
      inputBg: "#fafbfc",
      rowBg: "#f8fafc", rowBorder: "#eef1f6",
      edge: "rgba(100,116,139,0.35)", centerText: "#fff", teachBorder: "#e9d5ff",
      leafStroke: "#ffffff",
      bannerOkBg: "#ecfdf5", bannerOkBorder: "#a7f3d0", bannerOkText: "#047857",
      bannerErrBg: "#fef2f2", bannerErrBorder: "#fecaca", bannerErrText: "#b91c1c",
    });

const card = (t) => ({ borderRadius: 3, border: `1px solid ${t.cardBorder}`, boxShadow: t.cardShadow, background: t.cardBg });

const makeMuiTheme = (dark) => createTheme(dark
  ? {
      palette: {
        mode: "dark",
        background: { default: "#0a0f1e", paper: "#111a2c" },
        text: { primary: "#e9eef8", secondary: "#aab6cf", disabled: "#7c89a3" },
        divider: "rgba(148,163,184,0.18)",
        primary: { main: "#818cf8" }, error: { main: "#fb7185" }, success: { main: "#34d399" },
      },
      components: { MuiPaper: { styleOverrides: { root: { backgroundImage: "none" } } } },
    }
  : {});

// One-time keyframes for the living-brain feel (signal flow, pulse, glow).
function injectBrainStyles() {
  if (typeof document === "undefined" || document.getElementById("brainmap-styles")) return;
  const s = document.createElement("style");
  s.id = "brainmap-styles";
  s.textContent = `
    @keyframes bm-flow { to { stroke-dashoffset: -220; } }
    @keyframes bm-pulse { 0%,100% { transform: scale(1); } 50% { transform: scale(1.06); } }
    @keyframes bm-glow  { 0%,100% { stroke-opacity: .6; } 50% { stroke-opacity: 1; } }
    .bm-fire { transform-box: fill-box; transform-origin: center; animation: bm-pulse 1.6s ease-in-out infinite; }
    .bm-flow { animation: bm-flow 3.4s linear infinite; }
    .bm-glow { animation: bm-glow 1.2s ease-in-out infinite; }
    @media (prefers-reduced-motion: reduce) {
      .bm-fire, .bm-flow, .bm-glow { animation: none !important; }
    }`;
  document.head.appendChild(s);
}

// ── Graph geometry constants ──────────────────────────────────────────────────
const CORE_R = 54, HUB_R = 50, LEAF_R = 26, MORE_R = 20;
const CAP_STEP = 8;
const EMPTY_SET = new Set();

// Short human labels for a leaf, per region kind.
const firstWords = (s, n = 6) => {
  const w = String(s || "").split(/\s+/).filter(Boolean);
  return w.slice(0, n).join(" ") + (w.length > n ? "…" : "");
};
function leafLabel(rid, item) {
  if (rid === "core_rules") return item.title || item.text || "Rule";
  if (rid === "customer_memory") return item.label || "Tag";
  if (rid === "knowledge_gaps") return item.question || item.document || "Gap";
  const m = item.metadata || {};
  if (rid === "product_knowledge") return m.name || firstWords(item.document);
  if (rid === "faq_policy") return m.label || firstWords(item.document);
  if (rid === "admin_knowledge") return m.question || firstWords(item.document);
  return firstWords(item.document) || "Memory";
}
const leafIdOf = (rid, item) => `${rid}:${item.id ?? item.label ?? leafLabel(rid, item)}`;

// Wrap a label into up to `maxLines` short lines for tspans.
function wrapLabel(text, max = 14, maxLines = 3) {
  const words = String(text || "").split(/\s+/).filter(Boolean);
  const lines = [];
  let cur = "";
  for (const wd of words) {
    if ((`${cur} ${wd}`).trim().length > max) {
      if (cur) lines.push(cur.trim());
      cur = wd;
      if (lines.length >= maxLines) break;
    } else {
      cur = (`${cur} ${wd}`).trim();
    }
  }
  if (cur && lines.length < maxLines) lines.push(cur.trim());
  const out = lines.slice(0, maxLines);
  const joined = out.join(" ").length;
  const whole = String(text || "").replace(/\s+/g, " ").trim().length;
  if (out.length && joined < whole) out[out.length - 1] = `${out[out.length - 1]}…`;
  return out;
}

const shortCount = (n) => (n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k` : `${n ?? 0}`);
const matchPct = (dist) => (typeof dist === "number" ? Math.max(0, Math.round((1 - dist) * 100)) : null);

// ─────────────────────────────────────────────────────────────────────────────
// Pure layout: radial hubs around the core, each expanded hub fanning its
// (capped) children outward. Returns positioned nodes + links in canvas pixels.
// ─────────────────────────────────────────────────────────────────────────────
function computeLayout({ regions, expanded, childrenByRegion, capByRegion, w, h, defaultCap, traceLeaves }) {
  const cx = w / 2, cy = h / 2;
  const R = Math.max(150, Math.min(w, h) * 0.33);
  const nodes = [{ id: "__core", kind: "core", x: cx, y: cy }];
  const links = [];
  const nHubs = regions.length || 1;

  regions.forEach((r, i) => {
    const ang = (-90 + (360 / nHubs) * i) * (Math.PI / 180);
    const hx = cx + R * Math.cos(ang), hy = cy + R * Math.sin(ang);
    nodes.push({ id: r.id, kind: "hub", region: r, x: hx, y: hy });
    links.push({ id: `lk-${r.id}`, source: "__core", target: r.id, color: r.color, rid: r.id, kind: "spoke" });

    if (!expanded.has(r.id)) return;

    let kids = childrenByRegion[r.id] || [];
    // Traced leaves float to the front so they land inside the visible cap.
    if (traceLeaves && traceLeaves.size) {
      kids = [...kids].sort((a, b) =>
        (traceLeaves.has(leafIdOf(r.id, b)) ? 1 : 0) - (traceLeaves.has(leafIdOf(r.id, a)) ? 1 : 0));
    }
    const cap = capByRegion[r.id] || defaultCap;
    const shown = kids.slice(0, cap);
    const extra = kids.length - shown.length;

    const dir = Math.atan2(hy - cy, hx - cx);   // outward direction from the core
    const N = shown.length + (extra > 0 ? 1 : 0);
    const span = Math.min(2.8, Math.max(0.35, (N - 1) * 0.32));
    const dist = HUB_R + LEAF_R + 46 + Math.max(0, N - 6) * 8;

    shown.forEach((c, j) => {
      const a = dir + (N <= 1 ? 0 : (j / (N - 1) - 0.5) * span);
      const lid = leafIdOf(r.id, c);
      nodes.push({ id: lid, kind: "leaf", region: r, item: c, x: hx + Math.cos(a) * dist, y: hy + Math.sin(a) * dist });
      links.push({ id: `lk-${lid}`, source: r.id, target: lid, color: r.color, rid: r.id, kind: "twig" });
    });
    if (extra > 0) {
      const j = shown.length;
      const a = dir + (N <= 1 ? 0 : (j / (N - 1) - 0.5) * span);
      nodes.push({ id: `more-${r.id}`, kind: "more", region: r, extra, x: hx + Math.cos(a) * dist, y: hy + Math.sin(a) * dist });
      links.push({ id: `lk-more-${r.id}`, source: r.id, target: `more-${r.id}`, color: r.color, rid: r.id, kind: "twig" });
    }
  });

  return { nodes, links };
}

// ─────────────────────────────────────────────────────────────────────────────
// The interactive graph. Owns its own pan/zoom (`view`) and per-node drag
// offsets (`pos`); everything else (which hubs are open, their children, trace
// state) is lifted to the page so the data layer stays in one place.
// ─────────────────────────────────────────────────────────────────────────────
function BrainGraph({
  map, expanded, childrenByRegion, capByRegion, loadingRegions,
  traceActive, traceFired, traceLeaves, focus,
  onToggleHub, onSelectLeaf, onShowMore, t, compact,
}) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const H = compact ? 460 : 600;
  const defaultCap = compact ? 5 : 8;

  const [w, setW] = useState(0);
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const [pos, setPos] = useState({});          // per-node drag overrides
  const viewRef = useRef(view); viewRef.current = view;
  const gestureRef = useRef(null);
  const rafRef = useRef(0);

  const regions = useMemo(() => map?.regions || [], [map]);
  const relations = useMemo(() => map?.relations || [], [map]);

  // Measure the canvas width so the radial math fills the viewport.
  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => setW(entries[0].contentRect.width));
    ro.observe(el);
    setW(el.clientWidth);
    return () => ro.disconnect();
  }, []);

  const layout = useMemo(
    () => (w > 0
      ? computeLayout({ regions, expanded, childrenByRegion, capByRegion, w, h: H, defaultCap, traceLeaves })
      : { nodes: [], links: [] }),
    [regions, expanded, childrenByRegion, capByRegion, w, H, defaultCap, traceLeaves],
  );
  const layoutRef = useRef(layout); layoutRef.current = layout;

  const basePos = useMemo(
    () => Object.fromEntries(layout.nodes.map((n) => [n.id, { x: n.x, y: n.y }])),
    [layout],
  );
  const effPos = useCallback(
    (id) => pos[id] || basePos[id] || { x: w / 2, y: H / 2 },
    [pos, basePos, w, H],
  );

  // ── Smooth camera tweening (fit / focus-a-hub / reset) ──────────────────────
  const animateTo = useCallback((target, dur = 460) => {
    cancelAnimationFrame(rafRef.current);
    const start = { ...viewRef.current };
    const t0 = performance.now();
    const ease = (p) => 1 - Math.pow(1 - p, 3);
    const step = (now) => {
      const p = Math.min(1, (now - t0) / dur);
      const e = ease(p);
      setView({
        x: start.x + (target.x - start.x) * e,
        y: start.y + (target.y - start.y) * e,
        k: start.k + (target.k - start.k) * e,
      });
      if (p < 1) rafRef.current = requestAnimationFrame(step);
    };
    rafRef.current = requestAnimationFrame(step);
  }, []);

  const bboxOf = (ns, rad = LEAF_R) => {
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    ns.forEach((n) => {
      minX = Math.min(minX, n.x - rad); minY = Math.min(minY, n.y - rad);
      maxX = Math.max(maxX, n.x + rad); maxY = Math.max(maxY, n.y + rad);
    });
    return { minX, minY, maxX, maxY };
  };
  const viewForBox = useCallback((box, maxK = 1.15) => {
    const pad = compact ? 38 : 72;
    const bw = Math.max(1, box.maxX - box.minX), bh = Math.max(1, box.maxY - box.minY);
    let k = Math.min((w - 2 * pad) / bw, (H - 2 * pad) / bh);
    k = Math.max(0.4, Math.min(maxK, k));
    const cxb = (box.minX + box.maxX) / 2, cyb = (box.minY + box.maxY) / 2;
    return { x: w / 2 - k * cxb, y: H / 2 - k * cyb, k };
  }, [w, H, compact]);

  // React to camera requests from the page (bumped `focus.nonce`).
  useEffect(() => {
    if (!focus || w <= 0) return;
    const id = requestAnimationFrame(() => {
      const L = layoutRef.current;
      if (!L.nodes.length) return;
      if (focus.kind === "reset") { animateTo({ x: 0, y: 0, k: 1 }); return; }
      if (focus.kind === "hub") {
        const sub = L.nodes.filter((n) => n.id === focus.rid || n.region?.id === focus.rid);
        if (sub.length) animateTo(viewForBox(bboxOf(sub, HUB_R), compact ? 1.1 : 1.4));
        return;
      }
      animateTo(viewForBox(bboxOf(L.nodes, HUB_R), 1.15));   // fit
    });
    return () => cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus?.nonce, w]);

  // ── Scroll-to-zoom (native, non-passive so we can preventDefault) ───────────
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const onWheel = (e) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      const v = viewRef.current;
      const factor = Math.exp(-e.deltaY * 0.0015);
      const k2 = Math.max(0.4, Math.min(2.4, v.k * factor));
      cancelAnimationFrame(rafRef.current);
      setView({ x: px - ((px - v.x) / v.k) * k2, y: py - ((py - v.y) / v.k) * k2, k: k2 });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  // ── Pointer: pan the canvas, drag nodes, tap-to-open ────────────────────────
  const onBackgroundPointerDown = (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    cancelAnimationFrame(rafRef.current);
    gestureRef.current = { type: "pan", sx: e.clientX, sy: e.clientY, ox: viewRef.current.x, oy: viewRef.current.y };
    try { svgRef.current.setPointerCapture(e.pointerId); } catch { /* no-op */ }
  };
  const onNodePointerDown = (e, node) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    e.stopPropagation();                          // don't also start a canvas pan
    cancelAnimationFrame(rafRef.current);
    const cur = effPos(node.id);
    gestureRef.current = { type: "node", node, sx: e.clientX, sy: e.clientY, ox: cur.x, oy: cur.y, moved: false };
    try { svgRef.current.setPointerCapture(e.pointerId); } catch { /* no-op */ }
  };
  const onPointerMove = (e) => {
    const gz = gestureRef.current;
    if (!gz) return;
    if (gz.type === "pan") {
      setView((v) => ({ ...v, x: gz.ox + (e.clientX - gz.sx), y: gz.oy + (e.clientY - gz.sy) }));
      return;
    }
    const dx = e.clientX - gz.sx, dy = e.clientY - gz.sy;
    if (!gz.moved && Math.hypot(dx, dy) <= 4) return;   // still a tap
    gz.moved = true;
    const k = viewRef.current.k;
    setPos((p) => ({ ...p, [gz.node.id]: { x: gz.ox + dx / k, y: gz.oy + dy / k } }));
  };
  const onPointerUp = (e) => {
    const gz = gestureRef.current;
    gestureRef.current = null;
    try { svgRef.current.releasePointerCapture(e.pointerId); } catch { /* no-op */ }
    if (!gz || gz.type !== "node" || gz.moved) return;  // a genuine tap only
    const n = gz.node;
    if (n.kind === "hub") onToggleHub(n.region.id);
    else if (n.kind === "leaf") onSelectLeaf(n.region.id, n.item);
    else if (n.kind === "more") onShowMore(n.region.id);
  };

  const zoomBy = (mult) => {
    const v = viewRef.current;
    const cx = w / 2, cy = H / 2;
    const k2 = Math.max(0.4, Math.min(2.4, v.k * mult));
    animateTo({ x: cx - ((cx - v.x) / v.k) * k2, y: cy - ((cy - v.y) / v.k) * k2, k: k2 }, 200);
  };
  const fit = () => { if (layoutRef.current.nodes.length) animateTo(viewForBox(bboxOf(layoutRef.current.nodes, HUB_R), 1.15)); };

  const total = map?.total_entries ?? 0;

  return (
    <Box ref={wrapRef} sx={{ position: "relative", width: "100%", borderRadius: 2, overflow: "hidden" }}>
      <svg
        ref={svgRef} width="100%" height={H} role="img"
        aria-label="AI brain map — pan, zoom and tap a memory to edit it"
        onPointerDown={onBackgroundPointerDown} onPointerMove={onPointerMove}
        onPointerUp={onPointerUp} onPointerLeave={onPointerUp}
        style={{ display: "block", touchAction: "none", cursor: "grab", userSelect: "none" }}
      >
        <defs>
          <radialGradient id="bm-core" cx="50%" cy="40%" r="65%">
            <stop offset="0%" stopColor="#a78bfa" />
            <stop offset="55%" stopColor="#7c3aed" />
            <stop offset="100%" stopColor="#4c1d95" />
          </radialGradient>
        </defs>

        <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
          {/* faint hub↔hub relation arcs, bowed toward the core */}
          {!compact && relations.map((rel, i) => {
            const a = basePos[rel.from], b = basePos[rel.to];
            if (!a || !b) return null;
            const pa = effPos(rel.from), pb = effPos(rel.to);
            const mx = (pa.x + pb.x) / 2, my = (pa.y + pb.y) / 2;
            const qx = mx + (w / 2 - mx) * 0.28, qy = my + (H / 2 - my) * 0.28;
            return (
              <path key={`rel-${i}`} d={`M ${pa.x} ${pa.y} Q ${qx} ${qy} ${pb.x} ${pb.y}`}
                fill="none" stroke={t.edge} strokeWidth={1.6} strokeDasharray="2 7"
                opacity={traceActive ? 0.14 : 0.5} />
            );
          })}

          {/* synapse links: core→hub spokes and hub→leaf twigs */}
          {layout.links.map((l) => {
            const s = effPos(l.source), e = effPos(l.target);
            const lit = l.kind === "twig" && traceActive && traceLeaves.has(l.target);
            const dim = traceActive && !lit && !traceFired.has(l.rid);
            const opacity = lit ? 0.95 : dim ? 0.08 : l.kind === "spoke" ? 0.5 : 0.35;
            return (
              <line key={l.id} x1={s.x} y1={s.y} x2={e.x} y2={e.y}
                stroke={l.color} strokeOpacity={opacity} strokeLinecap="round"
                strokeWidth={lit ? 4 : l.kind === "spoke" ? 3 : 2}
                strokeDasharray={l.kind === "spoke" ? "9 12" : "5 8"}
                className={lit ? "bm-glow" : l.kind === "spoke" ? "bm-flow" : undefined} />
            );
          })}

          {/* nodes */}
          {layout.nodes.map((n) => {
            const p = effPos(n.id);
            const tf = `translate(${p.x},${p.y})`;

            if (n.kind === "core") {
              return (
                <g key={n.id} transform={tf}>
                  <circle className="bm-fire" r={CORE_R} fill="url(#bm-core)" stroke="#c4b5fd" strokeWidth={3} />
                  <text y={-8} textAnchor="middle" fontSize={22} fontWeight={800} fill="#fff">Aria</text>
                  <text y={12} textAnchor="middle" fontSize={11} fontWeight={700} fill="#e9d5ff">AI BRAIN</text>
                  <text y={30} textAnchor="middle" fontSize={11} fill="#ddd6fe">{total.toLocaleString()} memories</text>
                </g>
              );
            }

            if (n.kind === "hub") {
              const rid = n.region.id;
              const fired = traceActive && traceFired.has(rid);
              const dim = traceActive && !fired;
              const isOpen = expanded.has(rid);
              const busy = loadingRegions.has(rid);
              return (
                <g key={n.id} transform={tf} style={{ cursor: "pointer", opacity: dim ? 0.45 : 1 }}
                  onPointerDown={(e) => onNodePointerDown(e, n)}>
                  <circle className={fired ? "bm-fire" : undefined} r={HUB_R}
                    fill={n.region.color} fillOpacity={fired ? 0.26 : isOpen ? 0.2 : 0.12}
                    stroke={n.region.color} strokeWidth={fired ? 5 : 3} />
                  <text textAnchor="middle" dominantBaseline="central" fontSize={26} y={-2}>{REGION_EMOJI[n.region.icon] || "🧠"}</text>
                  <text y={HUB_R + 18} textAnchor="middle" fontSize={13} fontWeight={800} fill={t.text}>{n.region.label}</text>
                  <text y={HUB_R + 34} textAnchor="middle" fontSize={11} fill={t.text3}>
                    {busy ? "loading…" : `${shortCount(n.region.count)} · ${isOpen ? "tap to close" : "tap to open"}`}
                  </text>
                </g>
              );
            }

            if (n.kind === "more") {
              return (
                <g key={n.id} transform={tf} style={{ cursor: "pointer" }} onPointerDown={(e) => onNodePointerDown(e, n)}>
                  <circle r={MORE_R} fill={t.cardBg} stroke={n.region.color} strokeWidth={1.5} strokeDasharray="3 3" />
                  <text textAnchor="middle" dominantBaseline="central" fontSize={10.5} fontWeight={700} fill={n.region.color}>+{n.extra}</text>
                </g>
              );
            }

            // leaf
            const lid = n.id;
            const lit = traceActive && traceLeaves.has(lid);
            const dim = traceActive && !lit;
            const lines = wrapLabel(leafLabel(n.region.id, n.item), 14, 3);
            const off = (lines.length - 1) * 5.5;
            return (
              <g key={n.id} transform={tf} style={{ cursor: "pointer", opacity: dim ? 0.4 : 1 }}
                onPointerDown={(e) => onNodePointerDown(e, n)}>
                <circle className={lit ? "bm-fire" : undefined} r={LEAF_R}
                  fill={t.cardBg} stroke={n.region.color} strokeWidth={lit ? 3.4 : 1.6} />
                {lit && <circle r={LEAF_R} fill={n.region.color} fillOpacity={0.16} />}
                <text textAnchor="middle" fontSize={9.5} fontWeight={600} fill={t.text} style={{ pointerEvents: "none" }}>
                  {lines.map((ln, i) => <tspan key={i} x={0} y={-off + i * 11}>{ln}</tspan>)}
                </text>
              </g>
            );
          })}
        </g>
      </svg>

      {/* zoom / fit controls */}
      <Stack sx={{ position: "absolute", right: 10, bottom: 10, gap: 0.5 }}>
        {[
          { ic: <ZoomInIcon fontSize="small" />, fn: () => zoomBy(1.25), lbl: "Zoom in" },
          { ic: <ZoomOutIcon fontSize="small" />, fn: () => zoomBy(0.8), lbl: "Zoom out" },
          { ic: <FitIcon fontSize="small" />, fn: fit, lbl: "Fit to view" },
        ].map((b) => (
          <IconButton key={b.lbl} onClick={b.fn} aria-label={b.lbl} size="small"
            sx={{ bgcolor: t.cardBg, border: `1px solid ${t.cardBorder}`, color: t.text2, "&:hover": { bgcolor: t.rowBg } }}>
            {b.ic}
          </IconButton>
        ))}
      </Stack>
    </Box>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Small pieces
// ─────────────────────────────────────────────────────────────────────────────
function Banner({ msg, t }) {
  if (!msg) return null;
  const ok = msg.type !== "error";
  return (
    <Box sx={{
      px: 1.75, py: 1.1, borderRadius: 2, fontSize: 13, fontWeight: 600,
      border: `1px solid ${ok ? t.bannerOkBorder : t.bannerErrBorder}`,
      background: ok ? t.bannerOkBg : t.bannerErrBg, color: ok ? t.bannerOkText : t.bannerErrText,
    }}>{msg.text}</Box>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Inspector editors (one per node kind) — rendered inside the drawer
// ─────────────────────────────────────────────────────────────────────────────
function CoreRuleEditor({ block, t, onSaved, flash }) {
  const [text, setText] = useState(block.text || "");
  const [enabled, setEnabled] = useState(block.enabled !== false);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setText(block.text || ""); setEnabled(block.enabled !== false); }, [block]);

  const dirty = text !== (block.text || "") || enabled !== (block.enabled !== false);
  const save = async () => {
    setBusy(true);
    try {
      const res = await updateCoreRule(block.id, {
        text: text === block.default_text ? "" : text, enabled,
      });
      flash("Rule updated — live from Aria's next reply.");
      onSaved?.(res.block);
    } catch (e) { flash(e?.response?.data?.detail || "Could not save the rule.", "error"); }
    finally { setBusy(false); }
  };
  const reset = async () => {
    setBusy(true);
    try { const res = await resetCoreRule(block.id); setText(res.block.text || ""); setEnabled(true); flash("Reverted to the built-in default."); onSaved?.(res.block); }
    catch { flash("Reset failed.", "error"); }
    finally { setBusy(false); }
  };

  return (
    <Stack spacing={1.5}>
      <Box sx={{ p: 1.25, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}` }}>
        <Stack direction="row" alignItems="center" spacing={1}>
          <BoltIcon sx={{ fontSize: 18, color: enabled ? "#f59e0b" : t.text4 }} />
          <Typography sx={{ fontSize: 12.5, color: t.text2, flex: 1 }}>
            {enabled ? "This rule is ACTIVE in every reply." : "This rule is switched OFF — Aria ignores it."}
          </Typography>
          <Switch checked={enabled} onChange={(e) => setEnabled(e.target.checked)} size="small" />
        </Stack>
      </Box>
      <TextField multiline minRows={8} maxRows={22} value={text} onChange={(e) => setText(e.target.value)}
        label="Rule text (goes straight into Aria's system prompt)" fullWidth
        InputProps={{ sx: { fontSize: 13, fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace" } }} />
      {block.overridden && (
        <Typography sx={{ fontSize: 11.5, color: t.text4 }}>
          This rule has been customised from its default.
        </Typography>
      )}
      <Stack direction="row" spacing={1} justifyContent="space-between">
        <Button size="small" startIcon={<ResetIcon />} onClick={reset} disabled={busy}
          color="inherit" sx={{ color: t.text3 }}>Reset to default</Button>
        <Button size="small" variant="contained" startIcon={<SaveIcon />} onClick={save} disabled={busy || !dirty}>
          {busy ? "Saving…" : "Save rule"}
        </Button>
      </Stack>
    </Stack>
  );
}

function ChromaEntryEditor({ collection, entry, onDeleted, onSaved, flash }) {
  const meta = entry.metadata || {};
  const isQA = collection === "admin_knowledge";
  const [document, setDocument] = useState(entry.document || "");
  const [question, setQuestion] = useState(meta.question || entry.document || "");
  const [answer, setAnswer] = useState(meta.answer || "");
  const [busy, setBusy] = useState(false);

  const save = async () => {
    setBusy(true);
    try {
      const payload = isQA
        ? { document: question, metadata: { ...meta, question, answer } }
        : { document, metadata: meta };
      const res = await updateKnowledgeEntry(collection, entry.id, payload);
      flash("Saved — re-embedded and live.");
      onSaved?.(res.entry);
    } catch (e) { flash(e?.response?.data?.detail || "Save failed.", "error"); }
    finally { setBusy(false); }
  };
  const del = async () => {
    if (!window.confirm("Remove this memory from Aria's brain?")) return;
    setBusy(true);
    try { await deleteKnowledgeEntry(collection, entry.id); flash("Removed."); onDeleted?.(entry.id); }
    catch { flash("Delete failed.", "error"); }
    finally { setBusy(false); }
  };

  return (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
        {meta.name && <Chip size="small" label={meta.name} sx={{ bgcolor: "#dbeafe", color: "#1d4ed8", fontWeight: 700 }} />}
        {meta.category && <Chip size="small" variant="outlined" label={meta.category} />}
        {meta.price && <Chip size="small" label={meta.price} sx={{ bgcolor: "#dcfce7", color: "#15803d", fontWeight: 700 }} />}
        {meta.source && <Chip size="small" variant="outlined" label={meta.source} />}
        {meta.label && <Chip size="small" label={meta.label} sx={{ bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />}
        {matchPct(entry.distance) != null && <Chip size="small" label={`${matchPct(entry.distance)}% match`} sx={{ bgcolor: "#eef2ff", color: "#4338ca" }} />}
      </Stack>
      {isQA ? (
        <>
          <TextField label="Customer question (what Aria matches on)" value={question}
            onChange={(e) => setQuestion(e.target.value)} fullWidth size="small" />
          <TextField label="Answer Aria should give" value={answer} onChange={(e) => setAnswer(e.target.value)}
            fullWidth multiline minRows={4} />
        </>
      ) : (
        <TextField label="Memory text (what gets embedded & retrieved)" value={document}
          onChange={(e) => setDocument(e.target.value)} fullWidth multiline minRows={8}
          InputProps={{ sx: { fontSize: 13 } }} />
      )}
      <Stack direction="row" spacing={1} justifyContent="space-between">
        <Button size="small" color="error" startIcon={<DeleteIcon />} onClick={del} disabled={busy}>Delete</Button>
        <Button size="small" variant="contained" startIcon={<SaveIcon />} onClick={save} disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </Button>
      </Stack>
    </Stack>
  );
}

function GapEditor({ entry, t, onResolved, onDismissed, flash }) {
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const kindLabel = entry.kind === "product_missing" ? "Product not found" : "Info missing";
  const resolve = async () => {
    if (answer.trim().length < 2) return;
    setBusy(true);
    try { await resolveKnowledgeGap(entry.id, answer.trim()); flash("Answered! It's a Team Answer now — live immediately."); onResolved?.(entry.id); }
    catch (e) { flash(e?.response?.data?.detail || "Could not resolve.", "error"); }
    finally { setBusy(false); }
  };
  const dismiss = async () => {
    setBusy(true);
    try { await dismissKnowledgeGap(entry.id); flash("Gap dismissed."); onDismissed?.(entry.id); }
    catch { flash("Dismiss failed.", "error"); }
    finally { setBusy(false); }
  };
  return (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
        <Chip size="small" label={kindLabel} sx={{ bgcolor: "#fee2e2", color: "#b91c1c", fontWeight: 700 }} />
        {Number(entry.count) > 1 && <Chip size="small" label={`asked ${entry.count}×`} sx={{ bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />}
        {entry.product_hint && <Chip size="small" variant="outlined" label={entry.product_hint} />}
      </Stack>
      <Typography sx={{ fontSize: 14, fontWeight: 800, color: t.text }}>{entry.question || entry.document}</Typography>
      <TextField label="Answer (goes live for Aria instantly)" value={answer} onChange={(e) => setAnswer(e.target.value)}
        fullWidth multiline minRows={3} placeholder="Write the reply Aria should give — Hinglish is fine." />
      <Stack direction="row" spacing={1} justifyContent="space-between">
        <Button size="small" onClick={dismiss} disabled={busy} sx={{ color: t.text3 }}>Dismiss</Button>
        <Button size="small" variant="contained" startIcon={<ResolveIcon />} onClick={resolve}
          disabled={busy || answer.trim().length < 2}
          sx={{ bgcolor: "#16a34a", "&:hover": { bgcolor: "#15803d" } }}>
          {busy ? "Saving…" : "Resolve & teach"}
        </Button>
      </Stack>
    </Stack>
  );
}

function TagView({ tag, t }) {
  return (
    <Stack spacing={1.5}>
      <Chip label={tag.label} sx={{ alignSelf: "flex-start", bgcolor: "#cffafe", color: "#0e7490", fontWeight: 800 }} />
      <Typography sx={{ fontSize: 13.5, color: t.text2 }}>
        Aria tags a customer <b>{tag.label}</b> when: {tag.when}
      </Typography>
      {tag.threshold_env ? (
        <Box sx={{ p: 1.25, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}` }}>
          <Typography sx={{ fontSize: 12, color: t.text3 }}>
            Threshold: <b style={{ color: t.text }}>{String(tag.value)}</b>. Tune it via the
            server environment variable <code>{tag.threshold_env}</code> (no code change needed).
          </Typography>
        </Box>
      ) : (
        <Typography sx={{ fontSize: 12, color: t.text4 }}>Derived directly from order history — no threshold to tune.</Typography>
      )}
      <Box sx={{ display: "flex", alignItems: "center", gap: 1, color: t.text4 }}>
        <LockIcon sx={{ fontSize: 16 }} />
        <Typography sx={{ fontSize: 12 }}>Read-only — this is computed live from MySQL for every chat.</Typography>
      </Box>
    </Stack>
  );
}

// ── FAQ region extras: training doc + labeled docs (folded into the region) ────
function FaqSources({ t, flash, onChanged }) {
  const [open, setOpen] = useState(false);
  const [doc, setDoc] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [docs, setDocs] = useState([]);
  const [label, setLabel] = useState("");
  const [file, setFile] = useState(null);
  const [uploading, setUploading] = useState(false);

  useEffect(() => {
    getTrainingDoc().then((c) => { setDoc(c); setLoaded(true); }).catch(() => setLoaded(true));
    listDocuments().then(setDocs).catch(() => {});
  }, []);

  const saveDoc = async () => {
    setSaving(true);
    try { await saveTrainingDoc(doc); flash("Policy document saved & re-indexed — live now."); onChanged?.(); }
    catch (e) { flash(e?.response?.data?.detail || "Save failed.", "error"); }
    finally { setSaving(false); }
  };
  const upload = async () => {
    if (!file) return flash("Choose a file first.", "error");
    setUploading(true);
    try { await uploadDocument(file, label || "document"); flash("Document uploaded & indexed."); setFile(null); setLabel(""); setDocs(await listDocuments()); onChanged?.(); }
    catch (e) { flash(e?.response?.data?.detail || "Upload failed.", "error"); }
    finally { setUploading(false); }
  };
  const removeDoc = async (name) => {
    if (!window.confirm("Remove this document from the knowledge base?")) return;
    try { await deleteDocument(name); setDocs(await listDocuments()); onChanged?.(); flash("Document removed."); }
    catch { flash("Delete failed.", "error"); }
  };

  return (
    <Paper sx={{ ...card(t), p: 1.75, mb: 1.5 }}>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ cursor: "pointer" }} onClick={() => setOpen((o) => !o)}>
        <DocIcon sx={{ color: "#6366f1" }} />
        <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text, flex: 1 }}>Sources that feed FAQ &amp; Policy</Typography>
        <Chip size="small" label={`${docs.length} doc${docs.length === 1 ? "" : "s"}`} sx={{ bgcolor: t.chipBg, color: t.text2, fontWeight: 700 }} />
        <Button size="small">{open ? "Hide" : "Manage"}</Button>
      </Stack>
      {open && (
        <Box mt={2}>
          <Typography sx={{ fontSize: 12, fontWeight: 800, color: t.text3, textTransform: "uppercase", letterSpacing: 0.4, mb: 0.75 }}>
            Store policy / training document
          </Typography>
          <TextField value={doc} onChange={(e) => setDoc(e.target.value)} fullWidth multiline minRows={6} maxRows={16}
            disabled={!loaded} placeholder={loaded ? "Core policy facts (payment, warranty, delivery, contacts)…" : "Loading…"}
            InputProps={{ sx: { fontSize: 12.5, fontFamily: "ui-monospace, monospace" } }} />
          <Box sx={{ textAlign: "right", mt: 1 }}>
            <Button size="small" variant="contained" startIcon={<SaveIcon />} onClick={saveDoc} disabled={saving || !loaded}>
              {saving ? "Saving…" : "Save policy doc"}
            </Button>
          </Box>
          <Divider sx={{ my: 2 }} />
          <Typography sx={{ fontSize: 12, fontWeight: 800, color: t.text3, textTransform: "uppercase", letterSpacing: 0.4, mb: 0.75 }}>
            Labeled documents
          </Typography>
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
            <TextField size="small" placeholder="label e.g. company_details" value={label} onChange={(e) => setLabel(e.target.value)} sx={{ minWidth: 200 }} />
            <Button variant="outlined" component="label" size="small" startIcon={<UploadIcon />}>
              {file ? file.name.slice(0, 18) : "Choose file"}
              <input hidden type="file" accept=".txt,.md,.pdf" onChange={(e) => setFile(e.target.files?.[0] || null)} />
            </Button>
            <Button variant="contained" size="small" onClick={upload} disabled={uploading || !file}>{uploading ? "Uploading…" : "Upload"}</Button>
          </Stack>
          {docs.length > 0 && (
            <Stack spacing={0.75} mt={1.5}>
              {docs.map((d) => (
                <Stack key={d.name} direction="row" alignItems="center" spacing={1} sx={{ p: 1, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}` }}>
                  <Chip size="small" label={d.label} sx={{ bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />
                  <Typography sx={{ fontSize: 12.5, flex: 1, color: t.text2, overflow: "hidden", textOverflow: "ellipsis" }}>{d.filename}</Typography>
                  <IconButton size="small" color="error" onClick={() => removeDoc(d.name)}><DeleteIcon fontSize="small" /></IconButton>
                </Stack>
              ))}
            </Stack>
          )}
        </Box>
      )}
    </Paper>
  );
}

// ── Teach form (admin_knowledge region) ───────────────────────────────────────
function TeachInline({ t, flash, onTaught }) {
  const [q, setQ] = useState("");
  const [a, setA] = useState("");
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const canSave = q.trim().length >= 3 && a.trim().length >= 2;
  const teach = async () => {
    if (!canSave) return;
    setBusy(true);
    try { await teachAnswer(q.trim(), a.trim()); flash("Taught! Aria reuses this for similar questions."); setQ(""); setA(""); setOpen(false); onTaught?.(); }
    catch (e) { flash(e?.response?.data?.detail || "Could not save.", "error"); }
    finally { setBusy(false); }
  };
  return (
    <Paper sx={{ ...card(t), p: 1.75, mb: 1.5, borderColor: t.teachBorder }}>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ cursor: "pointer" }} onClick={() => setOpen((o) => !o)}>
        <LearnIcon sx={{ color: "#7c3aed" }} />
        <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text, flex: 1 }}>Teach Aria a new answer</Typography>
        <Button size="small" startIcon={<AddIcon />}>{open ? "Close" : "Add"}</Button>
      </Stack>
      {open && (
        <Stack spacing={1.25} mt={1.5}>
          <TextField size="small" label="Customer question" value={q} onChange={(e) => setQ(e.target.value)} fullWidth
            placeholder="e.g. Morpho L1 me kitne saal ki RD service aati hai?" />
          <TextField size="small" label="Ideal reply" value={a} onChange={(e) => setA(e.target.value)} fullWidth multiline minRows={2}
            placeholder="e.g. Morpho L1 1 saal ki RD service ke saath aata hai…" />
          <Box sx={{ textAlign: "right" }}>
            <Button size="small" variant="contained" startIcon={<LearnIcon />} onClick={teach} disabled={!canSave || busy}
              sx={{ bgcolor: "#7c3aed", "&:hover": { bgcolor: "#6d28d9" } }}>{busy ? "Teaching…" : "Teach Aria"}</Button>
          </Box>
        </Stack>
      )}
    </Paper>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Main page
// ─────────────────────────────────────────────────────────────────────────────
export default function BrainMapPage() {
  injectBrainStyles();
  const { dark: isDark } = useThemeController();
  const t = tk(isDark);
  const muiTheme = useMemo(() => makeMuiTheme(isDark), [isDark]);
  const compact = useMediaQuery("(max-width:600px)");

  const [map, setMap] = useState(null);
  const [loadingMap, setLoadingMap] = useState(true);
  const [banner, setBanner] = useState(null);
  const flash = useCallback((text, type = "success") => {
    setBanner({ text, type }); setTimeout(() => setBanner(null), 3800);
  }, []);

  // ── Graph state (lifted so the data layer lives in one place) ───────────────
  const [expanded, setExpanded] = useState(() => new Set());
  const expandedRef = useRef(expanded);
  useEffect(() => { expandedRef.current = expanded; }, [expanded]);
  const [childrenByRegion, setChildrenByRegion] = useState({});
  const childrenRef = useRef(childrenByRegion);
  useEffect(() => { childrenRef.current = childrenByRegion; }, [childrenByRegion]);
  const [loadingRegions, setLoadingRegions] = useState(() => new Set());
  const [capByRegion, setCapByRegion] = useState({});

  const [selected, setSelected] = useState(null);   // { kind, data }
  const [reseeding, setReseeding] = useState(false);

  // Camera requests to the graph: bump `nonce` to trigger fit/focus/reset.
  const nonceRef = useRef(0);
  const [focus, setFocus] = useState(null);
  const bumpFocus = useCallback((kind, rid) => setFocus({ kind, rid, nonce: ++nonceRef.current }), []);

  // Trace-a-question
  const [traceQ, setTraceQ] = useState("");
  const [tracing, setTracing] = useState(false);
  const [trace, setTrace] = useState(null);          // { q, fired:Set, leaves:Set, groups:[] }

  const loadMap = useCallback(async () => {
    setLoadingMap(true);
    try { setMap(await fetchBrainMap()); }
    catch (e) { flash(e?.response?.data?.detail || "Could not load the brain map.", "error"); setMap({ available: false, regions: [] }); }
    finally { setLoadingMap(false); }
  }, [flash]);
  useEffect(() => { loadMap(); }, [loadMap]);

  const unavailable = map && map.available === false;

  // ── Load one region's real children into node data ──────────────────────────
  const loadRegionChildren = useCallback(async (rid) => {
    setLoadingRegions((s) => new Set(s).add(rid));
    try {
      let rows = [];
      if (rid === "core_rules") {
        const res = await fetchCoreRules(); rows = res.blocks || [];
      } else if (rid === "customer_memory") {
        rows = map?.customer_rules?.tags || [];
      } else if (rid === "knowledge_gaps") {
        const data = await fetchKnowledgeGaps("open"); rows = data.items || [];
      } else {
        const data = await fetchKnowledgeEntries(rid, { q: "", limit: 100 }); rows = data.items || [];
      }
      setChildrenByRegion((prev) => ({ ...prev, [rid]: rows }));
      return rows;
    } catch (e) {
      flash(e?.response?.data?.detail || "Failed to load region.", "error");
      setChildrenByRegion((prev) => ({ ...prev, [rid]: [] }));
      return [];
    } finally {
      setLoadingRegions((s) => { const n = new Set(s); n.delete(rid); return n; });
    }
  }, [map, flash]);

  // Auto-expand the three high-traffic regions on first load (desktop only);
  // phones start collapsed and just fit the hub ring.
  const didInit = useRef(false);
  useEffect(() => {
    if (loadingMap || !map || didInit.current) return;
    didInit.current = true;
    if (map.available === false) { bumpFocus("fit"); return; }
    const defaults = compact ? [] : ["product_knowledge", "faq_policy", "admin_knowledge"];
    if (!defaults.length) { bumpFocus("fit"); return; }
    setExpanded(new Set(defaults));
    Promise.all(defaults.map(loadRegionChildren)).then(() => bumpFocus("fit"));
  }, [loadingMap, map, compact, loadRegionChildren, bumpFocus]);

  // ── Hub open/close, "show more", leaf select ────────────────────────────────
  const toggleHub = useCallback(async (rid) => {
    const willExpand = !expandedRef.current.has(rid);
    setExpanded((prev) => { const n = new Set(prev); if (willExpand) n.add(rid); else n.delete(rid); return n; });
    if (willExpand) {
      if (!childrenRef.current[rid]) await loadRegionChildren(rid);
      bumpFocus("hub", rid);
    } else {
      bumpFocus("fit");
    }
  }, [loadRegionChildren, bumpFocus]);

  const showMore = useCallback((rid) => {
    setCapByRegion((prev) => ({ ...prev, [rid]: (prev[rid] || (compact ? 5 : 8)) + CAP_STEP }));
  }, [compact]);

  const onSelectLeaf = useCallback((rid, item) => setSelected({ kind: rid, data: item }), []);

  // ── Reflect drawer edits back into node data + hub counts ───────────────────
  const replaceChild = (rid, id, next) => setChildrenByRegion((prev) => ({ ...prev, [rid]: (prev[rid] || []).map((x) => (x.id === id ? next : x)) }));
  const removeChild = (rid, id) => setChildrenByRegion((prev) => ({ ...prev, [rid]: (prev[rid] || []).filter((x) => x.id !== id) }));
  const bumpCount = (rid, delta) => setMap((m) => (m ? { ...m, regions: m.regions.map((r) => (r.id === rid ? { ...r, count: Math.max(0, (r.count || 0) + delta) } : r)) } : m));

  // ── Trace a question: light up the memories that would fire ─────────────────
  const runTrace = async () => {
    const q = traceQ.trim();
    if (q.length < 2) return;
    setTracing(true);
    try {
      const cols = [
        { id: "product_knowledge", label: "Products", color: "#2563eb" },
        { id: "faq_policy", label: "FAQ & Policy", color: "#0d9488" },
        { id: "admin_knowledge", label: "Team Answers", color: "#7c3aed" },
      ];
      const results = await Promise.all(cols.map((c) =>
        fetchKnowledgeEntries(c.id, { q, limit: 4 }).then((d) => ({ ...c, items: d.items || [] })).catch(() => ({ ...c, items: [] }))
      ));
      // Team Answers only "fire" above the trust threshold the bot uses.
      const thr = map?.retrieval?.admin_distance_threshold ?? 0.6;
      const fired = new Set(["core_rules", "customer_memory"]);   // always injected
      const leaves = new Set();
      const toExpand = [];
      const groups = results.map((r) => {
        const its = r.id === "admin_knowledge"
          ? r.items.filter((x) => typeof x.distance !== "number" || x.distance <= thr)
          : r.items;
        if (its.length) {
          fired.add(r.id); toExpand.push(r.id);
          its.forEach((it) => leaves.add(leafIdOf(r.id, it)));
        }
        return { ...r, items: its };
      });

      // Expand the firing hubs and make sure the matched entries are present as
      // real leaf nodes (prepend any the paged children list is missing).
      setExpanded((prev) => { const n = new Set(prev); toExpand.forEach((id) => n.add(id)); return n; });
      await Promise.all(toExpand.map(async (rid) => {
        let rows = childrenRef.current[rid];
        if (!rows) rows = await loadRegionChildren(rid);
        const matched = groups.find((g) => g.id === rid).items;
        setChildrenByRegion((prev) => {
          const existing = prev[rid] || rows || [];
          const ids = new Set(existing.map((x) => x.id));
          const missing = matched.filter((m) => !ids.has(m.id));
          return missing.length ? { ...prev, [rid]: [...missing, ...existing] } : prev;
        });
      }));

      setTrace({ q, fired, leaves, groups });
      bumpFocus("fit");
    } catch (e) { flash(e?.response?.data?.detail || "Trace failed.", "error"); }
    finally { setTracing(false); }
  };
  const clearTrace = () => { setTrace(null); setTraceQ(""); bumpFocus("fit"); };

  const handleReseed = async () => {
    if (!window.confirm("Rebuild Products + FAQ knowledge from the live catalogue and docs?")) return;
    setReseeding(true);
    try {
      const res = await reseedKnowledge();
      flash(`Reseeded: ${res.products || 0} products, ${res.faq || 0} FAQ chunks.`);
      await loadMap();
      ["product_knowledge", "faq_policy"].forEach((rid) => { if (childrenRef.current[rid]) loadRegionChildren(rid); });
    } catch (e) { flash(e?.response?.data?.detail || "Reseed failed.", "error"); }
    finally { setReseeding(false); }
  };

  // ── Inspector title + region (for the drawer chrome) ────────────────────────
  const selectedRegion = useMemo(() => (map?.regions || []).find((r) => r.id === selected?.kind) || null, [map, selected]);
  const inspectorTitle = selected?.kind === "core_rules" ? (selected.data.title || "Core rule")
    : selected?.kind === "customer_memory" ? selected.data.label
    : selected?.kind === "knowledge_gaps" ? "Unanswered question"
    : selected?.kind === "admin_knowledge" ? "Team answer"
    : selected?.kind === "product_knowledge" ? (selected.data.metadata?.name || "Product memory")
    : "FAQ / Policy chunk";

  return (
    <ThemeProvider theme={muiTheme}>
      <Box sx={{ maxWidth: 1040, width: "100%", mx: "auto", px: { xs: 1, sm: 0 }, pb: { xs: 4, sm: 2 }, boxSizing: "border-box" }}>

        {/* ── Hero ── */}
        <Paper sx={{ ...card(t), p: { xs: 1.75, sm: 2.5 }, mb: 2, color: "#fff", border: "none", background: t.heroGradient }}>
          <Stack direction="row" alignItems="center" spacing={1.5} flexWrap="wrap" useFlexGap>
            <Box sx={{ width: 46, height: 46, borderRadius: 2.5, display: "grid", placeItems: "center", background: "rgba(255,255,255,0.18)" }}>
              <BrainIcon />
            </Box>
            <Box sx={{ flex: 1, minWidth: 200 }}>
              <Typography sx={{ fontSize: 19, fontWeight: 800, lineHeight: 1.1 }}>AI Brain Map</Typography>
              <Typography sx={{ fontSize: 12.5, opacity: 0.9 }}>
                See — and change — everything Aria knows. {(map?.total_entries ?? 0).toLocaleString()} memories
                {map?.embedder ? ` · ${map.embedder}` : ""}
              </Typography>
            </Box>
            <Button onClick={handleReseed} disabled={reseeding || unavailable}
              startIcon={reseeding ? <CircularProgress size={15} sx={{ color: "#fff" }} /> : <RefreshIcon />}
              variant="outlined"
              sx={{ color: "#fff", borderColor: "rgba(255,255,255,0.5)", textTransform: "none", fontWeight: 700,
                "&:hover": { borderColor: "#fff", background: "rgba(255,255,255,0.12)" }, width: { xs: "100%", sm: "auto" } }}>
              {reseeding ? "Reseeding…" : "Reseed products + FAQ"}
            </Button>
          </Stack>
        </Paper>

        {banner && <Box mb={1.5}><Banner msg={banner} t={t} /></Box>}
        {unavailable && (
          <Box mb={2}><Banner t={t} msg={{ type: "error", text: "Vector store unavailable on the server (chromadb/fastembed not installed). Aria is on keyword fallback — Products / FAQ / Team Answers / Gaps are read-only until it's restored." }} /></Box>
        )}

        {loadingMap ? (
          <Box sx={{ textAlign: "center", py: 8 }}><CircularProgress /></Box>
        ) : (
          <>
            {/* Trace-a-question */}
            <Paper sx={{ ...card(t), p: { xs: 1.5, sm: 2 }, mb: 2 }}>
              <Stack direction="row" alignItems="center" spacing={1} mb={1}>
                <TraceIcon sx={{ color: "#8b5cf6" }} />
                <Box sx={{ flex: 1 }}>
                  <Typography sx={{ fontSize: 14, fontWeight: 800, color: t.text }}>Trace a question</Typography>
                  <Typography sx={{ fontSize: 12, color: t.text3 }}>Type any customer message — the graph auto-opens the hubs and lights up the exact memories Aria would use.</Typography>
                </Box>
              </Stack>
              <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
                <TextField size="small" fullWidth value={traceQ} onChange={(e) => setTraceQ(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && runTrace()} disabled={unavailable}
                  placeholder="e.g. Mantra MFS110 ki warranty kitni hai?"
                  InputProps={{ startAdornment: <InputAdornment position="start"><SearchIcon sx={{ fontSize: 18, color: t.text4 }} /></InputAdornment>, sx: { borderRadius: 2.5 } }} />
                <Stack direction="row" spacing={1}>
                  <Button variant="contained" onClick={runTrace} disabled={tracing || unavailable || traceQ.trim().length < 2}
                    sx={{ borderRadius: 2.5, px: 3, flex: { xs: 1, sm: "0 0 auto" } }}>{tracing ? "Tracing…" : "Trace"}</Button>
                  {trace && <Button onClick={clearTrace}>Clear</Button>}
                </Stack>
              </Stack>
            </Paper>

            {/* The interactive brain */}
            <Paper sx={{ ...card(t), p: { xs: 0.5, sm: 1 }, mb: 2, background: t.canvasBg, overflow: "hidden" }}>
              <BrainGraph
                map={map} expanded={expanded} childrenByRegion={childrenByRegion} capByRegion={capByRegion}
                loadingRegions={loadingRegions} traceActive={!!trace} traceFired={trace?.fired || EMPTY_SET}
                traceLeaves={trace?.leaves || EMPTY_SET} focus={focus}
                onToggleHub={toggleHub} onSelectLeaf={onSelectLeaf} onShowMore={showMore}
                t={t} compact={compact}
              />
              <Typography sx={{ textAlign: "center", fontSize: 12, color: t.text3, py: 1 }}>
                {trace ? "Glowing memories are what Aria would draw on — tap any to edit it."
                  : "Tap a hub to open it · tap a memory to edit · drag to rearrange · scroll to zoom."}
              </Typography>
            </Paper>

            {/* Redundant, very tappable region pills (double as mobile nav) */}
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap mb={2}>
              {(map?.regions || []).map((r) => {
                const on = expanded.has(r.id);
                return (
                  <Box key={r.id} onClick={() => toggleHub(r.id)} sx={{
                    cursor: "pointer", display: "flex", alignItems: "center", gap: 1, px: 1.5, py: 1, borderRadius: 2.5,
                    border: `1.5px solid ${on ? r.color : `${r.color}55`}`, background: on ? `${r.color}22` : `${r.color}12`,
                    color: t.text, fontWeight: 700, fontSize: 13, flex: { xs: "1 1 44%", sm: "0 1 auto" }, minWidth: 0,
                  }}>
                    <RegionIcon name={r.icon} sx={{ fontSize: 20, color: r.color }} />
                    <Box sx={{ minWidth: 0 }}>
                      <Typography sx={{ fontSize: 13, fontWeight: 800, color: t.text, lineHeight: 1.1, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{r.label}</Typography>
                      <Typography sx={{ fontSize: 11, color: t.text4 }}>{shortCount(r.count)} · {on ? "open" : "tap to open"}</Typography>
                    </Box>
                  </Box>
                );
              })}
            </Stack>

            {/* Trace results — click a match to jump straight into its editor */}
            {trace && (
              <Paper sx={{ ...card(t), p: 2, mb: 2 }}>
                <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text, mb: 1 }}>
                  For “{trace.q}”, Aria would draw on:
                </Typography>
                <Box sx={{ p: 1.25, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}`, mb: 1.5 }}>
                  <Typography sx={{ fontSize: 12.5, color: t.text2 }}>
                    <b>Always:</b> the customer's own record (Customer Memory) + Aria's Core Rules are injected into every reply.
                  </Typography>
                </Box>
                {trace.groups.every((g) => g.items.length === 0) ? (
                  <Typography sx={{ fontSize: 13, color: t.text4 }}>
                    No product / FAQ / team-answer memory matched — Aria would rely on her core rules and may log a knowledge gap. Consider teaching an answer.
                  </Typography>
                ) : trace.groups.filter((g) => g.items.length).map((g) => (
                  <Box key={g.id} mb={1.5}>
                    <Stack direction="row" alignItems="center" spacing={1} mb={0.5}>
                      <Box sx={{ width: 10, height: 10, borderRadius: "50%", bgcolor: g.color }} />
                      <Typography sx={{ fontSize: 12.5, fontWeight: 800, color: t.text }}>{g.label}</Typography>
                      <Button size="small" sx={{ ml: "auto" }} onClick={() => toggleHub(g.id)}>{expanded.has(g.id) ? "Focus" : "Open"}</Button>
                    </Stack>
                    <Stack spacing={0.75}>
                      {g.items.map((it) => (
                        <Box key={it.id} onClick={() => onSelectLeaf(g.id, it)} sx={{ p: 1, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}`, cursor: "pointer" }}>
                          <Stack direction="row" spacing={1} alignItems="flex-start">
                            {matchPct(it.distance) != null && <Chip size="small" label={`${matchPct(it.distance)}%`} sx={{ bgcolor: "#eef2ff", color: "#4338ca", height: 20, fontSize: 11, flexShrink: 0 }} />}
                            <Typography sx={{ fontSize: 12.5, color: t.text2, overflow: "hidden", display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical" }}>
                              {(it.metadata?.answer && `${it.metadata.question} → ${it.metadata.answer}`) || it.document}
                            </Typography>
                          </Stack>
                        </Box>
                      ))}
                    </Stack>
                  </Box>
                ))}
              </Paper>
            )}

            {/* Region-level tools (no longer behind a list page) */}
            <TeachInline t={t} flash={flash} onTaught={() => { loadMap(); if (childrenRef.current.admin_knowledge) loadRegionChildren("admin_knowledge"); }} />
            <FaqSources t={t} flash={flash} onChanged={() => { loadMap(); if (childrenRef.current.faq_policy) loadRegionChildren("faq_policy"); }} />
          </>
        )}

        {/* ── Inspector drawer ── */}
        <Drawer anchor={compact ? "bottom" : "right"} open={!!selected} onClose={() => setSelected(null)}
          PaperProps={{ sx: {
            width: compact ? "100%" : 460, maxWidth: "100%",
            maxHeight: compact ? "88vh" : "100%",
            borderTopLeftRadius: compact ? 18 : 0, borderTopRightRadius: compact ? 18 : 0,
            background: t.cardBg, backgroundImage: "none",
          } }}>
          {selected && (
            <Box sx={{ p: 2 }}>
              <Stack direction="row" alignItems="center" spacing={1} mb={1.5}>
                <RegionIcon name={selectedRegion?.icon} sx={{ color: selectedRegion?.color }} />
                <Typography sx={{ fontSize: 15, fontWeight: 800, color: t.text, flex: 1 }}>{inspectorTitle}</Typography>
                <IconButton onClick={() => setSelected(null)}><CloseIcon /></IconButton>
              </Stack>
              {selected.kind === "core_rules" && (
                <CoreRuleEditor block={selected.data} t={t} flash={flash}
                  onSaved={(b) => { setSelected({ kind: "core_rules", data: b }); replaceChild("core_rules", b.id, b); }} />
              )}
              {(selected.kind === "product_knowledge" || selected.kind === "faq_policy" || selected.kind === "admin_knowledge") && (
                <ChromaEntryEditor collection={selected.kind} entry={selected.data} t={t} flash={flash}
                  onSaved={(e) => { if (e) { setSelected({ kind: selected.kind, data: e }); replaceChild(selected.kind, e.id, e); } }}
                  onDeleted={(id) => { removeChild(selected.kind, id); bumpCount(selected.kind, -1); setSelected(null); }} />
              )}
              {selected.kind === "knowledge_gaps" && (
                <GapEditor entry={selected.data} t={t} flash={flash}
                  onResolved={(id) => { removeChild("knowledge_gaps", id); bumpCount("knowledge_gaps", -1); setSelected(null); loadMap(); }}
                  onDismissed={(id) => { removeChild("knowledge_gaps", id); bumpCount("knowledge_gaps", -1); setSelected(null); }} />
              )}
              {selected.kind === "customer_memory" && <TagView tag={selected.data} t={t} />}
            </Box>
          )}
        </Drawer>
      </Box>
    </ThemeProvider>
  );
}
