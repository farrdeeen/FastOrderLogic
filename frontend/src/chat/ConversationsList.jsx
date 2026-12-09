// src/chat/ConversationsList.jsx
import { useState, useEffect, useCallback, useRef } from "react";
import { Box, Typography, CircularProgress } from "@mui/material";
import { Bell, Menu, Search, MessageCirclePlus, ExternalLink, Smartphone, BadgeCheck } from "lucide-react";
import { fetchConversations } from "./chatApi";
import NewMarketingMessageDialog from "./NewMarketingMessageDialog";
import AppSettingsDialog from "./AppSettingsDialog";
import { useAccess } from "../auth/AccessContext";
import {
  ensureChatPushSubscription,
  isIosDevice,
  isStandaloneApp,
  pushFailureMessage,
} from "./pushNotifications";
import {
  chatStyles,
  CHAT_FILTERS,
  FLAG_COLORS,
  avatarColor,
  WA,
} from "./styles";

// WhatsApp-style timestamp: today → time, yesterday → "Yesterday", within the
// last week → weekday, older → date. Uses CALENDAR-day difference (not a 24h
// window) so a message from late last night correctly reads "Yesterday".
function formatTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const msgDay = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const diffDays = Math.round((today - msgDay) / 86400000);
  if (diffDays <= 0)
    return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (diffDays === 1) return "Yesterday";
  if (diffDays < 7) return d.toLocaleDateString([], { weekday: "long" });
  return d.toLocaleDateString([], {
    day: "2-digit",
    month: "2-digit",
    year: "2-digit",
  });
}

// Most-recent-first by last message time. Keeps the list ordered by time/date
// regardless of flag changes or partial in-place updates (chats with no
// messages yet fall back to creation order at the bottom).
function byRecency(a, b) {
  const ta = a.last_message_at ? new Date(a.last_message_at).getTime() : 0;
  const tb = b.last_message_at ? new Date(b.last_message_at).getTime() : 0;
  return tb - ta;
}

// Customer category (from the customer tables): 1=Wholesaler 2=Retailer 3=Consumer
const CATEGORY_LABELS = { 1: "Wholesaler", 2: "Retailer", 3: "Consumer" };

function categoryOf(conv) {
  const n = Number(conv.customer_category);
  return CATEGORY_LABELS[n] ? n : null;
}

// The saved customer-table name wins over the WhatsApp profile name.
function displayName(conv) {
  return conv.customer_name || conv.wa_contact_name || conv.phone_number;
}

function getBadges(conv) {
  const badges = [];
  if (conv.flag === "flagged") badges.push("flagged");
  if (conv.flag === "urgent") badges.push("urgent");
  if (conv.linked_order_id) badges.push("order");
  if (conv.status === "resolved") badges.push("resolved");
  if (conv.lead_source === "affiliate") badges.push("affiliate");
  if (conv.lead_source === "indiamart") badges.push("indiamart");
  if (conv.lead_source === "admin") badges.push("admin");
  if (conv.lead_source === "abandoned_cart") badges.push("cart");
  if (conv.channel === "app_md") badges.push("app_md");
  if (conv.channel === "app_staff") badges.push("app_staff");
  return badges;
}

function isHumanMode(value) {
  if (typeof value === "string") {
    const normalized = value.trim().toLowerCase();
    return normalized === "1" || normalized === "true" || normalized === "yes";
  }
  return Boolean(value);
}

function matchesFilter(conv, filterId) {
  // A staff template nobody has replied to lives ONLY under Outreach.
  if (conv.awaiting_reply) return filterId === "outreach";
  if (filterId === "outreach") return false;
  if (filterId === "all") return true;
  if (filterId === "flagged") return conv.flag === "flagged";
  if (filterId === "urgent") return conv.flag === "urgent";
  if (filterId === "active") return conv.status === "active";
  if (filterId === "orders") return !!conv.linked_order_id;
  if (filterId === "resolved") return conv.status === "resolved";
  if (filterId === "affiliate") return conv.lead_source === "affiliate";
  if (filterId === "indiamart") return conv.lead_source === "indiamart";
  if (filterId === "wholesaler") return categoryOf(conv) === 1;
  if (filterId === "retailer") return categoryOf(conv) === 2;
  if (filterId === "consumer") return categoryOf(conv) === 3;
  if (filterId === "app_staff") return conv.channel === "app_staff";
  if (filterId === "app_md") return conv.channel === "app_md";
  return true;
}

