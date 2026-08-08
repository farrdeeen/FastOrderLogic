// src/marketing/ConnectionsTab.jsx
// One screen for everything the agents can reach: ad accounts, social handles,
// WhatsApp, and MCP tool servers.
//
// Two toggles that look similar mean different things, so they are kept visually
// apart: "Test" proves the credentials work; "Live" is the separate decision to
// let an agent actually act on the account. Authenticating an ad account should
// not, by itself, let anything start spending.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Box, Paper, Typography, Stack, Button, Chip, Alert, Dialog, DialogTitle,
  DialogContent, DialogActions, TextField, MenuItem, Switch, IconButton,
  CircularProgress, Tooltip, Divider,
} from "@mui/material";
import {
  Add as AddIcon, Delete as DeleteIcon, Bolt as TestIcon,
  Link as LinkIcon, LinkOff as UnlinkIcon, Refresh as RefreshIcon,
  Facebook as FacebookIcon, Google as GoogleIcon,
  Instagram as InstagramIcon, Storefront as IndiamartIcon,
  ContentCopy as CopyIcon,
} from "@mui/icons-material";
import {
  listConnections, getConnectionKinds, saveConnection, testConnection,
  setConnectionLive, deleteConnection, getFacebookOauthStatus,
  startFacebookOauthFor, consumeOauthResult,
  getGoogleOauthStatus, saveGoogleCredentials, startGoogleOauth,
  getIndiamartStatus,
} from "./marketingApi";

const STATUS_COLOR = { connected: "success", error: "error", disconnected: "default" };

// Facebook's own blue, so the button reads as "sign in with Facebook" rather
// than as one more form control.
const FB_BLUE = "#1877F2";
const G_BLUE = "#1A73E8";
// IndiaMART's brand blue, for the same reason as the others: the button should
// read as "connect IndiaMART", not as one more grey outline in a row of them.
const IM_BLUE = "#2E3192";
// Instagram has no single brand colour; its gradient is the recognisable mark.
const IG_GRADIENT =
  "linear-gradient(45deg,#F58529 0%,#DD2A7B 45%,#8134AF 75%,#515BD4 100%)";

