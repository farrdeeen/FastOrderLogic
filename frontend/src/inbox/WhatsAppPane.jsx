// src/inbox/WhatsAppPane.jsx
// The store's official WhatsApp Business APP number, joined to the Cloud API by
// Meta's coexistence onboarding. The phone keeps working; every message (in,
// sent from the phone, and the history sync) lands here through the webhook,
// and replies typed here go out through the Cloud API — free inside the 24 h
// customer-service window. Nothing on this number ever reaches the AI bot.

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert, Avatar, Box, Button, Chip, CircularProgress, Collapse, IconButton, InputBase,
  LinearProgress, Menu, MenuItem, Snackbar, TextField, Tooltip, Typography,
} from "@mui/material";
import {
  ArrowBack as ArrowBackIcon, AttachFile as AttachFileIcon, Close as CloseIcon,
  Description as DocIcon, DoneAll as DoneAllIcon, Done as DoneIcon, ErrorOutline as ErrorIcon,
  Lock as LockIcon, MoreVert as MoreIcon, PhoneIphone as PhoneIcon, Search as SearchIcon,
  Send as SendIcon, WhatsApp as WhatsAppIcon, PlayCircleOutline as PlayIcon,
} from "@mui/icons-material";
import {
  errText, waChats, waConnect, waDisconnect, waLink, waMediaBlob, waMediaDownload, waMessages,
  waRead, waSend, waSetEsConfig, waStatus,
} from "./inboxApi";
import { fmtPhone, hue, initials, longDate, shortDate, useElementWidth, usePolling } from "./inboxUtils";

const WA_GREEN = "#25D366";

// ── Embedded Signup (Meta's official coexistence onboarding) ──────────────────
function loadFacebookSdk(appId, version) {
  return new Promise((resolve, reject) => {
    if (window.FB) {
      window.FB.init({ appId, autoLogAppEvents: true, xfbml: false, version });
      resolve(window.FB);
      return;
    }
    window.fbAsyncInit = () => {
      window.FB.init({ appId, autoLogAppEvents: true, xfbml: false, version });
      resolve(window.FB);
    };
    const s = document.createElement("script");
    s.src = "https://connect.facebook.net/en_US/sdk.js";
    s.async = true;
    s.defer = true;
    s.crossOrigin = "anonymous";
    s.onerror = () => reject(new Error("Could not load Facebook's SDK (blocked by the browser or an extension?)"));
    document.body.appendChild(s);
  });
}

function runEmbeddedSignup({ appId, version, configId }) {
  return new Promise((resolve, reject) => {
    const session = {};
    const onMessage = (e) => {
      if (!/(^|\.)facebook\.com$/.test(new URL(e.origin).hostname)) return;
      try {
        const d = typeof e.data === "string" ? JSON.parse(e.data) : e.data;
        if (d?.type !== "WA_EMBEDDED_SIGNUP") return;
        console.info("WA embedded signup event", d);
        if (String(d.event || "").startsWith("FINISH")) {
          session.phone_number_id = d.data?.phone_number_id;
          session.waba_id = d.data?.waba_id;
        } else if (d.event === "CANCEL") {
          session.cancelled = d.data?.current_step || d.data?.error_message || "cancelled";
        }
      } catch {
        /* not ours */
      }
    };
    window.addEventListener("message", onMessage);
    loadFacebookSdk(appId, version)
      .then((FB) => {
        // FB.login's callback must not be async — the SDK rejects it.
        FB.login(
          (resp) => {
            const code = resp?.authResponse?.code;
            const started = Date.now();
            const wait = () => {
              if (session.waba_id || session.cancelled || Date.now() - started > 3000) {
                window.removeEventListener("message", onMessage);
                if (!code) return reject(new Error(session.cancelled ? `Signup cancelled (${session.cancelled})` : "Signup was closed before finishing"));
                // The FINISH event is optional: with only the code the server finds the
                // WABA (debug_token) and the number itself.
                resolve({ code, ...session });
              } else setTimeout(wait, 200);
            };
            wait();
          },
          {
            config_id: configId,
            response_type: "code",
            override_default_response_type: true,
            extras: { setup: {}, featureType: "whatsapp_business_app_onboarding", sessionInfoVersion: "3" },
          },
        );
      })
      .catch((err) => {
        window.removeEventListener("message", onMessage);
        reject(err);
      });
  });
}

