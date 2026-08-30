// src/calling/LiveCallPanel.jsx
// One call that is already up: the console on the left, the live transcript on
// the right. Both halves are the real code path — the only thing simulated is the
// cellular leg, which is why they sit in one panel rather than two screens.
//
// RINGING IS NOT THIS COMPONENT'S JOB ANY MORE. Accept, Decline, Silence and the
// ringtone belong to IncomingCallBar, which is mounted sitewide and is therefore
// the only thing that can ring wherever the staff member happens to be. See the
// note at the top of that file for why one owner matters.
//
// The server owns the call state. This component never decides that it won a
// race, never decides the AI should stop talking, and never decides a call ended;
// it asks, and re-reads. That is what keeps two staff browsers consistent.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert, Avatar, Box, Button, Chip, Divider, IconButton, LinearProgress, Paper,
  Stack, TextField, Tooltip, Typography,
} from "@mui/material";
import {
  CallEnd as CallEndIcon,
  Headset as HeadsetIcon,
  Mic as MicIcon,
  MicOff as MicOffIcon,
  NotificationsActive as RingIcon,
  Person as PersonIcon,
  RecordVoiceOver as TakeOverIcon,
  Send as SendIcon,
  SmartToy as AiIcon,
  VolumeOff as VolumeOffIcon,
  VolumeUp as VolumeUpIcon,
} from "@mui/icons-material";

import {
  answerWithAi, deviceId, endCall, getEvents, listenToCall, requestHuman,
  returnToAi, say, takeoverCall, uploadRecording,
} from "./callingApi";
import {
  createListener, handoverChime, speak, speechBlockedReason, speechSupported,
  startRecorder, stopSpeaking, synthSupported,
} from "./voice";
import * as softphone from "./softphone";
import { useThemeController } from "../dashboard/theme";
import { callTokens } from "./callingTheme";

const AI_STATES = ["AI_ANSWERING", "AI_ACTIVE"];
const RINGING_STATES = ["HUMAN_REQUESTED", "HUMAN_RINGING"];
const TERMINAL = ["ENDED", "MISSED", "DECLINED", "FAILED", "DISCONNECTED"];

const STATUS_META = {
  INCOMING: { label: "Connecting", key: "accent" },
  AI_ANSWERING: { label: "AI answering", key: "accent" },
  AI_ACTIVE: { label: "AI on the call", key: "accent" },
  HUMAN_REQUESTED: { label: "Requesting a human", key: "warn" },
  HUMAN_RINGING: { label: "Ringing staff", key: "warn" },
  HUMAN_ACTIVE: { label: "You have the call", key: "ok" },
  TRANSFERRED: { label: "Transferred", key: "accent" },
};

