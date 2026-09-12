import { UserButton } from "@clerk/clerk-react";

import { useEffect, useRef, useState, useCallback, useMemo, lazy, Suspense } from "react";
import api from "./api/axiosInstance";
import { useAuth, useUser } from "@clerk/clerk-react";
import OrdersTable from "./components/orders";
import SearchBar from "./components/SearchBar";
import NavDrawer from "./components/NavDrawer";
import ChatPage from "./chat/ChatPage";
import ChatNotificationListener from "./chat/ChatNotificationListener";
import ChatPeekHost from "./chat/ChatPeekHost";
import PublicSite from "./landing/PublicSite";
import { holdDecision, SESSION_GRACE_MS } from "./auth/sessionHold";
// Lazily loaded so three.js lands in its own chunk. A static import would put
// ~150 kB gzipped of 3D engine into the main bundle that every dashboard user
// downloads on every visit, for a page only public visitors ever open.
const AiAgentsPage = lazy(() => import("./landing/AiAgentsPage"));
import DeviceTransactionForm from "./components/DeviceTransactionForm";
import DashboardPage from "./dashboard/DashboardPage";
import SerialSearchPage from "./components/SerialSearchPage";
import ShipmentsPage from "./components/orders/ShipmentsPage";
// Lazy on purpose — these two are the heaviest pages in the app and neither is
// on the landing path. Knowledge pulls in d3-force for the Brain Map, Marketing
// pulls in three.js for the agent constellation; statically imported they rode
// along in the main bundle, so every user downloaded ~220 KB (gzipped) of code
// for tabs most of them never open. Both already mount lazily via <Fade
// mountOnEnter>, so the chunk fetch happens exactly when the tab is first shown.
const KnowledgeBasePage = lazy(() => import("./knowledge/KnowledgeBasePage"));
const MarketingPage = lazy(() => import("./marketing/MarketingPage"));
// Lazy for the same reason: a separate top-level module that most users never
// open, and it pulls in its own voice/audio layer.
const CallingPage = lazy(() => import("./calling/CallingPage"));
// Sitewide: the WhatsApp-style ringing card. Lazy, because it drags in the
// softphone, the ringtone and the presence heartbeat, and every byte of that in
// the entry chunk slows the FIRST paint of every page for everyone. It is
// rendered immediately below, so the chunk starts downloading on boot and is
// cached long before a call can ring.
const IncomingCallBar = lazy(() => import("./calling/IncomingCallBar"));
import { useThemeController } from "./dashboard/theme";
import {
  accessFromServer,
  canAccessPage,
  canUseFeature,
  firstAllowedPage,
} from "./auth/accessControl";
import { AccessProvider } from "./auth/AccessContext";

// ── Forms now live in components/forms/ ──────────────────────────────────────
import CreateOrderForm from "./components/forms/CreateOrderForm";
// Only reached from the Orders page and only by users who can create orders, so
// its review grid and slip renderer stay out of the main bundle.
const BulkOrdersPage = lazy(() => import("./components/orders/BulkOrdersPage"));

import {
  Dialog,
  DialogTitle,
  DialogContent,
  Box,
  Typography,
  Button,
  IconButton,
  Fade,
  Paper,
} from "@mui/material";
import { Menu as MenuIcon } from "@mui/icons-material";

const API_URL = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

const PAGE_SIZE = 500;
const PARALLEL_PAGES = 3;
const ACCESS_DEFAULT_ALLOWED =
  (import.meta.env.VITE_CLERK_ACCESS_DEFAULT || "deny").toLowerCase() === "allow";
const STOCK_RECON_STORAGE_KEY = "fol_stock_recon_in_progress";

function readStoredStockReconBanner() {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(STOCK_RECON_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    return parsed?.active ? parsed : null;
  } catch {
    return null;
  }
}

function formatStockReconDate(value) {
  if (!value) return "";
  return new Date(value).toLocaleDateString([], {
    day: "numeric",
    month: "short",
  });
}

function PaymentRedirectPage() {
  const token = decodeURIComponent(
    window.location.pathname.replace(/^\/pay\/?/, ""),
  ).replace(/^\{\{1\}\}/, "");
  const target = `${API_URL.replace(/\/$/, "")}/pay/${token}${window.location.search || ""}`;

  useEffect(() => {
    window.location.replace(target);
  }, [target]);

  return (
    <Box
      sx={{
        minHeight: "100dvh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: "#f7f6f3",
        fontFamily: "IBM Plex Sans, sans-serif",
        p: 2,
      }}
    >
      <Paper
        elevation={0}
        sx={{
          width: "100%",
          maxWidth: 360,
          p: 3,
          borderRadius: 2,
          border: "1px solid #E0E0E0",
          textAlign: "center",
        }}
      >
        <Typography sx={{ fontSize: 18, fontWeight: 700, mb: 1 }}>
          Opening Secure Payment
        </Typography>
        <Typography sx={{ fontSize: 14, color: "#616161", mb: 2 }}>
          Please wait while we redirect you to Razorpay.
        </Typography>
        <Button variant="contained" href={target}>
          Continue to payment
        </Button>
      </Paper>
    </Box>
  );
}

