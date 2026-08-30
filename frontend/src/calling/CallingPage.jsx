// src/calling/CallingPage.jsx
// The Calling module's screen: Live · History · Integrations · Agents · Settings.
//
// ROUTING NOTE. This app has no react-router — App.jsx switches on an `activePage`
// string and pages deep-link with a query parameter (see chat's ?chat_session=).
// So the spec's `/calling/calls/:id` is `?page=calling&call=<id>` here, which is
// this codebase's own convention rather than a router bolted on for one page.
//
// A separate top-level module by construction: nothing here imports from ../chat.
//
// THEMING. Everything below renders inside one local ThemeProvider, the same
// convention marketing and reels use, so the module follows the app's light/dark
// toggle instead of sitting in permanent daylight on a dark shell.
//
// RINGING lives in IncomingCallBar, mounted sitewide by App.jsx — not here. This
// page is where a call is worked, not where it is answered.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert, Box, Button, ButtonBase, Chip, CircularProgress, Dialog, DialogContent,
  DialogTitle, Divider, FormControl, FormControlLabel, IconButton, InputLabel,
  MenuItem, Paper, Select, Stack, Switch, Table, TableBody, TableCell, TableHead,
  TableRow, TextField, ThemeProvider, Tooltip, Typography, useMediaQuery, useTheme,
} from "@mui/material";
import {
  Close as CloseIcon,
  GraphicEq as LiveIcon,
  History as HistoryIcon,
  Hub as HubIcon,
  PhoneInTalk as PhoneIcon,
  SmartToy as AgentIcon,
  Speed as SpeedIcon,
} from "@mui/icons-material";
import { useUser } from "@clerk/clerk-react";

import LiveCallPanel from "./LiveCallPanel";
import * as softphone from "./softphone";
import { grantAll, releaseMic } from "./permissions";
import useCallingLive from "./useCallingLive";
import useCallingDevice from "./useCallingDevice";
import { useThemeController } from "../dashboard/theme";
import { callTokens, makeCallingTheme } from "./callingTheme";
import {
  deleteIntegration, getAgent, getCall, getIntegrations, getLatency, getLive,
  getRecordingBlobUrl, listCalls, saveAgent, simulateInbound,
  saveAsterisk, saveExotel, saveGateway, startTestCall, testIntegration,
} from "./callingApi";

// ── Shared bits of chrome ─────────────────────────────────────────────────────

function Card({ children, t, sx, pad = 2.25 }) {
  return (
    <Paper
      elevation={0}
      sx={{
        p: { xs: 1.75, sm: pad },
        bgcolor: t.card,
        border: "1px solid",
        borderColor: t.border,
        borderRadius: 3,
        ...sx,
      }}
    >
      {children}
    </Paper>
  );
}

function Label({ children, t, sx }) {
  return (
    <Typography sx={{ fontSize: 10.5, fontWeight: 800, letterSpacing: 1.1, color: t.faint, ...sx }}>
      {children}
    </Typography>
  );
}

function Stat({ label, value, unit = "ms", t }) {
  return (
    <Box sx={{ minWidth: 92 }}>
      <Typography sx={{ fontSize: 10, letterSpacing: 0.8, color: t.faint, fontWeight: 800 }}>
        {label}
      </Typography>
      <Typography sx={{ fontSize: 17, fontWeight: 750, color: t.text, overflowWrap: "anywhere" }}>
        {value === null || value === undefined ? "—" : `${value}${unit ? ` ${unit}` : ""}`}
      </Typography>
    </Box>
  );
}

// ── Telephony connection panel ────────────────────────────────────────────────

function TelephonyPanel({ live, t }) {
  const gateways = live?.telephony?.gateways || [];
  const asterisk = live?.telephony?.asterisk || [];
  const testMode = live?.test_mode;

  return (
    <Card t={t}>
      <Label t={t} sx={{ mb: 1.5 }}>TELEPHONY CONNECTION</Label>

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
          const tele = gateway.telemetry || {};
          return (
            <Box key={gateway.id} sx={{ display: "flex", gap: 1, flexWrap: "wrap", alignItems: "center" }}>
              <Typography sx={{ fontWeight: 700, fontSize: 14, color: t.text }}>{gateway.name}</Typography>
              <Chip size="small" label={gateway.status} color={gateway.status === "CONNECTED" ? "success" : "default"} />
              <Chip size="small" variant="outlined" label={`SIM ${tele.sim_present ? "PRESENT" : "—"}`} />
              <Chip size="small" variant="outlined" label={tele.operator || "operator —"} />
              <Chip size="small" variant="outlined" label={tele.network_type || "network —"} />
              <Chip size="small" variant="outlined" label={tele.signal_dbm != null ? `${tele.signal_dbm} dBm` : "signal —"} />
              <Chip size="small" variant="outlined" label={`SIP ${tele.sip_state || "—"}`} />
              <Typography sx={{ fontSize: 12, color: t.sub }}>
                last heartbeat {gateway.last_seen ? new Date(gateway.last_seen).toLocaleTimeString() : "never"}
              </Typography>
            </Box>
          );
        })}
        {asterisk.map((box) => (
          <Box key={box.id} sx={{ display: "flex", gap: 1.5, alignItems: "center", flexWrap: "wrap" }}>
            <Typography sx={{ fontWeight: 700, fontSize: 14, color: t.text }}>{box.name}</Typography>
            <Chip size="small" label={`Asterisk ${box.status}`} />
            <Typography sx={{ fontSize: 12, color: t.sub, fontFamily: "monospace" }}>
              {box.config?.host}:{box.config?.ari_port}
            </Typography>
          </Box>
        ))}
      </Stack>
    </Card>
  );
}

