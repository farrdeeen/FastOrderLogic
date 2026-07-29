// src/knowledge/KnowledgeBasePage.jsx
// Admin panel for the sales agent's RAG knowledge base (MySQL brain store):
// inspect, search, edit and prune what the bot knows + has learned, edit the
// training doc, upload labeled documents, and reseed from the live catalogue.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Box, Paper, Typography, Button, TextField, Chip, IconButton, Stack,
  CircularProgress, Tooltip, InputAdornment, ThemeProvider, createTheme,
  Tabs, Tab,
} from "@mui/material";
import {
  Search as SearchIcon, Delete as DeleteIcon, Edit as EditIcon, Save as SaveIcon,
  Close as CloseIcon, Refresh as RefreshIcon, Psychology as BrainIcon,
  Inventory2 as ProductIcon, MenuBook as FaqIcon, School as LearnIcon,
  UploadFile as UploadIcon, Article as DocIcon, ReportProblem as GapIcon,
  CheckCircle as ResolveIcon, Hub as HubIcon,
} from "@mui/icons-material";
import {
  fetchKnowledgeStats, fetchKnowledgeEntries, updateKnowledgeEntry, deleteKnowledgeEntry,
  reseedKnowledge, getTrainingDoc, saveTrainingDoc, listDocuments, uploadDocument, deleteDocument,
  teachAnswer, fetchKnowledgeGaps, resolveKnowledgeGap, dismissKnowledgeGap,
} from "./knowledgeApi";
import { useThemeController } from "../dashboard/theme";
import BrainMapPage from "./BrainMapPage";

const COLLECTIONS = [
  { id: "knowledge_gaps", label: "Gaps", hint: "Questions the bot could NOT answer — add the answer and it's live instantly", icon: <GapIcon />, color: "#dc2626", bg: "#fee2e2" },
  { id: "admin_knowledge", label: "Team Answers", hint: "Curated Q&A — the bot's most trusted source, live immediately", icon: <LearnIcon />, color: "#7c3aed", bg: "#f3e8ff" },
  { id: "product_knowledge", label: "Products", hint: "From the live catalogue", icon: <ProductIcon />, color: "#2563eb", bg: "#dbeafe" },
  { id: "faq_policy", label: "FAQ & Policies", hint: "Training doc + uploaded docs", icon: <FaqIcon />, color: "#0d9488", bg: "#ccfbf1" },
];

// ── Theme tokens for the bespoke (non-MUI-default) bits. Light values match the
//    original look exactly; dark turns this "brain centre" cool + readable. ──
const kbTokens = (dark) => (dark
  ? {
      text: "#e9eef8", text2: "#aab6cf", text3: "#9aa6c2", text4: "#7c89a3",
      cardBorder: "rgba(148,163,184,0.18)", cardShadow: "0 1px 2px rgba(0,0,0,0.4)",
      heroGradient:
        "radial-gradient(120% 150% at 0% 0%, rgba(124,58,237,0.50), transparent 60%)," +
        "radial-gradient(120% 150% at 100% 0%, rgba(14,165,233,0.42), transparent 60%)," +
        "linear-gradient(135deg, #1b1640 0%, #2a1c5e 55%, #0b3a52 120%)",
      heroGlow: "0 0 0 1px rgba(129,140,248,0.22), 0 26px 60px -26px rgba(124,58,237,0.65)",
      pillBg: "rgba(148,163,184,0.06)", pillBorder: "rgba(148,163,184,0.22)",
      pillText: "#aab6cf", pillChipBg: "rgba(148,163,184,0.16)",
      docInputBg: "rgba(255,255,255,0.03)",
      docRowBg: "rgba(148,163,184,0.06)", docRowBorder: "rgba(148,163,184,0.14)",
      bannerOkBg: "rgba(34,197,94,0.14)", bannerOkBorder: "rgba(34,197,94,0.32)", bannerOkText: "#5fe39a",
      bannerErrBg: "rgba(244,63,94,0.14)", bannerErrBorder: "rgba(244,63,94,0.32)", bannerErrText: "#ff8fa0",
      teachBorder: "rgba(168,85,247,0.38)",
    }
  : {
      text: "#1e293b", text2: "#475569", text3: "#64748b", text4: "#94a3b8",
      cardBorder: "#eceef3", cardShadow: "0 1px 3px rgba(16,24,40,0.04)",
      heroGradient: "linear-gradient(135deg, #6366f1 0%, #8b5cf6 55%, #0ea5e9 120%)",
      heroGlow: "0 1px 3px rgba(16,24,40,0.04)",
      pillBg: "#fff", pillBorder: "#e5e7eb", pillText: "#64748b", pillChipBg: "#f1f5f9",
      docInputBg: "#fafbfc",
      docRowBg: "#f8fafc", docRowBorder: "#eef1f6",
      bannerOkBg: "#ecfdf5", bannerOkBorder: "#a7f3d0", bannerOkText: "#047857",
      bannerErrBg: "#fef2f2", bannerErrBorder: "#fecaca", bannerErrText: "#b91c1c",
      teachBorder: "#e9d5ff",
    });

