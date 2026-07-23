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
// A radial "neural map" is the home view; tapping a hub drills into that region;
// tapping a node opens an inspector where the admin can edit / delete / teach /
// toggle. A "Trace a question" tool lights up exactly which memories would answer
// a given customer message — so the admin is never blind about where Aria got X.
//
// Fully theme-aware (shares the dashboard light/dark tokens) and mobile-first:
// the graph scales to the viewport and every hub has a redundant pill for easy
// tapping; the inspector is a bottom sheet on phones, a side drawer on desktop.
// ─────────────────────────────────────────────────────────────────────────────

import { useCallback, useEffect, useMemo, useState } from "react";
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
      bannerOkBg: "rgba(34,197,94,0.14)", bannerOkBorder: "rgba(34,197,94,0.32)", bannerOkText: "#5fe39a",
      bannerErrBg: "rgba(244,63,94,0.14)", bannerErrBorder: "rgba(244,63,94,0.32)", bannerErrText: "#ff8fa0",
    }
  : {
      text: "#1e293b", text2: "#475569", text3: "#64748b", text4: "#94a3b8",
      cardBg: "#fff", cardBorder: "#eceef3", cardShadow: "0 1px 3px rgba(16,24,40,0.04)",
      canvasBg:
        "radial-gradient(120% 120% at 50% 0%, rgba(99,102,241,0.08), transparent 55%)," +
        "linear-gradient(180deg, #f8fafc 0%, #f1f5f9 100%)",
      heroGradient: "linear-gradient(135deg, #6366f1 0%, #8b5cf6 55%, #0ea5e9 120%)",
      pillBg: "#fff", pillBorder: "#e5e7eb", pillText: "#64748b",
      chipBg: "#f1f5f9",
      inputBg: "#fafbfc",
      rowBg: "#f8fafc", rowBorder: "#eef1f6",
      edge: "rgba(100,116,139,0.35)", centerText: "#fff", teachBorder: "#e9d5ff",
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
    @keyframes bm-pulse {
      0%,100% { transform: scale(1);   opacity: .95; }
      50%     { transform: scale(1.05); opacity: 1; }
    }
    @keyframes bm-ring {
      0%   { r: 96; opacity: .55; }
      100% { r: 150; opacity: 0; }
    }
    .bm-hub { cursor: pointer; transition: transform .18s ease; transform-box: fill-box; transform-origin: center; }
    .bm-hub:hover { transform: scale(1.05); }
    .bm-hub:active { transform: scale(.97); }
    .bm-fire { animation: bm-pulse 1.4s ease-in-out infinite; }
    @media (prefers-reduced-motion: reduce) {
      .bm-flow, .bm-fire, .bm-ringpulse { animation: none !important; }
    }`;
  document.head.appendChild(s);
}

// ─────────────────────────────────────────────────────────────────────────────
// Radial brain graph (home view)
// ─────────────────────────────────────────────────────────────────────────────
function BrainGraph({ map, onSelectRegion, traceFired, compact, t }) {
  const regions = useMemo(() => map?.regions || [], [map]);
  const relations = useMemo(() => map?.relations || [], [map]);
  const C = 500, R = 330, cR = 96, hR = 82;

  // Position each region hub evenly around the circle, starting at the top.
  const nodes = useMemo(() => {
    const n = regions.length || 1;
    return regions.map((reg, i) => {
      const a = (-90 + (360 / n) * i) * (Math.PI / 180);
      return { ...reg, x: C + R * Math.cos(a), y: C + R * Math.sin(a) };
    });
  }, [regions]);
  const byId = useMemo(() => Object.fromEntries(nodes.map((n) => [n.id, n])), [nodes]);

  return (
    <Box sx={{ width: "100%", maxWidth: { xs: "100%", sm: 540 }, mx: "auto" }}>
      <svg viewBox="0 0 1000 1000" width="100%" height="auto"
        preserveAspectRatio="xMidYMid meet" role="img"
        aria-label="AI brain map: tap a hub to open that knowledge region">
        <defs>
          <radialGradient id="bm-core" cx="50%" cy="40%" r="65%">
            <stop offset="0%" stopColor="#a78bfa" />
            <stop offset="55%" stopColor="#7c3aed" />
            <stop offset="100%" stopColor="#4c1d95" />
          </radialGradient>
          <marker id="bm-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M0,0 L10,5 L0,10 z" fill={t.edge} />
          </marker>
        </defs>

        {/* synapse edges: center → each hub, with flowing dashes toward the brain */}
        {nodes.map((n) => (
          <line key={`e-${n.id}`} x1={C} y1={C} x2={n.x} y2={n.y}
            stroke={n.color} strokeOpacity={0.5} strokeWidth={traceFired?.has(n.id) ? 7 : 4}
            strokeLinecap="round" strokeDasharray="10 14"
            className="bm-flow"
            style={{ animation: "bm-flow 3.2s linear infinite" }} />
        ))}

        {/* relation edges between hubs (the "chroma relations") */}
        {!compact && relations.map((rel, i) => {
          const a = byId[rel.from], b = byId[rel.to];
          if (!a || !b) return null;
          const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
          // Bow the path toward the center a little so it reads as a synapse arc.
          const cx = mx + (C - mx) * 0.28, cy = my + (C - my) * 0.28;
          return (
            <g key={`r-${i}`} opacity={0.85}>
              <path d={`M ${a.x} ${a.y} Q ${cx} ${cy} ${b.x} ${b.y}`}
                fill="none" stroke={t.edge} strokeWidth={2.5} strokeDasharray="2 7"
                markerEnd="url(#bm-arrow)" />
              <text x={cx} y={cy} textAnchor="middle" dominantBaseline="middle"
                fontSize="19" fontWeight="700" fill={t.text4}
                style={{ paintOrder: "stroke", stroke: t.cardBg, strokeWidth: 5 }}>
                {rel.label}
              </text>
            </g>
          );
        })}

        {/* central "Aria" brain node */}
        <circle className="bm-ringpulse" cx={C} cy={C} fill="none" stroke="#a78bfa" strokeWidth="3"
          style={{ animation: "bm-ring 2.8s ease-out infinite" }} />
        <g className="bm-fire" style={{ transformOrigin: `${C}px ${C}px` }}>
          <circle cx={C} cy={C} r={cR} fill="url(#bm-core)"
            stroke="#c4b5fd" strokeWidth="3" />
          <text x={C} y={C - 20} textAnchor="middle" fontSize="34" fill={t.centerText} fontWeight="800">Aria</text>
          <text x={C} y={C + 14} textAnchor="middle" fontSize="19" fill="#e9d5ff" fontWeight="700">AI BRAIN</text>
          <text x={C} y={C + 44} textAnchor="middle" fontSize="18" fill="#ddd6fe">
            {(map?.total_entries ?? 0).toLocaleString()} memories
          </text>
        </g>

        {/* region hubs */}
        {nodes.map((n) => {
          const fired = traceFired?.has(n.id);
          return (
            <g key={n.id} className={`bm-hub${fired ? " bm-fire" : ""}`}
              onClick={() => onSelectRegion(n.id)}
              role="button" aria-label={`${n.label}: ${n.count} entries`}>
              <circle cx={n.x} cy={n.y} r={hR} fill={n.color} fillOpacity={0.14} />
              <circle cx={n.x} cy={n.y} r={hR} fill="none"
                stroke={n.color} strokeWidth={fired ? 6 : 3}
                strokeOpacity={fired ? 1 : 0.85} />
              <text x={n.x} y={n.y - 26} textAnchor="middle" fontSize="40" fontWeight="800" fill={n.color}>
                {shortCount(n.count)}
              </text>
              <text x={n.x} y={n.y + 8} textAnchor="middle" fontSize="21" fontWeight="800" fill={t.text}>
                {n.label}
              </text>
              <text x={n.x} y={n.y + 34} textAnchor="middle" fontSize="16" fill={t.text3}>
                {n.editable ? "tap to edit" : "tap to view"}
              </text>
            </g>
          );
        })}
      </svg>
    </Box>
  );
}
const shortCount = (n) => (n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k` : `${n ?? 0}`);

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

