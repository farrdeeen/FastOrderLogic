# Sales Overview chart changes — 2026-06-30

All edits are in `SalesOverviewSection.jsx`. No chart series **colours** were
changed (Wix/mTm/AI/Offline bars, Approved/Pending bars, New/Repeat trend lines
all keep their original hex values). New text/lines reuse the existing axis-grey
`#94a3b8` and border-grey `#e2e8f0` already used elsewhere in the file.

## Dark mode (2026-06-30) — separate feature, see `theme.js` + `ThemeFx.jsx`

A dashboard-wide light/dark/system theme was added. Mechanics:
- `theme.js` — controller (`useThemeController`, persisted to `localStorage`,
  matches the OS via `prefers-color-scheme`), `DashThemeContext`/`useDashDark`,
  `injectDashChrome()` (CSS variables for light+dark + the sci-fi animations),
  and `chartTheme(dark)` (the chart palette — SVG fills are attributes so the
  colours come from JS, not CSS vars).
- `ThemeFx.jsx` — the `ThemeToggle` button (next to Refresh) + animated `DashFx`
  backdrop (aurora glow, drifting grid, twinkling stars, scanline; disabled under
  `prefers-reduced-motion`).
- `DashboardPage.jsx` / `TodaysOrders.jsx` — hard-coded hexes were mapped to
  `var(--dt-*)` tokens (light values == the originals, so light mode is
  unchanged); wrapped in `<div className="fol-dash" data-theme=…>`.
- `SalesOverviewSection.jsx` — charts read `chartTheme(dark)`; in dark the bars
  brighten and the near-black "AI Assistant" channel becomes `#a5b4fc` so it is
  readable. Tooltips stay dark in both themes.
- **Revert dark mode:** remove the theme imports + wrapper/toggle in
  `DashboardPage.jsx`, the `useDashDark`/`chartTheme` usage in the other two
  files, and delete `theme.js` + `ThemeFx.jsx`. Light mode keeps working because
  the `--dt-*` tokens fall back to the original hex values.

## What changed & how to revert

### 1. Numeric "Orders" Y-axis on both charts
- **Added** module-level `axisTick()` helper and the `YAxis` component (just below
  the `num` helper).
- **Added** in each chart's `<svg>`: a baseline `<line ... y1={y(0)} .../>` and
  `<YAxis PL={PL} PT={PT} innerH={innerH} max={max} y={y} fs={axisFs} />`.
- **Widened left padding** to make room for the labels:
  - `GroupedChannelChart`: `PL` `8` → `big ? 42 : 30`
  - `OrdersChart`: `PL` `6` → `big ? 42 : 30`
- **Revert:** delete the `YAxis` component + `axisTick`, remove the two added SVG
  lines from each chart, and restore `PL = 8` / `PL = 6`.

### 2. X-axis date format → `MMM-DD` (e.g. `JUN-19`)
- **Added** module-level `MON[]` array and `fmtBucketLabel(b, bucket)` helper.
- `GroupedChannelChart`: `fmt` was `(b) => bucket==="day" ? b.slice(5) : b.slice(2)`
  → `(b) => fmtBucketLabel(b, bucket)`
- `OrdersChart`: same change to `fmtLabel`.
- Day buckets render `JUN-19`; month buckets render `JUN-26` (MMM-YY).
- **Label density** lowered so wider labels don't collide:
  - `GroupedChannelChart`: `showEvery` `ceil(n/9)` → `ceil(n / (big?12:6))`
  - `OrdersChart`: `showEvery` `ceil(n/(big?14:8))` → `ceil(n / (big?12:6))`
- **Revert:** restore the original `.slice()` formatters and `showEvery` values;
  remove `MON`/`fmtBucketLabel`.

### 3. Desktop: removed the 2s tooltip hover-out delay
- Both charts' `onLeave` previously always did
  `setTimeout(() => setHover(null), 2000)`.
- Now: `if (e?.pointerType === "mouse") { setHover(null); return; }` — desktop
  mouse hides the tooltip instantly; **touch keeps** the 2s linger (so a tap-tip
  stays readable on mobile).
- **Revert:** restore `const onLeave = () => { hideTimer.current = setTimeout(() => setHover(null), 2000); };`
  in both charts.

### 4. Beautify (subtle, no colour changes)
- The numeric Y-axis, the rotated "Orders" title, and the solid `#e2e8f0`
  baseline are the visible polish. Quarter gridlines unchanged.

