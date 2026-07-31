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
} from "@mui/icons-material";
import {
  listConnections, getConnectionKinds, saveConnection, testConnection,
  setConnectionLive, deleteConnection,
} from "./marketingApi";

const STATUS_COLOR = { connected: "success", error: "error", disconnected: "default" };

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

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [conns, meta] = await Promise.all([listConnections(), getConnectionKinds()]);
      setRows(conns);
      setKinds(meta.kinds || []);
      setSecretsConfigured(meta.secrets_configured !== false);
      setError("");
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load connections.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const kindSpec = useMemo(
    () => kinds.find((k) => k.kind === dialogKind),
    [kinds, dialogKind],
  );

  const openDialog = (kind) => {
    setDialogKind(kind);
    setForm({ label: "", account_ref: "" });
  };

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
            {rows.map((c) => (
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
                    <Tooltip title="Let agents actually act on this account. Separate from Test on purpose — this is the one that can spend money.">
                      <Stack direction="row" alignItems="center">
                        <Switch size="small" checked={!!c.live_enabled} disabled={busy}
                                onChange={(e) => toggleLive(c.id, e.target.checked)} />
                        <Typography variant="caption" sx={{ color: t.sub }}>Live</Typography>
                      </Stack>
                    </Tooltip>
                    <IconButton size="small" disabled={busy}
                                onClick={() => remove(c.id, c.label)}>
                      <DeleteIcon fontSize="small" />
                    </IconButton>
                  </Stack>
                </Stack>
              </Paper>
            ))}
          </Stack>
        )}
      </Paper>

      <Paper variant="outlined" sx={{ p: 2.5, borderColor: t.border, bgcolor: t.card }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 700, mb: 1.5 }}>
          Add a connection
        </Typography>
        <Stack direction="row" spacing={1.5} flexWrap="wrap" useFlexGap>
          {kinds.map((k) => (
            <Tooltip key={k.kind} title={k.docs || ""}>
              <Button variant="outlined" startIcon={<AddIcon />}
                      onClick={() => openDialog(k.kind)}>
                {k.label}
              </Button>
            </Tooltip>
          ))}
        </Stack>
      </Paper>

      <Dialog open={!!dialogKind} onClose={() => setDialogKind(null)} fullWidth maxWidth="sm">
        <DialogTitle>Connect {kindSpec?.label}</DialogTitle>
        <DialogContent>
          <Typography variant="body2" sx={{ color: t.sub, mb: 2 }}>
            {kindSpec?.summary} {kindSpec?.docs}
          </Typography>
          <Stack spacing={2} mt={1}>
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
          <Button variant="contained" onClick={save}
                  disabled={busy || !form.label || (!secretsConfigured && kindSpec?.secret_fields?.length)}>
            Save
          </Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
