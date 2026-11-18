/* ─── Templated bulk dispatch slip ────────────────────────────────────────────
   A stripped-down sibling of OfflinePOD's label. Five blocks and nothing else:

     template logo · from address · to address · courier barcode · item details

   Deliberately missing versus the POD slip: the mtm-store.com website line, the
   payment-status and date meta, the seller phone/email, and the coloured courier
   banner. Bulk consignments ship under a party's own branding, so anything that
   names the store has to go — the logo and the from address come from the
   selected template instead.

   The order ID stays. Packers match a slip to a packet by it, and a label they
   can't trace back to an order is a label they can't use.

   One document holds every selected slip, page-broken, so a 50-order batch is
   one print job instead of fifty.
   ───────────────────────────────────────────────────────────────────────────── */

import api from "../../api/axiosInstance";
import { barcodeValueFor, courierTheme, DEFAULT_COURIER } from "./courierTheme";
import { fmtCurrency } from "./helpers";

/* The slip is written into a window.open("") document, whose base URL is
   about:blank — a root-relative src resolves against nothing and the image
   silently fails to print. Uploaded logos come back as "/media/..." unless the
   server has CHAT_MEDIA_PUBLIC_BASE_URL set, so absolutise against the API
   origin (the /media route is mounted at the backend root). */
function absolutise(url) {
  if (!url || /^(https?:|data:)/i.test(url)) return url;
  try {
    const base = new URL(api.defaults.baseURL || "", window.location.origin);
    return new URL(url, base.origin).href;
  } catch {
    return url;
  }
}

// Matches SIZE_CONFIG in OfflinePOD.jsx. A5 carries the item table; A6 is the
// compact label and stops after the addresses.
const SIZE_CONFIG = {
  A5: { w: "148mm", h: "210mm", pad: "7mm", fontSize: "10.5pt", barcodeH: 60, logoH: 64, showItems: true },
  A6: { w: "105mm", h: "148mm", pad: "5mm", fontSize: "8.5pt", barcodeH: 42, logoH: 42, showItems: false },
};

/* Slip content is order data (names, addresses) that came from an uploaded
   spreadsheet, so it reaches this file as untrusted text. It gets written into
   a document with document.write, which means every interpolation is escaped. */
function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function nl2br(value) {
  return esc(value).replace(/\r?\n/g, "<br/>");
}

function hasRealAwb(data) {
  return Boolean(data.awb_number && data.awb_number !== "To be assigned");
}

