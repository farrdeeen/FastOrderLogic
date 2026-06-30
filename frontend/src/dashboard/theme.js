// src/dashboard/theme.js
// Dashboard theming logic (no JSX): system/light/dark controller, the resolved
// `dark` context, the injected stylesheet (CSS variables + sci-fi animations)
// and the chart palette. Light mode keeps the original look — page bg stays
// transparent and every token maps back to the old hex values.
// UI pieces (toggle + animated background) live in ./ThemeFx.jsx.

import { createContext, useContext, useEffect, useReducer } from "react";

const THEME_KEY = "fol_dash_theme"; // "system" | "light" | "dark"

/* ── Shared theme store ──────────────────────────────────────────────────────
   A tiny module-level store (not per-component state) so every consumer — the
   dashboard AND the app sidebar — stays in sync and re-renders the instant the
   toggle is clicked anywhere. Also tracks the OS default live. */
const readStoredMode = () => {
  try {
    return localStorage.getItem(THEME_KEY) || "system";
  } catch {
    return "system";
  }
};
const systemDark = () =>
  typeof window !== "undefined" &&
  window.matchMedia &&
  window.matchMedia("(prefers-color-scheme: dark)").matches;

let _mode = readStoredMode();
let _sysDark = systemDark();
const _subs = new Set();
const _emit = () => _subs.forEach((f) => f());

if (typeof window !== "undefined" && window.matchMedia) {
  const q = window.matchMedia("(prefers-color-scheme: dark)");
  const onSys = (e) => {
    _sysDark = e.matches;
    if (_mode === "system") _emit();
  };
  if (q.addEventListener) q.addEventListener("change", onSys);
  else if (q.addListener) q.addListener(onSys); // older Safari
}

export function setThemeMode(mode) {
  _mode = mode;
  try {
    localStorage.setItem(THEME_KEY, mode);
  } catch {
    /* ignore */
  }
  _emit();
}

export const resolveDark = () =>
  _mode === "system" ? _sysDark : _mode === "dark";

/* ── Controller hook: subscribes to the shared store ────────────────────────── */
export function useThemeController() {
  const [, force] = useReducer((x) => x + 1, 0);
  useEffect(() => {
    _subs.add(force);
    return () => {
      _subs.delete(force);
    };
  }, []);
  return { mode: _mode, setMode: setThemeMode, dark: resolveDark() };
}

/* ── Context: components read the resolved dark flag ────────────────────────── */
export const DashThemeContext = createContext(false);
export const useDashDark = () => useContext(DashThemeContext);

