// src/chat/ChatPeek.jsx
// Phone-sized chat drawer for reading a conversation without leaving the page.
//
// Deliberately NOT a reuse of ChatWindow.jsx (~2.8k lines): that component pulls
// in media upload, product search, payment requests, saved replies and the info
// panel. This is a read-first viewer with a plain-text composer, and it is
// lazy-loaded by ChatPeekHost so none of it lands in the initial bundle.
//
// Desktop: a 384px phone-shaped panel pinned to the right.
// Mobile:  a full-screen sheet.

import { useCallback, useEffect, useRef, useState } from "react";

import { fetchMessages, fetchSessionByPhone, sendChatMessage } from "./chatApi";
import { openChatSession } from "./chatPeekBus";

const PANEL_W = 384; // iPhone-ish, wide enough for bubbles to read naturally
const MSG_LIMIT = 60; // enough to scroll back through a conversation, still one fast query

function parseMeta(meta) {
  if (!meta) return {};
  if (typeof meta === "object") return meta;
  try {
    return JSON.parse(meta);
  } catch {
    return {};
  }
}

function imageFromMeta(meta) {
  const url =
    meta.media_url || meta.public_url || meta.url || meta.image_url || meta.file_url || "";
  if (!url) return "";
  const mime = meta.mime_type || meta.content_type || "";
  const type = meta.media_type || meta.type || "";
  const name = meta.file_name || meta.filename || "";
  const isImage =
    type === "image" ||
    type === "photo" ||
    mime.startsWith("image/") ||
    /\.(png|jpe?g|webp|gif|avif)$/i.test(name || url);
  return isImage ? url : "";
}

function fileFromMeta(meta) {
  const url = meta.media_url || meta.public_url || meta.url || meta.file_url || "";
  if (!url) return null;
  return { url, name: meta.file_name || meta.filename || "Attachment" };
}

