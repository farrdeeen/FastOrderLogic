export const ALL_PAGE_IDS = [
  "dashboard",
  "orders",
  "create-order",
  "device-entry",
  "serial-search",
  "chat",
  "knowledge",
  "marketing",
];

// Feature-level permissions. Pages answer "which screens?"; features answer
// "which parts of a screen?" — needed because admin keeps the Dashboard page
// but loses the historical ranges and the three ops tabs on it.
export const ALL_FEATURE_IDS = [
  "dashboard:history", // This Month / 15 Days / 3 / 6 / 12 Months (Today is always on)
  "ai-failures",
  "invoice-pending",
  "stock-recon",
  "wholesale-pricing:edit", // viewing the price book is open to admins; editing is not
];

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
  "wholesale-pricing:edit": [
    "wholesale-pricing:edit",
    "wholesale_pricing_edit",
    "wholesalePricingEdit",
    "wholesale-pricing",
    "wholesale_pricing",
    "wholesalePricing",
    "wholesale",
  ],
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

// Admin is a downgraded tier: every page except the Knowledge Base, and none
// of the feature-gated surfaces. Super admin retains everything.
// Mirrors SUPER_ADMIN_ONLY_PAGE_IDS in backend/services/access_control.py.
// Marketing agents spend from a shared AI wallet and can publish in the store's
// name, so like the Knowledge Base it is not part of the default admin tier.
export const SUPER_ADMIN_ONLY_PAGE_IDS = ["knowledge", "marketing"];

export const ADMIN_PAGE_IDS = ALL_PAGE_IDS.filter(
  (page) => !SUPER_ADMIN_ONLY_PAGE_IDS.includes(page),
);

const SUPER_ADMIN_ROLES = ["superadmin", "super_admin", "super-admin", "owner"];
const ADMIN_ROLES = ["admin"];

const PAGE_ALIASES = {
  dashboard: ["dashboard", "home"],
  orders: ["orders", "order"],
  "create-order": ["create-order", "create_order", "createOrder", "orders:create"],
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
    return { allowedPages: [], features: [], isAdmin: false, isSuperAdmin: false };
  }

  const role = String(meta.role || meta.fol_role || "").trim().toLowerCase();

  if (SUPER_ADMIN_ROLES.includes(role) || isTruthy(meta.is_super_admin)) {
    return {
      allowedPages: [...ALL_PAGE_IDS],
      features: [...ALL_FEATURE_IDS],
      isAdmin: true,
      isSuperAdmin: true,
    };
  }

  // Plain `admin` (and the legacy `is_admin` flag) is now the downgraded tier.
  if (ADMIN_ROLES.includes(role) || isTruthy(meta.is_admin)) {
    return {
      allowedPages: [...ADMIN_PAGE_IDS],
      features: Array.from(new Set(extraFeatures(meta))),
      isAdmin: true,
      isSuperAdmin: false,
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
      isSuperAdmin: false,
    };
  }

  return {
    allowedPages: defaultAllowed ? [...ADMIN_PAGE_IDS] : [],
    features: [],
    isAdmin: false,
    isSuperAdmin: false,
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
      isSuperAdmin: Boolean(serverAccess.is_super_admin || serverAccess.isSuperAdmin),
    };
  }
  return accessFromMetadata(user?.publicMetadata, defaultAllowed);
}

export function canAccessPage(access, pageId) {
  const page = normalizePage(pageId);
  if (!page) return false;
  return Boolean(access?.allowedPages?.includes(page));
}

export function canUseFeature(access, featureId) {
  const feature = normalizeFeature(featureId);
  if (!feature) return false;
  if (access?.isSuperAdmin) return true;
  return Boolean(access?.features?.includes(feature));
}

export function firstAllowedPage(access) {
  return access?.allowedPages?.find((page) => ALL_PAGE_IDS.includes(page)) || null;
}
