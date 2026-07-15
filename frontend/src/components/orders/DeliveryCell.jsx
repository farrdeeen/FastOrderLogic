import { DeliveryBadge } from "./Badges";
import { courierOf, courierTheme } from "./courierTheme";

/* Delivery column — read-only.

   Pushing now lives in the order lightbox (a courier has to be chosen against a
   cost/TAT comparison, which doesn't fit a table cell). Tracking is triggered by
   the order ID in the first column. This cell just reports state. */
export default function DeliveryCell({ order }) {
  const awb = order.awb_number || "";
  const hasAwb = awb && awb !== "To be assigned";
  const theme = courierTheme(courierOf(order));

  return (
    <div className="delivery-cell">
      <DeliveryBadge status={order.delivery_status} />
      {hasAwb ? (
        <span
          className="waybill-link"
          style={{ cursor: "default", ...(theme ? { color: theme.cssVar } : {}) }}
          title={theme ? `Shipped via ${theme.label}` : undefined}
        >
          {theme ? `${theme.icon} ` : ""}
          {awb}
        </span>
      ) : (
        <span style={{ fontSize: 10.5, color: "var(--text3)" }}>Not shipped</span>
      )}
    </div>
  );
}
