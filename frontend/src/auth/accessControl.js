export const ALL_PAGE_IDS = [
  "dashboard",
  "orders",
  "create-order",
  "device-entry",
  "serial-search",
  "chat",
  "knowledge",
  "marketing",
  "calling",
  "inbox",
];

// Feature-level permissions. Pages answer "which screens?"; features answer
// "which parts of a screen?" — needed because admin keeps the Dashboard page
// but loses the historical ranges and the three ops tabs on it.
export const ALL_FEATURE_IDS = [
  "dashboard:history", // This Month / 15 Days / 3 / 6 / 12 Months (Today is always on)
  "ai-failures",
  "invoice-pending",
  "stock-recon",
  "payment-recon", // applies bank-feed matches into Zoho — super admin by default
  "wholesale-pricing:edit", // viewing the price book is open to admins; editing is not
  // Separate grant from wholesale: this one moves the price a customer pays.
  "retail-pricing:edit",
  "sql-query", // raw SELECT/UPDATE on the live DB — super admin by default
  "review-moderation", // approve / reject buyer reviews before mtm-store shows them
  "quotation", // corporate quotation PDFs — super admin by default
];

// The only features a demo account loses. Everything else matches super admin.
export const DEMO_DENIED_FEATURES = ["stock-recon", "invoice-pending", "sql-query", "inbox"];

const FEATURE_ALIASES = {
  "dashboard:history": [
    "dashboard:history",
    "dashboard_history",
    "dashboardHistory",
    "history",
    "reports",
  ],
  "ai-failures": ["ai-failures", "ai_failures", "aiFailures", "failures"],
  "invoice-pending": [
    "invoice-pending",
    "invoice_pending",
    "invoicePending",
    "invoice",
  ],
  "stock-recon": ["stock-recon", "stock_recon", "stockRecon", "recon"],
  "payment-recon": [
    "payment-recon",
    "payment_recon",
    "paymentRecon",
    "payments",
    "bank-recon",
    "bank_recon",
    "bankRecon",
  ],
  "wholesale-pricing:edit": [
    "wholesale-pricing:edit",
    "wholesale_pricing_edit",
    "wholesalePricingEdit",
    "wholesale-pricing",
    "wholesale_pricing",
    "wholesalePricing",
    "wholesale",
  ],
  "retail-pricing:edit": [
    "retail-pricing:edit",
    "retail_pricing_edit",
    "retailPricingEdit",
    "retail-pricing",
    "retail_pricing",
    "retailPricing",
    "retail",
  ],
  "sql-query": ["sql-query", "sql_query", "sqlQuery", "sql"],
  "review-moderation": ["review-moderation", "review_moderation", "reviewModeration", "reviews"],
  quotation: ["quotation", "quotations", "quote"],
};

const ALIAS_TO_FEATURE = Object.entries(FEATURE_ALIASES).reduce(
  (acc, [feature, aliases]) => {
    acc[feature.toLowerCase()] = feature;
    aliases.forEach((alias) => {
      acc[String(alias).toLowerCase()] = feature;
    });
    return acc;
  },
  {},
);

// Three tiers below super admin. MIRRORS backend/services/access_control.py —
// they must agree, or the UI hides a page the API still serves (or shows one it
// refuses). The server is the real gate; this only decides what gets drawn.
//
//   super admin  everything, including the Knowledge Base
//   manager      everything except the Knowledge Base
//   admin        manager's pages minus Bulk Device In/Out and Marketing
//
// Only the Knowledge Base is super-admin-only now: it edits the core system
// prompt, the one surface that changes how the assistant behaves for every
// customer. Marketing moved down to manager — its agents still spend from a
// shared AI wallet and can publish in the store's name, so `manager` is a real
// delegation of authority, not a view-only role.
// The Inbox reads the store's real mail and WhatsApp — super admin only, and not
// even a demo account.
export const SUPER_ADMIN_ONLY_PAGE_IDS = ["knowledge", "inbox"];

// Bulk Device In/Out writes serial-number stock movements nothing else in the
// app can undo, so it is manager-and-above.
// Calling sits with Marketing: its agent can send WhatsApp templates in the
// store's name and its recordings carry customer conversations.
export const MANAGER_ONLY_PAGE_IDS = ["device-entry", "marketing", "calling"];

export const MANAGER_PAGE_IDS = ALL_PAGE_IDS.filter(
  (page) => !SUPER_ADMIN_ONLY_PAGE_IDS.includes(page),
);

export const ADMIN_PAGE_IDS = MANAGER_PAGE_IDS.filter(
  (page) => !MANAGER_ONLY_PAGE_IDS.includes(page),
);

const SUPER_ADMIN_ROLES = ["superadmin", "super_admin", "super-admin", "owner"];
const MANAGER_ROLES = ["manager"];
const ADMIN_ROLES = ["admin"];

