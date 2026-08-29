// src/calling/voice.js
// The audio path for Phase 1 — speech in, speech out, ringtone, recording.
//
// WHY THIS IS IN THE BROWSER AND NOT ON THE SERVER
//   This project's LLM wallet is OpenRouter (services/ai_service.py); there is no
//   OpenAI account, and OpenRouter has no realtime speech-to-speech endpoint.
//   Standing one up would mean a second, unrelated billing relationship, which is
//   exactly what the brief rules out. The browser's own speech engines are free,
//   need no key, and — the part that actually matters — they STREAM: recognition
//   emits interim results while the caller is still talking, and synthesis can be
//   cancelled mid-word. That is what makes barge-in and natural turn-taking work.
//
//   So the round trip is: browser streams speech → server runs the LLM turn with
//   tools → browser speaks the answer. Only the reasoning step is a request, and
//   it is measured (ai_response_latency_ms).
//
//   When Asterisk lands, this file is what gets replaced. Nothing else does: the
//   call state, the tools, the transcript and the REST contract are all unaware
//   that audio was ever a browser's problem.
//
// No dependencies — SpeechRecognition, speechSynthesis, MediaRecorder and
// AudioContext are all platform features.

import { getMic } from "./permissions";

/**
 * Whether speech recognition is present AND actually usable.
 *
 * Safari is the reason this is two questions rather than one. macOS Safari 14.1+
 * DEFINES webkitSpeechRecognition, so a feature check says yes — but it needs a
 * separate "Speech Recognition" permission, it does not work at all in an iOS
 * home-screen PWA, and when it fails it fails SILENTLY: no error, no result, the
 * mic button just sits there looking armed. Reporting it as supported is worse
 * than reporting it as missing, because the user has no way to tell the
 * difference between a broken mic and a broken app.
 */
export const speechSupported = () => {
  if (typeof window === "undefined") return false;
  if (!(window.SpeechRecognition || window.webkitSpeechRecognition)) return false;
  const ua = navigator.userAgent;
  const isWebKit = /Safari/.test(ua) && !/Chrome|Chromium|Edg|OPR/.test(ua);
  const isIos =
    /iPad|iPhone|iPod/.test(ua) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  return !isWebKit && !isIos;
};

/** Why speech is unavailable, in words a person can act on. */
export const speechBlockedReason = () => {
  if (typeof window === "undefined") return "";
  if (speechSupported()) return "";
  const ua = navigator.userAgent;
  const isIos =
    /iPad|iPhone|iPod/.test(ua) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  if (isIos) return "iPhone and iPad cannot do speech recognition in a web app — Apple does not expose it.";
  if (/Safari/.test(ua)) return "Safari cannot do speech recognition reliably. Use Chrome or Edge to speak.";
  return "This browser has no speech recognition.";
};

export const synthSupported = () =>
  typeof window !== "undefined" && "speechSynthesis" in window;

/**
 * Continuous speech recognition with barge-in.
 *
 * `onInterim` fires while the caller is mid-sentence — that is the barge-in
 * signal, and the caller of this module uses it to cancel whatever the AI is
 * saying. `onFinal` fires when they stop, which is also the silence detection:
 * the platform decides an utterance ended, so there is no VAD to tune.
 */
export function createListener({ lang = "en-IN", onInterim, onFinal, onError }) {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) return null;

  const recognition = new Recognition();
  recognition.lang = lang;
  recognition.continuous = true;
  recognition.interimResults = true;
  let wanted = false;

  recognition.onresult = (event) => {
    let interim = "";
    for (let i = event.resultIndex; i < event.results.length; i += 1) {
      const result = event.results[i];
      const text = (result[0]?.transcript || "").trim();
      if (!text) continue;
      if (result.isFinal) onFinal?.(text);
      else interim += ` ${text}`;
    }
    if (interim.trim()) onInterim?.(interim.trim());
  };

  recognition.onerror = (event) => {
    // "no-speech" and "aborted" are the engine's normal idle noises, not faults.
    if (event.error !== "no-speech" && event.error !== "aborted") onError?.(event.error);
  };

  // Chrome stops recognition on its own after a silence; restart while the call
  // is still up, otherwise the caller goes mute halfway through a conversation.
  recognition.onend = () => {
    if (!wanted) return;
    try {
      recognition.start();
    } catch {
      /* already starting — harmless */
    }
  };

  return {
    start() {
      wanted = true;
      try {
        recognition.start();
      } catch {
        /* already running */
      }
    },
    stop() {
      wanted = false;
      try {
        recognition.stop();
      } catch {
        /* already stopped */
      }
    },
    /**
     * Retune recognition to the language the caller turned out to be speaking.
     *
     * `lang` cannot be changed on a running recognition session, so this restarts
     * it. That is the whole reason the server returns a locale from every turn:
     * a caller who opens in English and switches to Marathi is only heard in
     * Marathi once the engine is listening for Marathi. The first utterance is
     * always heard in the configured start locale — an unavoidable property of
     * browser speech recognition, not a shortcut.
     */
    setLang(next) {
      if (!next || next === recognition.lang) return;
      recognition.lang = next;
      if (!wanted) return;
      try {
        recognition.stop(); // onend restarts it with the new language
      } catch {
        /* not running */
      }
    },
    get lang() {
      return recognition.lang;
    },
  };
}

