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
  const freight = Number(order.freight) || 0;

  return (
    <div className="delivery-cell">
      <DeliveryBadge status={order.delivery_status} />
      {hasAwb ? (
        <div className="waybill-row">
          <span
            className="waybill-link"
            style={{ cursor: "default", ...(theme ? { color: theme.cssVar } : {}) }}
            title={theme ? `Shipped via ${theme.label}` : undefined}
          >
            {theme ? `${theme.icon} ` : ""}
            {awb}
          </span>
          {/* Freight is NULL until services/freight_sync prices the shipment,
              so an unpriced order shows the AWB alone rather than ₹0. */}
          {freight > 0 && (
            <span
              className="freight-amt"
              title={`Courier freight charged${theme ? ` by ${theme.label}` : ""}`}
            >
              ₹{freight.toFixed(2)}
            </span>
          )}
        </div>
      ) : (
        <span style={{ fontSize: 10.5, color: "var(--text3)" }}>Not shipped</span>
      )}
    </div>
  );
}