// ── Live tab ──────────────────────────────────────────────────────────────────

function LiveTab({ live, version, reload, available, setAvailable, phone, t }) {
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
      <TelephonyPanel live={live} t={t} />

      <Card t={t}>
        <Box
          sx={{
            display: "flex", gap: 1.5, alignItems: { xs: "stretch", md: "center" },
            flexDirection: { xs: "column", md: "row" }, flexWrap: "wrap",
          }}
        >
          <Box
            sx={{
              display: "flex", alignItems: "center", gap: 1.25, px: 1.5, py: 1,
              borderRadius: 2, bgcolor: available ? t.okSoft : t.cardAlt,
              border: "1px solid", borderColor: available ? `${t.ok}55` : t.border,
            }}
          >
            <Switch checked={available} onChange={(e) => setAvailable(e.target.checked)} size="small" />
            <Box>
              <Typography sx={{ fontSize: 13, fontWeight: 750, color: available ? t.ok : t.sub }}>
                {available ? "Available" : "Online, not accepting"}
              </Typography>
              <Typography sx={{ fontSize: 11, color: t.faint }}>
                {available ? "This device will ring" : "Calls ring elsewhere"}
              </Typography>
            </Box>
          </Box>

          <Chip
            size="small"
            variant="outlined"
            label={
              phone?.extension
                ? `Extension ${phone.extension}`
                : phone?.state === "off"
                  ? "No softphone"
                  : "Assigning extension…"
            }
            sx={{ fontFamily: "monospace", alignSelf: "center" }}
          />

          <Box sx={{ flexGrow: 1 }} />

          <FormControl size="small" sx={{ minWidth: { xs: "100%", sm: 230 } }}>
            <InputLabel>Test caller</InputLabel>
            <Select value={scenario} label="Test caller" onChange={(e) => setScenario(e.target.value)}>
              {(live?.scenarios || []).map((option) => (
                <MenuItem key={option.id} value={option.id}>
                  {option.label}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <Button
            variant="contained"
            size="large"
            startIcon={<PhoneIcon />}
            onClick={start}
            disabled={starting || !live?.test_mode}
            sx={{ whiteSpace: "nowrap" }}
          >
            {starting ? "Starting…" : "Start test call"}
          </Button>
        </Box>
        <Typography sx={{ fontSize: 12, color: t.sub, mt: 1.25 }}>
          {(live?.scenarios || []).find((s) => s.id === scenario)?.hint}
        </Typography>
        {error && <Alert severity="error" sx={{ mt: 1.5 }}>{error}</Alert>}

        {hasAsterisk && (
          <>
            <Divider sx={{ my: 2, borderColor: t.border }} />
            <Label t={t} sx={{ mb: 1 }}>REAL CALL THROUGH ASTERISK</Label>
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
                Place real call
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
                Call in as customer
              </Button>
              {phone.state !== "registered" && (
                <Alert severity="warning" sx={{ fontSize: 12, py: 0, width: "100%" }}>
                  <strong>Softphone {phone.state}.</strong>{" "}
                  {phone.detail || "Dialling out needs it registered — reload the page and allow the microphone."}
                </Alert>
              )}
              <Typography sx={{ fontSize: 12, color: t.sub, maxWidth: 460, pt: 0.5 }}>
                <strong>Place real call</strong> makes Asterisk ring you with a recorded caller —
                one device, no talking back. <strong>Call in as customer</strong> dials out from
                <em> this</em> browser, so open the app on a second device to answer as staff and you
                have a real two-way conversation. Both go through Asterisk exactly as a trunk call
                will — Stasis, customer lookup, ringing, recording, transcript. Only the last mile
                is simulated.
              </Typography>
            </Stack>
          </>
        )}
      </Card>

      {calls.length === 0 && (
        <Paper
          elevation={0}
          sx={{
            py: 6, px: 3, textAlign: "center", bgcolor: t.card,
            border: "1px dashed", borderColor: t.borderStrong, borderRadius: 3,
          }}
        >
          <PhoneIcon sx={{ fontSize: 34, color: t.faint, mb: 1 }} />
          <Typography sx={{ color: t.sub, fontWeight: 650 }}>No active calls.</Typography>
          <Typography sx={{ color: t.faint, fontSize: 13, mt: 0.5 }}>
            Start a test call above, or wait for the phone to ring.
          </Typography>
        </Paper>
      )}

      {calls.map((call) => (
        <LiveCallPanel key={call.id} call={call} version={version} onChanged={reload} />
      ))}

      <Card t={t}>
        <Label t={t} sx={{ mb: 1.25 }}>STAFF DEVICES</Label>
        <Stack spacing={0.75}>
          {(live?.devices || []).map((device) => (
            <Box key={device.device_id} sx={{ display: "flex", gap: 1.25, alignItems: "center", flexWrap: "wrap" }}>
              <Chip
                size="small"
                label={device.status}
                color={device.status === "AVAILABLE" ? "success" : device.status === "BUSY" ? "warning" : "default"}
              />
              <Typography sx={{ fontSize: 13, color: t.text }}>{device.staff_name || device.staff_id}</Typography>
              <Typography sx={{ fontSize: 11.5, color: t.faint, fontFamily: "monospace" }}>
                {device.device_type} · {device.device_id}
              </Typography>
            </Box>
          ))}
          {(live?.devices || []).length === 0 && (
            <Typography sx={{ fontSize: 13, color: t.sub }}>No devices registered.</Typography>
          )}
        </Stack>
      </Card>
    </Stack>
  );
}

// ── Recording player ──────────────────────────────────────────────────────────

const SPEEDS = [1, 1.25, 1.5, 1.75, 2];

/**
 * Playback for one call recording.
 *
 * TWO REASONS THIS IS NOT A BARE <audio>.
 *   • Speed. Reviewing a six-minute call at 1× is the slowest possible way to do
 *     it, and no browser exposes a rate control in its default player. The chips
 *     set playbackRate, which is also re-applied on loadedmetadata because some
 *     engines reset the rate when a new source finishes loading.
 *   • Honesty about the wait. The file cannot stream: it is behind the bearer
 *     token, so it arrives as one authenticated blob. Showing the transferred
 *     bytes means a slow recording looks slow rather than broken.
 */
function RecordingPlayer({ callId, t }) {
  const [url, setUrl] = useState("");
  const [loaded, setLoaded] = useState(0);
  const [failed, setFailed] = useState("");
  const [rate, setRate] = useState(1);
  const audioRef = useRef(null);

  useEffect(() => {
    let dead = false;
    let made = "";
    setUrl("");
    setFailed("");
    getRecordingBlobUrl(callId, (bytes) => !dead && setLoaded(bytes))
      .then((value) => {
        made = value;
        if (dead) URL.revokeObjectURL(value);
        else setUrl(value);
      })
      // 410 is the server telling us the row survived but the file did not, which
      // is a different problem from a failed request and must not read as one.
      .catch((err) => !dead && setFailed(
        err?.response?.status === 410
          ? "This call's audio is no longer on the server."
          : "The recording could not be fetched.",
      ));
    return () => {
      dead = true;
      if (made) URL.revokeObjectURL(made);
    };
  }, [callId]);

  useEffect(() => {
    if (audioRef.current) audioRef.current.playbackRate = rate;
  }, [rate, url]);

  if (failed) return <Alert severity="warning">{failed}</Alert>;
  if (!url) {
    return (
      <Stack direction="row" spacing={1.25} alignItems="center">
        <CircularProgress size={16} />
        <Typography sx={{ fontSize: 12.5, color: t.sub }}>
          Fetching the recording{loaded ? ` — ${Math.round(loaded / 1024)} kB` : ""}…
        </Typography>
      </Stack>
    );
  }

  return (
    <Box>
      {/* The server converts WebM to AAC on upload, so this plays on iOS too. */}
      <audio
        ref={audioRef}
        controls
        src={url}
        onLoadedMetadata={(e) => {
          e.currentTarget.playbackRate = rate;
        }}
        // colorScheme is what makes Chrome paint its OWN transport dark; without
        // it a white player sits in the middle of a dark dialog.
        style={{ width: "100%", colorScheme: t.scheme }}
      />
      <Stack direction="row" spacing={0.75} alignItems="center" sx={{ mt: 1, flexWrap: "wrap" }} useFlexGap>
        <SpeedIcon sx={{ fontSize: 16, color: t.faint }} />
        {SPEEDS.map((value) => (
          <Chip
            key={value}
            size="small"
            label={`${value}×`}
            onClick={() => setRate(value)}
            variant={rate === value ? "filled" : "outlined"}
            color={rate === value ? "primary" : "default"}
          />
        ))}
      </Stack>
    </Box>
  );
}

// ── Call detail ───────────────────────────────────────────────────────────────

function CallDetailDialog({ callId, onClose, t }) {
  const [detail, setDetail] = useState(null);
  // A call record is mostly transcript, so on a phone it wants the whole screen.
  const phone = useMediaQuery(useTheme().breakpoints.down("sm"));

  useEffect(() => {
    let dead = false;
    setDetail(null);
    if (!callId) return undefined;
    getCall(callId).then((data) => !dead && setDetail(data)).catch(() => {});
    return () => {
      dead = true;
    };
  }, [callId]);

  const call = detail?.call;

  return (
    <Dialog
      open={!!callId}
      onClose={onClose}
      maxWidth="md"
      fullWidth
      fullScreen={phone}
      PaperProps={{ sx: { bgcolor: t.card, backgroundImage: "none", borderRadius: phone ? 0 : 3 } }}
    >
      <DialogTitle
        sx={{
          fontSize: 16, fontWeight: 800, display: "flex", alignItems: "center", gap: 1,
          position: "sticky", top: 0, zIndex: 2, bgcolor: t.card,
          borderBottom: "1px solid", borderColor: t.border,
        }}
      >
        <Box sx={{ minWidth: 0, flexGrow: 1 }}>
          Call #{callId?.slice(0, 8)}
          {call?.mode === "test" && <Chip size="small" color="warning" label="TEST" sx={{ ml: 1 }} />}
        </Box>
        {/* A full-screen dialog on a phone has no backdrop to tap, so without this
            button there is literally no way out of it. */}
        <IconButton aria-label="Close" onClick={onClose} edge="end" sx={{ color: t.sub }}>
          <CloseIcon />
        </IconButton>
      </DialogTitle>
      <DialogContent dividers sx={{ px: { xs: 1.75, sm: 3 }, borderColor: t.border }}>
        {!detail && <CircularProgress size={22} />}
        {detail && (
          <Stack spacing={2.5}>
            <Box sx={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(132px, 1fr))", gap: 1.5 }}>
              <Stat t={t} label="STATUS" value={call.status} unit="" />
              <Stat t={t} label="CALLER" value={`+${call.caller_number}`} unit="" />
              <Stat t={t} label="CUSTOMER" value={call.customer_name || "unknown"} unit="" />
              <Stat t={t} label="DURATION" value={call.duration_sec} unit="s" />
              <Stat t={t} label="INTENT" value={call.intent || "—"} unit="" />
              <Stat t={t} label="OUTCOME" value={call.outcome || "—"} unit="" />
              <Stat t={t} label="ORDER" value={call.order_id || "—"} unit="" />
              <Stat t={t} label="LANGUAGE" value={call.language || "—"} unit="" />
              <Stat t={t} label="TAKEOVER" value={call.answered_by_name || "no"} unit="" />
            </Box>

            {call.summary && (
              <Alert severity="info" icon={false}>
                <strong>AI summary.</strong> {call.summary}
              </Alert>
            )}

            {detail.has_recording && (
              <Box>
                <Label t={t} sx={{ mb: 0.75 }}>RECORDING</Label>
                <RecordingPlayer callId={callId} t={t} />
              </Box>
            )}

            <Box>
              <Label t={t} sx={{ mb: 1 }}>TRANSCRIPT</Label>
              <Stack spacing={0.75}>
                {detail.transcript.map((line, index) => (
                  <Box
                    key={index}
                    sx={{
                      p: 1.25, borderRadius: 2,
                      bgcolor: line.speaker === "ai" ? t.bubbleAi : line.speaker === "staff" ? t.bubbleStaff : t.bubbleCustomer,
                    }}
                  >
                    <Typography sx={{ fontSize: 9.5, fontWeight: 800, letterSpacing: 0.9, color: t.faint }}>
                      {String(line.speaker || "").toUpperCase()}
                    </Typography>
                    <Typography sx={{ fontSize: 13.5, color: t.text }}>{line.text}</Typography>
                  </Box>
                ))}
                {detail.transcript.length === 0 && (
                  <Typography sx={{ fontSize: 13, color: t.sub }}>Nothing was said.</Typography>
                )}
              </Stack>
            </Box>

            <Box>
              <Label t={t} sx={{ mb: 0.75 }}>TIMELINE, TOOLS AND AUDIT</Label>
              <Box
                sx={{
                  p: 1.25, borderRadius: 2, bgcolor: t.cardAlt,
                  border: "1px solid", borderColor: t.border, overflowX: "auto",
                }}
              >
                {detail.events
                  .filter((e) => e.event_type !== "transcript")
                  .map((event) => (
                    <Typography key={event.id} sx={{ fontFamily: "monospace", fontSize: 11.5, color: t.sub, whiteSpace: "nowrap" }}>
                      {new Date(event.created_at).toLocaleTimeString()} · {event.event_type}
                      {event.text ? ` · ${event.text}` : ""}
                      {event.latency_ms != null ? ` · ${event.latency_ms} ms` : ""}
                    </Typography>
                  ))}
              </Box>
            </Box>

            <Box sx={{ pb: 1 }}>
              <Label t={t} sx={{ mb: 0.75 }}>MEASURED LATENCY</Label>
              <Stack direction="row" spacing={3} flexWrap="wrap" useFlexGap>
                <Stat t={t} label="AI P50" value={detail.latency.ai_response_ms.p50} />
                <Stat t={t} label="AI P95" value={detail.latency.ai_response_ms.p95} />
                <Stat t={t} label="AI MAX" value={detail.latency.ai_response_ms.max} />
                <Stat t={t} label="RING NOTIFY" value={detail.latency.stages.ring_notification_ms} />
                <Stat t={t} label="ANSWER SETUP" value={detail.latency.stages.answer_setup_ms} />
              </Stack>
            </Box>
          </Stack>
        )}
      </DialogContent>
    </Dialog>
  );
}

// ── History tab ───────────────────────────────────────────────────────────────

const HISTORY_COLUMNS = ["Call", "Phone", "Customer", "Started", "Duration", "Lang", "Handled", "Order", "Rec", "Outcome"];

function HistoryTab({ version, openCall, setOpenCall, t }) {
  const [filters, setFilters] = useState({
    date_from: "", date_to: "", phone: "", customer: "",
    handled_by: "", answered: "", outcome: "", mode: "",
  });
  const [calls, setCalls] = useState([]);
  const [loading, setLoading] = useState(false);
  // A ten-column table is unusable on a phone; the same rows become cards there.
  const compact = useMediaQuery(useTheme().breakpoints.down("md"));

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
      <Card t={t}>
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr 1fr", md: "repeat(auto-fit, minmax(140px, 1fr))" }, gap: 1.25 }}>
          <TextField size="small" type="date" label="From" InputLabelProps={{ shrink: true }} value={filters.date_from} onChange={set("date_from")} />
          <TextField size="small" type="date" label="To" InputLabelProps={{ shrink: true }} value={filters.date_to} onChange={set("date_to")} />
          <TextField size="small" label="Phone" value={filters.phone} onChange={set("phone")} />
          <TextField size="small" label="Customer" value={filters.customer} onChange={set("customer")} />
          <FormControl size="small">
            <InputLabel>Handled by</InputLabel>
            <Select label="Handled by" value={filters.handled_by} onChange={set("handled_by")}>
              <MenuItem value="">Any</MenuItem>
              <MenuItem value="ai">AI only</MenuItem>
              <MenuItem value="human">Human takeover</MenuItem>
            </Select>
          </FormControl>
          <FormControl size="small">
            <InputLabel>Answered</InputLabel>
            <Select label="Answered" value={filters.answered} onChange={set("answered")}>
              <MenuItem value="">Any</MenuItem>
              <MenuItem value="answered">Answered</MenuItem>
              <MenuItem value="missed">Missed / declined</MenuItem>
            </Select>
          </FormControl>
          <FormControl size="small">
            <InputLabel>Mode</InputLabel>
            <Select label="Mode" value={filters.mode} onChange={set("mode")}>
              <MenuItem value="">Any</MenuItem>
              <MenuItem value="test">Test</MenuItem>
              <MenuItem value="live">Live</MenuItem>
            </Select>
          </FormControl>
        </Box>
      </Card>

      {compact ? (
        <Stack spacing={1.25}>
          {calls.map((call) => (
            <ButtonBase
              key={call.id}
              onClick={() => setOpenCall(call.id)}
              sx={{
                display: "block", textAlign: "left", width: "100%", p: 1.75, borderRadius: 3,
                bgcolor: t.card, border: "1px solid", borderColor: t.border,
              }}
            >
              <Box sx={{ display: "flex", alignItems: "baseline", gap: 1 }}>
                <Typography sx={{ fontWeight: 750, fontSize: 15, color: t.text, minWidth: 0, flexGrow: 1 }} noWrap>
                  {call.customer_name || `+${call.caller_number}`}
                </Typography>
                <Typography sx={{ fontSize: 11.5, color: t.faint, whiteSpace: "nowrap" }}>
                  {new Date(call.created_at).toLocaleString()}
                </Typography>
              </Box>
              <Typography sx={{ fontSize: 12, color: t.sub, mb: 1 }}>
                {call.customer_name ? `+${call.caller_number} · ` : ""}#{call.id.slice(0, 8)}
              </Typography>
              <Stack direction="row" spacing={0.5} flexWrap="wrap" useFlexGap>
                <Chip size="small" label={call.outcome || call.status} />
                <Chip size="small" variant="outlined" label={call.answered_by_name ? `Human · ${call.answered_by_name}` : "AI"} />
                {call.duration_sec != null && <Chip size="small" variant="outlined" label={`${call.duration_sec}s`} />}
                {call.language && <Chip size="small" variant="outlined" label={call.language.toUpperCase()} />}
                {call.order_id && <Chip size="small" variant="outlined" label={call.order_id} />}
                {call.recording_path && <Chip size="small" color="primary" variant="outlined" label="REC" />}
                {call.mode === "test" && <Chip size="small" color="warning" variant="outlined" label="TEST" />}
              </Stack>
            </ButtonBase>
          ))}
          {calls.length === 0 && !loading && (
            <Card t={t} sx={{ textAlign: "center", color: t.sub }}>No calls match these filters.</Card>
          )}
        </Stack>
      ) : (
        <Paper elevation={0} sx={{ bgcolor: t.card, border: "1px solid", borderColor: t.border, borderRadius: 3, overflowX: "auto" }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                {HISTORY_COLUMNS.map((head) => (
                  <TableCell key={head} sx={{ fontWeight: 800, fontSize: 11, letterSpacing: 0.6, color: t.faint, borderColor: t.border }}>
                    {head.toUpperCase()}
                  </TableCell>
                ))}
              </TableRow>
            </TableHead>
            <TableBody>
              {calls.map((call) => (
                <TableRow key={call.id} hover sx={{ cursor: "pointer" }} onClick={() => setOpenCall(call.id)}>
                  <TableCell sx={{ fontFamily: "monospace", fontSize: 12, borderColor: t.border }}>
                    {call.id.slice(0, 8)}
                    {call.mode === "test" && <Chip size="small" label="TEST" sx={{ ml: 0.5, height: 16, fontSize: 9 }} />}
                  </TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>+{call.caller_number}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{call.customer_name || "—"}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{new Date(call.created_at).toLocaleString()}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{call.duration_sec != null ? `${call.duration_sec}s` : "—"}</TableCell>
                  <TableCell sx={{ fontSize: 12, textTransform: "uppercase", borderColor: t.border }}>{call.language || "—"}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{call.answered_by_name ? `Human · ${call.answered_by_name}` : "AI"}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{call.order_id || "—"}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{call.recording_path ? "✓" : "—"}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{call.outcome || call.status}</TableCell>
                </TableRow>
              ))}
              {calls.length === 0 && !loading && (
                <TableRow>
                  <TableCell colSpan={10} sx={{ textAlign: "center", py: 3, color: t.sub, borderColor: t.border }}>
                    No calls match these filters.
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </Paper>
      )}

      <CallDetailDialog callId={openCall} onClose={() => setOpenCall(null)} t={t} />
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

function IntegrationForm({ title, blank, fields, onSave, note, t }) {
  const [form, setForm] = useState(blank);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  const set = (key) => (event) =>
    setForm((f) => ({ ...f, [key]: event.target.type === "number" ? Number(event.target.value) : event.target.value }));

  return (
    <Card t={t}>
      <Typography sx={{ fontWeight: 750, fontSize: 14.5, mb: 0.5, color: t.text }}>{title}</Typography>
      {note && <Typography sx={{ fontSize: 12, color: t.sub, mb: 1.5 }}>{note}</Typography>}
      <Box sx={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 1.5 }}>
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
    </Card>
  );
}

function IntegrationsTab({ version, t }) {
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

      <Card t={t}>
        <Label t={t} sx={{ mb: 1.5 }}>MESSAGING &amp; AI — REUSED, NOT RECONFIGURED</Label>
        <Stack direction="row" spacing={3} flexWrap="wrap" useFlexGap>
          <Box>
            <Chip size="small" label={`WhatsApp ${data?.whatsapp?.status || "…"}`} color={data?.whatsapp?.status === "CONNECTED" ? "success" : "default"} />
            <Typography sx={{ fontSize: 12, color: t.sub, mt: 0.5 }}>{data?.whatsapp?.detail}</Typography>
          </Box>
          <Box>
            <Chip size="small" label={`${data?.ai?.provider || "AI"} ${data?.ai?.status || "…"}`} color={data?.ai?.status === "CONNECTED" ? "success" : "default"} />
            <Typography sx={{ fontSize: 12, color: t.sub, mt: 0.5 }}>
              {data?.ai?.model} — {data?.ai?.detail}
            </Typography>
          </Box>
          <Box>
            <Chip size="small" color="warning" label={`PROVIDER ${data?.provider?.provider?.toUpperCase() || "TEST"}`} />
            <Typography sx={{ fontSize: 12, color: t.sub, mt: 0.5 }}>
              Audio path: {data?.provider?.server_audio ? "server" : "browser (test mode)"}
            </Typography>
          </Box>
        </Stack>
      </Card>

      {(data?.gateways?.length > 0 || data?.asterisk?.length > 0 || data?.exotel?.length > 0) && (
        <Paper elevation={0} sx={{ bgcolor: t.card, border: "1px solid", borderColor: t.border, borderRadius: 3, overflowX: "auto" }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                {["Name", "Type", "SIM", "Signal", "Network", "SIP", "Status", ""].map((head) => (
                  <TableCell key={head} sx={{ fontWeight: 800, fontSize: 11, letterSpacing: 0.6, color: t.faint, borderColor: t.border }}>
                    {head.toUpperCase()}
                  </TableCell>
                ))}
              </TableRow>
            </TableHead>
            <TableBody>
              {[...(data?.gateways || []), ...(data?.asterisk || []), ...(data?.exotel || [])].map((row) => {
                const tele = row.telemetry || {};
                return (
                  <TableRow key={row.id}>
                    <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{row.name}</TableCell>
                    <TableCell sx={{ fontSize: 12, borderColor: t.border }}>
                      {row.kind === "gateway" ? "SIM Gateway" : row.kind === "exotel" ? "Exotel SIP (inbound)" : "Asterisk"}
                    </TableCell>
                    <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{tele.sim_present == null ? "—" : tele.sim_present ? "Present" : "Absent"}</TableCell>
                    <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{tele.signal_dbm != null ? `${tele.signal_dbm} dBm` : "—"}</TableCell>
                    <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{tele.network_type || "—"}</TableCell>
                    <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{tele.sip_state || "—"}</TableCell>
                    <TableCell sx={{ borderColor: t.border }}>
                      <Chip size="small" label={row.status} color={row.status === "CONNECTED" ? "success" : row.status === "ERROR" ? "error" : "default"} />
                    </TableCell>
                    <TableCell sx={{ borderColor: t.border }}>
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
        t={t}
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
        t={t}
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
        t={t}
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

function AgentsTab({ t }) {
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
        ? f.enabled_tools.filter((x) => x !== tool)
        : [...f.enabled_tools, tool],
    }));

  return (
    <Stack spacing={2}>
      <Card t={t}>
        <Typography sx={{ fontWeight: 750, fontSize: 14.5, mb: 1.5, color: t.text }}>Voice agent</Typography>
        <Box sx={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 1.5 }}>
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
      </Card>

      <Card t={t}>
        <Typography sx={{ fontWeight: 750, fontSize: 14.5, color: t.text }}>Enabled tools</Typography>
        <Typography sx={{ fontSize: 12, color: t.sub, mb: 1.5 }}>
          Every tool calls an existing service. <code>create_order</code> is off by
          default — it places a real, billable order through the same order service
          the chat bot uses.
        </Typography>
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr" }, gap: 0.25 }}>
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
        </Box>
      </Card>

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

function SettingsTab({ version, t }) {
  const [days, setDays] = useState(7);
  const [data, setData] = useState(null);

  useEffect(() => {
    getLatency(days).then(setData).catch(() => {});
  }, [days, version]);

  return (
    <Stack spacing={2}>
      <Card t={t}>
        <Stack direction="row" spacing={2} alignItems="center" sx={{ mb: 2 }} flexWrap="wrap" useFlexGap>
          <Typography sx={{ fontWeight: 750, fontSize: 14.5, color: t.text }}>Latency</Typography>
          <FormControl size="small" sx={{ minWidth: 120 }}>
            <InputLabel>Window</InputLabel>
            <Select label="Window" value={days} onChange={(e) => setDays(e.target.value)}>
              {[1, 7, 30, 90].map((value) => (
                <MenuItem key={value} value={value}>{value} days</MenuItem>
              ))}
            </Select>
          </FormControl>
          <Typography sx={{ fontSize: 12, color: t.sub }}>
            Measured only. A stage with no samples shows “—”, never a plausible number.
          </Typography>
        </Stack>

        {[
          ["AI response", data?.ai_response],
          ["Courier tracking (Delhivery + Ekart)", data?.courier],
          ["WhatsApp shop_now send", data?.whatsapp],
        ].map(([label, stats]) => (
          <Box
            key={label}
            sx={{ mb: 1.5, p: 1.5, borderRadius: 2, bgcolor: t.cardAlt, border: "1px solid", borderColor: t.border }}
          >
            <Typography sx={{ fontSize: 12, fontWeight: 750, mb: 0.75, color: t.text }}>
              {label} <span style={{ opacity: 0.6, fontWeight: 400 }}>({stats?.samples ?? 0} samples)</span>
            </Typography>
            <Stack direction="row" spacing={3} flexWrap="wrap" useFlexGap>
              <Stat t={t} label="P50" value={stats?.p50} />
              <Stat t={t} label="P95" value={stats?.p95} />
              <Stat t={t} label="P99" value={stats?.p99} />
              <Stat t={t} label="AVG" value={stats?.avg} />
              <Stat t={t} label="MAX" value={stats?.max} />
            </Stack>
          </Box>
        ))}

        <Divider sx={{ my: 2, borderColor: t.border }} />
        <Label t={t} sx={{ mb: 1 }}>PER TOOL</Label>
        <Box sx={{ overflowX: "auto" }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                {["Tool", "Samples", "P50", "P95", "P99", "Max"].map((head) => (
                  <TableCell key={head} sx={{ fontWeight: 800, fontSize: 11, color: t.faint, borderColor: t.border }}>
                    {head.toUpperCase()}
                  </TableCell>
                ))}
              </TableRow>
            </TableHead>
            <TableBody>
              {Object.entries(data?.tools || {}).map(([tool, stats]) => (
                <TableRow key={tool}>
                  <TableCell sx={{ fontFamily: "monospace", fontSize: 12, borderColor: t.border }}>{tool}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{stats.samples}</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{stats.p50} ms</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{stats.p95} ms</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{stats.p99} ms</TableCell>
                  <TableCell sx={{ fontSize: 12, borderColor: t.border }}>{stats.max} ms</TableCell>
                </TableRow>
              ))}
              {Object.keys(data?.tools || {}).length === 0 && (
                <TableRow>
                  <TableCell colSpan={6} sx={{ textAlign: "center", py: 2, color: t.sub, borderColor: t.border }}>
                    No measurements yet — make a test call.
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </Box>
      </Card>
    </Stack>
  );
}

// ── Page ──────────────────────────────────────────────────────────────────────

const TABS = [
  { label: "Live", icon: <LiveIcon sx={{ fontSize: 17 }} /> },
  { label: "History", icon: <HistoryIcon sx={{ fontSize: 17 }} /> },
  { label: "Integrations", icon: <HubIcon sx={{ fontSize: 17 }} /> },
  { label: "Agents", icon: <AgentIcon sx={{ fontSize: 17 }} /> },
  { label: "Settings", icon: <SpeedIcon sx={{ fontSize: 17 }} /> },
];

export default function CallingPage() {
  const { dark } = useThemeController();
  const t = useMemo(() => callTokens(dark), [dark]);
  const theme = useMemo(() => makeCallingTheme(dark), [dark]);
  const { user } = useUser();

  const [tab, setTab] = useState(0);
  const [live, setLive] = useState(null);
  const [openCall, setOpenCall] = useState(
    () => new URLSearchParams(window.location.search).get("call") || null,
  );

  // Presence and the SIP registration are sitewide (see useCallingDevice) — this
  // page only reads them and flips the availability switch.
  const { phone, available, setAvailable, deviceId } = useCallingDevice(
    user?.fullName || user?.primaryEmailAddress?.emailAddress || "",
  );

  const reload = useCallback(() => {
    getLive().then(setLive).catch(() => {});
  }, []);
  const version = useCallingLive(reload);

  useEffect(() => {
    reload();
  }, [reload]);

  // The microphone is asked for HERE and not sitewide, from a real tap: holding a
  // live input stream on every page would light the browser's recording indicator
  // all day. Until it is granted a call can ring with no sound, which is
  // indistinguishable from a broken install — hence the banner below.
  const [perms, setPerms] = useState(null);
  useEffect(() => {
    const ask = async () => setPerms(await grantAll());
    window.addEventListener("pointerdown", ask, { once: true });
    return () => window.removeEventListener("pointerdown", ask);
  }, []);
  useEffect(() => () => releaseMic(), []);

  // ?call=<id> opens a call straight from a link — this app has no router, so a
  // query parameter is how every other page deep-links (see chat's ?chat_session=).
  useEffect(() => {
    if (openCall) setTab(1);
  }, [openCall]);

  return (
    <ThemeProvider theme={theme}>
      <Box sx={{ width: "100%", minWidth: 0, color: t.text }}>
        {/* ── Masthead ──────────────────────────────────────────────────── */}
        <Box
          sx={{
            display: "flex", alignItems: "center", gap: 1.25, flexWrap: "wrap",
            mb: 2, p: { xs: 1.5, sm: 2 }, borderRadius: 3,
            bgcolor: t.card, border: "1px solid", borderColor: t.border,
          }}
        >
          <Box
            sx={{
              width: 40, height: 40, borderRadius: 2.5, display: "grid", placeItems: "center",
              bgcolor: t.accentSoft, color: t.accent, flexShrink: 0,
            }}
          >
            <PhoneIcon />
          </Box>
          <Box sx={{ minWidth: 0 }}>
            <Typography sx={{ fontWeight: 800, fontSize: 19, lineHeight: 1.1, color: t.text }}>Calling</Typography>
            <Typography sx={{ fontSize: 11.5, color: t.faint, fontFamily: "monospace" }}>
              {deviceId}
            </Typography>
          </Box>
          <Box sx={{ flexGrow: 1 }} />
          <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap>
            {live?.test_mode && (
              <Chip size="small" color="warning" label="TEST MODE" sx={{ fontWeight: 800 }} />
            )}
            <Chip
              size="small"
              label={available ? "AVAILABLE" : "NOT ACCEPTING"}
              sx={{
                bgcolor: available ? t.okSoft : t.cardAlt,
                color: available ? t.ok : t.sub,
                border: "1px solid",
                borderColor: available ? `${t.ok}55` : t.border,
              }}
            />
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
          </Stack>
        </Box>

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

        {/* ── Segmented tabs ────────────────────────────────────────────── */}
        <Box
          sx={{
            display: "flex", gap: 0.5, p: 0.5, mb: 2, borderRadius: 99,
            bgcolor: t.cardAlt, border: "1px solid", borderColor: t.border,
            overflowX: "auto", scrollbarWidth: "none", "&::-webkit-scrollbar": { display: "none" },
          }}
        >
          {TABS.map((item, index) => (
            <ButtonBase
              key={item.label}
              onClick={() => setTab(index)}
              sx={{
                flexShrink: 0, display: "flex", alignItems: "center", gap: 0.75,
                px: { xs: 1.5, sm: 2 }, py: 0.85, borderRadius: 99, fontSize: 13, fontWeight: 700,
                color: tab === index ? (dark ? "#0b1220" : "#ffffff") : t.sub,
                bgcolor: tab === index ? t.accent : "transparent",
                transition: "background-color .15s ease, color .15s ease",
                "&:hover": { bgcolor: tab === index ? t.accent : t.accentSoft },
              }}
            >
              {item.icon}
              {item.label}
            </ButtonBase>
          ))}
        </Box>

        {tab === 0 && (
          <LiveTab
            live={live}
            version={version}
            reload={reload}
            available={available}
            setAvailable={setAvailable}
            phone={phone}
            t={t}
          />
        )}
        {tab === 1 && <HistoryTab version={version} openCall={openCall} setOpenCall={setOpenCall} t={t} />}
        {tab === 2 && <IntegrationsTab version={version} t={t} />}
        {tab === 3 && <AgentsTab t={t} />}
        {tab === 4 && <SettingsTab version={version} t={t} />}
      </Box>
    </ThemeProvider>
  );
}