function toChat(conv) {
  return {
    id: conv.id,
    name: displayName(conv),
    phone: conv.phone_number,
    lastMsg: conv.last_message,
    lastTime: conv.last_message_at,
    status: conv.status,
    flag: conv.flag,
    unread: conv.unread_count,
    linked_order_id: conv.linked_order_id,
    customer_category: categoryOf(conv),
    is_human: isHumanMode(conv.is_human),
    lead_source: conv.lead_source,
    affiliate_name: conv.affiliate_name,
  };
}

export default function ConversationsList({ onSelectChat, activeId, onOpenNav }) {
  const [conversations, setConversations] = useState([]);
  const [search, setSearch] = useState("");
  // The input updates on every keystroke; the query it drives is debounced so
  // typing a name doesn't fire one request per letter.
  const [query, setQuery] = useState("");
  const [activeFilter, setActiveFilter] = useState("all");
  const access = useAccess();
  const canSeeMd = access.isSuperAdmin && !access.isDemo;
  const [appSettingsOpen, setAppSettingsOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  // Distinct from `loading`: that one also covers the 60s background poll and
  // push-triggered refreshes, which must NOT flash the search spinner.
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState(null);
  const [newMessageOpen, setNewMessageOpen] = useState(false);
  const [notificationPermission, setNotificationPermission] = useState(() => {
    if (typeof window === "undefined" || !("Notification" in window))
      return "unsupported";
    return Notification.permission;
  });
  const [pushSubscribed, setPushSubscribed] = useState(() => {
    if (typeof window === "undefined") return false;
    return Boolean(window.__folPushSubscribed);
  });

  const refreshTimerRef = useRef(null);
  const loadSeqRef = useRef(0);

  useEffect(() => {
    setSearching(Boolean(search.trim()));
    const t = setTimeout(() => setQuery(search.trim()), 250);
    return () => clearTimeout(t);
  }, [search]);

  useEffect(() => {
    const handleSessionUpdate = (event) => {
      const detail = event.detail || {};
      const sessionId = detail.session_id || detail.id;
      if (!sessionId) return;
      setConversations((prev) =>
        prev.map((conv) =>
          Number(conv.id) === Number(sessionId)
            ? {
                ...conv,
                ...("is_human" in detail
                  ? { is_human: isHumanMode(detail.is_human) }
                  : {}),
                ...(detail.status ? { status: detail.status } : {}),
                ...("flag" in detail ? { flag: detail.flag } : {}),
                ...(detail.wa_contact_name
                  ? { wa_contact_name: detail.wa_contact_name }
                  : {}),
                ...(detail.phone_number
                  ? { phone_number: detail.phone_number }
                  : {}),
              }
            : conv,
        ),
      );
    };
    window.addEventListener("chat:session-updated", handleSessionUpdate);
    const handlePushUpdate = (event) => {
      setPushSubscribed(Boolean(event.detail?.subscribed));
      if ("Notification" in window) setNotificationPermission(Notification.permission);
    };
    window.addEventListener("chat:push-subscription-changed", handlePushUpdate);
    return () => {
      window.removeEventListener("chat:session-updated", handleSessionUpdate);
      window.removeEventListener("chat:push-subscription-changed", handlePushUpdate);
    };
  }, []);

  const requestNotifications = useCallback(async () => {
    const isIos = isIosDevice();
    const isStandalone = isStandaloneApp();

    if (!("Notification" in window) || !("PushManager" in window)) {
      setNotificationPermission("unsupported");
      if (isIos && !isStandalone) {
        window.alert(
          "On iPhone Safari, notifications work only after adding this site to Home Screen and opening it from that app icon.",
        );
      }
      return;
    }

    const result = await ensureChatPushSubscription({ prompt: true });
    setNotificationPermission(result.permission || Notification.permission);
    if (result.permission === "denied") {
      window.alert(
        "Notifications are blocked in the browser. Enable them from Safari/Chrome site settings for mtmdash.com.",
      );
      return;
    }
    if (!result.ok) {
      window.alert(pushFailureMessage(result.reason));
    }
  }, []);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    try {
      const data = await fetchConversations({ search: query, limit: 100 });
      // A slower earlier request must not overwrite a newer one's results.
      if (seq !== loadSeqRef.current) return;
      setConversations(data);
      setError(null);
    } catch {
      if (seq !== loadSeqRef.current) return;
      setError("Failed to load conversations.");
    } finally {
      if (seq === loadSeqRef.current) {
        setLoading(false);
        setSearching(false);
      }
    }
  }, [query]);

  const scheduleLoad = useCallback(() => {
    if (refreshTimerRef.current) window.clearTimeout(refreshTimerRef.current);
    refreshTimerRef.current = window.setTimeout(load, 150);
  }, [load]);

  useEffect(() => {
    load();
    const t = setInterval(load, 60000);
    return () => {
      clearInterval(t);
      if (refreshTimerRef.current) window.clearTimeout(refreshTimerRef.current);
    };
  }, [load]);

  useEffect(() => {
    window.addEventListener("chat:changed", scheduleLoad);
    window.addEventListener("chat:user-message", scheduleLoad);
    return () => {
      window.removeEventListener("chat:changed", scheduleLoad);
      window.removeEventListener("chat:user-message", scheduleLoad);
    };
  }, [scheduleLoad]);

  const visible = conversations
    .filter((c) => matchesFilter(c, activeFilter))
    .sort(byRecency);

  return (
    <Box
      sx={{
        display: "flex",
        flexDirection: "column",
        width: "100%",
        minWidth: 0,
        maxWidth: "100%",
        boxSizing: "border-box",
        height: "100%",
        overflow: "hidden",
      }}
    >
      {/* ── Header ── */}
      <Box sx={chatStyles.sidebarHeader}>
        {onOpenNav && (
          <Box
            component="button"
            type="button"
            onClick={onOpenNav}
            aria-label="Open navigation"
            sx={chatStyles.mobileMenuButton}
          >
            <Menu size={20} strokeWidth={2} />
          </Box>
        )}
        <Box component="span" sx={chatStyles.sidebarTitle}>
          Chats
        </Box>
        <Box sx={chatStyles.sidebarActions}>
          <Box
            component="button"
            type="button"
            onClick={() => {
              const url = new URL(window.location.href);
              url.searchParams.set("page", "chat");
              url.searchParams.delete("chat_session");
              window.open(`${url.pathname}?${url.searchParams.toString()}`, "_blank", "noopener");
            }}
            title="Open chat in a new tab (keep Orders open beside it)"
            aria-label="Open chat in a new tab"
            sx={chatStyles.iconCircleBtn}
          >
            <ExternalLink size={17} strokeWidth={2} />
          </Box>
          {notificationPermission !== "unsupported" &&
            !pushSubscribed && (
              <Box
                component="button"
                type="button"
                onClick={requestNotifications}
                title="Enable notifications"
                aria-label="Enable notifications"
                sx={chatStyles.iconCircleBtn}
              >
                <Bell size={17} strokeWidth={2} />
              </Box>
            )}
          <Box
            component="button"
            type="button"
            onClick={() => setNewMessageOpen(true)}
            title="New marketing message"
            aria-label="New marketing message"
            sx={chatStyles.iconCircleBtn}
          >
            <MessageCirclePlus size={17} strokeWidth={2} />
          </Box>
          {canSeeMd && (
            <Box
              component="button"
              type="button"
              onClick={() => setAppSettingsOpen(true)}
              aria-label="Customer app settings"
              title="Customer app: name, logo, install link"
              sx={chatStyles.iconCircleBtn}
            >
              <Smartphone size={17} strokeWidth={2} />
            </Box>
          )}
        </Box>
      </Box>
      <AppSettingsDialog open={appSettingsOpen} onClose={() => setAppSettingsOpen(false)} />

      {/* ── Search ── */}
      <Box sx={chatStyles.searchBox}>
        <Box sx={chatStyles.searchWrap}>
          <Box sx={chatStyles.searchIcon}>
            {searching ? (
              <CircularProgress size={14} thickness={5} sx={{ color: WA.textSub }} />
            ) : (
              <Search size={14} strokeWidth={2} />
            )}
          </Box>
          <Box
            component="input"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search or start new chat"
            sx={chatStyles.searchInput}
          />
        </Box>
      </Box>

      {/* ── Filter pills ── */}
      <Box sx={chatStyles.filterRow}>
        {CHAT_FILTERS.filter((f) => !f.mdOnly || canSeeMd).map((f) => {
          const isActive = activeFilter === f.id;
          const active = isActive
            ? chatStyles.pillActive[f.activeVariant] ||
              chatStyles.pillActive.all
            : {};
          return (
            <Box
              component="button"
              type="button"
              key={f.id}
              onClick={() => setActiveFilter(f.id)}
              sx={{ ...chatStyles.pill, ...active }}
            >
              {f.label}
            </Box>
          );
        })}
      </Box>

      {/* ── List ── */}
      <Box sx={chatStyles.convList}>
        {loading && (
          <Typography
            sx={{ p: 3, textAlign: "center", fontSize: 13, color: WA.textSub }}
          >
            Loading…
          </Typography>
        )}
        {error && (
          <Typography
            sx={{ p: 3, textAlign: "center", fontSize: 13, color: "#E53935" }}
          >
            {error}
          </Typography>
        )}
        {!loading && visible.length === 0 && (
          <Typography
            sx={{ p: 3, textAlign: "center", fontSize: 13, color: WA.textSub }}
          >
            {query ? `No results for "${query}"` : "No conversations found"}
          </Typography>
        )}

        {visible.map((conv) => {
          const isActive = activeId === conv.id;
          const name = displayName(conv);
          const { bg, text } = avatarColor(name);
          const initials = (name || "?")
            .split(" ")
            .map((w) => w[0])
            .slice(0, 2)
            .join("")
            .toUpperCase();
          const badges = getBadges(conv);
          const category = categoryOf(conv);
          const unread = Number(conv.unread_count || 0);
          const hasUnread = unread > 0;
          const isHuman = isHumanMode(conv.is_human);

          return (
            <Box
              key={conv.id}
              onClick={() => onSelectChat(toChat(conv))}
              sx={chatStyles.convItem(isActive)}
            >
              {/* Avatar */}
              <Box sx={chatStyles.avatar(bg, text, 46)}>{initials}</Box>

              {/* Content */}
              <Box sx={{ flex: 1, minWidth: 0 }}>
                {/* Row 1: name + time */}
                <Box sx={chatStyles.convMeta}>
                  <Typography
                    sx={{
                      ...chatStyles.convName,
                      fontWeight: hasUnread ? 600 : 500,
                    }}
                  >
                    {name}
                    {Boolean(Number(conv.on_app)) && (
                      <BadgeCheck
                        size={15}
                        strokeWidth={2.2}
                        color="#fff"
                        fill="#25D366"
                        aria-label="On the app"
                        style={{ marginLeft: 4, verticalAlign: "-2px", flexShrink: 0 }}
                      >
                        <title>On the app</title>
                      </BadgeCheck>
                    )}
                  </Typography>
                  <Typography
                    sx={{
                      ...chatStyles.convTime,
                      color: hasUnread ? WA.greenAccent : WA.textSub,
                      fontWeight: hasUnread ? 600 : 400,
                    }}
                  >
                    {formatTime(conv.last_message_at)}
                  </Typography>
                </Box>

                {/* Row 2: preview + unread badge */}
                <Box sx={{ display: "flex", alignItems: "center", gap: "8px" }}>
                  <Typography
                    sx={{
                      ...chatStyles.convPreview,
                      fontWeight: hasUnread ? 500 : 400,
                      color: hasUnread ? WA.textPrimary : WA.textSub,
                    }}
                  >
                    {conv.match_message || conv.last_message || "No messages yet"}
                  </Typography>
                  {hasUnread && (
                    <Box sx={chatStyles.unreadBadge}>
                      {unread > 99 ? "99+" : unread}
                    </Box>
                  )}
                </Box>

                {/* Badges row */}
                {(badges.length > 0 || isHuman || category) && (
                  <Box sx={chatStyles.convBadges}>
                    {category && (
                      <span style={chatStyles.badge(category === 1 ? "urgent" : category === 2 ? "order" : "default")}>
                        {category === 1 ? "🏭 " : category === 2 ? "🏪 " : "👤 "}
                        {CATEGORY_LABELS[category]}
                      </span>
                    )}
                    {badges.map((b) => (
                      <span key={b} style={chatStyles.badge(b)}>
                        {b === "order" && conv.linked_order_id
                          ? `#${conv.linked_order_id}`
                          : b === "affiliate"
                          ? `Lead by Affiliate${conv.affiliate_name ? ` (${conv.affiliate_name})` : ""}`
                          : b === "indiamart"
                          ? "IndiaMART lead"
                          : b === "admin"
                          ? "Admin Lead"
                          : b === "cart"
                          ? "🛒 Abandoned Cart"
                          : b === "app_staff"
                          ? "📱 App · Staff"
                          : b === "app_md"
                          ? "📱 App · MD"
                          : b}
                      </span>
                    ))}
                    {isHuman && conv.channel !== "app_md" && (
                      <span style={chatStyles.badge("flagged")}>👨 human</span>
                    )}
                  </Box>
                )}
              </Box>
            </Box>
          );
        })}
      </Box>

      {newMessageOpen && (
        <NewMarketingMessageDialog
          onClose={() => setNewMessageOpen(false)}
          onSent={(result) => {
            // The send already wrote a message, so the websocket will bring the
            // row in on its own; refreshing here just avoids the wait.
            load();
            if (result?.session_id) {
              window.dispatchEvent(
                new CustomEvent("chat:open-session-by-id", {
                  detail: { session_id: result.session_id },
                }),
              );
            }
          }}
        />
      )}
    </Box>
  );
}