// ── Choosing a voice ──────────────────────────────────────────────────────────
//
// The default voice is the reason it sounds like a screen reader. Every platform
// ships two tiers: a small compact voice (the default) and a much better neural
// one that is present but never picked unless you ask for it by name.
//
//   Chrome/Android → "Google …" voices are neural; the rest are eSpeak-grade.
//   iOS/macOS      → "Siri", "Enhanced" and "Premium" variants; "Compact" is the
//                    robotic one, and it is what you get by default.
//   Windows        → "Microsoft … Online (Natural)" are neural.
//
// Ranked rather than hardcoded, because the list differs per device and per
// installed language pack.

const GOOD = [
  [/siri/i, 100],
  [/premium|enhanced/i, 90],
  [/\bnatural\b|online \(natural\)/i, 85],
  [/^google/i, 80],
  [/neural|wavenet|journey/i, 75],
  [/microsoft/i, 40],
];
const BAD = [[/compact|espeak|pico|festival/i, -60]];

function scoreVoice(voice, lang) {
  const name = voice.name || "";
  const vlang = (voice.lang || "").replace("_", "-");
  let score = 0;
  if (vlang === lang) score += 60;
  else if (vlang.split("-")[0] === lang.split("-")[0]) score += 30;
  else return -1000; // wrong language is never acceptable, however nice it sounds
  for (const [re, points] of [...GOOD, ...BAD]) if (re.test(name)) score += points;
  if (voice.localService === false) score += 10; // cloud voices are the better ones
  return score;
}

let cachedVoices = [];
function voiceList() {
  if (!cachedVoices.length) cachedVoices = window.speechSynthesis.getVoices() || [];
  return cachedVoices;
}
if (typeof window !== "undefined" && window.speechSynthesis) {
  // The list is empty on first call in Chrome until this fires.
  window.speechSynthesis.onvoiceschanged = () => {
    cachedVoices = window.speechSynthesis.getVoices() || [];
  };
}

export function pickVoice(lang = "en-IN") {
  const ranked = voiceList()
    .map((v) => [scoreVoice(v, lang), v])
    .filter(([score]) => score > -1000)
    .sort((a, b) => b[0] - a[0]);
  return ranked.length ? ranked[0][1] : null;
}

/** Split into speakable chunks so long replies get natural breaths, not a monotone run. */
function sentences(text) {
  return String(text)
    .replace(/\s+/g, " ")
    .split(/(?<=[.!?।])\s+/)
    .map((part) => part.trim())
    .filter(Boolean);
}

/**
 * Speak text. Resolves when finished or interrupted.
 *
 * Sentence-by-sentence with a short gap between them: one long utterance is what
 * makes every engine sound flat, because it gets no phrase boundaries to work
 * with. Rate sits just under 1 — the old 1.05 was clipping consonants, which
 * reads as "robotic" more than the voice itself does.
 */
export function speak(text, { lang = "en-IN", onStart, onEnd } = {}) {
  if (!synthSupported() || !text) return Promise.resolve();
  const parts = sentences(text);
  if (!parts.length) return Promise.resolve();

  const voice = pickVoice(lang);
  window.speechSynthesis.cancel();
  onStart?.();

  return new Promise((resolve) => {
    let index = 0;
    let stopped = false;
    const finish = () => {
      if (stopped) return;
      stopped = true;
      onEnd?.();
      resolve();
    };
    const next = () => {
      if (stopped) return;
      if (index >= parts.length) return finish();
      const utterance = new SpeechSynthesisUtterance(parts[index++]);
      utterance.lang = lang;
      if (voice) utterance.voice = voice;
      utterance.rate = 0.98;
      utterance.pitch = 1.0;
      utterance.volume = 1.0;
      utterance.onend = () => setTimeout(next, 90); // the breath between sentences
      utterance.onerror = finish;
      window.speechSynthesis.speak(utterance);
    };
    next();
  });
}

/** Which voice a caller will actually hear — shown in the UI so it is diagnosable. */
export function voiceLabel(lang = "en-IN") {
  const voice = pickVoice(lang);
  return voice ? `${voice.name} (${voice.lang})` : "device default";
}

/** Cut the AI off mid-word. This is barge-in. */
export function stopSpeaking() {
  if (synthSupported()) window.speechSynthesis.cancel();
}

/**
 * Record the call to a real audio file.
 *
 * KNOWN LIMIT, stated rather than papered over: this captures the microphone —
 * the caller's side. The AI's voice is synthesised inside the browser's audio
 * output and cannot be captured from a page without screen/tab capture consent.
 * The AI's every word is in the transcript, which is the searchable record;
 * Asterisk will record both legs server-side and land the file in the same place.
 */
