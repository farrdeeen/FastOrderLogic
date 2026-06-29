// src/dashboard/ThemeFx.jsx
// Theme UI pieces: the System/Light/Dark toggle and the animated sci-fi
// backdrop. Styling + keyframes live in ./theme.js (injectDashChrome).

/* ── Toggle button (cycles System → Light → Dark) ───────────────────────────── */
export function ThemeToggle({ mode, setMode }) {
  const next =
    mode === "system" ? "light" : mode === "light" ? "dark" : "system";
  const icon = mode === "system" ? "🖥️" : mode === "light" ? "☀️" : "🌙";
  const label = mode === "system" ? "Auto" : mode === "light" ? "Light" : "Dark";
  return (
    <button
      type="button"
      onClick={() => setMode(next)}
      title={`Theme: ${label} — click to switch to ${next}`}
      className="dt-toggle"
      aria-label={`Theme ${label}, switch to ${next}`}
    >
      <span className="dt-tog-icon" aria-hidden="true">
        {icon}
      </span>
      <span className="dt-tog-label">{label}</span>
    </button>
  );
}

/* ── Animated alien / sci-fi backdrop (rendered only in dark mode) ──────────── */
export function DashFx() {
  return (
    <div className="dt-fx" aria-hidden="true">
      <div className="dt-fx-aurora" />
      <div className="dt-fx-floor" />
      <div className="dt-fx-grid" />
      <div className="dt-fx-stars" />
      <div className="dt-fx-beam" />
      <div className="dt-fx-vignette" />
    </div>
  );
}