const kbCard = (t) => ({ borderRadius: 3, border: `1px solid ${t.cardBorder}`, boxShadow: t.cardShadow });

// MUI theme drives the component chrome (inputs, paper bg, borders, buttons) so
// every TextField/Chip/Button is legible in dark without per-field overrides.
const makeMuiTheme = (dark) => createTheme(dark
  ? {
      palette: {
        mode: "dark",
        background: { default: "#0a0f1e", paper: "#111a2c" },
        text: { primary: "#e9eef8", secondary: "#aab6cf", disabled: "#7c89a3" },
        divider: "rgba(148,163,184,0.18)",
        primary: { main: "#818cf8" },
        error: { main: "#fb7185" },
        success: { main: "#34d399" },
      },
      components: { MuiPaper: { styleOverrides: { root: { backgroundImage: "none" } } } },
    }
  : {});

// "Synapse" pulse behind the brain icon (dark only).
function injectKbStyles() {
  if (typeof document === "undefined" || document.getElementById("kb-styles")) return;
  const s = document.createElement("style");
  s.id = "kb-styles";
  s.textContent = `
    @keyframes kb-pulse {
      0%, 100% { box-shadow: 0 0 14px 1px rgba(129,140,248,0.30); }
      50%      { box-shadow: 0 0 28px 6px rgba(129,140,248,0.55); }
    }`;
  document.head.appendChild(s);
}

const useT = () => kbTokens(useThemeController().dark);

function Banner({ msg }) {
  const t = useT();
  if (!msg) return null;
  const ok = msg.type !== "error";
  return (
    <Box sx={{
      px: 1.75, py: 1.1, borderRadius: 2, fontSize: 13, fontWeight: 600,
      border: `1px solid ${ok ? t.bannerOkBorder : t.bannerErrBorder}`,
      background: ok ? t.bannerOkBg : t.bannerErrBg, color: ok ? t.bannerOkText : t.bannerErrText,
    }}>
      {msg.text}
    </Box>
  );
}

// Card for one knowledge GAP — an unanswered customer question. The admin types
// the answer inline; Resolve pushes it into Team Answers (live immediately).
function GapCard({ entry, onResolve, onDismiss }) {
  const t = useT();
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const kindLabel = entry.kind === "product_missing" ? "Product not found" : "Info missing";
  const asked = Number(entry.count || 1);

  const resolve = async () => {
    if (answer.trim().length < 2) return;
    setBusy(true);
    try { await onResolve(entry.id, answer.trim()); } finally { setBusy(false); }
  };

  return (
    <Paper sx={{ ...kbCard(t), p: 1.75, borderLeft: "4px solid #dc2626" }}>
      <Stack spacing={1}>
        <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap>
          <Chip size="small" label={kindLabel} sx={{ height: 20, fontSize: 11, bgcolor: "#fee2e2", color: "#b91c1c", fontWeight: 700 }} />
          {asked > 1 && <Chip size="small" label={`asked ${asked}×`} sx={{ height: 20, fontSize: 11, bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />}
          {entry.product_hint && <Chip size="small" variant="outlined" label={entry.product_hint} sx={{ height: 20, fontSize: 11 }} />}
        </Stack>
        <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text }}>
          {entry.question || entry.document}
        </Typography>
        <TextField size="small" fullWidth multiline minRows={2}
          label="Answer (goes live for the bot immediately)"
          placeholder="Write the reply the bot should give — Hinglish is fine."
          value={answer} onChange={(e) => setAnswer(e.target.value)} />
        <Stack direction="row" spacing={1} justifyContent="flex-end">
          <Button size="small" onClick={() => onDismiss(entry.id)} disabled={busy}>Dismiss</Button>
          <Button size="small" variant="contained" startIcon={<ResolveIcon />} onClick={resolve}
            disabled={busy || answer.trim().length < 2}
            sx={{ bgcolor: "#16a34a", "&:hover": { bgcolor: "#15803d" } }}>
            {busy ? "Saving…" : "Resolve & teach"}
          </Button>
        </Stack>
      </Stack>
    </Paper>
  );
}

