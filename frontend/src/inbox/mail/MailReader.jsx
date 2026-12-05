// src/inbox/mail/MailReader.jsx — one conversation, the way Gmail shows it:
// toolbar, subject + labels, collapsed older messages, per-message menus,
// attachment cards with preview, trimmed quoted text, inline reply.
import React, { useEffect, useMemo, useState } from "react";
import {
  Alert, Avatar, Box, Button, Chip, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle, Divider,
  IconButton, LinearProgress, ListItemIcon, ListItemText, Menu, MenuItem, Tooltip, Typography,
} from "@mui/material";
import {
  AccessTime as SnoozeIcon, Archive as ArchiveIcon, ArrowBack as ArrowBackIcon, AttachFile as AttachFileIcon,
  Block as BlockIcon, ChevronLeft as ChevronLeftIcon, ChevronRight as ChevronRightIcon, Code as CodeIcon,
  Delete as DeleteIcon, DeleteForever as DeleteForeverIcon, Download as DownloadIcon, FilterList as FilterIcon,
  Forward as ForwardIcon, InsertDriveFile as FileIcon, LabelImportant as ImportantIcon,
  LabelImportantOutlined as ImportantOutlineIcon, MarkEmailUnread as MarkUnreadIcon, MoreVert as MoreIcon,
  MoreHoriz as MoreHorizIcon, NotificationsOff as MuteIcon, NotificationsActive as UnmuteIcon, Print as PrintIcon,
  Reply as ReplyIcon, ReplyAll as ReplyAllIcon, Report as SpamIcon, RestoreFromTrash as RestoreIcon,
  Star as StarIcon, StarBorder as StarBorderIcon, UnfoldMore as UnfoldIcon, ExpandMore as ExpandMoreIcon,
  PictureAsPdf as PdfIcon, Image as ImageIcon,
} from "@mui/icons-material";
import { errText, mailAttachment, mailAttachmentBlob, mailAttachmentsZip, mailDownloadEml, mailRaw } from "../inboxApi";
import { fmtBytes, hue, initials, longDate, shortDate } from "../inboxUtils";
import { HtmlBody } from "./mailCommon";
import { addrText, printMessage } from "./mailUtils";
import Composer from "./Composer";

const QUOTE_CSS = ".gmail_quote,blockquote[type=cite],.yahoo_quoted,#appendonsend,div[id^=divRplyFwdMsg]{display:none!important}";

function AttachmentCard({ a, m, t, onPreview }) {
  const [thumb, setThumb] = useState("");
  const isImg = a.mime?.startsWith("image/");
  const isPdf = a.mime === "application/pdf";
  useEffect(() => {
    if (!isImg || a.size > 5e6) return undefined;
    let href = "";
    let alive = true;
    mailAttachmentBlob(m.folder, m.uid, a.idx).then((b) => { if (alive) { href = URL.createObjectURL(b); setThumb(href); } }).catch(() => {});
    return () => { alive = false; if (href) URL.revokeObjectURL(href); };
  }, [isImg, a.idx, a.size, m.folder, m.uid]);
  const Icon = isPdf ? PdfIcon : isImg ? ImageIcon : FileIcon;
  return (
    <Box sx={{ width: 180, borderRadius: 2, border: `1px solid ${t.border}`, overflow: "hidden", bgcolor: t.cardAlt, position: "relative",
      "&:hover .att-actions": { opacity: 1 } }}>
      <Box role="button" tabIndex={0} onClick={() => (isImg || isPdf ? onPreview(a, m) : mailAttachment(m.folder, m.uid, a))}
        sx={{ height: 100, display: "grid", placeItems: "center", cursor: "pointer", bgcolor: t.card,
          backgroundImage: thumb ? `url(${thumb})` : "none", backgroundSize: "cover", backgroundPosition: "center" }}>
        {!thumb && <Icon sx={{ fontSize: 40, color: isPdf ? "#ea4335" : t.sub }} />}
      </Box>
      <Box sx={{ display: "flex", alignItems: "center", gap: 0.5, px: 1, py: 0.75 }}>
        <Icon sx={{ fontSize: 16, color: isPdf ? "#ea4335" : t.sub }} />
        <Box sx={{ minWidth: 0, flex: 1 }}>
          <Typography noWrap sx={{ fontSize: 12.5, color: t.text }} title={a.filename}>{a.filename}</Typography>
          <Typography sx={{ fontSize: 11, color: t.sub }}>{fmtBytes(a.size)}</Typography>
        </Box>
      </Box>
      <Box className="att-actions" sx={{ position: "absolute", top: 6, right: 6, opacity: { xs: 1, md: 0 }, transition: "opacity .15s" }}>
        <Tooltip title="Download"><IconButton size="small" onClick={() => mailAttachment(m.folder, m.uid, a)} aria-label={`Download ${a.filename}`}
          sx={{ bgcolor: "rgba(0,0,0,.55)", color: "#fff", "&:hover": { bgcolor: "rgba(0,0,0,.75)" } }}><DownloadIcon fontSize="small" /></IconButton></Tooltip>
      </Box>
    </Box>
  );
}