const PAGE_ALIASES = {
  dashboard: ["dashboard", "home"],
  // "shipments" (the dispatched-parcels board) is a view of orders, gated the
  // same way — and, like bulk-orders below, it must be mapped here to be
  // reachable at all.
  orders: ["orders", "order", "shipments", "shipment"],
  // "bulk-orders" is an alias, not a page of its own: entering orders in bulk is
  // entering orders, and the backend router is likewise gated on create-order.
  //
  // It has to be here rather than nowhere. App.jsx keeps a guard that bounces
  // activePage back to firstAllowedPage() whenever canAccess(activePage) is
  // false, and canAccessPage() returns false for any id normalizePage() does not
  // recognise. An activePage value missing from this map is therefore not merely
  // ungated — it is unreachable, and the click looks like a dead button.
  "create-order": [
    "create-order",
    "create_order",
    "createOrder",
    "orders:create",
    "bulk-orders",
    "bulk_orders",
    "bulkOrders",
  ],
  "device-entry": ["device-entry", "device_entry", "deviceEntry", "bulk-device"],
  "serial-search": ["serial-search", "serial_search", "serialSearch", "serial"],
  chat: ["chat", "support", "whatsapp"],
  knowledge: ["knowledge", "kb", "rag", "knowledge-base", "training"],
  // "product-reels" stays an alias: the AI-video tab grew into the marketing
  // suite, and existing Clerk metadata granting the old id must keep working.
  marketing: [
    "marketing",
    "ai-agents",
    "ai_agents",
    "agents",
    "product-reels",
    "product_reels",
    "reels",
  ],
  calling: ["calling", "calls", "voice", "telephony", "phone"],
  inbox: ["inbox", "mail", "email"],
};

const ALIAS_TO_PAGE = Object.entries(PAGE_ALIASES).reduce((acc, [page, aliases]) => {
  acc[page.toLowerCase()] = page;
  aliases.forEach((alias) => {
    acc[String(alias).toLowerCase()] = page;
  });
  return acc;
}, {});

function isTruthy(value) {
  if (value === true) return true;
  if (typeof value === "number") return value > 0;
  if (typeof value === "string") {
    return ["1", "true", "yes", "on", "allow", "allowed"].includes(
      value.trim().toLowerCase(),
    );
  }
  return false;
}

function normalizePage(value) {
  if (!value) return null;
  return ALIAS_TO_PAGE[String(value).trim().toLowerCase()] || null;
}

function parseAccessValue(value) {
  if (!value) return null;

  if (typeof value === "string") {
    const normalized = value.trim().toLowerCase();
    if (["admin", "all", "full", "full_access"].includes(normalized)) {
      return [...ALL_PAGE_IDS];
    }
    return value
      .split(",")
      .map((item) => normalizePage(item))
      .filter(Boolean);
  }

  if (Array.isArray(value)) {
    return value.map((item) => normalizePage(item)).filter(Boolean);
  }

  if (typeof value === "object") {
    return Object.entries(value)
      .filter(([, allowed]) => isTruthy(allowed))
      .map(([page]) => normalizePage(page))
      .filter(Boolean);
  }

  return null;
}

function normalizeFeature(value) {
  if (!value) return null;
  return ALIAS_TO_FEATURE[String(value).trim().toLowerCase()] || null;
}

function parseFeatureValue(value) {
  if (!value) return null;

  if (typeof value === "string") {
    const normalized = value.trim().toLowerCase();
    if (["all", "full", "full_access"].includes(normalized)) {
      return [...ALL_FEATURE_IDS];
    }
    return value
      .split(",")
      .map((item) => normalizeFeature(item))
      .filter(Boolean);
  }

  if (Array.isArray(value)) {
    return value.map((item) => normalizeFeature(item)).filter(Boolean);
  }

  if (typeof value === "object") {
    return Object.entries(value)
      .filter(([, allowed]) => isTruthy(allowed))
      .map(([feature]) => normalizeFeature(feature))
      .filter(Boolean);
  }

  return null;
}

// Extra features can be granted to a non-super-admin via `fol_features`, so a
// single admin can be handed (say) Invoice Pending without a code change.
function extraFeatures(meta) {
  const parsed = parseFeatureValue(
    meta.fol_features ?? meta.features ?? meta.extra_features,
  );
  return parsed || [];
}

