// src/marketing/IndiaMartTab.jsx
// Every IndiaMART enquiry, as a worklist rather than a report.
//
// Two things drive the design. First, a lead is perishable — an enquiry answered
// in ten minutes and one answered tomorrow are different businesses — so the age
// of each lead is the most prominent thing on its row after the buyer's name, and
// untouched leads are the ones that stand out.
//
// Second, there are exactly two things anybody does with a lead: ring the buyer,
// or send them a product. Both are one click from the row. Everything else the
// API gives us — the message, the address, IndiaMART's own category — is real but
// secondary, so it lives one click deeper rather than crowding the scan.
//
// Rows rather than a dense table: a lead carries a name, a company, a place, a
// product, a status and two timestamps, and a table wide enough for all of that
// is a table nobody can read on a laptop.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box, Paper, Typography, Stack, Button, Chip, Alert, Dialog, DialogTitle,
  DialogContent, DialogActions, TextField, MenuItem, IconButton, Tooltip,
  CircularProgress, Divider, InputAdornment, Select, FormControl, Snackbar,
  useMediaQuery, useTheme,
} from "@mui/material";
import {
  Refresh as RefreshIcon, Search as SearchIcon, Sync as SyncIcon,
  Call as CallIcon, WhatsApp as WhatsAppIcon, Storefront as IndiamartIcon,
  Business as CompanyIcon, LocationOn as PlaceIcon, Mail as MailIcon,
  Inventory2 as ProductIcon, OpenInNew as OpenIcon, Close as CloseIcon,
} from "@mui/icons-material";
import ProductPicker from "./ProductPicker";
import {
  getIndiamartStatus, listIndiamartLeads, updateIndiamartLead,
  logIndiamartCall, sendIndiamartWhatsapp, syncIndiamartNow,
  listIndiamartProducts, LEAD_STATUS_LABELS, leadStatusColor,
} from "./marketingApi";

const PAGE_SIZE = 25;

const FILTERS = [
  { id: "", label: "All" },
  { id: "new", label: "New" },
  { id: "contacted", label: "Contacted" },
  { id: "qualified", label: "Qualified" },
  { id: "won", label: "Won" },
  { id: "lost", label: "Lost" },
];

