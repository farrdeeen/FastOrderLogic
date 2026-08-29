// src/calling/LiveCallPanel.jsx
// One active call: the simulated handset on the left, the staff monitor on the
// right. Both halves are the real code path — the only thing simulated is the
// cellular leg, which is why they sit in one panel rather than two screens.
//
// The server owns the call state. This component never decides that it won a
// race, never decides the AI should stop talking, and never decides a call ended;
// it asks, and re-reads. That is what keeps two staff browsers consistent.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert, Box, Button, Chip, Divider, IconButton, LinearProgress, Paper, Stack,
  TextField, Tooltip, Typography,
} from "@mui/material";
import {
  CallEnd as CallEndIcon,
  Headset as HeadsetIcon,
  Mic as MicIcon,
  MicOff as MicOffIcon,
  NotificationsOff as SilenceIcon,
  PhoneCallback as AnswerIcon,
  RecordVoiceOver as TakeOverIcon,
  SmartToy as AiIcon,
  VolumeOff as VolumeOffIcon,
  VolumeUp as VolumeUpIcon,
} from "@mui/icons-material";

import {
  answerCall, answerWithAi, declineCall, endCall, getEvents, listenToCall, requestHuman,
  returnToAi, say, silenceCall, takeoverCall, uploadRecording,
} from "./callingApi";
import {
  createListener, createRingtone, handoverChime, speak, speechBlockedReason, speechSupported,
  startRecorder, stopSpeaking, synthSupported,
} from "./voice";
import * as softphone from "./softphone";

const AI_STATES = ["AI_ANSWERING", "AI_ACTIVE"];
const RINGING_STATES = ["HUMAN_REQUESTED", "HUMAN_RINGING"];
const TERMINAL = ["ENDED", "MISSED", "DECLINED", "FAILED", "DISCONNECTED"];

const STATUS_COLOUR = {
  INCOMING: "info",
  AI_ANSWERING: "info",
  AI_ACTIVE: "primary",
  HUMAN_REQUESTED: "warning",
  HUMAN_RINGING: "warning",
  HUMAN_ACTIVE: "success",
};

function speakerStyle(speaker) {
  if (speaker === "ai") return { label: "AI", color: "#4f46e5" };
  if (speaker === "staff") return { label: "STAFF", color: "#059669" };
  return { label: "CUSTOMER", color: "#475569" };
}

