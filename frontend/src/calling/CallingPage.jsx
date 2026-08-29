// src/calling/CallingPage.jsx
// The Calling module's screen: Live · History · Integrations · Agents · Settings.
//
// ROUTING NOTE. This app has no react-router — App.jsx switches on an `activePage`
// string and pages deep-link with a query parameter (see chat's ?chat_session=).
// So the spec's `/calling/calls/:id` is `?page=calling&call=<id>` here, which is
// this codebase's own convention rather than a router bolted on for one page.
//
// A separate top-level module by construction: nothing here imports from ../chat.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert, Box, Button, Chip, CircularProgress, Dialog, DialogContent, DialogTitle,
  Divider, FormControl, FormControlLabel, InputLabel, MenuItem, Paper, Select,
  Stack, Switch, Tab, Table, TableBody, TableCell, TableHead, TableRow, Tabs,
  TextField, Tooltip, Typography,
} from "@mui/material";
import { useMediaQuery, useTheme } from "@mui/material";
import { useUser } from "@clerk/clerk-react";

import LiveCallPanel from "./LiveCallPanel";
import * as softphone from "./softphone";
import { grantAll, releaseMic } from "./permissions";
import { registerChatNotificationWorker, ensureChatPushSubscription } from "../chat/pushNotifications";
import useCallingLive from "./useCallingLive";
import {
  deleteIntegration, getAgent, getCall, getIntegrations, getLatency, getLive,
  getRecordingBlobUrl, getWebrtcCredentials, heartbeat, listCalls, registerDevice, saveAgent,
  simulateInbound,
  saveAsterisk, saveExotel, saveGateway, startTestCall, testIntegration, unregisterDevice,
} from "./callingApi";

const HEARTBEAT_MS = 15000;

// One id per browser tab, so two tabs of the same staff member are two devices —
// which is exactly the multi-device case the ring logic has to get right.
function useDeviceId() {
  return useMemo(() => {
    const key = "fol_calling_device_id";
    // Wrapped because Safari in private mode throws on sessionStorage rather than
    // returning null. A device that cannot persist its id still works — it just
    // registers as a new device after a reload.
    try {
      const existing = sessionStorage.getItem(key);
      if (existing) return existing;
      const id = `web-${Math.random().toString(36).slice(2, 10)}`;
      sessionStorage.setItem(key, id);
      return id;
    } catch {
      return `web-${Math.random().toString(36).slice(2, 10)}`;
    }
  }, []);
}

function Stat({ label, value, unit = "ms" }) {
  return (
    <Box sx={{ minWidth: 92 }}>
      <Typography sx={{ fontSize: 10, letterSpacing: 0.8, color: "text.secondary", fontWeight: 700 }}>
        {label}
      </Typography>
      <Typography sx={{ fontSize: 18, fontWeight: 700 }}>
        {value === null || value === undefined ? "—" : `${value} ${unit}`}
      </Typography>
    </Box>
  );
}

// ── Telephony connection panel ────────────────────────────────────────────────

function TelephonyPanel({ live }) {
  const gateways = live?.telephony?.gateways || [];
  const asterisk = live?.telephony?.asterisk || [];
  const testMode = live?.test_mode;

  return (
    <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
      <Typography sx={{ fontSize: 11, fontWeight: 800, letterSpacing: 1, color: "text.secondary", mb: 1.5 }}>
        TELEPHONY CONNECTION
      </Typography>

      {testMode && gateways.length === 0 && (
        // Deliberately NOT a fabricated signal reading. The brief is explicit:
        // never render signal information nobody measured.
        <Alert severity="warning" sx={{ mb: 1.5 }}>
          <strong>TEST MODE</strong> — no SIM gateway and no Asterisk are configured,
          so there is no real SIM signal to report. Calls are simulated end to end
          except the cellular leg.
        </Alert>
      )}

      <Stack spacing={1}>
        {gateways.map((gateway) => {
          const t = gateway.telemetry || {};
          return (
            <Box key={gateway.id} sx={{ display: "flex", gap: 2, flexWrap: "wrap", alignItems: "center" }}>
              <Typography sx={{ fontWeight: 600, fontSize: 14 }}>{gateway.name}</Typography>
              <Chip size="small" label={gateway.status} color={gateway.status === "CONNECTED" ? "success" : "default"} />
              <Chip size="small" variant="outlined" label={`SIM ${t.sim_present ? "PRESENT" : "—"}`} />
              <Chip size="small" variant="outlined" label={t.operator || "operator —"} />
              <Chip size="small" variant="outlined" label={t.network_type || "network —"} />
              <Chip size="small" variant="outlined" label={t.signal_dbm != null ? `${t.signal_dbm} dBm` : "signal —"} />
              <Chip size="small" variant="outlined" label={`SIP ${t.sip_state || "—"}`} />
              <Typography sx={{ fontSize: 12, color: "text.secondary" }}>
                last heartbeat {gateway.last_seen ? new Date(gateway.last_seen).toLocaleTimeString() : "never"}
              </Typography>
            </Box>
          );
        })}
        {asterisk.map((box) => (
          <Box key={box.id} sx={{ display: "flex", gap: 2, alignItems: "center" }}>
            <Typography sx={{ fontWeight: 600, fontSize: 14 }}>{box.name}</Typography>
            <Chip size="small" label={`Asterisk ${box.status}`} />
            <Typography sx={{ fontSize: 12, color: "text.secondary" }}>
              {box.config?.host}:{box.config?.ari_port}
            </Typography>
          </Box>
        ))}
      </Stack>
    </Paper>
  );
}

// ── Live tab ──────────────────────────────────────────────────────────────────