function ThreadMessage({ m, t, expanded, onToggle, settings, account, onReply, onMsgAct, onFilterLike, onBlock, onStar, blocked }) {
  const [menuEl, setMenuEl] = useState(null);
  const [details, setDetails] = useState(null);
  const [showQuoted, setShowQuoted] = useState(false);
  const [preview, setPreview] = useState(null); // {url, a}
  const [original, setOriginal] = useState(null);
  const from = m.from || {};
  const me = (account || "").toLowerCase();
  const toMe = (m.to || []).some((a) => (a.email || "").toLowerCase() === me);
  const toLine = toMe && (m.to || []).length === 1 ? "to me" : `to ${(m.to || []).concat(m.cc || []).map((a) => ((a.email || "").toLowerCase() === me ? "me" : a.name || a.email)).join(", ")}`;
  const isBlocked = blocked.includes(from.email);

  // Trim quoted history from plain-text replies (Gmail's "•••").
  const [textMain, textQuoted] = useMemo(() => {
    const txt = m.text || "";
    const i = txt.search(/\n(On .{5,200}wrote:|-{2,} ?Original Message ?-{2,}|>.*)/);
    return i > 0 ? [txt.slice(0, i), txt.slice(i)] : [txt, ""];
  }, [m.text]);
  const htmlHasQuote = /class=["']?gmail_quote|<blockquote[^>]+type=["']?cite/i.test(m.html || "");

  const openPreview = async (a, msg) => {
    try {
      const b = await mailAttachmentBlob(msg.folder, msg.uid, a.idx);
      setPreview({ url: URL.createObjectURL(b), a });
    } catch (e) {
      onMsgAct(null, "toast", errText(e));
    }
  };
  const item = (icon, label, fn) => (
    <MenuItem onClick={() => { setMenuEl(null); fn(); }}><ListItemIcon>{icon}</ListItemIcon><ListItemText>{label}</ListItemText></MenuItem>
  );

  return (
    <Box sx={{ borderBottom: `1px solid ${t.border}`, py: 1.25 }}>
      <Box sx={{ display: "flex", gap: 1.25, alignItems: "flex-start" }}>
        <Avatar onClick={onToggle} sx={{ width: 36, height: 36, fontSize: 13, cursor: "pointer", bgcolor: `hsl(${hue(from.email)} 55% 45%)` }}>
          {initials(from.name || from.email)}
        </Avatar>
        <Box onClick={onToggle} sx={{ flex: 1, minWidth: 0, cursor: "pointer" }}>
          <Box sx={{ display: "flex", gap: 0.75, alignItems: "baseline", minWidth: 0, flexWrap: "wrap" }}>
            <Typography sx={{ fontWeight: 700, fontSize: 14, color: t.text }} noWrap>{from.name || from.email}</Typography>
            {expanded && from.name && <Typography sx={{ fontSize: 12, color: t.sub, minWidth: 0 }} noWrap>&lt;{from.email}&gt;</Typography>}
            {m.draft && <Typography sx={{ fontSize: 12.5, color: t.danger }}>Draft</Typography>}
          </Box>
          {expanded ? (
            <Box sx={{ display: "flex", alignItems: "center" }}>
              <Typography sx={{ fontSize: 12.5, color: t.sub }} noWrap>{toLine}</Typography>
              <IconButton size="small" aria-label="Show details" onClick={(e) => { e.stopPropagation(); setDetails(e.currentTarget); }} sx={{ p: 0.25 }}>
                <ExpandMoreIcon sx={{ fontSize: 16 }} />
              </IconButton>
            </Box>
          ) : (
            <Typography sx={{ fontSize: 12.5, color: t.sub }} noWrap>{(m.text || "").replace(/\s+/g, " ").slice(0, 180)}</Typography>
          )}
        </Box>
        <Typography sx={{ fontSize: 12, color: t.sub, flexShrink: 0, pt: 0.25, display: { xs: "none", sm: "block" } }} title={longDate(m.date)}>
          {expanded ? longDate(m.date) : shortDate(m.date)}
        </Typography>
        {expanded && (
          <Box sx={{ display: "flex", flexShrink: 0 }}>
            <Tooltip title={m.starred ? "Starred" : "Not starred"}>
              <IconButton size="small" onClick={() => onStar(m)} aria-label="Star message">
                {m.starred ? <StarIcon sx={{ fontSize: 19, color: "#f4b400" }} /> : <StarBorderIcon sx={{ fontSize: 19 }} />}
              </IconButton>
            </Tooltip>
            <Tooltip title="Reply"><IconButton size="small" onClick={() => onReply(m, settings.reply_default || "reply")} aria-label="Reply"><ReplyIcon sx={{ fontSize: 19 }} /></IconButton></Tooltip>
            <Tooltip title="More"><IconButton size="small" onClick={(e) => setMenuEl(e.currentTarget)} aria-label="More message actions"><MoreIcon sx={{ fontSize: 19 }} /></IconButton></Tooltip>
          </Box>
        )}
      </Box>

      {expanded && (
        <Box sx={{ mt: 1.25, pl: { xs: 0, sm: 5.75 } }}>
          {m.html ? (
            <>
              <HtmlBody html={m.html} extraCss={htmlHasQuote && !showQuoted ? QUOTE_CSS : ""}
                t={t} alwaysImages={settings.images === "always"} />
              {htmlHasQuote && (
                <Tooltip title={showQuoted ? "Hide trimmed content" : "Show trimmed content"}>
                  <IconButton size="small" onClick={() => setShowQuoted((v) => !v)} sx={{ mt: 0.5, bgcolor: t.cardAlt }} aria-label="Toggle trimmed content"><MoreHorizIcon fontSize="small" /></IconButton>
                </Tooltip>
              )}
            </>
          ) : (
            <>
              <Typography component="div" sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 14, color: t.text, lineHeight: 1.6 }}>
                {textMain || "(empty message)"}
                {showQuoted && <Box component="span" sx={{ color: t.sub }}>{textQuoted}</Box>}
              </Typography>
              {textQuoted && (
                <IconButton size="small" onClick={() => setShowQuoted((v) => !v)} sx={{ mt: 0.5, bgcolor: t.cardAlt }} aria-label="Toggle trimmed content"><MoreHorizIcon fontSize="small" /></IconButton>
              )}
            </>
          )}
          {m.attachments?.length > 0 && (
            <Box sx={{ mt: 2 }}>
              <Divider sx={{ mb: 1.5 }} />
              <Box sx={{ display: "flex", alignItems: "center", mb: 1 }}>
                <Typography sx={{ fontSize: 13, fontWeight: 650, color: t.text, flex: 1 }}>
                  {m.attachments.length} attachment{m.attachments.length > 1 ? "s" : ""}
                </Typography>
                {m.attachments.length > 1 && (
                  <Tooltip title="Download all"><IconButton size="small" onClick={() => mailAttachmentsZip(m.folder, m.uid)} aria-label="Download all attachments"><DownloadIcon fontSize="small" /></IconButton></Tooltip>
                )}
              </Box>
              <Box sx={{ display: "flex", flexWrap: "wrap", gap: 1.25 }}>
                {m.attachments.map((a) => <AttachmentCard key={a.idx} a={a} m={m} t={t} onPreview={openPreview} />)}
              </Box>
            </Box>
          )}
        </Box>
      )}

      <Menu anchorEl={menuEl} open={Boolean(menuEl)} onClose={() => setMenuEl(null)}>
        {item(<ReplyIcon fontSize="small" />, "Reply", () => onReply(m, "reply"))}
        {item(<ReplyAllIcon fontSize="small" />, "Reply all", () => onReply(m, "replyAll"))}
        {item(<ForwardIcon fontSize="small" />, "Forward", () => onReply(m, "forward"))}
        <Divider />
        {item(<FilterIcon fontSize="small" />, "Filter messages like this", () => onFilterLike(m))}
        {item(<PrintIcon fontSize="small" />, "Print", () => printMessage(m))}
        {item(<DeleteIcon fontSize="small" />, "Delete this message", () => onMsgAct(m, "trash"))}
        {item(<BlockIcon fontSize="small" />, isBlocked ? `Unblock "${from.name || from.email}"` : `Block "${from.name || from.email}"`, () => onBlock(from.email, !isBlocked))}
        {item(<SpamIcon fontSize="small" />, "Report spam", () => onMsgAct(m, "spam"))}
        <Divider />
        {item(<CodeIcon fontSize="small" />, "Show original", async () => {
          try { setOriginal(await mailRaw(m.folder, m.uid)); } catch (e) { onMsgAct(null, "toast", errText(e)); }
        })}
        {item(<DownloadIcon fontSize="small" />, "Download message", () => mailDownloadEml(m.folder, m.uid))}
        {item(<MarkUnreadIcon fontSize="small" />, "Mark unread from here", () => onMsgAct(m, "unread_from_here"))}
      </Menu>

      <Menu anchorEl={details} open={Boolean(details)} onClose={() => setDetails(null)}>
        <Box sx={{ px: 2, py: 1, display: "grid", gridTemplateColumns: "auto 1fr", columnGap: 2, rowGap: 0.5, fontSize: 13, maxWidth: 520,
          "& b": { color: t.sub, fontWeight: 500, textAlign: "right" } }}>
          <b>from:</b><span>{addrText(m.from)}</span>
          {m.reply_to?.length > 0 && <><b>reply-to:</b><span>{m.reply_to.map(addrText).join(", ")}</span></>}
          <b>to:</b><span>{(m.to || []).map(addrText).join(", ")}</span>
          {m.cc?.length > 0 && <><b>cc:</b><span>{m.cc.map(addrText).join(", ")}</span></>}
          {m.bcc?.length > 0 && <><b>bcc:</b><span>{m.bcc.map(addrText).join(", ")}</span></>}
          <b>date:</b><span>{longDate(m.date)}</span>
          <b>subject:</b><span>{m.subject}</span>
          {m.mailed_by && <><b>mailed-by:</b><span>{m.mailed_by}</span></>}
        </Box>
      </Menu>

      <Dialog open={Boolean(preview)} onClose={() => { URL.revokeObjectURL(preview?.url); setPreview(null); }} maxWidth="lg" fullWidth>
        <DialogTitle sx={{ display: "flex", alignItems: "center", gap: 1 }}>
          <Typography noWrap sx={{ flex: 1 }}>{preview?.a.filename}</Typography>
          <Button startIcon={<DownloadIcon />} onClick={() => mailAttachment(m.folder, m.uid, preview.a)}>Download</Button>
        </DialogTitle>
        <DialogContent sx={{ p: 0, height: "75vh", bgcolor: "#333", display: "grid", placeItems: "center" }}>
          {preview && (preview.a.mime?.startsWith("image/")
            ? <Box component="img" src={preview.url} alt={preview.a.filename} sx={{ maxWidth: "100%", maxHeight: "75vh" }} />
            : <iframe title={preview.a.filename} src={preview.url} style={{ width: "100%", height: "75vh", border: 0 }} />)}
        </DialogContent>
      </Dialog>

      <Dialog open={original != null} onClose={() => setOriginal(null)} maxWidth="lg" fullWidth>
        <DialogTitle>Original message</DialogTitle>
        <DialogContent dividers>
          <Box component="pre" sx={{ m: 0, fontSize: 12, whiteSpace: "pre-wrap", wordBreak: "break-all", maxHeight: "65vh", overflow: "auto" }}>{original}</Box>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => navigator.clipboard?.writeText(original || "")}>Copy to clipboard</Button>
          <Button onClick={() => mailDownloadEml(m.folder, m.uid)}>Download original</Button>
          <Button variant="contained" onClick={() => setOriginal(null)}>Close</Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}

