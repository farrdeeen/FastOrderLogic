import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, getToken, sendMessage, setToken } from "./api";
import { Icon, Ticks } from "./icons";

// ── small utils ──────────────────────────────────────────────────────────────

const parseTs = (ts) => (ts ? new Date(String(ts).replace(" ", "T")) : new Date());
const hhmm = (ts) => parseTs(ts).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const dayKey = (ts) => parseTs(ts).toDateString();
function dayLabel(ts) {
  const d = parseTs(ts);
  const today = new Date();
  const y = new Date();
  y.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  return d.toLocaleDateString([], { day: "numeric", month: "long", year: "numeric" });
}
function listTime(ts) {
  if (!ts) return "";
  const d = parseTs(ts);
  const lbl = dayLabel(ts);
  if (lbl === "Today") return hhmm(ts);
  if (lbl === "Yesterday") return lbl;
  return d.toLocaleDateString([], { day: "2-digit", month: "2-digit", year: "2-digit" });
}
const uid = () => (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`);
const fmtDur = (s) => `${Math.floor((s || 0) / 60)}:${String(Math.floor((s || 0) % 60)).padStart(2, "0")}`;
const fmtSize = (b) => (!b ? "" : b > 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} kB`);
const isStandalone = () =>
  window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
const isIOS = () =>
  !/android/i.test(navigator.userAgent) &&
  (/iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)); // iPadOS reports MacIntel

function Linkified({ text }) {
  const parts = String(text || "").split(/(https?:\/\/[^\s]+)/g);
  return parts.map((p, i) =>
    /^https?:\/\//.test(p) ? (
      <a key={i} href={p} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>
        {p}
      </a>
    ) : (
      <span key={i}>{p}</span>
    ),
  );
}

const EMOJI = {
  "Smileys": "😀😃😄😁😆😅😂🤣😊😇🙂🙃😉😌😍🥰😘😗😙😚😋😛😝😜🤪🤨🧐🤓😎🥸🤩🥳😏😒😞😔😟😕🙁☹️😣😖😫😩🥺😢😭😤😠😡🤬🤯😳🥵🥶😱😨😰😥😓🤗🤔🤭🤫🤥😶😐😑😬🙄😯😦😧😮😲🥱😴🤤😪😵🤐🥴🤢🤮🤧😷🤒🤕",
  "Gestures": "👋🤚🖐✋🖖👌🤌🤏✌️🤞🤟🤘🤙👈👉👆🖕👇☝️👍👎✊👊🤛🤜👏🙌👐🤲🤝🙏✍️💪🦾",
  "Hearts": "❤️🧡💛💚💙💜🖤🤍🤎💔❣️💕💞💓💗💖💘💝💟",
  "Things": "📱💻⌨️🖥🖨🖱💽💾💿📷📸📹🎥📞☎️📟📠📺📻🎙⏰⌛📡🔋🔌💡🔦🕯🧯💸💵💴💶💷💰💳🧾✉️📦🏷📝📌📍✂️🔒🔑🛒🎁🎉🎊✅❌⭐🔥💯",
};
const QUICK_REACTIONS = ["👍", "❤️", "😂", "😮", "😢", "🙏"];

// ── App ──────────────────────────────────────────────────────────────────────