function EntryCard({ collection, entry, onDelete, onSave }) {
  const t = useT();
  const meta = entry.metadata || {};
  const isSale = collection === "admin_knowledge";
  const [editing, setEditing] = useState(false);
  const [question, setQuestion] = useState(meta.question || entry.document || "");
  const [answer, setAnswer] = useState(meta.answer || "");
  const [busy, setBusy] = useState(false);
  const match = typeof entry.distance === "number" ? (1 - entry.distance) : null;

  const save = async () => {
    setBusy(true);
    try {
      await onSave(entry.id, {
        document: isSale ? question : entry.document,
        metadata: isSale ? { ...meta, question, answer } : meta,
      });
      setEditing(false);
    } finally { setBusy(false); }
  };

  return (
    <Paper sx={{ ...kbCard(t), p: 1.75, transition: "border-color .15s", "&:hover": { borderColor: t.pillBorder } }}>
      {isSale ? (
        editing ? (
          <Stack spacing={1}>
            <TextField size="small" label="Customer question" value={question} onChange={(e) => setQuestion(e.target.value)} fullWidth />
            <TextField size="small" label="Best reply (taught answer)" value={answer} onChange={(e) => setAnswer(e.target.value)} fullWidth multiline minRows={2} />
            <Stack direction="row" spacing={1} justifyContent="flex-end">
              <Button size="small" startIcon={<CloseIcon />} onClick={() => setEditing(false)} disabled={busy}>Cancel</Button>
              <Button size="small" variant="contained" startIcon={<SaveIcon />} onClick={save} disabled={busy}>Save</Button>
            </Stack>
          </Stack>
        ) : (
          <Stack spacing={0.75}>
            <Stack direction="row" spacing={1} alignItems="flex-start">
              <Box sx={{ width: 4, alignSelf: "stretch", borderRadius: 2, background: "#7c3aed", flexShrink: 0 }} />
              <Box sx={{ flex: 1, minWidth: 0 }}>
                <Typography sx={{ fontSize: 13.5, fontWeight: 800, color: t.text }}>{meta.question || entry.document}</Typography>
                <Typography sx={{ fontSize: 13, color: t.text2, whiteSpace: "pre-wrap", mt: 0.25 }}>
                  {meta.answer || <em style={{ color: t.text4 }}>(no answer stored)</em>}
                </Typography>
              </Box>
            </Stack>
            <Stack direction="row" spacing={0.5} alignItems="center">
              {match != null && <Chip size="small" label={`${Math.round(match * 100)}% match`} sx={{ height: 20, fontSize: 11, bgcolor: "#eef2ff", color: "#4338ca" }} />}
              <Box sx={{ flex: 1 }} />
              <Tooltip title="Edit"><IconButton size="small" onClick={() => setEditing(true)}><EditIcon fontSize="small" /></IconButton></Tooltip>
              <Tooltip title="Delete"><IconButton size="small" color="error" onClick={() => onDelete(entry.id)}><DeleteIcon fontSize="small" /></IconButton></Tooltip>
            </Stack>
          </Stack>
        )
      ) : (
        <Stack spacing={0.75}>
          <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap>
            {meta.name && <Chip size="small" label={meta.name} sx={{ height: 22, fontWeight: 700, bgcolor: "#dbeafe", color: "#1d4ed8" }} />}
            {meta.category && <Chip size="small" variant="outlined" label={meta.category} sx={{ height: 22 }} />}
            {meta.price && <Chip size="small" label={meta.price} sx={{ height: 22, bgcolor: "#dcfce7", color: "#15803d", fontWeight: 700 }} />}
            {meta.label && <Chip size="small" label={meta.label} sx={{ height: 22, bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />}
            {meta.source && !meta.label && <Chip size="small" variant="outlined" label={meta.source} sx={{ height: 22 }} />}
            {match != null && <Chip size="small" label={`${Math.round(match * 100)}%`} sx={{ height: 22, bgcolor: "#eef2ff", color: "#4338ca" }} />}
          </Stack>
          <Typography sx={{ fontSize: 12.5, color: t.text2, whiteSpace: "pre-wrap", lineHeight: 1.5 }}>{entry.document}</Typography>
          <Box sx={{ textAlign: "right" }}>
            <Tooltip title="Delete"><IconButton size="small" color="error" onClick={() => onDelete(entry.id)}><DeleteIcon fontSize="small" /></IconButton></Tooltip>
          </Box>
        </Stack>
      )}
    </Paper>
  );
}

function TeachPanel({ onTaught }) {
  const t = useT();
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const flash = (text, type = "success") => { setMsg({ text, type }); setTimeout(() => setMsg(null), 3500); };

  const canSave = question.trim().length >= 3 && answer.trim().length >= 2;
  const handleTeach = async () => {
    if (!canSave) return;
    setBusy(true);
    try {
      await teachAnswer(question.trim(), answer.trim());
      flash("Taught! The AI will reuse this answer for similar questions.");
      setQuestion(""); setAnswer("");
      onTaught?.();
    } catch (e) {
      flash(e?.response?.data?.detail || "Could not save. Is the knowledge base available?", "error");
    } finally { setBusy(false); }
  };

  return (
    <Paper sx={{ ...kbCard(t), p: 2, mb: 2.5, borderColor: t.teachBorder }}>
      <Stack direction="row" alignItems="center" spacing={1} mb={1.25}>
        <LearnIcon sx={{ color: "#7c3aed" }} />
        <Box sx={{ flex: 1 }}>
          <Typography sx={{ fontSize: 14.5, fontWeight: 800, color: t.text }}>Teach the AI a Q&amp;A</Typography>
          <Typography sx={{ fontSize: 12, color: t.text3 }}>
            Write a customer question and the ideal reply. The bot reuses it for similar questions —
            Hinglish is fine. For facts (warranty, RD service, prices) prefer the training document below.
          </Typography>
        </Box>
      </Stack>
      {msg && <Box mb={1.5}><Banner msg={msg} /></Box>}
      <Stack spacing={1.25}>
        <TextField size="small" fullWidth label="Customer question"
          placeholder="e.g. Morpho L1 me kitne saal ki RD service aati hai?"
          value={question} onChange={(e) => setQuestion(e.target.value)} />
        <TextField size="small" fullWidth multiline minRows={2} label="Ideal reply (taught answer)"
          placeholder="e.g. Morpho L1 1 saal ki RD service ke saath aata hai, uske baad renew hoti hai."
          value={answer} onChange={(e) => setAnswer(e.target.value)} />
        <Box sx={{ textAlign: "right" }}>
          <Button variant="contained" size="small" startIcon={<LearnIcon />}
            onClick={handleTeach} disabled={!canSave || busy}
            sx={{ bgcolor: "#7c3aed", "&:hover": { bgcolor: "#6d28d9" } }}>
            {busy ? "Teaching…" : "Teach AI"}
          </Button>
        </Box>
      </Stack>
    </Paper>
  );
}

function DocsAndTrainingPanel({ onChanged }) {
  const t = useT();
  const [doc, setDoc] = useState("");
  const [docLoaded, setDocLoaded] = useState(false);
  const [savingDoc, setSavingDoc] = useState(false);
  const [docs, setDocs] = useState([]);
  const [label, setLabel] = useState("");
  const [file, setFile] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [msg, setMsg] = useState(null);
  const [open, setOpen] = useState(false);

  const flash = (text, type = "success") => { setMsg({ text, type }); setTimeout(() => setMsg(null), 3500); };

  useEffect(() => {
    getTrainingDoc().then((c) => { setDoc(c); setDocLoaded(true); }).catch(() => setDocLoaded(true));
    listDocuments().then(setDocs).catch(() => {});
  }, []);

  const handleUpload = async () => {
    if (!file) return flash("Choose a file first.", "error");
    setUploading(true);
    try { await uploadDocument(file, label || "document"); flash("Document uploaded & indexed."); setFile(null); setLabel(""); setDocs(await listDocuments()); onChanged?.(); }
    catch (e) { flash(e?.response?.data?.detail || "Upload failed.", "error"); }
    finally { setUploading(false); }
  };
  const handleDeleteDoc = async (name) => {
    if (!window.confirm("Remove this document from the knowledge base?")) return;
    try { await deleteDocument(name); setDocs(await listDocuments()); onChanged?.(); flash("Document removed."); }
    catch { flash("Delete failed.", "error"); }
  };

  return (
    <Paper sx={{ ...kbCard(t), p: 2, mb: 2.5 }}>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ cursor: "pointer" }} onClick={() => setOpen((o) => !o)}>
        <DocIcon sx={{ color: "#6366f1" }} />
        <Typography sx={{ fontSize: 14.5, fontWeight: 800, color: t.text, flex: 1 }}>
          Training Document & Knowledge Files
        </Typography>
        <Chip size="small" label={`${docs.length} doc${docs.length === 1 ? "" : "s"}`} sx={{ bgcolor: "#eef2ff", color: "#4338ca", fontWeight: 700 }} />
        <Button size="small">{open ? "Hide" : "Manage"}</Button>
      </Stack>

      {open && (
        <Box sx={{ mt: 2 }}>
          {msg && <Box mb={1.5}><Banner msg={msg} /></Box>}
          <Typography sx={{ fontSize: 12.5, fontWeight: 800, mb: 0.5, color: t.text2, textTransform: "uppercase", letterSpacing: 0.4 }}>
            Top-level policy document (training doc)
          </Typography>
          <Typography sx={{ fontSize: 12, color: t.text3, mb: 1.25 }}>
            The store's core policy facts (payment, warranty, delivery, contacts). Download it,
            edit in any text editor, then re-upload — the bot re-indexes it instantly.
            {docLoaded ? ` Current size: ${(doc || "").length.toLocaleString()} characters.` : " Loading…"}
          </Typography>
          <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
            <Button variant="outlined" size="small" startIcon={<DocIcon />} disabled={!docLoaded || !doc}
              onClick={() => {
                const blob = new Blob([doc || ""], { type: "text/plain;charset=utf-8" });
                const url = URL.createObjectURL(blob);
                const a = document.createElement("a");
                a.href = url;
                a.download = "training_doc.txt";
                a.click();
                URL.revokeObjectURL(url);
              }}>
              Download for editing
            </Button>
            <Button variant="contained" size="small" component="label" startIcon={<UploadIcon />} disabled={savingDoc}>
              {savingDoc ? "Uploading…" : "Re-upload edited file"}
              <input hidden type="file" accept=".txt,.md" onChange={async (e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                if (!f) return;
                try {
                  const content = await f.text();
                  if (!content.trim()) return flash("The file is empty.", "error");
                  setDoc(content);
                  setSavingDoc(true);
                  await saveTrainingDoc(content);
                  flash("Policy document replaced & re-indexed — live now.");
                  onChanged?.();
                } catch (err) {
                  flash(err?.response?.data?.detail || "Upload failed.", "error");
                } finally { setSavingDoc(false); }
              }} />
            </Button>
          </Stack>

          <Typography sx={{ fontSize: 12.5, fontWeight: 800, mt: 3, mb: 0.5, color: t.text2, textTransform: "uppercase", letterSpacing: 0.4 }}>
            Labeled documents
          </Typography>
          <Typography sx={{ fontSize: 12, color: t.text3, mb: 1.25 }}>
            Upload a .txt / .md / .pdf with a purpose label — the bot pulls from it when relevant
            (e.g. <b>company_details</b> → questions about your address/company).
          </Typography>
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
            <TextField size="small" placeholder="label e.g. company_details" value={label} onChange={(e) => setLabel(e.target.value)} sx={{ minWidth: 220 }} />
            <Button variant="outlined" component="label" size="small" startIcon={<UploadIcon />}>
              {file ? file.name.slice(0, 20) : "Choose file"}
              <input hidden type="file" accept=".txt,.md,.pdf" onChange={(e) => setFile(e.target.files?.[0] || null)} />
            </Button>
            <Button variant="contained" size="small" onClick={handleUpload} disabled={uploading || !file}>{uploading ? "Uploading…" : "Upload"}</Button>
          </Stack>
          {docs.length > 0 && (
            <Stack spacing={0.75} mt={1.75}>
              {docs.map((d) => (
                <Stack key={d.name} direction="row" alignItems="center" spacing={1} sx={{ p: 1, borderRadius: 2, bgcolor: t.docRowBg, border: `1px solid ${t.docRowBorder}` }}>
                  <Chip size="small" label={d.label} sx={{ bgcolor: "#fef3c7", color: "#b45309", fontWeight: 700 }} />
                  <Typography sx={{ fontSize: 12.5, flex: 1, color: t.text2, overflow: "hidden", textOverflow: "ellipsis" }}>{d.filename}</Typography>
                  <IconButton size="small" color="error" onClick={() => handleDeleteDoc(d.name)}><DeleteIcon fontSize="small" /></IconButton>
                </Stack>
              ))}
            </Stack>
          )}
        </Box>
      )}
    </Paper>
  );
}