## 2026-06-30 — Growth / degrowth % on bars (Total Orders chart)

### 5. Period-over-period growth % above each total bar
- **Added** module-level `growthPct(cur, prev)` helper + `GROW_UP/DOWN/FLAT`
  colours (reused `#16a34a` mTm-green / `#ef4444` Wix-red / `#94a3b8` grey — no
  new chart colours).
- **OrdersChart** prints a small `▲12%` / `▼8%` / `New` label centered above each
  bar, computed vs the **previous** bucket's total. Up=green, down=red, flat=grey.
- **Collision-safe:** labels render only when `colW >= (big ? 44 : 30)` (`showPct`).
  Dense mobile day-views skip the on-bar labels; the value still appears in the
  tooltip (new **"vs prev day/month"** row).
- **Revert:** remove `growthPct`/`GROW_*`, the `showPct`/`pctFs` consts, the
  `<text>` growth label block in the bars `.map`, and the tooltip "vs prev" row.

### 7. Removed the rotated "Orders" Y-axis title (2026-06-30)
- The `YAxis` component no longer renders the vertical "Orders" `<text>` (it ate
  horizontal space on mobile + desktop). Now it draws numeric ticks only; its
  `PT`/`innerH` props were dropped.
- `PL` (left padding) reduced `big ? 46 : 32` → `big ? 38 : 26` in both charts to
  reclaim the freed space.
- **Revert:** re-add the rotated `<text>…Orders</text>` to `YAxis` (with `PT`,
  `innerH` props + call-site args) and restore `PL = big ? 46 : 32`.

### 6. `niceMax` axis (both charts) — headroom so % labels don't clip
- **Added** module-level `niceMax(m)` (rounds the axis max up to a clean 1/2/5/10
  ×4 step). Both charts now compute `const axisMax = niceMax(max);` and use
  `axisMax` in `y()`, the gridlines, the `<YAxis max=…>` prop, and bar-height
  calcs (`/ axisMax` instead of `/ max`).
- Effect: clean round Y ticks + a little whitespace above the tallest bar.
- **Revert:** drop `axisMax`, change all `axisMax` references back to `max`, and
  remove the `niceMax` helper.

## 2026-08-20 — Received + conversion % on the Sales-by-Channel bars

Each channel bar now reads like the Total Orders bar: full (faded, `fillOpacity
0.3`) height = orders **received**, solid part = **converted** (fulfilled), and a
label on the bar = `received·conversion%`, colour-coded by `convColor()` — the
same green/amber/red the other chart uses.

- **Backend** (`backend/routes/dashboard.py`, `sales_overview`): the `chan` and
  `crows` queries dropped `AND {fulfilled}` from the WHERE and now return
  `COUNT(*)` as `received` plus `SUM(CASE WHEN {fulfilled} …)` as the converted
  count. `channels[]` gained `received`; `channel_series[].ch[*]` gained
  `received`. Revenue is unchanged (still paid + mTm-series only). Side effect:
  buckets where nothing converted now appear in `channel_series` instead of
  being dropped.
- **Frontend** (`GroupedChannelChart`): `max` covers `received`; each bar draws a
  faded `received` rect under the solid converted rect, with the conversion rate
  printed horizontally above it (`36%`). `groupW` widened `colW*0.82 → colW*0.9`,
  cap `big?80:48 → big?110:84`, so four labels can fit one column. `labFs` picks
  the largest size from `[8, 7.5, 7]` (`[11, 10, 9]` when `big`) whose 3-glyph
  label clears the bar's slot at 0.85em/glyph (measured max 0.836) — one size per
  chart so the row reads evenly — and `labFits()` drops any individual label that
  still would not fit, which is why a 4-glyph `100%` is left off dense views.
  Below the floor nothing is drawn and the tap tooltip carries the numbers: that
  is the phone case, and any card under ~1200px on a 15-day view. Legend shows
  `(converted/received · % · revenue)`; the tooltip gained a "Converted" row and
  per-channel `converted/received · %`. Verified at bar widths
  20 / 17.2 / 12.6 / 9.9 / 7.2: zero label collisions.
- **Revert:** put `AND {fulfilled}` back in both SQL queries (and restore
  `COUNT(*) orders` / `COUNT(*) o`), drop the `received` keys, then remove
  `labFs`/`labFits`, the faded rect + `<text>` block, and the legend/tooltip
  `received`+% bits; restore `groupW = Math.min(colW * 0.82, big ? 80 : 48)`.
