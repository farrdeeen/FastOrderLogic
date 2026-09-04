export const STYLES = `
  @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@300;400;500;600&family=DM+Mono:wght@400;500&display=swap');

  :root {
    --bg: #f4f5f7;
    --surface: #ffffff;
    --surface2: #f8f9fb;
    --border: #e4e7ec;
    --border2: #d0d5dd;
    --text: #101828;
    --text2: #475467;
    --text3: #98a2b3;
    --accent: #1570ef;
    --accent-light: #eff4ff;
    --accent-dark: #0e4fc7;
    --green: #12b76a;
    --green-bg: #ecfdf3;
    --red: #f04438;
    --red-bg: #fef3f2;
    --amber: #f79009;
    --amber-bg: #fffaeb;
    --purple: #7f56d9;
    --purple-bg: #f4f3ff;
    --shadow-sm: 0 1px 2px rgba(16,24,40,.06), 0 1px 3px rgba(16,24,40,.1);
    --shadow-md: 0 4px 8px -2px rgba(16,24,40,.1), 0 2px 4px -2px rgba(16,24,40,.06);
    --shadow-xl: 0 20px 24px -4px rgba(16,24,40,.08), 0 8px 8px -4px rgba(16,24,40,.03);
    --radius: 8px; --radius-lg: 12px; --radius-xl: 16px;
    /* Courier identity — Ekart blue, Delhivery red. Tokens rather than literals so
       dark mode can re-point them to lighter variants (same approach as --red).
       The -rgb triplets exist so backgrounds can be a translucent tint of the
       accent, which reads correctly on both a white and a near-black surface.
       Note: the printable .pod-* slip does NOT use these — it stays fixed-light,
       since paper has no dark mode. */
    --courier-ekart: #1570ef;
    --courier-ekart-rgb: 21,112,239;
    --courier-delhivery: #d92d20;
    --courier-delhivery-rgb: 217,45,32;
    font-family: 'DM Sans', sans-serif;
  }

  .ot-wrap { font-family: 'DM Sans', sans-serif; color: var(--text); width: 100%; }

  /* ── Table wrapper: no horizontal scroll on 13"+ ── */
  .ot-table-wrap {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius-lg); overflow: hidden; box-shadow: var(--shadow-sm);
    width: 100%;
  }
  .ot-table-scroll { width: 100%; }

  /* ── Table: fluid, no min-width ── */
  .ot-table {
    width: 100%; border-collapse: collapse;
    font-size: 12.5px;
    table-layout: fixed;
  }
  .ot-table thead tr { background: var(--surface2); border-bottom: 1px solid var(--border); }
  .ot-table th {
    padding: 9px 10px;
    text-align: left; font-weight: 600;
    font-size: 11px; color: var(--text2);
    letter-spacing: .3px; white-space: nowrap; user-select: none;
    overflow: hidden; text-overflow: ellipsis;
  }
  .ot-table td {
    padding: 8px 10px;
    border-bottom: 1px solid var(--border); vertical-align: middle;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .ot-table tbody tr:last-child td { border-bottom: none; }
  .ot-table tbody tr { transition: background .1s; cursor: pointer; }
  .ot-table tbody tr:hover td { background: #fafbff; }

  /* ── Column widths (fixed layout, fluid total) ── */
  .col-orderid   { width: 110px; }
  .col-customer  { width: 13%; }
  .col-mobile    { width: 108px; }
  .col-date      { width: 90px; }
  .col-items     { width: 52px; text-align: center; }
  .col-amount    { width: 88px; }
  .col-channel   { width: 78px; }
  .col-payment   { width: 10%; min-width: 90px; }
  .col-delivery  { width: 17%; min-width: 130px; }
  .col-fulfill   { width: 90px; }
  .col-invoice   { width: 88px; }

  /* Only add horizontal scroll on very small screens */
  @media (max-width: 900px) {
    .ot-table-scroll { overflow-x: auto; }
    .ot-table { table-layout: auto; min-width: 780px; font-size: 11.5px; }
  }

  /* Hide less critical columns at tighter viewports */
  @media (max-width: 1280px) {
    .ot-col-hide-md { display: none !important; }
  }
  @media (max-width: 1100px) {
    .ot-col-hide-sm { display: none !important; }
  }

  .badge {
    display: inline-flex; align-items: center; gap: 3px;
    padding: 2px 8px;
    border-radius: 20px; font-size: 11px;
    font-weight: 600; letter-spacing: .2px; white-space: nowrap;
  }
  .badge-green  { background: var(--green-bg); color: #027a48; }
  .badge-red    { background: var(--red-bg);   color: #b42318; }
  .badge-amber  { background: var(--amber-bg); color: #b54708; }
  .badge-purple { background: var(--purple-bg);color: #6941c6; }
  .badge-gray   { background: var(--bg);       color: var(--text2); }
  .badge-blue   { background: var(--accent-light); color: var(--accent-dark); }
  .badge-orange { background: #fff7ed; color: #c2410c; }
  .badge::before {
    content: ''; display: inline-block; width: 5px; height: 5px;
    border-radius: 50%; background: currentColor; opacity: .8;
    flex-shrink: 0;
  }

  .order-id { font-family: 'DM Mono', monospace; font-size: 11.5px; color: var(--accent); font-weight: 500; }
  /* Shipped orders: the ID is the track handle, and its colour is the courier
     (blue = Ekart, red = Delhivery). Underline on hover so it reads as clickable
     without relying on colour alone. */
  .order-id-track { cursor: pointer; font-weight: 600; text-decoration-thickness: 1px; text-underline-offset: 2px; }
  .order-id-track:hover { text-decoration: underline; }
  .invoice-num { font-family: 'DM Mono', monospace; font-size: 11px; color: #027a48; font-weight: 500; }
  .ot-load-more { padding: 14px; text-align: center; color: var(--text3); font-size: 13px; }

  .delivery-cell { display: flex; flex-direction: column; gap: 3px; overflow: hidden; }
  .waybill-link {
    font-family: 'DM Mono', monospace;
    font-size: 10.5px;
    color: var(--accent);
    cursor: pointer;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    display: block;
    max-width: 100%;
  }
  .waybill-link:hover { color: var(--accent-dark); }
  /* AWB + what the courier charged for it, on one line. min-width:0 so the AWB
     keeps its ellipsis instead of pushing the amount out of the cell. */
  .waybill-row { display: flex; align-items: baseline; gap: 5px; max-width: 100%; }
  .waybill-row .waybill-link { min-width: 0; }
  .freight-amt {
    font-family: 'DM Mono', monospace;
    font-size: 10.5px;
    color: var(--text2);
    white-space: nowrap;
    flex-shrink: 0;
  }
  .push-btn {
    display: inline-flex; align-items: center; gap: 3px;
    padding: 2px 7px;
    border-radius: 20px; font-size: 10.5px; font-weight: 600; cursor: pointer;
    background: var(--accent-light); color: var(--accent-dark);
    border: 1px solid #b2ccff; transition: all .15s; white-space: nowrap;
  }
  .push-btn:hover { background: #dbeafe; }
  .push-btn:disabled { opacity: .5; pointer-events: none; }

  /* ─── Loading skeleton ───────────────────────── */
  .ot-skeleton-wrap {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius-lg); overflow: hidden; box-shadow: var(--shadow-sm);
    width: 100%;
  }
  .ot-skeleton-header {
    display: flex; align-items: center; gap: 16px;
    padding: 13px 14px; background: var(--surface2);
    border-bottom: 1px solid var(--border);
  }
  .ot-skeleton-header-cell {
    height: 10px; border-radius: 6px; background: var(--border);
    animation: skshimmer 1.4s ease-in-out infinite;
    flex-shrink: 0;
  }
  .ot-skeleton-row {
    display: flex; align-items: center; gap: 16px;
    padding: 11px 14px; border-bottom: 1px solid var(--border);
  }
  .ot-skeleton-row:last-child { border-bottom: none; }
  .ot-skeleton-cell {
    height: 12px; border-radius: 6px; background: var(--bg);
    animation: skshimmer 1.4s ease-in-out infinite;
    flex-shrink: 0;
  }
  @keyframes skshimmer {
    0%   { opacity: 1; }
    50%  { opacity: 0.45; }
    100% { opacity: 1; }
  }
  .ot-skeleton-badge {
    height: 20px; border-radius: 20px; background: var(--bg);
    animation: skshimmer 1.4s ease-in-out infinite;
    flex-shrink: 0;
  }
  .ot-skeleton-loading-bar {
    height: 3px;
    background: #dbeafe;
    position: relative;
    overflow: hidden;
  }
  .ot-skeleton-loading-bar::after {
    content: '';
    position: absolute;
    inset: 0;
    width: 40%;
    background: linear-gradient(90deg, transparent 0%, var(--accent) 50%, transparent 100%);
    animation: loadbar 1.6s linear infinite;
    will-change: transform;
  }
  @keyframes loadbar {
    0%   { transform: translateX(-250%); }
    100% { transform: translateX(650%); }
  }
  .ot-skeleton-status {
    display: flex; align-items: center; gap: 8px;
    padding: 10px 14px; font-size: 12.5px; color: var(--text3);
  }
  .ot-skeleton-spinner {
    width: 14px; height: 14px; border-radius: 50%;
    border: 2px solid var(--border);
    border-top-color: var(--accent);
    animation: spin .7s linear infinite;
    flex-shrink: 0;
  }
  @keyframes spin { to { transform: rotate(360deg); } }

  /* ─── Lightbox ───────────────────────────────── */
  .lb-overlay {
    position: fixed; inset: 0; background: rgba(16,24,40,.6);
    backdrop-filter: blur(3px); display: flex; justify-content: center;
    align-items: flex-start; padding: 20px 16px; z-index: 1000; overflow-y: auto;
    animation: fadeIn .15s ease;
  }
  @keyframes fadeIn { from { opacity: 0 } to { opacity: 1 } }
  .lb-panel {
    background: var(--surface); border-radius: var(--radius-xl);
    width: 100%; max-width: 1200px; box-shadow: var(--shadow-xl);
    animation: slideUp .2s ease; overflow: hidden; flex-shrink: 0;
    display: flex; flex-direction: column; max-height: calc(100vh - 40px);
  }
  @keyframes slideUp { from { transform: translateY(20px); opacity: 0 } to { transform: none; opacity: 1 } }
  .lb-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 16px 20px 14px; border-bottom: 1px solid var(--border);
    background: var(--surface2); flex-shrink: 0;
  }
  .lb-title { font-size: 15px; font-weight: 600; color: var(--text); }
  .lb-subtitle { font-size: 12px; color: var(--text3); margin-top: 2px; font-family: 'DM Mono', monospace; }
  .lb-close {
    width: 30px; height: 30px; border-radius: 7px; border: 1px solid var(--border2);
    background: transparent; cursor: pointer; display: flex; align-items: center;
    justify-content: center; color: var(--text2); transition: all .15s;
  }
  .lb-close:hover { background: var(--red-bg); color: var(--red); border-color: var(--red); }
  .lb-body {
    padding: 20px; display: grid; grid-template-columns: 1fr 1fr;
    gap: 20px; overflow-y: auto; flex: 1;
  }
  .lb-section { display: flex; flex-direction: column; gap: 14px; }
  .lb-section-title {
    font-size: 10.5px; font-weight: 600; color: var(--text3);
    letter-spacing: .7px; text-transform: uppercase; margin-bottom: 8px;
  }
  .lb-info-grid { display: grid; grid-template-columns: repeat(2,1fr); gap: 10px; }
  .lb-info-card { background: var(--surface2); border: 1px solid var(--border); border-radius: var(--radius); padding: 9px 12px; }
  .lb-info-label { font-size: 10.5px; color: var(--text3); font-weight: 500; margin-bottom: 2px; }
  .lb-info-value { font-size: 13px; color: var(--text); font-weight: 500; display: flex; align-items: center; gap: 6px; }

  .edit-icon { cursor: pointer; color: var(--text3); transition: color 0.15s; font-size: 13px; }
  .edit-icon:hover { color: var(--accent); }
  .inline-edit-input {
    padding: 5px 9px; border: 1px solid var(--accent); border-radius: 5px;
    font-family: inherit; font-size: 13px; outline: none; width: 100%;
    box-shadow: 0 0 0 3px rgba(21,112,239,.12);
  }
  .inline-qty-editor { display: flex; align-items: center; gap: 5px; min-width: 148px; }
  .qty-edit-input { width: 62px; min-width: 62px; padding: 5px 7px; }
  .inline-edit-select {
    padding: 5px 9px; border: 1px solid var(--accent); border-radius: 5px;
    font-family: inherit; font-size: 12.5px; outline: none; width: 100%;
    box-shadow: 0 0 0 3px rgba(21,112,239,.12); background: var(--surface); cursor: pointer;
  }

  .lb-items-table-wrap { border: 1px solid var(--border); border-radius: var(--radius); overflow: visible; }
  .lb-items-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  .lb-items-table th {
    padding: 7px 9px; background: var(--surface2); text-align: left;
    font-size: 11px; color: var(--text3); font-weight: 600; border-bottom: 1px solid var(--border);
  }
  .lb-items-table td { padding: 9px; border-bottom: 1px solid var(--border); color: var(--text); overflow: visible; }
  .lb-items-table tr:last-child td { border-bottom: none; }

  .lb-actions {
    display: flex; gap: 8px; flex-wrap: wrap; align-items: center;
    padding: 14px 20px; border-top: 1px solid var(--border);
    background: var(--surface2); flex-shrink: 0;
  }
  .lb-btn {
    display: inline-flex; align-items: center; gap: 5px; padding: 7px 14px;
    border-radius: var(--radius); font-family: inherit; font-size: 12.5px; font-weight: 500;
    cursor: pointer; border: 1px solid transparent; transition: all .15s;
  }
  .lb-btn-primary { background: var(--accent); color: #fff; border-color: var(--accent); }
  .lb-btn-primary:hover { background: var(--accent-dark); }
  .lb-btn-secondary { background: var(--surface); color: var(--text2); border-color: var(--border2); }
  .lb-btn-secondary:hover { background: var(--bg); }
  .lb-btn-danger { background: var(--surface); color: var(--red); border-color: #fda29b; }
  .lb-btn-danger:hover { background: var(--red-bg); }
  .lb-btn-success { background: var(--green-bg); color: #027a48; border-color: #a9efc5; }
  .lb-btn-success:hover { background: #d1fadf; }
  .lb-btn-teal { background: #f0fdfa; color: #0d9488; border-color: #99f6e4; }
  .lb-btn-teal:hover { background: #ccfbf1; }
  .lb-btn-orange { background: #fff7ed; color: #c2410c; border-color: #fed7aa; }
  .lb-btn-orange:hover { background: #ffedd5; }
  .lb-btn-sm { padding: 4px 9px; font-size: 11.5px; }
  .lb-btn:disabled { opacity: .5; pointer-events: none; }

  .utr-box {
    background: var(--surface2); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 14px; margin-top: 6px;
  }
  .utr-box label { font-size: 11.5px; font-weight: 600; color: var(--text2); display: block; margin-bottom: 5px; }
  .utr-input-row { display: flex; gap: 7px; }
  .utr-input {
    flex: 1; padding: 8px 11px; border: 1px solid var(--border2);
    border-radius: var(--radius); font-family: 'DM Mono', monospace;
    font-size: 12.5px; outline: none; transition: border .15s;
  }
  .utr-input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(21,112,239,.12); }

  .serial-item { border: 1px solid var(--border); border-radius: var(--radius); padding: 12px; margin-bottom: 10px; background: var(--surface2); }
  .serial-item h4 { font-size: 13px; font-weight: 600; margin: 0 0 8px; color: var(--text); }
  .serial-input {
    width: 100%; padding: 7px 10px; margin: 3px 0; border: 1px solid var(--border2);
    border-radius: 5px; font-family: 'DM Mono', monospace; font-size: 12.5px; outline: none;
    transition: border .15s; box-sizing: border-box;
  }
  .serial-input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(21,112,239,.12); }

  .serial-remove-overlay {
    position: fixed; inset: 0; z-index: 2100; background: rgba(16,24,40,.48);
    display: flex; align-items: center; justify-content: center; padding: 16px;
  }
  .serial-remove-modal {
    width: min(440px, 100%); background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius-lg); box-shadow: var(--shadow-xl); padding: 16px;
  }
  .serial-remove-title { font-size: 15px; font-weight: 700; color: var(--text); margin-bottom: 6px; }
  .serial-remove-copy { font-size: 12.5px; color: var(--text2); line-height: 1.45; margin-bottom: 12px; }
  .serial-remove-list {
    max-height: 240px; overflow-y: auto; border: 1px solid var(--border);
    border-radius: var(--radius); background: var(--surface2);
  }
  .serial-remove-option {
    display: flex; align-items: center; gap: 9px; padding: 9px 11px;
    border-bottom: 1px solid var(--border); font-family: 'DM Mono', monospace;
    font-size: 12px; color: var(--text); cursor: pointer;
  }
  .serial-remove-option:last-child { border-bottom: none; }
  .serial-remove-option input { margin: 0; }
  .serial-remove-footer {
    display: flex; align-items: center; justify-content: flex-end; gap: 8px; margin-top: 12px;
  }
  .serial-remove-count { margin-right: auto; font-size: 11.5px; color: var(--text3); font-weight: 600; }

  .remarks-utr-row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .remarks-input {
    width: 100%; padding: 8px 11px; border: 1px solid var(--border2);
    border-radius: var(--radius); font-family: inherit; font-size: 12.5px;
    resize: vertical; min-height: 54px; outline: none; transition: border .15s; box-sizing: border-box;
  }
  .remarks-input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(21,112,239,.12); }

  .form-field { display: flex; flex-direction: column; gap: 4px; }
  .form-label { font-size: 11px; font-weight: 600; color: var(--text2); text-transform: uppercase; letter-spacing: .4px; }
  .form-input {
    padding: 8px 11px; border: 1px solid var(--border2); border-radius: var(--radius);
    font-family: inherit; font-size: 13px; outline: none; transition: border .15s;
    background: var(--surface); width: 100%; box-sizing: border-box;
  }
  .form-input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(21,112,239,.12); }
  .form-select {
    padding: 8px 11px; border: 1px solid var(--border2); border-radius: var(--radius);
    font-family: inherit; font-size: 13px; outline: none; transition: border .15s;
    background: var(--surface); width: 100%; box-sizing: border-box; cursor: pointer;
  }
  .form-select:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(21,112,239,.12); }
  .form-grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .form-grid-3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px; }

  .add-product-panel {
    border: 1px solid var(--accent-light); border-radius: var(--radius);
    background: var(--accent-light); padding: 14px; margin-top: 8px;
  }
  .add-product-panel h4 { font-size: 12px; font-weight: 600; color: var(--accent-dark); margin: 0 0 10px; text-transform: uppercase; letter-spacing: .4px; }

  .product-search-wrap { position: relative; }
  .product-dropdown {
    position: absolute; top: calc(100% + 4px); left: 0; right: 0;
    background: var(--surface); border: 1px solid var(--border2);
    border-radius: var(--radius); box-shadow: var(--shadow-md);
    z-index: 9999; max-height: 200px; overflow-y: auto;
  }
  .product-option { padding: 8px 12px; cursor: pointer; font-size: 12.5px; transition: background .1s; border-bottom: 1px solid var(--border); }
  .product-option:last-child { border-bottom: none; }
  .product-option:hover { background: var(--accent-light); }
  .product-option-sku { font-size: 11px; color: var(--text3); font-family: 'DM Mono', monospace; }

  .del-icon { cursor: pointer; color: var(--text3); font-size: 13px; transition: color .15s; padding: 2px; }
  .del-icon:hover { color: var(--red); }

  .toast-container {
    position: fixed; bottom: 24px; right: 24px; z-index: 9999;
    display: flex; flex-direction: column; gap: 8px; pointer-events: none;
  }
  .toast {
    display: flex; align-items: center; gap: 10px;
    padding: 12px 16px; border-radius: var(--radius-lg);
    font-family: 'DM Sans', sans-serif; font-size: 13.5px; font-weight: 500;
    min-width: 260px; max-width: 380px; pointer-events: all;
    box-shadow: var(--shadow-xl); animation: toastIn .2s ease;
    border: 1px solid transparent;
  }
  @keyframes toastIn { from { transform: translateX(40px); opacity: 0 } to { transform: none; opacity: 1 } }
  @keyframes toastOut { from { opacity: 1; transform: none } to { opacity: 0; transform: translateX(40px) } }
  .toast-exit { animation: toastOut .2s ease forwards; }
  .toast-success { background: var(--green-bg); color: #027a48; border-color: #a9efc5; }
  .toast-error   { background: var(--red-bg);   color: #b42318; border-color: #fda29b; }
  .toast-info    { background: var(--accent-light); color: var(--accent-dark); border-color: #b2ccff; }
  .toast-warn    { background: var(--amber-bg); color: #b54708; border-color: #fedf89; }
  .toast-close { margin-left: auto; cursor: pointer; opacity: .6; font-size: 14px; background: none; border: none; color: inherit; padding: 0 2px; }
  .toast-close:hover { opacity: 1; }

  .ot-empty { text-align: center; padding: 60px 20px; color: var(--text3); font-size: 14px; }

  .dlv-modal-overlay {
    position: fixed; inset: 0; background: rgba(16,24,40,.55);
    backdrop-filter: blur(3px); display: flex; align-items: center;
    justify-content: center; z-index: 2000; padding: 20px;
    animation: fadeIn .15s ease;
  }
  .dlv-modal {
    background: var(--surface); border-radius: var(--radius-xl);
    width: 100%; max-width: 480px; box-shadow: var(--shadow-xl);
    animation: slideUp .2s ease; overflow: hidden;
  }
  .dlv-modal-header {
    padding: 14px 18px 12px; background: var(--surface2);
    border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between;
  }
  .dlv-modal-title { font-size: 14px; font-weight: 600; }
  .dlv-modal-body { padding: 18px; display: flex; flex-direction: column; gap: 12px; }
  .dlv-modal-footer {
    padding: 12px 18px; border-top: 1px solid var(--border);
    background: var(--surface2); display: flex; gap: 8px; justify-content: flex-end;
  }

  /* ─── Courier push: compare → select → push ───────────────── */
  /* Wider than the old single-courier modal: it carries two quote cards side by
     side, and the body scrolls so the footer's Push button stays reachable. */
  .cp-modal { max-width: 560px; }
  .cp-modal .dlv-modal-body { max-height: min(70vh, 620px); overflow-y: auto; }

  .cp-step-label {
    display: flex; align-items: center; gap: 7px;
    font-size: 11.5px; font-weight: 700; color: var(--text2);
    text-transform: uppercase; letter-spacing: .4px;
  }
  .cp-step-num {
    display: inline-flex; align-items: center; justify-content: center;
    width: 17px; height: 17px; border-radius: 50%;
    background: var(--accent); color: #fff;
    font-size: 10px; font-weight: 700; letter-spacing: 0;
  }

  .cp-compare-prompt {
    border: 1px dashed var(--border); border-radius: var(--radius);
    padding: 14px; text-align: center; background: var(--surface2);
  }

  .cp-quote-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  /* --cp-accent / --cp-tint are set inline per card from the courier's theme, and
     resolve to tokens that flip with dark mode. The selected background is a
     translucent tint of the accent rather than a fixed pastel, so the card's text
     (var(--text), which flips) always has a surface it contrasts against. */
  .cp-quote-card {
    text-align: left; font: inherit;
    border: 1.5px solid var(--border); border-radius: var(--radius);
    background: var(--surface); color: var(--text);
    padding: 11px 12px; display: flex; flex-direction: column; gap: 5px;
    transition: border-color .15s, box-shadow .15s, background .15s;
  }
  .cp-quote-card.is-selected {
    border-color: var(--cp-accent);
    background: var(--cp-tint);
    box-shadow: 0 0 0 2px var(--cp-tint);
  }
  .cp-quote-head { display: flex; align-items: center; gap: 6px; }
  .cp-quote-name { font-size: 12.5px; font-weight: 700; color: var(--cp-accent); }
  .cp-quote-tag { font-size: 9.5px; padding: 1px 5px; }
  .cp-quote-tick {
    margin-left: auto; width: 16px; height: 16px; border-radius: 50%;
    background: var(--cp-accent);
    /* Fixed white tick: the accent is a mid-tone in both themes, so a flipping
       text colour would fail against it in one of them. */
    color: #fff; font-size: 10px; font-weight: 700;
    display: inline-flex; align-items: center; justify-content: center;
  }
  .cp-quote-cost { font-size: 19px; font-weight: 700; line-height: 1.2; color: var(--cp-accent); }
  .cp-quote-row { display: flex; justify-content: space-between; gap: 8px; font-size: 11.5px; }
  .cp-quote-label { color: var(--text3); }
  .cp-quote-val { color: var(--text); font-weight: 600; text-align: right; }
  .cp-quote-note {
    margin-top: 2px; padding-top: 5px; border-top: 1px dashed var(--border);
    font-size: 10px; color: var(--text3); line-height: 1.4;
  }
  .cp-quote-unavailable { padding: 6px 0; font-size: 12px; color: var(--text2); }

  .cp-recheck {
    align-self: flex-start; background: none; border: none; padding: 0;
    font-size: 11.5px; color: var(--accent); cursor: pointer; font-weight: 600;
  }
  .cp-recheck:hover { text-decoration: underline; }

  /* Stack the quote cards once they'd be too narrow to read. */
  @media (max-width: 560px) {
    .cp-quote-grid { grid-template-columns: 1fr; }
  }

  .track-modal-overlay {
    position: fixed; inset: 0; background: rgba(16,24,40,.65);
    backdrop-filter: blur(4px); display: flex; align-items: flex-start;
    justify-content: center; z-index: 2000; padding: 30px 16px; overflow-y: auto;
    animation: fadeIn .15s ease;
  }
  .track-modal {
    background: var(--surface); border-radius: var(--radius-xl);
    width: 100%; max-width: 560px; box-shadow: var(--shadow-xl);
    animation: slideUp .2s ease; flex-shrink: 0;
  }
  .track-modal-header {
    padding: 16px 20px 14px; background: var(--surface2);
    border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between;
  }
  .track-timeline { padding: 18px; display: flex; flex-direction: column; gap: 0; }
  .track-event {
    display: flex; gap: 14px; padding-bottom: 16px;
    position: relative;
  }
  .track-event::before {
    content: ''; position: absolute; left: 7px; top: 20px;
    width: 2px; bottom: 0; background: var(--border);
  }
  .track-event:last-child::before { display: none; }
  .track-dot {
    width: 16px; height: 16px; border-radius: 50%;
    background: var(--accent); flex-shrink: 0; margin-top: 2px;
    border: 2px solid #fff; box-shadow: 0 0 0 2px var(--accent);
  }
  .track-dot-gray { background: var(--text3); box-shadow: 0 0 0 2px var(--text3); }
  .track-event-content { flex: 1; }
  .track-event-status { font-size: 13px; font-weight: 600; color: var(--text); }
  .track-event-loc { font-size: 12px; color: var(--text2); margin-top: 1px; }
  .track-event-date { font-size: 11px; color: var(--text3); margin-top: 2px; font-family: 'DM Mono', monospace; }
  .track-empty { text-align: center; padding: 40px; color: var(--text3); font-size: 13px; }

  .pod-preview-wrap {
    padding: 20px;
    background: #e5e7eb;
    border-radius: 0 0 var(--radius-xl) var(--radius-xl);
    display: flex;
    justify-content: center;
  }

  .pod-label {
    font-family: 'DM Sans', Arial, sans-serif;
    background: #fff;
    color: #000;
    border: 2px solid #000;
    border-radius: 4px;
    box-sizing: border-box;
    line-height: 1.45;
  }

  /* Keep these in step with SIZE_CONFIG in OfflinePOD.jsx so the preview matches
     the printed slip's density, not just its width. */
  .pod-label-a5 { width: 148mm; padding: 7mm; font-size: 10.5pt; }
  .pod-label-a6 { width: 105mm; padding: 5mm; font-size: 8.5pt; }

  .pod-size-selector { display: flex; gap: 8px; align-items: center; }
  .pod-size-btn {
    padding: 5px 14px; border-radius: 20px; font-size: 12.5px; font-weight: 600;
    cursor: pointer; border: 1.5px solid var(--border2);
    background: var(--surface); color: var(--text2); transition: all .15s;
  }
  .pod-size-btn.active { background: var(--accent); color: #fff; border-color: var(--accent); }

  .pod-header {
    display: grid; grid-template-columns: 1fr auto 1fr; align-items: start;
    border-bottom: 2px solid #000; padding-bottom: 5mm; margin-bottom: 5mm; gap: 8px;
  }
  .pod-logo-block { display: flex; flex-direction: column; align-items: flex-start; }
  .pod-logo { max-height: 44px; max-width: 130px; object-fit: contain; }
  .pod-website {
    align-self: center; padding-top: 3mm; white-space: nowrap;
    font-weight: 700; font-size: 1.08em; line-height: 1.1; color: #000;
  }
  .pod-meta-right { text-align: center; justify-self: end; min-width: 34mm; }
  .pod-order-id { font-family: 'DM Mono', monospace; font-size: 1.25em; font-weight: 700; }
  .pod-status-line { font-size: 0.86em; color: #111; margin-top: 1px; font-weight: 700; }
  .pod-date-line { font-size: 0.78em; color: #555; margin-top: 2px; font-family: 'DM Mono', monospace; }

  .pod-barcode-area {
    border: 1.5px dashed #999; border-radius: 4px;
    padding: 5px 8px; margin-bottom: 5mm;
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    min-height: 60px; background: #fafafa;
  }
  .pod-barcode-awb { font-family: 'DM Mono', monospace; font-size: 1.1em; font-weight: 700; letter-spacing: 2px; margin-top: 3px; text-align: center; }
  .pod-barcode-sub { font-size: 0.72em; color: #777; margin-top: 2px; text-align: center; }
  .pod-barcode-empty-label { font-size: 0.75em; color: #bbb; text-align: center; text-transform: uppercase; letter-spacing: .6px; padding: 8px 0; }
  .pod-barcode-canvas { max-width: 100%; height: auto; }

  /* Courier banner on the POD preview — mirrors the printed slip so what's on
     screen is what comes out of the printer. Colour is set inline per courier. */
  .pod-courier-banner {
    color: #fff; border-radius: 3px; padding: 2px 6px;
    margin-bottom: 3mm; text-align: center;
  }
  .pod-courier-name { font-size: 1.3em; font-weight: 700; letter-spacing: 2px; }
  .pod-courier-vendor { font-size: 0.7em; opacity: .9; margin-top: 1px; }

  .pod-section { margin-bottom: 4mm; }
  .pod-section-title { font-size: 0.72em; font-weight: 700; text-transform: uppercase; letter-spacing: 1px; color: #555; margin-bottom: 2mm; }
  .pod-address-box { border: 1.5px solid #000; border-radius: 3px; padding: 4px 7px; background: #f9f9f9; line-height: 1.6; }
  .pod-address-name { font-size: 1.15em; font-weight: 700; }
  .pod-from-box { border: 1px solid #888; border-radius: 3px; padding: 4px 6px; font-size: 0.88em; line-height: 1.55; background: #f5f5f5; }
  .pod-items-table { width: 100%; border-collapse: collapse; font-size: 0.85em; }
  .pod-items-table th { background: #111; color: #fff; padding: 3px 5px; text-align: left; font-size: 0.8em; }
  .pod-items-table td { padding: 3px 5px; border-bottom: 1px solid #ddd; }
  .pod-total-row td { border-top: 1.5px solid #000; font-weight: 700; }

  .pod-footer {
    display: flex; justify-content: space-between; align-items: flex-end;
    border-top: 1.5px solid #000; padding-top: 3mm; margin-top: 3mm;
  }
  .pod-footer-left { font-size: 0.88em; line-height: 1.7; }
  .pod-sig-box { border: 1px solid #999; border-radius: 3px; padding: 14px 28px 5px; text-align: center; font-size: 0.75em; color: #666; }
  .pod-fine-print { margin-top: 3mm; text-align: center; font-size: 0.7em; color: #aaa; border-top: 1px dashed #ccc; padding-top: 3mm; }

  @media (max-width: 1100px) { .lb-body { grid-template-columns: 1fr; } .lb-panel { max-width: 800px; } }

  /* ═══════════════════════════════════════════════════
     MOBILE CARD LAYOUT  (≤ 700px)
     Key fix: use a tight fixed label column (90px) so
     the value column starts at the same x-position on
     every row, eliminating the "huge gap" on Order ID.
  ═══════════════════════════════════════════════════ */
  @media (max-width: 700px) {
    .ot-wrap {
      max-width: 100%;
      overflow: visible;
    }
    .ot-table-wrap {
      background: transparent;
      border: 0;
      border-radius: 0;
      box-shadow: none;
      overflow: visible;
    }
    .ot-table-scroll {
      overflow: visible;
    }

    /* Table: plain block */
    .ot-table {
      display: block;
      width: 100%;
      min-width: 0;
      font-size: 13px;
      margin: 0;
      padding: 0;
      border: 0;
    }

    /* thead / colgroup: hidden */
    .ot-table colgroup,
    .ot-table thead {
      display: none;
    }

    /* tbody: flex column */
    .ot-table tbody {
      display: flex;
      flex-direction: column;
      gap: 10px;
      width: 100%;
      margin: 0;
      padding: 0;
    }

    /* Each <tr> = one card */
    .ot-table tbody tr {
      display: block;
      width: 100%;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      box-shadow: var(--shadow-sm);
      margin: 0;
      padding: 10px 12px;
      overflow: hidden;
      box-sizing: border-box;
    }
    .ot-table tbody tr:hover td {
      background: transparent;
    }

    /* ── Core fix: every td is a flex row, NOT a grid ──
       Label (::before) is fixed width; value fills the rest.
       This prevents the Order ID label from stretching. */
    .ot-table td,
    .ot-table td.ot-col-hide-sm,
    .ot-table td.ot-col-hide-md {
      display: flex !important;
      flex-direction: row;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      border-bottom: 1px solid var(--border);
      padding: 7px 0;
      overflow: visible;
      white-space: normal;
      width: 100%;
      box-sizing: border-box;
    }
    .ot-table td:last-child {
      border-bottom: 0;
    }

    /* Label column — fixed width, left-aligned */
    .ot-table td::before {
      content: "";
      color: var(--text3);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: .3px;
      text-align: left;
      text-transform: uppercase;
      /* Fixed width so ALL value columns start at the same position */
      flex: 0 0 82px;
      min-width: 82px;
      white-space: nowrap;
    }

    /* Value column — fills remaining space, right-aligned */
    .ot-table td > * {
      flex: 1 1 auto;
      min-width: 0;
      max-width: 100%;
      text-align: right;
    }

    /* order-id span: must be inline so it doesn't stretch to full width */
    .order-id {
      display: inline;
      white-space: normal;
      overflow-wrap: anywhere;
      text-align: right;
    }

    /* Delivery cell stacks its children but still right-aligns */
    .delivery-cell {
      align-items: flex-end;
      max-width: 100%;
      width: auto;
    }
    .waybill-link {
      white-space: normal;
      text-align: right;
      word-break: break-word;
      display: inline;
    }

    /* Label text per column */
    .ot-table td:nth-child(1)::before  { content: "Order ID"; }
    .ot-table td:nth-child(2)::before  { content: "Customer"; }
    .ot-table td:nth-child(3)::before  { content: "Mobile"; }
    .ot-table td:nth-child(4)::before  { content: "Date"; }
    .ot-table td:nth-child(5)::before  { content: "Qty"; }
    .ot-table td:nth-child(6)::before  { content: "Amount"; }
    .ot-table td:nth-child(7)::before  { content: "Channel"; }
    .ot-table td:nth-child(8)::before  { content: "Payment"; }
    .ot-table td:nth-child(9)::before  { content: "Delivery"; }
    .ot-table td:nth-child(10)::before { content: "Status"; }
    .ot-table td:nth-child(11)::before { content: "Invoice"; }

    .ot-empty {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      padding: 36px 16px;
    }
    .ot-load-more {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      margin-top: 10px;
    }
    .lb-overlay {
      align-items: stretch;
      padding: 0;
      overflow: hidden;
      background: var(--surface);
    }
    .lb-panel {
      max-height: 100dvh;
      min-height: 100dvh;
      height: 100dvh;
      width: 100vw;
      border-radius: 0;
      max-width: none;
      box-shadow: none;
    }
    .lb-header {
      padding: max(10px, env(safe-area-inset-top, 10px)) 12px 10px;
      gap: 10px;
      align-items: flex-start;
    }
    .lb-header > div:first-child {
      min-width: 0;
      flex: 1;
    }
    .lb-header > div:last-child {
      justify-content: flex-end;
      gap: 6px !important;
      max-width: 58%;
    }
    .lb-title {
      font-size: 14px;
    }
    .lb-subtitle {
      overflow-wrap: anywhere;
    }
    .lb-body {
      padding: 10px;
      gap: 12px;
      overflow-y: auto;
      -webkit-overflow-scrolling: touch;
    }
    .lb-section {
      gap: 12px;
    }
    .lb-section-title {
      margin-bottom: 6px;
    }
    .lb-info-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px;
    }
    .lb-info-card {
      padding: 8px 9px;
      min-width: 0;
    }
    .lb-info-label {
      font-size: 10px;
    }
    .lb-info-value {
      min-width: 0;
      overflow-wrap: anywhere;
      font-size: 12.5px;
      line-height: 1.35;
    }
    .lb-items-table-wrap {
      overflow: visible;
      border: none;
      border-radius: 0;
    }
    .lb-items-table {
      display: block;
      min-width: 0;
      width: 100%;
      border-collapse: separate;
      font-size: 12.5px;
    }
    .lb-items-table thead {
      display: none;
    }
    .lb-items-table tbody {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .lb-items-table tr {
      display: block;
      width: 100%;
      border: 1px solid var(--border);
      border-radius: var(--radius);
      background: var(--surface);
      padding: 8px 10px;
      box-sizing: border-box;
      box-shadow: var(--shadow-sm);
    }
    .lb-items-table td {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 7px 0;
      border-bottom: 1px solid var(--border);
      width: 100%;
      box-sizing: border-box;
    }
    .lb-items-table td:last-child {
      border-bottom: none;
    }
    .lb-items-table td::before {
      flex: 0 0 78px;
      min-width: 78px;
      content: "";
      color: var(--text3);
      font-size: 10.5px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: .35px;
    }
    .lb-items-table td:nth-child(1)::before { content: "Product"; }
    .lb-items-table td:nth-child(2)::before { content: "Qty"; }
    .lb-items-table td:nth-child(3)::before { content: "Unit"; }
    .lb-items-table td:nth-child(4)::before { content: "Total"; }
    .lb-items-table td:nth-child(5)::before { content: "Action"; }
    .lb-items-table td > * {
      min-width: 0;
      text-align: right;
      justify-content: flex-end;
    }
    .lb-items-table td:first-child {
      align-items: flex-start;
    }
    .lb-items-table td:first-child > div {
      flex: 1;
      justify-content: flex-end;
      text-align: right;
      overflow-wrap: anywhere;
    }
    .inline-qty-editor {
      min-width: 0;
      justify-content: flex-end;
      flex-wrap: wrap;
    }
    .qty-edit-input {
      width: 70px;
      min-width: 70px;
    }
    .serial-item {
      padding: 10px;
    }
    .serial-item h4 {
      font-size: 12.5px;
      line-height: 1.35;
    }
    .serial-remove-modal {
      max-height: calc(100dvh - 28px);
      overflow: auto;
    }
    .serial-remove-footer {
      flex-wrap: wrap;
    }
    .serial-remove-count {
      flex: 1 0 100%;
      margin-right: 0;
    }
    .lb-actions {
      position: sticky;
      bottom: 0;
      padding: 9px 10px max(9px, env(safe-area-inset-bottom, 9px));
      gap: 7px;
      box-shadow: 0 -8px 18px rgba(16,24,40,.08);
    }
    .lb-btn {
      flex: 1 1 calc(50% - 7px);
      justify-content: center;
      min-width: 0;
      padding: 8px 10px;
    }
    .lb-btn span {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .utr-input-row,
    .dlv-modal-footer {
      flex-direction: column;
    }
    .dlv-modal-overlay,
    .track-modal-overlay {
      padding: 0;
      align-items: stretch;
    }
    .dlv-modal,
    .track-modal {
      border-radius: 0;
      max-width: none;
      min-height: 100dvh;
    }
    .toast-container {
      left: 12px;
      right: 12px;
      bottom: 12px;
    }
    .toast {
      min-width: 0;
      max-width: none;
      width: 100%;
    }
    .pod-preview-wrap {
      overflow-x: auto;
      justify-content: flex-start;
      padding: 12px;
    }
    .form-grid-2, .form-grid-3, .remarks-utr-row { grid-template-columns: 1fr; }
  }

  @media (max-width: 380px) {
    .lb-info-grid { grid-template-columns: 1fr; }
    .lb-header > div:last-child { max-width: 52%; }
    .lb-btn { flex-basis: 100%; }
  }

  /* All editable fields get explicit surface + text colours so they stay legible
     in dark mode (identical to before in light mode). */
  .form-input, .form-select, .inline-edit-input, .inline-edit-select,
  .qty-edit-input, .utr-input, .serial-input, .remarks-input {
    background: var(--surface);
    color: var(--text);
  }
  .form-input::placeholder, .utr-input::placeholder, .serial-input::placeholder,
  .remarks-input::placeholder, .inline-edit-input::placeholder {
    color: var(--text3);
  }

  /* ── Dark theme — driven by <html data-fol-theme="dark"> (set app-wide by the
     shared theme store). Only re-points the tokens + a few hard-coded colours;
     the printable .pod-* label is intentionally left light. ── */
  :root[data-fol-theme="dark"] {
    /* Tells the browser to render its OWN widgets dark: the file input's
       "Choose file" button and filename label, checkboxes, date pickers and the
       default scrollbar. Nothing else reaches inside those — a bare file input
       on a dark card was drawing black text on black until this was declared. */
    color-scheme: dark;
    --bg: #0c111c;
    --surface: #141b2a;
    --surface2: #1b2333;
    --border: #2a3346;
    --border2: #3a4459;
    --text: #e9eef8;
    --text2: #aab6cf;
    --text3: #828ea7;
    --accent: #6ea8ff;
    --accent-light: rgba(110,168,255,0.16);
    --accent-dark: #a8c8ff;
    --green: #34d399; --green-bg: rgba(52,211,153,0.15);
    --red: #fb7185;   --red-bg: rgba(251,113,133,0.15);
    --amber: #fbbf24; --amber-bg: rgba(251,191,36,0.15);
    --purple: #c4b5fd; --purple-bg: rgba(196,181,253,0.16);
    /* Courier accents lightened for dark surfaces — the light-mode #1570ef and
       #d92d20 don't carry enough contrast against #141b2a. Same hue, same
       blue=Ekart / red=Delhivery meaning. */
    --courier-ekart: #6ea8ff;
    --courier-ekart-rgb: 110,168,255;
    --courier-delhivery: #fb7185;
    --courier-delhivery-rgb: 251,113,133;
    --shadow-sm: 0 1px 2px rgba(0,0,0,.5);
    --shadow-md: 0 4px 10px -2px rgba(0,0,0,.55);
    --shadow-xl: 0 20px 30px -8px rgba(0,0,0,.7);
  }
  :root[data-fol-theme="dark"] .ot-table tbody tr:hover td { background: rgba(255,255,255,0.04); }
  :root[data-fol-theme="dark"] .badge-green  { color: #6ee7b7; }
  :root[data-fol-theme="dark"] .badge-red    { color: #fda4af; }
  :root[data-fol-theme="dark"] .badge-amber  { color: #fcd34d; }
  :root[data-fol-theme="dark"] .badge-purple { color: #d8b4fe; }
  :root[data-fol-theme="dark"] .badge-orange { background: rgba(251,146,60,0.16); color: #fdba74; }
  :root[data-fol-theme="dark"] .lb-btn-teal   { background: rgba(45,212,191,0.14); color: #5eead4; border-color: rgba(45,212,191,0.30); }
  :root[data-fol-theme="dark"] .lb-btn-orange { background: rgba(251,146,60,0.14); color: #fdba74; border-color: rgba(251,146,60,0.30); }
`;

export function injectStyles() {
  if (document.getElementById("ot-styles")) return;
  const s = document.createElement("style");
  s.id = "ot-styles";
  s.textContent = STYLES;
  document.head.appendChild(s);
}
