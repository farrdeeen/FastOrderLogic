// src/calling/IncomingCallBar.jsx
// The sitewide ringing call — a WhatsApp-style card pinned to the top right on
// every page, with Accept · Decline · Listen · Silence.
//
// IT IS THE ONLY RING SURFACE, ON PURPOSE.
//   The ringtone, the ring buttons and the notification actions all live here and
//   nowhere else. When the Calling page owned them, three things were wrong:
//     • the ringtone only played if you happened to be looking at that page;
//     • Accept/Decline pressed on the lock-screen notification was delivered to a
//       component that was not mounted, so nothing happened;
//     • "Silence" was a piece of state inside one panel, which cannot silence a
//       ringtone another component is playing.
//   One owner removes all three. LiveCallPanel keeps everything about a call that
//   is already up — listen, take over, hang up — and has no ring buttons at all.
//
// The SERVER still arbitrates every race. Accept asks /answer first and only the
// device that won the atomic transition accepts its SIP INVITE.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { keyframes } from "@emotion/react";
import { Box, IconButton, ThemeProvider, Tooltip, Typography } from "@mui/material";
import {
  Call as AcceptIcon,
  CallEnd as DeclineIcon,
  Headset as ListenIcon,
  NotificationsOff as SilenceIcon,
  RecordVoiceOver as HandoverIcon,
} from "@mui/icons-material";
import { useUser } from "@clerk/clerk-react";

import { answerCall, declineCall, deviceId, getLive, listenToCall, silenceCall } from "./callingApi";
import useCallingLive from "./useCallingLive";
import useCallingDevice from "./useCallingDevice";
import { createRingtone, handoverChime } from "./voice";
import * as softphone from "./softphone";
import { useThemeController } from "../dashboard/theme";
import { callTokens, makeCallingTheme } from "./callingTheme";

const RINGING = ["HUMAN_REQUESTED", "HUMAN_RINGING"];

const pulse = keyframes`
  0%   { box-shadow: 0 0 0 0 currentColor; opacity: 0.55; }
  70%  { box-shadow: 0 0 0 16px currentColor; opacity: 0; }
  100% { box-shadow: 0 0 0 0 currentColor; opacity: 0; }
`;
const slideIn = keyframes`
  from { transform: translateY(-14px) scale(0.97); opacity: 0; }
  to   { transform: none; opacity: 1; }
`;

function RingAction({ label, icon, tone, filled, onClick, disabled }) {
  return (
    <Tooltip title={label}>
      <span>
        <IconButton
          aria-label={label}
          onClick={onClick}
          disabled={disabled}
          sx={{
            width: 44,
            height: 44,
            color: filled ? "#fff" : tone,
            bgcolor: filled ? tone : "transparent",
            border: "1px solid",
            borderColor: filled ? tone : "currentColor",
            transition: "transform .12s ease, filter .12s ease",
            "&:hover": { bgcolor: filled ? tone : "transparent", filter: "brightness(1.1)", transform: "scale(1.06)" },
            "&.Mui-disabled": { opacity: 0.45, color: filled ? "#fff" : tone },
          }}
        >
          {icon}
        </IconButton>
      </span>
    </Tooltip>
  );
}