function timeOf(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function dayOf(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
}

function Bubble({ msg }) {
  const meta = parseMeta(msg.meta);
  const mine = msg.sender !== "user"; // "ai" / "agent" / anything outbound
  const img = imageFromMeta(meta);
  const file = !img ? fileFromMeta(meta) : null;

  if (msg.sender === "system") {
    return (
      <div style={{ textAlign: "center", margin: "6px 0" }}>
        <span
          style={{
            fontSize: 10.5,
            color: "var(--dt-text5, #667085)",
            background: "var(--dt-surface2, rgba(0,0,0,0.04))",
            padding: "3px 10px",
            borderRadius: 99,
          }}
        >
          {msg.message}
        </span>
      </div>
    );
  }

  return (
    <div style={{ display: "flex", justifyContent: mine ? "flex-end" : "flex-start" }}>
      <div
        style={{
          maxWidth: "82%",
          background: mine ? "#dcf8c6" : "#ffffff",
          color: "#111827",
          border: "1px solid rgba(16,24,40,0.08)",
          borderRadius: 12,
          borderTopRightRadius: mine ? 3 : 12,
          borderTopLeftRadius: mine ? 12 : 3,
          padding: "7px 10px",
          fontSize: 13,
          lineHeight: 1.45,
          wordBreak: "break-word",
          boxShadow: "0 1px 1px rgba(16,24,40,0.05)",
        }}
      >
        {img && (
          <a href={img} target="_blank" rel="noreferrer">
            <img
              src={img}
              alt=""
              loading="lazy"
              style={{ maxWidth: "100%", borderRadius: 8, display: "block", marginBottom: 5 }}
            />
          </a>
        )}
        {file && (
          <a
            href={file.url}
            target="_blank"
            rel="noreferrer"
            style={{ color: "#0369a1", fontWeight: 600, textDecoration: "underline" }}
          >
            📎 {file.name}
          </a>
        )}
        {msg.message && <div>{msg.message}</div>}
        <div style={{ fontSize: 9.5, color: "#6b7280", textAlign: "right", marginTop: 3 }}>
          {timeOf(msg.timestamp)}
        </div>
      </div>
    </div>
  );
}

export default function ChatPeek({ target, onClose }) {
  const { sessionId: initialSessionId, phone, name } = target || {};

  const [sessionId, setSessionId] = useState(initialSessionId || null);
  const [messages, setMessages] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [contact, setContact] = useState({ phone: phone || "", name: name || "" });

  const scrollRef = useRef(null);
  const isMobile = typeof window !== "undefined" && window.innerWidth <= 720;

  // Resolve phone → session, then load messages. Both only happen on open, so
  // the tables that link here pay nothing until a number is actually clicked.
  useEffect(() => {
    let live = true;
    setLoading(true);
    setError("");

    (async () => {
      try {
        let sid = initialSessionId;
        if (!sid && phone) {
          const s = await fetchSessionByPhone(phone);
          if (!live) return;
          if (!s) {
            setError("No WhatsApp chat found for this number.");
            setLoading(false);
            return;
          }
          sid = s.session_id;
          setContact({ phone: s.phone_number || phone, name: s.name || name || "" });
        }
        if (!sid) {
          setError("No chat to show.");
          setLoading(false);
          return;
        }
        if (!live) return;
        setSessionId(sid);
        const msgs = await fetchMessages(sid, { limit: MSG_LIMIT });
        if (!live) return;
        setMessages(msgs || []);
      } catch {
        if (live) setError("Could not load this chat.");
      } finally {
        if (live) setLoading(false);
      }
    })();

    return () => {
      live = false;
    };
  }, [initialSessionId, phone, name]);

  // Stick to the newest message.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const send = useCallback(async () => {
    const text = draft.trim();
    if (!text || !sessionId || sending) return;
    setSending(true);
    try {
      await sendChatMessage(sessionId, text);
      setDraft("");
      const msgs = await fetchMessages(sessionId, { limit: MSG_LIMIT });
      setMessages(msgs || []);
      window.dispatchEvent(new CustomEvent("chat:changed"));
    } catch {
      setError("Message could not be sent.");
    } finally {
      setSending(false);
    }
  }, [draft, sessionId, sending]);

  const panel = {
    position: "fixed",
    zIndex: 2000,
    background: "var(--dt-surface, #fff)",
    display: "flex",
    flexDirection: "column",
    boxShadow: "0 20px 60px rgba(16,24,40,0.28)",
    ...(isMobile
      ? { inset: 0 }
      : {
          top: 16,
          right: 16,
          bottom: 16,
          width: PANEL_W,
          maxWidth: "calc(100vw - 32px)",
          borderRadius: 18,
          overflow: "hidden",
          border: "1px solid var(--dt-border2, rgba(16,24,40,0.1))",
        }),
  };

  let lastDay = "";

  return (
    <>
      <div
        onClick={onClose}
        style={{
          position: "fixed",
          inset: 0,
          zIndex: 1999,
          background: "rgba(16,24,40,0.32)",
        }}
      />
      <div style={panel} role="dialog" aria-label="Chat preview">
        {/* Header */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            padding: "10px 12px",
            background: "#075e54",
            color: "#fff",
            flexShrink: 0,
          }}
        >
          <div style={{ minWidth: 0, flex: 1 }}>
            <div
              style={{
                fontSize: 13.5,
                fontWeight: 800,
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
              }}
            >
              {contact.name || contact.phone || "Chat"}
            </div>
            {contact.name && contact.phone && (
              <div style={{ fontSize: 11, opacity: 0.85, fontFamily: "ui-monospace,monospace" }}>
                {contact.phone}
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={() => {
              if (sessionId) openChatSession(sessionId);
              onClose();
            }}
            disabled={!sessionId}
            title="Open the full chat page"
            style={{
              background: "rgba(255,255,255,0.16)",
              border: "none",
              color: "#fff",
              cursor: sessionId ? "pointer" : "default",
              fontSize: 11.5,
              fontWeight: 700,
              padding: "5px 10px",
              borderRadius: 7,
              opacity: sessionId ? 1 : 0.5,
            }}
          >
            Expand ↗
          </button>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close chat preview"
            style={{
              background: "transparent",
              border: "none",
              color: "#fff",
              cursor: "pointer",
              fontSize: 20,
              lineHeight: 1,
              padding: "0 2px",
            }}
          >
            ×
          </button>
        </div>

        {/* Messages */}
        <div
          ref={scrollRef}
          style={{
            flex: 1,
            overflowY: "auto",
            overscrollBehavior: "contain",
            WebkitOverflowScrolling: "touch",
            padding: "10px 10px 14px",
            background: "#efeae2",
            display: "flex",
            flexDirection: "column",
            gap: 5,
          }}
        >
          {loading && (
            <div style={{ textAlign: "center", color: "#667085", fontSize: 12.5, padding: 20 }}>
              Loading chat…
            </div>
          )}
          {!loading && error && (
            <div style={{ textAlign: "center", color: "#b42318", fontSize: 12.5, padding: 20 }}>
              {error}
            </div>
          )}
          {!loading && !error && !messages.length && (
            <div style={{ textAlign: "center", color: "#667085", fontSize: 12.5, padding: 20 }}>
              No messages in this conversation yet.
            </div>
          )}
          {!loading &&
            messages.map((m) => {
              const day = dayOf(m.timestamp);
              const showDay = day && day !== lastDay;
              lastDay = day || lastDay;
              return (
                <div key={m.id} style={{ display: "flex", flexDirection: "column", gap: 5 }}>
                  {showDay && (
                    <div style={{ textAlign: "center", margin: "4px 0" }}>
                      <span
                        style={{
                          fontSize: 10,
                          fontWeight: 700,
                          color: "#54656f",
                          background: "#ffffffcc",
                          padding: "3px 10px",
                          borderRadius: 99,
                        }}
                      >
                        {day}
                      </span>
                    </div>
                  )}
                  <Bubble msg={m} />
                </div>
              );
            })}
        </div>

        {/* Composer — plain text only; media/products/payments live on the full page */}
        <div
          style={{
            display: "flex",
            gap: 7,
            padding: 9,
            borderTop: "1px solid var(--dt-border2, rgba(16,24,40,0.1))",
            background: "var(--dt-surface, #fff)",
            flexShrink: 0,
          }}
        >
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send();
              }
            }}
            placeholder={sessionId ? "Type a reply…" : "Chat unavailable"}
            disabled={!sessionId || sending}
            style={{
              flex: 1,
              minWidth: 0,
              border: "1px solid var(--dt-border2, rgba(16,24,40,0.16))",
              borderRadius: 20,
              padding: "8px 13px",
              fontSize: 13,
              fontFamily: "inherit",
              background: "var(--dt-surface2, #f9fafb)",
              color: "var(--dt-text, #101828)",
              outline: "none",
            }}
          />
          <button
            type="button"
            onClick={send}
            disabled={!sessionId || sending || !draft.trim()}
            style={{
              border: "none",
              borderRadius: "50%",
              width: 36,
              height: 36,
              flexShrink: 0,
              background: draft.trim() && !sending ? "#075e54" : "#cbd5e1",
              color: "#fff",
              cursor: draft.trim() && !sending ? "pointer" : "default",
              fontSize: 15,
            }}
            aria-label="Send reply"
          >
            {sending ? "…" : "➤"}
          </button>
        </div>
      </div>
    </>
  );
}
