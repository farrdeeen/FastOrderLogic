// src/knowledge/BrainMapPage.jsx
// ─────────────────────────────────────────────────────────────────────────────
// The AI BRAIN MAP — a graphical, click-to-edit view of everything the sales
// agent (Aria) knows and where each answer comes from. It surfaces the whole
// "brain":
//   • Core Rules      — every instruction that reaches a model: persona/selling
//                      rules, situational directives, helper-AI prompts and the
//                      fixed messages (all editable live)
//   • Products        — product_knowledge memories (from the live catalogue)
//   • FAQ & Policy    — faq_policy chunks (training doc + docs + product FAQs)
//   • Team Answers    — admin_knowledge memories (curated Q→A)
//   • Gaps            — knowledge_gaps memories (unanswered questions)
//   • Customer Memory — MySQL relationship tags + thresholds
//
// The graph is a real, multi-depth neural map: the central "Aria" core wires out
// to region hubs, and expanding a hub grows its actual memories as child nodes
// around it. Pan (drag the canvas), scroll to zoom, and drag any node to
// rearrange it. Tapping a leaf opens a centred inspector lightbox where the admin can
// edit / delete / teach / toggle — the exact same editors as before, just
// launched from an SVG node instead of a list row. A "Trace a question" tool
// auto-expands the hubs that would answer a customer message and lights up the
// specific memories (and their hub→leaf synapse) that fire.
//
// Positions come from a live `d3-force` simulation (charge + collide + springy
// links + a weak "home angle" pull on hubs), kept perpetually warm at a low
// alphaTarget so the nodes drift/settle like gas molecules instead of snapping
// to fixed trig coordinates. The sim owns x/y in a ref and writes them straight
// to each SVG element's transform on every tick — React never re-renders on
// motion (it only renders which nodes/links EXIST). Pan/zoom is still native
// pointer + wheel; dragging pins a node (.fx/.fy) into the sim and releases it
// back to floating on drop. `prefers-reduced-motion` disables the ambient jiggle
// (the sim settles to rest after each layout change). Theme-aware and
// mobile-first: phones start collapsed; desktop auto-expands the 3 busy regions.
// ─────────────────────────────────────────────────────────────────────────────

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  forceSimulation, forceManyBody, forceCollide, forceLink, forceX, forceY,
} from "d3-force";
import {
  Box, Paper, Typography, Button, TextField, Chip, IconButton, Stack,
  CircularProgress, InputAdornment, Dialog, Switch, Divider,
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
  reseedKnowledge,
} from "./knowledgeApi";
import {
  fetchBrainMap, fetchCoreRules, updateCoreRule, resetCoreRule,
  createCoreRule, deleteCoreRule, fetchEffectivePrompt, traceQuestion,
  fetchBrainSettings, saveBrainSettings, resetBrainSettings,
} from "./brainMapApi";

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
const CORE_R = 54, HUB_R = 50, LEAF_R = 26, MORE_R = 20, ADD_R = 24;
const CAP_STEP = 8;
const EMPTY_SET = new Set();
const nodeRadius = (n) => (n.kind === "core" ? CORE_R : n.kind === "hub" ? HUB_R
  : n.kind === "more" ? MORE_R : n.kind === "add" ? ADD_R : LEAF_R);

// A leaf is a RULE (an editable prompt block) rather than a memory/tag when it
// carries one of the block kinds. Deciding by shape, not by which hub it hangs
// under, is what lets Customer Memory hold both read-only tags and real rules.
const RULE_KINDS = new Set(["prompt", "directive", "machinery", "message"]);
const isRuleNode = (item) => !!item && RULE_KINDS.has(item.kind);