function clock(seconds) {
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

/** A section heading, used often enough that repeating the sx is silly. */
function Label({ children, t, sx }) {
  return (
    <Typography sx={{ fontSize: 10.5, fontWeight: 800, letterSpacing: 1.1, color: t.faint, ...sx }}>
      {children}
    </Typography>
  );
}

function Bubble({ line, t }) {
  const mine = line.speaker === "ai" || line.speaker === "staff";
  const tone =
    line.speaker === "ai" ? t.accent : line.speaker === "staff" ? t.ok : t.sub;
  const bg =
    line.speaker === "ai" ? t.bubbleAi : line.speaker === "staff" ? t.bubbleStaff : t.bubbleCustomer;
  return (
    <Box sx={{ display: "flex", justifyContent: mine ? "flex-end" : "flex-start" }}>
      <Box
        sx={{
          maxWidth: "88%",
          px: 1.5,
          py: 1,
          bgcolor: bg,
          borderRadius: 2.5,
          borderTopRightRadius: mine ? 6 : 20,
          borderTopLeftRadius: mine ? 20 : 6,
        }}
      >
        <Typography sx={{ fontSize: 9.5, fontWeight: 800, letterSpacing: 0.9, color: tone, mb: 0.25 }}>
          {(line.speaker || "customer").toUpperCase()}
        </Typography>
        <Typography sx={{ fontSize: 13.5, color: t.text, overflowWrap: "anywhere" }}>
          {line.text}
        </Typography>
      </Box>
    </Box>
  );
}

export default function LiveCallPanel({ call, version, onChanged }) {
  const { dark } = useThemeController();
  const t = useMemo(() => callTokens(dark), [dark]);

  const callId = call.id;
  const status = call.status;

  const [events, setEvents] = useState([]);
  const [interim, setInterim] = useState("");
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [micOn, setMicOn] = useState(false);
  const [monitorMuted, setMonitorMuted] = useState(false);
  const [aiSpeaking, setAiSpeaking] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  // Listening in. On a real call this is an Asterisk snoop bridged to this
  // browser's SIP leg; on a test call the AI's voice only ever existed in the tab
  // that started it, so a monitoring tab speaks the transcript itself.
  const [listening, setListening] = useState(false);
  const [audio, setAudio] = useState(null);
  const spokenRef = useRef(new Set());
  // The language the caller turned out to be speaking. The server decides it (via
  // services/language.py, the same detector chat uses) and returns a locale with
  // every turn; recognition and speech both follow it.
  const [locale, setLocale] = useState("en-IN");

  const listenerRef = useRef(null);
  const recorderRef = useRef(null);
  const monitorMutedRef = useRef(false);
  const sendingRef = useRef(false);
  const greetedRef = useRef(false);
  const localeRef = useRef("en-IN");
  const scrollRef = useRef(null);

  localeRef.current = locale;
  monitorMutedRef.current = monitorMuted;

  const transcript = useMemo(
    () => events.filter((e) => e.event_type === "transcript"),
    [events],
  );
  const tools = useMemo(
    () => events.filter((e) => e.event_type === "call.tool_call"),
    [events],
  );
  const isTerminal = TERMINAL.includes(status);
  // WHERE THE AUDIO IS, which is not the same question as what the call is called.
  // A test call placed through Asterisk is mode="test" but its audio lives on the
  // server exactly like a customer's — so it must not be driven by the browser's
  // speech engines. Keying this on `mode` put an Asterisk test call down the
  // browser path and left it mute.
  const isLive = call.provider === "asterisk";
  // The AI held this call at some point, so a ring on it is a HANDOVER. The
  // column is stamped once by store.transition, which is why it still reads true
  // after the status has moved on — and after a page reload mid-call.
  const heldByAi = !!call.ai_started_at;

  // ── Event feed ─────────────────────────────────────────────────────────────
  // The high-water mark is a ref, not state, for two reasons that both showed up
  // as the transcript printing itself twice: as state it went into `pull`'s deps,
  // so every fetch rebuilt `pull` and re-ran the effect; and two fetches that
  // overlap (a version bump landing on top of the mount fetch) both read the same
  // stale value. The id filter is the belt to that braces — appending blind is
  // what produced duplicate React keys.
  const lastIdRef = useRef(0);
  const pull = useCallback(async () => {
    try {
      const data = await getEvents(callId, lastIdRef.current);
      const incoming = data.events || [];
      if (!incoming.length) return;
      lastIdRef.current = Math.max(lastIdRef.current, ...incoming.map((e) => e.id));
      setEvents((prev) => {
        const seen = new Set(prev.map((e) => e.id));
        const fresh = incoming.filter((e) => !seen.has(e.id));
        return fresh.length ? [...prev, ...fresh] : prev;
      });
    } catch {
      /* transient — the next version bump or tick tries again */
    }
  }, [callId]);

  useEffect(() => {
    pull();
  }, [pull, version]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [transcript.length]);

  useEffect(() => {
    const since = new Date(call.created_at).getTime();
    const tick = () => setElapsed(Math.max(0, Math.round((Date.now() - since) / 1000)));
    tick();
    if (isTerminal) return undefined;
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  }, [call.created_at, isTerminal]);

  useEffect(() => {
    if (!listening || isLive) return;
    // Only lines that arrived AFTER Listen was pressed, and each exactly once —
    // otherwise opening the panel replays the whole call at you.
    const fresh = transcript.filter(
      (line) => line.speaker === "ai" && !spokenRef.current.has(line.id),
    );
    fresh.forEach((line) => spokenRef.current.add(line.id));
    const last = fresh[fresh.length - 1];
    if (last) speak(last.text, { lang: localeRef.current });
  }, [transcript, listening, isLive]);

  // ── Recording: starts with the call, uploaded when it ends ────────────────
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const recorder = await startRecorder();
      if (cancelled) {
        recorder?.stop();
        return;
      }
      recorderRef.current = recorder;
      if (!recorder) setNotice("Microphone unavailable — the call is text-only and will not be recorded.");
    })();
    return () => {
      cancelled = true;
      recorderRef.current?.stop();
      recorderRef.current = null;
    };
  }, [callId]);

  // The moment this device actually takes the call, a short rising chime confirms
  // it — audible even if the staff member was not looking at the screen.
  const prevStatus = useRef(status);
  useEffect(() => {
    if (prevStatus.current !== "HUMAN_ACTIVE" && status === "HUMAN_ACTIVE" && heldByAi) {
      handoverChime();
    }
    prevStatus.current = status;
  }, [status, heldByAi]);

  // ── The conversational turn ───────────────────────────────────────────────
  const sendCustomerLine = useCallback(
    async (text) => {
      const body = (text || "").trim();
      if (!body || sendingRef.current) return;
      sendingRef.current = true;
      setError("");
      try {
        const result = await say(callId, body, "customer");
        onChanged?.();
        if (result.locale && result.locale !== localeRef.current) {
          setLocale(result.locale);
          listenerRef.current?.setLang(result.locale);
        }
        if (result.reply && !monitorMutedRef.current) {
          setAiSpeaking(true);
          await speak(result.reply, {
            lang: result.locale || localeRef.current,
            onEnd: () => setAiSpeaking(false),
          });
          setAiSpeaking(false);
        }
      } catch (err) {
        setError(err?.response?.data?.detail || "The voice agent could not answer.");
      } finally {
        sendingRef.current = false;
      }
    },
    [callId, onChanged],
  );

  // ── Microphone ────────────────────────────────────────────────────────────
  const toggleMic = useCallback(() => {
    if (micOn) {
      listenerRef.current?.stop();
      listenerRef.current = null;
      setMicOn(false);
      setInterim("");
      return;
    }
    const listener = createListener({
      lang: localeRef.current,
      onInterim: (text) => {
        setInterim(text);
        // BARGE-IN: the caller started talking, so the AI stops mid-word. This is
        // why speech has to be in the browser — a server round trip would let it
        // talk over them for another half second.
        stopSpeaking();
        setAiSpeaking(false);
      },
      onFinal: (text) => {
        setInterim("");
        sendCustomerLine(text);
      },
      onError: (err) => setError(`Microphone: ${err}`),
    });
    if (!listener) {
      setError("This browser has no speech recognition. Use the text box below.");
      return;
    }
    listener.start();
    listenerRef.current = listener;
    setMicOn(true);
  }, [micOn, sendCustomerLine]);

  useEffect(() => () => listenerRef.current?.stop(), []);

  // Poll the live WebRTC counters while a real call is up. "No audio" is not a
  // diagnosis; bytesReceived is.
  useEffect(() => {
    if (!isLive || isTerminal) return undefined;
    const timer = setInterval(async () => setAudio(await softphone.audioStats()), 2000);
    return () => clearInterval(timer);
  }, [isLive, isTerminal]);

  // ── Controls ──────────────────────────────────────────────────────────────
  const run = useCallback(
    async (fn, successNote = "") => {
      setBusy(true);
      setError("");
      try {
        const result = await fn();
        if (successNote) setNotice(successNote);
        onChanged?.();
        return result;
      } catch (err) {
        setError(err?.response?.data?.detail || "That did not work.");
        return null;
      } finally {
        setBusy(false);
      }
    },
    [onChanged],
  );

  // The AI answers by itself as soon as the call exists — that is the product:
  // AI first, human on request.
  useEffect(() => {
    if (status !== "INCOMING" || greetedRef.current) return;
    greetedRef.current = true;
    (async () => {
      const result = await run(() => answerWithAi(callId));
      if (result?.locale) setLocale(result.locale);
      if (result?.greeting && !monitorMutedRef.current) {
        setAiSpeaking(true);
        await speak(result.greeting, { lang: result?.locale || "en-IN" });
        setAiSpeaking(false);
      }
    })();
  }, [status, callId, run]);

  const hangUp = useCallback(async () => {
    if (isLive) await softphone.hangup();
    listenerRef.current?.stop();
    stopSpeaking();
    const recorded = await recorderRef.current?.stop();
    recorderRef.current = null;
    await run(() => endCall(callId), "Call ended.");
    if (recorded?.blob?.size) {
      try {
        await uploadRecording(callId, recorded.blob, recorded.seconds, recorded.extension);
        onChanged?.();
      } catch {
        setError("The call ended, but its recording could not be uploaded.");
      }
    }
  }, [callId, run, onChanged, isLive]);

  const aiHolds = AI_STATES.includes(status);
  const humanHolds = status === "HUMAN_ACTIVE";
  const ringing = RINGING_STATES.includes(status);
  const meta = STATUS_META[status] || { label: status, key: "faint" };
  const tone = t[meta.key] || t.faint;

  return (
    <Paper
      elevation={0}
      sx={{
        border: "1px solid",
        borderColor: t.border,
        borderRadius: 3,
        overflow: "hidden",
        bgcolor: t.card,
        boxShadow: t.shadow,
      }}
    >
      <Box sx={{ height: 3, bgcolor: tone }} />

      {/* Header */}
      <Box sx={{ px: { xs: 1.75, sm: 2.25 }, py: 1.75, display: "flex", alignItems: "center", gap: 1.5, flexWrap: "wrap" }}>
        <Avatar sx={{ bgcolor: `${tone}22`, color: tone, width: 42, height: 42 }}>
          <PersonIcon />
        </Avatar>
        <Box sx={{ minWidth: 0, flexGrow: 1 }}>
          <Typography noWrap sx={{ fontWeight: 750, fontSize: 16, color: t.text }}>
            {call.customer_name || `+${call.caller_number}`}
          </Typography>
          <Typography noWrap sx={{ fontSize: 12, color: t.sub }}>
            {call.customer_name ? `+${call.caller_number}` : "new caller"} · #{callId.slice(0, 8)} · {clock(elapsed)}
          </Typography>
        </Box>
        <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap>
          <Chip
            size="small"
            label={meta.label}
            sx={{ bgcolor: `${tone}1f`, color: tone, border: "1px solid", borderColor: `${tone}55` }}
          />
          {call.mode === "test" && (
            <Chip size="small" variant="outlined" color="warning" label="TEST" />
          )}
          <Chip size="small" variant="outlined" label={locale} sx={{ fontFamily: "monospace" }} />
          {isLive && audio && (
            <Tooltip title="Live WebRTC counters. Bytes climbing means audio is arriving in this tab.">
              <Chip
                size="small"
                variant="outlined"
                color={audio.bytesReceived > 0 ? "success" : "warning"}
                sx={{ fontFamily: "monospace", display: { xs: "none", md: "inline-flex" } }}
                label={`${audio.ice || audio.state} · ${audio.remoteTracks || 0} trk · ${audio.bytesReceived || 0}B · ${audio.element}`}
              />
            </Tooltip>
          )}
          {aiSpeaking && <Chip size="small" color="primary" icon={<AiIcon />} label="AI speaking" />}
          {!aiSpeaking && aiHolds && <Chip size="small" variant="outlined" label="AI listening" />}
        </Stack>
      </Box>
      {busy && <LinearProgress />}
      <Divider sx={{ borderColor: t.border }} />

      {ringing && (
        <Alert
          severity={heldByAi ? "warning" : "info"}
          icon={heldByAi ? <TakeOverIcon fontSize="small" /> : <RingIcon fontSize="small" />}
          sx={{ borderRadius: 0, fontWeight: 600 }}
        >
          {heldByAi
            ? "AI → HUMAN HANDOVER — answering joins a conversation already in progress."
            : "Ringing every available device."}{" "}
          Use the call card in the top right to accept, decline, listen or silence.
        </Alert>
      )}
      {error && <Alert severity="error" onClose={() => setError("")} sx={{ borderRadius: 0 }}>{error}</Alert>}
      {notice && <Alert severity="info" onClose={() => setNotice("")} sx={{ borderRadius: 0 }}>{notice}</Alert>}

      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "minmax(0,1fr) minmax(0,1fr)" } }}>
        {/* ── Left: the console ─────────────────────────────────────────── */}
        <Box sx={{ p: { xs: 1.75, sm: 2.25 }, borderRight: { md: "1px solid" }, borderColor: { md: t.border } }}>
          <Label t={t} sx={{ mb: 1 }}>
            {isLive ? "LIVE CALL — AUDIO IS ON YOUR SOFTPHONE LEG" : "SIMULATED CALLER — SPEAK OR TYPE AS THE CUSTOMER"}
          </Label>

          {isLive && (
            <Alert severity="info" sx={{ mb: 1.5, fontSize: 12 }}>
              This is a real caller. The transcript is written by the AI leg.
            </Alert>
          )}

          <Stack
            direction="row"
            spacing={1}
            alignItems="center"
            sx={{ mb: 1.5, display: isLive || !speechSupported() ? "none" : "flex" }}
          >
            <Button
              size="small"
              variant={micOn ? "contained" : "outlined"}
              color={micOn ? "error" : "primary"}
              startIcon={micOn ? <MicIcon /> : <MicOffIcon />}
              onClick={toggleMic}
              disabled={isTerminal || !speechSupported()}
            >
              {micOn ? "Mic live" : "Start mic"}
            </Button>
            <Tooltip title={isLive ? "Mute my microphone" : "Mute the AI's voice on this device"}>
              <span>
                <IconButton
                  size="small"
                  onClick={() => {
                    const next = !monitorMuted;
                    setMonitorMuted(next);
                    if (isLive) softphone.setMuted(next);
                    else stopSpeaking();
                  }}
                >
                  {monitorMuted ? <VolumeOffIcon /> : <VolumeUpIcon />}
                </IconButton>
              </span>
            </Tooltip>
            {micOn && (
              <Typography sx={{ fontSize: 12, color: t.ok, fontWeight: 700 }}>
                ● Listening{interim ? "" : " — say something"}
              </Typography>
            )}
          </Stack>

          {!speechSupported() && (
            <Alert severity="warning" sx={{ mb: 1.5, fontSize: 12.5 }}>
              <strong>{speechBlockedReason()}</strong> Type the caller's lines in the box
              below instead — the AI, the tools, the transcript and everything else work
              exactly the same. Speaking out loud needs Chrome or Edge.
            </Alert>
          )}
          {!synthSupported() && (
            <Alert severity="info" sx={{ mb: 1.5, fontSize: 12 }}>
              No speech synthesis here, so the AI's replies appear as text only.
            </Alert>
          )}
          {interim && (
            <Typography sx={{ fontSize: 13, fontStyle: "italic", color: t.sub, mb: 1 }}>
              “{interim}”
            </Typography>
          )}

          <Box
            component="form"
            onSubmit={(e) => {
              e.preventDefault();
              const body = typed;
              setTyped("");
              if (humanHolds) {
                run(() => say(callId, body, "staff"));
                speak(body, { lang: localeRef.current });
              } else {
                sendCustomerLine(body);
              }
            }}
            sx={{ display: "flex", gap: 1 }}
          >
            <TextField
              size="small"
              fullWidth
              value={typed}
              disabled={isTerminal}
              onChange={(e) => setTyped(e.target.value)}
              placeholder={humanHolds ? "Speak as the staff member…" : "Say something as the caller…"}
            />
            <Button
              type="submit"
              variant="contained"
              size="small"
              disabled={!typed.trim() || isTerminal}
              sx={{ minWidth: 44, px: 1.5 }}
            >
              <SendIcon fontSize="small" />
            </Button>
          </Box>

          <Divider sx={{ my: 2, borderColor: t.border }} />

          <Label t={t} sx={{ mb: 1 }}>STAFF CONTROLS</Label>
          <Box
            sx={{
              display: "grid",
              gridTemplateColumns: { xs: "1fr 1fr", sm: "repeat(auto-fit, minmax(150px, 1fr))" },
              gap: 1,
            }}
          >
            {(aiHolds || humanHolds) && (
              <Button
                size="medium"
                variant={listening ? "contained" : "outlined"}
                color={listening ? "info" : "inherit"}
                startIcon={<HeadsetIcon />}
                onClick={async () => {
                  if (listening) {
                    setListening(false);
                    stopSpeaking();
                    if (isLive) await softphone.stopMonitor();
                    return;
                  }
                  // Seed the "already spoken" set so pressing Listen does not
                  // replay everything said before now.
                  transcript.forEach((l) => spokenRef.current.add(l.id));
                  // Arm auto-accept FIRST. Asterisk dials the listen leg the
                  // moment the server call returns, and an INVITE that arrives
                  // before the client is armed just rings unanswered.
                  if (isLive) softphone.expectMonitor();
                  const r = await run(() => listenToCall(callId, deviceId(), false));
                  if (r) setListening(true);
                  else if (isLive) await softphone.stopMonitor();
                }}
              >
                {listening ? "Listening" : "Listen"}
              </Button>
            )}
            {aiHolds && (
              <>
                <Button
                  size="medium" variant="contained" startIcon={<TakeOverIcon />}
                  onClick={() => { stopSpeaking(); return run(() => takeoverCall(callId, deviceId()), "You have the call."); }}
                >
                  Take over
                </Button>
                <Button size="medium" variant="outlined" startIcon={<RingIcon />} onClick={() => run(() => requestHuman(callId, "staff requested"))}>
                  Ring all staff
                </Button>
              </>
            )}
            {humanHolds && (
              <Button size="medium" variant="outlined" startIcon={<AiIcon />} onClick={() => run(() => returnToAi(callId), "Back to the AI.")}>
                Return to AI
              </Button>
            )}
            <Button
              size="medium" variant="contained" color="error" startIcon={<CallEndIcon />}
              onClick={hangUp} disabled={isTerminal}
            >
              End call
            </Button>
          </Box>
        </Box>

        {/* ── Right: the monitor ────────────────────────────────────────── */}
        <Box sx={{ p: { xs: 1.75, sm: 2.25 }, bgcolor: t.cardAlt, borderTop: { xs: "1px solid", md: "none" }, borderColor: t.border }}>
          <Label t={t} sx={{ mb: 1.25 }}>LIVE TRANSCRIPT</Label>
          <Stack
            ref={scrollRef}
            spacing={1}
            sx={{ maxHeight: { xs: 300, md: 430 }, overflowY: "auto", pr: 0.5, scrollBehavior: "smooth" }}
          >
            {transcript.length === 0 && (
              <Typography sx={{ fontSize: 13, color: t.sub }}>Waiting for the first word…</Typography>
            )}
            {transcript.map((line) => (
              <Bubble key={line.id} line={line} t={t} />
            ))}
          </Stack>

          {tools.length > 0 && (
            <>
              <Divider sx={{ my: 2, borderColor: t.border }} />
              <Label t={t} sx={{ mb: 1 }}>TOOL CALLS — THE EXISTING SERVICES, LIVE</Label>
              <Stack spacing={0.75}>
                {tools.map((tool) => (
                  <Box
                    key={tool.id}
                    sx={{
                      fontFamily: "monospace", fontSize: 11.5, overflowWrap: "anywhere",
                      p: 1, borderRadius: 2, bgcolor: t.card, border: "1px solid", borderColor: t.border,
                      color: t.sub,
                    }}
                  >
                    <Chip size="small" label={`${tool.latency_ms ?? "?"} ms`} sx={{ mr: 1, height: 18, fontSize: 10 }} />
                    <strong style={{ color: t.text }}>{tool.text}</strong>{" "}
                    {JSON.stringify(tool.meta?.result || {}).slice(0, 160)}
                  </Box>
                ))}
              </Stack>
            </>
          )}
        </Box>
      </Box>
    </Paper>
  );
}
