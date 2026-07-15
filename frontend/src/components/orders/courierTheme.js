/* ─── Courier identity ────────────────────────────────────────────────────────
   One place defining how each courier partner looks, so the packaging staff see
   the same colour on the order ID, the slip, and the tracking modal.

   Ekart = blue, Delhivery = red. These are deliberately strong, print-safe hues:
   the slip gets printed and has to be sorted by eye at a glance.
   ───────────────────────────────────────────────────────────────────────────── */

export const COURIERS = {
  delhivery: {
    key: "delhivery",
    label: "Delhivery",
    icon: "🚚",
    color: "#d92d20",
    colorDark: "#b42318",
    bg: "#fef3f2",
    border: "#fda29b",
    badgeClass: "badge-red",
  },
  ekart: {
    key: "ekart",
    label: "Ekart",
    icon: "📦",
    color: "#1570ef",
    colorDark: "#175cd3",
    bg: "#eff8ff",
    border: "#b2ddff",
    badgeClass: "badge-blue",
  },
};

/* Orders shipped before the multi-courier rollout have no courier_partner
   recorded, and everything back then went via Delhivery. */
export const DEFAULT_COURIER = "delhivery";

export function courierOf(order) {
  if (!order) return null;
  const hasAwb =
    order.awb_number && order.awb_number !== "To be assigned" && order.awb_number.trim() !== "";
  if (!hasAwb) return null;
  return (order.courier_partner || DEFAULT_COURIER).toLowerCase();
}

export function courierTheme(key) {
  if (!key) return null;
  return COURIERS[String(key).toLowerCase()] || null;
}

/* The number the label barcode must encode.

   Delhivery: the AWB is the waybill — barcode it directly.
   Ekart: awb_number holds Ekart's *tracking id*, but the scannable barcode on the
   label has to carry the underlying vendor's waybill (courier_wbn), which is what
   the vendor's own hubs scan. Fall back to the tracking id if the vendor waybill
   never came back. */
export function barcodeValueFor(data) {
  if (!data) return "";
  const courier = (data.courier_partner || DEFAULT_COURIER).toLowerCase();
  if (courier === "ekart") return data.courier_wbn || data.awb_number || "";
  return data.awb_number || "";
}

export function formatTat(min, max) {
  if (min == null && max == null) return "—";
  if (min != null && max != null) {
    return min === max ? `${min} day${min === 1 ? "" : "s"}` : `${min}–${max} days`;
  }
  const only = min ?? max;
  return `${only} day${only === 1 ? "" : "s"}`;
}