function RingCard({ call, t, onOpenCall, coldAction }) {
  const [silenced, setSilenced] = useState(false);
  const [busy, setBusy] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const ringtoneRef = useRef(null);

  const callId = call.id;
  const isLive = call.provider === "asterisk";
  // A call the AI has been holding arrives as a HANDOVER, which both sounds and
  // reads differently. `ai_started_at` is set by store.transition the first time
  // the call reached AI_ANSWERING, so it survives a page load mid-call — a ref
  // that watched the status go by would not.
  const handover = !!call.ai_started_at;

  useEffect(() => {
    const since = new Date(call.human_requested_at || call.created_at).getTime();
    const tick = () => setSeconds(Math.max(0, Math.round((Date.now() - since) / 1000)));
    tick();
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  }, [call.human_requested_at, call.created_at]);

  useEffect(() => {
    if (silenced) return undefined;
    const ringtone = createRingtone(handover ? "handover" : "incoming");
    ringtone.start();
    ringtoneRef.current = ringtone;
    return () => {
      ringtone.stop();
      ringtoneRef.current = null;
    };
  }, [silenced, handover]);

  const run = useCallback(async (fn) => {
    setBusy(true);
    try {
      return await fn();
    } catch {
      return null;
    } finally {
      setBusy(false);
    }
  }, []);

  const accept = useCallback(async () => {
    // Safari will not play the stream unless a gesture preceded it, and this
    // click is that gesture.
    softphone.primeAudio();
    ringtoneRef.current?.stop();
    // The SERVER decides who won. Only then is the INVITE accepted; a device that
    // lost rejects its own, so the race never moves into the client.
    const won = await run(() => answerCall(callId, deviceId()));
    if (isLive) {
      if (won) await softphone.accept();
      else await softphone.reject();
    }
    if (won) handoverChime();
    onOpenCall?.(callId);
  }, [callId, isLive, onOpenCall, run]);

  const decline = useCallback(async () => {
    ringtoneRef.current?.stop();
    if (isLive) await softphone.reject();
    await run(() => declineCall(callId, deviceId()));
  }, [callId, isLive, run]);

  const silence = useCallback(async () => {
    // SILENCE IS LOCAL. It stops the ringtone here and nothing else — the call
    // stays ringing on every other device.
    setSilenced(true);
    await run(() => silenceCall(callId, deviceId()));
  }, [callId, run]);

  const listen = useCallback(async () => {
    // Arm auto-accept FIRST: Asterisk dials the listen leg the moment the server
    // call returns, and an INVITE that arrives before the client is armed just
    // rings unanswered.
    if (isLive) softphone.expectMonitor();
    const ok = await run(() => listenToCall(callId, deviceId(), false));
    if (!ok && isLive) await softphone.stopMonitor();
    onOpenCall?.(callId);
  }, [callId, isLive, onOpenCall, run]);

  // Accept / Decline / Silence pressed on the notification itself, forwarded by
  // the service worker. Identical path to the buttons, so the server still
  // arbitrates.
  useEffect(() => {
    const onMessage = (event) => {
      const data = event.data || {};
      if (data.type !== "call_action" || data.call_id !== callId) return;
      if (data.action === "accept") accept();
      else if (data.action === "decline") decline();
      else if (data.action === "silence") silence();
    };
    navigator.serviceWorker?.addEventListener("message", onMessage);
    return () => navigator.serviceWorker?.removeEventListener("message", onMessage);
  }, [callId, accept, decline, silence]);

  // Same thing when the app was launched cold by tapping the notification
  // (?call_action=accept&call=<id>) — once, and only for this call.
  const coldDone = useRef(false);
  useEffect(() => {
    if (coldDone.current || coldAction?.callId !== callId) return;
    coldDone.current = true;
    if (coldAction.action === "accept") accept();
    else if (coldAction.action === "decline") decline();
    else if (coldAction.action === "silence") silence();
  }, [coldAction, callId, accept, decline, silence]);

  const tone = handover ? t.warn : t.accent;

  return (
    <Box
      sx={{
        width: { xs: "100%", sm: 348 },
        borderRadius: 3,
        overflow: "hidden",
        bgcolor: t.card,
        border: "1px solid",
        borderColor: t.borderStrong,
        boxShadow: t.shadow,
        animation: `${slideIn} .22s ease-out`,
        pointerEvents: "auto",
      }}
    >
      <Box sx={{ height: 3, bgcolor: tone, opacity: 0.9 }} />
      <Box sx={{ p: 1.75, display: "flex", gap: 1.5, alignItems: "center" }}>
        <Box sx={{ position: "relative", color: tone, flexShrink: 0 }}>
          {!silenced && (
            <Box
              sx={{
                position: "absolute", inset: 0, borderRadius: "50%",
                color: tone, animation: `${pulse} 1.6s ease-out infinite`,
              }}
            />
          )}
          <Box
            sx={{
              width: 44, height: 44, borderRadius: "50%",
              display: "grid", placeItems: "center",
              bgcolor: handover ? t.warnSoft : t.accentSoft, color: tone,
            }}
          >
            {handover ? <HandoverIcon /> : <AcceptIcon />}
          </Box>
        </Box>

        <Box
          onClick={() => onOpenCall?.(callId)}
          sx={{ minWidth: 0, flexGrow: 1, cursor: "pointer" }}
        >
          <Typography sx={{ fontSize: 10.5, fontWeight: 800, letterSpacing: 1, color: tone }}>
            {handover ? "AI → YOU · HANDOVER" : "INCOMING CALL"}
            <span style={{ color: t.faint, fontWeight: 600, marginLeft: 8 }}>
              {String(Math.floor(seconds / 60)).padStart(2, "0")}:{String(seconds % 60).padStart(2, "0")}
            </span>
          </Typography>
          <Typography noWrap sx={{ fontSize: 15.5, fontWeight: 750, color: t.text }}>
            {call.customer_name || `+${call.caller_number}`}
          </Typography>
          <Typography noWrap sx={{ fontSize: 12, color: t.sub }}>
            {call.customer_name ? `+${call.caller_number}` : "new caller"}
            {call.mode === "test" ? " · test" : ""}
            {silenced ? " · silenced here" : ""}
          </Typography>
        </Box>
      </Box>

      <Box
        sx={{
          px: 1.75, pb: 1.75, pt: 0,
          display: "flex", gap: 1, justifyContent: "space-between", alignItems: "center",
        }}
      >
        <RingAction
          label="Accept" filled tone={t.ok} disabled={busy}
          icon={<AcceptIcon fontSize="small" />} onClick={accept}
        />
        <RingAction
          label="Decline" filled tone={t.danger} disabled={busy}
          icon={<DeclineIcon fontSize="small" />} onClick={decline}
        />
        <RingAction
          label="Listen in" tone={t.accent} disabled={busy}
          icon={<ListenIcon fontSize="small" />} onClick={listen}
        />
        <RingAction
          label={silenced ? "Already silenced on this device" : "Silence on this device only"}
          tone={t.faint} disabled={busy || silenced}
          icon={<SilenceIcon fontSize="small" />} onClick={silence}
        />
      </Box>
    </Box>
  );
}

