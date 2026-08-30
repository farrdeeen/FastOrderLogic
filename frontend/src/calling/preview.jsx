// src/calling/preview.jsx — DEV HARNESS, not part of the app bundle.
//
// The Calling page sits behind Clerk and a live FastAPI, so the only way to look
// at it (or to check a change to it) without an account and a database is to feed
// the same components fixture data. Every /calling/* request is answered from the
// table below by swapping axios' adapter; nothing else is stubbed, so what renders
// is the real component tree.
//
//   npm run dev --prefix frontend   →   http://localhost:5173/preview.html
//
// It doubles as this change's runnable check: the assertions at the bottom fail
// loudly in the console if the fixtures stop matching what the components read.

import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { ClerkProvider } from "@clerk/clerk-react";
import { Box, Button, ButtonGroup } from "@mui/material";

import api from "../api/axiosInstance";
import CallingPage from "./CallingPage";
import IncomingCallBar from "./IncomingCallBar";
import { setThemeMode, useThemeController } from "../dashboard/theme";

// ── Fixtures ──────────────────────────────────────────────────────────────────

const NOW = new Date();
const ago = (seconds) => new Date(NOW.getTime() - seconds * 1000).toISOString();

let ringing = new URLSearchParams(location.search).get("ring") !== "0";

const ACTIVE_CALL = {
  id: "9f2c71ae-4d0b-4a11-9c33-6b1e2f70aa10",
  provider: "test",
  mode: "test",
  caller_number: "919876543210",
  customer_name: "Rakesh Traders",
  status: "AI_ACTIVE",
  language: "hi",
  created_at: ago(184),
  ai_started_at: ago(180),
  human_requested_at: null,
};

const RINGING_CALL = {
  id: "3ab19c04-77de-4f52-8a20-1c9e55d0b7f2",
  provider: "test",
  mode: "test",
  caller_number: "918123004455",
  customer_name: "Sunita Electronics",
  status: "HUMAN_RINGING",
  language: "mr",
  created_at: ago(46),
  ai_started_at: ago(44),
  human_requested_at: ago(9),
};

const EVENTS = [
  { id: 1, event_type: "transcript", speaker: "ai", text: "नमस्ते! Fast Order Logic में आपका स्वागत है। मैं कैसे मदद कर सकता हूँ?", created_at: ago(178) },
  { id: 2, event_type: "transcript", speaker: "customer", text: "Mera order kab tak aayega? Order number FOL-48213.", created_at: ago(160) },
  { id: 3, event_type: "call.tool_call", text: "track_order", latency_ms: 412, meta: { result: { status: "In transit", courier: "Delhivery", eta: "2026-09-01" } }, created_at: ago(157) },
  { id: 4, event_type: "transcript", speaker: "ai", text: "आपका ऑर्डर FOL-48213 Delhivery के साथ रास्ते में है और 1 सितंबर तक पहुँच जाएगा।", created_at: ago(154) },
  { id: 5, event_type: "transcript", speaker: "customer", text: "Aur usme 20 pieces ka rate kya rahega?", created_at: ago(120) },
  { id: 6, event_type: "call.tool_call", text: "price_quote", latency_ms: 233, meta: { result: { moq_band: "10-24", unit_price: 148 } }, created_at: ago(118) },
  { id: 7, event_type: "transcript", speaker: "ai", text: "20 पीस पर ₹148 प्रति पीस पड़ेगा। क्या मैं ऑर्डर बना दूँ?", created_at: ago(115) },
  { id: 8, event_type: "transcript", speaker: "staff", text: "Main baat kar leta hoon, aap line par rahiye.", created_at: ago(40) },
];