export async function startRecorder() {
  // The SHARED stream from permissions.js — never a fresh getUserMedia. A second
  // request is a second permission decision to the browser, which is what made
  // staff re-approve the microphone on every single call.
  const stream = await getMic();
  if (!stream) return null;

  // Prefer MP4/AAC where the browser can produce it (Safari can, and it is the
  // one container every device plays). Chrome only offers WebM/Opus, which the
  // server converts to AAC on upload so the recording is playable on a phone.
  const preferred = [
    "audio/mp4",
    "audio/mp4;codecs=mp4a.40.2",
    "audio/webm;codecs=opus",
    "audio/webm",
  ].find((type) => {
    try {
      return MediaRecorder.isTypeSupported(type);
    } catch {
      return false;
    }
  });

  let recorder;
  try {
    recorder = preferred ? new MediaRecorder(stream, { mimeType: preferred }) : new MediaRecorder(stream);
  } catch {
    try {
      recorder = new MediaRecorder(stream);
    } catch {
      return null;   // the stream is shared — never stop it here
    }
  }

  const chunks = [];
  const startedAt = Date.now();
  recorder.ondataavailable = (event) => {
    if (event.data?.size) chunks.push(event.data);
  };
  recorder.start(1000);

  return {
    stream,
    stop: () =>
      new Promise((resolve) => {
        const finish = () => {
          stream.getTracks().forEach((track) => track.stop());
          const type = recorder.mimeType || "audio/webm";
          resolve({
            blob: new Blob(chunks, { type }),
            // The server keys its conversion off this, so send the real container.
            extension: type.includes("mp4") ? "m4a" : "webm",
            seconds: (Date.now() - startedAt) / 1000,
          });
        };
        if (recorder.state === "inactive") return finish();
        recorder.onstop = finish;
        recorder.stop();
      }),
  };
}

/**
 * The two tones a staff device makes, deliberately unmistakable from each other.
 *
 *   "incoming"  the standard Indian double-ring — two low tones, 3 s apart.
 *               A call arriving at a human in the ordinary way.
 *   "handover"  a RISING three-note motif on a brighter waveform, repeating twice
 *               as often. It means something different and has to sound different:
 *               the AI has been talking to this customer and is handing them over
 *               mid-conversation, so whoever answers is joining a call already in
 *               progress rather than starting one.
 *
 * Synthesised rather than shipped as audio files — an oscillator is four lines,
 * an asset is two binaries in the repo and a fetch the CSP has to allow.
 */
export function createRingtone(kind = "incoming") {
  const handover = kind === "handover";
  let context = null;
  let timer = null;

  const tone = (frequency, at, length, type, peak) => {
    const oscillator = context.createOscillator();
    const gain = context.createGain();
    oscillator.type = type;
    oscillator.frequency.value = frequency;
    gain.gain.setValueAtTime(0.0001, at);
    gain.gain.exponentialRampToValueAtTime(peak, at + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, at + length);
    oscillator.connect(gain).connect(context.destination);
    oscillator.start(at);
    oscillator.stop(at + length + 0.02);
  };

  const pulse = () => {
    if (!context) return;
    const now = context.currentTime;
    if (handover) {
      // Rising A4 → C#5 → E5. Ascending reads as "coming to you", and the
      // triangle wave sits well clear of the ring's sine.
      [440, 554, 659].forEach((f, i) => tone(f, now + i * 0.13, 0.12, "triangle", 0.16));
    } else {
      [400, 450].forEach((f, i) => tone(f, now + i * 0.4, 0.36, "sine", 0.18));
    }
  };

  return {
    kind,
    start() {
      if (timer) return;
      try {
        context = new (window.AudioContext || window.webkitAudioContext)();
      } catch {
        return;
      }
      // iOS starts every AudioContext suspended until a user gesture. Staff have
      // tapped something to get here, so a resume() normally succeeds; if it does
      // not, the on-screen ringing state is still correct — only the sound waits.
      if (context.state === "suspended") context.resume().catch(() => {});
      pulse();
      timer = setInterval(pulse, handover ? 1500 : 3000);
    },
    stop() {
      clearInterval(timer);
      timer = null;
      try {
        context?.close();
      } catch {
        /* noop */
      }
      context = null;
    },
  };
}

/**
 * One-shot confirmation the moment a takeover completes — a short rising pair, so
 * the staff member who won the race hears that they now hold the call even if
 * they were not looking at the screen.
 */
export function handoverChime() {
  let context;
  try {
    context = new (window.AudioContext || window.webkitAudioContext)();
  } catch {
    return;
  }
  const now = context.currentTime;
  [523, 784].forEach((frequency, index) => {
    const oscillator = context.createOscillator();
    const gain = context.createGain();
    oscillator.type = "triangle";
    oscillator.frequency.value = frequency;
    const at = now + index * 0.11;
    gain.gain.setValueAtTime(0.0001, at);
    gain.gain.exponentialRampToValueAtTime(0.2, at + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.2);
    oscillator.connect(gain).connect(context.destination);
    oscillator.start(at);
    oscillator.stop(at + 0.22);
  });
  setTimeout(() => {
    try {
      context.close();
    } catch {
      /* noop */
    }
  }, 800);
}