function LiveTab({ live, deviceId, version, reload, available, setAvailable, sipExt, setSipExt, pendingAction, onActionHandled, phone }) {
  const [scenario, setScenario] = useState("test_customer");
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  // A real Asterisk call, appearing to come from this number.
  const [simNumber, setSimNumber] = useState("919876543210");
  const hasAsterisk = (live?.telephony?.asterisk || []).some((a) => a.enabled);

  const calls = live?.calls || [];

  const start = async () => {
    setStarting(true);
    setError("");
    try {
      await startTestCall(scenario);
      reload();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not start the test call.");
    } finally {
      setStarting(false);
    }
  };

  return (
    <Stack spacing={2}>
      <TelephonyPanel live={live} />

      <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
        <Stack direction="row" spacing={2} alignItems="center" flexWrap="wrap" useFlexGap>
          <FormControlLabel
            control={<Switch checked={available} onChange={(e) => setAvailable(e.target.checked)} />}
            label={available ? "AVAILABLE — this device will ring" : "ONLINE — not accepting calls"}
          />
          <TextField
            size="small"
            label="My softphone extension"
            value={sipExt}
            onChange={(e) => setSipExt(e.target.value.trim())}
            placeholder="e.g. 1001"
            sx={{ width: 190 }}
            helperText="Asterisk dials this on a real call"
          />
          <Box sx={{ flexGrow: 1 }} />
          <FormControl size="small" sx={{ minWidth: 240 }}>
            <InputLabel>Test caller</InputLabel>
            <Select value={scenario} label="Test caller" onChange={(e) => setScenario(e.target.value)}>
              {(live?.scenarios || []).map((option) => (
                <MenuItem key={option.id} value={option.id}>
                  {option.label}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <Button variant="contained" onClick={start} disabled={starting || !live?.test_mode}>
            {starting ? "Starting…" : "START TEST CALL"}
          </Button>
        </Stack>
        <Typography sx={{ fontSize: 12, color: "text.secondary", mt: 1 }}>
          {(live?.scenarios || []).find((s) => s.id === scenario)?.hint}
        </Typography>
        {error && <Alert severity="error" sx={{ mt: 1.5 }}>{error}</Alert>}

        {hasAsterisk && (
          <>
            <Divider sx={{ my: 2 }} />
            <Typography sx={{ fontSize: 11, fontWeight: 800, letterSpacing: 1, color: "text.secondary", mb: 1 }}>
              REAL CALL THROUGH ASTERISK
            </Typography>
            <Stack direction="row" spacing={1.5} alignItems="flex-start" flexWrap="wrap" useFlexGap>
              <TextField
                size="small"
                label="Appears to call from"
                value={simNumber}
                onChange={(e) => setSimNumber(e.target.value.replace(/\D/g, ""))}
                sx={{ width: 200 }}
                helperText="With country code"
              />
              <Button
                variant="outlined"
                onClick={async () => {
                  setError("");
                  try {
                    await simulateInbound(simNumber);
                    reload();
                  } catch (err) {
                    setError(err?.response?.data?.detail || "Asterisk refused the call.");
                  }
                }}
              >
                PLACE REAL CALL
              </Button>
              <Button
                variant="contained"
                color="secondary"
                onClick={async () => {
                  setError("");
                  try {
                    // This device becomes the CUSTOMER. Open the app on another
                    // device to be the staff member who answers.
                    await softphone.dial(`9${simNumber}`);
                    reload();
                  } catch (err) {
                    setError(String(err?.message || err));
                  }
                }}
                disabled={phone.state !== "registered"}
              >
                CALL IN AS CUSTOMER
              </Button>
              <Typography sx={{ fontSize: 12, color: "text.secondary", maxWidth: 460, pt: 0.5 }}>
                <strong>PLACE REAL CALL</strong> makes Asterisk ring you with a recorded caller —
                one device, no talking back. <strong>CALL IN AS CUSTOMER</strong> dials out from
                <em>this</em> browser, so open the app on a second device to answer as staff and you
                have a real two-way conversation. Both go through Asterisk exactly as a trunk call
                will — Stasis, customer lookup, ringing, recording, transcript. Only the last mile
                is simulated.
              </Typography>
            </Stack>
          </>
        )}
      </Paper>

      {calls.length === 0 && (
        <Paper elevation={0} sx={{ p: 4, textAlign: "center", border: "1px dashed", borderColor: "divider", borderRadius: 2 }}>
          <Typography sx={{ color: "text.secondary" }}>No active calls.</Typography>
        </Paper>
      )}

      {calls.map((call) => (
        <LiveCallPanel
          key={call.id}
          call={call}
          deviceId={deviceId}
          version={version}
          onChanged={reload}
          pendingAction={pendingAction}
          onActionHandled={onActionHandled}
        />
      ))}

      <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
        <Typography sx={{ fontSize: 11, fontWeight: 800, letterSpacing: 1, color: "text.secondary", mb: 1 }}>
          STAFF DEVICES
        </Typography>
        <Stack spacing={0.5}>
          {(live?.devices || []).map((device) => (
            <Box key={device.device_id} sx={{ display: "flex", gap: 1.5, alignItems: "center" }}>
              <Chip
                size="small"
                label={device.status}
                color={device.status === "AVAILABLE" ? "success" : device.status === "BUSY" ? "warning" : "default"}
              />
              <Typography sx={{ fontSize: 13 }}>{device.staff_name || device.staff_id}</Typography>
              <Typography sx={{ fontSize: 12, color: "text.secondary", fontFamily: "monospace" }}>
                {device.device_type} · {device.device_id}
              </Typography>
            </Box>
          ))}
          {(live?.devices || []).length === 0 && (
            <Typography sx={{ fontSize: 13, color: "text.secondary" }}>No devices registered.</Typography>
          )}
        </Stack>
      </Paper>
    </Stack>
  );
}

// ── Call detail ───────────────────────────────────────────────────────────────

function CallDetailDialog({ callId, onClose }) {
  const [detail, setDetail] = useState(null);
  const [audioUrl, setAudioUrl] = useState("");
  // A call record is mostly transcript, so on a phone it wants the whole screen.
  const phone = useMediaQuery(useTheme().breakpoints.down("sm"));

  useEffect(() => {
    let dead = false;
    if (!callId) return undefined;
    getCall(callId).then((data) => !dead && setDetail(data)).catch(() => {});
    return () => {
      dead = true;
    };
  }, [callId]);

  useEffect(() => {
    if (!detail?.has_recording) return undefined;
    let url = "";
    getRecordingBlobUrl(callId)
      .then((value) => {
        url = value;
        setAudioUrl(value);
      })
      .catch(() => {});
    return () => {
      if (url) URL.revokeObjectURL(url);
    };
  }, [detail, callId]);

  const call = detail?.call;

  return (
    <Dialog open={!!callId} onClose={onClose} maxWidth="md" fullWidth fullScreen={phone}>
      <DialogTitle sx={{ fontSize: 16, fontWeight: 700 }}>
        Call #{callId?.slice(0, 8)}
        {call?.mode === "test" && <Chip size="small" color="warning" label="TEST" sx={{ ml: 1 }} />}
      </DialogTitle>
      <DialogContent dividers sx={{ px: { xs: 1.5, sm: 3 } }}>
        {!detail && <CircularProgress size={22} />}
        {detail && (
          <Stack spacing={2}>
            <Box sx={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 1.5 }}>
              <Stat label="STATUS" value={call.status} unit="" />
              <Stat label="CALLER" value={`+${call.caller_number}`} unit="" />
              <Stat label="CUSTOMER" value={call.customer_name || "unknown"} unit="" />
              <Stat label="DURATION" value={call.duration_sec} unit="s" />
              <Stat label="INTENT" value={call.intent || "—"} unit="" />
              <Stat label="OUTCOME" value={call.outcome || "—"} unit="" />
              <Stat label="ORDER" value={call.order_id || "—"} unit="" />
              <Stat label="LANGUAGE" value={call.language || "—"} unit="" />
              <Stat label="TAKEOVER" value={call.answered_by_name || "no"} unit="" />
            </Box>

            {call.summary && (
              <Alert severity="info" icon={false}>
                <strong>AI summary.</strong> {call.summary}
              </Alert>
            )}

            {detail.has_recording && (
              <Box>
                <Typography sx={{ fontSize: 11, fontWeight: 800, letterSpacing: 1, color: "text.secondary", mb: 0.5 }}>
                  RECORDING
                </Typography>
                {audioUrl ? (
                  // preload="metadata" so a phone on mobile data does not pull the
                  // whole file before the manager decides to play it. The server
                  // converts WebM to AAC on upload, so this plays on iOS too.
                  <audio controls preload="metadata" src={audioUrl} style={{ width: "100%" }} />
                ) : (
                  <CircularProgress size={18} />
                )}
              </Box>
            )}

            <Box>
              <Typography sx={{ fontSize: 11, fontWeight: 800, letterSpacing: 1, color: "text.secondary", mb: 0.5 }}>
                TRANSCRIPT
              </Typography>
              <Stack spacing={0.5}>
                {detail.transcript.map((line, index) => (
                  <Typography key={index} sx={{ fontSize: 13.5 }}>
                    <strong style={{ textTransform: "uppercase", fontSize: 10, marginRight: 8 }}>
                      {line.speaker}
                    </strong>
                    {line.text}
                  </Typography>
                ))}
              </Stack>
            </Box>

            <Box>
              <Typography sx={{ fontSize: 11, fontWeight: 800, letterSpacing: 1, color: "text.secondary", mb: 0.5 }}>
                TIMELINE, TOOLS AND AUDIT
              </Typography>
              <Stack spacing={0.25}>
                {detail.events
                  .filter((e) => e.event_type !== "transcript")
                  .map((event) => (
                    <Typography key={event.id} sx={{ fontFamily: "monospace", fontSize: 11.5 }}>
                      {new Date(event.created_at).toLocaleTimeString()} · {event.event_type}
                      {event.text ? ` · ${event.text}` : ""}
                      {event.latency_ms != null ? ` · ${event.latency_ms} ms` : ""}
                    </Typography>
                  ))}
              </Stack>
            </Box>

            <Box>
              <Typography sx={{ fontSize: 11, fontWeight: 800, letterSpacing: 1, color: "text.secondary", mb: 0.5 }}>
                MEASURED LATENCY
              </Typography>
              <Stack direction="row" spacing={3} flexWrap="wrap" useFlexGap>
                <Stat label="AI P50" value={detail.latency.ai_response_ms.p50} />
                <Stat label="AI P95" value={detail.latency.ai_response_ms.p95} />
                <Stat label="AI MAX" value={detail.latency.ai_response_ms.max} />
                <Stat label="RING NOTIFY" value={detail.latency.stages.ring_notification_ms} />
                <Stat label="ANSWER SETUP" value={detail.latency.stages.answer_setup_ms} />
              </Stack>
            </Box>
          </Stack>
        )}
      </DialogContent>
    </Dialog>
  );
}

// ── History tab ───────────────────────────────────────────────────────────────

function HistoryTab({ version, openCall, setOpenCall }) {
  const [filters, setFilters] = useState({
    date_from: "", date_to: "", phone: "", customer: "",
    handled_by: "", answered: "", outcome: "", mode: "",
  });
  const [calls, setCalls] = useState([]);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setCalls(await listCalls(filters));
    } finally {
      setLoading(false);
    }
  }, [filters]);

  useEffect(() => {
    load();
  }, [load, version]);

  const set = (key) => (event) => setFilters((f) => ({ ...f, [key]: event.target.value }));

  return (
    <Stack spacing={2}>
      <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
        <Stack direction="row" spacing={1.5} flexWrap="wrap" useFlexGap>
          <TextField size="small" type="date" label="From" InputLabelProps={{ shrink: true }} value={filters.date_from} onChange={set("date_from")} />
          <TextField size="small" type="date" label="To" InputLabelProps={{ shrink: true }} value={filters.date_to} onChange={set("date_to")} />
          <TextField size="small" label="Phone" value={filters.phone} onChange={set("phone")} />
          <TextField size="small" label="Customer" value={filters.customer} onChange={set("customer")} />
          <FormControl size="small" sx={{ minWidth: 130 }}>
            <InputLabel>Handled by</InputLabel>
            <Select label="Handled by" value={filters.handled_by} onChange={set("handled_by")}>
              <MenuItem value="">Any</MenuItem>
              <MenuItem value="ai">AI only</MenuItem>
              <MenuItem value="human">Human takeover</MenuItem>
            </Select>
          </FormControl>
          <FormControl size="small" sx={{ minWidth: 130 }}>
            <InputLabel>Answered</InputLabel>
            <Select label="Answered" value={filters.answered} onChange={set("answered")}>
              <MenuItem value="">Any</MenuItem>
              <MenuItem value="answered">Answered</MenuItem>
              <MenuItem value="missed">Missed / declined</MenuItem>
            </Select>
          </FormControl>
          <FormControl size="small" sx={{ minWidth: 120 }}>
            <InputLabel>Mode</InputLabel>
            <Select label="Mode" value={filters.mode} onChange={set("mode")}>
              <MenuItem value="">Any</MenuItem>
              <MenuItem value="test">Test</MenuItem>
              <MenuItem value="live">Live</MenuItem>
            </Select>
          </FormControl>
        </Stack>
      </Paper>

      <Paper elevation={0} sx={{ border: "1px solid", borderColor: "divider", borderRadius: 2, overflowX: "auto" }}>
        <Table size="small">
          <TableHead>
            <TableRow>
              {["Call", "Phone", "Customer", "Started", "Duration", "Lang", "Handled", "Order", "Rec", "Outcome"].map((head) => (
                <TableCell key={head} sx={{ fontWeight: 700, fontSize: 12 }}>{head}</TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {calls.map((call) => (
              <TableRow key={call.id} hover sx={{ cursor: "pointer" }} onClick={() => setOpenCall(call.id)}>
                <TableCell sx={{ fontFamily: "monospace", fontSize: 12 }}>
                  {call.id.slice(0, 8)}
                  {call.mode === "test" && <Chip size="small" label="TEST" sx={{ ml: 0.5, height: 16, fontSize: 9 }} />}
                </TableCell>
                <TableCell sx={{ fontSize: 12 }}>+{call.caller_number}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{call.customer_name || "—"}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{new Date(call.created_at).toLocaleString()}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{call.duration_sec != null ? `${call.duration_sec}s` : "—"}</TableCell>
                <TableCell sx={{ fontSize: 12, textTransform: "uppercase" }}>{call.language || "—"}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{call.answered_by_name ? `Human · ${call.answered_by_name}` : "AI"}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{call.order_id || "—"}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{call.recording_path ? "✓" : "—"}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{call.outcome || call.status}</TableCell>
              </TableRow>
            ))}
            {calls.length === 0 && !loading && (
              <TableRow>
                <TableCell colSpan={10} sx={{ textAlign: "center", py: 3, color: "text.secondary" }}>
                  No calls match these filters.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </Paper>

      <CallDetailDialog callId={openCall} onClose={() => setOpenCall(null)} />
    </Stack>
  );
}

// ── Integrations tab ──────────────────────────────────────────────────────────

const GATEWAY_BLANK = {
  name: "", gateway_id: "", host: "", port: 8080, api_username: "", api_password: "",
  sip_username: "", sip_password: "", sip_server: "", sip_port: 5060,
  protocol: "udp", notes: "", enabled: true,
};

const EXOTEL_BLANK = {
  name: "", exophone: "", sip_domain: "", subdomain: "", account_sid: "",
  api_key: "", api_token: "", allowed_ips: "", enabled: true,
};

const ASTERISK_BLANK = {
  name: "", host: "", ari_port: 8088, ari_username: "", ari_password: "",
  ami_host: "", ami_port: 5038, ami_username: "", ami_password: "",
  sip_transport: "udp", sip_domain: "", rtp_port_range: "10000-20000",
  external_host: "", internal_network: "", enabled: true,
};

function IntegrationForm({ title, blank, fields, onSave, note }) {
  const [form, setForm] = useState(blank);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  const set = (key) => (event) =>
    setForm((f) => ({ ...f, [key]: event.target.type === "number" ? Number(event.target.value) : event.target.value }));

  return (
    <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
      <Typography sx={{ fontWeight: 700, fontSize: 14, mb: 0.5 }}>{title}</Typography>
      {note && <Typography sx={{ fontSize: 12, color: "text.secondary", mb: 1.5 }}>{note}</Typography>}
      <Box sx={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 1.5 }}>
        {fields.map((field) => (
          <TextField
            key={field.key}
            size="small"
            required={field.required}
            type={field.secret ? "password" : field.number ? "number" : "text"}
            label={field.label}
            value={form[field.key] ?? ""}
            onChange={set(field.key)}
            select={!!field.options}
          >
            {(field.options || []).map((option) => (
              <MenuItem key={option} value={option}>{option.toUpperCase()}</MenuItem>
            ))}
          </TextField>
        ))}
      </Box>
      {error && <Alert severity="error" sx={{ mt: 1.5 }}>{error}</Alert>}
      {saved && <Alert severity="success" sx={{ mt: 1.5 }}>{saved}</Alert>}
      <Stack direction="row" spacing={1} sx={{ mt: 2 }}>
        <Button
          variant="contained"
          size="small"
          onClick={async () => {
            setError("");
            setSaved("");
            try {
              await onSave(form);
              setSaved("Saved. Passwords are encrypted at rest and never returned to the browser.");
              setForm(blank);
            } catch (err) {
              setError(err?.response?.data?.detail || "Save failed.");
            }
          }}
        >
          Save
        </Button>
      </Stack>
    </Paper>
  );
}

function IntegrationsTab({ version }) {
  const [data, setData] = useState(null);
  const [message, setMessage] = useState("");

  const load = useCallback(() => {
    getIntegrations().then(setData).catch(() => {});
  }, []);
  useEffect(() => {
    load();
  }, [load, version]);

  return (
    <Stack spacing={2}>
      {message && <Alert severity="info" onClose={() => setMessage("")}>{message}</Alert>}

      <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
        <Typography sx={{ fontSize: 11, fontWeight: 800, letterSpacing: 1, color: "text.secondary", mb: 1.5 }}>
          MESSAGING &amp; AI — reused, not reconfigured
        </Typography>
        <Stack direction="row" spacing={3} flexWrap="wrap" useFlexGap>
          <Box>
            <Chip size="small" label={`WhatsApp ${data?.whatsapp?.status || "…"}`} color={data?.whatsapp?.status === "CONNECTED" ? "success" : "default"} />
            <Typography sx={{ fontSize: 12, color: "text.secondary", mt: 0.5 }}>{data?.whatsapp?.detail}</Typography>
          </Box>
          <Box>
            <Chip size="small" label={`${data?.ai?.provider || "AI"} ${data?.ai?.status || "…"}`} color={data?.ai?.status === "CONNECTED" ? "success" : "default"} />
            <Typography sx={{ fontSize: 12, color: "text.secondary", mt: 0.5 }}>
              {data?.ai?.model} — {data?.ai?.detail}
            </Typography>
          </Box>
          <Box>
            <Chip size="small" color="warning" label={`PROVIDER ${data?.provider?.provider?.toUpperCase() || "TEST"}`} />
            <Typography sx={{ fontSize: 12, color: "text.secondary", mt: 0.5 }}>
              Audio path: {data?.provider?.server_audio ? "server" : "browser (test mode)"}
            </Typography>
          </Box>
        </Stack>
      </Paper>

      {(data?.gateways?.length > 0 || data?.asterisk?.length > 0 || data?.exotel?.length > 0) && (
        <Paper elevation={0} sx={{ border: "1px solid", borderColor: "divider", borderRadius: 2, overflowX: "auto" }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                {["Name", "Type", "SIM", "Signal", "Network", "SIP", "Status", ""].map((head) => (
                  <TableCell key={head} sx={{ fontWeight: 700, fontSize: 12 }}>{head}</TableCell>
                ))}
              </TableRow>
            </TableHead>
            <TableBody>
              {[...(data?.gateways || []), ...(data?.asterisk || []), ...(data?.exotel || [])].map((row) => {
                const t = row.telemetry || {};
                return (
                  <TableRow key={row.id}>
                    <TableCell sx={{ fontSize: 12 }}>{row.name}</TableCell>
                    <TableCell sx={{ fontSize: 12 }}>
                      {row.kind === "gateway" ? "SIM Gateway" : row.kind === "exotel" ? "Exotel SIP (inbound)" : "Asterisk"}
                    </TableCell>
                    <TableCell sx={{ fontSize: 12 }}>{t.sim_present == null ? "—" : t.sim_present ? "Present" : "Absent"}</TableCell>
                    <TableCell sx={{ fontSize: 12 }}>{t.signal_dbm != null ? `${t.signal_dbm} dBm` : "—"}</TableCell>
                    <TableCell sx={{ fontSize: 12 }}>{t.network_type || "—"}</TableCell>
                    <TableCell sx={{ fontSize: 12 }}>{t.sip_state || "—"}</TableCell>
                    <TableCell sx={{ fontSize: 12 }}>
                      <Chip size="small" label={row.status} color={row.status === "CONNECTED" ? "success" : row.status === "ERROR" ? "error" : "default"} />
                    </TableCell>
                    <TableCell>
                      <Stack direction="row" spacing={0.5}>
                        <Button size="small" onClick={async () => setMessage((await testIntegration(row.id)).detail)}>
                          Test
                        </Button>
                        <Button size="small" color="error" onClick={async () => { await deleteIntegration(row.id); load(); }}>
                          Delete
                        </Button>
                      </Stack>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </Paper>
      )}

      <IntegrationForm
        title="ADD SIM GATEWAY"
        note="The Android SIM Gateway is a separate device in the office — not the staff phone. Staff never need the SIM."
        blank={GATEWAY_BLANK}
        onSave={async (form) => { await saveGateway(form); load(); }}
        fields={[
          { key: "name", label: "Gateway Name *", required: true },
          { key: "gateway_id", label: "Gateway ID *", required: true },
          { key: "host", label: "Gateway IP / Host *", required: true },
          { key: "port", label: "Gateway Port *", required: true, number: true },
          { key: "api_username", label: "Gateway API Username *", required: true },
          { key: "api_password", label: "Gateway API Password *", required: true, secret: true },
          { key: "sip_username", label: "SIP Username *", required: true },
          { key: "sip_password", label: "SIP Password *", required: true, secret: true },
          { key: "sip_server", label: "SIP Server *", required: true },
          { key: "sip_port", label: "SIP Port *", required: true, number: true },
          { key: "protocol", label: "Protocol *", options: ["udp", "tcp", "tls"] },
          { key: "notes", label: "Network / Transport Notes" },
        ]}
      />

      <IntegrationForm
        title="EXOTEL SIP TRUNK — INBOUND ONLY"
        note="Exotel is another SIP trunk into the same Asterisk, so nothing in the calling module changes. There is deliberately no outbound setting: this cannot originate a billable call."
        blank={EXOTEL_BLANK}
        onSave={async (form) => { await saveExotel(form); load(); }}
        fields={[
          { key: "name", label: "Name *", required: true },
          { key: "exophone", label: "Exophone (the number customers dial) *", required: true },
          { key: "sip_domain", label: "Exotel SIP domain *", required: true },
          { key: "subdomain", label: "API subdomain" },
          { key: "account_sid", label: "Account SID" },
          { key: "api_key", label: "API Key", secret: true },
          { key: "api_token", label: "API Token", secret: true },
          { key: "allowed_ips", label: "Allowed Exotel IPs (comma separated)" },
        ]}
      />

      <IntegrationForm
        title="ASTERISK CONNECTION"
        note="Configured here, never hard-coded. The calling logic talks to a CallProvider, so only the transport changes when this is enabled."
        blank={ASTERISK_BLANK}
        onSave={async (form) => { await saveAsterisk(form); load(); }}
        fields={[
          { key: "name", label: "Asterisk Name *", required: true },
          { key: "host", label: "Asterisk Host/IP *", required: true },
          { key: "ari_port", label: "ARI Port *", required: true, number: true },
          { key: "ari_username", label: "ARI Username *", required: true },
          { key: "ari_password", label: "ARI Password *", required: true, secret: true },
          { key: "ami_host", label: "AMI Host/IP" },
          { key: "ami_port", label: "AMI Port", number: true },
          { key: "ami_username", label: "AMI Username" },
          { key: "ami_password", label: "AMI Password", secret: true },
          { key: "sip_transport", label: "SIP Transport *", options: ["udp", "tcp", "tls"] },
          { key: "sip_domain", label: "SIP Domain" },
          { key: "rtp_port_range", label: "RTP Port Range" },
          { key: "external_host", label: "External Host (NAT)" },
          { key: "internal_network", label: "Internal Network" },
        ]}
      />
    </Stack>
  );
}

// ── Agents tab ────────────────────────────────────────────────────────────────

function AgentsTab() {
  const [data, setData] = useState(null);
  const [form, setForm] = useState(null);
  const [saved, setSaved] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    getAgent().then((value) => {
      setData(value);
      setForm(value.agent);
    });
  }, []);

  if (!form) return <CircularProgress size={22} />;
  const set = (key) => (event) => setForm((f) => ({ ...f, [key]: event.target.value }));

  const toggleTool = (tool) =>
    setForm((f) => ({
      ...f,
      enabled_tools: f.enabled_tools.includes(tool)
        ? f.enabled_tools.filter((t) => t !== tool)
        : [...f.enabled_tools, tool],
    }));

  return (
    <Stack spacing={2}>
      <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
        <Typography sx={{ fontWeight: 700, fontSize: 14, mb: 1.5 }}>Voice agent</Typography>
        <Box sx={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 1.5 }}>
          <TextField size="small" label="Agent name" value={form.name} onChange={set("name")} />
          <TextField
            size="small"
            label="Opening language (BCP-47)"
            value={form.language}
            onChange={set("language")}
            helperText="Only the language the FIRST utterance is heard in"
          />
          <TextField size="small" label="Max tool rounds per turn" type="number" value={form.max_tool_rounds} onChange={set("max_tool_rounds")} />
          <TextField size="small" label="Business hours (blank = always)" value={form.business_hours} onChange={set("business_hours")} />
        </Box>
        <TextField size="small" fullWidth sx={{ mt: 1.5 }} label="Greeting" value={form.greeting} onChange={set("greeting")} />
        <TextField
          size="small" fullWidth multiline minRows={3} sx={{ mt: 1.5 }}
          label="Voice channel instructions"
          helperText="Business knowledge comes from the existing brain (Knowledge → Brain Map). This is only how the agent behaves on a phone call."
          value={form.instructions} onChange={set("instructions")}
        />
        <FormControlLabel
          sx={{ mt: 1 }}
          control={
            <Switch
              checked={!!form.escalate_on_request}
              onChange={(e) => setForm((f) => ({ ...f, escalate_on_request: e.target.checked }))}
            />
          }
          label="Ring staff automatically when the AI asks for a human"
        />
        <Alert severity="info" sx={{ mt: 2, fontSize: 13 }}>
          <strong>Indian languages are automatic.</strong> The caller's language is
          detected from what they say by the same service the WhatsApp bot uses
          (<code>services/language.py</code>, all 22 scheduled languages), and the
          reply-language rule is the one you edit in{" "}
          <strong>Knowledge → Brain Map → Core Rules → Reply language</strong>.
          Nothing to configure here — the field above only sets the language the
          <em> first</em> sentence is listened for, because speech recognition has
          to be given one language before anyone has spoken.
        </Alert>
      </Paper>

      <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
        <Typography sx={{ fontWeight: 700, fontSize: 14 }}>Enabled tools</Typography>
        <Typography sx={{ fontSize: 12, color: "text.secondary", mb: 1.5 }}>
          Every tool calls an existing service. <code>create_order</code> is off by
          default — it places a real, billable order through the same order service
          the chat bot uses.
        </Typography>
        <Stack spacing={0.5}>
          {(data.all_tools || []).map((tool) => (
            <FormControlLabel
              key={tool}
              control={<Switch size="small" checked={form.enabled_tools.includes(tool)} onChange={() => toggleTool(tool)} />}
              label={
                <Tooltip title={data.tool_descriptions[tool] || ""}>
                  <span style={{ fontFamily: "monospace", fontSize: 13 }}>
                    {tool}
                    {tool === "create_order" && " ⚠"}
                  </span>
                </Tooltip>
              }
            />
          ))}
        </Stack>
      </Paper>

      {error && <Alert severity="error">{error}</Alert>}
      {saved && <Alert severity="success">{saved}</Alert>}
      <Box>
        <Button
          variant="contained"
          onClick={async () => {
            setError("");
            setSaved("");
            try {
              setForm(await saveAgent(form));
              setSaved("Saved.");
            } catch (err) {
              setError(err?.response?.data?.detail || "Save failed.");
            }
          }}
        >
          Save agent
        </Button>
      </Box>
    </Stack>
  );
}

// ── Settings tab: measured latency ────────────────────────────────────────────

function SettingsTab({ version }) {
  const [days, setDays] = useState(7);
  const [data, setData] = useState(null);

  useEffect(() => {
    getLatency(days).then(setData).catch(() => {});
  }, [days, version]);

  return (
    <Stack spacing={2}>
      <Paper elevation={0} sx={{ p: 2, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
        <Stack direction="row" spacing={2} alignItems="center" sx={{ mb: 2 }}>
          <Typography sx={{ fontWeight: 700, fontSize: 14 }}>Latency</Typography>
          <FormControl size="small" sx={{ minWidth: 120 }}>
            <InputLabel>Window</InputLabel>
            <Select label="Window" value={days} onChange={(e) => setDays(e.target.value)}>
              {[1, 7, 30, 90].map((value) => (
                <MenuItem key={value} value={value}>{value} days</MenuItem>
              ))}
            </Select>
          </FormControl>
          <Typography sx={{ fontSize: 12, color: "text.secondary" }}>
            Measured only. A stage with no samples shows “—”, never a plausible number.
          </Typography>
        </Stack>

        {[
          ["AI response", data?.ai_response],
          ["Courier tracking (Delhivery + Ekart)", data?.courier],
          ["WhatsApp shop_now send", data?.whatsapp],
        ].map(([label, stats]) => (
          <Box key={label} sx={{ mb: 2 }}>
            <Typography sx={{ fontSize: 12, fontWeight: 700, mb: 0.5 }}>
              {label} <span style={{ opacity: 0.6, fontWeight: 400 }}>({stats?.samples ?? 0} samples)</span>
            </Typography>
            <Stack direction="row" spacing={3} flexWrap="wrap" useFlexGap>
              <Stat label="P50" value={stats?.p50} />
              <Stat label="P95" value={stats?.p95} />
              <Stat label="P99" value={stats?.p99} />
              <Stat label="AVG" value={stats?.avg} />
              <Stat label="MAX" value={stats?.max} />
            </Stack>
          </Box>
        ))}

        <Divider sx={{ my: 2 }} />
        <Typography sx={{ fontSize: 12, fontWeight: 700, mb: 1 }}>Per tool</Typography>
        <Table size="small">
          <TableHead>
            <TableRow>
              {["Tool", "Samples", "P50", "P95", "P99", "Max"].map((head) => (
                <TableCell key={head} sx={{ fontWeight: 700, fontSize: 12 }}>{head}</TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {Object.entries(data?.tools || {}).map(([tool, stats]) => (
              <TableRow key={tool}>
                <TableCell sx={{ fontFamily: "monospace", fontSize: 12 }}>{tool}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{stats.samples}</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{stats.p50} ms</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{stats.p95} ms</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{stats.p99} ms</TableCell>
                <TableCell sx={{ fontSize: 12 }}>{stats.max} ms</TableCell>
              </TableRow>
            ))}
            {Object.keys(data?.tools || {}).length === 0 && (
              <TableRow>
                <TableCell colSpan={6} sx={{ textAlign: "center", py: 2, color: "text.secondary" }}>
                  No measurements yet — make a test call.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </Paper>
    </Stack>
  );
}

// ── Page ──────────────────────────────────────────────────────────────────────

const TABS = ["Live", "History", "Integrations", "Agents", "Settings"];

export default function CallingPage() {
  const deviceId = useDeviceId();
  const { user } = useUser();
  const [tab, setTab] = useState(0);
  const [live, setLive] = useState(null);
  const [available, setAvailable] = useState(true);
  // Real call audio goes to a softphone (Linphone/Zoiper), not the browser — see
  // services/calling/asterisk.py. This is the extension Asterisk dials.
  const [sipExt, setSipExt] = useState(() => {
    try {
      return localStorage.getItem("fol_calling_sip_ext") || "";
    } catch {
      return "";
    }
  });
  const [openCall, setOpenCall] = useState(
    () => new URLSearchParams(window.location.search).get("call") || null,
  );
  const [pendingAction, setPendingAction] = useState(null);
  const availableRef = useRef(true);
  const sipExtRef = useRef("");
  availableRef.current = available;
  sipExtRef.current = sipExt;

  const reload = useCallback(() => {
    getLive().then(setLive).catch(() => {});
  }, []);

  const version = useCallingLive(reload);

  // ── Browser softphone ──────────────────────────────────────────────────────
  // Registers to Asterisk over SIP/WSS so real call audio arrives in this tab.
  // Silently inert until an admin has configured WebRTC and this staff member has
  // set an extension, so nothing here affects test mode.
  const [phone, setPhone] = useState({ state: "idle", detail: "" });
  // Asked for ONCE, from a real tap. Until this is done a call can ring with no
  // sound and no notification, which is indistinguishable from a broken install.
  const [perms, setPerms] = useState(null);
  useEffect(() => {
    let live = true;
    const off = softphone.onSoftphone((e) => {
      if (!live) return;
      if (e.type === "connected") setPhone({ state: "registered", detail: "" });
      else if (e.type === "error") setPhone({ state: "error", detail: e.detail });
      else if (e.type === "audio_blocked")
        setPhone({ state: "registered", detail: "Tap anywhere to allow audio" });
    });
    getWebrtcCredentials()
      .then((creds) => {
        if (!live) return;
        if (!creds.configured) {
          setPhone({ state: "off", detail: creds.reason || "" });
          return;
        }
        setPhone({ state: "connecting", detail: "" });
        return softphone.connect(creds);
      })
      .catch(() => live && setPhone({ state: "off", detail: "" }));
    // Safari blocks playback until a gesture; arm it on the first click anywhere.
    const prime = async () => {
      softphone.primeAudio();
      // Both permissions ride on this same gesture — iOS rejects either one
      // requested outside a user interaction, silently.
      setPerms(await grantAll());
      try {
        await registerChatNotificationWorker();
        await ensureChatPushSubscription({ prompt: false });
      } catch {
        /* push is a bonus; the in-tab ring still works without it */
      }
    };
    window.addEventListener("pointerdown", prime, { once: true });
    return () => {
      live = false;
      off();
      window.removeEventListener("pointerdown", prime);
      softphone.disconnect();
    };
  }, [sipExt]);

  useEffect(() => {
    reload();
  }, [reload]);

  // Presence. Register once, then heartbeat — a browser that closes stops
  // heartbeating and drops out of the ring list on the server's own timer, so a
  // crashed tab can never swallow a call.
  const staffName = user?.fullName || user?.primaryEmailAddress?.emailAddress || "";
  useEffect(() => {
    const payload = () => ({
      device_id: deviceId,
      device_type: "web",
      platform: navigator.userAgent.slice(0, 110),
      staff_name: staffName,
      status: availableRef.current ? "AVAILABLE" : "ONLINE",
      sip_extension: sipExtRef.current,
    });
    registerDevice(payload()).catch(() => {});
    const timer = setInterval(() => heartbeat(payload()).catch(() => {}), HEARTBEAT_MS);
    const leave = () => unregisterDevice(deviceId).catch(() => {});
    window.addEventListener("pagehide", leave);
    return () => {
      clearInterval(timer);
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, [deviceId, staffName]);

  useEffect(() => {
    heartbeat({
      device_id: deviceId,
      device_type: "web",
      staff_name: staffName,
      status: available ? "AVAILABLE" : "ONLINE",
      sip_extension: sipExt,
    }).catch(() => {});
    try {
      localStorage.setItem("fol_calling_sip_ext", sipExt);
    } catch {
      /* private mode — the extension just won't persist */
    }
  }, [available, deviceId, staffName, sipExt]);

  // The service worker forwards Accept/Decline pressed on the notification itself.
  useEffect(() => {
    const onMessage = (event) => {
      const data = event.data || {};
      if (data.type !== "call_action") return;
      setTab(0);
      setPendingAction({ action: data.action, callId: data.call_id });
    };
    navigator.serviceWorker?.addEventListener("message", onMessage);
    // Same thing when the app was launched cold by tapping the notification.
    const params = new URLSearchParams(window.location.search);
    if (params.get("call_action")) {
      setPendingAction({ action: params.get("call_action"), callId: params.get("call") });
    }
    return () => navigator.serviceWorker?.removeEventListener("message", onMessage);
  }, []);

  useEffect(() => () => releaseMic(), []);

  // ?call=<id> opens a call straight from a link — this app has no router, so a
  // query parameter is how every other page deep-links (see chat's ?chat_session=).
  useEffect(() => {
    if (openCall) setTab(1);
  }, [openCall]);

  return (
    <Box sx={{ width: "100%", minWidth: 0 }}>
      <Stack direction="row" spacing={1.5} alignItems="center" sx={{ mb: 1.5, flexWrap: "wrap" }}>
        <Typography sx={{ fontWeight: 800, fontSize: 20 }}>📞 Calling</Typography>
        {live?.test_mode && (
          <Chip color="warning" label="TEST MODE — simulated calls, no SIM" sx={{ fontWeight: 700 }} />
        )}
        <Box sx={{ flexGrow: 1 }} />
        {phone.state !== "off" && (
          <Tooltip title={phone.detail || "Real call audio arrives in this tab"}>
            <Chip
              size="small"
              variant={phone.state === "registered" ? "filled" : "outlined"}
              color={phone.state === "registered" ? "success" : phone.state === "error" ? "error" : "default"}
              label={
                phone.state === "registered" ? "SOFTPHONE READY"
                : phone.state === "connecting" ? "SOFTPHONE…"
                : "SOFTPHONE OFFLINE"
              }
            />
          </Tooltip>
        )}
        <Typography
          sx={{ fontSize: 11, color: "text.secondary", fontFamily: "monospace", display: { xs: "none", sm: "block" } }}
        >
          device {deviceId}
        </Typography>
      </Stack>

      {perms && !perms.ready && (
        <Alert
          severity={perms.iosNeedsHomeScreen ? "warning" : "info"}
          sx={{ mb: 2 }}
          action={
            !perms.iosNeedsHomeScreen && (
              <Button size="small" onClick={async () => setPerms(await grantAll())}>
                Allow
              </Button>
            )
          }
        >
          {perms.iosNeedsHomeScreen ? (
            <>
              <strong>Add this app to your Home Screen first.</strong> Tap Share → Add to
              Home Screen, then open it from the icon. iOS only allows a microphone and
              call notifications for an installed app.
            </>
          ) : (
            <>
              <strong>One tap to finish setup.</strong> Calls need the microphone and
              notifications. You will only be asked once
              {perms.micError ? ` — ${perms.micError}` : "."}
            </>
          )}
        </Alert>
      )}

      <Tabs
        value={tab}
        onChange={(_, value) => setTab(value)}
        variant="scrollable"
        scrollButtons="auto"
        allowScrollButtonsMobile
        sx={{ mb: 2, minHeight: 38 }}
      >
        {TABS.map((label) => (
          <Tab key={label} label={label} sx={{ minHeight: 38, fontSize: 13, textTransform: "none" }} />
        ))}
      </Tabs>

      {tab === 0 && (
        <LiveTab
          live={live}
          deviceId={deviceId}
          version={version}
          reload={reload}
          available={available}
          setAvailable={setAvailable}
          sipExt={sipExt}
          setSipExt={setSipExt}
          pendingAction={pendingAction}
          onActionHandled={() => setPendingAction(null)}
          phone={phone}
        />
      )}
      {tab === 1 && <HistoryTab version={version} openCall={openCall} setOpenCall={setOpenCall} />}
      {tab === 2 && <IntegrationsTab version={version} />}
      {tab === 3 && <AgentsTab />}
      {tab === 4 && <SettingsTab version={version} />}
    </Box>
  );
}