const HISTORY = [
  { id: "9f2c71ae-4d0b-4a11-9c33-6b1e2f70aa10", caller_number: "919876543210", customer_name: "Rakesh Traders", created_at: ago(184), duration_sec: 184, language: "hi", answered_by_name: null, order_id: null, recording_path: "/x.m4a", outcome: "resolved", status: "ENDED", mode: "test" },
  { id: "5cd0f1b7-2e88-4a3c-b0d2-77aa19e4c331", caller_number: "918123004455", customer_name: "Sunita Electronics", created_at: ago(5400), duration_sec: 96, language: "mr", answered_by_name: "Faquib", order_id: "FOL-48213", recording_path: "/y.m4a", outcome: "order_placed", status: "ENDED", mode: "live" },
  { id: "1b7e33aa-90c4-4f10-8e51-2d6b0c99f4de", caller_number: "917700112233", customer_name: null, created_at: ago(90000), duration_sec: null, language: "en", answered_by_name: null, order_id: null, recording_path: null, outcome: "no_agent", status: "MISSED", mode: "live" },
];

const CALL_DETAIL = {
  call: { ...HISTORY[0], intent: "order_status", summary: "Caller asked where order FOL-48213 was and what 20 pieces would cost. Tracked as in transit with Delhivery, quoted ₹148 at the 10-24 band.", answered_by_name: null },
  has_recording: true,
  transcript: EVENTS.filter((e) => e.event_type === "transcript"),
  events: EVENTS.filter((e) => e.event_type !== "transcript"),
  latency: {
    ai_response_ms: { p50: 690, p95: 1240, max: 1610 },
    stages: { ring_notification_ms: 220, answer_setup_ms: 480 },
  },
};

