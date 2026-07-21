// src/chat/ChatPeekHost.jsx
// Mounted once in App. Listens for `chat:peek` and renders the drawer.
//
// ChatPeek is imported with React.lazy so its code (and the messages it fetches)
// is only downloaded the first time someone clicks a phone number — order tables
// that merely *link* to a chat cost nothing at load time.

import { Suspense, lazy, useCallback, useEffect, useState } from "react";

import { CHAT_PEEK_EVENT } from "./chatPeekBus";

const ChatPeek = lazy(() => import("./ChatPeek"));

export default function ChatPeekHost() {
  const [target, setTarget] = useState(null);

  useEffect(() => {
    const onPeek = (event) => {
      const d = event.detail || {};
      if (!d.sessionId && !d.phone) return;
      setTarget({ sessionId: d.sessionId || null, phone: d.phone || "", name: d.name || "" });
    };
    window.addEventListener(CHAT_PEEK_EVENT, onPeek);
    return () => window.removeEventListener(CHAT_PEEK_EVENT, onPeek);
  }, []);

  const close = useCallback(() => setTarget(null), []);

  if (!target) return null;
  return (
    <Suspense fallback={null}>
      <ChatPeek
        // Remount on a different target so the drawer refetches cleanly.
        key={target.sessionId || target.phone}
        target={target}
        onClose={close}
      />
    </Suspense>
  );
}