function ConnectGuide({ t, status, onStatus }) {
  const [configId, setConfigId] = useState(status?.es_config_id || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [manual, setManual] = useState(false);
  const [pid, setPid] = useState("");
  const origin = typeof window !== "undefined" ? window.location.hostname : "";

  const connect = async () => {
    setErr("");
    setBusy(true);
    try {
      let s = status;
      if (configId && configId !== status?.es_config_id) s = await waSetEsConfig(configId);
      const r = await runEmbeddedSignup({ appId: s.app_id, version: s.graph_version, configId: configId || s.es_config_id });
      onStatus(await waConnect({ code: r.code, waba_id: r.waba_id, phone_number_id: r.phone_number_id, page_url: window.location.href.split("#")[0] }));
    } catch (e) {
      setErr(errText(e, "Could not connect"));
    } finally {
      setBusy(false);
    }
  };

  const link = async () => {
    setErr("");
    setBusy(true);
    try {
      onStatus(await waLink(pid));
    } catch (e) {
      setErr(errText(e, "Could not link that number"));
    } finally {
      setBusy(false);
    }
  };

  const step = (n, title, body) => (
    <Box sx={{ display: "flex", gap: 1.5, mb: 1.75 }}>
      <Avatar sx={{ width: 26, height: 26, fontSize: 13, fontWeight: 700, bgcolor: t.okSoft, color: t.ok, flexShrink: 0 }}>{n}</Avatar>
      <Box sx={{ minWidth: 0 }}>
        <Typography sx={{ fontWeight: 650, fontSize: 14, color: t.text }}>{title}</Typography>
        <Typography component="div" sx={{ fontSize: 13, color: t.sub, lineHeight: 1.55, "& code": { fontSize: 12, px: 0.5, borderRadius: 0.5, bgcolor: t.cardAlt, color: t.text, wordBreak: "break-all" } }}>{body}</Typography>
      </Box>
    </Box>
  );

  return (
    <Box sx={{ height: "100%", overflowY: "auto", p: { xs: 1.5, sm: 2.5 } }}>
      <Box sx={{ maxWidth: 620, mx: "auto" }}>
        <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, mb: 2 }}>
          <Avatar sx={{ bgcolor: WA_GREEN, color: "#fff" }}><WhatsAppIcon /></Avatar>
          <Box sx={{ minWidth: 0 }}>
            <Typography sx={{ fontWeight: 700, color: t.text }}>Connect your WhatsApp Business app number</Typography>
            <Typography variant="body2" sx={{ color: t.sub }}>Official Meta coexistence · your phone keeps working as before</Typography>
          </Box>
        </Box>
        <Alert severity="info" icon={<LockIcon fontSize="inherit" />} sx={{ mb: 2 }}>
          Messages on this number never reach the AI bot. Replies sent from here are free while the customer
          wrote in the last 24 hours. After that, reply from the phone; it's still free.
        </Alert>

        {step(1, "Phone ready", <>The number (<b>93118 86444</b>) must be on the <b>WhatsApp Business app</b> (not regular WhatsApp), updated, and in use for at least a week. Keep the phone handy for a QR scan.</>)}
        {step(2, "Create the signup configuration", <>In <b>developers.facebook.com</b> → app <code>{status?.app_id || "FACEBOOK_APP_ID"}</code> → <b>Facebook Login for Business → Configurations → Create</b>. Choose login variation <b>WhatsApp Embedded Signup</b>, assets <b>WhatsApp accounts</b>, permissions <code>whatsapp_business_management</code> and <code>whatsapp_business_messaging</code>. Copy the <b>Configuration ID</b> into the box below.</>)}
        {step(3, "Allow this site", <>Same app → <b>Facebook Login for Business → Settings</b>: turn on <b>Login with the JavaScript SDK</b> and add <code>{origin}</code> to <b>Allowed domains for the JavaScript SDK</b>.</>)}
        {step(4, "Subscribe the webhook fields", <>App → <b>WhatsApp → Configuration → Webhook fields</b>: subscribe <code>messages</code>, <code>smb_message_echoes</code>, <code>history</code> and <code>smb_app_state_sync</code>. Keep the same callback URL the bot already uses.</>)}
        {step(5, "Connect", <>Click the button below. In Meta's popup pick your business, choose <b>Connect your existing WhatsApp Business app</b>, enter the number, then scan the QR code it shows from the phone (<b>WhatsApp Business → Settings → Account → Business Platform</b>, or follow the in-app prompt). Choose to <b>share chat history</b> to bring up to 6 months of chats here.</>)}
        {step(6, "Re-link WhatsApp Web / Desktop", <>Meta logs out linked devices once during onboarding; link them again from the phone afterwards.</>)}

        <Box sx={{ p: 2, borderRadius: 3, border: `1px solid ${t.border}`, bgcolor: t.cardAlt, mt: 1 }}>
          <TextField size="small" fullWidth label="Embedded Signup configuration ID" value={configId}
            onChange={(e) => setConfigId(e.target.value.replace(/\D/g, ""))} inputProps={{ inputMode: "numeric" }} sx={{ mb: 1.5 }} />
          {!status?.has_app_secret && (
            <Alert severity="warning" sx={{ mb: 1.5 }}>FACEBOOK_APP_SECRET is not set on the server, so Meta's signup code can't be exchanged.</Alert>
          )}
          {err && <Alert severity="error" sx={{ mb: 1.5 }} onClose={() => setErr("")}>{err}</Alert>}
          <Button fullWidth variant="contained" size="large" disabled={busy || !configId || !status?.app_id}
            onClick={connect} startIcon={busy ? <CircularProgress size={18} color="inherit" /> : <WhatsAppIcon />}
            sx={{ bgcolor: WA_GREEN, color: "#fff", "&:hover": { bgcolor: "#1ebe5b" } }}>
            Connect WhatsApp Business app
          </Button>
          <Button size="small" onClick={() => setManual((v) => !v)} sx={{ mt: 1, color: t.sub }}>
            Already onboarded another way? Link by phone number ID
          </Button>
          <Collapse in={manual}>
            <Box sx={{ display: "flex", gap: 1, mt: 1, flexWrap: "wrap" }}>
              <TextField size="small" label="Phone number ID" value={pid} onChange={(e) => setPid(e.target.value.replace(/\D/g, ""))} sx={{ flex: "1 1 200px" }} />
              <Button variant="outlined" disabled={busy || !pid} onClick={link}>Link</Button>
            </Box>
          </Collapse>
        </Box>
      </Box>
    </Box>
  );
}

// ── message bubbles ───────────────────────────────────────────────────────────
function MediaView({ m, t }) {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState("");
  const [want, setWant] = useState(m.msg_type === "image" || m.msg_type === "sticker");
  useEffect(() => {
    if (!want || !m.media_id) return undefined;
    let href = "";
    let alive = true;
    waMediaBlob(m.media_id)
      .then((b) => { if (alive) { href = URL.createObjectURL(b); setUrl(href); } })
      .catch((e) => alive && setFailed(errText(e, "File unavailable")));
    return () => { alive = false; if (href) URL.revokeObjectURL(href); };
  }, [want, m.media_id]);

  if (failed) return <Typography sx={{ fontSize: 12.5, color: t.sub, fontStyle: "italic" }}>{failed}</Typography>;
  if (m.msg_type === "image" || m.msg_type === "sticker") {
    return url ? (
      <Box component="img" src={url} alt={m.body || "image"} onClick={() => window.open(url, "_blank", "noopener")}
        sx={{ display: "block", maxWidth: "100%", width: m.msg_type === "sticker" ? 120 : 260, borderRadius: 1.5, cursor: "zoom-in" }} />
    ) : <Box sx={{ width: 200, height: 140, borderRadius: 1.5, bgcolor: t.cardAlt, display: "grid", placeItems: "center" }}><CircularProgress size={20} /></Box>;
  }
  if ((m.msg_type === "audio" || m.msg_type === "video") && url) {
    return m.msg_type === "audio"
      ? <audio controls src={url} style={{ maxWidth: "100%", width: 240 }} />
      : <video controls src={url} style={{ maxWidth: "100%", width: 260, borderRadius: 6 }} />;
  }
  if (m.msg_type === "audio" || m.msg_type === "video") {
    return <Button size="small" startIcon={<PlayIcon />} onClick={() => setWant(true)}>{m.msg_type === "audio" ? "Play voice note" : "Load video"}</Button>;
  }
  return (
    <Button size="small" variant="outlined" startIcon={<DocIcon />} onClick={() => waMediaDownload(m.media_id, m.filename || "document")}
      sx={{ maxWidth: 240, justifyContent: "flex-start", textTransform: "none", "& .MuiButton-startIcon": { flexShrink: 0 } }}>
      <Box component="span" sx={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{m.filename || "Document"}</Box>
    </Button>
  );
}

const Tick = ({ status, t }) => {
  if (status === "read") return <DoneAllIcon sx={{ fontSize: 15, color: "#53bdeb" }} />;
  if (status === "delivered") return <DoneAllIcon sx={{ fontSize: 15, color: t.faint }} />;
  if (status === "failed") return <ErrorIcon sx={{ fontSize: 15, color: t.danger }} />;
  return <DoneIcon sx={{ fontSize: 15, color: t.faint }} />;
};

function Bubble({ m, t, dark }) {
  const out = m.direction === "out";
  const bg = out ? (dark ? "#005c4b" : "#d9fdd3") : (dark ? "#1f2c34" : "#ffffff");
  const fg = dark ? "#e9edef" : "#111b21";
  return (
    <Box sx={{ display: "flex", justifyContent: out ? "flex-end" : "flex-start", px: { xs: 1, sm: 2 }, py: 0.25 }}>
      <Box sx={{ maxWidth: "min(78%, 520px)", bgcolor: bg, color: fg, borderRadius: 2, px: 1.1, py: 0.6, boxShadow: "0 1px 0.5px rgba(11,20,26,.13)", minWidth: 0 }}>
        {m.media_id && <Box sx={{ mb: m.body ? 0.5 : 0 }}><MediaView m={m} t={t} /></Box>}
        {m.msg_type === "reaction" ? (
          <Typography sx={{ fontSize: 22 }}>{m.body}</Typography>
        ) : m.body ? (
          <Typography sx={{ fontSize: 14.2, whiteSpace: "pre-wrap", overflowWrap: "anywhere", lineHeight: 1.45 }}>{m.body}</Typography>
        ) : null}
        <Box sx={{ display: "flex", alignItems: "center", justifyContent: "flex-end", gap: 0.5, mt: 0.15 }}>
          {out && m.source === "app" && <Tooltip title="Sent from the phone"><PhoneIcon sx={{ fontSize: 12, opacity: 0.6 }} /></Tooltip>}
          <Typography sx={{ fontSize: 11, opacity: 0.65 }} title={longDate(m.ts)}>
            {new Date(m.ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
          </Typography>
          {out && <Tick status={m.status} t={t} />}
        </Box>
      </Box>
    </Box>
  );
}

const dayLabel = (ts) => {
  const d = new Date(ts * 1000);
  const now = new Date();
  const y = new Date(now);
  y.setDate(now.getDate() - 1);
  if (d.toDateString() === now.toDateString()) return "Today";
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  return d.toLocaleDateString([], { day: "numeric", month: "long", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" });
};

// ── conversation ──────────────────────────────────────────────────────────────
function Thread({ t, dark, chat, onBack, showBack, onSent }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [olderBusy, setOlderBusy] = useState(false);
  const [text, setText] = useState("");
  const [file, setFile] = useState(null);
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState("");
  const scroller = useRef(null);
  const fileRef = useRef(null);
  const stick = useRef(true);
  const contact = chat.contact;

  const load = useCallback(async () => {
    try {
      const d = await waMessages(contact);
      setData((prev) => {
        if (!prev || prev.contact !== contact) return d;
        // keep older pages already loaded
        const ids = new Set(d.messages.map((m) => m.wamid));
        const older = prev.messages.filter((m) => !ids.has(m.wamid) && m.ts < (d.messages[0]?.ts ?? Infinity));
        return { ...d, messages: [...older, ...d.messages], has_more: older.length ? prev.has_more : d.has_more };
      });
      waRead(contact).catch(() => {});
    } catch (e) {
      setErr(errText(e, "Could not load the chat"));
    } finally {
      setLoading(false);
    }
  }, [contact]);

  useEffect(() => {
    setData(null);
    setLoading(true);
    setText("");
    setFile(null);
    setErr("");
    stick.current = true;
  }, [contact]);
  usePolling(load, 5000, [load]);

  useEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [data]);

  const loadOlder = async () => {
    if (!data?.messages.length) return;
    setOlderBusy(true);
    const el = scroller.current;
    const before = el?.scrollHeight || 0;
    try {
      const d = await waMessages(contact, data.messages[0].ts);
      setData((p) => ({ ...p, has_more: d.has_more, messages: [...d.messages, ...p.messages] }));
      requestAnimationFrame(() => { if (el) el.scrollTop = el.scrollHeight - before; });
    } catch (e) {
      setErr(errText(e));
    } finally {
      setOlderBusy(false);
    }
  };

  const send = async () => {
    if (!text.trim() && !file) return;
    setSending(true);
    setErr("");
    try {
      await waSend(contact, text, file);
      setText("");
      setFile(null);
      stick.current = true;
      await load();
      onSent?.();
    } catch (e) {
      setErr(errText(e, "Could not send"));
    } finally {
      setSending(false);
    }
  };

  const open = data ? data.window_open : chat.window_open;
  const hoursLeft = data?.window_closes_at ? Math.max(0, Math.round((data.window_closes_at * 1000 - Date.now()) / 3600000)) : null;
  const name = data?.name || chat.name;
  const wallpaper = dark ? "#0b141a" : "#efeae2";

  let lastDay = "";
  return (
    <Box sx={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0, minWidth: 0 }}>
      <Box sx={{ display: "flex", alignItems: "center", gap: 1, px: 1, py: 0.75, borderBottom: `1px solid ${t.border}`, bgcolor: t.cardAlt, flexShrink: 0 }}>
        {showBack && <IconButton onClick={onBack} aria-label="Back to chats"><ArrowBackIcon /></IconButton>}
        <Avatar sx={{ width: 36, height: 36, fontSize: 14, bgcolor: `hsl(${hue(contact)} 45% 45%)` }}>{initials(name || contact)}</Avatar>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography noWrap sx={{ fontWeight: 650, fontSize: 14.5, color: t.text }}>{name || fmtPhone(contact)}</Typography>
          <Typography noWrap sx={{ fontSize: 12, color: t.sub }}>{name ? fmtPhone(contact) : ""}</Typography>
        </Box>
        <Chip size="small" label={open ? (hoursLeft != null ? `Reply window · ${hoursLeft}h left` : "Reply window open") : "Window closed"}
          sx={{ bgcolor: open ? t.okSoft : t.warnSoft, color: open ? t.ok : t.warn, fontWeight: 600, display: { xs: "none", sm: "inline-flex" } }} />
      </Box>
      {loading && <LinearProgress sx={{ height: 2 }} />}
      <Box ref={scroller}
        onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; }}
        sx={{ flex: 1, minHeight: 0, overflowY: "auto", bgcolor: wallpaper, py: 1 }}>
        {data?.has_more && (
          <Box sx={{ textAlign: "center", py: 1 }}>
            <Button size="small" onClick={loadOlder} disabled={olderBusy} sx={{ bgcolor: t.card }}>{olderBusy ? "Loading…" : "Load older messages"}</Button>
          </Box>
        )}
        {data?.messages.map((m) => {
          const day = dayLabel(m.ts);
          const showDay = day !== lastDay;
          lastDay = day;
          return (
            <React.Fragment key={m.wamid}>
              {showDay && (
                <Box sx={{ textAlign: "center", my: 1 }}>
                  <Typography component="span" sx={{ fontSize: 12, px: 1.25, py: 0.4, borderRadius: 1.5, bgcolor: dark ? "#182229" : "#fff", color: dark ? "#8696a0" : "#54656f", boxShadow: "0 1px 0.5px rgba(11,20,26,.13)" }}>{day}</Typography>
                </Box>
              )}
              <Bubble m={m} t={t} dark={dark} />
            </React.Fragment>
          );
        })}
      </Box>
      {err && <Alert severity="error" onClose={() => setErr("")} sx={{ borderRadius: 0 }}>{err}</Alert>}
      {open ? (
        <Box sx={{ borderTop: `1px solid ${t.border}`, bgcolor: t.cardAlt, flexShrink: 0 }}>
          {file && (
            <Box sx={{ px: 1.5, pt: 1 }}>
              <Chip icon={<AttachFileIcon />} label={file.name} onDelete={() => setFile(null)} sx={{ maxWidth: "100%" }} />
            </Box>
          )}
          <Box sx={{ display: "flex", alignItems: "flex-end", gap: 0.75, px: 1, py: 1 }}>
            <Tooltip title="Attach (image, PDF, document)">
              <IconButton onClick={() => fileRef.current?.click()} aria-label="Attach file"><AttachFileIcon /></IconButton>
            </Tooltip>
            <input ref={fileRef} type="file" hidden onChange={(e) => { setFile(e.target.files?.[0] || null); e.target.value = ""; }} />
            <InputBase multiline maxRows={6} value={text} onChange={(e) => setText(e.target.value)} placeholder={file ? "Add a caption" : "Type a message"}
              inputProps={{ "aria-label": "Message" }}
              onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }}
              sx={{ flex: 1, minWidth: 0, px: 1.5, py: 1, borderRadius: 2.5, bgcolor: t.card, border: `1px solid ${t.border}`, fontSize: 14.5, color: t.text }} />
            <IconButton onClick={send} disabled={sending || (!text.trim() && !file)} aria-label="Send"
              sx={{ bgcolor: WA_GREEN, color: "#fff", "&:hover": { bgcolor: "#1ebe5b" }, "&.Mui-disabled": { bgcolor: t.border, color: t.faint } }}>
              {sending ? <CircularProgress size={20} color="inherit" /> : <SendIcon />}
            </IconButton>
          </Box>
        </Box>
      ) : (
        <Box sx={{ px: 2, py: 1.5, borderTop: `1px solid ${t.border}`, bgcolor: t.warnSoft, flexShrink: 0 }}>
          <Typography sx={{ fontSize: 13, color: t.text }}>
            <b>Reply window closed.</b> This customer hasn't written in 24 hours, so WhatsApp only allows a paid template from here.
            Reply from the phone app instead (free); it will show up here too.
          </Typography>
        </Box>
      )}
    </Box>
  );
}