export default function App() {
  const [brand, setBrand] = useState({ name: "Chat", logo_url: "", md_label: "MD", staff_label: "Staff" });
  const [authed, setAuthed] = useState(Boolean(getToken()));
  const [me, setMe] = useState(null);
  const [view, setView] = useState(() => {
    const t = new URLSearchParams(location.search).get("t");
    return t === "md" || t === "staff" ? { name: "chat", kind: t } : { name: "list" };
  });
  const [threads, setThreads] = useState([]);
  const [tick, setTick] = useState(0);
  const [installEvt, setInstallEvt] = useState(null);
  const [showInstall, setShowInstall] = useState(() => !isStandalone());

  useEffect(() => {
    api("/brand")
      .then((b) => {
        setBrand(b);
        document.title = b.name;
        if (b.icon_192) document.getElementById("apple-icon")?.setAttribute("href", b.icon_192);
      })
      .catch(() => {});
    const onBip = (e) => {
      e.preventDefault();
      setInstallEvt(e);
    };
    const onLogout = () => setAuthed(false);
    window.addEventListener("beforeinstallprompt", onBip);
    window.addEventListener("capp:logout", onLogout);
    window.addEventListener("appinstalled", () => setShowInstall(false));
    return () => {
      window.removeEventListener("beforeinstallprompt", onBip);
      window.removeEventListener("capp:logout", onLogout);
    };
  }, []);

  // Android back button / browser back = WhatsApp back: chat -> list.
  const go = useCallback((next) => {
    if (next.name !== "list") history.pushState({ v: next }, "");
    setView(next);
  }, []);
  useEffect(() => {
    const onPop = (e) => setView(e.state?.v || { name: "list" });
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const back = useCallback(() => {
    if (history.state?.v) history.back();
    else setView({ name: "list" });
  }, []);

  useEffect(() => {
    if (!authed) return;
    api("/me").then(setMe).catch(() => {});
  }, [authed]);

  const loadThreads = useCallback(() => api("/threads").then(setThreads).catch(() => {}), []);
  useEffect(() => {
    if (authed) loadThreads();
  }, [authed, tick, loadThreads]);

  // Live updates: an HTTP long-poll that returns the moment anything visible
  // changes. Works across server workers and through any proxy.
  useEffect(() => {
    if (!authed) return undefined;
    let stop = false;
    let fp = "";
    const ctl = new AbortController();
    (async () => {
      while (!stop) {
        try {
          const r = await api(`/sync?fp=${encodeURIComponent(fp)}`, { signal: ctl.signal });
          if (r.fp !== fp) {
            if (fp) setTick((t) => t + 1);
            fp = r.fp;
          }
        } catch (e) {
          if (stop || e.name === "AbortError") return;
          await new Promise((res) => setTimeout(res, 3000));
        }
      }
    })();
    const onVis = () => document.visibilityState === "visible" && setTick((t) => t + 1);
    const onSw = (e) => {
      if (e.data?.type === "push") setTick((t) => t + 1);
      if (e.data?.type === "open") {
        const k = new URL(e.data.url, location.origin).searchParams.get("t");
        if (k) go({ name: "chat", kind: k });
      }
    };
    document.addEventListener("visibilitychange", onVis);
    navigator.serviceWorker?.addEventListener("message", onSw);
    return () => {
      stop = true;
      ctl.abort();
      document.removeEventListener("visibilitychange", onVis);
      navigator.serviceWorker?.removeEventListener("message", onSw);
    };
  }, [authed, go]);

  const labels = { md: brand.md_label || "MD", staff: brand.staff_label || "Staff" };

  return (
    <div className="app">
      {!authed ? (
        <Login brand={brand} onDone={() => setAuthed(true)} />
      ) : view.name === "chat" ? (
        <ChatView
          key={view.kind}
          kind={view.kind}
          title={labels[view.kind]}
          brand={brand}
          thread={threads.find((t) => t.kind === view.kind)}
          tick={tick}
          onBack={back}
          onChanged={() => setTick((t) => t + 1)}
        />
      ) : view.name === "profile" ? (
        <Profile me={me} onBack={back} onSaved={setMe} onLogout={() => setAuthed(false)} />
      ) : (
        <ChatList
          brand={brand}
          labels={labels}
          threads={threads}
          onOpen={(kind) => go({ name: "chat", kind })}
          onProfile={() => go({ name: "profile" })}
          onLogout={async () => {
            await api("/logout", { method: "POST" }).catch(() => {});
            setToken("");
            setAuthed(false);
          }}
        />
      )}
      {showInstall && !isStandalone() && (
        <InstallSheet brand={brand} evt={installEvt} onClose={() => setShowInstall(false)} />
      )}
    </div>
  );
}

// ── Install popup ────────────────────────────────────────────────────────────

function InstallSheet({ brand, evt, onClose }) {
  const ios = isIOS();
  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-grip" />
        <div className="install-head">
          <img src={brand.icon_192 || brand.logo_url || "/c/icon-192.png"} alt="" className="install-icon" />
          <div>
            <div className="install-title">Install {brand.name}</div>
            <div className="install-sub">Chat with us like WhatsApp: instant replies, notifications, works offline.</div>
          </div>
        </div>
        {evt ? (
          <button
            className="btn-primary"
            onClick={async () => {
              evt.prompt();
              await evt.userChoice.catch(() => {});
              onClose();
            }}
          >
            Install app
          </button>
        ) : ios ? (
          <ol className="ios-steps">
            <li>
              Tap <b>Share</b> <Icon name="share" size={18} color="#007aff" style={{ verticalAlign: "middle" }} /> in Safari's bar
            </li>
            <li>
              Choose <b>Add to Home Screen</b> <Icon name="plusBox" size={18} style={{ verticalAlign: "middle" }} />
            </li>
            <li>
              Tap <b>Add</b>, then open {brand.name} from your home screen
            </li>
          </ol>
        ) : (
          <ol className="ios-steps">
            <li>
              Open the browser menu <b>⋮</b>
            </li>
            <li>
              Tap <b>Install app</b> or <b>Add to Home screen</b>
            </li>
          </ol>
        )}
        <button className="btn-text" onClick={onClose}>
          Not now
        </button>
      </div>
    </div>
  );
}

// ── Login (WhatsApp OTP) ─────────────────────────────────────────────────────

function Login({ brand, onDone }) {
  const [step, setStep] = useState("phone");
  const [mobile, setMobile] = useState("");
  const [code, setCode] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [wait, setWait] = useState(0);
  const codeRef = useRef(null);

  useEffect(() => {
    if (wait <= 0) return undefined;
    const t = setTimeout(() => setWait((w) => w - 1), 1000);
    return () => clearTimeout(t);
  }, [wait]);

  const sendCode = async () => {
    setErr("");
    setBusy(true);
    try {
      const r = await api("/otp/send", { method: "POST", json: { mobile } });
      setStep("code");
      setWait(30);
      if (r.dev_code) setCode(r.dev_code); // local testing only
      setTimeout(() => codeRef.current?.focus(), 50);
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const verify = async (value = code) => {
    if (value.length !== 6) return;
    setErr("");
    setBusy(true);
    try {
      const r = await api("/otp/verify", { method: "POST", json: { mobile, code: value } });
      setToken(r.token);
      onDone();
    } catch (e) {
      setErr(e.message);
      setCode("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <div className="login-brand">
        {brand.logo_url ? <img src={brand.logo_url} alt="" className="login-logo" /> : <div className="login-logo login-logo-blank"><Icon name="send" size={34} color="#fff" /></div>}
        <h1>{step === "phone" ? `Welcome to ${brand.name}` : "Verify your number"}</h1>
      </div>
      {step === "phone" ? (
        <>
          <p className="login-sub">Enter your mobile number. We'll send a code on WhatsApp.</p>
          <div className="phone-row">
            <span className="cc">🇮🇳 +91</span>
            <input
              className="phone-input"
              inputMode="numeric"
              autoComplete="tel-national"
              placeholder="Mobile number"
              value={mobile}
              maxLength={14}
              onChange={(e) => setMobile(e.target.value.replace(/[^\d ]/g, ""))}
              onKeyDown={(e) => e.key === "Enter" && sendCode()}
              autoFocus
            />
          </div>
          {err && <div className="err">{err}</div>}
          <button className="btn-primary" disabled={busy || mobile.replace(/\D/g, "").length < 10} onClick={sendCode}>
            {busy ? "Sending…" : "Next"}
          </button>
        </>
      ) : (
        <>
          <p className="login-sub">
            Enter the 6-digit code sent on WhatsApp to <b>+91 {mobile}</b>.{" "}
            <button className="link" onClick={() => setStep("phone")}>Wrong number?</button>
          </p>
          <input
            ref={codeRef}
            className="otp-input"
            inputMode="numeric"
            autoComplete="one-time-code"
            placeholder="– – –  – – –"
            maxLength={6}
            value={code}
            onChange={(e) => {
              const v = e.target.value.replace(/\D/g, "").slice(0, 6);
              setCode(v);
              if (v.length === 6) verify(v);
            }}
          />
          {err && <div className="err">{err}</div>}
          <button className="btn-primary" disabled={busy || code.length !== 6} onClick={() => verify()}>
            {busy ? "Verifying…" : "Verify"}
          </button>
          <button className="btn-text" disabled={wait > 0 || busy} onClick={sendCode}>
            {wait > 0 ? `Resend code in 0:${String(wait).padStart(2, "0")}` : "Resend code"}
          </button>
        </>
      )}
    </div>
  );
}

// ── Chat list ────────────────────────────────────────────────────────────────

function Avatar({ brand, kind, size = 49 }) {
  const photo = brand[`${kind}_photo`] || (kind === "md" ? brand.logo_url : "");
  if (photo) return <img src={photo} alt="" className="avatar" style={{ width: size, height: size }} />;
  return (
    <div className={`avatar avatar-${kind}`} style={{ width: size, height: size, fontSize: size * 0.38 }}>
      {kind === "md" ? "MD" : <Icon name="contact" size={size * 0.6} color="#fff" />}
    </div>
  );
}

function ChatList({ brand, labels, threads, onOpen, onProfile, onLogout }) {
  const [menu, setMenu] = useState(false);
  const [push, setPush] = useState(() => ("Notification" in window ? Notification.permission : "unsupported"));
  return (
    <div className="screen">
      <header className="bar bar-list">
        <div className="bar-title">{brand.name}</div>
        <button className="icon-btn" onClick={() => setMenu((m) => !m)} aria-label="Menu">
          <Icon name="more" />
        </button>
        {menu && (
          <div className="menu" onMouseLeave={() => setMenu(false)}>
            <button onClick={() => { setMenu(false); onProfile(); }}>Profile & devices</button>
            <button onClick={() => { setMenu(false); onLogout(); }}>Log out</button>
          </div>
        )}
      </header>
      {push === "default" && (
        <button className="push-banner" onClick={async () => setPush(await enablePush())}>
          <Icon name="bell" color="#008069" />
          <span>
            <b>Turn on notifications</b>
            <br />
            Get a notification when we reply.
          </span>
        </button>
      )}
      <div className="list">
        {["md", "staff"].map((kind) => {
          const t = threads.find((x) => x.kind === kind) || {};
          return (
            <button key={kind} className="row" onClick={() => onOpen(kind)}>
              <Avatar brand={brand} kind={kind} />
              <div className="row-main">
                <div className="row-top">
                  <span className="row-name">{labels[kind]}</span>
                  <span className={`row-time ${t.unread ? "row-time-unread" : ""}`}>{listTime(t.last_message_at)}</span>
                </div>
                <div className="row-bottom">
                  <span className={`row-last ${t.typing ? "typing" : ""}`}>
                    {t.typing ? "typing…" : t.last_message || (kind === "md" ? "Message the MD directly" : "Talk to our team")}
                  </span>
                  {t.unread > 0 && <span className="badge">{t.unread}</span>}
                </div>
              </div>
            </button>
          );
        })}
        <div className="e2e-note">🔒 Your chats are private to you and {brand.name}.</div>
      </div>
    </div>
  );
}

async function enablePush() {
  try {
    const perm = await Notification.requestPermission();
    if (perm !== "granted") return perm;
    const key = await api("/push/key");
    if (!key.public_key) return perm;
    const reg = await navigator.serviceWorker.ready;
    const raw = atob(key.public_key.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(key.public_key.length / 4) * 4, "="));
    const sub =
      (await reg.pushManager.getSubscription()) ||
      (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: Uint8Array.from(raw, (c) => c.charCodeAt(0)) }));
    await api("/push/subscribe", { method: "POST", json: sub.toJSON() });
    return perm;
  } catch {
    return "default";
  }
}

// ── Profile & devices ────────────────────────────────────────────────────────

function Profile({ me, onBack, onSaved, onLogout }) {
  const [name, setName] = useState(me?.name || "");
  const [devices, setDevices] = useState([]);
  const load = () => api("/devices").then(setDevices).catch(() => {});
  useEffect(() => {
    load();
  }, []);
  useEffect(() => setName(me?.name || ""), [me]);
  return (
    <div className="screen">
      <header className="bar">
        <button className="icon-btn" onClick={onBack} aria-label="Back"><Icon name="back" /></button>
        <div className="bar-title">Profile</div>
      </header>
      <div className="page">
        <label className="field-label">Your name</label>
        <div className="field-row">
          <input className="field" value={name} maxLength={60} onChange={(e) => setName(e.target.value)} placeholder="Type your name" />
          <button className="btn-small" onClick={() => api("/me", { method: "PATCH", json: { name } }).then(onSaved)}>Save</button>
        </div>
        <label className="field-label">Phone</label>
        <div className="field static">+91 {me?.mobile}</div>
        <label className="field-label">Linked devices</label>
        {devices.map((d) => (
          <div key={d.id} className="device">
            <Icon name="devices" color="#667781" />
            <div className="device-main">
              <div>{(d.label || "Device").slice(0, 60)}{d.current ? " · This device" : ""}</div>
              <small>Last active {d.last_seen_at ? `${dayLabel(d.last_seen_at)} ${hhmm(d.last_seen_at)}` : "—"}</small>
            </div>
            {d.current ? (
              <button className="btn-small danger" onClick={async () => { await api("/logout", { method: "POST" }).catch(() => {}); setToken(""); onLogout(); }}>Log out</button>
            ) : (
              <button className="btn-small danger" onClick={() => api(`/devices/${d.id}`, { method: "DELETE" }).then(load)}>Log out</button>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

// ── Chat view ────────────────────────────────────────────────────────────────

const PENDING_KEY = (kind) => `capp_pending_${kind}`;
const loadPending = (kind) => {
  try {
    return JSON.parse(localStorage.getItem(PENDING_KEY(kind)) || "[]");
  } catch {
    return [];
  }
};
const savePending = (kind, list) => localStorage.setItem(PENDING_KEY(kind), JSON.stringify(list.filter((p) => !p.file)));

function ChatView({ kind, title, brand, thread, tick, onBack, onChanged }) {
  const [msgs, setMsgs] = useState([]);
  const [pending, setPending] = useState(() => loadPending(kind));
  const [hasMore, setHasMore] = useState(true);
  const [selected, setSelected] = useState(null);
  const [replyTo, setReplyTo] = useState(null);
  const [editing, setEditing] = useState(null);
  const [viewer, setViewer] = useState(null);
  const [preview, setPreview] = useState(null);
  const [search, setSearch] = useState(null);
  const [toast, setToast] = useState("");
  const scrollRef = useRef(null);
  const atBottom = useRef(true);
  const pendingRef = useRef(pending);
  pendingRef.current = pending;

  const load = useCallback(async () => {
    try {
      const rows = await api(`/threads/${kind}/messages?limit=80`);
      setMsgs((prev) => {
        // Keep older pages already loaded above the newest 80.
        const firstNew = rows[0]?.id;
        const older = firstNew ? prev.filter((m) => m.id < firstNew) : [];
        return [...older, ...rows];
      });
      if (rows.length < 80) setHasMore(false);
    } catch {
      /* offline: keep what we have */
    }
  }, [kind]);

  useEffect(() => {
    load();
  }, [load, tick]);

  const loadOlder = async () => {
    if (!hasMore || !msgs.length) return;
    const el = scrollRef.current;
    const h = el.scrollHeight;
    const rows = await api(`/threads/${kind}/messages?limit=60&before_id=${msgs[0].id}`).catch(() => []);
    if (rows.length < 60) setHasMore(false);
    setMsgs((prev) => [...rows, ...prev]);
    requestAnimationFrame(() => {
      el.scrollTop = el.scrollHeight - h;
    });
  };

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (el && atBottom.current) el.scrollTop = el.scrollHeight;
  }, [msgs, pending]);

  // ── sending, with an offline queue (same client_id = sent once) ──
  const flush = useCallback(async () => {
    for (const p of pendingRef.current) {
      if (p.sending) continue;
      p.sending = true;
      try {
        const saved = await sendMessage(kind, {
          text: p.text,
          client_id: p.client_id,
          reply_to: p.reply_to,
          voice: p.voice ? "true" : "",
          duration: p.duration,
          lat: p.lat,
          lng: p.lng,
          place: p.place,
          contact_name: p.contact_name,
          contact_phone: p.contact_phone,
          file: p.file,
        });
        setMsgs((prev) => (prev.some((m) => m.id === saved.id) ? prev : [...prev, saved]));
        setPending((prev) => {
          const next = prev.filter((x) => x.client_id !== p.client_id);
          savePending(kind, next);
          return next;
        });
        onChanged();
      } catch (e) {
        p.sending = false;
        if (e.status && e.status < 500 && e.status !== 429) {
          setPending((prev) => {
            const next = prev.filter((x) => x.client_id !== p.client_id);
            savePending(kind, next);
            return next;
          });
          setToast(e.message);
        }
        return; // keep order; retry later
      }
    }
  }, [kind, onChanged]);

  useEffect(() => {
    flush();
    const onOnline = () => flush();
    window.addEventListener("online", onOnline);
    const t = setInterval(flush, 8000);
    return () => {
      window.removeEventListener("online", onOnline);
      clearInterval(t);
    };
  }, [flush]);

  const queue = (fields) => {
    const p = { client_id: uid(), ts: new Date().toISOString(), reply_to: replyTo?.id, ...fields };
    atBottom.current = true;
    setPending((prev) => {
      const next = [...prev, p];
      savePending(kind, next);
      return next;
    });
    setReplyTo(null);
    setTimeout(flush, 0);
  };

  const typingAt = useRef(0);
  const onTyping = () => {
    if (Date.now() - typingAt.current > 4000) {
      typingAt.current = Date.now();
      api(`/threads/${kind}/typing`, { method: "POST" }).catch(() => {});
    }
  };

  // ── message actions ──
  const act = async (what) => {
    const m = selected;
    setSelected(null);
    if (!m) return;
    try {
      if (what === "reply") setReplyTo(m);
      else if (what === "copy") {
        await navigator.clipboard.writeText(m.text);
        setToast("Message copied");
      } else if (what === "star") await api(`/messages/${m.id}/star`, { method: "POST" });
      else if (what === "edit") setEditing(m);
      else if (what === "delete") {
        if (confirm("Delete for everyone?")) await api(`/messages/${m.id}`, { method: "DELETE" });
      } else if (what === "share") {
        if (navigator.share) await navigator.share(m.media_url ? { url: m.media_url, text: m.text } : { text: m.text });
      } else if (what.startsWith("react:")) {
        await api(`/messages/${m.id}/react`, { method: "POST", json: { emoji: what.slice(6) } });
      }
      load();
    } catch (e) {
      if (e.name !== "AbortError") setToast(e.message || "Failed");
    }
  };

  useEffect(() => {
    if (!toast) return undefined;
    const t = setTimeout(() => setToast(""), 2200);
    return () => clearTimeout(t);
  }, [toast]);

  const shown = useMemo(() => {
    const all = [
      ...msgs,
      ...pending.map((p) => ({
        id: `p-${p.client_id}`,
        pending: true,
        from: "me",
        text: p.text || (p.file ? (p.voice ? "🎤 Voice message" : p.file.name) : p.place || p.contact_name || ""),
        status: "pending",
        ts: p.ts,
        type: p.voice ? "audio" : p.file ? (p.file.type.startsWith("image/") ? "image" : p.file.type.startsWith("video/") ? "video" : "document") : "text",
        media_url: p.file && p.file.type.match(/^(image|video|audio)\//) ? (p._url ||= URL.createObjectURL(p.file)) : null,
        file_name: p.file?.name,
        reactions: {},
      })),
    ];
    if (!search) return all;
    const q = search.toLowerCase();
    return all.filter((m) => (m.text || "").toLowerCase().includes(q));
  }, [msgs, pending, search]);

  const canEdit = selected && selected.from === "me" && !selected.pending && !selected.deleted && selected.type === "text" && Date.now() - parseTs(selected.ts) < 15 * 60 * 1000;
  const status = thread?.typing ? "typing…" : kind === "md" ? "Direct line" : "Usually replies in minutes";

  return (
    <div className="screen chat">
      {selected ? (
        <header className="bar bar-select">
          <button className="icon-btn" onClick={() => setSelected(null)} aria-label="Cancel"><Icon name="close" /></button>
          <div className="bar-title">1</div>
          {!selected.pending && !selected.deleted && (
            <>
              <button className="icon-btn" onClick={() => act("reply")} aria-label="Reply"><Icon name="reply" /></button>
              <button className="icon-btn" onClick={() => act("star")} aria-label="Star"><Icon name="star" /></button>
              <button className="icon-btn" onClick={() => act("copy")} aria-label="Copy"><Icon name="copy" /></button>
              {canEdit && <button className="icon-btn" onClick={() => act("edit")} aria-label="Edit"><Icon name="edit" /></button>}
              {selected.from === "me" && <button className="icon-btn" onClick={() => act("delete")} aria-label="Delete"><Icon name="delete" /></button>}
              {navigator.share && <button className="icon-btn" onClick={() => act("share")} aria-label="Share"><Icon name="forward" /></button>}
            </>
          )}
        </header>
      ) : search !== null ? (
        <header className="bar">
          <button className="icon-btn" onClick={() => setSearch(null)} aria-label="Close search"><Icon name="back" /></button>
          <input className="search-input" autoFocus placeholder="Search…" value={search} onChange={(e) => setSearch(e.target.value)} />
        </header>
      ) : (
        <header className="bar">
          <button className="icon-btn back-btn" onClick={onBack} aria-label="Back">
            <Icon name="back" />
            <Avatar brand={brand} kind={kind} size={36} />
          </button>
          <div className="bar-titles">
            <div className="bar-title">{title}</div>
            <div className={`bar-sub ${thread?.typing ? "typing-white" : ""}`}>{status}</div>
          </div>
          <button className="icon-btn" onClick={() => setSearch("")} aria-label="Search"><Icon name="search" /></button>
        </header>
      )}

      {selected && !selected.pending && !selected.deleted && (
        <div className="react-bar">
          {QUICK_REACTIONS.map((e) => (
            <button key={e} className={selected.reactions?.customer === e ? "on" : ""} onClick={() => act(`react:${e}`)}>{e}</button>
          ))}
        </div>
      )}

      <div
        className="messages"
        ref={scrollRef}
        onScroll={(e) => {
          const el = e.currentTarget;
          atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          if (el.scrollTop < 60) loadOlder();
        }}
        onClick={() => selected && setSelected(null)}
      >
        <div className="sys-pill">🔒 Messages here go to {kind === "md" ? "the MD only" : `the ${brand.name} team`}.</div>
        {shown.map((m, i) => {
          const prev = shown[i - 1];
          const newDay = !prev || dayKey(prev.ts) !== dayKey(m.ts);
          const firstOfGroup = newDay || !prev || prev.from !== m.from;
          return (
            <div key={m.id}>
              {newDay && <div className="day-pill">{dayLabel(m.ts)}</div>}
              <Bubble
                m={m}
                first={firstOfGroup}
                kind={kind}
                selected={selected?.id === m.id}
                onSelect={() => !m.pending && setSelected(m)}
                onSwipeReply={() => !m.pending && !m.deleted && setReplyTo(m)}
                onOpenMedia={() => setViewer(m)}
                highlight={search}
              />
            </div>
          );
        })}
      </div>

      <Composer
        key={editing?.id || "new"}
        brand={brand}
        replyTo={replyTo}
        editing={editing}
        onCancelReply={() => setReplyTo(null)}
        onCancelEdit={() => setEditing(null)}
        onTyping={onTyping}
        onSend={queue}
        onSaveEdit={async (text) => {
          const m = editing;
          setEditing(null);
          await api(`/messages/${m.id}`, { method: "PATCH", json: { text } }).catch((e) => setToast(e.message));
          load();
        }}
        onPickMedia={(files) => setPreview(files)}
        onToast={setToast}
      />

      {preview && (
        <MediaPreview
          files={preview}
          onClose={() => setPreview(null)}
          onSend={(items) => {
            items.forEach((it) => queue({ file: it.file, text: it.caption }));
            setPreview(null);
          }}
        />
      )}
      {viewer && <Viewer m={viewer} onClose={() => setViewer(null)} />}
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}

function Bubble({ m, first, selected, onSelect, onSwipeReply, onOpenMedia, highlight }) {
  const mine = m.from === "me";
  const drag = useRef(null);
  const [dx, setDx] = useState(0);
  const press = useRef(null);
  const reactions = Object.values(m.reactions || {});

  const onDown = (e) => {
    drag.current = { x: e.clientX, y: e.clientY, moved: false };
    press.current = setTimeout(() => {
      press.current = null;
      if (!drag.current?.moved) onSelect();
    }, 450);
  };
  const onMove = (e) => {
    if (!drag.current) return;
    const ddx = e.clientX - drag.current.x;
    if (Math.abs(ddx) > 8 || Math.abs(e.clientY - drag.current.y) > 8) {
      drag.current.moved = true;
      clearTimeout(press.current);
    }
    if (ddx > 0 && Math.abs(e.clientY - drag.current.y) < 30) setDx(Math.min(ddx, 80));
  };
  const onUp = () => {
    clearTimeout(press.current);
    if (dx > 60) onSwipeReply();
    setDx(0);
    drag.current = null;
  };

  if (m.from === "system") return <div className="sys-pill">{m.text}</div>;

  return (
    <div className={`bubble-row ${mine ? "mine" : "theirs"} ${selected ? "selected" : ""}`}>
      {dx > 20 && <span className="swipe-reply" style={{ opacity: dx / 60 }}><Icon name="reply" size={20} color="#fff" /></span>}
      <div
        className={`bubble ${first ? "tail" : ""} ${m.type !== "text" && m.media_url && !m.deleted ? "media" : ""}`}
        style={{ transform: dx ? `translateX(${dx}px)` : undefined }}
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerCancel={onUp}
        onContextMenu={(e) => {
          e.preventDefault();
          onSelect();
        }}
      >
        {!mine && first && m.agent && <div className="agent">{m.agent}</div>}
        {m.reply_to && !m.deleted && (
          <div className="quote">
            <div className="quote-who">{m.reply_to.sender === "user" ? "You" : "Reply"}</div>
            <div className="quote-text">{m.reply_to.text}</div>
          </div>
        )}
        {m.deleted ? (
          <span className="deleted">🚫 {mine ? "You deleted this message" : "This message was deleted"}</span>
        ) : (
          <MessageBody m={m} onOpenMedia={onOpenMedia} highlight={highlight} />
        )}
        <span className="meta">
          {m.starred && <Icon name="star" size={11} color="var(--meta)" />}
          {m.edited && !m.deleted && <span className="edited">Edited</span>}
          {hhmm(m.ts)}
          {mine && <Ticks status={m.status} />}
        </span>
        {reactions.length > 0 && <span className="reactions">{reactions.join("")}</span>}
      </div>
    </div>
  );
}

const PLACEHOLDER_TEXT = /^(📷 Photo|🎥 Video|🎤 Voice message|📄 .*|\[(image|file|media)[^\]]*\].*)$/;

function MessageBody({ m, onOpenMedia, highlight }) {
  const caption = m.text && !PLACEHOLDER_TEXT.test(m.text) ? m.text : "";
  const text = highlight ? <Highlight text={m.text} q={highlight} /> : <Linkified text={m.text} />;
  if (m.type === "image" && m.media_url)
    return (
      <>
        <img className="photo" src={m.media_url} alt="" loading="lazy" onClick={onOpenMedia} />
        {caption && <div className="caption"><Linkified text={caption} /></div>}
      </>
    );
  if (m.type === "video" && m.media_url)
    return (
      <>
        <video className="photo" src={m.media_url} controls playsInline preload="metadata" />
        {caption && <div className="caption"><Linkified text={caption} /></div>}
      </>
    );
  if (m.type === "audio" && m.media_url) return <VoiceNote src={m.media_url} duration={m.duration} />;
  if (m.type === "document" && (m.media_url || m.file_name))
    return (
      <>
        <a className="doc" href={m.media_url || undefined} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>
          <Icon name="doc" size={30} color="#e53935" />
          <span className="doc-main">
            <span className="doc-name">{m.file_name || "Document"}</span>
            <small>{[(m.file_name || "").split(".").pop()?.toUpperCase(), fmtSize(m.file_size)].filter(Boolean).join(" · ")}</small>
          </span>
          <Icon name="download" size={22} color="var(--meta)" />
        </a>
        {caption && <div className="caption"><Linkified text={caption} /></div>}
      </>
    );
  if (m.type === "location" && m.location)
    return (
      <a className="loc" href={`https://maps.google.com/?q=${m.location.lat},${m.location.lng}`} target="_blank" rel="noreferrer">
        <div className="loc-map"><Icon name="location" size={40} color="#e53935" /></div>
        <div className="loc-name">{m.location.name || "Shared location"}</div>
      </a>
    );
  if (m.type === "contact" && m.contact)
    return (
      <div className="contact-card">
        <div className="avatar avatar-staff" style={{ width: 40, height: 40 }}><Icon name="contact" size={24} color="#fff" /></div>
        <div>
          <div className="doc-name">{m.contact.name || m.contact.phone}</div>
          <a href={`tel:${m.contact.phone}`}>{m.contact.phone}</a>
        </div>
      </div>
    );
  return <span className="text">{text}</span>;
}

function Highlight({ text, q }) {
  if (!q) return text;
  const i = text.toLowerCase().indexOf(q.toLowerCase());
  if (i < 0) return text;
  return (
    <>
      {text.slice(0, i)}
      <mark>{text.slice(i, i + q.length)}</mark>
      {text.slice(i + q.length)}
    </>
  );
}

function VoiceNote({ src, duration }) {
  const ref = useRef(null);
  const [playing, setPlaying] = useState(false);
  const [pos, setPos] = useState(0);
  const [dur, setDur] = useState(duration || 0);
  return (
    <div className="voice" onClick={(e) => e.stopPropagation()}>
      <audio
        ref={ref}
        src={src}
        preload="metadata"
        onLoadedMetadata={(e) => isFinite(e.currentTarget.duration) && setDur(e.currentTarget.duration)}
        onTimeUpdate={(e) => setPos(e.currentTarget.currentTime)}
        onEnded={() => {
          setPlaying(false);
          setPos(0);
        }}
      />
      <button
        className="voice-btn"
        onClick={() => {
          const a = ref.current;
          if (playing) a.pause();
          else a.play();
          setPlaying(!playing);
        }}
      >
        <Icon name={playing ? "pause" : "play"} size={28} color="var(--meta)" />
      </button>
      <input
        className="voice-bar"
        type="range"
        min={0}
        max={dur || 1}
        step={0.1}
        value={pos}
        onChange={(e) => {
          ref.current.currentTime = Number(e.target.value);
          setPos(Number(e.target.value));
        }}
      />
      <span className="voice-time">{fmtDur(playing || pos ? pos : dur)}</span>
    </div>
  );
}

// ── Composer: text, emoji + attach panels in the keyboard area, voice notes ──

function Composer({ replyTo, editing, onCancelReply, onCancelEdit, onTyping, onSend, onSaveEdit, onPickMedia, onToast }) {
  const [text, setText] = useState(editing?.text || "");
  const [panel, setPanel] = useState(null); // null | 'emoji' | 'attach'
  const [panelH, setPanelH] = useState(() => Number(localStorage.getItem("capp_kb_h")) || 280);
  const [rec, setRec] = useState(null);
  const [contactForm, setContactForm] = useState(false);
  const taRef = useRef(null);
  const galleryRef = useRef(null);
  const cameraRef = useRef(null);
  const docRef = useRef(null);

  // Learn the keyboard's height so the emoji/attach panel takes its exact
  // place, as WhatsApp's does.
  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return undefined;
    const onResize = () => {
      const kb = window.innerHeight - vv.height;
      if (kb > 150) {
        setPanelH(kb);
        localStorage.setItem("capp_kb_h", String(Math.round(kb)));
      }
    };
    vv.addEventListener("resize", onResize);
    return () => vv.removeEventListener("resize", onResize);
  }, []);

  useLayoutEffect(() => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 120)}px`;
  }, [text]);

  const submit = () => {
    const t = text.trim();
    if (!t) return;
    if (editing) onSaveEdit(t);
    else onSend({ text: t });
    setText("");
  };

  const togglePanel = (p) => {
    if (panel === p) {
      setPanel(null);
      taRef.current?.focus(); // back to the keyboard
    } else {
      taRef.current?.blur(); // keyboard slides away, panel takes its place
      setPanel(p);
    }
  };

  const insertEmoji = (e) => {
    const ta = taRef.current;
    const s = ta?.selectionStart ?? text.length;
    const en = ta?.selectionEnd ?? text.length;
    setText(text.slice(0, s) + e + text.slice(en));
    requestAnimationFrame(() => ta && ta.setSelectionRange(s + e.length, s + e.length));
  };

  const shareLocation = () => {
    setPanel(null);
    if (!navigator.geolocation) return onToast("Location not available");
    navigator.geolocation.getCurrentPosition(
      (p) => onSend({ lat: p.coords.latitude, lng: p.coords.longitude, place: "My location" }),
      () => onToast("Allow location access to share it"),
      { enableHighAccuracy: true, timeout: 15000 },
    );
  };

  const pickContact = async () => {
    setPanel(null);
    if ("contacts" in navigator && "ContactsManager" in window) {
      try {
        const [c] = await navigator.contacts.select(["name", "tel"], { multiple: false });
        if (c?.tel?.[0]) return onSend({ contact_name: c.name?.[0] || "", contact_phone: c.tel[0] });
        return undefined;
      } catch {
        /* fall through to the form */
      }
    }
    setContactForm(true);
    return undefined;
  };

  // ── voice note: hold mic to record, release to send, slide left to cancel ──
  const startRec = async (e) => {
    e.preventDefault();
    if (!navigator.mediaDevices?.getUserMedia) return onToast("Recording not supported here");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm"].find((t) => window.MediaRecorder?.isTypeSupported?.(t)) || "";
      const mr = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      const chunks = [];
      mr.ondataavailable = (ev) => ev.data.size && chunks.push(ev.data);
      const state = { mr, stream, chunks, start: Date.now(), x: e.clientX, cancel: false };
      mr.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const secs = (Date.now() - state.start) / 1000;
        if (state.cancel || secs < 0.8) return;
        const type = mr.mimeType || "audio/webm";
        const ext = type.includes("mp4") ? "m4a" : "webm";
        const file = new File(chunks, `voice-${Date.now()}.${ext}`, { type });
        onSend({ file, voice: true, duration: Math.round(secs * 10) / 10 });
      };
      mr.start();
      setRec({ ...state, secs: 0 });
    } catch {
      onToast("Allow microphone access to send voice messages");
    }
    return undefined;
  };
  useEffect(() => {
    if (!rec) return undefined;
    const t = setInterval(() => setRec((r) => r && { ...r, secs: (Date.now() - r.start) / 1000 }), 200);
    const move = (e) => {
      if (rec.x - e.clientX > 110) {
        rec.cancel = true;
        rec.mr.stop();
        setRec(null);
      }
    };
    const up = () => {
      if (rec.mr.state === "recording") rec.mr.stop();
      setRec(null);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    return () => {
      clearInterval(t);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
  }, [rec]);

  const files = (ev) => {
    const list = [...(ev.target.files || [])];
    ev.target.value = "";
    setPanel(null);
    if (list.length) onPickMedia(list);
  };

  return (
    <div className="composer-wrap">
      {(replyTo || editing) && (
        <div className="reply-preview">
          <div className="quote">
            <div className="quote-who">{editing ? "Edit message" : replyTo.from === "me" ? "You" : replyTo.agent || "Reply"}</div>
            <div className="quote-text">{(editing || replyTo).text}</div>
          </div>
          <button className="icon-btn" onClick={editing ? onCancelEdit : onCancelReply} aria-label="Cancel"><Icon name="close" size={20} color="var(--meta)" /></button>
        </div>
      )}
      <div className="composer">
        {rec ? (
          <div className="input-pill recording">
            <span className="rec-dot" />
            <span>{fmtDur(rec.secs)}</span>
            <span className="rec-hint">◀ Slide to cancel</span>
          </div>
        ) : (
          <div className="input-pill">
            <button className="icon-btn small" onClick={() => togglePanel("emoji")} aria-label="Emoji">
              <Icon name={panel === "emoji" ? "keyboard" : "emoji"} color="var(--meta)" />
            </button>
            <textarea
              ref={taRef}
              rows={1}
              value={text}
              placeholder="Message"
              onFocus={() => setPanel(null)}
              onChange={(e) => {
                setText(e.target.value);
                onTyping();
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && window.matchMedia("(pointer: fine)").matches) {
                  e.preventDefault();
                  submit();
                }
              }}
            />
            {!editing && (
              <>
                <button className="icon-btn small" onClick={() => togglePanel("attach")} aria-label="Attach">
                  <Icon name="clip" color="var(--meta)" style={{ transform: "rotate(45deg)" }} />
                </button>
                {!text && (
                  <button className="icon-btn small" onClick={() => cameraRef.current.click()} aria-label="Camera">
                    <Icon name="camera" color="var(--meta)" />
                  </button>
                )}
              </>
            )}
          </div>
        )}
        {text.trim() || editing ? (
          <button className="fab" onClick={submit} aria-label="Send"><Icon name={editing ? "check" : "send"} color="#fff" /></button>
        ) : (
          <button className={`fab ${rec ? "fab-rec" : ""}`} onPointerDown={startRec} aria-label="Hold to record">
            <Icon name="mic" color="#fff" />
          </button>
        )}
      </div>

      {panel === "emoji" && (
        <div className="kb-panel emoji-panel" style={{ height: panelH }}>
          {Object.entries(EMOJI).map(([group, chars]) => (
            <div key={group}>
              <div className="emoji-group">{group}</div>
              <div className="emoji-grid">
                {[...new Intl.Segmenter().segment(chars)].map(({ segment }, i) => (
                  <button key={i} onClick={() => insertEmoji(segment)}>{segment}</button>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
      {panel === "attach" && (
        <div className="kb-panel attach-panel" style={{ height: panelH }}>
          {[
            ["doc", "Document", "#7f66ff", () => docRef.current.click()],
            ["camera", "Camera", "#ff2e74", () => cameraRef.current.click()],
            ["gallery", "Gallery", "#c861fa", () => galleryRef.current.click()],
            ["location", "Location", "#1fa855", shareLocation],
            ["contact", "Contact", "#009de2", pickContact],
          ].map(([icon, label, color, fn]) => (
            <button key={label} className="attach-item" onClick={fn}>
              <span className="attach-circle" style={{ background: color }}><Icon name={icon} color="#fff" size={26} /></span>
              <span>{label}</span>
            </button>
          ))}
        </div>
      )}

      <input ref={galleryRef} type="file" accept="image/*,video/*" multiple hidden onChange={files} />
      <input ref={cameraRef} type="file" accept="image/*" capture="environment" hidden onChange={files} />
      <input ref={docRef} type="file" multiple hidden onChange={files} />

      {contactForm && (
        <ContactForm
          onClose={() => setContactForm(false)}
          onSend={(c) => {
            setContactForm(false);
            onSend(c);
          }}
        />
      )}
    </div>
  );
}

function ContactForm({ onClose, onSend }) {
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        <div className="install-title">Share a contact</div>
        <input className="field" placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} />
        <input className="field" placeholder="Phone" inputMode="tel" value={phone} onChange={(e) => setPhone(e.target.value)} />
        <button className="btn-primary" disabled={!phone.trim()} onClick={() => onSend({ contact_name: name, contact_phone: phone })}>Send</button>
      </div>
    </div>
  );
}

// ── Media preview (pick → caption → send), WhatsApp style ────────────────────

function MediaPreview({ files, onClose, onSend }) {
  const [items, setItems] = useState(() => files.map((f) => ({ file: f, caption: "", url: URL.createObjectURL(f) })));
  const [cur, setCur] = useState(0);
  useEffect(() => () => items.forEach((i) => URL.revokeObjectURL(i.url)), []); // eslint-disable-line react-hooks/exhaustive-deps
  const it = items[cur];
  if (!it) return null;
  const kind = it.file.type.startsWith("image/") ? "image" : it.file.type.startsWith("video/") ? "video" : "doc";
  return (
    <div className="preview">
      <header className="preview-bar">
        <button className="icon-btn" onClick={onClose} aria-label="Close"><Icon name="close" color="#fff" /></button>
        {items.length > 1 && (
          <button
            className="icon-btn"
            aria-label="Remove"
            onClick={() => {
              const next = items.filter((_, i) => i !== cur);
              if (!next.length) return onClose();
              setItems(next);
              setCur(Math.max(0, cur - 1));
              return undefined;
            }}
          >
            <Icon name="delete" color="#fff" />
          </button>
        )}
      </header>
      <div className="preview-stage">
        {kind === "image" && <img src={it.url} alt="" />}
        {kind === "video" && <video src={it.url} controls playsInline />}
        {kind === "doc" && (
          <div className="preview-doc">
            <Icon name="doc" size={80} color="#fff" />
            <div>{it.file.name}</div>
            <small>{fmtSize(it.file.size)}</small>
          </div>
        )}
      </div>
      {items.length > 1 && (
        <div className="thumbs">
          {items.map((x, i) => (
            <button key={x.url} className={`thumb ${i === cur ? "on" : ""}`} onClick={() => setCur(i)}>
              {x.file.type.startsWith("image/") ? <img src={x.url} alt="" /> : <Icon name={x.file.type.startsWith("video/") ? "play" : "doc"} color="#fff" />}
            </button>
          ))}
        </div>
      )}
      <div className="preview-compose">
        <input
          className="caption-input"
          placeholder="Add a caption…"
          value={it.caption}
          onChange={(e) => setItems(items.map((x, i) => (i === cur ? { ...x, caption: e.target.value } : x)))}
        />
        <button className="fab" onClick={() => onSend(items)} aria-label="Send"><Icon name="send" color="#fff" /></button>
      </div>
    </div>
  );
}

function Viewer({ m, onClose }) {
  return (
    <div className="preview" onClick={onClose}>
      <header className="preview-bar">
        <button className="icon-btn" onClick={onClose} aria-label="Close"><Icon name="back" color="#fff" /></button>
        <div className="bar-title" style={{ color: "#fff" }}>{m.from === "me" ? "You" : m.agent || ""}</div>
        <a className="icon-btn" href={m.media_url} download onClick={(e) => e.stopPropagation()} aria-label="Download"><Icon name="download" color="#fff" /></a>
      </header>
      <div className="preview-stage"><img src={m.media_url} alt="" onClick={(e) => e.stopPropagation()} /></div>
    </div>
  );
}