function AppToast({ toast, onClose }) {
  if (!toast) return null;
  const palette =
    toast.type === "error"
      ? { bg: "#fef2f2", border: "#fecaca", text: "#991b1b" }
      : { bg: "#ecfdf3", border: "#bbf7d0", text: "#166534" };

  return (
    <Box
      sx={{
        position: "fixed",
        right: { xs: 12, sm: 20 },
        bottom: { xs: 16, sm: 20 },
        zIndex: 2400,
        maxWidth: { xs: "calc(100vw - 24px)", sm: 420 },
        px: 1.5,
        py: 1.2,
        borderRadius: 2,
        border: `1px solid ${palette.border}`,
        background: palette.bg,
        color: palette.text,
        boxShadow: "0 16px 38px rgba(15,23,42,0.18)",
        display: "flex",
        alignItems: "center",
        gap: 1,
        fontSize: 13,
        fontWeight: 700,
      }}
    >
      <span style={{ flex: 1 }}>{toast.message}</span>
      <Box
        component="button"
        type="button"
        onClick={onClose}
        aria-label="Close notification"
        sx={{
          border: "none",
          background: "transparent",
          color: "inherit",
          cursor: "pointer",
          fontSize: 18,
          lineHeight: 1,
          px: 0.5,
        }}
      >
        ×
      </Box>
    </Box>
  );
}

/* Shown for the moment the lazy /ai-agents chunk is in flight. Matches that
   page's dark background so the load reads as one continuous page rather than a
   white flash followed by a dark page. */
function AiAgentsBoot() {
  return (
    <div
      style={{
        minHeight: "100dvh",
        display: "grid",
        placeItems: "center",
        background: "#05070f",
        color: "#7c89a3",
        fontFamily: "'IBM Plex Sans', system-ui, sans-serif",
        fontSize: 13,
        letterSpacing: "0.14em",
        textTransform: "uppercase",
      }}
    >
      Loading
    </div>
  );
}

/* Fallback for the lazily-loaded dashboard tabs. Deliberately plain and
   background-less: it sits inside the already-rendered app shell, so anything
   with its own colour would flash a panel that the real page then replaces. */
function PageBoot() {
  return (
    <div
      style={{
        minHeight: 240,
        display: "grid",
        placeItems: "center",
        color: "#94a3b8",
        fontSize: 13,
      }}
    >
      Loading…
    </div>
  );
}

export default function App() {
  // Payment redirect is a standalone page — render it before the main app so the
  // app's hooks never run on that path (keeps hook order stable in AppInner).
  if (window.location.pathname.startsWith("/pay")) {
    return <PaymentRedirectPage />;
  }
  // The public AI-agents pitch page. Rendered before auth on purpose: it is a
  // marketing page that must load for a signed-out visitor (and for a crawler)
  // without waiting on Clerk, and it must not be gated by a session.
  if (window.location.pathname.startsWith("/ai-agents")) {
    return (
      <Suspense fallback={<AiAgentsBoot />}>
        <AiAgentsPage />
      </Suspense>
    );
  }
  return <AppInner />;
}

/* ── Session hysteresis ──────────────────────────────────────────────────────
   Clerk's <SignedIn>/<SignedOut> switch on the very first frame `isSignedIn`
   turns false. This app runs a Clerk *development* instance, where the session
   lives on clerk.accounts.dev and every refresh needs a third-party-cookie
   handshake against our domain — Safari's ITP and the partitioned cookie jar of
   an iOS home-screen PWA block that often enough for the flag to flicker
   several times a minute. Each flicker unmounted the entire app and flashed the
   public landing page in its place, re-running ~10 API calls, three WebSockets
   and the service-worker registration on the way back. That was the "jitter".

   So once signed in we keep rendering across a gap of up to SESSION_GRACE_MS
   before believing it. This does not loosen access control: every API call is
   still verified server-side against Clerk's JWKS, so a session that is really
   gone yields 401s and no new data, grace or no grace. Signing out is exempt —
   see the patch below — so it still takes effect instantly.
   ────────────────────────────────────────────────────────────────────────── */
function useStickySignedIn() {
  const { isLoaded, isSignedIn } = useAuth();
  const [held, setHeld] = useState(false);

  useEffect(() => {
    const decision = holdDecision({
      isLoaded,
      isSignedIn,
      held,
      deliberateSignOut: window.__folDeliberateSignOut,
    });
    if (decision === "grab") {
      window.__folDeliberateSignOut = false;
      setHeld(true);
      return undefined;
    }
    if (decision === "release") {
      setHeld(false);
      return undefined;
    }
    if (decision === "schedule") {
      const timer = setTimeout(() => setHeld(false), SESSION_GRACE_MS);
      return () => clearTimeout(timer);
    }
    return undefined;
  }, [isLoaded, isSignedIn, held]);

  // Clerk's <UserButton> calls Clerk.signOut() directly, so that call IS the
  // signal that a sign-out is deliberate rather than a dropped handshake.
  // Patched once and guarded: if Clerk stops exposing it, the worst case is
  // that signing out waits out the grace above.
  useEffect(() => {
    const clerk = window.Clerk;
    if (!isLoaded || typeof clerk?.signOut !== "function") return;
    if (clerk.__folSignOutPatched) return;
    const signOut = clerk.signOut.bind(clerk);
    clerk.signOut = (...args) => {
      window.__folDeliberateSignOut = true;
      return signOut(...args);
    };
    clerk.__folSignOutPatched = true;
  }, [isLoaded]);

  return { isLoaded, isSignedIn: isSignedIn || held };
}