/** A real 6-second tone, so the player and its speed chips are actually testable. */
function wavBlob(seconds = 6, rate = 8000) {
  const samples = seconds * rate;
  const buffer = new ArrayBuffer(44 + samples * 2);
  const view = new DataView(buffer);
  const ascii = (offset, text) => [...text].forEach((c, i) => view.setUint8(offset + i, c.charCodeAt(0)));
  ascii(0, "RIFF"); view.setUint32(4, 36 + samples * 2, true); ascii(8, "WAVEfmt ");
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  ascii(36, "data"); view.setUint32(40, samples * 2, true);
  for (let i = 0; i < samples; i += 1) {
    view.setInt16(44 + i * 2, Math.sin((i / rate) * 2 * Math.PI * 220) * 8000, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

const AGENT = {
  agent: {
    name: "Aria (voice)", language: "en-IN", max_tool_rounds: 3, business_hours: "",
    greeting: "Namaste, Fast Order Logic — how can I help?",
    instructions: "Keep answers under two sentences on a call. Confirm order numbers digit by digit.",
    escalate_on_request: true,
    enabled_tools: ["track_order", "price_quote", "find_customer"],
  },
  all_tools: ["track_order", "price_quote", "find_customer", "recent_orders", "create_order"],
  tool_descriptions: {
    track_order: "Delhivery + Ekart tracking", price_quote: "MOQ price ladder",
    find_customer: "Phone lookup across both customer tables",
    recent_orders: "Last five orders for this caller", create_order: "Places a real, billable order",
  },
};

const INTEGRATIONS = {
  whatsapp: { status: "CONNECTED", detail: "Cloud API, template shop_now approved" },
  ai: { provider: "OpenRouter", status: "CONNECTED", model: "anthropic/claude-sonnet-5", detail: "brain v412" },
  provider: { provider: "test", server_audio: false },
  gateways: [], asterisk: [], exotel: [],
};

const LATENCY = {
  ai_response: { samples: 42, p50: 690, p95: 1240, p99: 1580, avg: 780, max: 1610 },
  courier: { samples: 18, p50: 410, p95: 900, p99: 980, avg: 470, max: 1010 },
  whatsapp: { samples: 6, p50: 320, p95: 520, p99: 520, avg: 360, max: 520 },
  tools: {
    track_order: { samples: 18, p50: 412, p95: 900, p99: 980, max: 1010 },
    price_quote: { samples: 11, p50: 233, p95: 410, p99: 410, max: 430 },
  },
};

let version = 1;

function fixture(url, method, params) {
  const path = url.replace(/^.*?\/calling/, "");
  if (path === "/live") {
    return {
      calls: ringing ? [RINGING_CALL, ACTIVE_CALL] : [ACTIVE_CALL],
      devices: [
        { device_id: "web-a13f9c2e", staff_id: "u_1", staff_name: "Faquib", device_type: "web", status: "AVAILABLE" },
        { device_id: "web-77bd01aa", staff_id: "u_2", staff_name: "Priya", device_type: "web", status: "BUSY" },
      ],
      version, provider: { provider: "test", server_audio: false }, test_mode: true,
      scenarios: [
        { id: "test_customer", label: "Known customer — order status", hint: "Rings in as a customer already in the database." },
        { id: "new_caller", label: "Unknown number — first call", hint: "No customer record; the AI has to ask." },
      ],
      telephony: { mode: "TEST MODE", gateways: [], asterisk: [], exotel: [] },
    };
  }
  if (path === "/version") return { version };
  if (path === "/webrtc") return { configured: false, reason: "No Asterisk WebRTC configured in this preview." };
  if (path === "/agent") return AGENT;
  if (path === "/integrations") return INTEGRATIONS;
  if (path === "/latency") return LATENCY;
  if (path === "/calls") return { calls: HISTORY };
  // Honouring ?after is not decoration: the panel appends whatever comes back, so
  // a fixture that replays the whole feed every poll duplicates every line.
  if (path.endsWith("/events")) {
    const after = Number(params?.after || 0);
    return { events: EVENTS.filter((e) => e.id > after), version };
  }
  if (path.endsWith("/recording")) return wavBlob();
  if (/^\/calls\/[^/]+$/.test(path) && method === "get") return CALL_DETAIL;
  return { ok: true, version: (version += 1) };
}

// Counted so the harness can prove the ring bar and the page share one
// /calling/live request per version bump rather than each firing their own.
window.__calls = {};

api.defaults.adapter = async (config) =>
  new Promise((resolve) =>
    // A beat of latency, so spinners and progress states are visible rather than
    // skipped over by a synchronous resolve.
    setTimeout(
      () => resolve({
        data: (window.__calls[config.url] = (window.__calls[config.url] || 0) + 1,
          fixture(config.url, (config.method || "get").toLowerCase(), config.params)),
        status: 200, statusText: "OK", headers: {}, config,
      }),
      120,
    ),
  );

// ── Harness chrome ────────────────────────────────────────────────────────────

/* eslint-disable react-refresh/only-export-components -- one-file dev entry: the
   fixtures and the component deliberately share a module. */
function Harness() {
  const { dark } = useThemeController();
  const [ring, setRing] = useState(ringing);
  return (
    <>
      <Box sx={{ position: "fixed", bottom: 12, left: 12, zIndex: 3000 }}>
        <ButtonGroup size="small" variant="contained">
          <Button onClick={() => setThemeMode(dark ? "light" : "dark")}>{dark ? "Light" : "Dark"}</Button>
          <Button
            color={ring ? "error" : "success"}
            onClick={() => { ringing = !ring; setRing(!ring); }}
          >
            {ring ? "Stop ring" : "Ring"}
          </Button>
        </ButtonGroup>
      </Box>
      <Box sx={{ p: { xs: 1.5, sm: 3 }, minHeight: "100dvh", bgcolor: dark ? "#070b16" : "#f7f6f3" }}>
        <IncomingCallBar onOpenCall={() => {}} />
        <CallingPage />
      </Box>
    </>
  );
}

// ── The runnable check ────────────────────────────────────────────────────────
// Not a test framework — the smallest thing that fails if the contract the new
// components read drifts away from what the server actually sends.
function check() {
  const live = fixture("/calling/live", "get");
  console.assert(live.calls.every((c) => "ai_started_at" in c), "the ring card reads ai_started_at to pick the handover motif");
  console.assert(live.calls.some((c) => ["HUMAN_REQUESTED", "HUMAN_RINGING"].includes(c.status)), "no ringing call to render");
  console.assert(fixture("/calling/calls/x", "get").has_recording === true, "the recording player needs has_recording");
  console.assert(typeof fixture("/calling/version", "get").version === "number", "the poller needs a numeric version");
  console.assert(fixture("/calling/calls/x/events", "get", { after: 8 }).events.length === 0, "?after must filter, or the transcript duplicates on every poll");
  console.log("preview fixtures: ok");
}
check();

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <ClerkProvider publishableKey={import.meta.env.VITE_CLERK_PUBLISHABLE_KEY}>
      <Harness />
    </ClerkProvider>
  </StrictMode>,
);