/* ── One-time injected stylesheet: tokens (light + dark) + animations ───────── */
const CHROME_CSS = `
.fol-dash {
  /* ── Light tokens (identical to the original hard-coded values) ── */
  --dt-pageBg: transparent;
  --dt-text:  #0f172a;
  --dt-text2: #334155;
  --dt-text3: #475569;
  --dt-text4: #64748b;
  --dt-text5: #94a3b8;
  --dt-surface:    #ffffff;
  --dt-surface2:   #f8fafc;
  --dt-surfaceAlt: #fafbfc;
  --dt-border:  #eef1f6;
  --dt-border2: #e2e8f0;
  --dt-border3: #cbd5e1;
  --dt-borderSoft: #f4f6f9;
  --dt-accent:  #4f46e5;
  --dt-accent2: #4338ca;
  --dt-danger:       #dc2626;
  --dt-dangerFg:     #991b1b;
  --dt-dangerBg:     #fee2e2;
  --dt-dangerBorder: #fecaca;
  --dt-redText:      #b91c1c;
  --dt-errBg:        #fef2f2;
  --dt-errRowBg:     #fff5f5;
  --dt-successFg:     #166534;
  --dt-okBg:          #f0fdf4;
  --dt-successBorder: #bbf7d0;
  --dt-warnFg:   #92400e;
  --dt-warnDeep: #78350f;
  --dt-warnBg:   #fffbeb;
  --dt-warnBorder: #fde68a;
  --dt-infoFg: #1e40af;
  --dt-infoBg: #dbeafe;
  --dt-green:  #10b981;

  position: relative;
  isolation: isolate;
  min-height: 100%;
  color: var(--dt-text);
  background: var(--dt-pageBg);
  transition: background .45s ease, color .35s ease;
}

.fol-dash[data-theme="dark"] {
  --dt-pageBg:
    radial-gradient(900px 620px at 12% -8%, rgba(99,102,241,0.20), transparent 60%),
    radial-gradient(820px 600px at 96% 0%, rgba(139,92,246,0.16), transparent 55%),
    radial-gradient(760px 720px at 70% 110%, rgba(34,211,238,0.10), transparent 60%),
    linear-gradient(180deg, #0a0f1e 0%, #070b16 58%, #05070f 100%);
  --dt-text:  #eef2fb;
  --dt-text2: #cdd6e8;
  --dt-text3: #b3bed4;
  --dt-text4: #95a1bd;
  --dt-text5: #8593b0;
  --dt-surface:    rgba(15,21,38,0.93);
  --dt-surface2:   rgba(148,163,184,0.06);
  --dt-surfaceAlt: rgba(148,163,184,0.05);
  --dt-border:  rgba(148,163,184,0.14);
  --dt-border2: rgba(148,163,184,0.18);
  --dt-border3: rgba(148,163,184,0.30);
  --dt-borderSoft: rgba(148,163,184,0.10);
  --dt-accent:  #818cf8;
  --dt-accent2: #6f6cff;
  --dt-danger:       #fb7185;
  --dt-dangerFg:     #ff8fa0;
  --dt-dangerBg:     rgba(244,63,94,0.16);
  --dt-dangerBorder: rgba(244,63,94,0.32);
  --dt-redText:      #ff8fa0;
  --dt-errBg:        rgba(244,63,94,0.12);
  --dt-errRowBg:     rgba(244,63,94,0.09);
  --dt-successFg:     #5fe39a;
  --dt-okBg:          rgba(34,197,94,0.13);
  --dt-successBorder: rgba(34,197,94,0.30);
  --dt-warnFg:   #fbbf24;
  --dt-warnDeep: #fcd34d;
  --dt-warnBg:   rgba(245,158,11,0.14);
  --dt-warnBorder: rgba(245,158,11,0.30);
  --dt-infoFg: #80b3ff;
  --dt-infoBg: rgba(59,130,246,0.18);
  --dt-green:  #34d399;
}

/* ── Theme toggle ── */
.fol-dash .dt-toggle {
  display: inline-flex; align-items: center; gap: 7px;
  font-family: inherit; font-size: 12px; font-weight: 700;
  padding: 7px 13px; border-radius: 9px; cursor: pointer;
  color: var(--dt-text3);
  border: 1px solid var(--dt-border2);
  background: var(--dt-surface);
  transition: transform .15s ease, box-shadow .25s ease, border-color .2s ease, color .2s ease;
  white-space: nowrap;
}
.fol-dash .dt-toggle:hover { transform: translateY(-1px); }
.fol-dash[data-theme="dark"] .dt-toggle {
  border-color: rgba(129,140,248,0.40);
  color: #c6d0e4;
  box-shadow: 0 0 0 1px rgba(129,140,248,0.10), 0 8px 22px -12px rgba(129,140,248,0.65);
}
.fol-dash[data-theme="dark"] .dt-toggle:hover {
  box-shadow: 0 0 0 1px rgba(129,140,248,0.35), 0 10px 26px -10px rgba(129,140,248,0.85);
}
.dt-tog-icon { font-size: 13px; line-height: 1; }
@media (max-width: 560px) { .dt-tog-label { display: none; } }

/* ════════════════════════════════════════════════════════════════════════════
   ALIEN / SCI-FI BACKDROP (dark only) — animated layers behind the content.
   Readability is protected by: content sits on ~82% opaque cards, and the
   .dt-fx-vignette darkens the edges. All layers are pointer-events:none.
   ════════════════════════════════════════════════════════════════════════════ */
.dt-fx { position: absolute; inset: 0; overflow: hidden; pointer-events: none; z-index: 0; }
.dt-fx > * { position: absolute; will-change: transform, opacity, filter; }

/* 1 — Aurora: saturated alien plasma blobs that drift, breathe AND shift hue.
   Kept dim so text over the cards stays readable. */
.dt-fx-aurora {
  inset: -35%;
  opacity: 0.7;
  background:
    radial-gradient(34% 34% at 20% 24%, rgba(124,58,237,0.34), transparent 60%),
    radial-gradient(30% 30% at 80% 18%, rgba(34,211,238,0.28), transparent 60%),
    radial-gradient(40% 40% at 66% 90%, rgba(236,72,153,0.24), transparent 62%),
    radial-gradient(28% 28% at 36% 72%, rgba(74,222,128,0.16), transparent 60%);
  animation: dt-aurora 26s ease-in-out infinite alternate;
}

/* 2 — Tron floor: a perspective grid receding toward the horizon */
.dt-fx-floor {
  left: -30%; right: -30%; bottom: -12%; height: 62%;
  background-image:
    repeating-linear-gradient(90deg, rgba(56,189,248,0.20) 0 1px, transparent 1px 70px),
    repeating-linear-gradient(0deg,  rgba(56,189,248,0.20) 0 1px, transparent 1px 70px);
  transform: perspective(420px) rotateX(64deg);
  transform-origin: center bottom;
  -webkit-mask-image: linear-gradient(to top, #000 2%, transparent 72%);
  mask-image: linear-gradient(to top, #000 2%, transparent 72%);
  opacity: 0.34;
  animation: dt-floor 6s linear infinite;
}

/* 3 — Faint full-screen grid (HUD lattice) */
.dt-fx-grid {
  inset: -2px;
  background-image:
    linear-gradient(rgba(129,140,248,0.09) 1px, transparent 1px),
    linear-gradient(90deg, rgba(129,140,248,0.09) 1px, transparent 1px);
  background-size: 48px 48px;
  -webkit-mask-image: radial-gradient(140% 90% at 50% -10%, #000 22%, transparent 78%);
  mask-image: radial-gradient(140% 90% at 50% -10%, #000 22%, transparent 78%);
  opacity: 0.4;
  animation: dt-grid 22s linear infinite;
}

/* 4 — Drifting twinkling particles (alien dust) */
.dt-fx-stars {
  inset: -10% 0;
  opacity: 0.7;
  background-image:
    radial-gradient(1.5px 1.5px at 12% 22%, rgba(255,255,255,0.65), transparent),
    radial-gradient(1.3px 1.3px at 34% 64%, rgba(186,230,253,0.60), transparent),
    radial-gradient(1.6px 1.6px at 58% 18%, rgba(216,180,254,0.55), transparent),
    radial-gradient(1.3px 1.3px at 74% 78%, rgba(153,246,228,0.55), transparent),
    radial-gradient(1.4px 1.4px at 88% 36%, rgba(255,255,255,0.55), transparent),
    radial-gradient(1.2px 1.2px at 46% 88%, rgba(199,210,254,0.50), transparent),
    radial-gradient(1.3px 1.3px at 24% 48%, rgba(255,255,255,0.45), transparent),
    radial-gradient(1.2px 1.2px at 66% 52%, rgba(186,230,253,0.45), transparent);
  animation: dt-stars 12s ease-in-out infinite;
}

/* 5 — Sweeping diagonal scanner beam */
.dt-fx-beam {
  top: -60%; left: -40%; width: 55%; height: 220%;
  background: linear-gradient(100deg, transparent, rgba(186,230,253,0.06) 44%, rgba(224,242,254,0.13) 50%, rgba(186,230,253,0.06) 56%, transparent);
  filter: blur(7px);
  transform: rotate(9deg) translateX(0);
  animation: dt-beam 11s ease-in-out infinite;
}

/* 6 — Edge vignette: depth + keeps text near the edges readable */
.dt-fx-vignette {
  inset: 0;
  background: radial-gradient(135% 90% at 50% 28%, transparent 44%, rgba(2,4,10,0.70) 100%);
}

@keyframes dt-aurora {
  0%   { transform: translate3d(0,0,0) scale(1);        filter: blur(42px) saturate(155%) hue-rotate(0deg); }
  50%  { transform: translate3d(4%,-2.5%,0) scale(1.14); filter: blur(50px) saturate(175%) hue-rotate(150deg); }
  100% { transform: translate3d(-3%,3.5%,0) scale(1.08); filter: blur(44px) saturate(160%) hue-rotate(300deg); }
}
@keyframes dt-floor {
  from { background-position: 0 0, 0 0; }
  to   { background-position: 0 0, 0 70px; }
}
@keyframes dt-grid {
  from { background-position: 0 0, 0 0; }
  to   { background-position: 48px 96px, 96px 48px; }
}
@keyframes dt-stars {
  0%, 100% { transform: translateY(0);     opacity: 0.5; }
  50%      { transform: translateY(-26px); opacity: 0.9; }
}
@keyframes dt-beam {
  0%   { transform: rotate(9deg) translateX(-20%); opacity: 0; }
  12%  { opacity: 1; }
  55%  { transform: rotate(9deg) translateX(360%); opacity: 0.7; }
  78%, 100% { transform: rotate(9deg) translateX(360%); opacity: 0; }
}
@media (prefers-reduced-motion: reduce) {
  .dt-fx-aurora, .dt-fx-floor, .dt-fx-grid, .dt-fx-stars, .dt-fx-beam { animation: none !important; }
}
`;

