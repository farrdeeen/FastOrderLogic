// Open the full order lightbox from any recon row by order id.
//
// Recon orders are already invoiced, so the lightbox is mostly read-only; the
// actions below are the ones it can still raise from here.
import { useState } from "react";
import api from "../api/axiosInstance";
import OrderLightbox from "../components/orders/OrderLightbox";
import { injectStyles } from "../components/orders/styles";
import { ToastContainer } from "../components/orders/ToastSystem";

const API_URL = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

export default function useOrderLightbox(onError) {
  // { order, details } while open. /details carries the row fields too, so it
  // is the only fetch needed.
  const [openOrder, setOpenOrder] = useState(null);

  const loadOrder = async (orderId) => {
    const res = await api.get(`/orders/${encodeURIComponent(orderId)}/details`);
    setOpenOrder({ order: { order_id: orderId, ...res.data }, details: res.data });
  };

  const showOrder = (orderId) => {
    injectStyles();
    loadOrder(orderId).catch(() => onError?.(`Could not open order ${orderId}.`));
  };

  const handleOrderAction = async (orderId, action, payload) => {
    if (action === "download-invoice") {
      window.open(`${API_URL}/zoho/orders/${encodeURIComponent(orderId)}/invoice/print`);
      return;
    }
    if (action === "update-remarks") {
      await api.put(`/orders/${encodeURIComponent(orderId)}/remarks`, { remarks: payload });
    }
    await loadOrder(orderId).catch(() => {});
  };

  const lightbox = openOrder && (
    <div className="ot-wrap">
      <ToastContainer />
      <OrderLightbox
        order={openOrder.order}
        details={openOrder.details}
        loading={false}
        onClose={() => setOpenOrder(null)}
        onAction={handleOrderAction}
      />
    </div>
  );

  return { showOrder, lightbox };
}