const matchPct = (dist) => (typeof dist === "number" ? Math.max(0, Math.round((1 - dist) * 100)) : null);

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

  const [regionId, setRegionId] = useState(null);   // null = home
  const [items, setItems] = useState([]);
  const [loadingItems, setLoadingItems] = useState(false);
  const [query, setQuery] = useState("");
  const [reseeding, setReseeding] = useState(false);

  const [selected, setSelected] = useState(null);   // { kind, data }

  // Trace-a-question
  const [traceQ, setTraceQ] = useState("");
  const [tracing, setTracing] = useState(false);
  const [trace, setTrace] = useState(null);         // { fired:Set, groups:[{region,label,color,items}] }

  const region = useMemo(() => (map?.regions || []).find((r) => r.id === regionId) || null, [map, regionId]);

  const loadMap = useCallback(async () => {
    setLoadingMap(true);
    try { setMap(await fetchBrainMap()); }
    catch (e) { flash(e?.response?.data?.detail || "Could not load the brain map.", "error"); setMap({ available: false, regions: [] }); }
    finally { setLoadingMap(false); }
  }, [flash]);
  useEffect(() => { loadMap(); }, [loadMap]);

  // ── Load a region's nodes ───────────────────────────────────────────────────
  const loadRegion = useCallback(async (rid, q = "") => {
    setLoadingItems(true);
    try {
      if (rid === "core_rules") {
        const res = await fetchCoreRules();
        let rows = res.blocks || [];
        if (q) { const n = q.toLowerCase(); rows = rows.filter((b) => `${b.title} ${b.text}`.toLowerCase().includes(n)); }
        setItems(rows);
      } else if (rid === "customer_memory") {
        let rows = map?.customer_rules?.tags || [];
        if (q) { const n = q.toLowerCase(); rows = rows.filter((x) => `${x.label} ${x.when}`.toLowerCase().includes(n)); }
        setItems(rows);
      } else if (rid === "knowledge_gaps") {
        const data = await fetchKnowledgeGaps("open");
        let rows = data.items || [];
        if (q) { const n = q.toLowerCase(); rows = rows.filter((g) => (g.question || g.document || "").toLowerCase().includes(n)); }
        setItems(rows);
      } else {
        const data = await fetchKnowledgeEntries(rid, { q, limit: 100 });
        setItems(data.items || []);
      }
    } catch (e) { flash(e?.response?.data?.detail || "Failed to load region.", "error"); setItems([]); }
    finally { setLoadingItems(false); }
  }, [map, flash]);

  const openRegion = useCallback((rid) => {
    setRegionId(rid); setQuery(""); setSelected(null); setItems([]);
    loadRegion(rid, "");
  }, [loadRegion]);

  const goHome = () => { setRegionId(null); setSelected(null); setItems([]); setQuery(""); };

  // ── Trace a question across the retrieval collections ───────────────────────
  const runTrace = async () => {
    const q = traceQ.trim();
    if (q.length < 2) return;
    setTracing(true); setTrace(null);
    try {
      const cols = [
        { id: "product_knowledge", label: "Products", color: "#2563eb" },
        { id: "faq_policy", label: "FAQ & Policy", color: "#0d9488" },
        { id: "admin_knowledge", label: "Team Answers", color: "#7c3aed" },
      ];
      const results = await Promise.all(cols.map((c) =>
        fetchKnowledgeEntries(c.id, { q, limit: 3 }).then((d) => ({ ...c, items: d.items || [] })).catch(() => ({ ...c, items: [] }))
      ));
      // Team Answers only "fire" above the 0.6-distance trust threshold the bot uses.
      const thr = map?.retrieval?.admin_distance_threshold ?? 0.6;
      const fired = new Set(["customer_memory", "core_rules"]); // always injected
      const groups = results.map((r) => {
        const its = r.id === "admin_knowledge"
          ? r.items.filter((x) => typeof x.distance !== "number" || x.distance <= thr)
          : r.items;
        if (its.length) fired.add(r.id);
        return { ...r, items: its };
      });
      setTrace({ fired, groups, q });
    } catch (e) { flash(e?.response?.data?.detail || "Trace failed.", "error"); }
    finally { setTracing(false); }
  };
  const clearTrace = () => { setTrace(null); setTraceQ(""); };

  const handleReseed = async () => {
    if (!window.confirm("Rebuild Products + FAQ knowledge from the live catalogue and docs?")) return;
    setReseeding(true);
    try { const res = await reseedKnowledge(); flash(`Reseeded: ${res.products || 0} products, ${res.faq || 0} FAQ chunks.`); loadMap(); loadRegion(regionId, query); }
    catch (e) { flash(e?.response?.data?.detail || "Reseed failed.", "error"); }
    finally { setReseeding(false); }
  };

  // Reflect an edit/delete back into the map counts + open list without a full reload.
  const afterMutate = (delta = 0) => {
    if (delta && region) {
      setMap((m) => m ? { ...m, regions: m.regions.map((r) => r.id === region.id ? { ...r, count: Math.max(0, (r.count || 0) + delta) } : r) } : m);
    }
  };

  const unavailable = map && map.available === false;

  // ── Inspector title/subtitle by kind ────────────────────────────────────────
  const inspectorTitle = selected?.kind === "core_rules" ? selected.data.title
    : selected?.kind === "customer_memory" ? selected.data.label
    : selected?.kind === "knowledge_gaps" ? "Unanswered question"
    : selected?.kind === "admin_knowledge" ? "Team answer"
    : selected?.kind === "product_knowledge" ? (selected.data.metadata?.name || "Product memory")
    : "FAQ / Policy chunk";

  return (
    <ThemeProvider theme={muiTheme}>
      <Box sx={{ maxWidth: 980, width: "100%", mx: "auto", px: { xs: 1, sm: 0 }, pb: { xs: 4, sm: 2 }, boxSizing: "border-box" }}>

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
            {region && (
              <Button onClick={goHome} startIcon={<BackIcon />} variant="outlined"
                sx={{ color: "#fff", borderColor: "rgba(255,255,255,0.5)", textTransform: "none", fontWeight: 700,
                  "&:hover": { borderColor: "#fff", background: "rgba(255,255,255,0.12)" }, width: { xs: "100%", sm: "auto" } }}>
                Back to brain
              </Button>
            )}
          </Stack>
        </Paper>

        {banner && <Box mb={1.5}><Banner msg={banner} t={t} /></Box>}
        {unavailable && (
          <Box mb={2}><Banner t={t} msg={{ type: "error", text: "Vector store unavailable on the server (chromadb/fastembed not installed). Aria is on keyword fallback — Products / FAQ / Team Answers / Gaps are read-only until it's restored." }} /></Box>
        )}

        {loadingMap ? (
          <Box sx={{ textAlign: "center", py: 8 }}><CircularProgress /></Box>
        ) : !region ? (
          // ═══════════ HOME (brain graph) ═══════════
          <>
            {/* Trace-a-question */}
            <Paper sx={{ ...card(t), p: { xs: 1.5, sm: 2 }, mb: 2 }}>
              <Stack direction="row" alignItems="center" spacing={1} mb={1}>
                <TraceIcon sx={{ color: "#8b5cf6" }} />
                <Box sx={{ flex: 1 }}>
                  <Typography sx={{ fontSize: 14, fontWeight: 800, color: t.text }}>Trace a question</Typography>
                  <Typography sx={{ fontSize: 12, color: t.text3 }}>Type any customer message to see exactly which memories Aria would use to answer it.</Typography>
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

            {/* The brain */}
            <Paper sx={{ ...card(t), p: { xs: 1, sm: 2 }, mb: 2, background: t.canvasBg }}>
              <BrainGraph map={map} onSelectRegion={openRegion} traceFired={trace?.fired} compact={compact} t={t} />
              <Typography sx={{ textAlign: "center", fontSize: 12, color: t.text3, mt: 1 }}>
                {trace ? "Highlighted hubs are the memories answering your traced question." : "Tap any hub to open, inspect and edit that part of Aria's brain."}
              </Typography>
            </Paper>

            {/* Trace results */}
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
                      <Button size="small" sx={{ ml: "auto" }} onClick={() => openRegion(g.id)}>Open</Button>
                    </Stack>
                    <Stack spacing={0.75}>
                      {g.items.map((it) => (
                        <Box key={it.id} onClick={() => openRegion(g.id)} sx={{ p: 1, borderRadius: 2, bgcolor: t.rowBg, border: `1px solid ${t.rowBorder}`, cursor: "pointer" }}>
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

            {/* Redundant, very tappable region pills (mobile-friendly nav) */}
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
              {(map?.regions || []).map((r) => (
                <Box key={r.id} onClick={() => openRegion(r.id)} sx={{
                  cursor: "pointer", display: "flex", alignItems: "center", gap: 1, px: 1.5, py: 1, borderRadius: 2.5,
                  border: `1.5px solid ${r.color}55`, background: `${r.color}14`, color: t.text, fontWeight: 700, fontSize: 13,
                  flex: { xs: "1 1 44%", sm: "0 1 auto" }, minWidth: 0,
                }}>
                  <RegionIcon name={r.icon} sx={{ fontSize: 20, color: r.color }} />
                  <Box sx={{ minWidth: 0 }}>
                    <Typography sx={{ fontSize: 13, fontWeight: 800, color: t.text, lineHeight: 1.1, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{r.label}</Typography>
                    <Typography sx={{ fontSize: 11, color: t.text4 }}>{shortCount(r.count)} · {r.editable ? "editable" : "read-only"}</Typography>
                  </Box>
                </Box>
              ))}
            </Stack>
          </>
        ) : (
          // ═══════════ REGION VIEW ═══════════
          <RegionView
            region={region} items={items} loading={loadingItems} query={query} setQuery={setQuery}
            onSearch={(q) => loadRegion(region.id, q)} onReload={() => loadRegion(region.id, query)}
            onOpenNode={(kind, data) => setSelected({ kind, data })}
            onReseed={handleReseed} reseeding={reseeding} unavailable={unavailable}
            flash={flash} t={t} compact={compact} map={map}
          />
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
                <RegionIcon name={region?.icon} sx={{ color: region?.color }} />
                <Typography sx={{ fontSize: 15, fontWeight: 800, color: t.text, flex: 1 }}>{inspectorTitle}</Typography>
                <IconButton onClick={() => setSelected(null)}><CloseIcon /></IconButton>
              </Stack>
              {selected.kind === "core_rules" && (
                <CoreRuleEditor block={selected.data} t={t} flash={flash}
                  onSaved={(b) => { setSelected({ kind: "core_rules", data: b }); setItems((p) => p.map((x) => x.id === b.id ? b : x)); }} />
              )}
              {(selected.kind === "product_knowledge" || selected.kind === "faq_policy" || selected.kind === "admin_knowledge") && (
                <ChromaEntryEditor collection={selected.kind} entry={selected.data} t={t} flash={flash}
                  onSaved={(e) => { if (e) { setSelected({ kind: selected.kind, data: e }); setItems((p) => p.map((x) => x.id === e.id ? e : x)); } }}
                  onDeleted={(id) => { setItems((p) => p.filter((x) => x.id !== id)); afterMutate(-1); setSelected(null); }} />
              )}
              {selected.kind === "knowledge_gaps" && (
                <GapEditor entry={selected.data} t={t} flash={flash}
                  onResolved={(id) => { setItems((p) => p.filter((x) => x.id !== id)); afterMutate(-1); setSelected(null); loadMap(); }}
                  onDismissed={(id) => { setItems((p) => p.filter((x) => x.id !== id)); afterMutate(-1); setSelected(null); }} />
              )}
              {selected.kind === "customer_memory" && <TagView tag={selected.data} t={t} />}
            </Box>
          )}
        </Drawer>
      </Box>
    </ThemeProvider>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Region view (list of nodes + region-level actions)
// ─────────────────────────────────────────────────────────────────────────────
function RegionView({ region, items, loading, query, setQuery, onSearch, onReload, onOpenNode, onReseed, reseeding, unavailable, flash, t }) {
  const rid = region.id;
  const searchable = rid !== "customer_memory";
  const isChroma = ["product_knowledge", "faq_policy", "admin_knowledge"].includes(rid);

  return (
    <>
      {/* Region header */}
      <Paper sx={{ ...card(t), p: 2, mb: 1.5, borderLeft: `4px solid ${region.color}` }}>
        <Stack direction="row" alignItems="center" spacing={1.25}>
          <Box sx={{ width: 40, height: 40, borderRadius: 2, display: "grid", placeItems: "center", background: `${region.color}1f` }}>
            <RegionIcon name={region.icon} sx={{ color: region.color }} />
          </Box>
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Stack direction="row" alignItems="center" spacing={1} flexWrap="wrap" useFlexGap>
              <Typography sx={{ fontSize: 16, fontWeight: 800, color: t.text }}>{region.label}</Typography>
              <Chip size="small" label={`${(region.count ?? 0).toLocaleString()} ${region.editable ? "" : "· read-only"}`.trim()} sx={{ bgcolor: `${region.color}1f`, color: region.color, fontWeight: 700 }} />
            </Stack>
            <Typography sx={{ fontSize: 12.5, color: t.text3, mt: 0.25 }}>{region.description}</Typography>
            {region.source && <Typography sx={{ fontSize: 11.5, color: t.text4, mt: 0.25 }}>Source: {region.source}</Typography>}
          </Box>
          {rid === "product_knowledge" && (
            <Button onClick={onReseed} disabled={reseeding || unavailable} variant="outlined" size="small"
              startIcon={reseeding ? <CircularProgress size={14} /> : <RefreshIcon />} sx={{ flexShrink: 0 }}>
              {reseeding ? "…" : "Reseed"}
            </Button>
          )}
        </Stack>
      </Paper>

      {/* Region-level extras */}
      {rid === "admin_knowledge" && <TeachInline t={t} flash={flash} onTaught={onReload} />}
      {rid === "faq_policy" && <FaqSources t={t} flash={flash} onChanged={onReload} />}

      {/* Search */}
      {searchable && (
        <Stack direction={{ xs: "column", sm: "row" }} spacing={1} mb={1.5}>
          <TextField size="small" fullWidth value={query} onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && onSearch(query)} disabled={unavailable && isChroma}
            placeholder={`Search ${region.label}…`}
            InputProps={{ startAdornment: <InputAdornment position="start"><SearchIcon sx={{ fontSize: 18, color: t.text4 }} /></InputAdornment>, sx: { borderRadius: 2.5 } }} />
          <Stack direction="row" spacing={1}>
            <Button variant="contained" onClick={() => onSearch(query)} disabled={unavailable && isChroma} sx={{ borderRadius: 2.5, px: 3, flex: { xs: 1, sm: "0 0 auto" } }}>Search</Button>
            {query && <Button onClick={() => { setQuery(""); onSearch(""); }}>Clear</Button>}
          </Stack>
        </Stack>
      )}

      {/* Node list */}
      {loading ? (
        <Box sx={{ textAlign: "center", py: 5 }}><CircularProgress size={26} /></Box>
      ) : items.length === 0 ? (
        <Paper sx={{ ...card(t), py: 5, textAlign: "center" }}>
          <Typography sx={{ color: t.text4, fontSize: 14 }}>
            {rid === "knowledge_gaps" ? "No open gaps — Aria could answer everything customers asked 🎉" : "Nothing here yet."}
          </Typography>
        </Paper>
      ) : (
        <Stack spacing={1.25}>
          {items.map((it) => (
            <NodeCard key={nodeKey(rid, it)} rid={rid} item={it} region={region} t={t} onOpen={onOpenNode} />
          ))}
        </Stack>
      )}
    </>
  );
}

const nodeKey = (rid, it) => rid === "core_rules" ? it.id : rid === "customer_memory" ? it.id : it.id;

// One card per node, styled by region kind.
function NodeCard({ rid, item, region, t, onOpen }) {
  const open = () => onOpen(rid, item);

  if (rid === "core_rules") {
    const off = item.enabled === false;
    return (
      <Paper onClick={open} sx={{ ...card(t), p: 1.5, cursor: "pointer", borderLeft: `4px solid ${off ? t.text4 : region.color}`, opacity: off ? 0.7 : 1, "&:hover": { borderColor: region.color } }}>
        <Stack direction="row" alignItems="center" spacing={1} mb={0.5} flexWrap="wrap" useFlexGap>
          <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text }}>{item.title}</Typography>
          <Chip size="small" label={item.group} sx={{ height: 20, fontSize: 11, bgcolor: t.chipBg, color: t.text3 }} />
          {item.overridden && <Chip size="small" label="customised" sx={{ height: 20, fontSize: 11, bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />}
          {off && <Chip size="small" label="OFF" sx={{ height: 20, fontSize: 11, bgcolor: "#fee2e2", color: "#b91c1c", fontWeight: 700 }} />}
          <Box sx={{ flex: 1 }} />
          <EditIcon sx={{ fontSize: 18, color: t.text4 }} />
        </Stack>
        <Typography sx={{ fontSize: 12.5, color: t.text3, display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflow: "hidden" }}>{item.text}</Typography>
      </Paper>
    );
  }

  if (rid === "customer_memory") {
    return (
      <Paper onClick={open} sx={{ ...card(t), p: 1.5, cursor: "pointer", borderLeft: `4px solid ${region.color}` }}>
        <Stack direction="row" alignItems="center" spacing={1}>
          <PeopleIcon sx={{ color: region.color, fontSize: 20 }} />
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text }}>{item.label}</Typography>
            <Typography sx={{ fontSize: 12, color: t.text3, display: "-webkit-box", WebkitLineClamp: 1, WebkitBoxOrient: "vertical", overflow: "hidden" }}>{item.when}</Typography>
          </Box>
          {item.threshold_env ? <Chip size="small" label={String(item.value)} sx={{ bgcolor: t.chipBg, color: t.text2, fontWeight: 700 }} /> : <LockIcon sx={{ fontSize: 16, color: t.text4 }} />}
        </Stack>
      </Paper>
    );
  }

  if (rid === "knowledge_gaps") {
    const asked = Number(item.count || 1);
    return (
      <Paper onClick={open} sx={{ ...card(t), p: 1.5, cursor: "pointer", borderLeft: "4px solid #dc2626" }}>
        <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap mb={0.5}>
          <Chip size="small" label={item.kind === "product_missing" ? "Product not found" : "Info missing"} sx={{ height: 20, fontSize: 11, bgcolor: "#fee2e2", color: "#b91c1c", fontWeight: 700 }} />
          {asked > 1 && <Chip size="small" label={`asked ${asked}×`} sx={{ height: 20, fontSize: 11, bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />}
        </Stack>
        <Typography sx={{ fontSize: 13, fontWeight: 700, color: t.text }}>{item.question || item.document}</Typography>
      </Paper>
    );
  }

  // Chroma content nodes (products / faq / team answers)
  const meta = item.metadata || {};
  const isQA = rid === "admin_knowledge";
  return (
    <Paper onClick={open} sx={{ ...card(t), p: 1.5, cursor: "pointer", "&:hover": { borderColor: region.color } }}>
      <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap mb={0.5}>
        {meta.name && <Chip size="small" label={meta.name} sx={{ height: 22, fontWeight: 700, bgcolor: "#dbeafe", color: "#1d4ed8" }} />}
        {meta.category && <Chip size="small" variant="outlined" label={meta.category} sx={{ height: 22 }} />}
        {meta.price && <Chip size="small" label={meta.price} sx={{ height: 22, bgcolor: "#dcfce7", color: "#15803d", fontWeight: 700 }} />}
        {meta.label && <Chip size="small" label={meta.label} sx={{ height: 22, bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />}
        {meta.source && !meta.label && <Chip size="small" variant="outlined" label={meta.source} sx={{ height: 22 }} />}
        {matchPct(item.distance) != null && <Chip size="small" label={`${matchPct(item.distance)}%`} sx={{ height: 22, bgcolor: "#eef2ff", color: "#4338ca" }} />}
        <Box sx={{ flex: 1 }} />
        <EditIcon sx={{ fontSize: 18, color: t.text4 }} />
      </Stack>
      <Typography sx={{ fontSize: 12.5, color: t.text2, whiteSpace: "pre-wrap", display: "-webkit-box", WebkitLineClamp: 3, WebkitBoxOrient: "vertical", overflow: "hidden" }}>
        {isQA ? `${meta.question || item.document}${meta.answer ? `  →  ${meta.answer}` : ""}` : item.document}
      </Typography>
    </Paper>
  );
}