export function injectDashChrome() {
  if (typeof document === "undefined") return;
  const existing = document.getElementById("fol-dash-chrome");
  if (existing) {
    if (existing.textContent !== CHROME_CSS) existing.textContent = CHROME_CSS;
    return;
  }
  const s = document.createElement("style");
  s.id = "fol-dash-chrome";
  s.textContent = CHROME_CSS;
  document.head.appendChild(s);
}

/* ── Chart palette (SVG fills are attributes, so colours come from JS) ───────── */
export function chartTheme(dark) {
  return dark
    ? {
        cardBg: "rgba(15,21,38,0.92)",
        cardBorder: "1px solid rgba(129,140,248,0.20)",
        cardShadow: "0 1px 2px rgba(0,0,0,0.45), 0 18px 40px -22px rgba(0,0,0,0.9), 0 0 60px -34px rgba(124,58,237,0.55)",
        grid: "rgba(148,163,184,0.16)",
        baseline: "rgba(148,163,184,0.26)",
        axis: "#9aa6c2",
        legend: "#b7c1d6",
        labMuted: "#94a0bb",
        heading: "#e9eef8",
        kpiValue: "#f1f5fb",
        kpiTitle: "#7c89a3",
        kpiRow: "#aab6cf",
        hover: "#818cf8",
        apprBar: "#818cf8",
        pendBar: "#3b4170",
        newLine: "#34d399",
        repeatLine: "#fbbf24",
        growUp: "#34d399",
        growDown: "#fb7185",
        growFlat: "#8090ad",
        convHigh: "#34d399",
        convMid: "#fbbf24",
        convLow: "#fb7185",
        chOther: "#7c89a3",
        track: "rgba(148,163,184,0.18)",
        periodBorder: "rgba(148,163,184,0.24)",
        periodText: "#aab6cf",
        periodActiveBg: "#6366f1",
        periodActiveBorder: "#6366f1",
        periodActiveText: "#fff",
        tipBg: "#0b1020",
        CH: [
          { k: "Wix", c: "#f87171" },
          { k: "mTm Store", c: "#34d399" },
          { k: "AI Assistant", c: "#a5b4fc" },
          { k: "Offline", c: "#60a5fa" },
        ],
      }
    : {
        cardBg: "#fff",
        cardBorder: "1px solid #e8eaf0",
        cardShadow: "0 1px 3px rgba(16,24,40,0.04)",
        grid: "#f1f5f9",
        baseline: "#e2e8f0",
        axis: "#94a3b8",
        legend: "#475569",
        labMuted: "#94a3b8",
        heading: "#0f172a",
        kpiValue: "#0f172a",
        kpiTitle: "#94a3b8",
        kpiRow: "#64748b",
        hover: "#6366f1",
        apprBar: "#4f46e5",
        pendBar: "#c7d2fe",
        newLine: "#10b981",
        repeatLine: "#f59e0b",
        growUp: "#16a34a",
        growDown: "#ef4444",
        growFlat: "#94a3b8",
        convHigh: "#16a34a",
        convMid: "#d97706",
        convLow: "#dc2626",
        chOther: "#94a3b8",
        track: "#e2e8f0",
        periodBorder: "#e2e8f0",
        periodText: "#475569",
        periodActiveBg: "#6366f1",
        periodActiveBorder: "#6366f1",
        periodActiveText: "#fff",
        tipBg: "#0f172a",
        CH: [
          { k: "Wix", c: "#ef4444" },
          { k: "mTm Store", c: "#16a34a" },
          { k: "AI Assistant", c: "#111827" },
          { k: "Offline", c: "#2563eb" },
        ],
      };
}