// ── main pane ─────────────────────────────────────────────────────────────────
export default function WhatsAppPane({ t, dark, onUnread }) {
  const [paneRef, width] = useElementWidth();
  const stacked = width > 0 && width < 680;
  const [status, setStatus] = useState(null);
  const [statusErr, setStatusErr] = useState("");
  const [chats, setChats] = useState([]);
  const [q, setQ] = useState("");
  const [active, setActive] = useState(null);
  const [menuEl, setMenuEl] = useState(null);
  const [toast, setToast] = useState("");

  useEffect(() => {
    waStatus().then(setStatus).catch((e) => setStatusErr(errText(e)));
  }, []);

  const connected = status?.connected;
  const loadChats = useCallback(async () => {
    try {
      const c = await waChats(q);
      setChats(c);
      onUnread?.(c.reduce((n, x) => n + (x.unread ? 1 : 0), 0));
    } catch {
      /* transient; next poll retries */
    }
  }, [q, onUnread]);
  usePolling(() => connected && loadChats(), 10000, [connected, loadChats]);

  if (statusErr) return <Box sx={{ p: 2 }}><Alert severity="error">{statusErr}</Alert></Box>;
  if (!status) return <Box ref={paneRef} sx={{ height: "100%", display: "grid", placeItems: "center" }}><CircularProgress size={26} /></Box>;
  if (!connected) return <Box ref={paneRef} sx={{ height: "100%", bgcolor: t.card }}><ConnectGuide t={t} status={status} onStatus={setStatus} /></Box>;

  const list = (
    <Box sx={{ width: stacked ? "100%" : 320, flexShrink: 0, display: "flex", flexDirection: "column", minHeight: 0, height: "100%", borderRight: stacked ? 0 : `1px solid ${t.border}`, bgcolor: t.card }}>
      <Box sx={{ display: "flex", alignItems: "center", gap: 1, px: 1.5, py: 1, bgcolor: t.cardAlt, borderBottom: `1px solid ${t.border}` }}>
        <Avatar sx={{ width: 34, height: 34, bgcolor: WA_GREEN }}><WhatsAppIcon sx={{ fontSize: 20 }} /></Avatar>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography noWrap sx={{ fontWeight: 650, fontSize: 14, color: t.text }}>{status.verified_name || "WhatsApp"}</Typography>
          <Typography noWrap sx={{ fontSize: 12, color: t.sub }}>{fmtPhone(status.display_number) || `ID ${status.phone_number_id}`} · coexistence</Typography>
        </Box>
        <IconButton onClick={(e) => setMenuEl(e.currentTarget)} aria-label="WhatsApp options"><MoreIcon /></IconButton>
      </Box>
      <Box sx={{ px: 1.25, py: 1 }}>
        <Box sx={{ display: "flex", alignItems: "center", gap: 1, px: 1.25, height: 36, borderRadius: 2, bgcolor: t.cardAlt, border: `1px solid ${t.border}` }}>
          <SearchIcon sx={{ fontSize: 18, color: t.sub }} />
          <InputBase value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name or number" inputProps={{ "aria-label": "Search chats" }}
            sx={{ flex: 1, fontSize: 13.5, color: t.text }} />
          {q && <IconButton size="small" onClick={() => setQ("")} aria-label="Clear"><CloseIcon sx={{ fontSize: 16 }} /></IconButton>}
        </Box>
      </Box>
      <Box sx={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
        {chats.length === 0 && (
          <Box sx={{ p: 3, textAlign: "center" }}>
            <Typography sx={{ fontSize: 13.5, color: t.sub }}>
              {q ? "No chats match." : "No messages yet. New messages and your synced history appear here as Meta delivers them."}
            </Typography>
          </Box>
        )}
        {chats.map((c) => {
          const sel = active?.contact === c.contact;
          return (
            <Box key={c.contact} role="button" tabIndex={0}
              onClick={() => { setActive(c); setChats((all) => all.map((x) => (x.contact === c.contact ? { ...x, unread: 0 } : x))); }}
              onKeyDown={(e) => e.key === "Enter" && setActive(c)}
              sx={{ display: "flex", gap: 1.25, alignItems: "center", px: 1.5, py: 1.1, cursor: "pointer", bgcolor: sel ? t.accentSoft : "transparent", "&:hover": { bgcolor: sel ? t.accentSoft : t.cardAlt } }}>
              <Avatar sx={{ width: 42, height: 42, fontSize: 15, bgcolor: `hsl(${hue(c.contact)} 45% 45%)` }}>{initials(c.name || c.contact)}</Avatar>
              <Box sx={{ flex: 1, minWidth: 0, borderBottom: `1px solid ${t.border}`, pb: 1.1, mb: -1.1 }}>
                <Box sx={{ display: "flex", alignItems: "baseline", gap: 1 }}>
                  <Typography noWrap sx={{ flex: 1, fontSize: 14.5, fontWeight: c.unread ? 700 : 550, color: t.text }}>{c.name || fmtPhone(c.contact)}</Typography>
                  <Typography sx={{ fontSize: 11.5, color: c.unread ? WA_GREEN : t.sub, flexShrink: 0, fontWeight: c.unread ? 700 : 400 }}>{shortDate(c.last_ts)}</Typography>
                </Box>
                <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                  <Typography noWrap sx={{ flex: 1, fontSize: 13, color: t.sub }}>
                    {c.preview_out && <DoneAllIcon sx={{ fontSize: 14, mr: 0.4, verticalAlign: "-2px", color: t.faint }} />}
                    {c.preview}
                  </Typography>
                  {c.unread > 0 && (
                    <Box sx={{ minWidth: 20, height: 20, px: 0.6, borderRadius: 10, bgcolor: WA_GREEN, color: "#fff", fontSize: 11.5, fontWeight: 700, display: "grid", placeItems: "center" }}>{c.unread}</Box>
                  )}
                </Box>
              </Box>
            </Box>
          );
        })}
      </Box>
    </Box>
  );

  return (
    <Box ref={paneRef} sx={{ position: "relative", display: "flex", height: "100%", minHeight: 0, minWidth: 0, bgcolor: t.card }}>
      {(!stacked || !active) && list}
      {active ? (
        <Box sx={{ flex: 1, minWidth: 0, height: "100%" }}>
          <Thread t={t} dark={dark} chat={active} showBack={stacked} onBack={() => setActive(null)} onSent={loadChats} />
        </Box>
      ) : !stacked && (
        <Box sx={{ flex: 1, display: "grid", placeItems: "center", bgcolor: t.cardAlt, p: 3, minWidth: 0 }}>
          <Box sx={{ textAlign: "center", maxWidth: 360 }}>
            <WhatsAppIcon sx={{ fontSize: 56, color: WA_GREEN, opacity: 0.8 }} />
            <Typography sx={{ mt: 1, fontWeight: 650, color: t.text }}>Your WhatsApp, in one place</Typography>
            <Typography sx={{ mt: 0.5, fontSize: 13, color: t.sub }}>
              Pick a chat. Messages sent from the phone show up here too, marked with a <PhoneIcon sx={{ fontSize: 13, verticalAlign: "-2px" }} />.
            </Typography>
          </Box>
        </Box>
      )}

      <Menu anchorEl={menuEl} open={Boolean(menuEl)} onClose={() => setMenuEl(null)}>
        <MenuItem onClick={async () => {
          setMenuEl(null);
          if (!window.confirm("Unlink this number from the Inbox? The phone app is not affected, and you can reconnect any time.")) return;
          try {
            setStatus(await waDisconnect());
            setActive(null);
          } catch (e) {
            setToast(errText(e));
          }
        }}>Unlink from Inbox</MenuItem>
      </Menu>
      <Snackbar open={Boolean(toast)} autoHideDuration={3500} onClose={() => setToast("")} message={toast} sx={{ position: "absolute" }} />
    </Box>
  );
}