export default function MailReader({
  t, data, loading, error, folder, conv, settings, account, compact, nav, moveMenu,
  onBack, onAct, onMsgAct, onSnooze, onUnsnooze, onMute, onFilterLike, onBlock, makeReply, onPopOut, onSent, onSaved, notify,
  inline, setInline,
}) {
  const thread = data?.thread || [];
  const msg = data?.message;
  const [open, setOpen] = useState({});
  const [showAll, setShowAll] = useState(false);
  const [moreEl, setMoreEl] = useState(null);
  useEffect(() => { setOpen({}); setShowAll(false); }, [msg?.uid, msg?.folder]);

  const last = thread.length - 1;
  const isOpen = (m, i) => open[i] ?? (i === last || m.unread);
  const collapsed = !showAll && thread.length > 4;
  const visible = collapsed ? [0, ...[last - 1, last]] : thread.map((_, i) => i);
  const labels = msg ? [...new Set(thread.flatMap((m) => m.labels || []))] : [];
  const important = thread.some((m) => m.important);
  const starredAny = thread.some((m) => m.starred);
  const unsub = thread.map((m) => m.unsubscribe).find((u) => u && (u.url || u.mailto));
  const kind = folder.kind;

  const reply = (m, mode) => setInline({ ...makeReply(m, mode), key: `inline-${Date.now()}` });
  const unsubscribe = () => {
    if (unsub.url) window.open(unsub.url, "_blank", "noopener");
    else {
      const addr = unsub.mailto.replace(/^mailto:/i, "");
      const [to, qs] = addr.split("?");
      const subj = new URLSearchParams(qs || "").get("subject") || "unsubscribe";
      setInline({ to: decodeURIComponent(to), subject: subj, body_html: "unsubscribe", key: `unsub-${Date.now()}` });
    }
  };

  return (
    <Box sx={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0 }}>
      <Box sx={{ display: "flex", alignItems: "center", gap: 0.25, px: 1, py: 0.5, borderBottom: `1px solid ${t.border}`, flexShrink: 0, overflowX: "auto" }}>
        <Tooltip title="Back (u)"><IconButton onClick={onBack} aria-label="Back to list"><ArrowBackIcon /></IconButton></Tooltip>
        {msg && (
          <>
            {kind === "spam" ? (
              <Tooltip title="Not spam"><IconButton onClick={() => onAct("notspam")}><RestoreIcon /></IconButton></Tooltip>
            ) : kind === "trash" ? (
              <Tooltip title="Move to Inbox"><IconButton onClick={() => onAct("restore")}><RestoreIcon /></IconButton></Tooltip>
            ) : (
              <>
                <Tooltip title="Archive (e)"><IconButton onClick={() => onAct("archive")} aria-label="Archive"><ArchiveIcon /></IconButton></Tooltip>
                <Tooltip title="Report spam (!)"><IconButton onClick={() => onAct("spam")} aria-label="Report spam"><SpamIcon /></IconButton></Tooltip>
              </>
            )}
            {["trash", "spam"].includes(kind) ? (
              <Tooltip title="Delete forever"><IconButton onClick={() => onAct("delete_forever")} aria-label="Delete forever"><DeleteForeverIcon /></IconButton></Tooltip>
            ) : (
              <Tooltip title="Delete (#)"><IconButton onClick={() => onAct("trash")} aria-label="Delete"><DeleteIcon /></IconButton></Tooltip>
            )}
            <Divider orientation="vertical" flexItem sx={{ mx: 0.5 }} />
            <Tooltip title="Mark as unread (Shift+U)"><IconButton onClick={() => onAct("unread")} aria-label="Mark as unread"><MarkUnreadIcon /></IconButton></Tooltip>
            {conv?.snoozed_seconds != null ? (
              <Tooltip title="Unsnooze"><IconButton onClick={onUnsnooze} aria-label="Unsnooze"><SnoozeIcon color="warning" /></IconButton></Tooltip>
            ) : (
              <Tooltip title="Snooze (b)"><IconButton onClick={(e) => onSnooze(e.currentTarget)} aria-label="Snooze"><SnoozeIcon /></IconButton></Tooltip>
            )}
            {moveMenu}
            <Tooltip title="More"><IconButton onClick={(e) => setMoreEl(e.currentTarget)} aria-label="More"><MoreIcon /></IconButton></Tooltip>
            <Box sx={{ flex: 1 }} />
            {nav && nav.total > 1 && (
              <>
                <Typography sx={{ fontSize: 12.5, color: t.sub, whiteSpace: "nowrap", px: 0.5, display: { xs: "none", sm: "block" } }}>{nav.pos} of {nav.total}</Typography>
                <Tooltip title="Newer (k)"><span><IconButton size="small" disabled={!nav.prev} onClick={nav.prev} aria-label="Newer conversation"><ChevronLeftIcon /></IconButton></span></Tooltip>
                <Tooltip title="Older (j)"><span><IconButton size="small" disabled={!nav.next} onClick={nav.next} aria-label="Older conversation"><ChevronRightIcon /></IconButton></span></Tooltip>
              </>
            )}
          </>
        )}
      </Box>
      {loading && <LinearProgress sx={{ height: 2 }} />}
      <Box sx={{ flex: 1, minHeight: 0, overflow: "auto", px: compact ? 1.5 : 3, py: 1.5 }}>
        {error && <Alert severity="error">{error}</Alert>}
        {!msg && loading && <Box sx={{ display: "grid", placeItems: "center", py: 6 }}><CircularProgress size={26} /></Box>}
        {msg && (
          <>
            <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap", mb: 1 }}>
              <Typography sx={{ fontSize: compact ? 19 : 22, fontWeight: 400, color: t.text, overflowWrap: "anywhere" }}>{msg.subject}</Typography>
              <Tooltip title={important ? "Important — click to unmark" : "Not important — click to mark"}>
                <IconButton size="small" onClick={() => onAct(important ? "unimportant" : "important")} aria-label="Toggle important">
                  {important ? <ImportantIcon sx={{ color: "#f4b400" }} /> : <ImportantOutlineIcon sx={{ color: t.faint }} />}
                </IconButton>
              </Tooltip>
              {kind !== "inbox" && thread.some((m) => m.in_inbox) && <Chip size="small" label="Inbox" onDelete={() => onAct("unlabel", "INBOX")} />}
              {labels.map((l) => (
                <Chip key={l} size="small" label={l} onDelete={() => onAct("unlabel", folder.labelIdByName?.(l) || l)}
                  sx={{ bgcolor: folder.labelColor?.(l) ? `${folder.labelColor(l)}33` : t.accentSoft, color: t.text }} />
              ))}
              {data.muted && <Chip size="small" icon={<MuteIcon />} label="Muted" onDelete={() => onMute(false)} />}
              {conv?.snoozed_seconds != null && <Chip size="small" icon={<SnoozeIcon />} label={`Snoozed until ${new Date(Date.now() + conv.snoozed_seconds * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" })}`} />}
              <Box sx={{ flex: 1 }} />
              {unsub && <Button size="small" onClick={unsubscribe} sx={{ textTransform: "none" }}>Unsubscribe</Button>}
            </Box>
            {visible.map((i, pos) => (
              <React.Fragment key={`${thread[i].folder}-${thread[i].uid}-${i}`}>
                {collapsed && pos === 1 && (
                  <Box sx={{ position: "relative", my: 1, textAlign: "center" }}>
                    <Divider />
                    <Chip icon={<UnfoldIcon />} label={`${thread.length - 3} older message${thread.length - 3 > 1 ? "s" : ""}`} onClick={() => setShowAll(true)}
                      sx={{ position: "relative", top: -13, bgcolor: t.card, border: `1px solid ${t.border}` }} />
                  </Box>
                )}
                <ThreadMessage m={thread[i]} t={t} expanded={isOpen(thread[i], i)} settings={settings} account={account}
                  blocked={data.blocked || []}
                  onToggle={() => setOpen((p) => ({ ...p, [i]: !isOpen(thread[i], i) }))}
                  onReply={reply} onMsgAct={onMsgAct} onFilterLike={onFilterLike} onBlock={onBlock}
                  onStar={(m) => onMsgAct(m, m.starred ? "unstar" : "star")} />
              </React.Fragment>
            ))}
            {inline ? (
              <Composer t={t} initial={inline} account={account} inline notify={notify}
                onClose={() => setInline(null)} onSent={onSent} onSaved={onSaved}
                onPopOut={(c) => { setInline(null); onPopOut({ ...c, key: `pop-${Date.now()}` }); }} />
            ) : thread.length > 0 && (
              <Box sx={{ display: "flex", gap: 1, flexWrap: "wrap", py: 2 }}>
                <Button variant="outlined" startIcon={<ReplyIcon />} onClick={() => reply(thread[last], "reply")} sx={{ borderRadius: 5 }}>Reply</Button>
                <Button variant="outlined" startIcon={<ReplyAllIcon />} onClick={() => reply(thread[last], "replyAll")} sx={{ borderRadius: 5 }}>Reply all</Button>
                <Button variant="outlined" startIcon={<ForwardIcon />} onClick={() => reply(thread[last], "forward")} sx={{ borderRadius: 5 }}>Forward</Button>
              </Box>
            )}
          </>
        )}
      </Box>
      <Menu anchorEl={moreEl} open={Boolean(moreEl)} onClose={() => setMoreEl(null)}>
        <MenuItem onClick={() => { setMoreEl(null); onAct(important ? "unimportant" : "important"); }}>
          <ListItemIcon>{important ? <ImportantOutlineIcon fontSize="small" /> : <ImportantIcon fontSize="small" />}</ListItemIcon>
          {important ? "Mark as not important" : "Mark as important"}
        </MenuItem>
        <MenuItem onClick={() => { setMoreEl(null); onAct(starredAny ? "unstar" : "star"); }}>
          <ListItemIcon>{starredAny ? <StarBorderIcon fontSize="small" /> : <StarIcon fontSize="small" />}</ListItemIcon>
          {starredAny ? "Remove star" : "Add star"}
        </MenuItem>
        <MenuItem onClick={() => { setMoreEl(null); onFilterLike(thread[last]); }}><ListItemIcon><FilterIcon fontSize="small" /></ListItemIcon>Filter messages like these</MenuItem>
        <MenuItem onClick={() => { setMoreEl(null); onMute(!data?.muted); }}>
          <ListItemIcon>{data?.muted ? <UnmuteIcon fontSize="small" /> : <MuteIcon fontSize="small" />}</ListItemIcon>{data?.muted ? "Unmute" : "Mute"}
        </MenuItem>
        <MenuItem onClick={() => { setMoreEl(null); thread.forEach((m) => printMessage(m)); }}><ListItemIcon><PrintIcon fontSize="small" /></ListItemIcon>Print all</MenuItem>
      </Menu>
    </Box>
  );
}