function AppInner() {
  const { isLoaded, isSignedIn } = useStickySignedIn();
  const { user } = useUser();

  // ── Orders state ──────────────────────────────────────────────────────────
  const [orders, setOrders] = useState([]);
  const [isInitialLoading, setIsInitialLoading] = useState(true);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  const [totalEstimate, setTotalEstimate] = useState(null);
  const [syncing, setSyncing] = useState(false);

  const [filters, setFilters] = useState({
    search: "",
    quick_status: "",
    channel: "",
    date_from: "",
    date_to: "",
  });

  const [activePage, setActivePage] = useState("dashboard");
  // Which parcel the Shipments page should open on arrival (notification tap
  // or ?shipment=… deep link), and the alert count shown on its button.
  const [focusShipment, setFocusShipment] = useState(null);
  const [shipmentAlerts, setShipmentAlerts] = useState(0);
  const { dark } = useThemeController();
  // Dashboard, Orders, Chat and Knowledge are dark-aware; the shell goes dark on
  // those pages. A page missing from this list renders its own dark cards on a
  // #f7f6f3 shell — which is exactly how Bulk Orders looked wrong long after its
  // own stylesheet had been themed. Add the page here when you theme it.
  const shellDark = dark && ["dashboard", "orders", "chat", "knowledge", "marketing", "calling", "bulk-orders", "shipments"].includes(activePage);
  const shellBg = shellDark ? "#070b16" : "#f7f6f3";

  // Drive the global theme attribute that the Orders + Chat stylesheets key off
  // (their CSS variables flip under :root[data-fol-theme="dark"]).
  useEffect(() => {
    document.documentElement.setAttribute(
      "data-fol-theme",
      dark ? "dark" : "light",
    );
  }, [dark]);

  // Paint the <body> too, so the light `bg-gray-100` never peeks at the edges
  // (this was the thin light "border" around the dark dashboard).
  useEffect(() => {
    document.body.style.background = shellDark ? "#05070f" : "";
    return () => {
      document.body.style.background = "";
    };
  }, [shellDark]);
  const [invoiceLoading, setInvoiceLoading] = useState({});
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [serverAccess, setServerAccess] = useState(null);
  const [stockReconBanner, setStockReconBanner] = useState(() =>
    readStoredStockReconBanner(),
  );
  const [invoiceConfirmOrderId, setInvoiceConfirmOrderId] = useState(null);
  const [appToast, setAppToast] = useState(null);

  const fetchRunRef = useRef(0);
  const appToastTimerRef = useRef(null);

  const showAppToast = useCallback((message, type = "success") => {
    if (appToastTimerRef.current) clearTimeout(appToastTimerRef.current);
    setAppToast({ message, type });
    appToastTimerRef.current = setTimeout(() => setAppToast(null), 3800);
  }, []);

  useEffect(() => {
    return () => {
      if (appToastTimerRef.current) clearTimeout(appToastTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!isLoaded || !isSignedIn) {
      setServerAccess(null);
      return;
    }

    let cancelled = false;
    api
      .get("/auth/me")
      .then((res) => {
        if (!cancelled) setServerAccess(res.data || null);
      })
      .catch(() => {
        // Deliberately keeps the last known good access. Nulling it here used to
        // collapse `access` to the defaults mid-session, which bounced the
        // operator off whatever page they were on every time the network (or the
        // Clerk handshake) hiccuped. The signed-out branch above is the only
        // place that should clear it.
      });

    return () => {
      cancelled = true;
    };
  }, [isLoaded, isSignedIn, user?.id]);

  const access = useMemo(
    () => accessFromServer(serverAccess, user, ACCESS_DEFAULT_ALLOWED),
    [serverAccess, user],
  );

  // Single gate for every page, including Marketing. It used to carry an extra
  // `|| isSuperAdmin` hatch for Marketing; that is gone, because super admins
  // hold every page id anyway and keeping it would have handed Marketing to
  // super admins ONLY — silently undoing the manager grant. Marketing is now
  // manager-and-above via MANAGER_ONLY_PAGE_IDS in auth/accessControl.js, and
  // "product-reels" still resolves through the page aliases for anyone whose
  // Clerk metadata predates the rename.
  // (Brain Map lives as a tab inside the Knowledge page itself.)
  const canAccess = useCallback(
    (pageId) => canAccessPage(access, pageId),
    [access],
  );
  const hasAnyAccess = access.allowedPages.length > 0;

  useEffect(() => {
    const handleStockReconStatus = (event) => {
      const detail = event.detail;
      setStockReconBanner(detail?.active ? detail : null);
    };
    const handleStorage = (event) => {
      if (event.key === STOCK_RECON_STORAGE_KEY) {
        setStockReconBanner(readStoredStockReconBanner());
      }
    };

    window.addEventListener("stock-recon:status", handleStockReconStatus);
    window.addEventListener("storage", handleStorage);
    return () => {
      window.removeEventListener("stock-recon:status", handleStockReconStatus);
      window.removeEventListener("storage", handleStorage);
    };
  }, []);

  useEffect(() => {
    const handleAppNavigate = (event) => {
      const page = event.detail?.page;
      if (!page || !canAccess(page)) return;
      setActivePage(page);
      setMobileNavOpen(false);
    };
    window.addEventListener("app:navigate", handleAppNavigate);
    return () => window.removeEventListener("app:navigate", handleAppNavigate);
  }, [canAccess]);

  useEffect(() => {
    if (!isLoaded || !isSignedIn) return;
    if (canAccess(activePage)) return;

    const fallback = firstAllowedPage(access);
    if (fallback) setActivePage(fallback);
  }, [access, activePage, canAccess, isLoaded, isSignedIn]);

  useEffect(() => {
    if (!isLoaded || !isSignedIn) return;
    const params = new URLSearchParams(window.location.search);
    // ?chat_session=… (a deep link to one conversation) or ?page=chat (open the
    // chat workspace in a standalone tab, so operators can keep Orders open beside it).
    if ((params.get("chat_session") || params.get("page") === "chat") && canAccess("chat"))
      setActivePage("chat");
    // ?page=calling (optionally with &call=<id>) — this app has no router, so a
    // query parameter is how a page is deep-linked.
    if (params.get("page") === "calling" && canAccess("calling")) setActivePage("calling");
    // ?page=shipments&shipment=<order_id> — a shipment alert tapped with the
    // app closed (the service worker opens this URL).
    if (params.get("page") === "shipments" && canAccess("shipments")) {
      setFocusShipment(params.get("shipment") || null);
      setActivePage("shipments");
    }
  }, [canAccess, isLoaded, isSignedIn]);

  // A shipment alert tapped while the app is open: the service worker focuses
  // this window and posts the packet id instead of navigating (same pattern
  // as call and chat notifications).
  useEffect(() => {
    const onWorkerMessage = (event) => {
      if (event.data?.type !== "shipment_notification_click") return;
      setFocusShipment(event.data.order_id || null);
      window.dispatchEvent(new CustomEvent("app:navigate", { detail: { page: "shipments" } }));
    };
    navigator.serviceWorker?.addEventListener?.("message", onWorkerMessage);
    return () => navigator.serviceWorker?.removeEventListener?.("message", onWorkerMessage);
  }, []);

  // Alert count on the Shipments button. Read once per visit to Orders, and
  // again whenever the tracker relays a change over the orders socket.
  useEffect(() => {
    if (!isLoaded || !isSignedIn || activePage !== "orders" || !canAccess("shipments")) return;
    let cancelled = false;
    api
      .get("/couriers/shipments/summary")
      .then((res) => {
        if (!cancelled) setShipmentAlerts((res.data?.delayed || 0) + (res.data?.ndr || 0));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [activePage, canAccess, isLoaded, isSignedIn]);

  const pageTitle = {
    dashboard: "📊 Dashboard",
    orders: "📦 Orders Management",
    chat: "💬 Chat Support",
    "create-order": "🆕 Create New Order",
    shipments: "🚚 Shipments",
    "bulk-orders": "📥 Bulk Orders",
    "device-entry": "Bulk Device In/Out",
    "serial-search": "🔎 Serial & Order Search",
    knowledge: "🧠 AI Knowledge Base",
    marketing: "📣 Marketing Agents",
    calling: "📞 Calling",
  }[activePage];

  // ── Core fetch: parallel count + page-0, then concurrent batches ──────────
  const fetchAllOrders = useCallback(async (activeFilters) => {
    const run = ++fetchRunRef.current;

    setIsInitialLoading(true);
    setIsLoadingMore(false);
    setOrders([]);
    setTotalEstimate(null);

    const apiParams = {
      channel: activeFilters.channel || undefined,
      date_from: activeFilters.date_from || undefined,
      date_to: activeFilters.date_to || undefined,
    };

    const [countResult, page0Result] = await Promise.allSettled([
      api.get("/orders/count", { params: apiParams }),
      api.get("/orders", {
        params: { ...apiParams, limit: PAGE_SIZE, offset: 0 },
      }),
    ]);

    if (fetchRunRef.current !== run) return;

    if (countResult.status === "fulfilled") {
      setTotalEstimate(countResult.value.data?.count ?? null);
    }
    if (page0Result.status === "rejected") {
      console.error("fetchAllOrders page-0 error:", page0Result.reason);
      setIsInitialLoading(false);
      return;
    }

    const firstBatch = page0Result.value.data || [];
    setIsInitialLoading(false);

    if (firstBatch.length < PAGE_SIZE) {
      setOrders(firstBatch);
      setIsLoadingMore(false);
      return;
    }

    setIsLoadingMore(true);
    const accumulated = [...firstBatch];
    let offset = PAGE_SIZE;
    let done = false;

    while (!done) {
      if (fetchRunRef.current !== run) return;

      const batch = [];
      for (let i = 0; i < PARALLEL_PAGES; i++) {
        batch.push(
          api
            .get("/orders", {
              params: {
                ...apiParams,
                limit: PAGE_SIZE,
                offset: offset + i * PAGE_SIZE,
              },
            })
            .then((r) => ({ ok: true, data: r.data || [], pageIndex: i }))
            .catch((err) => ({ ok: false, err, pageIndex: i })),
        );
      }

      const results = await Promise.all(batch);
      if (fetchRunRef.current !== run) return;

      for (const result of results) {
        if (!result.ok) {
          done = true;
          break;
        }
        accumulated.push(...result.data);
        if (result.data.length < PAGE_SIZE) {
          done = true;
          break;
        }
      }

      offset += PARALLEL_PAGES * PAGE_SIZE;
      if (fetchRunRef.current === run) setOrders([...accumulated]);
    }

    if (fetchRunRef.current !== run) return;
    setOrders(accumulated);
    setIsLoadingMore(false);
  }, []);

  useEffect(() => {
    if (!isLoaded || !isSignedIn) return;
    if (!canAccess("orders")) return;
    if (activePage !== "orders") return;
    fetchAllOrders(filters);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    filters.channel,
    filters.date_from,
    filters.date_to,
    activePage,
    isLoaded,
    isSignedIn,
    fetchAllOrders,
    canAccess,
  ]);

  // ── Delta / optimistic merge ──────────────────────────────────────────────
  const handleOrdersUpdate = useCallback((changedOrders) => {
    setOrders((prev) => {
      const map = new Map(prev.map((o) => [o.order_id, o]));
      const newEntries = [];
      for (const changed of changedOrders) {
        if (map.has(changed.order_id)) {
          map.set(changed.order_id, {
            ...map.get(changed.order_id),
            ...changed,
          });
        } else {
          newEntries.push(changed);
        }
      }
      if (newEntries.length === 0) return Array.from(map.values());
      return [...newEntries, ...Array.from(map.values())];
    });
  }, []);

  const handleOrdersDelete = useCallback((orderId) => {
    setOrders((prev) => prev.filter((o) => o.order_id !== orderId));
  }, []);

  // ── Sync Wix ──────────────────────────────────────────────────────────────
  const handleSyncWix = async () => {
    try {
      setSyncing(true);
      const res = await api.get("/sync/wix");
      alert(
        `Wix Sync Completed\nInserted: ${res.data.inserted}\nSkipped: ${res.data.skipped}`,
      );
      fetchAllOrders(filters);
    } catch {
      alert("❌ Wix sync failed");
    } finally {
      setSyncing(false);
    }
  };

  const createZohoInvoice = async (orderId) => {
    if (!orderId) return;
    setInvoiceConfirmOrderId(null);
    setInvoiceLoading((prev) => ({ ...prev, [orderId]: true }));
    try {
      const res = await api.post(`/zoho/invoice/${encodeURIComponent(orderId)}`);
      showAppToast("Invoice created successfully.");
      if (res.data?.invoice_number) {
        handleOrdersUpdate([
          { order_id: orderId, invoice_number: res.data.invoice_number },
        ]);
      }
    } catch (err) {
      console.error(err);
      const detail =
        err?.response?.data?.detail ||
        err?.response?.data?.message ||
        "Invoice creation failed.";
      showAppToast(detail, "error");
    } finally {
      setInvoiceLoading((prev) => ({ ...prev, [orderId]: false }));
    }
  };

  // ── Action handler ────────────────────────────────────────────────────────
  const handleAction = async (orderId, action, payload) => {
    try {
      switch (action) {
        case "mark-paid":
          await api.put(`/orders/${encodeURIComponent(orderId)}/mark-paid`);
          break;
        case "mark-paid-utr":
          await api.put(
            `/orders/${encodeURIComponent(orderId)}/mark-paid-utr`,
            { utr_number: payload },
          );
          break;
        case "toggle-payment":
          await api.put(
            `/orders/${encodeURIComponent(orderId)}/toggle-payment`,
          );
          break;
        case "update-delivery":
          await api.put(
            `/orders/${encodeURIComponent(orderId)}/update-delivery`,
            { status: payload },
          );
          break;
        case "mark-fulfilled":
          await api.put(
            `/orders/${encodeURIComponent(orderId)}/mark-fulfilled`,
          );
          break;
        case "mark-delhivery":
          await api.put(
            `/orders/${encodeURIComponent(orderId)}/mark-delhivery`,
            { awb: payload },
          );
          break;
        case "update-awb":
          await api.put(`/orders/${encodeURIComponent(orderId)}/update-awb`, {
            awb_number: payload,
          });
          break;
        case "update-invoice-number":
          await api.put(
            `/orders/${encodeURIComponent(orderId)}/update-invoice-number`,
            { invoice_number: payload },
          );
          break;
        case "create-invoice":
          setInvoiceConfirmOrderId(orderId);
          return;
        case "download-invoice":
          window.open(
            `${API_URL}/zoho/orders/${encodeURIComponent(orderId)}/invoice/print`,
          );
          return;
        case "update-remarks":
          await api.put(`/orders/${encodeURIComponent(orderId)}/remarks`, {
            remarks: payload,
          });
          break;
        case "serial-status-updated":
          handleOrdersUpdate([{ order_id: orderId, serial_status: payload }]);
          return;
        case "reject":
          await api.put(`/orders/${encodeURIComponent(orderId)}/reject`);
          break;
        case "delete-order":
          if (!window.confirm("Delete this order?")) return;
          await api.delete(`/orders/${encodeURIComponent(orderId)}`);
          setOrders((prev) => prev.filter((o) => o.order_id !== orderId));
          return;
        case "refresh":
          return;
        default:
          console.warn("Unknown action:", action);
          return;
      }
    } catch (err) {
      console.error(`Action "${action}" failed for ${orderId}:`, err);
      showAppToast("Action failed. Please try again.", "error");
    }
  };

  const handleNavigate = (section) => {
    setActivePage(section);
    setMobileNavOpen(false);
  };

  // ─────────────────────────────────────────────────────────────────────────
  // RENDER
  // ─────────────────────────────────────────────────────────────────────────
  return (
    <AccessProvider access={access}>
      {/* ═════════════ SIGNED OUT ═════════════ */}
      {isLoaded && !isSignedIn && <PublicSite />}

      {/* ═════════════ SIGNED IN ═════════════ */}
      {isSignedIn && (
        <>
        <AppToast toast={appToast} onClose={() => setAppToast(null)} />
        <Dialog
          open={Boolean(invoiceConfirmOrderId)}
          onClose={() => setInvoiceConfirmOrderId(null)}
          fullWidth
          maxWidth="xs"
          PaperProps={{
            sx: {
              borderRadius: 3,
              boxShadow: "0 22px 60px rgba(15,23,42,0.24)",
            },
          }}
        >
          <DialogTitle sx={{ fontSize: 18, fontWeight: 800, pb: 1 }}>
            Create Zoho invoice?
          </DialogTitle>
          <DialogContent sx={{ color: "#475569", fontSize: 14, pt: 0 }}>
            This will create an invoice for order{" "}
            <strong>{invoiceConfirmOrderId}</strong> in Zoho. Please confirm
            before continuing.
          </DialogContent>
          <Box
            sx={{
              display: "flex",
              justifyContent: "flex-end",
              gap: 1,
              p: 2,
              pt: 1,
            }}
          >
            <Button
              variant="outlined"
              onClick={() => setInvoiceConfirmOrderId(null)}
              sx={{ borderRadius: 2 }}
            >
              Cancel
            </Button>
            <Button
              variant="contained"
              onClick={() => createZohoInvoice(invoiceConfirmOrderId)}
              disabled={Boolean(invoiceLoading[invoiceConfirmOrderId])}
              sx={{ borderRadius: 2 }}
            >
              {invoiceLoading[invoiceConfirmOrderId]
                ? "Creating..."
                : "Create invoice"}
            </Button>
          </Box>
        </Dialog>
        {canAccess("chat") && <ChatNotificationListener />}
        {canAccess("chat") && <ChatPeekHost />}
        {/* A ringing call is answerable from any page, not only from Calling. */}
        {canAccess("calling") && (
          <Suspense fallback={null}>
            <IncomingCallBar onOpenCall={() => setActivePage("calling")} />
          </Suspense>
        )}
        {stockReconBanner?.active && canUseFeature(access, "stock-recon") && (
          <Box
            role="button"
            tabIndex={0}
            onClick={() => {
              if (canAccess("dashboard")) setActivePage("dashboard");
              setMobileNavOpen(false);
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                if (canAccess("dashboard")) setActivePage("dashboard");
              }
            }}
            sx={{
              position: "fixed",
              top: { xs: 8, sm: 12 },
              left: "50%",
              transform: "translateX(-50%)",
              zIndex: 1800,
              display: "flex",
              alignItems: "center",
              gap: 1,
              maxWidth: { xs: "calc(100vw - 20px)", sm: 520 },
              width: { xs: "calc(100vw - 20px)", sm: "auto" },
              px: { xs: 1.5, sm: 2 },
              py: 1,
              borderRadius: 2,
              border: "1px solid #fde68a",
              background: "#fffbeb",
              boxShadow: "0 10px 28px rgba(15, 23, 42, 0.18)",
              color: "#78350f",
              cursor: canAccess("dashboard") ? "pointer" : "default",
            }}
          >
            <Typography
              sx={{
                fontSize: 13,
                fontWeight: 800,
                lineHeight: 1.2,
                whiteSpace: "nowrap",
              }}
            >
              Stock recon in progress
            </Typography>
            {stockReconBanner.week_start && stockReconBanner.week_end && (
              <Typography
                sx={{
                  fontSize: 12,
                  fontWeight: 600,
                  color: "#92400e",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                  minWidth: 0,
                }}
              >
                {formatStockReconDate(stockReconBanner.week_start)} -{" "}
                {formatStockReconDate(stockReconBanner.week_end)}
              </Typography>
            )}
          </Box>
        )}
        <Box
          sx={{
            display: "flex",
            fontFamily: "IBM Plex Sans, sans-serif",
            minHeight: "100dvh",
            width: "100%",
            maxWidth: "100vw",
            background: shellBg,
            overflow: activePage === "chat" ? "hidden" : "hidden auto",
          }}
        >
          <NavDrawer
            onNavigate={handleNavigate}
            mobileOpen={mobileNavOpen}
            onMobileClose={() => setMobileNavOpen(false)}
            allowedPages={access.allowedPages}
            isSuperAdmin={access.isSuperAdmin}
          />

          <Box
            component="main"
            sx={{
              flexGrow: 1,
              p:
                activePage === "chat" || activePage === "dashboard"
                  ? 0
                  : { xs: 1, sm: 3, md: 4 },
              background: shellBg,
              transition: "background 0.4s ease",
              boxSizing: "border-box",
              display: "flex",
              flexDirection: "column",
              height: activePage === "chat" ? "100dvh" : "auto",
              minHeight: "100dvh",
              minWidth: 0,
              width: "100%",
              maxWidth: "100vw",
              overflow: activePage === "chat" ? "hidden" : "hidden auto",
              ...(activePage === "chat" && {
                "@media (min-width: 769px)": { p: 2 },
              }),
            }}
          >
            {/* TOP BAR — hidden on the dashboard (it renders its own header row
                with the nav + theme toggle + refresh + account button, giving the
                charts the full screen with no surrounding chrome). */}
            {activePage !== "dashboard" && (
            <Box
              sx={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                mb: activePage === "chat" ? 2 : 1,
                flexShrink: 0,
                gap: 1,
                "@media (max-width: 768px)": {
                  position: "sticky",
                  top: 0,
                  zIndex: 20,
                  background: shellBg,
                  py: 1,
                },
                ...(activePage === "chat" && {
                  "@media (max-width: 768px)": { display: "none" },
                }),
              }}
            >
              <Box sx={{ display: "flex", alignItems: "center", minWidth: 0 }}>
                <IconButton
                  aria-label="Open navigation"
                  onClick={() => setMobileNavOpen(true)}
                  sx={{
                    display: "none",
                    mr: 0.75,
                    color: shellDark ? "#c6d0e4" : "#264653",
                    "@media (max-width: 768px)": { display: "inline-flex" },
                  }}
                >
                  <MenuIcon />
                </IconButton>
                <Typography
                  variant="h5"
                  sx={{
                    fontWeight: 600,
                    fontFamily: "IBM Plex Sans, sans-serif",
                    color: shellDark ? "#e9eef8" : "#1f2937",
                    minWidth: 0,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    "@media (max-width: 768px)": { fontSize: 20 },
                  }}
                >
                  {pageTitle}
                </Typography>
              </Box>
              <UserButton afterSignOutUrl="/" />
            </Box>
            )}

            {/* ═══════════ ORDERS PAGE ═══════════ */}
            {!hasAnyAccess && (
              <Paper
                elevation={0}
                sx={{
                  p: 3,
                  borderRadius: 2,
                  border: "1px solid #e5e7eb",
                  maxWidth: 520,
                }}
              >
                <Typography sx={{ fontSize: 18, fontWeight: 700, mb: 1 }}>
                  Access not assigned
                </Typography>
                <Typography sx={{ fontSize: 14, color: "#64748b" }}>
                  Your Clerk account is signed in, but this app has no pages
                  enabled for it yet.
                </Typography>
              </Paper>
            )}

            <Fade
              in={activePage === "orders" && canAccess("orders")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <Box
                  sx={{
                    display: "flex",
                    flexWrap: "wrap",
                    gap: 1,
                    mb: 2,
                    "& .MuiButton-root": {
                      minWidth: 0,
                      "@media (max-width: 640px)": {
                        flex: "1 1 calc(50% - 8px)",
                        px: 1,
                      },
                      "@media (max-width: 380px)": {
                        flexBasis: "100%",
                      },
                    },
                  }}
                >
                  <Button
                    variant="contained"
                    onClick={handleSyncWix}
                    disabled={syncing}
                  >
                    {syncing ? "Syncing..." : "🔄 Sync Wix Orders"}
                  </Button>
                  {canAccess("create-order") && (
                    <Button
                      variant="contained"
                      onClick={() => setActivePage("create-order")}
                    >
                      ➕ Create Order
                    </Button>
                  )}
                  {canAccess("create-order") && (
                    <Button
                      variant="contained"
                      onClick={() => setActivePage("bulk-orders")}
                    >
                      📥 Bulk Order
                    </Button>
                  )}
                  {canAccess("device-entry") && (
                    <Button
                      variant="contained"
                      onClick={() => setActivePage("device-entry")}
                    >
                      Bulk In/Out
                    </Button>
                  )}
                  {canAccess("serial-search") && (
                    <Button
                      variant="contained"
                      onClick={() => setActivePage("serial-search")}
                    >
                      🔎 Serial Search
                    </Button>
                  )}
                  {canAccess("shipments") && (
                    <Button
                      variant="contained"
                      color={shipmentAlerts > 0 ? "error" : "primary"}
                      onClick={() => setActivePage("shipments")}
                    >
                      🚚 Shipments{shipmentAlerts > 0 ? ` (${shipmentAlerts})` : ""}
                    </Button>
                  )}
                </Box>
                <SearchBar filters={filters} setFilters={setFilters} orders={orders} />

                <OrdersTable
                  orders={orders}
                  filters={filters}
                  onAction={handleAction}
                  onOrdersUpdate={handleOrdersUpdate}
                  onOrdersDelete={handleOrdersDelete}
                  isInitialLoading={isInitialLoading}
                  isLoadingMore={isLoadingMore}
                  loadedCount={orders.length}
                  totalEstimate={totalEstimate}
                  invoiceLoading={invoiceLoading}
                />
              </div>
            </Fade>

            {/* ═══════════ CREATE ORDER PAGE ═══════════ */}
            <Fade
              in={activePage === "create-order" && canAccess("create-order")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ flex: 1, minHeight: 0, width: "100%" }}>
                {/*
                  CreateOrderForm now owns its header with Back / Browse / Add Customer.
                  No wrapper buttons needed here — keeps App.jsx clean and avoids
                  any layout that would trigger vertical scroll.
                */}
                <CreateOrderForm
                  onOrderCreated={() => {
                    setActivePage("orders");
                    fetchAllOrders(filters);
                  }}
                  onBack={() => setActivePage("orders")}
                />
              </div>
            </Fade>

            {/* ═══════════ BULK ORDERS PAGE ═══════════
                Gated on create-order: entering orders in bulk is entering
                orders, so it needs no permission of its own. */}
            <Fade
              in={activePage === "bulk-orders" && canAccess("create-order")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <Suspense fallback={<PageBoot />}>
                  <BulkOrdersPage
                    onBack={() => setActivePage("orders")}
                    onOrdersCreated={() => fetchAllOrders(filters)}
                  />
                </Suspense>
              </div>
            </Fade>

            {/* ═══════════ CHAT PAGE ═══════════ */}
            <div
              style={{
                display: activePage === "chat" && canAccess("chat") ? "flex" : "none",
                flex: 1,
                minHeight: 0,
                width: "100%",
                maxWidth: "100vw",
                overflow: "hidden",
              }}
            >
              {activePage === "chat" && canAccess("chat") && (
                <ChatPage onOpenNav={() => setMobileNavOpen(true)} />
              )}
            </div>

            {/* ═══════════ DEVICE ENTRY PAGE ═══════════ */}
            <Fade
              in={activePage === "device-entry" && canAccess("device-entry")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <Paper sx={{ p: { xs: 1.5, sm: 3 }, borderRadius: 2 }}>
                  <Button
                    variant="outlined"
                    onClick={() => setActivePage("orders")}
                    sx={{ mb: 3 }}
                  >
                    ⬅ Back to Orders
                  </Button>
                  <DeviceTransactionForm />
                </Paper>
              </div>
            </Fade>
            <Fade
              in={activePage === "serial-search" && canAccess("serial-search")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <Button
                  variant="outlined"
                  onClick={() => setActivePage("orders")}
                  sx={{ mb: 3 }}
                >
                  ⬅ Back to Orders
                </Button>
                <SerialSearchPage />
              </div>
            </Fade>
            {/* ═══════════ SHIPMENTS PAGE ═══════════
                Gated on orders: it is a view over dispatched orders. */}
            <Fade
              in={activePage === "shipments" && canAccess("shipments")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <Button
                  variant="outlined"
                  onClick={() => setActivePage("orders")}
                  sx={{ mb: 2 }}
                >
                  ⬅ Back to Orders
                </Button>
                <ShipmentsPage
                  focusOrderId={focusShipment}
                  onFocusConsumed={() => setFocusShipment(null)}
                />
              </div>
            </Fade>
            {/* ═══════════ DASHBOARD PAGE ═══════════ */}

            <Fade
              in={activePage === "dashboard" && canAccess("dashboard")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <DashboardPage onOpenNav={() => setMobileNavOpen(true)} />
              </div>
            </Fade>

            {/* ═══════════ KNOWLEDGE BASE PAGE ═══════════ */}
            <Fade
              in={activePage === "knowledge" && canAccess("knowledge")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <Suspense fallback={<PageBoot />}>
                  <KnowledgeBasePage isSuperAdmin={access.isSuperAdmin} />
                </Suspense>
              </div>
            </Fade>

            {/* ═══════════ MARKETING AGENTS (manager and above) ═══════════ */}
            <Fade
              in={activePage === "marketing" && canAccess("marketing")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <Suspense fallback={<PageBoot />}>
                  <MarketingPage />
                </Suspense>
              </div>
            </Fade>

            {/* ═══════════ CALLING (manager and above) ═══════════ */}
            <Fade
              in={activePage === "calling" && canAccess("calling")}
              mountOnEnter
              unmountOnExit
            >
              <div style={{ width: "100%", minWidth: 0 }}>
                <Suspense fallback={<PageBoot />}>
                  <CallingPage />
                </Suspense>
              </div>
            </Fade>
          </Box>
        </Box>
        </>
      )}
    </AccessProvider>
  );
}