export default function KnowledgeBasePage({ isSuperAdmin = false }) {
  injectKbStyles();
  const { dark } = useThemeController();
  const t = kbTokens(dark);
  const muiTheme = useMemo(() => makeMuiTheme(dark), [dark]);
  const [mainTab, setMainTab] = useState("kb");

  const [stats, setStats] = useState(null);
  const [collection, setCollection] = useState("knowledge_gaps");
  const [query, setQuery] = useState("");
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(false);
  const [reseeding, setReseeding] = useState(false);
  const [banner, setBanner] = useState(null);

  const flash = (text, type = "success") => { setBanner({ text, type }); setTimeout(() => setBanner(null), 3500); };
  const loadStats = useCallback(async () => {
    try { setStats(await fetchKnowledgeStats()); } catch { setStats({ available: false }); }
  }, []);
  const loadItems = useCallback(async (col, q) => {
    setLoading(true);
    try {
      if (col === "knowledge_gaps") {
        // Open gaps, most-asked first; client-side text filter.
        const data = await fetchKnowledgeGaps("open");
        let rows = data.items || [];
        if (q) {
          const needle = q.toLowerCase();
          rows = rows.filter((g) => (g.question || g.document || "").toLowerCase().includes(needle));
        }
        setItems(rows);
      } else {
        const data = await fetchKnowledgeEntries(col, { q, limit: 100 });
        setItems(data.items || []);
      }
    }
    catch (err) { flash(err?.response?.data?.detail || "Failed to load entries.", "error"); setItems([]); }
    finally { setLoading(false); }
  }, []);

  const handleResolveGap = async (gapId, answer) => {
    try {
      await resolveKnowledgeGap(gapId, answer);
      setItems((p) => p.filter((x) => x.id !== gapId));
      loadStats();
      flash("Answered! The bot uses this from the very next customer message.");
    } catch (err) { flash(err?.response?.data?.detail || "Could not resolve the gap.", "error"); }
  };
  const handleDismissGap = async (gapId) => {
    try {
      await dismissKnowledgeGap(gapId);
      setItems((p) => p.filter((x) => x.id !== gapId));
      loadStats();
      flash("Gap dismissed.");
    } catch { flash("Dismiss failed.", "error"); }
  };

  useEffect(() => { loadStats(); }, [loadStats]);
  useEffect(() => { loadItems(collection, ""); setQuery(""); }, [collection, loadItems]);

  const handleDelete = async (id) => {
    if (!window.confirm("Remove this entry from the knowledge base?")) return;
    try { await deleteKnowledgeEntry(collection, id); setItems((p) => p.filter((x) => x.id !== id)); loadStats(); flash("Entry removed."); }
    catch { flash("Delete failed.", "error"); }
  };
  const handleSave = async (id, payload) => {
    try { const res = await updateKnowledgeEntry(collection, id, payload); setItems((p) => p.map((x) => (x.id === id ? res.entry || x : x))); flash("Saved."); }
    catch { flash("Save failed.", "error"); }
  };
  const handleReseed = async () => {
    if (!window.confirm("Rebuild product + FAQ knowledge from the live catalogue and docs?")) return;
    setReseeding(true);
    try { const res = await reseedKnowledge(); flash(`Reseeded: ${res.products || 0} products, ${res.faq || 0} FAQ chunks.`); loadStats(); loadItems(collection, query); }
    catch (err) { flash(err?.response?.data?.detail || "Reseed failed.", "error"); }
    finally { setReseeding(false); }
  };

  const counts = stats?.collections || {};
  const unavailable = stats && stats.available === false;
  const totalEntries = Object.values(counts).reduce((s, n) => s + (n || 0), 0);
  const active = COLLECTIONS.find((c) => c.id === collection);

  return (
    <ThemeProvider theme={muiTheme}>
    <Box sx={{
      // The KB list reads better narrow, but the Brain Map is a canvas — it gets
      // the full screen (same "fill on big monitors" idea as the dashboard page).
      maxWidth: mainTab === "brain" ? "none" : 960,
      width: "100%", mx: "auto", boxSizing: "border-box",
      // Breathing room on phones — the dashboard shell may not pad small screens.
      px: { xs: 1, sm: 0 }, pb: { xs: 3, sm: 0 },
    }}>
      {/* Brain Map is a super-admin-only tab tucked inside Knowledge, rather than
          its own nav page — everything below only shows when the "kb" tab is active. */}
      {isSuperAdmin && (
        <Tabs
          value={mainTab}
          onChange={(_, v) => setMainTab(v)}
          sx={{
            mb: 2, minHeight: 40,
            "& .MuiTab-root": { minHeight: 40, textTransform: "none", fontWeight: 700, fontSize: 13.5, color: t.text3 },
            "& .MuiTab-root.Mui-selected": { color: t.text },
          }}
        >
          <Tab value="kb" icon={<BrainIcon sx={{ fontSize: 18 }} />} iconPosition="start" label="Knowledge Base" />
          <Tab value="brain" icon={<HubIcon sx={{ fontSize: 18 }} />} iconPosition="start" label="Brain Map" />
        </Tabs>
      )}

      {mainTab === "brain" ? (
        <BrainMapPage />
      ) : (
      <>
      {/* ── Hero header — the "brain centre" ── */}
      <Paper sx={{
        ...kbCard(t), p: { xs: 1.75, sm: 2.5 }, mb: 2.5, color: "#fff", border: "none",
        background: t.heroGradient, boxShadow: t.heroGlow,
      }}>
        <Stack direction="row" alignItems="center" spacing={1.5} flexWrap="wrap" useFlexGap>
          <Box sx={{
            width: 46, height: 46, borderRadius: 2.5, display: "grid", placeItems: "center",
            background: dark ? "rgba(129,140,248,0.20)" : "rgba(255,255,255,0.18)",
            animation: dark ? "kb-pulse 2.6s ease-in-out infinite" : "none",
          }}>
            <BrainIcon />
          </Box>
          <Box sx={{ flex: 1, minWidth: 200 }}>
            <Typography sx={{ fontSize: 19, fontWeight: 800, lineHeight: 1.1 }}>AI Knowledge Base</Typography>
            <Typography sx={{ fontSize: 12.5, opacity: 0.9 }}>
              Everything your sales agent knows and has learned · {totalEntries.toLocaleString()} entries
              {stats?.embedder ? ` · ${stats.embedder}` : ""}
            </Typography>
          </Box>
          <Button onClick={handleReseed} disabled={reseeding || unavailable}
            startIcon={reseeding ? <CircularProgress size={15} sx={{ color: "#fff" }} /> : <RefreshIcon />}
            sx={{
              color: "#fff", borderColor: "rgba(255,255,255,0.5)", textTransform: "none", fontWeight: 700,
              "&:hover": { borderColor: "#fff", background: "rgba(255,255,255,0.12)" },
              // Full-width tap target on phones instead of an awkward wrap.
              width: { xs: "100%", sm: "auto" },
            }}
            variant="outlined">
            {reseeding ? "Reseeding…" : "Reseed products + FAQ"}
          </Button>
        </Stack>
        {/* stat tiles — 2-up grid on phones, one row on desktop */}
        <Stack direction="row" spacing={1.5} mt={2} flexWrap="wrap" useFlexGap>
          {COLLECTIONS.map((c) => (
            <Box key={c.id} onClick={() => setCollection(c.id)} sx={{
              cursor: "pointer", borderRadius: 2.5, p: 1.5,
              flex: { xs: "1 1 42%", sm: "1 1 160px" }, minWidth: 0,
              background: "rgba(255,255,255,0.14)", border: "1px solid rgba(255,255,255,0.18)",
              transition: "background .15s", "&:hover": { background: "rgba(255,255,255,0.24)" },
              outline: collection === c.id ? "2px solid #fff" : "none",
            }}>
              <Stack direction="row" alignItems="center" spacing={1}>
                <Box sx={{ "& svg": { fontSize: 20 } }}>{c.icon}</Box>
                <Box>
                  <Typography sx={{ fontSize: 22, fontWeight: 800, lineHeight: 1 }}>{(counts[c.id] ?? 0).toLocaleString()}</Typography>
                  <Typography sx={{ fontSize: 11.5, opacity: 0.9 }}>{c.label}</Typography>
                </Box>
              </Stack>
            </Box>
          ))}
        </Stack>
      </Paper>

      {banner && <Box mb={1.5}><Banner msg={banner} /></Box>}
      {unavailable && (
        <Box mb={2}><Banner msg={{ type: "error", text: "Knowledge base is unavailable on the server — the brain tables could not be reached in MySQL. The bot is using keyword fallback." }} /></Box>
      )}

      {!unavailable && (
        <TeachPanel onTaught={() => { loadStats(); setCollection("admin_knowledge"); loadItems("admin_knowledge", ""); }} />
      )}

      {!unavailable && <DocsAndTrainingPanel onChanged={() => { loadStats(); loadItems(collection, query); }} />}

      {/* ── Collection pills ── */}
      <Stack direction="row" spacing={1} mb={2} flexWrap="wrap" useFlexGap>
        {COLLECTIONS.map((c) => {
          const on = collection === c.id;
          return (
            <Box key={c.id} onClick={() => setCollection(c.id)} sx={{
              cursor: "pointer", display: "flex", alignItems: "center", gap: 1, px: 1.5, py: 0.9, borderRadius: 99,
              border: `1.5px solid ${on ? c.color : t.pillBorder}`, background: on ? c.bg : t.pillBg,
              color: on ? c.color : t.pillText, fontWeight: 700, fontSize: 13, transition: "all .15s",
              "& svg": { fontSize: 18 },
            }}>
              {c.icon}{c.label}
              <Chip size="small" label={counts[c.id] ?? 0} sx={{ height: 18, fontSize: 11, bgcolor: on ? "#fff" : t.pillChipBg, color: on ? c.color : t.pillText }} />
            </Box>
          );
        })}
      </Stack>

      {active && <Typography sx={{ fontSize: 12.5, color: t.text4, mb: 1 }}>{active.hint}</Typography>}

      {/* ── Search — buttons drop below the field on phones ── */}
      <Stack direction={{ xs: "column", sm: "row" }} spacing={1} mb={2}>
        <TextField size="small" fullWidth placeholder={`Search ${active?.label} (Hinglish ok)…`}
          value={query} onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && loadItems(collection, query)} disabled={unavailable}
          InputProps={{ startAdornment: <InputAdornment position="start"><SearchIcon sx={{ fontSize: 18, color: t.text4 }} /></InputAdornment>,
            sx: { borderRadius: 2.5 } }} />
        <Stack direction="row" spacing={1} sx={{ flexShrink: 0 }}>
          <Button variant="contained" onClick={() => loadItems(collection, query)} disabled={unavailable}
            sx={{ borderRadius: 2.5, px: 3, flex: { xs: 1, sm: "0 0 auto" } }}>Search</Button>
          {query && <Button onClick={() => { setQuery(""); loadItems(collection, ""); }}>Clear</Button>}
        </Stack>
      </Stack>

      {/* ── List ── */}
      {loading ? (
        <Box sx={{ textAlign: "center", py: 5 }}><CircularProgress size={26} /></Box>
      ) : items.length === 0 ? (
        <Paper sx={{ ...kbCard(t), py: 5, textAlign: "center" }}>
          <Typography sx={{ color: t.text4, fontSize: 14 }}>
            {unavailable ? "—"
              : collection === "knowledge_gaps"
                ? "No open gaps — the bot could answer everything customers asked 🎉"
                : "No entries yet."}
          </Typography>
        </Paper>
      ) : (
        <Stack spacing={1.25}>
          {items.map((entry) => (
            collection === "knowledge_gaps"
              ? <GapCard key={entry.id} entry={entry} onResolve={handleResolveGap} onDismiss={handleDismissGap} />
              : <EntryCard key={entry.id} collection={collection} entry={entry} onDelete={handleDelete} onSave={handleSave} />
          ))}
        </Stack>
      )}
      </>
      )}
    </Box>
    </ThemeProvider>
  );
}