function slipBody(data, template, cfg, index) {
  const addr = data.address || {};
  const items = data.items || [];
  // The order's own total, not the sum of the lines: for a bulk dispatch the
  // packet amount is what the consignee owes, and line prices can be derived.
  const lineSum = items.reduce((sum, i) => sum + parseFloat(i.total_price || 0), 0);
  const total = parseFloat(data.total_amount ?? 0) || lineSum;
  const totalQty = items.reduce((sum, i) => sum + Number(i.quantity || 0), 0);
  const awb = hasRealAwb(data);
  const barcodeValue = awb ? barcodeValueFor(data) : "";
  const theme = awb ? courierTheme((data.courier_partner || DEFAULT_COURIER).toLowerCase()) : null;

  const logo = template?.logo_url
    ? `<img src="${esc(absolutise(template.logo_url))}" alt="" style="max-height:${cfg.logoH}px;max-width:170px;object-fit:contain;" />`
    : `<div class="bs-logo-empty">${esc(template?.name || "No logo")}</div>`;

  const barcode = barcodeValue
    ? `<svg class="bs-barcode" data-value="${esc(barcodeValue)}"></svg>
       <div class="bs-barcode-awb">${esc(barcodeValue)}</div>
       <div class="bs-barcode-sub">${esc(theme ? theme.label : "")} — CODE128</div>
       ${
         theme?.key === "ekart" && data.awb_number !== barcodeValue
           ? `<div class="bs-barcode-sub">Tracking ID: ${esc(data.awb_number)}</div>`
           : ""
       }`
    : `<div class="bs-barcode-empty">Stick courier barcode / label here</div>`;

  const itemsBlock = cfg.showItems
    ? `<div class="bs-items">
         <div class="bs-title">Item Details</div>
         <table>
           <thead><tr><th>#</th><th>Product</th><th>Qty</th></tr></thead>
           <tbody>
             ${items
               .map(
                 (it, i) => `<tr>
                   <td>${i + 1}</td>
                   <td>${esc(it.product_name || "")}</td>
                   <td style="text-align:center">${esc(it.quantity)}</td>
                 </tr>`,
               )
               .join("")}
             <tr class="bs-total">
               <td colspan="2"><strong>Total qty</strong></td>
               <td style="text-align:center"><strong>${esc(totalQty)}</strong></td>
             </tr>
           </tbody>
         </table>
         <div class="bs-amount">Total Amount: <strong>${esc(fmtCurrency(total))}</strong></div>
       </div>`
    : "";

  return `<div class="bs-page"${index === 0 ? "" : ' style="page-break-before:always"'}>
    <div class="bs-head">
      <div class="bs-logo">${logo}</div>
      <div class="bs-order-id">${esc(data.order_id)}</div>
    </div>
    <div class="bs-barcode-area">${barcode}</div>
    <div class="bs-block">
      <div class="bs-title">From</div>
      <div class="bs-from">${nl2br(template?.warehouse_address || "—")}</div>
    </div>
    <div class="bs-block">
      <div class="bs-title">To</div>
      <div class="bs-to">
        <div class="bs-to-name">${esc(addr.name || "")}</div>
        <div>${esc(addr.address_line || "")}${addr.locality ? `, ${esc(addr.locality)}` : ""}</div>
        <div>${esc(addr.city || "")}, ${esc(addr.state_name || "")} — <strong>${esc(addr.pincode || "")}</strong></div>
        ${addr.landmark ? `<div>Near: ${esc(addr.landmark)}</div>` : ""}
        <div>📞 <strong>${esc(addr.mobile || "")}</strong></div>
      </div>
    </div>
    ${itemsBlock}
  </div>`;
}