export default function LiveCallPanel({ call, deviceId, version, onChanged, pendingAction, onActionHandled }) {
  const callId = call.id;
  const status = call.status;

  const [events, setEvents] = useState([]);
  const [lastId, setLastId] = useState(0);
  const [interim, setInterim] = useState("");
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [micOn, setMicOn] = useState(false);
  const [monitorMuted, setMonitorMuted] = useState(false);
  const [aiSpeaking, setAiSpeaking] = useState(false);
  const [silenced, setSilenced] = useState(false);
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
  const ringtoneRef = useRef(null);
  const monitorMutedRef = useRef(false);
  const sendingRef = useRef(false);
  const greetedRef = useRef(false);
  const localeRef = useRef("en-IN");
  const heldByAiRef = useRef(false);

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

  // ── Event feed ─────────────────────────────────────────────────────────────
  const pull = useCallback(async () => {
    try {
      const data = await getEvents(callId, lastId);
      if (data.events?.length) {
        setEvents((prev) => [...prev, ...data.events]);
        setLastId(data.events[data.events.length - 1].id);
      }
    } catch {
      /* transient — the next version bump or tick tries again */
    }
  }, [callId, lastId]);

  useEffect(() => {
    pull();
  }, [pull, version]);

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

  // ── Ringtone while this device is being rung ──────────────────────────────
  // Remember whether the AI ever held this call, because that is what makes the
  // ring a HANDOVER rather than a plain incoming call — and by the time it rings,
  // the status has already moved off AI_ACTIVE.
  if (AI_STATES.includes(status)) heldByAiRef.current = true;

  useEffect(() => {
    const shouldRing = RINGING_STATES.includes(status) && !silenced;
    // Two different sounds on purpose: a call the AI has been handling arrives as
    // a rising three-note motif, so whoever answers knows they are joining a
    // conversation already in progress, not starting a new one.
    const kind = heldByAiRef.current ? "handover" : "incoming";
    if (shouldRing) {
      if (!ringtoneRef.current || ringtoneRef.current.kind !== kind) {
        ringtoneRef.current?.stop();
        ringtoneRef.current = createRingtone(kind);
        ringtoneRef.current.start();
      }
    } else {
      ringtoneRef.current?.stop();
      ringtoneRef.current = null;
    }
    return () => {
      ringtoneRef.current?.stop();
      ringtoneRef.current = null;
    };
  }, [status, silenced]);

  // The moment this device actually takes the call, a short rising chime confirms
  // it — audible even if the staff member was not looking at the screen.
  const prevStatus = useRef(status);
  useEffect(() => {
    if (prevStatus.current !== "HUMAN_ACTIVE" && status === "HUMAN_ACTIVE" && heldByAiRef.current) {
      handoverChime();
    }
    prevStatus.current = status;
  }, [status]);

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
    const t = setInterval(async () => setAudio(await softphone.audioStats()), 2000);
    return () => clearInterval(t);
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

  // Accept / Decline pressed on the notification itself, forwarded by the service
  // worker. Runs the identical path as the on-screen buttons, so the server still
  // arbitrates the race.
  useEffect(() => {
    if (!pendingAction || pendingAction.callId !== callId) return;
    const { action } = pendingAction;
    onActionHandled?.();
    if (!RINGING_STATES.includes(status)) return;
    (async () => {
      if (action === "silence") {
        setSilenced(true);
        await run(() => silenceCall(callId, deviceId), "Silenced on this device only.");
        return;
      }
      if (action === "decline") {
        if (isLive) await softphone.reject();
        await run(() => declineCall(callId, deviceId), "Declined.");
        return;
      }
      softphone.primeAudio();
      const won = await run(() => answerCall(callId, deviceId), "You answered.");
      if (!isLive) return;
      if (won) await softphone.accept();
      else await softphone.reject();
    })();
  }, [pendingAction, callId, status, deviceId, isLive, run, onActionHandled]);

  // Clear the lock-screen notification once the call is gone, so a stale
  // "Incoming call" does not sit there after someone else answered.
  useEffect(() => {
    if (RINGING_STATES.includes(status)) return;
    navigator.serviceWorker?.controller?.postMessage({
      type: "call_cleared",
      call_id: callId,
    });
  }, [status, callId]);

  const aiHolds = AI_STATES.includes(status);
  const humanHolds = status === "HUMAN_ACTIVE";
  const ringing = RINGING_STATES.includes(status);

  return (
    <Paper elevation={0} sx={{ border: "1px solid", borderColor: "divider", borderRadius: 2, overflow: "hidden" }}>
      {/* Header */}
      <Box sx={{ px: 2, py: 1.5, display: "flex", alignItems: "center", gap: 1.5, flexWrap: "wrap" }}>
        <Typography sx={{ fontWeight: 700, fontSize: 15 }}>
          CALL #{callId.slice(0, 8)}
        </Typography>
        <Chip size="small" label={status} color={STATUS_COLOUR[status] || "default"} />
        {call.mode === "test" && <Chip size="small" color="warning" label="TEST MODE" />}
        <Typography sx={{ fontSize: 13, color: "text.secondary" }}>
          +{call.caller_number}
          {call.customer_name ? ` · ${call.customer_name}` : " · new caller"}
        </Typography>
        <Box sx={{ flexGrow: 1 }} />
        <Chip size="small" variant="outlined" label={locale} sx={{ fontFamily: "monospace" }} />
        {isLive && audio && (
          <Tooltip title="Live WebRTC counters. Bytes climbing means audio is arriving in this tab.">
            <Chip
              size="small"
              variant="outlined"
              color={audio.bytesReceived > 0 ? "success" : "warning"}
              sx={{ fontFamily: "monospace" }}
              label={`${audio.ice || audio.state} · ${audio.remoteTracks || 0} trk · ${audio.bytesReceived || 0}B · ${audio.element}`}
            />
          </Tooltip>
        )}
        {aiSpeaking && <Chip size="small" color="primary" icon={<AiIcon />} label="AI SPEAKING" />}
        {!aiSpeaking && aiHolds && <Chip size="small" variant="outlined" label="AI LISTENING" />}
      </Box>
      {busy && <LinearProgress />}
      <Divider />

      {ringing && heldByAiRef.current && (
        // Said as well as sounded: the ring for this call is the rising handover
        // motif, not the standard ring, and the reason is worth one line on screen.
        <Alert severity="warning" icon={<TakeOverIcon fontSize="small" />} sx={{ borderRadius: 0, fontWeight: 600 }}>
          AI → HUMAN HANDOVER — the AI has been on this call. Answering joins a
          conversation already in progress.
        </Alert>
      )}
      {error && <Alert severity="error" onClose={() => setError("")} sx={{ borderRadius: 0 }}>{error}</Alert>}
      {notice && <Alert severity="info" onClose={() => setNotice("")} sx={{ borderRadius: 0 }}>{notice}</Alert>}

      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "1fr 1fr" } }}>
        {/* ── Left: the handset ─────────────────────────────────────────── */}
        <Box sx={{ p: 2, borderRight: { md: "1px solid" }, borderColor: { md: "divider" } }}>
          <Typography sx={{ fontSize: 11, fontWeight: 700, letterSpacing: 0.8, color: "text.secondary", mb: 1 }}>
            {isLive ? "LIVE CALL — audio is on your softphone leg" : "SIMULATED CALLER — speak or type as the customer"}
          </Typography>
          {isLive && (
            <Alert severity="info" sx={{ mb: 1.5, fontSize: 12 }}>
              This is a real caller. Press <strong>Accept</strong> to take the audio in this tab.
              The transcript below is still written by the AI leg.
            </Alert>
          )}

          <Stack
            direction="row"
            spacing={1}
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

          {micOn && (
            <Typography sx={{ fontSize: 12, color: "success.main", mb: 0.5, fontWeight: 600 }}>
              ● Listening{interim ? "" : " — say something"}
            </Typography>
          )}
          {interim && (
            <Typography sx={{ fontSize: 13, fontStyle: "italic", color: "text.secondary", mb: 1 }}>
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
            <Button type="submit" variant="contained" size="small" disabled={!typed.trim() || isTerminal}>
              Send
            </Button>
          </Box>

          <Divider sx={{ my: 2 }} />

          <Typography sx={{ fontSize: 11, fontWeight: 700, letterSpacing: 0.8, color: "text.secondary", mb: 1 }}>
            STAFF CONTROLS
          </Typography>
          <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap sx={{ "& > *": { flexGrow: { xs: 1, sm: 0 } } }}>
            {ringing && (
              <>
                <Button
                  size="small" variant="contained" color="success" startIcon={<AnswerIcon />}
                  onClick={async () => {
                    // Safari will not play the stream unless a gesture preceded it,
                    // and this click is that gesture.
                    softphone.primeAudio();
                    // The SERVER decides who won. Only then is the INVITE accepted;
                    // a device that lost rejects its own, so the race never moves
                    // into the client.
                    const won = await run(() => answerCall(callId, deviceId), "You answered.");
                    if (!isLive) return;
                    if (won) await softphone.accept();
                    else await softphone.reject();
                  }}
                >
                  Accept
                </Button>
                <Button
                  size="small" variant="outlined" startIcon={<SilenceIcon />}
                  onClick={async () => {
                    // SILENCE IS LOCAL. It stops the ringtone here and nothing
                    // else — the call stays ringing everywhere else.
                    setSilenced(true);
                    await run(() => silenceCall(callId, deviceId), "Silenced on this device only.");
                  }}
                >
                  Silence
                </Button>
                <Button
                  size="small" variant="outlined" color="error"
                  onClick={async () => {
                    if (isLive) await softphone.reject();
                    await run(() => declineCall(callId, deviceId), "Declined on this device.");
                  }}
                >
                  Decline
                </Button>
              </>
            )}
            {(aiHolds || humanHolds) && (
              <Button
                size="small"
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
                  const r = await run(() => listenToCall(callId, deviceId, false));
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
                  size="small" variant="contained" startIcon={<TakeOverIcon />}
                  onClick={() => { stopSpeaking(); return run(() => takeoverCall(callId, deviceId), "You have the call."); }}
                >
                  Take over call
                </Button>
                <Button size="small" variant="outlined" onClick={() => run(() => requestHuman(callId, "staff requested"))}>
                  Ring all staff
                </Button>
              </>
            )}
            {humanHolds && (
              <Button size="small" variant="outlined" startIcon={<AiIcon />} onClick={() => run(() => returnToAi(callId), "Back to the AI.")}>
                Return to AI
              </Button>
            )}
            <Button
              size="small" variant="outlined" color="error" startIcon={<CallEndIcon />}
              onClick={hangUp} disabled={isTerminal}
            >
              End
            </Button>
          </Stack>
        </Box>

        {/* ── Right: the monitor ────────────────────────────────────────── */}
        <Box sx={{ p: 2, maxHeight: { xs: 340, md: 520 }, overflowY: "auto", bgcolor: "action.hover" }}>
          <Typography sx={{ fontSize: 11, fontWeight: 700, letterSpacing: 0.8, color: "text.secondary", mb: 1 }}>
            LIVE TRANSCRIPT
          </Typography>
          <Stack spacing={0.75}>
            {transcript.length === 0 && (
              <Typography sx={{ fontSize: 13, color: "text.secondary" }}>Waiting for the first word…</Typography>
            )}
            {transcript.map((line) => {
              const style = speakerStyle(line.speaker);
              return (
                <Box key={line.id}>
                  <Typography component="span" sx={{ fontSize: 10, fontWeight: 800, color: style.color, mr: 1 }}>
                    {style.label}
                  </Typography>
                  <Typography component="span" sx={{ fontSize: 13.5 }}>{line.text}</Typography>
                </Box>
              );
            })}
          </Stack>

          {tools.length > 0 && (
            <>
              <Divider sx={{ my: 2 }} />
              <Typography sx={{ fontSize: 11, fontWeight: 700, letterSpacing: 0.8, color: "text.secondary", mb: 1 }}>
                TOOL CALLS — the existing services, live
              </Typography>
              <Stack spacing={0.5}>
                {tools.map((tool) => (
                  <Box key={tool.id} sx={{ fontFamily: "monospace", fontSize: 11.5, overflowWrap: "anywhere" }}>
                    <Chip size="small" label={`${tool.latency_ms ?? "?"} ms`} sx={{ mr: 1, height: 18, fontSize: 10 }} />
                    <strong>{tool.text}</strong>{" "}
                    <span style={{ opacity: 0.7 }}>
                      {JSON.stringify(tool.meta?.result || {}).slice(0, 160)}
                    </span>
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
