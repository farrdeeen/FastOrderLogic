// src/chat/chatPeekBus.js
// Tiny event bus for the chat peek drawer.
//
// Callers (orders tables, dashboard summary) import only these two functions —
// a few bytes — while the drawer itself stays code-split and is not downloaded
// until someone actually clicks a phone number. Follows the same window-event
// pattern already used for `app:navigate` / `order:changed`.

export const CHAT_PEEK_EVENT = "chat:peek";

/** Open the peek drawer. Pass a sessionId when known, else a phone to resolve. */
export function openChatPeek({ sessionId = null, phone = "", name = "" } = {}) {
  if (!sessionId && !phone) return;
  window.dispatchEvent(
    new CustomEvent(CHAT_PEEK_EVENT, { detail: { sessionId, phone, name } }),
  );
}

/** Navigate to the full chat page for a session (used by the drawer's expand). */
export function openChatSession(sessionId) {
  if (!sessionId) return;
  window.__folPendingChatSessionId = sessionId;
  window.dispatchEvent(new CustomEvent("app:navigate", { detail: { page: "chat" } }));
  window.dispatchEvent(
    new CustomEvent("chat:open-session-by-id", { detail: { session_id: sessionId } }),
  );
}