export default function IncomingCallBar({ onOpenCall }) {
  const { dark } = useThemeController();
  const t = useMemo(() => callTokens(dark), [dark]);
  const theme = useMemo(() => makeCallingTheme(dark), [dark]);
  const { user } = useUser();

  // Presence + SIP registration, kept alive for as long as this bar is mounted —
  // which is every page. Without it the server would not even ring this device.
  useCallingDevice(user?.fullName || user?.primaryEmailAddress?.emailAddress || "");

  const [calls, setCalls] = useState([]);
  const reload = useCallback(() => {
    getLive()
      .then((data) => setCalls((data?.calls || []).filter((c) => RINGING.includes(c.status))))
      .catch(() => {});
  }, []);
  useCallingLive(reload);
  useEffect(() => {
    reload();
  }, [reload]);

  // The app was launched cold by tapping the notification: ?call_action=accept.
  // Handing it to the card below is enough — it runs the same path as the button.
  const [coldAction] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get("call_action") ? { action: params.get("call_action"), callId: params.get("call") } : null;
  });
  // Clear the lock-screen notification once nothing is ringing, so a stale
  // "Incoming call" does not sit there after someone else answered.
  const ringingIds = calls.map((c) => c.id).join(",");
  const wasRinging = useRef("");
  useEffect(() => {
    for (const id of wasRinging.current.split(",").filter(Boolean)) {
      if (!ringingIds.split(",").includes(id)) {
        navigator.serviceWorker?.controller?.postMessage({ type: "call_cleared", call_id: id });
      }
    }
    wasRinging.current = ringingIds;
  }, [ringingIds]);

  if (calls.length === 0) return null;

  return (
    <ThemeProvider theme={theme}>
      <Box
        sx={{
          position: "fixed",
          zIndex: 1500,
          top: { xs: 8, sm: 14 },
          right: { xs: 8, sm: 14 },
          left: { xs: 8, sm: "auto" },
          display: "flex",
          flexDirection: "column",
          gap: 1.25,
          pointerEvents: "none",
        }}
      >
        {calls.map((call) => (
          <RingCard key={call.id} call={call} t={t} onOpenCall={onOpenCall} coldAction={coldAction} />
        ))}
      </Box>
    </ThemeProvider>
  );
}