// Server datetimes are naive IST, and so is the reader — the same assumption the
// rest of the dashboard makes. Parsing them as local time is therefore correct.
function parseTime(value) {
  if (!value) return null;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

function formatTime(value) {
  const d = parseTime(value);
  if (!d) return "—";
  return d.toLocaleString("en-IN", {
    day: "numeric", month: "short", year: "numeric",
    hour: "numeric", minute: "2-digit", hour12: true,
  });
}

// How old a lead is, which is the number that decides whether to act on it now.
function formatAge(value) {
  const d = parseTime(value);
  if (!d) return "";
  const minutes = Math.round((Date.now() - d.getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 31) return `${days}d ago`;
  return formatTime(value);
}

// Anything under an hour old is worth a colour of its own — that is the window in
// which answering an IndiaMART enquiry actually wins the order.
function isHot(lead) {
  const d = parseTime(lead.query_time);
  return !!d && Date.now() - d.getTime() < 60 * 60 * 1000 && lead.status === "new";
}

const WA_LABELS = {
  sent: { label: "WhatsApp sent", color: "success" },
  sending: { label: "sending…", color: "info" },
  failed: { label: "WhatsApp failed", color: "error" },
  not_on_whatsapp: { label: "not on WhatsApp", color: "warning" },
};

export default function IndiaMartTab({ t }) {
  // Both dialogs go full-screen on a phone. A product grid and a twenty-row
  // enquiry are the two things that suffer most inside MUI's default 32px-margin
  // box — the picker ends up two thumbnails wide with nowhere to scroll, and the
  // detail list wraps every value onto three lines.
  const muiTheme = useTheme();
  const fullScreen = useMediaQuery(muiTheme.breakpoints.down("sm"));

  const [meta, setMeta] = useState(null);
  const [data, setData] = useState({ leads: [], total: 0, counts: {} });
  const [filter, setFilter] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);

  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [busyId, setBusyId] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [detail, setDetail] = useState(null);   // lead shown in the drawer dialog
  const [notes, setNotes] = useState("");
  const [waLead, setWaLead] = useState(null);   // lead the WhatsApp dialog is for
  const [waProducts, setWaProducts] = useState([]);
  const [waBusy, setWaBusy] = useState(false);

  const debounce = useRef(null);

  const load = useCallback(async (opts = {}) => {
    const { silent = false } = opts;
    if (!silent) setLoading(true);
    try {
      const rows = await listIndiamartLeads({
        status: filter || undefined,
        query: query || undefined,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      });
      setData(rows);
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load IndiaMART leads.");
    } finally {
      setLoading(false);
    }
  }, [filter, query, page]);

  useEffect(() => {
    getIndiamartStatus().then(setMeta).catch(() => setMeta(null));
  }, []);

  // Debounced, so typing in the search box is one request rather than one per
  // keystroke against a LIKE across seven columns.
  useEffect(() => {
    clearTimeout(debounce.current);
    debounce.current = setTimeout(() => load(), 250);
    return () => clearTimeout(debounce.current);
  }, [load]);

  // Leads arrive on their own — pushed by IndiaMART, or pulled by the backstop
  // poller — so a tab left open would otherwise go quietly stale on the one
  // screen where "quietly stale" means a missed customer.
  useEffect(() => {
    const id = setInterval(() => load({ silent: true }), 60000);
    return () => clearInterval(id);
  }, [load]);

  const counts = data.counts || {};
  const totalAll = useMemo(
    () => Object.values(counts).reduce((sum, n) => sum + n, 0),
    [counts],
  );

  const runSync = async () => {
    setSyncing(true);
    setError("");
    try {
      const res = await syncIndiamartNow();
      setNotice(res.message);
      await load({ silent: true });
      setMeta(await getIndiamartStatus());
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not reach IndiaMART.");
    } finally {
      setSyncing(false);
    }
  };

  // The browser cannot place a call, so the tel: link hands off to whatever the
  // admin's machine uses for calls. Logging it here is what keeps this table a
  // worklist: it is the only record that somebody actually tried.
  const startCall = async (lead) => {
    if (!lead.dial_number) {
      setError("IndiaMART did not give a phone number for this enquiry.");
      return;
    }
    window.location.href = `tel:${lead.dial_number}`;
    setBusyId(lead.id);
    try {
      const updated = await logIndiamartCall(lead.id);
      applyLead(updated);
    } catch {
      // The call is already dialling; failing to log it is not worth an alert.
    } finally {
      setBusyId(null);
    }
  };

  const applyLead = (updated) => {
    if (!updated) return;
    setData((d) => ({
      ...d,
      leads: d.leads.map((l) => (l.id === updated.id ? updated : l)),
    }));
    setDetail((d) => (d && d.id === updated.id ? updated : d));
  };

  const setStatus = async (lead, status) => {
    setBusyId(lead.id);
    try {
      applyLead(await updateIndiamartLead(lead.id, { status }));
      // Counts came from the query this changed, so they are now wrong.
      load({ silent: true });
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not update the lead.");
    } finally {
      setBusyId(null);
    }
  };

  const saveNotes = async () => {
    if (!detail) return;
    setBusyId(detail.id);
    try {
      applyLead(await updateIndiamartLead(detail.id, { notes }));
      setNotice("Note saved.");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not save the note.");
    } finally {
      setBusyId(null);
    }
  };

  const openWhatsapp = (lead) => {
    setWaLead(lead);
    // Pre-select nothing: IndiaMART's own product name is a buyer's phrasing, not
    // a catalogue item, so guessing which product they meant would be exactly the
    // kind of quiet wrong answer that gets sent to a customer.
    setWaProducts([]);
  };

  const sendWhatsapp = async () => {
    if (!waLead || !waProducts.length) return;
    setWaBusy(true);
    try {
      const res = await sendIndiamartWhatsapp(waLead.id, waProducts[0]);
      applyLead(res.lead);
      setNotice(res.message);
      setWaLead(null);
      load({ silent: true });
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not send the WhatsApp template.");
    } finally {
      setWaBusy(false);
    }
  };

  const openDetail = (lead) => {
    setDetail(lead);
    setNotes(lead.notes || "");
  };

  const pages = Math.max(1, Math.ceil((data.total || 0) / PAGE_SIZE));

  return (
    <Stack spacing={2.5}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}
      <Snackbar
        open={!!notice} autoHideDuration={5000} onClose={() => setNotice("")}
        message={notice} anchorOrigin={{ vertical: "bottom", horizontal: "center" }}
      />

      {meta && !meta.configured && (
        <Alert severity="warning">
          <strong>IndiaMART is not connected yet.</strong> Add your CRM key on the{" "}
          <strong>Connections</strong> tab — Lead Manager → Import/Export Leads →
          API — and enquiries start arriving here.
        </Alert>
      )}

      {/* ── Header: what is here, and how fresh it is ── */}
      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction={{ xs: "column", md: "row" }} spacing={1.5}
               alignItems={{ md: "center" }}>
          <Stack direction="row" spacing={1.25} alignItems="center" sx={{ flex: 1 }}>
            <IndiamartIcon sx={{ color: "#2E3192" }} />
            <Box>
              <Typography variant="h6" sx={{ fontWeight: 700, lineHeight: 1.2 }}>
                IndiaMART leads
              </Typography>
              <Typography variant="caption" sx={{ color: t.sub }}>
                {totalAll
                  ? `${totalAll} ${totalAll === 1 ? "enquiry" : "enquiries"} imported`
                  : "No enquiries imported yet"}
                {meta?.sync?.last_success_at
                  ? ` · last sync ${formatAge(meta.sync.last_success_at)}`
                  : ""}
              </Typography>
            </Box>
          </Stack>
          <Stack direction="row" spacing={1}>
            <Button size="small" startIcon={<RefreshIcon />}
                    onClick={() => load()} disabled={loading}>
              Refresh
            </Button>
            <Tooltip title={
              meta?.min_interval_seconds
                ? `IndiaMART allows one call every ${Math.round(meta.min_interval_seconds / 60)} minutes — this shares that limit with the background sync.`
                : "Fetch from IndiaMART now"
            }>
              <span>
                <Button size="small" variant="outlined" startIcon={<SyncIcon />}
                        onClick={runSync} disabled={syncing || !meta?.configured}>
                  {syncing ? "Syncing…" : "Sync now"}
                </Button>
              </span>
            </Tooltip>
          </Stack>
        </Stack>

        {meta?.sync?.last_error && (
          <Alert severity="warning" sx={{ mt: 2 }}>
            Last sync failed: {meta.sync.last_error}
          </Alert>
        )}

        {/* Filters carry their counts, so "how many are still untouched" is
            answerable without changing what is on screen. */}
        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap
               alignItems="center" sx={{ mt: 2 }}>
          {FILTERS.map((f) => {
            const n = f.id ? counts[f.id] || 0 : totalAll;
            return (
              <Chip
                key={f.id || "all"}
                label={n ? `${f.label} · ${n}` : f.label}
                size="small"
                color={filter === f.id ? leadStatusColor(f.id || "contacted") : "default"}
                variant={filter === f.id ? "filled" : "outlined"}
                onClick={() => { setFilter(f.id); setPage(0); }}
                sx={{ fontWeight: filter === f.id ? 700 : 500 }}
              />
            );
          })}
          {/* Pushes search to the right on a wide screen. Removed on a phone,
              where a flex:1 spacer would eat a whole line above a search box
              that is already full width. */}
          <Box sx={{ flex: 1, display: { xs: "none", sm: "block" } }} />
          <TextField
            size="small" placeholder="Name, phone, company, city, product…"
            value={query}
            onChange={(e) => { setQuery(e.target.value); setPage(0); }}
            sx={{ minWidth: { xs: "100%", sm: 300 } }}
            InputProps={{
              startAdornment: (
                <InputAdornment position="start">
                  <SearchIcon fontSize="small" />
                </InputAdornment>
              ),
            }}
          />
        </Stack>
      </Paper>

      {/* ── The worklist ── */}
      {loading ? (
        <Stack alignItems="center" py={6}><CircularProgress /></Stack>
      ) : data.leads.length === 0 ? (
        <Paper variant="outlined"
               sx={{ p: 5, borderColor: t.border, bgcolor: t.card, textAlign: "center" }}>
          <IndiamartIcon sx={{ fontSize: 44, color: t.sub, mb: 1 }} />
          <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
            {query || filter ? "Nothing matches that" : "No enquiries yet"}
          </Typography>
          <Typography variant="body2" sx={{ color: t.sub, mt: 0.5 }}>
            {query || filter
              ? "Try a different filter or search."
              : meta?.configured
                ? "New IndiaMART enquiries will appear here within a few minutes of arriving."
                : "Connect IndiaMART on the Connections tab to start importing enquiries."}
          </Typography>
        </Paper>
      ) : (
        <Stack spacing={1.5}>
          {data.leads.map((lead) => {
            const wa = WA_LABELS[lead.whatsapp_status];
            const hot = isHot(lead);
            return (
              <Paper
                key={lead.id}
                variant="outlined"
                sx={{
                  p: 2, borderColor: hot ? "warning.main" : t.border,
                  bgcolor: t.card,
                  // A left accent rather than a filled row: it marks status at a
                  // glance without making five statuses fight the text for
                  // contrast in both themes.
                  borderLeft: 4, borderLeftColor: hot
                    ? "warning.main"
                    : lead.status === "won" ? "success.main"
                    : lead.status === "lost" ? "divider"
                    : lead.status === "new" ? "warning.light"
                    : "primary.main",
                }}
              >
                <Stack direction={{ xs: "column", lg: "row" }} spacing={2}
                       alignItems={{ lg: "center" }}>
                  {/* Who, and how long ago */}
                  <Box sx={{ flex: 1, minWidth: 0 }}>
                    <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap"
                           useFlexGap>
                      <Typography sx={{ fontWeight: 700, cursor: "pointer" }}
                                  onClick={() => openDetail(lead)}>
                        {lead.sender_name || "Unnamed buyer"}
                      </Typography>
                      <Chip size="small" variant="outlined"
                            label={lead.query_type_label} />
                      <Chip size="small" color={leadStatusColor(lead.status)}
                            label={LEAD_STATUS_LABELS[lead.status] || lead.status} />
                      {wa && <Chip size="small" color={wa.color} variant="outlined"
                                   icon={<WhatsAppIcon />} label={wa.label} />}
                      {hot && <Chip size="small" color="warning" label="new today" />}
                    </Stack>

                    <Stack direction="row" spacing={1.5} flexWrap="wrap" useFlexGap
                           sx={{ mt: 0.75, color: t.sub }}>
                      <Tooltip title={formatTime(lead.query_time)}>
                        <Typography variant="caption" sx={{ fontWeight: 600 }}>
                          {formatAge(lead.query_time)}
                        </Typography>
                      </Tooltip>
                      {lead.sender_company && (
                        <Typography variant="caption"
                                    sx={{ display: "flex", alignItems: "center", gap: 0.5 }}>
                          <CompanyIcon sx={{ fontSize: 14 }} />
                          {lead.sender_company}
                        </Typography>
                      )}
                      {(lead.sender_city || lead.sender_state) && (
                        <Typography variant="caption"
                                    sx={{ display: "flex", alignItems: "center", gap: 0.5 }}>
                          <PlaceIcon sx={{ fontSize: 14 }} />
                          {[lead.sender_city, lead.sender_state].filter(Boolean).join(", ")}
                        </Typography>
                      )}
                      {lead.dial_number && (
                        <Typography variant="caption" sx={{ fontWeight: 600 }}>
                          {lead.dial_number}
                        </Typography>
                      )}
                      {lead.sender_email && (
                        <Typography variant="caption"
                                    sx={{ display: "flex", alignItems: "center", gap: 0.5 }}>
                          <MailIcon sx={{ fontSize: 14 }} />
                          {lead.sender_email}
                        </Typography>
                      )}
                    </Stack>

                    {(lead.product_name || lead.subject) && (
                      <Typography variant="body2"
                                  sx={{ mt: 0.75, display: "flex", alignItems: "center",
                                        gap: 0.5, overflowWrap: "anywhere" }}>
                        <ProductIcon sx={{ fontSize: 16, color: t.sub }} />
                        {lead.product_name || lead.subject}
                      </Typography>
                    )}

                    {lead.query_message && (
                      <Typography variant="caption"
                                  sx={{ color: t.sub, display: "-webkit-box",
                                        WebkitLineClamp: 2, WebkitBoxOrient: "vertical",
                                        overflow: "hidden", mt: 0.5 }}>
                        {lead.query_message}
                      </Typography>
                    )}
                  </Box>

                  {/* The two things anybody does with a lead. Wrapping rather
                      than a separate mobile layout: at 375px the four controls
                      total ~390px, so they break cleanly onto two rows — Call
                      and WhatsApp together, status and detail beneath. */}
                  <Stack direction="row" spacing={1} alignItems="center"
                         flexWrap="wrap" useFlexGap
                         sx={{ flexShrink: 0, width: { xs: "100%", lg: "auto" } }}>
                    <Tooltip title={
                      lead.dial_number
                        ? `Call ${lead.dial_number}`
                        : "IndiaMART gave no phone number for this enquiry"
                    }>
                      <span>
                        <Button size="small" variant="outlined" startIcon={<CallIcon />}
                                disabled={!lead.dial_number || busyId === lead.id}
                                onClick={() => startCall(lead)}>
                          Call
                        </Button>
                      </span>
                    </Tooltip>
                    <Tooltip title={
                      lead.whatsapp_number
                        ? "Pick a product and send the approved WhatsApp template"
                        : "No usable number for WhatsApp"
                    }>
                      <span>
                        <Button size="small" variant="contained" startIcon={<WhatsAppIcon />}
                                disabled={!lead.whatsapp_number || busyId === lead.id}
                                onClick={() => openWhatsapp(lead)}
                                sx={{ bgcolor: "#25D366", textTransform: "none",
                                      fontWeight: 600, "&:hover": { bgcolor: "#1FB855" } }}>
                          WhatsApp
                        </Button>
                      </span>
                    </Tooltip>

                    <FormControl size="small" sx={{ minWidth: 122 }}>
                      <Select
                        value={lead.status}
                        disabled={busyId === lead.id}
                        onChange={(e) => setStatus(lead, e.target.value)}
                      >
                        {Object.entries(LEAD_STATUS_LABELS).map(([id, label]) => (
                          <MenuItem key={id} value={id}>{label}</MenuItem>
                        ))}
                      </Select>
                    </FormControl>

                    <Tooltip title="Full enquiry">
                      <IconButton size="small" onClick={() => openDetail(lead)}>
                        <OpenIcon fontSize="small" />
                      </IconButton>
                    </Tooltip>
                  </Stack>
                </Stack>
              </Paper>
            );
          })}

          {pages > 1 && (
            <Stack direction="row" spacing={1} alignItems="center" justifyContent="center"
                   sx={{ pt: 1 }}>
              <Button size="small" disabled={page === 0}
                      onClick={() => setPage((p) => Math.max(0, p - 1))}>
                Previous
              </Button>
              <Typography variant="caption" sx={{ color: t.sub }}>
                Page {page + 1} of {pages}
              </Typography>
              <Button size="small" disabled={page + 1 >= pages}
                      onClick={() => setPage((p) => p + 1)}>
                Next
              </Button>
            </Stack>
          )}
        </Stack>
      )}

      {/* ── Send a product on WhatsApp ── */}
      <Dialog open={!!waLead} onClose={() => !waBusy && setWaLead(null)}
              fullWidth maxWidth="sm" fullScreen={fullScreen}>
        <DialogTitle>
          <Stack direction="row" spacing={1.25} alignItems="center">
            <WhatsAppIcon sx={{ color: "#25D366" }} />
            <Box sx={{ flex: 1, minWidth: 0 }}>
              <Typography sx={{ fontWeight: 700, lineHeight: 1.2 }}>
                Send a product to {waLead?.sender_name || "this buyer"}
              </Typography>
              <Typography variant="caption" sx={{ color: t.sub }}>
                {waLead?.dial_number}
              </Typography>
            </Box>
          </Stack>
        </DialogTitle>
        <DialogContent dividers>
          {waLead?.product_name && (
            <Alert severity="info" sx={{ mb: 2 }}>
              They enquired about <strong>{waLead.product_name}</strong>. That is
              the buyer's own wording, so pick the catalogue product it matches.
            </Alert>
          )}

          <ProductPicker
            t={t}
            selected={waProducts}
            onChange={setWaProducts}
            max={1}
            fetchProducts={listIndiamartProducts}
            // Full-screen on a phone, so the sheet scrolls rather than a 300px
            // window inside it.
            gridMaxHeight={{ xs: "none", sm: 300 }}
            title="Which product do you want to send?"
            hint="One product per message. They receive the approved shop_now template — the product's photo, its current store price, and buttons to view it or order it."
          />

          {waLead?.whatsapp_status === "sent" && (
            <Alert severity="warning" sx={{ mt: 2 }}>
              A template already went to this buyer
              {waLead.whatsapp_product_name ? ` (${waLead.whatsapp_product_name})` : ""}
              {waLead.whatsapp_sent_at ? ` ${formatAge(waLead.whatsapp_sent_at)}` : ""}.
              WhatsApp paces repeated marketing messages to the same person, so
              send another only if it is genuinely a different product.
            </Alert>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setWaLead(null)} disabled={waBusy}>Cancel</Button>
          <Button variant="contained" onClick={sendWhatsapp}
                  disabled={waBusy || !waProducts.length}
                  sx={{ bgcolor: "#25D366", "&:hover": { bgcolor: "#1FB855" } }}>
            {waBusy ? "Sending…" : "Send template"}
          </Button>
        </DialogActions>
      </Dialog>

      {/* ── The whole enquiry ── */}
      <Dialog open={!!detail} onClose={() => setDetail(null)} fullWidth maxWidth="sm"
              fullScreen={fullScreen}>
        <DialogTitle>
          <Stack direction="row" alignItems="center" spacing={1}>
            <Box sx={{ flex: 1, minWidth: 0 }}>
              <Typography sx={{ fontWeight: 700, lineHeight: 1.2 }}>
                {detail?.sender_name || "Unnamed buyer"}
              </Typography>
              <Typography variant="caption" sx={{ color: t.sub }}>
                {detail?.query_type_label} · {formatTime(detail?.query_time)}
              </Typography>
            </Box>
            <IconButton size="small" onClick={() => setDetail(null)}>
              <CloseIcon fontSize="small" />
            </IconButton>
          </Stack>
        </DialogTitle>
        <DialogContent dividers>
          <Stack spacing={1.25}>
            {[
              ["Company", detail?.sender_company],
              ["Phone", detail?.dial_number],
              ["Alternate phone", detail?.sender_mobile_alt || detail?.sender_phone],
              ["Email", detail?.sender_email],
              ["Alternate email", detail?.sender_email_alt],
              ["Address", detail?.sender_address],
              ["City", detail?.sender_city],
              ["State", detail?.sender_state],
              ["Pincode", detail?.sender_pincode],
              ["Country", detail?.sender_country_iso],
              ["Product enquired", detail?.product_name],
              ["Subject", detail?.subject],
              ["IndiaMART category", detail?.mcat_name],
              ["Call duration", detail?.call_duration],
              ["Received on", detail?.receiver_mobile],
              ["Enquiry ID", detail?.unique_query_id],
              ["Arrived via", detail?.source === "push" ? "Real-time push" : "Scheduled pull"],
              ["Imported", formatTime(detail?.created_at)],
              ["Last called", detail?.called_at
                ? `${formatTime(detail.called_at)} (${detail.call_count}×)` : null],
              ["WhatsApp", detail?.whatsapp_status === "sent"
                ? `${detail.whatsapp_product_name || "sent"} · ${formatTime(detail.whatsapp_sent_at)}`
                : detail?.whatsapp_error || null],
            ]
              .filter(([, value]) => value)
              .map(([label, value]) => (
                // Label above value on a phone. Side by side, a 150px label
                // leaves ~130px for an address or an email, which then wraps to
                // four lines and turns the panel into a column of fragments.
                <Stack key={label} direction={{ xs: "column", sm: "row" }}
                       spacing={{ xs: 0, sm: 2 }} alignItems="flex-start">
                  <Typography variant="caption"
                              sx={{ color: t.sub, flexShrink: 0,
                                    width: { xs: "auto", sm: 150 } }}>
                    {label}
                  </Typography>
                  <Typography variant="body2"
                              sx={{ overflowWrap: "anywhere", minWidth: 0 }}>
                    {value}
                  </Typography>
                </Stack>
              ))}

            {detail?.query_message && (
              <>
                <Divider sx={{ my: 1 }} />
                <Typography variant="caption" sx={{ color: t.sub }}>
                  What they wrote
                </Typography>
                <Paper variant="outlined"
                       sx={{ p: 1.5, bgcolor: t.slot, borderColor: t.border }}>
                  <Typography variant="body2" sx={{ whiteSpace: "pre-wrap" }}>
                    {detail.query_message}
                  </Typography>
                </Paper>
              </>
            )}

            <Divider sx={{ my: 1 }} />
            <TextField
              label="Internal note" fullWidth multiline minRows={2}
              value={notes} onChange={(e) => setNotes(e.target.value)}
              helperText="Only visible here. Survives re-imports of the same enquiry."
            />
          </Stack>
        </DialogContent>
        {/* Four buttons total ~420px, so they must be allowed to wrap — the
            default DialogActions row would squash them on any phone. */}
        <DialogActions sx={{ flexWrap: "wrap", rowGap: 1 }}>
          <Button startIcon={<CallIcon />} disabled={!detail?.dial_number}
                  onClick={() => startCall(detail)}>
            Call
          </Button>
          <Button startIcon={<WhatsAppIcon />} disabled={!detail?.whatsapp_number}
                  onClick={() => { openWhatsapp(detail); setDetail(null); }}>
            WhatsApp
          </Button>
          <Box sx={{ flex: 1, display: { xs: "none", sm: "block" } }} />
          {/* Dropped on a phone: the ✕ in the header already closes this, and
              four buttons wrap to two rows and orphan Save note. */}
          <Button onClick={() => setDetail(null)}
                  sx={{ display: { xs: "none", sm: "inline-flex" } }}>
            Close
          </Button>
          <Button variant="contained" onClick={saveNotes}
                  disabled={busyId === detail?.id || notes === (detail?.notes || "")}>
            Save note
          </Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