export function accessFromMetadata(metadata = {}, defaultAllowed = false) {
  const meta = metadata || {};
  if (meta.active === false || isTruthy(meta.blocked) || isTruthy(meta.disabled)) {
    return {
      allowedPages: [],
      features: [],
      isAdmin: false,
      isManager: false,
      isSuperAdmin: false,
      isDemo: false,
    };
  }

  const role = String(meta.role || meta.fol_role || "").trim().toLowerCase();
  // Demo is either its own role, or a flag layered on any other role. It is the
  // super admin's app minus DEMO_DENIED_FEATURES and minus non-mTm orders (that
  // second one lives in components/orders/OrdersTable.jsx) — checked FIRST so a
  // lower role carrying demo=true still gets the full demo view.
  const isDemo = role === "demo" || isTruthy(meta.demo);

  if (isDemo) {
    return {
      allowedPages: ALL_PAGE_IDS.filter((p) => p !== "inbox"),
      features: ALL_FEATURE_IDS.filter((f) => !DEMO_DENIED_FEATURES.includes(f)),
      isAdmin: true,
      isManager: true,
      isSuperAdmin: true,
      isDemo: true,
    };
  }

  if (SUPER_ADMIN_ROLES.includes(role) || isTruthy(meta.is_super_admin)) {
    return {
      allowedPages: [...ALL_PAGE_IDS],
      features: [...ALL_FEATURE_IDS],
      isAdmin: true,
      isManager: true,
      isSuperAdmin: true,
      isDemo,
    };
  }

  // Manager sits between admin and super admin: admin's pages plus Bulk Device
  // In/Out and Marketing. Checked BEFORE the admin branch so a user carrying both
  // role=manager and the legacy is_admin flag gets the higher tier.
  if (MANAGER_ROLES.includes(role)) {
    return {
      allowedPages: [...MANAGER_PAGE_IDS],
      features: Array.from(new Set(extraFeatures(meta))),
      isAdmin: true,
      isManager: true,
      isSuperAdmin: false,
      isDemo,
    };
  }

  // Plain `admin` (and the legacy `is_admin` flag) is now the downgraded tier.
  if (ADMIN_ROLES.includes(role) || isTruthy(meta.is_admin)) {
    return {
      allowedPages: [...ADMIN_PAGE_IDS],
      features: Array.from(new Set(extraFeatures(meta))),
      isAdmin: true,
      isManager: false,
      isSuperAdmin: false,
      isDemo,
    };
  }

  const raw =
    meta.fol_access ??
    meta.fastorder_access ??
    meta.allowed_pages ??
    meta.permissions ??
    meta.pages ??
    meta.access;

  const parsed = parseAccessValue(raw);
  if (parsed !== null) {
    return {
      allowedPages: Array.from(new Set(parsed)),
      features: Array.from(new Set(extraFeatures(meta))),
      isAdmin: false,
      isManager: false,
      isSuperAdmin: false,
      isDemo,
    };
  }

  return {
    allowedPages: defaultAllowed ? [...ADMIN_PAGE_IDS] : [],
    features: [],
    isAdmin: false,
    isManager: false,
    isSuperAdmin: false,
    isDemo,
  };
}

export function accessFromServer(serverAccess, user, defaultAllowed = false) {
  if (serverAccess?.allowed_pages || serverAccess?.allowedPages) {
    const pages = serverAccess.allowed_pages || serverAccess.allowedPages || [];
    const feats = serverAccess.features || serverAccess.allowed_features || [];
    return {
      allowedPages: Array.from(new Set(pages.map((p) => normalizePage(p)).filter(Boolean))),
      features: Array.from(new Set(feats.map((f) => normalizeFeature(f)).filter(Boolean))),
      isAdmin: Boolean(serverAccess.is_admin || serverAccess.isAdmin),
      isManager: Boolean(serverAccess.is_manager || serverAccess.isManager),
      isSuperAdmin: Boolean(serverAccess.is_super_admin || serverAccess.isSuperAdmin),
      isDemo: Boolean(serverAccess.is_demo || serverAccess.isDemo),
    };
  }
  return accessFromMetadata(user?.publicMetadata, defaultAllowed);
}

// The other half of the demo policy: a demo account only ever sees orders that
// carry an mTm invoice or none yet. The field name differs by payload — the
// orders list sends `invoice_number`, the dashboard's Today's Orders sends
// `invoice` — so both are read here rather than in each caller.
//
// The test is the literal "mtm/" and that is DELIBERATE — do not "fix" it to a
// looser match. The mTm series has been written two ways: the current
// `mTm/2026-27/1333`, which matches, and the older `mTm2025/026-2062`, whose
// slash falls after the year and does not. That keeps a demo account on 1,921 of
// 9,577 orders and hides 4,407 genuine but legacy-series mTm orders, which is
// the intended narrow view. Broadening this was tried and reverted on
// 2026-08-27; if it comes up again, that is the decision to revisit, not a bug
// to repair. The leading .trim() is load-bearing — at least one invoice is
// stored with a leading tab.
//
// ponytail: display-side only, so the browser is still sent every order. Move it
// into the SQL in routes/orders.py + routes/dashboard.py if a demo account ever
// goes to someone outside the company.
export function demoVisibleOrders(orders, isDemo) {
  if (!isDemo) return orders;
  return (orders || []).filter((o) => {
    const inv = String(o?.invoice_number ?? o?.invoice ?? "").trim().toLowerCase();
    return inv === "" || inv.includes("mtm/");
  });
}

export function canAccessPage(access, pageId) {
  const page = normalizePage(pageId);
  if (!page) return false;
  return Boolean(access?.allowedPages?.includes(page));
}

export function canUseFeature(access, featureId) {
  const feature = normalizeFeature(featureId);
  if (!feature) return false;
  // Before the super-admin short-circuit — a demo account carries isSuperAdmin
  // so it sees everything else, and this is the one gate that must still bite.
  if (access?.isDemo && DEMO_DENIED_FEATURES.includes(feature)) return false;
  if (access?.isSuperAdmin) return true;
  return Boolean(access?.features?.includes(feature));
}

export function firstAllowedPage(access) {
  return access?.allowedPages?.find((page) => ALL_PAGE_IDS.includes(page)) || null;
}
