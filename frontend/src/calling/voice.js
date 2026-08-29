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

export const speechSupported = () =>
  typeof window !== "undefined" &&
  !!(window.SpeechRecognition || window.webkitSpeechRecognition);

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

/** Speak text. Resolves when finished or interrupted. */
export function speak(text, { lang = "en-IN", onStart, onEnd } = {}) {
  if (!synthSupported() || !text) return Promise.resolve();
  return new Promise((resolve) => {
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = lang;
    utterance.rate = 1.05;
    // Ask for a voice that actually speaks this language. Without this the engine
    // falls back to the default voice, which reads Devanagari with an English
    // phoneme set — intelligible to nobody. An exact locale match wins; failing
    // that any voice for the base language; failing that we leave it to the engine
    // and the `lang` hint above.
    try {
      const voices = window.speechSynthesis.getVoices() || [];
      const base = lang.split("-")[0];
      const match =
        voices.find((v) => v.lang?.replace("_", "-") === lang) ||
        voices.find((v) => v.lang?.replace("_", "-").startsWith(`${base}-`));
      if (match) utterance.voice = match;
    } catch {
      /* voice list unavailable — the lang hint still applies */
    }
    const finish = () => {
      onEnd?.();
      resolve();
    };
    utterance.onstart = () => onStart?.();
    utterance.onend = finish;
    utterance.onerror = finish;
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utterance);
  });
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
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) return null;
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    return null;
  }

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
      stream.getTracks().forEach((track) => track.stop());
      return null;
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
