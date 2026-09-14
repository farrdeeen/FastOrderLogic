// src/marketing/whatsapp/WhatsAppTemplatesTab.jsx
//
// Marketing → WhatsApp Templates. Three things, in the order they happen:
//
//   Templates — what exists on the WhatsApp Business Account, with Meta's
//               status (approved / pending / rejected + why). Fetched live
//               from Meta each time, so there is nothing to keep in sync.
//   Create    — a gallery of template types with samples (templateSamples.js),
//               a form beside a live preview, submit → Meta reviews it.
//   Send      — an approved template, its values, and the audience: the rows
//               of a SELECT the admin types, previewed before anything goes
//               out, sent now or at a chosen time. Every recipient lands in
//               the chat as a normal conversation (📨 Outreach until they reply).
//
// The WABA id comes from Marketing → Connections → "WhatsApp Marketing".

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Alert, Box, Button, Chip, CircularProgress, Divider, FormControlLabel, IconButton,
  LinearProgress, MenuItem, Paper, Stack, Switch, Tab, Tabs, TextField, Tooltip,
  Typography,
} from "@mui/material";
import {
  Add as AddIcon, Cancel as CancelIcon, Delete as DeleteIcon, PlayArrow as RunIcon,
  Refresh as RefreshIcon, Schedule as ScheduleIcon, Send as SendIcon,
} from "@mui/icons-material";
import {
  cancelWaSend, createWaTemplate, listWaSends, listWaTemplates, previewWaAudience,
  sendWaTemplate,
} from "../marketingApi";
import { fetchChatPosts } from "../../chat/chatApi";
import { CATEGORY_HELP, CATEGORY_LABELS, OTP_BODY, TEMPLATE_SAMPLES } from "./templateSamples";
import TemplatePreview from "./TemplatePreview";
import TemplateValuesForm from "./TemplateValuesForm";
import { valuesComplete } from "./templateShape";

const STATUS_COLOR = { APPROVED: "success", PENDING: "warning", REJECTED: "error", PAUSED: "default", DISABLED: "default" };
const JOB_COLOR = { scheduled: "info", running: "warning", done: "success", failed: "error", cancelled: "default" };

const SQL_EXAMPLE = `-- Any SELECT. The first column named like "mobile" or "phone" is the number.
-- Other columns can be used in the values as {column}, e.g. Hi {name}.
SELECT name, mobile
FROM offline_customer
WHERE category = 1
ORDER BY customer_id DESC
LIMIT 50`;

const errText = (err, fallback) => err?.response?.data?.detail || err?.message || fallback;