export function buildBulkSlipHtml({ slips, template, size = "A5" }) {
  const cfg = SIZE_CONFIG[size] || SIZE_CONFIG.A5;
  const anyBarcode = slips.some((s) => hasRealAwb(s) && barcodeValueFor(s));

  // Same CDN OfflinePOD uses. Rendering every barcode from one data-attribute
  // pass keeps this working whatever the batch size.
  const barcodeScript = anyBarcode
    ? `<script src="https://cdn.jsdelivr.net/npm/jsbarcode@3.11.5/dist/JsBarcode.all.min.js"></script>
       <script>
         window.onload = function () {
           document.querySelectorAll('.bs-barcode').forEach(function (el) {
             try {
               JsBarcode(el, el.dataset.value, {
                 format: "CODE128", width: 2.2, height: ${cfg.barcodeH},
                 displayValue: false, margin: 4, background: "#fff", lineColor: "#000"
               });
             } catch (e) {}
           });
         };
       </script>`
    : "";

  return `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8"/>
  <title>Dispatch Slips (${slips.length})</title>
  ${barcodeScript}
  <style>
    @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;600;700&family=DM+Mono:wght@400;500&display=swap');
    @page { size: ${cfg.w} ${cfg.h}; margin: 0; }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: 'DM Sans', Arial, sans-serif; font-size: ${cfg.fontSize};
      color: #000; background: #fff; line-height: 1.45;
      -webkit-print-color-adjust: exact; print-color-adjust: exact;
    }
    .bs-page {
      width: ${cfg.w}; height: ${cfg.h}; padding: ${cfg.pad};
      display: flex; flex-direction: column; overflow: hidden;
    }
    .bs-head {
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      border-bottom: 2px solid #000; padding-bottom: 3mm; margin-bottom: 3mm; flex-shrink: 0;
    }
    .bs-logo-empty {
      font-size: 0.8em; color: #999; border: 1px dashed #ccc;
      border-radius: 3px; padding: 6px 10px;
    }
    .bs-order-id { font-family: 'DM Mono', monospace; font-size: 1.3em; font-weight: 700; }
    .bs-barcode-area {
      border: 1.5px solid #000; border-radius: 4px; padding: 4px 6px; margin-bottom: 3mm;
      display: flex; flex-direction: column; align-items: center; justify-content: center;
      min-height: 50px; flex-shrink: 0;
    }
    .bs-barcode { max-width: 100%; height: auto; }
    .bs-barcode-awb { font-family: 'DM Mono', monospace; font-size: 1.05em; font-weight: 700; letter-spacing: 2px; margin-top: 2px; }
    .bs-barcode-sub { font-size: 0.62em; color: #777; margin-top: 1px; letter-spacing: .4px; }
    .bs-barcode-empty { font-size: 0.72em; color: #bbb; text-transform: uppercase; letter-spacing: .6px; padding: 6px 0; }
    .bs-block { margin-bottom: 3mm; flex-shrink: 0; }
    .bs-title { font-size: 0.7em; font-weight: 700; text-transform: uppercase; letter-spacing: 1px; color: #555; margin-bottom: 1.5mm; }
    .bs-from { border: 1px solid #888; border-radius: 3px; padding: 3px 6px; font-size: 0.85em; line-height: 1.5; background: #f5f5f5; }
    .bs-to { border: 1.5px solid #000; border-radius: 3px; padding: 3px 6px; line-height: 1.6; background: #f9f9f9; }
    .bs-to-name { font-size: 1.1em; font-weight: 700; }
    .bs-items { flex: 1; min-height: 0; overflow: hidden; }
    .bs-items table { width: 100%; border-collapse: collapse; font-size: 0.83em; }
    .bs-items th { background: #111; color: #fff; padding: 2px 4px; text-align: left; font-size: 0.78em; }
    .bs-items td { padding: 2px 4px; border-bottom: 1px solid #ddd; }
    .bs-mono { font-family: 'DM Mono', monospace; }
    .bs-total td { border-top: 2px solid #000; font-weight: 700; }
    .bs-amount { margin-top: 2mm; text-align: right; font-size: 1.05em; }
  </style>
</head>
<body>
${slips.map((slip, i) => slipBody(slip, template, cfg, i)).join("\n")}
</body>
</html>`;
}

/** Open the batch in a print window. Returns false if a popup blocker ate it. */
export function printBulkSlips({ slips, template, size }) {
  const win = window.open("", "_blank", "width=800,height=700");
  if (!win) return false;
  win.document.open();
  win.document.write(buildBulkSlipHtml({ slips, template, size }));
  win.document.close();
  const anyBarcode = slips.some((s) => hasRealAwb(s) && barcodeValueFor(s));
  setTimeout(
    () => {
      win.focus();
      win.print();
    },
    anyBarcode ? 900 : 250,
  );
  return true;
}

/** "06209#08793" + "Ravi K/Sons" → "06209-08793 - Ravi K-Sons". */
export function slipFileName(slip) {
  const clean = (s) =>
    String(s ?? "").replace(/[#/\\:*?"<>|]+/g, "-").replace(/\s+/g, " ").trim();
  const name = clean(slip.address?.name);
  return `${clean(slip.order_id)}${name ? ` - ${name}` : ""}.html`;
}

/* One file per slip, same renderer as the print job. Downloads are spaced out
   because Chrome drops back-to-back programmatic clicks; it asks once to allow
   multiple downloads for the site. */
export async function downloadBulkSlips({ slips, template, size }) {
  for (const slip of slips) {
    const html = buildBulkSlipHtml({ slips: [slip], template, size });
    const url = URL.createObjectURL(new Blob([html], { type: "text/html" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = slipFileName(slip);
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    await new Promise((r) => setTimeout(r, 300));
  }
}