// Short human labels for a leaf, per region kind.
const firstWords = (s, n = 6) => {
  const w = String(s || "").split(/\s+/).filter(Boolean);
  return w.slice(0, n).join(" ") + (w.length > n ? "…" : "");
};
function leafLabel(rid, item) {
  if (isRuleNode(item)) return item.title || item.text || "Rule";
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

// The searchable regions, in the order the trace results are listed. Colours match
// each region's hub in the graph.
const REGION_GROUPS = [
  { id: "product_knowledge", label: "Products", color: "#2563eb" },
  { id: "faq_policy", label: "FAQ & Policy", color: "#0d9488" },
  { id: "admin_knowledge", label: "Team Answers", color: "#7c3aed" },
];
// Closest first; a missing distance sorts last (same rule the server ranks by).
const sortByDistance = (a, b) =>
  (typeof a.distance === "number" ? a.distance : 1e9) - (typeof b.distance === "number" ? b.distance : 1e9);

// ─────────────────────────────────────────────────────────────────────────────
// The interactive graph. A live d3-force simulation owns every node's x/y and
// writes them straight to the SVG on each tick; React only decides which nodes /
// links exist and how they're styled. Pan/zoom (`view`) stays native pointer +
// wheel. Kept perpetually warm at a low alphaTarget for ambient drift (disabled
// under prefers-reduced-motion). Dragging pins a node into the sim and releases
// it back to floating on drop.
// ─────────────────────────────────────────────────────────────────────────────
function BrainGraph({
  map, expanded, childrenByRegion, capByRegion, loadingRegions,
  traceActive, traceFired, traceLeaves, focus,
  onToggleHub, onSelectLeaf, onShowMore, onAddRule, t, compact,
}) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const defaultCap = compact ? 5 : 8;

  // The canvas fills whatever box the layout gives it — both dimensions are
  // measured, so the graph grows with the viewport instead of a hardcoded height.
  const [{ w, h }, setDims] = useState({ w: 0, h: 0 });
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const [graphView, setGraphView] = useState({ nodes: [], links: [] });   // structure only
  const viewRef = useRef(view); viewRef.current = view;
  const gestureRef = useRef(null);
  const pointersRef = useRef(new Map());   // active pointerId → screen {x,y} (multi-touch)
  const rafRef = useRef(0);

  const regions = useMemo(() => map?.regions || [], [map]);
  const relations = useMemo(() => (compact ? [] : map?.relations || []), [map, compact]);

  // ── Simulation + imperative-write plumbing (all refs; never triggers render) ──
  const simRef = useRef(null);
  const graphRef = useRef({ nodes: [], links: [], byId: new Map() });   // sim's live x/y
  const geomRef = useRef({ cx: 0, cy: 0, R: 150 });                     // center + ring radius
  const reduceRef = useRef(false);
  const gEls = useRef(new Map());     // node id  → <g>
  const lineEls = useRef(new Map());  // link id  → <line>
  const relEls = useRef(new Map());   // rel idx  → <path>
  const relListRef = useRef(relations);
  relListRef.current = relations;

  // Measure the canvas box so the radial math fills whatever space it's given.
  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const read = (cw, ch) => setDims((p) => (Math.abs(p.w - cw) < 1 && Math.abs(p.h - ch) < 1 ? p : { w: cw, h: ch }));
    const ro = new ResizeObserver((entries) => {
      const r = entries[0].contentRect;
      read(r.width, r.height);
    });
    ro.observe(el);
    read(el.clientWidth, el.clientHeight);
    return () => ro.disconnect();
  }, []);

  // Write every sim position straight to the DOM — the hot path, no React here.
  const tickWrite = useCallback(() => {
    const g = graphRef.current;
    for (const n of g.nodes) {
      const el = gEls.current.get(n.id);
      if (el) el.setAttribute("transform", `translate(${n.x},${n.y})`);
    }
    for (const l of g.links) {
      const el = lineEls.current.get(l.id);
      if (!el) continue;
      const s = l.source, tt = l.target;
      if (typeof s !== "object" || typeof tt !== "object") continue;
      el.setAttribute("x1", s.x); el.setAttribute("y1", s.y);
      el.setAttribute("x2", tt.x); el.setAttribute("y2", tt.y);
    }
    const { cx, cy } = geomRef.current;
    relListRef.current.forEach((rel, i) => {
      const el = relEls.current.get(i);
      if (!el) return;
      const a = g.byId.get(rel.from), b = g.byId.get(rel.to);
      if (!a || !b) return;
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
      const qx = mx + (cx - mx) * 0.28, qy = my + (cy - my) * 0.28;
      el.setAttribute("d", `M ${a.x} ${a.y} Q ${qx} ${qy} ${b.x} ${b.y}`);
    });
  }, []);

  // Create the simulation once. Force accessors read refs so tuning tracks resize
  // and reduced-motion without rebuilding the sim.
  useEffect(() => {
    reduceRef.current = typeof window !== "undefined"
      && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const sim = forceSimulation()
      .velocityDecay(0.28)
      .force("charge", forceManyBody()
        .strength((n) => (n.kind === "core" ? -450 : n.kind === "hub" ? -240 : -90))
        .distanceMax(340))
      .force("collide", forceCollide().radius((n) => nodeRadius(n) + 6).iterations(2).strength(0.9))
      .force("link", forceLink().id((n) => n.id)
        .distance((l) => (l.kind === "spoke" ? geomRef.current.R : HUB_R + LEAF_R + 30))
        .strength((l) => (l.kind === "spoke" ? 0.05 : 0.25)))
      .force("homeX", forceX((n) => n.homeX ?? geomRef.current.cx).strength((n) => (n.kind === "hub" ? 0.07 : 0)))
      .force("homeY", forceY((n) => n.homeY ?? geomRef.current.cy).strength((n) => (n.kind === "hub" ? 0.07 : 0)))
      .alphaTarget(reduceRef.current ? 0 : 0.02)
      .on("tick", tickWrite);
    simRef.current = sim;

    // Follow live changes to the reduced-motion preference.
    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const onMq = () => {
      reduceRef.current = mq.matches;
      sim.alphaTarget(mq.matches ? 0 : 0.02);
      if (!mq.matches) sim.alpha(0.3).restart();
    };
    mq?.addEventListener?.("change", onMq);

    return () => { mq?.removeEventListener?.("change", onMq); sim.stop(); simRef.current = null; };
  }, [tickWrite]);

  // Keep geometry (center + ring radius + hub home slots + core pin) in sync with
  // the measured size — no node-set change, just re-tune and gently reheat.
  useEffect(() => {
    if (w <= 0 || h <= 0) return;
    const cx = w / 2, cy = h / 2, R = Math.max(150, Math.min(w, h) * 0.33);
    geomRef.current = { cx, cy, R };
    const nH = regions.length || 1;
    graphRef.current.nodes.forEach((n) => {
      if (n.kind === "core") { n.fx = cx; n.fy = cy; n.x = cx; n.y = cy; }
      else if (n.kind === "hub" && typeof n.hubIndex === "number") {
        const ang = (-90 + (360 / nH) * n.hubIndex) * (Math.PI / 180);
        n.homeX = cx + R * Math.cos(ang); n.homeY = cy + R * Math.sin(ang);
      }
    });
    simRef.current?.alpha(0.3).restart();
  }, [w, h, regions]);

  // ── Reconcile the node/link SET (expand/collapse, trace, drawer edits) ───────
  // Reuses existing sim-node objects by id so physics state (x/y/vx/vy) carries
  // over; brand-new leaves are seeded next to their hub so they emerge from it.
  useEffect(() => {
    if (w <= 0 || h <= 0 || !simRef.current) return;
    const { cx, cy, R } = geomRef.current;
    const nH = regions.length || 1;

    const desiredNodes = [{ id: "__core", kind: "core" }];
    const desiredLinks = [];
    regions.forEach((r, i) => {
      const ang = (-90 + (360 / nH) * i) * (Math.PI / 180);
      desiredNodes.push({ id: r.id, kind: "hub", region: r, hubIndex: i, homeX: cx + R * Math.cos(ang), homeY: cy + R * Math.sin(ang) });
      desiredLinks.push({ id: `lk-${r.id}`, sourceId: "__core", targetId: r.id, color: r.color, rid: r.id, kind: "spoke" });
      if (!expanded.has(r.id)) return;

      let kids = childrenByRegion[r.id] || [];
      if (traceLeaves && traceLeaves.size) {
        kids = [...kids].sort((a, b) =>
          (traceLeaves.has(leafIdOf(r.id, b)) ? 1 : 0) - (traceLeaves.has(leafIdOf(r.id, a)) ? 1 : 0));
      }
      const cap = capByRegion[r.id] || defaultCap;
      const shown = kids.slice(0, cap);
      const extra = kids.length - shown.length;
      shown.forEach((c) => {
        const lid = leafIdOf(r.id, c);
        desiredNodes.push({ id: lid, kind: "leaf", region: r, item: c, hubId: r.id });
        desiredLinks.push({ id: `lk-${lid}`, sourceId: r.id, targetId: lid, color: r.color, rid: r.id, kind: "twig" });
      });
      if (extra > 0) {
        desiredNodes.push({ id: `more-${r.id}`, kind: "more", region: r, extra, hubId: r.id });
        desiredLinks.push({ id: `lk-more-${r.id}`, sourceId: r.id, targetId: `more-${r.id}`, color: r.color, rid: r.id, kind: "twig" });
      }
      // A branch you can extend grows an "add" bud of its own, so adding a rule
      // is done where the rule will live rather than in a form somewhere else.
      if (r.addable_group) {
        desiredNodes.push({ id: `add-${r.id}`, kind: "add", region: r, hubId: r.id });
        desiredLinks.push({ id: `lk-add-${r.id}`, sourceId: r.id, targetId: `add-${r.id}`, color: r.color, rid: r.id, kind: "twig" });
      }
    });

    const prev = graphRef.current.byId;
    const nextById = new Map();
    const nodes = desiredNodes.map((d) => {
      const ex = prev.get(d.id);
      if (ex) {
        if (d.region) ex.region = d.region;
        if ("item" in d) ex.item = d.item;
        if ("extra" in d) ex.extra = d.extra;
        if (d.kind === "hub") { ex.hubIndex = d.hubIndex; ex.homeX = d.homeX; ex.homeY = d.homeY; }
        nextById.set(d.id, ex);
        return ex;
      }
      const n = { ...d };
      if (d.kind === "core") { n.x = cx; n.y = cy; n.fx = cx; n.fy = cy; }
      else if (d.kind === "hub") { n.x = d.homeX; n.y = d.homeY; }
      else {
        const hub = nextById.get(d.hubId) || prev.get(d.hubId);
        const hx = hub ? hub.x : cx, hy = hub ? hub.y : cy;
        const dir = Math.atan2(hy - cy, hx - cx);
        n.x = hx + Math.cos(dir) * 90 + (Math.random() * 16 - 8);
        n.y = hy + Math.sin(dir) * 90 + (Math.random() * 16 - 8);
      }
      nextById.set(d.id, n);
      return n;
    });
    const links = desiredLinks.map((d) => ({ ...d, source: d.sourceId, target: d.targetId }));

    // Prune DOM-element refs for nodes/links that no longer exist.
    const linkIds = new Set(links.map((l) => l.id));
    for (const id of [...gEls.current.keys()]) if (!nextById.has(id)) gEls.current.delete(id);
    for (const id of [...lineEls.current.keys()]) if (!linkIds.has(id)) lineEls.current.delete(id);

    graphRef.current = { nodes, links, byId: nextById };
    const s = simRef.current;
    s.nodes(nodes);
    s.force("link").links(links);
    s.alpha(0.6).restart();
    setGraphView({ nodes, links });
  }, [regions, expanded, childrenByRegion, capByRegion, traceLeaves, defaultCap, w, h]);

  // ── Stable ref callbacks: register element + seed its initial geometry ───────
  const nodeRefCb = useCallback((el) => {
    if (!el) return;
    const id = el.getAttribute("data-nid");
    gEls.current.set(id, el);
    const n = graphRef.current.byId.get(id);
    if (n) el.setAttribute("transform", `translate(${n.x},${n.y})`);
  }, []);
  const linkRefCb = useCallback((el) => {
    if (!el) return;
    lineEls.current.set(el.getAttribute("data-lid"), el);
    const g = graphRef.current;
    const s = g.byId.get(el.getAttribute("data-s")), tt = g.byId.get(el.getAttribute("data-t"));
    if (s && tt) { el.setAttribute("x1", s.x); el.setAttribute("y1", s.y); el.setAttribute("x2", tt.x); el.setAttribute("y2", tt.y); }
  }, []);
  const relRefCb = useCallback((el) => {
    if (!el) return;
    const i = +el.getAttribute("data-rel");
    relEls.current.set(i, el);
    const rel = relListRef.current[i], g = graphRef.current;
    const a = rel && g.byId.get(rel.from), b = rel && g.byId.get(rel.to);
    if (a && b) {
      const { cx, cy } = geomRef.current;
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
      el.setAttribute("d", `M ${a.x} ${a.y} Q ${mx + (cx - mx) * 0.28} ${my + (cy - my) * 0.28} ${b.x} ${b.y}`);
    }
  }, []);

  // ── Camera tweening (fit / focus-a-hub / reset) — from stable home slots so it
  //    frames the layout regardless of live jiggle ─────────────────────────────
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
  const viewForBox = useCallback((box, maxK = 1.15) => {
    const pad = compact ? 38 : 72;
    const bw = Math.max(1, box.maxX - box.minX), bh = Math.max(1, box.maxY - box.minY);
    let k = Math.min((w - 2 * pad) / bw, (h - 2 * pad) / bh);
    k = Math.max(0.4, Math.min(maxK, k));
    const cxb = (box.minX + box.maxX) / 2, cyb = (box.minY + box.maxY) / 2;
    return { x: w / 2 - k * cxb, y: h / 2 - k * cyb, k };
  }, [w, h, compact]);
  const homeSlot = useCallback((i, nH) => {
    const { cx, cy, R } = geomRef.current;
    const ang = (-90 + (360 / nH) * i) * (Math.PI / 180);
    return { x: cx + R * Math.cos(ang), y: cy + R * Math.sin(ang) };
  }, []);
  const boxAll = useCallback(() => {
    const { cx, cy } = geomRef.current;
    const nH = regions.length || 1;
    const b = { minX: cx - CORE_R, minY: cy - CORE_R, maxX: cx + CORE_R, maxY: cy + CORE_R };
    regions.forEach((r, i) => {
      const h = homeSlot(i, nH);
      // Hubs drift ~1.25×R outward under core repulsion; frame generously so a
      // settled expanded fan is never clipped (slightly over-zoomed beats a leaf
      // poking off-edge).
      const rad = expanded.has(r.id) ? 220 : HUB_R + 50;
      b.minX = Math.min(b.minX, h.x - rad); b.minY = Math.min(b.minY, h.y - rad);
      b.maxX = Math.max(b.maxX, h.x + rad); b.maxY = Math.max(b.maxY, h.y + rad);
    });
    return b;
  }, [regions, expanded, homeSlot]);

  useEffect(() => {
    if (!focus || w <= 0 || h <= 0) return;
    const id = requestAnimationFrame(() => {
      if (focus.kind === "reset") { animateTo({ x: 0, y: 0, k: 1 }); return; }
      if (focus.kind === "hub") {
        const nH = regions.length || 1;
        const i = regions.findIndex((r) => r.id === focus.rid);
        if (i < 0) { animateTo(viewForBox(boxAll(), 1.15)); return; }
        const h = homeSlot(i, nH);
        const rad = expanded.has(focus.rid) ? 220 : HUB_R + 50;
        animateTo(viewForBox({ minX: h.x - rad, minY: h.y - rad, maxX: h.x + rad, maxY: h.y + rad }, compact ? 1.1 : 1.4));
        return;
      }
      animateTo(viewForBox(boxAll(), 1.15));   // fit
    });
    return () => cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus?.nonce, w, h]);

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

  // Screen-space pointer (relative to the svg box).
  const screenXY = (e) => {
    const r = svgRef.current.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  };
  // Pointer → world (undo pan/zoom) for pinning a dragged node.
  const worldPointer = (e) => {
    const s = screenXY(e), v = viewRef.current;
    return { x: (s.x - v.x) / v.k, y: (s.y - v.y) / v.k };
  };
  // Two touches on the graph → pinch: snapshot the finger distance/midpoint + view
  // so moves can scale around the midpoint. Releases any in-flight node drag first.
  const ensurePinch = () => {
    if (pointersRef.current.size < 2) return false;
    const gz = gestureRef.current;
    if (gz && gz.type === "node" && gz.moved) { gz.node.fx = null; gz.node.fy = null; }
    const [a, b] = [...pointersRef.current.values()];
    gestureRef.current = {
      type: "pinch",
      startDist: Math.hypot(a.x - b.x, a.y - b.y) || 1,
      startMid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
      startView: { ...viewRef.current },
    };
    cancelAnimationFrame(rafRef.current);
    return true;
  };

  // ── Pointer: pinch-zoom (2 touches), pan (1), drag nodes, tap-to-open ────────
  const onBackgroundPointerDown = (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    cancelAnimationFrame(rafRef.current);
    pointersRef.current.set(e.pointerId, screenXY(e));
    try { svgRef.current.setPointerCapture(e.pointerId); } catch { /* no-op */ }
    if (ensurePinch()) return;
    gestureRef.current = { type: "pan", sx: e.clientX, sy: e.clientY, ox: viewRef.current.x, oy: viewRef.current.y };
  };
  const onNodePointerDown = (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    e.stopPropagation();                          // don't also start a canvas pan
    cancelAnimationFrame(rafRef.current);
    pointersRef.current.set(e.pointerId, screenXY(e));
    try { svgRef.current.setPointerCapture(e.pointerId); } catch { /* no-op */ }
    if (ensurePinch()) return;                    // a 2nd finger turns a touch into a pinch
    const node = graphRef.current.byId.get(e.currentTarget.getAttribute("data-nid"));
    if (!node) { gestureRef.current = { type: "pan", sx: e.clientX, sy: e.clientY, ox: viewRef.current.x, oy: viewRef.current.y }; return; }
    gestureRef.current = { type: "node", node, sx: e.clientX, sy: e.clientY, moved: false, gdx: 0, gdy: 0 };
  };
  const onPointerMove = (e) => {
    if (pointersRef.current.has(e.pointerId)) pointersRef.current.set(e.pointerId, screenXY(e));
    const gz = gestureRef.current;
    if (!gz) return;
    if (gz.type === "pinch") {
      if (pointersRef.current.size < 2) return;
      const [a, b] = [...pointersRef.current.values()];
      const dist = Math.hypot(a.x - b.x, a.y - b.y) || 1;
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      const sv = gz.startView;
      const k2 = Math.max(0.4, Math.min(2.4, sv.k * (dist / gz.startDist)));
      // keep the world point that was under the initial midpoint under the current one
      const wx = (gz.startMid.x - sv.x) / sv.k, wy = (gz.startMid.y - sv.y) / sv.k;
      setView({ x: mid.x - wx * k2, y: mid.y - wy * k2, k: k2 });
      return;
    }
    if (gz.type === "pan") {
      setView((v) => ({ ...v, x: gz.ox + (e.clientX - gz.sx), y: gz.oy + (e.clientY - gz.sy) }));
      return;
    }
    if (!gz.moved) {
      if (Math.hypot(e.clientX - gz.sx, e.clientY - gz.sy) <= 4) return;   // still a tap
      gz.moved = true;
      const wp = worldPointer(e);
      gz.gdx = gz.node.x - wp.x; gz.gdy = gz.node.y - wp.y;     // preserve grab offset
      gz.node.fx = gz.node.x; gz.node.fy = gz.node.y;          // pin into the sim
      simRef.current?.alphaTarget(0.3).restart();               // neighbours react to the shove
    } else {
      const wp = worldPointer(e);
      gz.node.fx = wp.x + gz.gdx; gz.node.fy = wp.y + gz.gdy;
    }
  };
  const onPointerUp = (e) => {
    pointersRef.current.delete(e.pointerId);
    try { svgRef.current.releasePointerCapture(e.pointerId); } catch { /* no-op */ }
    const gz = gestureRef.current;
    if (!gz) return;
    if (gz.type === "pinch") {
      if (pointersRef.current.size < 2) gestureRef.current = null;   // lift a finger → end pinch
      return;
    }
    gestureRef.current = null;
    if (gz.type !== "node") return;
    if (gz.moved) {                                             // release back to floating
      gz.node.fx = null; gz.node.fy = null;
      simRef.current?.alphaTarget(reduceRef.current ? 0 : 0.02);
      return;
    }
    const n = gz.node;                                          // a genuine tap
    if (n.kind === "hub") onToggleHub(n.region.id);
    else if (n.kind === "leaf") onSelectLeaf(n.region.id, n.item);
    else if (n.kind === "more") onShowMore(n.region.id);
    else if (n.kind === "add") onAddRule(n.region);
  };

  const zoomBy = (mult) => {
    const v = viewRef.current;
    const cx = w / 2, cy = h / 2;
    const k2 = Math.max(0.4, Math.min(2.4, v.k * mult));
    animateTo({ x: cx - ((cx - v.x) / v.k) * k2, y: cy - ((cy - v.y) / v.k) * k2, k: k2 }, 200);
  };
  const fit = () => animateTo(viewForBox(boxAll(), 1.15));

  const total = map?.total_entries ?? 0;

  return (
    <Box ref={wrapRef} sx={{ position: "relative", width: "100%", height: "100%", minHeight: 0, borderRadius: 2, overflow: "hidden" }}>
      <svg
        ref={svgRef} width="100%" height="100%" role="img"
        aria-label="AI brain map — a live force graph; pan, zoom and tap a memory to edit it"
        onPointerDown={onBackgroundPointerDown} onPointerMove={onPointerMove}
        onPointerUp={onPointerUp} onPointerCancel={onPointerUp}
        style={{ display: "block", touchAction: "none", cursor: "grab", userSelect: "none", WebkitTapHighlightColor: "transparent" }}
      >
        <defs>
          <radialGradient id="bm-core" cx="50%" cy="40%" r="65%">
            <stop offset="0%" stopColor="#a78bfa" />
            <stop offset="55%" stopColor="#7c3aed" />
            <stop offset="100%" stopColor="#4c1d95" />
          </radialGradient>
        </defs>

        <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
          {/* faint hub↔hub relation arcs, bowed toward the core (positions written on tick) */}
          {relations.map((rel, i) => (
            <path key={`rel-${i}`} data-rel={i} ref={relRefCb}
              fill="none" stroke={t.edge} strokeWidth={1.6} strokeDasharray="2 7"
              opacity={traceActive ? 0.14 : 0.5} />
          ))}

          {/* synapse links: core→hub spokes and hub→leaf twigs */}
          {graphView.links.map((l) => {
            const lit = l.kind === "twig" && traceActive && traceLeaves.has(l.targetId);
            const dim = traceActive && !lit && !traceFired.has(l.rid);
            const opacity = lit ? 0.95 : dim ? 0.08 : l.kind === "spoke" ? 0.5 : 0.35;
            return (
              <line key={l.id} data-lid={l.id} data-s={l.sourceId} data-t={l.targetId} ref={linkRefCb}
                stroke={l.color} strokeOpacity={opacity} strokeLinecap="round"
                strokeWidth={lit ? 4 : l.kind === "spoke" ? 3 : 2}
                strokeDasharray={l.kind === "spoke" ? "9 12" : "5 8"}
                className={lit ? "bm-glow" : l.kind === "spoke" ? "bm-flow" : undefined} />
            );
          })}

          {/* nodes (transform written imperatively on tick / on mount) */}
          {graphView.nodes.map((n) => {
            if (n.kind === "core") {
              return (
                <g key={n.id} data-nid={n.id} ref={nodeRefCb}>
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
                <g key={n.id} data-nid={n.id} ref={nodeRefCb} onPointerDown={onNodePointerDown}
                  style={{ cursor: "pointer", opacity: dim ? 0.45 : 1 }}>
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
                <g key={n.id} data-nid={n.id} ref={nodeRefCb} onPointerDown={onNodePointerDown} style={{ cursor: "pointer" }}>
                  <circle r={MORE_R} fill={t.cardBg} stroke={n.region.color} strokeWidth={1.5} strokeDasharray="3 3" />
                  <text textAnchor="middle" dominantBaseline="central" fontSize={10.5} fontWeight={700} fill={n.region.color}>+{n.extra}</text>
                </g>
              );
            }

            if (n.kind === "add") {
              // Dimmed during a trace like any leaf that didn't fire — it is a
              // control, not a rule, so it never "fires".
              return (
                <g key={n.id} data-nid={n.id} ref={nodeRefCb} onPointerDown={onNodePointerDown}
                  style={{ cursor: "pointer", opacity: traceActive ? 0.4 : 1 }}>
                  <circle r={ADD_R} fill={`${n.region.color}18`} stroke={n.region.color}
                    strokeWidth={1.8} strokeDasharray="4 3" />
                  <text textAnchor="middle" dominantBaseline="central" fontSize={22} fontWeight={400}
                    fill={n.region.color} style={{ pointerEvents: "none" }}>+</text>
                  <text y={ADD_R + 14} textAnchor="middle" fontSize={9.5} fontWeight={700}
                    fill={n.region.color} style={{ pointerEvents: "none" }}>Add rule</text>
                </g>
              );
            }

            // leaf
            const lit = traceActive && traceLeaves.has(n.id);
            const dim = traceActive && !lit;
            const lines = wrapLabel(leafLabel(n.region.id, n.item), 14, 3);
            const off = (lines.length - 1) * 5.5;
            return (
              <g key={n.id} data-nid={n.id} ref={nodeRefCb} onPointerDown={onNodePointerDown}
                style={{ cursor: "pointer", opacity: dim ? 0.4 : 1 }}>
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
      <Stack sx={{ position: "absolute", right: 10, bottom: 10, gap: { xs: 0.75, sm: 0.5 } }}>
        {[
          { ic: <ZoomInIcon fontSize="small" />, fn: () => zoomBy(1.25), lbl: "Zoom in" },
          { ic: <ZoomOutIcon fontSize="small" />, fn: () => zoomBy(0.8), lbl: "Zoom out" },
          { ic: <FitIcon fontSize="small" />, fn: fit, lbl: "Fit to view" },
        ].map((b) => (
          <IconButton key={b.lbl} onClick={b.fn} aria-label={b.lbl}
            sx={{
              // ≥44px tap target on touch; a bit tighter on desktop.
              width: { xs: 44, sm: 36 }, height: { xs: 44, sm: 36 },
              bgcolor: t.cardBg, border: `1px solid ${t.cardBorder}`, color: t.text2,
              boxShadow: t.cardShadow, "&:hover": { bgcolor: t.rowBg },
            }}>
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
// What each block kind means, in the admin's words. Every instruction that
// reaches a language model is one of these — nothing is hardcoded out of view.
// (Which groups are drawn as their own hub instead of as rows under Core Rules
// is decided by the server and arrives as `map.branch_groups` — this file used to
// keep its own copy, which would silently mis-file every block of a new branch.)

const KIND_META = {
  prompt:    { label: "System prompt",  color: "#f59e0b", note: "Injected into every single reply." },
  directive: { label: "Situational",    color: "#0ea5e9", note: "Added only in the situation below — and it is read AFTER the whole brain, so it wins any contradiction." },
  machinery: { label: "AI machinery",   color: "#7c3aed", note: "The system prompt of a helper AI call. It decides what happens next, so it can't be switched off — only edited." },
  message:   { label: "Fixed message",  color: "#0d9488", note: "Sent to the customer word for word — not an instruction to the AI." },
};

function CoreRuleEditor({ block, t, onSaved, onDeleted, flash }) {
  const [text, setText] = useState(block.text || "");
  const [enabled, setEnabled] = useState(block.enabled !== false);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setText(block.text || ""); setEnabled(block.enabled !== false); }, [block]);

  const isCustom = block.custom === true;
  const kind = block.kind || "prompt";
  const meta = KIND_META[kind] || KIND_META.prompt;
  const required = block.required === true;
  const dirty = text !== (block.text || "") || (!required && enabled !== (block.enabled !== false));
  const save = async () => {
    setBusy(true);
    try {
      const res = await updateCoreRule(block.id, {
        // Built-in blocks use text="" as "revert to default"; a custom rule has no
        // default, so its text is always sent verbatim.
        text: isCustom ? text : (text === block.default_text ? "" : text),
        ...(required ? {} : { enabled }),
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
  const del = async () => {
    if (!window.confirm("Delete this custom rule? Aria stops following it immediately.")) return;
    setBusy(true);
    try { await deleteCoreRule(block.id); flash("Custom rule deleted."); onDeleted?.(block.id); }
    catch (e) { flash(e?.response?.data?.detail || "Delete failed.", "error"); }
    finally { setBusy(false); }
  };

  return (
    <Stack spacing={1.5}>
      <Box sx={{ p: 1.25, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}` }}>
        <Stack direction="row" alignItems="center" spacing={1}>
          <BoltIcon sx={{ fontSize: 18, color: enabled ? meta.color : t.text4 }} />
          <Chip size="small" label={meta.label}
            sx={{ bgcolor: `${meta.color}1a`, color: meta.color, fontWeight: 800, fontSize: 11 }} />
          <Typography sx={{ fontSize: 12.5, color: t.text2, flex: 1 }}>
            {!enabled ? "Switched OFF — Aria ignores it." : meta.note}
          </Typography>
          {!required && (
            <Switch checked={enabled} onChange={(e) => setEnabled(e.target.checked)} size="small" />
          )}
        </Stack>
        {!!block.where && (
          <Typography sx={{ fontSize: 11.5, color: t.text3, mt: 0.75, pl: 0.25 }}>
            <b>Fires when:</b> {block.where}
          </Typography>
        )}
        {!!(block.placeholders || []).length && (
          <Typography sx={{ fontSize: 11.5, color: t.text3, mt: 0.5, pl: 0.25 }}>
            <b>Keep these placeholders:</b> {block.placeholders.join(", ")}
          </Typography>
        )}
      </Box>
      <TextField multiline minRows={8} maxRows={22} value={text} onChange={(e) => setText(e.target.value)}
        label={kind === "message" ? "Message text (sent to the customer as written)"
             : kind === "machinery" ? "Helper-AI system prompt"
             : kind === "directive" ? "Directive text (appended after the brain, in this situation only)"
             : "Rule text (goes straight into Aria's system prompt)"}
        fullWidth
        InputProps={{ sx: { fontSize: 13, fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace" } }} />
      {isCustom ? (
        <Typography sx={{ fontSize: 11.5, color: t.text4 }}>
          Your own rule, in <b>{block.group}</b> — read after that branch's built-in blocks, so it wins
          a contradiction with them.
        </Typography>
      ) : block.overridden && (
        <Typography sx={{ fontSize: 11.5, color: t.text4 }}>
          This rule has been customised from its default.
        </Typography>
      )}
      <Stack direction="row" spacing={1} justifyContent="space-between">
        {isCustom ? (
          <Button size="small" color="error" startIcon={<DeleteIcon />} onClick={del} disabled={busy}>Delete</Button>
        ) : (
          <Button size="small" startIcon={<ResetIcon />} onClick={reset} disabled={busy}
            color="inherit" sx={{ color: t.text3 }}>Reset to default</Button>
        )}
        <Button size="small" variant="contained" startIcon={<SaveIcon />} onClick={save}
          disabled={busy || !dirty || (isCustom && !text.trim())}>
          {busy ? "Saving…" : "Save rule"}
        </Button>
      </Stack>
    </Stack>
  );
}

function MemoryEntryEditor({ collection, entry, onDeleted, onSaved, flash }) {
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
      {tag.setting_key ? (
        <Box sx={{ p: 1.25, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}` }}>
          <Typography sx={{ fontSize: 12, color: t.text3 }}>
            Threshold: <b style={{ color: t.text }}>{String(tag.value)}</b>. Change it in
            <b> Brain settings</b> beside the map — it applies from the next customer message.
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

// ─────────────────────────────────────────────────────────────────────────────
// Trace results — what the LIVE retrieval did with one customer message.
// Every row comes from the server having actually run services/customer_rag.py,
// so "used" means it really is in Aria's prompt and "considered" rows carry the
// real reason they were dropped (ranked out / duplicate / too weak a match).
// ─────────────────────────────────────────────────────────────────────────────
function TraceRow({ item, color, dim, onClick, t }) {
  const pct = matchPct(item.distance);
  const body = (item.metadata?.answer && `${item.metadata.question} → ${item.metadata.answer}`) || item.document;
  return (
    <Box onClick={onClick} sx={{
      p: 1, borderRadius: 2, cursor: "pointer",
      bgcolor: t.rowBg, border: `1px solid ${dim ? t.rowBorder : color}`,
      opacity: dim ? 0.62 : 1,
    }}>
      <Stack direction="row" spacing={1} alignItems="flex-start">
        {pct != null && (
          <Chip size="small" label={`${pct}%`} sx={{
            bgcolor: dim ? t.rowBg : "#eef2ff", color: dim ? t.text4 : "#4338ca",
            border: dim ? `1px solid ${t.rowBorder}` : "none",
            height: 20, fontSize: 11, flexShrink: 0,
          }} />
        )}
        <Typography sx={{ fontSize: 12.5, color: t.text2, overflow: "hidden", display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical" }}>
          {body}
        </Typography>
      </Stack>
      {dim && item.reason && (
        <Typography sx={{ fontSize: 11, color: t.text4, mt: 0.5, pl: pct != null ? 5 : 0 }}>{item.reason}</Typography>
      )}
    </Box>
  );
}

function TraceResults({ trace, t, expanded, onToggleHub, onSelectLeaf }) {
  const [showDropped, setShowDropped] = useState(false);
  const meta = trace.meta || {};
  const knobs = meta.knobs || {};
  const usedCount = trace.groups.reduce((n, g) => n + g.items.length, 0);
  const droppedCount = trace.groups.reduce((n, g) => n + g.dropped.length, 0);
  const alwaysOn = meta.always_on || {};
  const offCount = (alwaysOn.core_rules_disabled || []).length;

  return (
    <Paper sx={{ ...card(t), p: 2, mb: 1.5 }}>
      <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text, mb: 1 }}>
        For “{trace.q}”, Aria actually uses:
      </Typography>

      <Box sx={{ p: 1.25, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}`, mb: 1.5 }}>
        <Typography sx={{ fontSize: 12.5, color: t.text2 }}>
          <b>Always:</b> the customer's own record (Customer Memory) + {(alwaysOn.core_rules || []).length} Core
          Rules go into every reply{offCount ? `, and ${offCount} switched-off rule${offCount > 1 ? "s are" : " is"} ignored` : ""}.
        </Typography>
        <Typography sx={{ fontSize: 11.5, color: t.text4, mt: 0.5 }}>
          <b>Retrieved:</b> {usedCount} of {usedCount + droppedCount} candidate memories — retrieval merges
          Products + FAQ, drops duplicates and keeps the {knobs.knowledge_k ?? "top few"} closest.
          {meta.keyword_fallback && " Vector search returned nothing, so Aria fell back to keyword search."}
        </Typography>
      </Box>

      {usedCount === 0 ? (
        <Typography sx={{ fontSize: 13, color: t.text4, mb: droppedCount ? 1.5 : 0 }}>
          No product / FAQ / team-answer memory reached the prompt — Aria would rely on her core rules and may
          log a knowledge gap. Consider teaching an answer.
        </Typography>
      ) : trace.groups.filter((g) => g.items.length).map((g) => (
        <Box key={g.id} mb={1.5}>
          <Stack direction="row" alignItems="center" spacing={1} mb={0.5}>
            <Box sx={{ width: 10, height: 10, borderRadius: "50%", bgcolor: g.color }} />
            <Typography sx={{ fontSize: 12.5, fontWeight: 800, color: t.text }}>{g.label}</Typography>
            <Button size="small" sx={{ ml: "auto" }} onClick={() => onToggleHub(g.id)}>
              {expanded.has(g.id) ? "Focus" : "Open"}
            </Button>
          </Stack>
          <Stack spacing={0.75}>
            {g.items.map((it) => (
              <TraceRow key={it.id} item={it} color={g.color} t={t} onClick={() => onSelectLeaf(g.id, it)} />
            ))}
          </Stack>
        </Box>
      ))}

      {/* The near-misses. Seeing WHY the memory you expected didn't fire is the
          fastest route to fixing it (teach it, or widen the retrieval knobs). */}
      {droppedCount > 0 && (
        <>
          <Divider sx={{ my: 1.25 }} />
          <Button size="small" onClick={() => setShowDropped((v) => !v)} sx={{ color: t.text3, px: 0 }}>
            {showDropped ? "Hide" : "Show"} {droppedCount} considered but not used
          </Button>
          {showDropped && trace.groups.filter((g) => g.dropped.length).map((g) => (
            <Box key={g.id} mt={1}>
              <Typography sx={{ fontSize: 11.5, fontWeight: 800, color: t.text4, mb: 0.5 }}>{g.label}</Typography>
              <Stack spacing={0.75}>
                {g.dropped.map((it) => (
                  <TraceRow key={it.id} item={it} color={g.color} dim t={t} onClick={() => onSelectLeaf(g.id, it)} />
                ))}
              </Stack>
            </Box>
          ))}
        </>
      )}
    </Paper>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Live system prompt — the exact text the next customer message is answered with,
// layer by layer. This is how you confirm an edit made here reached the bot: if a
// rule you changed isn't in this text, it isn't live.
// ─────────────────────────────────────────────────────────────────────────────
function LivePrompt({ t, flash }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [openLayer, setOpenLayer] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    try { setData(await fetchEffectivePrompt()); }
    catch (e) { flash(e?.response?.data?.detail || "Could not read the live prompt.", "error"); }
    finally { setLoading(false); }
  }, [flash]);

  useEffect(() => { if (open && !data) load(); }, [open, data, load]);

  return (
    <Paper sx={{ ...card(t), p: 2, mb: 1.5 }}>
      <Stack direction="row" alignItems="center" spacing={1}>
        <DocIcon sx={{ color: "#f59e0b" }} />
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography sx={{ fontSize: 14, fontWeight: 800, color: t.text }}>Live system prompt</Typography>
          <Typography sx={{ fontSize: 12, color: t.text3 }}>
            Exactly what Aria is instructed with on the next message.
          </Typography>
        </Box>
        <Button size="small" onClick={() => setOpen((v) => !v)}>{open ? "Hide" : "View"}</Button>
      </Stack>

      {open && (
        <Box mt={1.5}>
          {loading && !data ? (
            <Box sx={{ textAlign: "center", py: 2 }}><CircularProgress size={20} /></Box>
          ) : !data ? null : (
            <>
              <Stack direction="row" spacing={1} alignItems="center" mb={1} flexWrap="wrap" useFlexGap>
                <Chip size="small" label={`${(data.total_chars || 0).toLocaleString()} chars`}
                  sx={{ bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />
                <Chip size="small" variant="outlined" label={`${data.core_rules?.active?.length || 0} rules on`} />
                {!!data.core_rules?.disabled?.length && (
                  <Chip size="small" label={`${data.core_rules.disabled.length} off`}
                    sx={{ bgcolor: "#fee2e2", color: "#b91c1c", fontWeight: 700 }} />
                )}
                <Button size="small" onClick={load} startIcon={<RefreshIcon sx={{ fontSize: 15 }} />}
                  sx={{ ml: "auto", color: t.text3 }}>Refresh</Button>
              </Stack>

              {!!(data.links || []).length && (
                <Box sx={{ p: 1.25, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}`, mb: 1 }}>
                  <Typography sx={{ fontSize: 11.5, fontWeight: 800, color: t.text3, mb: 0.5 }}>
                    Links Aria is allowed to send
                  </Typography>
                  <Stack spacing={0.25}>
                    {data.links.map((u) => (
                      <Typography key={u} sx={{ fontSize: 11.5, color: t.text2, wordBreak: "break-all" }}>{u}</Typography>
                    ))}
                  </Stack>
                  <Typography sx={{ fontSize: 11, color: t.text4, mt: 0.75 }}>
                    Collected automatically from your rules and policy document — add a link to a rule and it
                    appears here, which is what makes Aria willing to send it.
                  </Typography>
                </Box>
              )}

              <Stack spacing={0.75}>
                {(data.layers || []).map((layer, i, all) => (
                  <Fragment key={layer.id}>
                    {/* The retrieved context is injected HERE, between the base
                        layers and the trailing ones. Everything below this marker
                        is read last, so it outranks anything above it. */}
                    {layer.after_context && !all[i - 1]?.after_context && (
                      <Box sx={{ px: 1.25, py: 0.75, borderRadius: 2, border: `1px dashed ${t.rowBorder}` }}>
                        <Typography sx={{ fontSize: 11, color: t.text4 }}>
                          ↓ this message's customer record + retrieved memories go in here, then:
                        </Typography>
                      </Box>
                    )}
                  <Box sx={{ borderRadius: 2, border: `1px solid ${t.rowBorder}`, overflow: "hidden" }}>
                    <Stack direction="row" alignItems="center" spacing={1}
                      onClick={() => setOpenLayer((v) => (v === layer.id ? null : layer.id))}
                      sx={{ p: 1, cursor: "pointer", bgcolor: t.rowBg }}>
                      <Box sx={{ minWidth: 0, flex: 1 }}>
                        <Typography sx={{ fontSize: 12.5, fontWeight: 800, color: t.text }}>{layer.label}</Typography>
                        <Typography sx={{ fontSize: 11, color: t.text4 }}>{layer.source}</Typography>
                      </Box>
                      {layer.after_context && (
                        <Chip size="small" label="read last" sx={{ bgcolor: "#e0f2fe", color: "#0369a1", fontWeight: 700, fontSize: 10.5 }} />
                      )}
                      <Typography sx={{ fontSize: 11, color: t.text4, flexShrink: 0 }}>
                        {(layer.chars || 0).toLocaleString()}
                      </Typography>
                    </Stack>
                    {openLayer === layer.id && (
                      <Box sx={{ p: 1.25, maxHeight: 320, overflow: "auto", borderTop: `1px solid ${t.rowBorder}` }}>
                        <Typography component="pre" sx={{
                          fontSize: 11, lineHeight: 1.5, color: t.text2, m: 0,
                          whiteSpace: "pre-wrap", wordBreak: "break-word",
                          fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
                        }}>{layer.text}</Typography>
                      </Box>
                    )}
                  </Box>
                  </Fragment>
                ))}
              </Stack>
            </>
          )}
        </Box>
      )}
    </Paper>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Brain settings — how much of the brain reaches Aria, and where the customer
// tags cut over. These are the SAME values the live retrieval reads.
// ─────────────────────────────────────────────────────────────────────────────
function BrainSettings({ t, flash, onSaved }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState({});
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await fetchBrainSettings();
      setData(res);
      setDraft(Object.fromEntries((res.fields || []).map((f) => [f.key, String(f.value)])));
    } catch (e) { flash(e?.response?.data?.detail || "Could not load brain settings.", "error"); }
  }, [flash]);

  useEffect(() => { if (open && !data) load(); }, [open, data, load]);

  const dirty = !!data && (data.fields || []).some((f) => String(f.value) !== (draft[f.key] ?? ""));

  const save = async () => {
    setBusy(true);
    try {
      // Only send what changed; the server clamps every value to its safe range.
      const patch = {};
      (data.fields || []).forEach((f) => {
        const next = draft[f.key];
        if (next !== undefined && String(f.value) !== next && next !== "") patch[f.key] = Number(next);
      });
      const res = await saveBrainSettings(patch);
      setData(res);
      setDraft(Object.fromEntries((res.fields || []).map((f) => [f.key, String(f.value)])));
      flash("Brain settings saved — live from Aria's next reply.");
      onSaved?.();
    } catch (e) { flash(e?.response?.data?.detail || "Could not save.", "error"); }
    finally { setBusy(false); }
  };

  const reset = async () => {
    setBusy(true);
    try {
      const res = await resetBrainSettings();
      setData(res);
      setDraft(Object.fromEntries((res.fields || []).map((f) => [f.key, String(f.value)])));
      flash("Back to the defaults.");
      onSaved?.();
    } catch { flash("Reset failed.", "error"); }
    finally { setBusy(false); }
  };

  const groups = [...new Set((data?.fields || []).map((f) => f.group))];

  return (
    <Paper sx={{ ...card(t), p: 2, mb: 1.5 }}>
      <Stack direction="row" alignItems="center" spacing={1}>
        <BoltIcon sx={{ color: "#0891b2" }} />
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography sx={{ fontSize: 14, fontWeight: 800, color: t.text }}>Brain settings</Typography>
          <Typography sx={{ fontSize: 12, color: t.text3 }}>
            How many memories reach Aria, and when a customer earns each tag.
          </Typography>
        </Box>
        {!!data?.overridden && (
          <Chip size="small" label={`${data.overridden} changed`} sx={{ bgcolor: "#cffafe", color: "#0e7490", fontWeight: 700 }} />
        )}
        <Button size="small" onClick={() => setOpen((v) => !v)}>{open ? "Hide" : "Tune"}</Button>
      </Stack>

      {open && data && (
        <Box mt={1.5}>
          {groups.map((group) => (
            <Box key={group} mb={1.5}>
              <Typography sx={{ fontSize: 11.5, fontWeight: 800, color: t.text4, mb: 0.75, textTransform: "uppercase", letterSpacing: 0.4 }}>
                {group}
              </Typography>
              <Stack spacing={1.25}>
                {data.fields.filter((f) => f.group === group).map((f) => (
                  <Box key={f.key}>
                    <TextField
                      size="small" fullWidth type="number" label={f.label}
                      value={draft[f.key] ?? ""}
                      onChange={(e) => setDraft((d) => ({ ...d, [f.key]: e.target.value }))}
                      inputProps={{ min: f.min, max: f.max, step: f.kind === "float" ? 0.05 : 1 }}
                      InputProps={{ sx: { borderRadius: 2 } }}
                    />
                    <Typography sx={{ fontSize: 11, color: t.text4, mt: 0.4 }}>
                      {f.help} Default {f.default}{f.overridden ? " · changed" : ""}.
                    </Typography>
                  </Box>
                ))}
              </Stack>
            </Box>
          ))}
          <Stack direction="row" spacing={1} justifyContent="space-between">
            <Button size="small" startIcon={<ResetIcon />} onClick={reset} disabled={busy || !data.overridden}
              sx={{ color: t.text3 }}>Reset all</Button>
            <Button size="small" variant="contained" startIcon={<SaveIcon />} onClick={save} disabled={busy || !dirty}>
              {busy ? "Saving…" : "Save settings"}
            </Button>
          </Stack>
        </Box>
      )}
    </Paper>
  );
}

// ── Add a rule to a branch ────────────────────────────────────────────────────
// Built-in blocks are carved out of the hardcoded prompt; this adds a brand-new
// one of your own to whichever branch you're standing on, appended after that
// branch's built-ins so it is the last thing Aria reads there.
//
// The three branches differ in WHEN the rule fires, which is the only thing an
// admin has to get right — so the copy says it plainly per branch.
const ADD_RULE_HELP = {
  core_rules: {
    scope: "Goes into Aria's system prompt for every conversation",
    note: "This is behaviour, not knowledge. For facts a customer might ask about, teach a Team Answer instead.",
    titlePh: "e.g. No same-day delivery promises",
    textPh: "e.g. Never promise same-day delivery unless the city is in SAME_DAY_CITIES.",
  },
  wholesale_agent: {
    scope: "Fires only inside a wholesale negotiation",
    note: "A retail buyer never sees it. Never write a price here — the price is computed per step from the price book so the floor can't be talked out of Aria.",
    titlePh: "e.g. Ask about monthly volume",
    textPh: "e.g. Before the final price, ask what monthly volume they expect and mention repeat-supply terms.",
  },
  customer_memory: {
    scope: "Appended to the customer's own record, on every reply",
    note: "Use it to tell Aria what to DO with what she knows about them. The facts themselves (orders, address, lifetime value) come from MySQL and stay read-only.",
    titlePh: "e.g. Greet by first name only",
    textPh: "e.g. Use only the customer's first name, never their full name.",
  },
};

function RuleComposer({ region, t, flash, onAdded, autoFocus }) {
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const help = ADD_RULE_HELP[region?.id] || ADD_RULE_HELP.core_rules;
  const canSave = text.trim().length >= 3;

  const add = async () => {
    if (!canSave) return;
    setBusy(true);
    try {
      const res = await createCoreRule(title.trim(), text.trim(), region?.addable_group);
      flash(`Rule added to ${region?.label || "Core Rules"} — live from Aria's next reply.`);
      setTitle(""); setText("");
      onAdded?.(res.block);
    } catch (e) { flash(e?.response?.data?.detail || "Could not add the rule.", "error"); }
    finally { setBusy(false); }
  };

  return (
    <Stack spacing={1.25}>
      <Box sx={{ p: 1.25, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}` }}>
        <Typography sx={{ fontSize: 12.5, fontWeight: 800, color: region?.color || t.text }}>
          {help.scope}
        </Typography>
        <Typography sx={{ fontSize: 11.5, color: t.text3, mt: 0.4 }}>{help.note}</Typography>
      </Box>
      <TextField size="small" label="Short title" value={title} onChange={(e) => setTitle(e.target.value)}
        fullWidth autoFocus={autoFocus} placeholder={help.titlePh} />
      <TextField size="small" label="Rule text" value={text} onChange={(e) => setText(e.target.value)} fullWidth
        multiline minRows={3} placeholder={help.textPh} />
      <Box sx={{ textAlign: "right" }}>
        <Button size="small" variant="contained" startIcon={<BoltIcon />} onClick={add} disabled={!canSave || busy}
          sx={{ bgcolor: region?.color || "#d97706", "&:hover": { filter: "brightness(0.9)" } }}>
          {busy ? "Adding…" : "Add rule"}
        </Button>
      </Box>
    </Stack>
  );
}

function AddRuleCard({ regions, t, flash, onAdded }) {
  const [open, setOpen] = useState(false);
  const [rid, setRid] = useState(regions[0]?.id);
  const region = regions.find((r) => r.id === rid) || regions[0];
  if (!region) return null;
  return (
    <Paper sx={{ ...card(t), p: 1.75, mb: 1.5, borderColor: "#fde68a" }}>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ cursor: "pointer" }} onClick={() => setOpen((o) => !o)}>
        <BoltIcon sx={{ color: "#f59e0b" }} />
        <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text, flex: 1 }}>Add a rule</Typography>
        <Button size="small" startIcon={<AddIcon />}>{open ? "Close" : "Add"}</Button>
      </Stack>
      {open && (
        <Stack spacing={1.25} mt={1.5}>
          <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
            {regions.map((r) => (
              <Chip key={r.id} size="small" label={r.label} onClick={() => setRid(r.id)}
                sx={{
                  fontWeight: 700, cursor: "pointer",
                  bgcolor: r.id === rid ? `${r.color}22` : t.chipBg,
                  color: r.id === rid ? r.color : t.text3,
                  border: `1px solid ${r.id === rid ? r.color : "transparent"}`,
                }} />
            ))}
          </Stack>
          <RuleComposer region={region} t={t} flash={flash}
            onAdded={(b) => { setOpen(false); onAdded?.(region.id, b); }} />
        </Stack>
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
  const [addTarget, setAddTarget] = useState(null); // region the "+" node opened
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
  // Which blocks belong to a hub is decided by the SERVER (region.rule_group +
  // map.branch_groups), so the branch names live in exactly one place. A region
  // with rule_group === null takes every block that is not on a branch.
  const branchGroups = useMemo(() => map?.branch_groups || [], [map]);
  const loadRegionChildren = useCallback(async (rid) => {
    setLoadingRegions((s) => new Set(s).add(rid));
    try {
      const region = (map?.regions || []).find((r) => r.id === rid);
      let rows = [];
      if (rid === "customer_memory") {
        // Read-only tags first, then the editable rules that act on them.
        const res = await fetchCoreRules();
        rows = [
          ...(map?.customer_rules?.tags || []),
          ...(res.blocks || []).filter((b) => b.group === region?.rule_group),
        ];
      } else if (region?.children_kind === "rule") {
        const res = await fetchCoreRules();
        rows = region.rule_group
          ? (res.blocks || []).filter((b) => b.group === region.rule_group)
          : (res.blocks || []).filter((b) => !branchGroups.includes(b.group));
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
  }, [map, branchGroups, flash]);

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

  // A rule added to a branch has to show up ON that branch straight away —
  // reload its children, keep it open, and frame it.
  const afterRuleAdded = useCallback((rid) => {
    loadMap();
    loadRegionChildren(rid);
    setExpanded((prev) => new Set(prev).add(rid));
    bumpFocus("hub", rid);
  }, [loadMap, loadRegionChildren, bumpFocus]);

  // ── Reflect drawer edits back into node data + hub counts ───────────────────
  const replaceChild = (rid, id, next) => setChildrenByRegion((prev) => ({ ...prev, [rid]: (prev[rid] || []).map((x) => (x.id === id ? next : x)) }));
  const removeChild = (rid, id) => setChildrenByRegion((prev) => ({ ...prev, [rid]: (prev[rid] || []).filter((x) => x.id !== id) }));
  const bumpCount = (rid, delta) => setMap((m) => (m ? { ...m, regions: m.regions.map((r) => (r.id === rid ? { ...r, count: Math.max(0, (r.count || 0) + delta) } : r)) } : m));

  // ── Trace a question: light up the memories that ACTUALLY fire ──────────────
  // The server runs the live retrieval (services/customer_rag.py) and tells us,
  // per candidate, whether it reaches Aria's prompt and why the rest were dropped.
  // The old version guessed client-side — it asked each collection for its own top
  // 4 and lit them all, so it showed up to 12 "firing" memories when retrieval
  // merges the collections, dedupes them and keeps only the closest few. That is
  // why the highlighted path didn't match the answer Aria actually gave.
  const runTrace = async () => {
    const q = traceQ.trim();
    if (q.length < 2) return;
    setTracing(true);
    try {
      const res = await traceQuestion(q);
      const cands = res.candidates || [];

      const fired = new Set(["core_rules", "customer_memory"]);   // always injected
      const leaves = new Set();
      const byRegion = {};
      cands.forEach((c) => {
        (byRegion[c.region] = byRegion[c.region] || []).push(c);
        if (c.kept) { fired.add(c.region); leaves.add(leafIdOf(c.region, c)); }
      });

      const groups = REGION_GROUPS
        .map((g) => {
          const rows = (byRegion[g.id] || []).sort(sortByDistance);
          return { ...g, items: rows.filter((r) => r.kept), dropped: rows.filter((r) => !r.kept) };
        })
        .filter((g) => g.items.length || g.dropped.length);

      // Expand every hub that has something to show (fired OR merely considered —
      // seeing a near-miss sitting dark next to the winner is the whole point) and
      // make sure each candidate exists as a real leaf node, since the paged
      // children list may not contain it.
      const toExpand = groups.map((g) => g.id);
      setExpanded((prev) => { const n = new Set(prev); toExpand.forEach((id) => n.add(id)); return n; });
      await Promise.all(toExpand.map(async (rid) => {
        let rows = childrenRef.current[rid];
        if (!rows) rows = await loadRegionChildren(rid);
        const matched = byRegion[rid] || [];
        setChildrenByRegion((prev) => {
          const existing = prev[rid] || rows || [];
          const ids = new Set(existing.map((x) => x.id));
          const missing = matched.filter((m) => !ids.has(m.id));
          return missing.length ? { ...prev, [rid]: [...missing, ...existing] } : prev;
        });
      }));

      // Core Rules + Customer Memory aren't retrieved by similarity — every ENABLED
      // rule and every tag is injected into literally every reply. The server sends
      // the authoritative list; light those leaves too (a disabled rule stays dark:
      // Aria ignores it), otherwise expanding them mid-trace showed everything
      // dimmed — the exact opposite of the truth.
      const always = res.always_on || {};
      const alwaysIds = {
        core_rules: new Set((always.core_rules || []).map((b) => b.id)),
        customer_memory: new Set((always.customer_memory || []).map((b) => b.id)),
      };
      setExpanded((prev) => { const n = new Set(prev); Object.keys(alwaysIds).forEach((id) => n.add(id)); return n; });
      await Promise.all(Object.keys(alwaysIds).map(async (rid) => {
        const rows = childrenRef.current[rid] || await loadRegionChildren(rid);
        (rows || []).forEach((it) => {
          if (alwaysIds[rid].has(it.id)) leaves.add(leafIdOf(rid, it));
        });
      }));

      setTrace({ q, fired, leaves, groups, meta: res });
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
  const addableRegions = useMemo(() => (map?.regions || []).filter((r) => r.addable_group), [map]);
  // Customer Memory holds both kinds of leaf, so the editor is chosen by what the
  // node IS (a rule block vs a MySQL-derived tag), not by which hub it hangs on.
  const selectedIsRule = isRuleNode(selected?.data);
  const inspectorTitle = selectedIsRule ? (selected.data.title || "Rule")
    : selected?.kind === "customer_memory" ? selected.data.label
    : selected?.kind === "knowledge_gaps" ? "Unanswered question"
    : selected?.kind === "admin_knowledge" ? "Team answer"
    : selected?.kind === "product_knowledge" ? (selected.data.metadata?.name || "Product memory")
    : "FAQ / Policy chunk";

  return (
    <ThemeProvider theme={muiTheme}>
      <Box sx={{ maxWidth: "none", width: "100%", mx: "auto", px: { xs: 1, sm: 2, lg: 3 }, pb: { xs: 4, sm: 3 }, boxSizing: "border-box" }}>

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
          <Box mb={2}><Banner t={t} msg={{ type: "error", text: "Brain store unavailable — the brain tables could not be reached in MySQL. Aria is on keyword fallback; Products / FAQ / Team Answers / Gaps are read-only until it's restored." }} /></Box>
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
                  <Typography sx={{ fontSize: 12, color: t.text3 }}>Type any customer message — the server runs your real retrieval and lights up the memories that actually reach Aria's prompt (near-misses stay dim, with the reason).</Typography>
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

            {/* Graph + tools rail. On a wide screen the graph takes all the room
                it can get and the secondary tools sit beside it rather than far
                below the fold; below lg everything stacks in the old order. */}
            <Box sx={{
              display: "grid", gap: 2, alignItems: "start",
              gridTemplateColumns: { xs: "1fr", lg: "minmax(0, 1fr) 360px", xl: "minmax(0, 1fr) 420px" },
            }}>

            {/* ── Main column: the interactive brain ── */}
            <Box sx={{ minWidth: 0 }}>
            <Paper sx={{
              ...card(t), p: { xs: 0.5, sm: 1 }, mb: 2, background: t.canvasBg, overflow: "hidden",
              display: "flex", flexDirection: "column",
              // Fills the viewport on desktop instead of a hardcoded 600px box.
              height: { xs: 440, sm: 560, lg: "clamp(560px, calc(100vh - 240px), 940px)" },
            }}>
              <Box sx={{ flex: 1, minHeight: 0 }}>
                <BrainGraph
                  map={map} expanded={expanded} childrenByRegion={childrenByRegion} capByRegion={capByRegion}
                  loadingRegions={loadingRegions} traceActive={!!trace} traceFired={trace?.fired || EMPTY_SET}
                  traceLeaves={trace?.leaves || EMPTY_SET} focus={focus}
                  onToggleHub={toggleHub} onSelectLeaf={onSelectLeaf} onShowMore={showMore}
                  onAddRule={setAddTarget} t={t} compact={compact}
                />
              </Box>
              <Typography sx={{ textAlign: "center", fontSize: 12, color: t.text3, pt: 1, pb: 0.5, flexShrink: 0 }}>
                {trace ? "Glowing memories are the ones really in Aria's prompt; dim ones were considered and dropped — tap any to edit it."
                  : "Tap a hub to open it · tap a memory to edit · drag to rearrange · scroll to zoom."}
              </Typography>
            </Paper>

            {/* Redundant, very tappable region pills (double as mobile nav) */}
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap mb={{ xs: 2, lg: 0 }}>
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
            </Box>
            {/* ── Right rail: trace results + the region-level tools. Sticky on
                 desktop so it stays put while the graph is being explored. ── */}
            <Box sx={{
              minWidth: 0,
              position: { lg: "sticky" }, top: { lg: 16 },
              maxHeight: { lg: "calc(100vh - 32px)" }, overflowY: { lg: "auto" },
            }}>

            {/* Trace results — click a match to jump straight into its editor */}
            {trace && <TraceResults trace={trace} t={t} expanded={expanded}
              onToggleHub={toggleHub} onSelectLeaf={onSelectLeaf} />}

            {/* The prompt itself + the knobs that decide how much of the brain
                reaches it — both read the same stores the live bot reads. */}
            <LivePrompt t={t} flash={flash} />
            <BrainSettings t={t} flash={flash} onSaved={loadMap} />

            {/* Region-level tools (no longer behind a list page). The same
                composer the "+" node on a hub opens, with the branch picked from
                a list instead of from the graph. */}
            <AddRuleCard regions={addableRegions} t={t} flash={flash}
              onAdded={(rid) => afterRuleAdded(rid)} />
            <TeachInline t={t} flash={flash} onTaught={() => { loadMap(); if (childrenRef.current.admin_knowledge) loadRegionChildren("admin_knowledge"); }} />
            </Box>

            </Box>
          </>
        )}

        {/* ── Add a rule to the branch whose "+" node was tapped ── */}
        <Dialog open={!!addTarget} onClose={() => setAddTarget(null)} fullWidth maxWidth="sm" fullScreen={compact}
          PaperProps={{ sx: { background: t.cardBg, backgroundImage: "none", borderRadius: compact ? 0 : 3 } }}>
          {addTarget && (
            <Box>
              <Stack direction="row" alignItems="center" spacing={1}
                sx={{ px: { xs: 2, sm: 2.5 }, py: 1.75, borderBottom: `1px solid ${t.cardBorder}` }}>
                <RegionIcon name={addTarget.icon} sx={{ color: addTarget.color }} />
                <Typography sx={{ fontSize: 15, fontWeight: 800, color: t.text, flex: 1 }}>
                  New rule in {addTarget.label}
                </Typography>
                <IconButton onClick={() => setAddTarget(null)} aria-label="Close"><CloseIcon /></IconButton>
              </Stack>
              <Box sx={{ px: { xs: 2, sm: 2.5 }, py: 2 }}>
                <RuleComposer region={addTarget} t={t} flash={flash} autoFocus
                  onAdded={() => { const rid = addTarget.id; setAddTarget(null); afterRuleAdded(rid); }} />
              </Box>
            </Box>
          )}
        </Dialog>

        {/* ── Inspector lightbox — centred so there's real room to edit on a big
             screen; full-screen on phones where a centred box would be cramped. ── */}
        <Dialog open={!!selected} onClose={() => setSelected(null)}
          fullWidth maxWidth="md" fullScreen={compact}
          PaperProps={{ sx: {
            background: t.cardBg, backgroundImage: "none",
            borderRadius: compact ? 0 : 3,
            maxHeight: compact ? "100%" : "88vh",
          } }}>
          {selected && (
            <Box sx={{ display: "flex", flexDirection: "column", minHeight: 0 }}>
              {/* sticky header so the close button stays reachable in long rules */}
              <Stack direction="row" alignItems="center" spacing={1}
                sx={{
                  position: "sticky", top: 0, zIndex: 1, flexShrink: 0,
                  px: { xs: 2, sm: 2.5 }, py: 1.75,
                  background: t.cardBg, borderBottom: `1px solid ${t.cardBorder}`,
                }}>
                <RegionIcon name={selectedRegion?.icon} sx={{ color: selectedRegion?.color }} />
                <Typography sx={{ fontSize: 15, fontWeight: 800, color: t.text, flex: 1 }}>{inspectorTitle}</Typography>
                <IconButton onClick={() => setSelected(null)} aria-label="Close"><CloseIcon /></IconButton>
              </Stack>
              <Box sx={{ px: { xs: 2, sm: 2.5 }, py: 2, overflowY: "auto", flex: 1, minHeight: 0 }}>
              {selectedIsRule && (
                <CoreRuleEditor block={selected.data} t={t} flash={flash}
                  onSaved={(b) => { setSelected({ kind: selected.kind, data: b }); replaceChild(selected.kind, b.id, b); }}
                  onDeleted={(id) => { removeChild(selected.kind, id); bumpCount(selected.kind, -1); setSelected(null); }} />
              )}
              {(selected.kind === "product_knowledge" || selected.kind === "faq_policy" || selected.kind === "admin_knowledge") && (
                <MemoryEntryEditor collection={selected.kind} entry={selected.data} t={t} flash={flash}
                  onSaved={(e) => { if (e) { setSelected({ kind: selected.kind, data: e }); replaceChild(selected.kind, e.id, e); } }}
                  onDeleted={(id) => { removeChild(selected.kind, id); bumpCount(selected.kind, -1); setSelected(null); }} />
              )}
              {selected.kind === "knowledge_gaps" && (
                <GapEditor entry={selected.data} t={t} flash={flash}
                  onResolved={(id) => { removeChild("knowledge_gaps", id); bumpCount("knowledge_gaps", -1); setSelected(null); loadMap(); }}
                  onDismissed={(id) => { removeChild("knowledge_gaps", id); bumpCount("knowledge_gaps", -1); setSelected(null); }} />
              )}
              {selected.kind === "customer_memory" && !selectedIsRule && <TagView tag={selected.data} t={t} />}
              </Box>
            </Box>
          )}
        </Dialog>
      </Box>
    </ThemeProvider>
  );
}
