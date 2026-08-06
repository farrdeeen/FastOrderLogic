// src/mobileInputZoom.js
// iOS Safari auto-zooms the whole page the moment a focused form control renders
// below 16px, and it never zooms back out — the user is left panned into a form
// they have to pinch their way out of. The only accessible cure is to make every
// focusable control reach 16px on touch devices. Putting `maximum-scale=1` on the
// viewport meta would also stop the zoom, but it kills pinch-zoom outright inside
// the installed PWA (we ship a manifest + apple-mobile-web-app-capable), so it
// trades one accessibility bug for a worse one.
//
// This lives in its own module, injected from main.jsx, because it is the one
// piece of genuinely app-wide CSS:
//   • the component stylesheets (components/orders/styles.js, components/forms/
//     styles.js, chat/styles.js, SearchBar.jsx, …) each own a single screen, so
//     none of them is the right home for a global rule;
//   • most of the dashboard (DashboardPage, WholesalePricingSection,
//     InvoiceEditLightbox, DeviceTransactionForm, ChatInfoPanel, …) styles its
//     inputs with inline `style={{ fontSize }}` objects, and only an !important
//     author rule outranks an inline declaration;
//   • src/index.css is not an option — nothing imports it, so it never reaches
//     the page at all.
//
// No control in the app is set above 16px, so this rule only ever grows a
// control; it never shrinks one. A screen that genuinely wants a larger mobile
// input needs its own !important to win here.
//
// The query fires on touch-primary devices in ANY orientation — an iPhone in
// landscape is wider than 768px and still auto-zooms — with the 768px breakpoint
// kept as a second arm so a narrow desktop window matches the mobile layouts
// that are already keyed to it.

const MOBILE_INPUT_CSS = `
@media (hover: none) and (pointer: coarse), (max-width: 768px) {
  input:not([type="checkbox"]):not([type="radio"]):not([type="range"]):not([type="color"]):not([type="file"]):not([type="button"]):not([type="submit"]):not([type="reset"]):not([type="image"]),
  select,
  textarea,
  [contenteditable="true"],
  [contenteditable=""] {
    font-size: 16px !important;
  }
}
`;

export function injectMobileInputZoomGuard() {
  if (typeof document === "undefined") return;
  if (document.getElementById("fol-mobile-input-zoom")) return;
  const s = document.createElement("style");
  s.id = "fol-mobile-input-zoom";
  s.textContent = MOBILE_INPUT_CSS;
  document.head.appendChild(s);
}

export { MOBILE_INPUT_CSS };