export default function ConnectionsTab({ t }) {
  const [rows, setRows] = useState([]);
  const [kinds, setKinds] = useState([]);
  const [secretsConfigured, setSecretsConfigured] = useState(true);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [dialogKind, setDialogKind] = useState(null);
  const [form, setForm] = useState({});
  const [busy, setBusy] = useState(false);
  const [fbOauth, setFbOauth] = useState(null);
  const [googleOauth, setGoogleOauth] = useState(null);
  const [googleForm, setGoogleForm] = useState(null); // {client_id, client_secret}
  const [manualEntry, setManualEntry] = useState(false);
  // {crm_key, mobile} while the IndiaMART lightbox is open; null when it isn't.
  const [indiamartForm, setIndiamartForm] = useState(null);
  const [indiamart, setIndiamart] = useState(null);
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [conns, meta] = await Promise.all([listConnections(), getConnectionKinds()]);
      setRows(conns);
      setKinds(meta.kinds || []);
      setSecretsConfigured(meta.secrets_configured !== false);
      setError("");
      // Best-effort: the push URL is only worth showing once a key is stored,
      // and a failure here must not stop the rest of the screen rendering.
      getIndiamartStatus().then(setIndiamart).catch(() => setIndiamart(null));
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load connections.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    // Whether the server can run Facebook Login at all. Best-effort: if it isn't
    // configured we fall back to manual token entry rather than blocking.
    getFacebookOauthStatus().then(setFbOauth).catch(() => setFbOauth(null));
    getGoogleOauthStatus().then(setGoogleOauth).catch(() => setGoogleOauth(null));
  }, [load]);

  // We come back from facebook.com as a full-page redirect, so the result
  // arrives as a query string rather than a promise. Read it once, then strip it
  // so a refresh doesn't replay the banner.
  useEffect(() => {
    const result = consumeOauthResult();
    if (!result) return;
    if (result.status === "connected") {
      setNotice(
        `Connected — ${result.pages} account${result.pages === 1 ? "" : "s"} added. ` +
        "They start in draft mode; switch one to Live when you're ready for agents " +
        "to act on it.",
      );
      load();
    } else {
      const who = result.provider === "google" ? "Google" : "Facebook";
      setError(`${who} sign-in failed: ${result.reason || "unknown error"}`);
    }
  }, [load]);

  const connectFacebook = async (purpose = "pages") => {
    setBusy(true);
    try {
      const { authorize_url: url } = await startFacebookOauthFor(purpose);
      if (!url) throw new Error("No authorize URL returned");
      // Full-page navigation rather than a popup: popups get blocked, and the
      // backend redirects straight back here when it's done.
      window.location.assign(url);
    } catch (err) {
      setError(
        err?.response?.data?.detail ||
          "Could not start Facebook login. Check FACEBOOK_APP_ID / " +
          "FACEBOOK_APP_SECRET on the server.",
      );
      setBusy(false);
    }
  };

  const connectGoogle = async (purpose) => {
    setBusy(true);
    try {
      const { authorize_url: url } = await startGoogleOauth(purpose);
      if (!url) throw new Error("No authorize URL returned");
      window.location.assign(url);
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not start Google sign-in.");
      setBusy(false);
    }
  };

  const submitGoogleCredentials = async () => {
    setBusy(true);
    try {
      await saveGoogleCredentials(googleForm.client_id, googleForm.client_secret);
      setGoogleForm(null);
      setNotice("Google credentials saved — connecting is one click from now on.");
      setGoogleOauth(await getGoogleOauthStatus());
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not save the credentials.");
    } finally {
      setBusy(false);
    }
  };

  // Saved through the same /marketing/connections endpoint as everything else —
  // the key is Fernet-encrypted into mkt_connections, not written to a file. That
  // is deliberate and it is what makes this a one-time form: an env var would
  // need a redeploy to change, and would sit in plain text on the server.
  const submitIndiamart = async () => {
    setBusy(true);
    try {
      await saveConnection({
        kind: "indiamart",
        label: "IndiaMART Lead Manager",
        account_ref: (indiamartForm.mobile || "").trim(),
        secret: { crm_key: (indiamartForm.crm_key || "").trim() },
      });
      setIndiamartForm(null);
      await load();
      // Verify immediately rather than leaving a stored-but-untested key: a wrong
      // key and a quiet week look identical on this screen otherwise.
      const conns = await listConnections("indiamart");
      if (conns[0]) {
        const res = await testConnection(conns[0].id);
        if (res.ok) setNotice(res.message);
        else setError(res.message);
      }
      await load();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not save the IndiaMART key.");
    } finally {
      setBusy(false);
    }
  };

  const copyPushUrl = async () => {
    try {
      await navigator.clipboard.writeText(indiamart?.push_url || "");
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("Could not copy — select the URL and copy it by hand.");
    }
  };

  const kindSpec = useMemo(
    () => kinds.find((k) => k.kind === dialogKind),
    [kinds, dialogKind],
  );

  const openDialog = (kind) => {
    setDialogKind(kind);
    setForm({ label: "", account_ref: "" });
    setManualEntry(false);
  };

  // An OAuth kind hides the manual token fields by default — the whole point is
  // that nobody has to go and find a Page token by hand.
  const oauthProvider = kindSpec?.oauth_provider;
  const canOauth = oauthProvider === "facebook" && fbOauth?.configured;
  const showManualFields = !oauthProvider || manualEntry || !fbOauth?.configured;

  const save = async () => {
    setBusy(true);
    try {
      const secret = {};
      (kindSpec?.secret_fields || []).forEach((f) => {
        if (form[f]) secret[f] = form[f];
      });
      await saveConnection({
        kind: dialogKind,
        label: form.label,
        account_ref: form.account_ref,
        secret: Object.keys(secret).length ? secret : undefined,
      });
      setDialogKind(null);
      setNotice("Connection saved. Use Test to verify it.");
      await load();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not save the connection.");
    } finally {
      setBusy(false);
    }
  };

  const doTest = async (id) => {
    setBusy(true);
    try {
      const res = await testConnection(id);
      setNotice(res.message);
      if (!res.ok) setError(res.message);
      await load();
    } finally {
      setBusy(false);
    }
  };

  const toggleLive = async (id, live) => {
    setBusy(true);
    try {
      await setConnectionLive(id, live);
      await load();
    } finally {
      setBusy(false);
    }
  };

  const remove = async (id, label) => {
    if (!window.confirm(`Remove "${label}"? Any stored credentials are deleted.`)) return;
    setBusy(true);
    try {
      await deleteConnection(id);
      await load();
    } finally {
      setBusy(false);
    }
  };

  if (loading) {
    return <Stack alignItems="center" py={6}><CircularProgress /></Stack>;
  }

  return (
    <Stack spacing={2.5}>
      {error && <Alert severity="error" onClose={() => setError("")}>{error}</Alert>}
      {notice && <Alert severity="info" onClose={() => setNotice("")}>{notice}</Alert>}

      {!secretsConfigured && (
        <Alert severity="warning">
          <strong>MKT_SECRET_KEY is not set on the server.</strong> Credentials
          cannot be stored until it is, because they would have to sit in the
          database in plain text. Generate one with{" "}
          <code>python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"</code>{" "}
          and add it to <code>backend/.env</code>.
        </Alert>
      )}

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Stack direction="row" alignItems="center" mb={1}>
          <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>
            Connected accounts &amp; tools
          </Typography>
          <Button size="small" startIcon={<RefreshIcon />} onClick={load}>Refresh</Button>
        </Stack>

        {rows.length === 0 ? (
          <Typography variant="body2" sx={{ color: t.sub, py: 2 }}>
            Nothing connected yet. Add an account below to give the agents
            somewhere to publish, or an MCP server to give them extra tools.
          </Typography>
        ) : (
          <Stack spacing={1.5} mt={1}>
            {rows.map((c) => {
              // Only the kinds that actually have a draft/live decision get the
              // switch. An IndiaMART key or an MCP server has no such decision —
              // a toggle that changes nothing reads as a setting that is off.
              const canGoLive = kinds.find((k) => k.kind === c.kind)?.supports_live_toggle;
              return (
              <Paper key={c.id} variant="outlined"
                     sx={{ p: 2, borderColor: t.border, bgcolor: t.slot }}>
                <Stack direction={{ xs: "column", md: "row" }} spacing={1.5} alignItems={{ md: "center" }}>
                  <Box sx={{ flex: 1, minWidth: 0 }}>
                    <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                      <Typography sx={{ fontWeight: 700 }}>{c.label}</Typography>
                      <Chip size="small" label={c.kind_label} />
                      <Chip size="small" color={STATUS_COLOR[c.status] || "default"}
                            label={c.status} />
                      {c.live_enabled && (
                        <Chip size="small" color="warning" label="LIVE — agents can act" />
                      )}
                    </Stack>
                    <Typography variant="caption" sx={{ color: t.sub, wordBreak: "break-all" }}>
                      {c.account_ref}
                      {c.config?.tool_names?.length
                        ? ` · ${c.config.tool_names.length} tool(s): ${c.config.tool_names.slice(0, 4).join(", ")}`
                        : ""}
                    </Typography>
                    {c.last_error && (
                      <Typography variant="caption" color="error" display="block">
                        {c.last_error}
                      </Typography>
                    )}
                  </Box>
                  <Stack direction="row" spacing={1} alignItems="center">
                    <Button size="small" startIcon={<TestIcon />} disabled={busy}
                            onClick={() => doTest(c.id)}>
                      Test
                    </Button>
                    {canGoLive && (
                      <Tooltip title="Let agents actually act on this account. Separate from Test on purpose — this is the one that can spend money.">
                        <Stack direction="row" alignItems="center">
                          <Switch size="small" checked={!!c.live_enabled} disabled={busy}
                                  onChange={(e) => toggleLive(c.id, e.target.checked)} />
                          <Typography variant="caption" sx={{ color: t.sub }}>Live</Typography>
                        </Stack>
                      </Tooltip>
                    )}
                    <IconButton size="small" disabled={busy}
                                onClick={() => remove(c.id, c.label)}>
                      <DeleteIcon fontSize="small" />
                    </IconButton>
                  </Stack>
                </Stack>
              </Paper>
              );
            })}
          </Stack>
        )}
      </Paper>

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 700, mb: 1.5 }}>
          Add a connection
        </Typography>
        <Stack direction="row" spacing={1.5} flexWrap="wrap" useFlexGap>
          {kinds.map((k) => {
            // One-click sign-in wherever we can do it, falling back to the
            // manual dialog when the provider isn't set up on the server.
            if (k.kind === "facebook" && fbOauth?.configured) {
              return (
                <Tooltip key={k.kind}
                         title="Signs in and connects your Pages — and any Instagram account linked to them">
                  <Button variant="contained" disabled={busy}
                          startIcon={<FacebookIcon />}
                          onClick={() => connectFacebook("pages")}
                          sx={{ bgcolor: FB_BLUE, textTransform: "none",
                                fontWeight: 600, "&:hover": { bgcolor: "#166FE5" } }}>
                    Continue with Facebook
                  </Button>
                </Tooltip>
              );
            }
            // Instagram runs the SAME Facebook login: an IG Business account has
            // no credential of its own and publishes with its linked Page's
            // token. Giving it its own button makes that discoverable without
            // anyone needing to know the relationship.
            if (k.kind === "instagram" && fbOauth?.configured) {
              return (
                <Tooltip key={k.kind}
                         title="Instagram connects through its linked Facebook Page — this signs you in and links both">
                  <Button variant="contained" disabled={busy}
                          startIcon={<InstagramIcon />}
                          onClick={() => connectFacebook("instagram")}
                          sx={{ background: IG_GRADIENT, textTransform: "none",
                                fontWeight: 600, color: "#fff" }}>
                    Connect Instagram
                  </Button>
                </Tooltip>
              );
            }
            // Meta Ads rides the SAME app as Pages — nothing extra to configure,
            // so it is one click the moment Facebook login works.
            if (k.kind === "meta_ads" && fbOauth?.configured) {
              return (
                <Tooltip key={k.kind} title="Same Facebook app — no extra setup">
                  <Button variant="contained" disabled={busy}
                          startIcon={<FacebookIcon />}
                          onClick={() => connectFacebook("ads")}
                          sx={{ bgcolor: FB_BLUE, textTransform: "none",
                                fontWeight: 600, "&:hover": { bgcolor: "#166FE5" } }}>
                    Connect Meta Ads
                  </Button>
                </Tooltip>
              );
            }
            // IndiaMART has no OAuth at all — one key, pasted once. It gets its
            // own button rather than the generic dialog because that dialog
            // cannot show the piece that makes the integration real-time: the
            // push URL to register in Lead Manager.
            if (k.kind === "indiamart") {
              const connected = rows.some((c) => c.kind === "indiamart");
              return (
                <Tooltip key={k.kind}
                         title="Buyer enquiries from IndiaMART Lead Manager, in their own tab">
                  <Button variant={connected ? "outlined" : "contained"} disabled={busy}
                          startIcon={<IndiamartIcon />}
                          onClick={() => setIndiamartForm({ crm_key: "", mobile: "" })}
                          sx={connected
                            ? { textTransform: "none" }
                            : { bgcolor: IM_BLUE, textTransform: "none",
                                fontWeight: 600, "&:hover": { bgcolor: "#262984" } }}>
                    {connected ? "IndiaMART key" : "Connect IndiaMART"}
                  </Button>
                </Tooltip>
              );
            }
            if (k.kind === "youtube" || k.kind === "google_ads") {
              const purpose = k.kind === "youtube" ? "youtube" : "google_ads";
              const ready = googleOauth?.configured;
              return (
                <Tooltip
                  key={k.kind}
                  title={ready ? "Sign in with Google"
                               : "Needs a Google OAuth client — one-time setup"}
                >
                  <Button
                    variant={ready ? "contained" : "outlined"}
                    disabled={busy}
                    startIcon={<GoogleIcon />}
                    onClick={() =>
                      ready
                        ? connectGoogle(purpose)
                        : setGoogleForm({ client_id: "", client_secret: "" })
                    }
                    sx={ready ? { bgcolor: G_BLUE, textTransform: "none",
                                  fontWeight: 600, "&:hover": { bgcolor: "#1669D8" } }
                              : { textTransform: "none" }}
                  >
                    {ready ? `Connect ${k.label}` : `Set up ${k.label}`}
                  </Button>
                </Tooltip>
              );
            }
            return (
              <Tooltip key={k.kind} title={k.docs || ""}>
                <Button variant="outlined" startIcon={<AddIcon />}
                        onClick={() => openDialog(k.kind)}>
                  {k.label}
                </Button>
              </Tooltip>
            );
          })}
        </Stack>

        {fbOauth?.configured && (
          <Typography variant="caption" sx={{ color: t.sub, display: "block", mt: 1.5 }}>
            Instagram signs in through its linked Facebook Page, so your Meta app
            needs <strong>Instagram API setup with Facebook Login</strong> (App
            dashboard → Add product → Instagram → that setup specifically). Picking
            the other one, <em>Instagram API setup with Instagram Login</em>, uses
            different permission names and Meta rejects the sign-in with “Invalid
            Scopes”. Facebook and Meta Ads are unaffected either way.
          </Typography>
        )}

        {googleOauth && !googleOauth.configured && (
          <Typography variant="caption" sx={{ color: t.sub, display: "block", mt: 1.5 }}>
            YouTube and Google Ads need a Google OAuth client — Google issues no
            anonymous ones. You enter it here once (stored encrypted on the
            server, not in a config file) and it's one click after that.
          </Typography>
        )}
      </Paper>

      <Dialog open={!!dialogKind} onClose={() => setDialogKind(null)} fullWidth maxWidth="sm">
        <DialogTitle>Connect {kindSpec?.label}</DialogTitle>
        <DialogContent>
          <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
            {kindSpec?.summary} {kindSpec?.docs}
          </Typography>
          <Stack spacing={2} mt={1}>
            {/* ── Facebook Login for Business ── */}
            {oauthProvider === "facebook" && (
              <>
                {canOauth ? (
                  <Box>
                    <Button
                      fullWidth variant="contained" size="large" disabled={busy}
                      startIcon={<FacebookIcon />} onClick={connectFacebook}
                      sx={{ bgcolor: FB_BLUE, textTransform: "none", fontWeight: 700,
                            py: 1.25, "&:hover": { bgcolor: "#166FE5" } }}
                    >
                      Continue with Facebook
                    </Button>
                    <Typography variant="caption"
                                sx={{ color: t.sub, display: "block", mt: 1 }}>
                      You'll sign in on facebook.com and choose which Pages to
                      allow. We never see your password — a Page access token is
                      created and stored encrypted on the server.
                    </Typography>
                  </Box>
                ) : (
                  <Alert severity="warning">
                    <strong>Facebook Login isn't set up on the server.</strong>{" "}
                    {fbOauth?.message ||
                      "Add FACEBOOK_APP_ID and FACEBOOK_APP_SECRET to backend/.env and restart."}{" "}
                    You can still paste a Page access token below.
                  </Alert>
                )}

                {canOauth && (
                  <Divider>
                    <Button size="small" onClick={() => setManualEntry((v) => !v)}
                            sx={{ textTransform: "none", color: t.sub }}>
                      {manualEntry ? "hide manual entry" : "or paste a token manually"}
                    </Button>
                  </Divider>
                )}
              </>
            )}

            {showManualFields && (
              <>
                <TextField label="Name" fullWidth value={form.label || ""}
                           onChange={(e) => setForm({ ...form, label: e.target.value })}
                           helperText="How you'll recognise it in this list." />
                <TextField label={kindSpec?.account_label} fullWidth
                           placeholder={kindSpec?.account_hint}
                           value={form.account_ref || ""}
                           onChange={(e) => setForm({ ...form, account_ref: e.target.value })} />
                {(kindSpec?.secret_fields || []).map((f) => (
                  <TextField key={f} label={f.replace(/_/g, " ")} fullWidth type="password"
                             value={form[f] || ""}
                             onChange={(e) => setForm({ ...form, [f]: e.target.value })}
                             helperText="Stored encrypted. Never shown again after saving." />
                ))}
              </>
            )}

            {kindSpec?.supports_live_toggle && (
              <Alert severity="info">
                This starts in draft mode. Agents can plan against it, but nothing
                is published or spent until you switch it to Live.
              </Alert>
            )}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDialogKind(null)}>Cancel</Button>
          {showManualFields && (
            <Button variant="contained" onClick={save}
                    disabled={busy || !form.label || (!secretsConfigured && kindSpec?.secret_fields?.length)}>
              Save
            </Button>
          )}
        </DialogActions>
      </Dialog>

      {/* One-time IndiaMART setup. Same reasoning as the Google dialog below:
          the credential is stored encrypted server-side, so changing it later is
          a form submission rather than an .env edit and a redeploy. */}
      <Dialog open={!!indiamartForm} onClose={() => setIndiamartForm(null)}
              fullWidth maxWidth="sm">
        <DialogTitle>
          <Stack direction="row" spacing={1.25} alignItems="center">
            <IndiamartIcon sx={{ color: IM_BLUE }} />
            <span>Connect IndiaMART Lead Manager</span>
          </Stack>
        </DialogTitle>
        <DialogContent>
          <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
            Enquiries land in the <strong>IndiaMART</strong> tab, where you can
            call the buyer or send them a product on WhatsApp. Get the key from{" "}
            <strong>IndiaMART seller panel → Lead Manager → Import/Export Leads
            → API</strong>, then paste it below. You do this once.
          </Typography>

          <Stack spacing={2} mt={1}>
            <TextField
              label="CRM key" fullWidth type="password" autoFocus
              placeholder="Paste the key from Lead Manager"
              value={indiamartForm?.crm_key || ""}
              onChange={(e) =>
                setIndiamartForm({ ...indiamartForm, crm_key: e.target.value })}
              helperText="Stored encrypted on the server. Never shown again after saving."
            />
            <TextField
              label="IndiaMART registered mobile" fullWidth required
              placeholder="9311886444"
              value={indiamartForm?.mobile || ""}
              onChange={(e) =>
                setIndiamartForm({ ...indiamartForm, mobile: e.target.value })}
              helperText="Not sent to IndiaMART — it identifies the account here, so re-entering the key later updates this connection instead of adding a second one."
            />

            {!secretsConfigured && (
              <Alert severity="error">
                MKT_SECRET_KEY is not set on the server, so the key cannot be
                stored securely. Set it in <code>backend/.env</code> first.
              </Alert>
            )}

            <Alert severity="info">
              IndiaMART allows <strong>one API call every 5 minutes</strong> and
              locks the key for 15 minutes if that is exceeded — so leads are
              fetched on a shared timer, not on every page load. A key that goes
              7 days without a call expires at their end.
            </Alert>
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setIndiamartForm(null)}>Cancel</Button>
          <Button variant="contained" onClick={submitIndiamart}
                  disabled={busy || !indiamartForm?.crm_key?.trim()
                            || !indiamartForm?.mobile?.trim() || !secretsConfigured}>
            {busy ? "Saving…" : "Save & test"}
          </Button>
        </DialogActions>
      </Dialog>

      {/* The push URL only exists once a key is stored, so it lives here rather
          than in the dialog above — registering it is the step that turns a
          5-minute poll into a real-time feed, and it is easy to forget. */}
      {indiamart?.push_url && (
        <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
          <Stack direction="row" spacing={1.25} alignItems="center" mb={1}>
            <IndiamartIcon sx={{ color: IM_BLUE }} fontSize="small" />
            <Typography variant="subtitle1" sx={{ fontWeight: 700, flex: 1 }}>
              IndiaMART real-time push
            </Typography>
            <Chip size="small"
                  color={indiamart?.sync?.last_success_at ? "success" : "default"}
                  label={indiamart?.sync?.last_success_at ? "syncing" : "not synced yet"} />
          </Stack>
          <Typography variant="body2" sx={{ color: t.sub, mb: 1.5 }}>
            Optional but worth doing. Paste this into <strong>Lead Manager →
            CRM Integration → Push API</strong> and IndiaMART delivers each
            enquiry the moment it arrives, instead of the dashboard waiting for
            its next 5-minute poll. The random part of the URL is what proves a
            lead really came from IndiaMART — treat it as a password.
          </Typography>
          <Stack direction="row" spacing={1} alignItems="center">
            <Box component="code" sx={{
              flex: 1, minWidth: 0, p: 1, borderRadius: 1, bgcolor: t.slot,
              fontSize: 13, wordBreak: "break-all",
            }}>
              {indiamart.push_url}
            </Box>
            <Tooltip title={copied ? "Copied" : "Copy"}>
              <IconButton size="small" onClick={copyPushUrl}>
                <CopyIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          </Stack>
          {indiamart.push_url_usable === false && (
            <Alert severity="warning" sx={{ mt: 1.5 }}>
              IndiaMART only accepts an <strong>HTTPS</strong> webhook on a public
              address, and this URL is neither — the server could not work out its
              own public address. Set <code>INDIAMART_PUSH_BASE_URL</code> (or{" "}
              <code>BASE_URL</code>) in <code>backend/.env</code> and restart.
              Leads still arrive on the 5-minute sync until then.
            </Alert>
          )}
          {indiamart?.sync?.last_error && (
            <Typography variant="caption" color="error" display="block" mt={1}>
              Last sync error: {indiamart.sync.last_error}
            </Typography>
          )}
        </Paper>
      )}

      {/* One-time Google OAuth client entry. Kept out of .env deliberately: the
          pair is stored encrypted server-side so setup never needs a redeploy. */}
      <Dialog open={!!googleForm} onClose={() => setGoogleForm(null)} fullWidth maxWidth="sm">
        <DialogTitle>Set up Google (YouTube &amp; Google Ads)</DialogTitle>
        <DialogContent>
          <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
            Google requires an OAuth client from your own Cloud project — there is
            no anonymous option. Create one at{" "}
            <strong>console.cloud.google.com → APIs &amp; Services → Credentials →
            OAuth client ID → Web application</strong>, then paste it below. You do
            this once.
          </Typography>
          {googleOauth?.redirect_uri && (
            <Alert severity="info" sx={{ mb: 2 }}>
              Add this as an <strong>Authorised redirect URI</strong> on that client,
              exactly:<br />
              <code style={{ wordBreak: "break-all" }}>{googleOauth.redirect_uri}</code>
            </Alert>
          )}
          <Stack spacing={2} mt={1}>
            <TextField label="Client ID" fullWidth
                       placeholder="1234-abc.apps.googleusercontent.com"
                       value={googleForm?.client_id || ""}
                       onChange={(e) => setGoogleForm({ ...googleForm, client_id: e.target.value })} />
            <TextField label="Client secret" fullWidth type="password"
                       value={googleForm?.client_secret || ""}
                       onChange={(e) => setGoogleForm({ ...googleForm, client_secret: e.target.value })}
                       helperText="Stored encrypted on the server. Never shown again." />
            <Alert severity="warning">
              Google Ads additionally needs a <strong>developer token</strong>,
              which Google approves separately and can take weeks. YouTube works
              as soon as this is saved.
            </Alert>
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setGoogleForm(null)}>Cancel</Button>
          <Button variant="contained" onClick={submitGoogleCredentials}
                  disabled={busy || !googleForm?.client_id || !googleForm?.client_secret}>
            Save
          </Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