export default function WhatsAppTemplatesTab({ t }) {
  const dark = t?.card !== "#ffffff";
  const [section, setSection] = useState("templates");
  const [templates, setTemplates] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setTemplates(await listWaTemplates(true));
      setError("");
    } catch (err) {
      setTemplates([]);
      setError(errText(err, "Could not load templates."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const approved = useMemo(
    () => (templates || []).filter((x) => String(x.status).toUpperCase() === "APPROVED"),
    [templates],
  );

  return (
    <Stack spacing={2}>
      <Tabs value={section} onChange={(_, v) => setSection(v)} sx={{ minHeight: 36 }}>
        <Tab value="templates" label={`Templates${templates ? ` (${templates.length})` : ""}`} sx={{ minHeight: 36 }} />
        <Tab value="create" label="Create" sx={{ minHeight: 36 }} />
        <Tab value="send" label="Send" sx={{ minHeight: 36 }} />
      </Tabs>
      {error && <Alert severity="warning" onClose={() => setError("")}>{error}</Alert>}
      {section === "templates" && <TemplatesList t={t} dark={dark} templates={templates} loading={loading} onRefresh={load} />}
      {section === "create" && <CreateTemplate t={t} dark={dark} onCreated={() => { load(); setSection("templates"); }} />}
      {section === "send" && <SendTemplate t={t} dark={dark} approved={approved} />}
    </Stack>
  );
}

// ── Templates ─────────────────────────────────────────────────────────────────

function TemplatesList({ t, dark, templates, loading, onRefresh }) {
  const [selected, setSelected] = useState(null);
  const rows = templates || [];
  return (
    <Stack direction={{ xs: "column", md: "row" }} spacing={2} alignItems="flex-start">
      <Paper variant="outlined" sx={{ p: 2, borderColor: t.border, bgcolor: t.card, flex: 1, width: "100%" }}>
        <Stack direction="row" alignItems="center" mb={1}>
          <Typography fontWeight={700} sx={{ flex: 1 }}>On the WhatsApp Business Account</Typography>
          <IconButton size="small" onClick={onRefresh} disabled={loading}><RefreshIcon fontSize="small" /></IconButton>
        </Stack>
        {loading && !templates && <LinearProgress />}
        {templates && !rows.length && <Typography variant="body2" color="text.secondary">No templates yet — create one.</Typography>}
        <Stack divider={<Divider />} spacing={0}>
          {rows.map((x) => {
            const status = String(x.status || "").toUpperCase();
            return (
              <Box key={x.id || x.name + x.language} onClick={() => setSelected(x)}
                   sx={{ py: 1, px: 0.5, cursor: "pointer", borderRadius: 1, bgcolor: selected === x ? t.slot : "transparent" }}>
                <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                  <Typography fontWeight={600} sx={{ fontFamily: "monospace", fontSize: 13 }}>{x.name}</Typography>
                  <Chip size="small" label={status} color={STATUS_COLOR[status] || "default"} />
                  <Chip size="small" variant="outlined" label={CATEGORY_LABELS[String(x.category).toUpperCase()] || x.category} />
                  <Typography variant="caption" color="text.secondary">{x.language}</Typography>
                </Stack>
                {status === "REJECTED" && x.rejected_reason && (
                  <Typography variant="caption" color="error">Rejected: {x.rejected_reason}</Typography>
                )}
              </Box>
            );
          })}
        </Stack>
      </Paper>
      <Box sx={{ position: { md: "sticky" }, top: 16 }}>
        {selected ? <TemplatePreview template={selected} dark={dark} /> : (
          <Typography variant="body2" color="text.secondary" sx={{ p: 2 }}>Click a template to preview it.</Typography>
        )}
      </Box>
    </Stack>
  );
}

// ── Create ────────────────────────────────────────────────────────────────────

function CreateTemplate({ t, dark, onCreated }) {
  const [sample, setSample] = useState(null);
  const [spec, setSpec] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState(null);

  const start = async (s) => {
    setSample(s);
    setError("");
    setDone(null);
    const next = JSON.parse(JSON.stringify(s.spec));
    setSpec(next);
    // A media header needs a sample for Meta's review. The newest published
    // post of the right kind is the natural one; it can be pasted over.
    if (s.sampleFrom) {
      const [platform, kind] = s.sampleFrom.split(":");
      try {
        const posts = await fetchChatPosts(platform);
        const first = posts.find((p) => p.media_kind === kind);
        if (first) setSpec((cur) => (cur && cur.name === next.name ? { ...cur, header: { ...cur.header, sample_url: first.media_url } } : cur));
      } catch { /* the field stays empty; the staffer pastes a URL */ }
    }
  };

  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      const res = await createWaTemplate(spec);
      setDone(res);
      setTimeout(onCreated, 1200);
    } catch (err) {
      setError(errText(err, "Meta refused the template."));
    } finally {
      setBusy(false);
    }
  };

  if (!spec) {
    return (
      <Stack spacing={2}>
        {["MARKETING", "UTILITY", "AUTHENTICATION"].map((cat) => (
          <Box key={cat}>
            <Typography fontWeight={700}>{CATEGORY_LABELS[cat]}</Typography>
            <Typography variant="body2" color="text.secondary" mb={1}>{CATEGORY_HELP[cat]}</Typography>
            <Box sx={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))", gap: 1.5 }}>
              {TEMPLATE_SAMPLES.filter((s) => s.category === cat).map((s) => (
                <Paper key={s.id} variant="outlined" onClick={() => start(s)}
                       sx={{ p: 1.5, cursor: "pointer", borderColor: t.border, bgcolor: t.card, "&:hover": { borderColor: "#25d366" } }}>
                  <Typography fontWeight={600}>{s.title}</Typography>
                  <Typography variant="body2" color="text.secondary" mb={1}>{s.blurb}</Typography>
                  <Box sx={{ transform: "scale(0.72)", transformOrigin: "top left", height: 200, overflow: "hidden", pointerEvents: "none" }}>
                    <TemplatePreview template={s.spec} dark={dark} width={260} samples={s.spec.body_samples} />
                  </Box>
                </Paper>
              ))}
            </Box>
          </Box>
        ))}
      </Stack>
    );
  }

  const isOtp = spec.category === "AUTHENTICATION";
  const set = (patch) => setSpec({ ...spec, ...patch });
  const setHeader = (patch) => set({ header: { ...(spec.header || {}), ...patch } });
  const bodyVars = new Set([...(spec.body || "").matchAll(/\{\{(\d+)\}\}/g)].map((m) => m[1])).size;
  const buttons = spec.buttons || [];
  const setButton = (i, patch) => set({ buttons: buttons.map((b, j) => (j === i ? { ...b, ...patch } : b)) });

  return (
    <Stack direction={{ xs: "column", md: "row" }} spacing={2} alignItems="flex-start">
      <Paper variant="outlined" sx={{ p: 2, borderColor: t.border, bgcolor: t.card, flex: 1, width: "100%" }}>
        <Stack direction="row" alignItems="center" mb={1.5}>
          <Typography fontWeight={700} sx={{ flex: 1 }}>{sample?.title}</Typography>
          <Button size="small" onClick={() => setSpec(null)}>Choose another type</Button>
        </Stack>
        <Stack spacing={1.5}>
          <Stack direction="row" spacing={1}>
            <TextField size="small" label="Name" value={spec.name} sx={{ flex: 1 }}
                       onChange={(e) => set({ name: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_") })}
                       helperText="Lowercase, digits and underscores. Cannot be changed after submission." />
            <TextField size="small" select label="Category" value={spec.category} sx={{ width: 160 }}
                       onChange={(e) => set({ category: e.target.value })}>
              {Object.entries(CATEGORY_LABELS).map(([k, v]) => <MenuItem key={k} value={k}>{v}</MenuItem>)}
            </TextField>
            <TextField size="small" label="Language" value={spec.language} sx={{ width: 100 }}
                       onChange={(e) => set({ language: e.target.value })} helperText="en, en_US, hi…" />
          </Stack>

          {isOtp ? (
            <>
              <TextField size="small" label="Message (written by Meta)" value={OTP_BODY} fullWidth disabled />
              <Stack direction="row" spacing={2} alignItems="center">
                <TextField size="small" type="number" label="Code expires in (minutes)" sx={{ width: 220 }}
                           value={spec.otp?.expiry_minutes ?? 10} inputProps={{ min: 1, max: 90 }}
                           onChange={(e) => set({ otp: { ...spec.otp, expiry_minutes: Number(e.target.value) } })} />
                <FormControlLabel label="Add “do not share this code” line"
                                  control={<Switch checked={spec.otp?.security_recommendation !== false}
                                                   onChange={(e) => set({ otp: { ...spec.otp, security_recommendation: e.target.checked } })} />} />
              </Stack>
              <TextField size="small" label="Button text" sx={{ width: 220 }} value={spec.otp?.button_text || "Copy code"}
                         onChange={(e) => set({ otp: { ...spec.otp, button_text: e.target.value } })} inputProps={{ maxLength: 25 }} />
            </>
          ) : (
            <>
              <Stack direction="row" spacing={1}>
                <TextField size="small" select label="Header" value={spec.header?.format || "none"} sx={{ width: 140 }}
                           onChange={(e) => setHeader({ format: e.target.value })}>
                  {["none", "text", "image", "video"].map((f) => <MenuItem key={f} value={f}>{f[0].toUpperCase() + f.slice(1)}</MenuItem>)}
                </TextField>
                {spec.header?.format === "text" && (
                  <TextField size="small" label="Header text" value={spec.header.text || ""} sx={{ flex: 1 }}
                             onChange={(e) => setHeader({ text: e.target.value })} inputProps={{ maxLength: 60 }} />
                )}
                {(spec.header?.format === "image" || spec.header?.format === "video") && (
                  <TextField size="small" label={`Sample ${spec.header.format} URL (for Meta's review)`} value={spec.header.sample_url || ""} sx={{ flex: 1 }}
                             onChange={(e) => setHeader({ sample_url: e.target.value })}
                             helperText="Pre-filled from your newest published post. Each send picks its own media." />
                )}
              </Stack>
              <TextField size="small" multiline minRows={3} label="Body" value={spec.body} fullWidth
                         onChange={(e) => set({ body: e.target.value })}
                         helperText="Use {{1}}, {{2}}… for values filled at send time. Max 1024 characters." />
              {bodyVars > 0 && (
                <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                  {Array.from({ length: bodyVars }, (_, i) => (
                    <TextField key={i} size="small" label={`Sample for {{${i + 1}}}`} sx={{ width: 180 }}
                               value={(spec.body_samples || [])[i] || ""}
                               onChange={(e) => {
                                 const body_samples = [...(spec.body_samples || [])];
                                 body_samples[i] = e.target.value;
                                 set({ body_samples });
                               }} />
                  ))}
                </Stack>
              )}
              <TextField size="small" label="Footer (optional)" value={spec.footer || ""} fullWidth
                         onChange={(e) => set({ footer: e.target.value })} inputProps={{ maxLength: 60 }} />
              <Box>
                <Stack direction="row" alignItems="center" mb={0.5}>
                  <Typography variant="subtitle2" sx={{ flex: 1 }}>Buttons</Typography>
                  <Button size="small" startIcon={<AddIcon />} disabled={buttons.length >= 3}
                          onClick={() => set({ buttons: [...buttons, { type: "url", text: "", url: "https://" }] })}>Add</Button>
                </Stack>
                <Stack spacing={1}>
                  {buttons.map((b, i) => (
                    <Stack key={i} direction="row" spacing={1} alignItems="center">
                      <TextField size="small" select value={b.type || "url"} sx={{ width: 130 }} onChange={(e) => setButton(i, { type: e.target.value })}>
                        <MenuItem value="url">Open link</MenuItem>
                        <MenuItem value="quick_reply">Quick reply</MenuItem>
                      </TextField>
                      <TextField size="small" label="Label" value={b.text || ""} sx={{ width: 160 }} inputProps={{ maxLength: 25 }}
                                 onChange={(e) => setButton(i, { text: e.target.value })} />
                      {b.type !== "quick_reply" && (
                        <TextField size="small" label="URL (may end in {{1}})" value={b.url || ""} sx={{ flex: 1 }}
                                   onChange={(e) => setButton(i, { url: e.target.value })} />
                      )}
                      <IconButton size="small" onClick={() => set({ buttons: buttons.filter((_, j) => j !== i) })}><DeleteIcon fontSize="small" /></IconButton>
                    </Stack>
                  ))}
                </Stack>
              </Box>
            </>
          )}

          {error && <Alert severity="error">{error}</Alert>}
          {done && <Alert severity="success">Submitted to Meta — status {done.status}. It appears in the list as soon as Meta reviews it (usually minutes, sometimes a day).</Alert>}
          <Stack direction="row" spacing={1}>
            <Button variant="contained" startIcon={busy ? <CircularProgress size={16} color="inherit" /> : <SendIcon />}
                    disabled={busy || !spec.name || (!isOtp && !spec.body.trim())} onClick={submit}>
              Submit for review
            </Button>
          </Stack>
        </Stack>
      </Paper>
      <Box sx={{ position: { md: "sticky" }, top: 16 }}>
        <Typography variant="caption" color="text.secondary">Preview</Typography>
        <TemplatePreview template={spec} dark={dark} samples={spec.body_samples} />
      </Box>
    </Stack>
  );
}

// ── Send ──────────────────────────────────────────────────────────────────────

function SendTemplate({ t, dark, approved }) {
  const [name, setName] = useState("");
  const [values, setValues] = useState({});
  const [sql, setSql] = useState(SQL_EXAMPLE);
  const [audience, setAudience] = useState(null);
  const [cap, setCap] = useState(null);
  const [running, setRunning] = useState(false);
  const [when, setWhen] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [jobs, setJobs] = useState([]);

  const template = approved.find((x) => x.name === name) || null;
  useEffect(() => { setValues({}); }, [name]);

  const refreshJobs = useCallback(() => listWaSends().then(setJobs).catch(() => {}), []);
  useEffect(() => {
    refreshJobs();
    const id = setInterval(refreshJobs, 2000);
    return () => clearInterval(id);
  }, [refreshJobs]);

  const runQuery = async () => {
    setRunning(true);
    setError("");
    setAudience(null);
    try {
      const res = await previewWaAudience(sql);
      setAudience(res);
      setCap(res.cap);
    } catch (err) {
      setError(err?.response?.status === 403 ? "Only a super admin can run audience queries." : errText(err, "Query failed."));
    } finally {
      setRunning(false);
    }
  };

  const send = async () => {
    const n = audience?.count || 0;
    const label = when ? `Schedule for ${new Date(when).toLocaleString()}` : "Send now";
    if (!window.confirm(`${label}: "${name}" to ${n} number${n === 1 ? "" : "s"}? A marketing template cannot be unsent.`)) return;
    setSending(true);
    setError("");
    try {
      const res = await sendWaTemplate({
        template_name: name, values, sql,
        scheduled_for: when ? new Date(when).toISOString() : null,
      });
      setNotice(res.started ? `Sending to ${res.total} numbers…` : `Scheduled for ${new Date(res.scheduled_for).toLocaleString()} (${res.total} numbers).`);
      setAudience(null);
      setWhen("");
      refreshJobs();
    } catch (err) {
      setError(errText(err, "Could not queue the send."));
    } finally {
      setSending(false);
    }
  };

  const ready = template && valuesComplete(template, values) && audience?.count > 0;
  const nowLocal = new Date(Date.now() + 5 * 60000).toISOString().slice(0, 16);

  return (
    <Stack spacing={2}>
      <Stack direction={{ xs: "column", md: "row" }} spacing={2} alignItems="flex-start">
        <Paper variant="outlined" sx={{ p: 2, borderColor: t.border, bgcolor: t.card, flex: 1, width: "100%" }}>
          <Stack spacing={2}>
            <TextField size="small" select label="Approved template" value={name} onChange={(e) => setName(e.target.value)} fullWidth
                       helperText={approved.length ? undefined : "No approved templates yet."}>
              {approved.map((x) => <MenuItem key={x.id || x.name} value={x.name}>{x.name} · {x.language}</MenuItem>)}
            </TextField>
            {template && <TemplateValuesForm template={template} values={values} onChange={setValues} t={t} rowHint />}

            <Divider />
            <Typography variant="subtitle2">Audience — a SELECT query</Typography>
            <TextField multiline minRows={6} value={sql} onChange={(e) => setSql(e.target.value)} fullWidth
                       inputProps={{ style: { fontFamily: "ui-monospace, Menlo, monospace", fontSize: 12.5 } }} />
            <Stack direction="row" spacing={1} alignItems="center">
              <Button variant="outlined" startIcon={running ? <CircularProgress size={14} /> : <RunIcon />} disabled={running || !sql.trim()} onClick={runQuery}>
                Run query
              </Button>
              {audience && (
                <Typography variant="body2">
                  <strong>{audience.count}</strong> number{audience.count === 1 ? "" : "s"} from {audience.total_rows} row{audience.total_rows === 1 ? "" : "s"}
                  {audience.invalid ? `, ${audience.invalid} skipped (not a 10-digit mobile)` : ""}
                  {audience.capped ? ` — capped at ${audience.cap}` : ""}
                  {audience.phone_column ? ` · column "${audience.phone_column}"` : ""}
                </Typography>
              )}
            </Stack>
            {audience?.sample_rows?.length > 0 && (
              <Box sx={{ overflowX: "auto", border: `1px solid ${t.border}`, borderRadius: 1 }}>
                <Box component="table" sx={{ borderCollapse: "collapse", fontSize: 12, width: "100%", "& td, & th": { p: "4px 8px", borderBottom: `1px solid ${t.border}`, textAlign: "left", whiteSpace: "nowrap" } }}>
                  <thead><tr>{audience.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                  <tbody>
                    {audience.sample_rows.map((r, i) => <tr key={i}>{audience.columns.map((c) => <td key={c}>{String(r[c] ?? "")}</td>)}</tr>)}
                  </tbody>
                </Box>
              </Box>
            )}

            <Divider />
            <Stack direction={{ xs: "column", sm: "row" }} spacing={1} alignItems={{ sm: "center" }}>
              <TextField size="small" type="datetime-local" label="Schedule (optional, IST)" value={when}
                         onChange={(e) => setWhen(e.target.value)} InputLabelProps={{ shrink: true }} inputProps={{ min: nowLocal }} sx={{ width: 240 }} />
              <Button variant="contained" startIcon={sending ? <CircularProgress size={16} color="inherit" /> : when ? <ScheduleIcon /> : <SendIcon />}
                      disabled={!ready || sending} onClick={send}>
                {when ? "Schedule" : "Send now"}{audience?.count ? ` · ${audience.count}` : ""}
              </Button>
            </Stack>
            <Typography variant="caption" color="text.secondary">
              Marketing templates to numbers that never messaged you count against the account's quality rating. Each batch is capped at {cap || "the configured limit of"} numbers.
            </Typography>
            {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}
            {notice && <Alert severity="success" onClose={() => setNotice("")}>{notice}</Alert>}
          </Stack>
        </Paper>
        <Box sx={{ position: { md: "sticky" }, top: 16 }}>
          {template && <TemplatePreview template={template} values={values} dark={dark} />}
        </Box>
      </Stack>

      <Paper variant="outlined" sx={{ p: 2, borderColor: t.border, bgcolor: t.card }}>
        <Typography fontWeight={700} mb={1}>Batches</Typography>
        {!jobs.length && <Typography variant="body2" color="text.secondary">Nothing sent yet.</Typography>}
        <Stack divider={<Divider />} spacing={1}>
          {jobs.map((j) => (
            <Box key={j.id}>
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                <Typography fontWeight={600} sx={{ fontFamily: "monospace", fontSize: 13 }}>{j.template_name}</Typography>
                <Chip size="small" label={j.status} color={JOB_COLOR[j.status] || "default"} />
                <Typography variant="body2">{j.sent}/{j.total} sent{j.failed ? `, ${j.failed} failed` : ""}</Typography>
                <Typography variant="caption" color="text.secondary">
                  {j.status === "scheduled" ? `at ${new Date(j.scheduled_for).toLocaleString()}` : new Date(j.updated_at).toLocaleString()}
                </Typography>
                {j.status === "scheduled" && (
                  <Tooltip title="Cancel this scheduled batch">
                    <IconButton size="small" onClick={() => cancelWaSend(j.id).then(refreshJobs).catch((err) => setError(errText(err, "Could not cancel.")))}>
                      <CancelIcon fontSize="small" />
                    </IconButton>
                  </Tooltip>
                )}
              </Stack>
              {j.status === "running" && <LinearProgress variant="determinate" value={j.total ? (100 * (j.sent + j.failed)) / j.total : 0} sx={{ mt: 0.5 }} />}
              {j.error && <Typography variant="caption" color="error">{j.error}</Typography>}
              {j.failures?.length > 0 && (
                <Typography variant="caption" color="text.secondary" display="block">
                  {j.failures.slice(0, 3).map((f) => `${f.phone}: ${f.error}`).join(" · ")}{j.failures.length > 3 ? " …" : ""}
                </Typography>
              )}
            </Box>
          ))}
        </Stack>
      </Paper>
    </Stack>
  );
}
