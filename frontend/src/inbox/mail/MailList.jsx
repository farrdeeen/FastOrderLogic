// src/inbox/mail/MailList.jsx — Gmail's conversation list: category tabs, the
// select menu + bulk toolbar, "select all N" banner, rows with sender(s)+count,
// labels, subject — snippet, attachment chips, hover actions, drag to a label,
// swipe to archive on touch, three densities.
import React, { useRef, useState } from "react";
import {
  Alert, Avatar, Box, Button, Checkbox, Chip, CircularProgress, Divider, IconButton, LinearProgress, ListItemIcon,
  Menu, MenuItem, Tooltip, Typography,
} from "@mui/material";
import {
  AccessTime as SnoozeIcon, Archive as ArchiveIcon, ArrowDropDown as ArrowDropDownIcon,
  AttachFile as AttachFileIcon, ChevronLeft as ChevronLeftIcon, ChevronRight as ChevronRightIcon,
  Delete as DeleteIcon, DeleteForever as DeleteForeverIcon, Forum as ForumIcon, Inbox as InboxIcon,
  Info as InfoIcon, LabelImportant as ImportantIcon, LabelImportantOutlined as ImportantOutlineIcon,
  LocalOffer as OfferIcon, MarkEmailRead as MarkReadIcon, MarkEmailUnread as MarkUnreadIcon, MoreVert as MoreIcon,
  People as PeopleIcon, Refresh as RefreshIcon, Report as SpamIcon, RestoreFromTrash as RestoreIcon,
  Star as StarIcon, StarBorder as StarBorderIcon, NotificationsOff as MuteIcon, PictureAsPdf as PdfIcon,
} from "@mui/icons-material";
import { hue, initials, shortDate } from "../inboxUtils";
import { CATEGORY_TABS } from "./mailUtils";

const TAB_ICON = { primary: InboxIcon, promotions: OfferIcon, social: PeopleIcon, updates: InfoIcon, forums: ForumIcon };
const ROW_H = { compact: 32, default: 40, comfortable: 48 };

const peopleText = (row, folderKind) => {
  if (folderKind === "sent" || folderKind === "drafts" || folderKind === "scheduled") {
    return `To: ${(row.to || []).map((a) => a.name || a.email).join(", ") || "(no recipients)"}`;
  }
  const ps = row.participants?.length ? row.participants : [{ name: row.from?.name || row.from?.email, unread: row.unread }];
  if (ps.length === 1) return ps[0].name;
  if (ps.length === 2) return ps.map((p) => p.name.split(" ")[0]).join(", ");
  return `${ps[0].name.split(" ")[0]} .. ${ps.slice(-2).map((p) => p.name.split(" ")[0]).join(", ")}`;
};

const snoozeText = (secs) => {
  const d = new Date(Date.now() + secs * 1000);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
};

function Row({ row, t, folder, sel, cursor, compact, canDrag, density, onToggle, onOpen, onAct, onSnooze, onDragStart, labelColor }) {
  const [dx, setDx] = useState(0);
  const touch = useRef(null);
  const strong = row.unread ? 700 : 400;
  const who = peopleText(row, folder.kind);
  const archiveAction = folder.kind === "trash" || folder.kind === "spam" ? "restore" : "archive";
  const dateText = row.snoozed_seconds != null ? snoozeText(row.snoozed_seconds) : shortDate(row.date);
  const subjectBlock = (
    <>
      {row.draft && <Box component="span" sx={{ color: t.danger, mr: 0.75 }}>Draft</Box>}
      {row.muted && <MuteIcon sx={{ fontSize: 14, mr: 0.5, verticalAlign: "-2px", color: t.sub }} />}
      <Box component="span" sx={{ fontWeight: strong, color: row.unread ? t.text : t.sub }}>{row.subject}</Box>
      {row.snippet && <Box component="span" sx={{ color: t.sub, fontWeight: 400 }}> — {row.snippet}</Box>}
    </>
  );
  const labelChips = (n) => (
    <>
      {folder.kind !== "inbox" && row.in_inbox && <Chip size="small" label="Inbox" sx={{ height: 18, fontSize: 11, mr: 0.5, flexShrink: 0 }} />}
      {row.labels.slice(0, n).map((l) => (
        <Chip key={l} size="small" label={l.split("/").pop()} sx={{ height: 18, fontSize: 11, mr: 0.5, flexShrink: 0, maxWidth: 120,
          bgcolor: labelColor(l) ? `${labelColor(l)}40` : t.accentSoft, color: t.text }} />
      ))}
    </>
  );
  const hover = (
    <Box className="row-hover" sx={{ display: "none", alignItems: "center", flexShrink: 0 }} onClick={(e) => e.stopPropagation()}>
      <Tooltip title={archiveAction === "archive" ? "Archive" : "Move to Inbox"}>
        <IconButton size="small" onClick={() => onAct([row], archiveAction)}>{archiveAction === "archive" ? <ArchiveIcon fontSize="small" /> : <RestoreIcon fontSize="small" />}</IconButton>
      </Tooltip>
      <Tooltip title={["trash", "spam"].includes(folder.kind) ? "Delete forever" : "Delete"}>
        <IconButton size="small" onClick={() => onAct([row], ["trash", "spam"].includes(folder.kind) ? "delete_forever" : "trash")}><DeleteIcon fontSize="small" /></IconButton>
      </Tooltip>
      <Tooltip title={row.unread ? "Mark as read" : "Mark as unread"}>
        <IconButton size="small" onClick={() => onAct([row], row.unread ? "read" : "unread")}>{row.unread ? <MarkReadIcon fontSize="small" /> : <MarkUnreadIcon fontSize="small" />}</IconButton>
      </Tooltip>
      <Tooltip title="Snooze"><IconButton size="small" onClick={(e) => onSnooze(e.currentTarget, [row])}><SnoozeIcon fontSize="small" /></IconButton></Tooltip>
    </Box>
  );

  return (
    <Box sx={{ position: "relative", overflow: "hidden" }}>
      {dx !== 0 && (
        <Box sx={{ position: "absolute", inset: 0, bgcolor: "#188038", display: "flex", alignItems: "center",
          justifyContent: dx > 0 ? "flex-start" : "flex-end", px: 3, color: "#fff" }}>
          <ArchiveIcon />
        </Box>
      )}
      <Box
        data-row-key={row.key}
        draggable={canDrag}
        onDragStart={(e) => onDragStart(e, row)}
        onClick={() => onOpen(row)}
        onTouchStart={(e) => { touch.current = { x: e.touches[0].clientX, y: e.touches[0].clientY, lock: null }; }}
        onTouchMove={(e) => {
          const s = touch.current;
          if (!s) return;
          const ddx = e.touches[0].clientX - s.x;
          const ddy = e.touches[0].clientY - s.y;
          if (s.lock == null && (Math.abs(ddx) > 10 || Math.abs(ddy) > 10)) s.lock = Math.abs(ddx) > Math.abs(ddy) ? "x" : "y";
          if (s.lock === "x") setDx(ddx);
        }}
        onTouchEnd={() => {
          if (Math.abs(dx) > 110) onAct([row], archiveAction);
          setDx(0);
          touch.current = null;
        }}
        sx={{
          position: "relative", display: "flex", alignItems: compact ? "flex-start" : "center", gap: 0.25, pr: 1.5, pl: 0.5,
          py: compact ? 1 : 0, minHeight: compact ? 72 : ROW_H[density] || 40, cursor: "pointer",
          borderBottom: `1px solid ${t.border}`, transform: dx ? `translateX(${dx}px)` : "none",
          transition: dx ? "none" : "transform .2s",
          bgcolor: sel ? t.accentSoft : row.unread ? t.card : t.cardAlt,
          boxShadow: cursor ? `inset 4px 0 0 ${t.accent}` : "none",
          "&:hover": { boxShadow: `inset 1px 0 0 ${t.border}, inset -1px 0 0 ${t.border}, 0 1px 3px rgba(60,64,67,.3)`, zIndex: 1 },
          "@media (hover: hover)": { "&:hover .row-hover": { display: "flex" }, "&:hover .row-date": { display: "none" } },
        }}
      >
        {compact ? (
          <>
            <Box onClick={(e) => { e.stopPropagation(); onToggle(row); }} sx={{ p: 0.75, pt: 0.5 }}>
              <Avatar sx={{ width: 38, height: 38, fontSize: 14, bgcolor: sel ? t.accent : `hsl(${hue(row.from?.email)} 50% 45%)` }}>
                {sel ? "✓" : initials(row.from?.name || row.from?.email)}
              </Avatar>
            </Box>
            <Box sx={{ flex: 1, minWidth: 0, pt: 0.5 }}>
              <Box sx={{ display: "flex", gap: 1, alignItems: "baseline" }}>
                <Typography noWrap sx={{ flex: 1, fontSize: 14.5, fontWeight: strong, color: t.text }}>
                  {who}{row.count > 1 && <Box component="span" sx={{ color: t.sub, fontWeight: 400, ml: 0.5, fontSize: 12.5 }}>{row.count}</Box>}
                </Typography>
                <Typography sx={{ fontSize: 12, fontWeight: strong, color: row.snoozed_seconds != null ? t.warn : row.unread ? t.text : t.sub, flexShrink: 0 }}>{dateText}</Typography>
              </Box>
              <Typography noWrap sx={{ fontSize: 13.5 }}>
                {row.important && <ImportantIcon sx={{ fontSize: 14, color: "#f4b400", verticalAlign: "-2px", mr: 0.25 }} />}
                {row.draft && <Box component="span" sx={{ color: t.danger, mr: 0.75 }}>Draft</Box>}
                <Box component="span" sx={{ fontWeight: strong, color: row.unread ? t.text : t.sub }}>{row.subject}</Box>
              </Typography>
              <Box sx={{ display: "flex", alignItems: "center", gap: 0.5 }}>
                <Typography noWrap sx={{ flex: 1, fontSize: 13, color: t.sub }}>{row.snippet}</Typography>
                <IconButton size="small" sx={{ p: 0.25 }} aria-label={row.starred ? "Unstar" : "Star"} onClick={(e) => { e.stopPropagation(); onAct([row], row.starred ? "unstar" : "star"); }}>
                  {row.starred ? <StarIcon sx={{ fontSize: 20, color: "#f4b400" }} /> : <StarBorderIcon sx={{ fontSize: 20, color: t.faint }} />}
                </IconButton>
              </Box>
              {(row.labels.length > 0 || row.has_attachments) && (
                <Box sx={{ display: "flex", alignItems: "center", mt: 0.25, overflow: "hidden" }}>
                  {labelChips(2)}
                  {row.has_attachments && <AttachFileIcon sx={{ fontSize: 15, color: t.sub }} />}
                </Box>
              )}
            </Box>
          </>
        ) : (
          <>
            <Checkbox size="small" checked={sel} onClick={(e) => e.stopPropagation()} onChange={() => onToggle(row)}
              inputProps={{ "aria-label": `Select ${row.subject}` }} sx={{ p: 0.75 }} />
            <IconButton size="small" aria-label={row.starred ? "Unstar" : "Star"} onClick={(e) => { e.stopPropagation(); onAct([row], row.starred ? "unstar" : "star"); }}>
              {row.starred ? <StarIcon sx={{ fontSize: 19, color: "#f4b400" }} /> : <StarBorderIcon sx={{ fontSize: 19, color: t.faint }} />}
            </IconButton>
            <IconButton size="small" aria-label={row.important ? "Mark not important" : "Mark important"} onClick={(e) => { e.stopPropagation(); onAct([row], row.important ? "unimportant" : "important"); }}>
              {row.important ? <ImportantIcon sx={{ fontSize: 19, color: "#f4b400" }} /> : <ImportantOutlineIcon sx={{ fontSize: 19, color: t.faint }} />}
            </IconButton>
            <Box sx={{ width: { md: 170, lg: 200 }, flexShrink: 0, minWidth: 0, pl: 0.5, display: "flex", alignItems: "baseline" }}>
              <Typography noWrap sx={{ fontSize: 14, fontWeight: strong, color: t.text }}>{who}</Typography>
              {row.count > 1 && <Typography sx={{ fontSize: 12, color: t.sub, ml: 0.5, flexShrink: 0 }}>{row.count}</Typography>}
            </Box>
            <Box sx={{ flex: 1, minWidth: 0, py: density === "default" && row.attachments?.length ? 0.75 : 0 }}>
              <Box sx={{ display: "flex", alignItems: "center", minWidth: 0 }}>
                {labelChips(3)}
                <Typography noWrap sx={{ fontSize: 14, minWidth: 0 }}>{subjectBlock}</Typography>
              </Box>
              {density === "default" && row.attachments?.length > 0 && (
                <Box sx={{ display: "flex", gap: 0.75, mt: 0.5, overflow: "hidden" }}>
                  {row.attachments.map((a) => (
                    <Chip key={a} size="small" variant="outlined" icon={/\.pdf$/i.test(a) ? <PdfIcon sx={{ color: "#ea4335 !important" }} /> : <AttachFileIcon />}
                      label={a} sx={{ maxWidth: 180, height: 24, fontSize: 12, borderRadius: 4 }} />
                  ))}
                </Box>
              )}
            </Box>
            {row.has_attachments && !(density === "default" && row.attachments?.length) && <AttachFileIcon sx={{ fontSize: 16, color: t.sub, mx: 0.75 }} />}
            <Typography className="row-date" sx={{ width: 76, textAlign: "right", flexShrink: 0, fontSize: 12.5, fontWeight: strong,
              color: row.snoozed_seconds != null ? t.warn : row.unread ? t.text : t.sub }}>{dateText}</Typography>
            {hover}
          </>
        )}
      </Box>
    </Box>
  );
}

export default function MailList({
  t, rows, loading, error, setError, folder, settings, compact, selected, setSelected, total, approx, page, pageSize, setPage,
  selectAll, setSelectAll, category, setCategory, showTabs, q, onRefresh, onOpen, onAct, onSnooze, onDragStart,
  moveMenuButtons, labelColor, cursor, onEmpty, onMarkAllRead, status, canDrag,
}) {
  const [selMenu, setSelMenu] = useState(null);
  const [moreEl, setMoreEl] = useState(null);
  const allSel = rows.length > 0 && rows.every((r) => selected.has(r.key));
  const someSel = selected.size > 0;
  const selRows = rows.filter((r) => selected.has(r.key));
  const from = total ? page * pageSize + 1 : 0;
  const to = Math.min(total, from + rows.length - 1);
  const choose = (pred) => { setSelected(new Set(rows.filter(pred).map((r) => r.key))); setSelectAll(false); setSelMenu(null); };
  const target = { rows: selRows, all: selectAll };
  const kind = folder.kind;

  return (
    <>
      <Box sx={{ display: "flex", alignItems: "center", gap: 0.25, px: 1, minHeight: 48, borderBottom: `1px solid ${t.border}`, flexShrink: 0, overflowX: "auto" }}>
        <Box sx={{ display: "flex", alignItems: "center" }}>
          <Checkbox size="small" checked={allSel} indeterminate={someSel && !allSel} inputProps={{ "aria-label": "Select all" }}
            onChange={() => { setSelected(allSel ? new Set() : new Set(rows.map((r) => r.key))); setSelectAll(false); }} />
          <IconButton size="small" sx={{ ml: -1, p: 0.25 }} onClick={(e) => setSelMenu(e.currentTarget)} aria-label="Select options"><ArrowDropDownIcon fontSize="small" /></IconButton>
        </Box>
        {someSel ? (
          <>
            {kind === "spam" ? (
              <Tooltip title="Not spam"><IconButton onClick={() => onAct(target, "notspam")}><RestoreIcon /></IconButton></Tooltip>
            ) : kind === "trash" ? (
              <Tooltip title="Move to Inbox"><IconButton onClick={() => onAct(target, "restore")}><RestoreIcon /></IconButton></Tooltip>
            ) : (
              <>
                <Tooltip title="Archive"><IconButton onClick={() => onAct(target, "archive")} aria-label="Archive selected"><ArchiveIcon /></IconButton></Tooltip>
                <Tooltip title="Report spam"><IconButton onClick={() => onAct(target, "spam")} aria-label="Report spam"><SpamIcon /></IconButton></Tooltip>
              </>
            )}
            {["trash", "spam", "drafts"].includes(kind) ? (
              <Tooltip title={kind === "drafts" ? "Discard drafts" : "Delete forever"}><IconButton onClick={() => {
                if (window.confirm(`Delete ${selectAll ? "all matching" : selRows.length} conversation(s) forever? This can't be undone.`)) onAct(target, "delete_forever");
              }}><DeleteForeverIcon /></IconButton></Tooltip>
            ) : (
              <Tooltip title="Delete"><IconButton onClick={() => onAct(target, "trash")} aria-label="Delete selected"><DeleteIcon /></IconButton></Tooltip>
            )}
            <Divider orientation="vertical" flexItem sx={{ mx: 0.5 }} />
            {selRows.some((r) => r.unread) || selectAll ? (
              <Tooltip title="Mark as read"><IconButton onClick={() => onAct(target, "read")} aria-label="Mark as read"><MarkReadIcon /></IconButton></Tooltip>
            ) : (
              <Tooltip title="Mark as unread"><IconButton onClick={() => onAct(target, "unread")} aria-label="Mark as unread"><MarkUnreadIcon /></IconButton></Tooltip>
            )}
            {!selectAll && <Tooltip title="Snooze"><IconButton onClick={(e) => onSnooze(e.currentTarget, selRows)} aria-label="Snooze"><SnoozeIcon /></IconButton></Tooltip>}
            {moveMenuButtons}
            <Tooltip title="More"><IconButton onClick={(e) => setMoreEl(e.currentTarget)} aria-label="More"><MoreIcon /></IconButton></Tooltip>
          </>
        ) : (
          <>
            <Tooltip title="Refresh"><IconButton onClick={onRefresh} aria-label="Refresh"><RefreshIcon /></IconButton></Tooltip>
            <Tooltip title="More"><IconButton onClick={(e) => setMoreEl(e.currentTarget)} aria-label="More"><MoreIcon /></IconButton></Tooltip>
          </>
        )}
        <Box sx={{ flex: 1 }} />
        <Typography sx={{ fontSize: 12.5, color: t.sub, whiteSpace: "nowrap", px: 0.5 }}>
          {total ? `${from.toLocaleString()}–${to.toLocaleString()} of ${approx ? "many" : total.toLocaleString()}` : ""}
        </Typography>
        <Tooltip title="Newer"><span><IconButton size="small" disabled={page === 0} onClick={() => setPage(page - 1)} aria-label="Newer"><ChevronLeftIcon /></IconButton></span></Tooltip>
        <Tooltip title="Older"><span><IconButton size="small" disabled={!approx && to >= total} onClick={() => setPage(page + 1)} aria-label="Older"><ChevronRightIcon /></IconButton></span></Tooltip>
      </Box>

      {showTabs && (
        <Box sx={{ display: "flex", borderBottom: `1px solid ${t.border}`, flexShrink: 0, overflowX: "auto", scrollbarWidth: "none", "&::-webkit-scrollbar": { display: "none" } }}>
          {CATEGORY_TABS.map((c) => {
            const active = (category || "primary") === c.id;
            const Icon = TAB_ICON[c.id];
            return (
              <Box key={c.id} role="tab" aria-selected={active} tabIndex={0} onClick={() => setCategory(c.id)} onKeyDown={(e) => e.key === "Enter" && setCategory(c.id)}
                sx={{ display: "flex", alignItems: "center", gap: 1, px: 2, height: 48, flex: compact ? "0 0 auto" : "1 1 0", minWidth: 0, maxWidth: 240, cursor: "pointer",
                  color: active ? t.accent : t.sub, borderBottom: `3px solid ${active ? t.accent : "transparent"}`, "&:hover": { bgcolor: t.cardAlt } }}>
                <Icon sx={{ fontSize: 20 }} />
                <Typography noWrap sx={{ fontSize: 14, fontWeight: 650, color: "inherit", display: compact && !active ? "none" : "block" }}>{c.label}</Typography>
              </Box>
            );
          })}
        </Box>
      )}

      {loading && <LinearProgress sx={{ height: 2, flexShrink: 0 }} />}
      {error && <Alert severity="error" sx={{ m: 1 }} onClose={() => setError("")}>{error}</Alert>}
      {(kind === "trash" || kind === "spam") && rows.length > 0 && !q && (
        <Box sx={{ display: "flex", alignItems: "center", justifyContent: "center", gap: 1, px: 2, py: 1, fontSize: 13, color: t.sub, borderBottom: `1px solid ${t.border}`, flexWrap: "wrap", textAlign: "center" }}>
          {kind === "trash" ? "Messages that have been in Trash more than 30 days will be deleted automatically." : "Messages that have been in Spam more than 30 days will be deleted automatically."}
          <Button size="small" onClick={onEmpty}>{kind === "trash" ? "Empty Trash now" : "Delete all spam messages now"}</Button>
        </Box>
      )}
      {allSel && total > rows.length && (
        <Box sx={{ px: 2, py: 0.75, fontSize: 13, textAlign: "center", bgcolor: t.cardAlt, borderBottom: `1px solid ${t.border}`, color: t.text }}>
          {selectAll ? (
            <>All conversations in {folder.name}{q ? " matching this search" : ""} are selected. <Button size="small" onClick={() => { setSelectAll(false); setSelected(new Set()); }}>Clear selection</Button></>
          ) : (
            <>All {rows.length} conversations on this page are selected. <Button size="small" onClick={() => setSelectAll(true)}>Select all conversations in {folder.name}</Button></>
          )}
        </Box>
      )}
      {q && <Typography sx={{ px: 2, py: 0.75, fontSize: 12.5, color: t.sub, borderBottom: `1px solid ${t.border}`, flexShrink: 0 }}>Search results for “{q}”</Typography>}

      <Box sx={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
        {!loading && !rows.length && !error && (
          <Box sx={{ textAlign: "center", py: 8, color: t.sub, px: 2 }}>
            {status ? <Typography sx={{ fontSize: 14 }}>{q ? "No messages matched your search." : kind === "inbox" ? "Your Primary tab is empty." : `There are no conversations in ${folder.name}.`}</Typography> : <CircularProgress size={24} />}
          </Box>
        )}
        {rows.map((r, i) => (
          <Row key={r.key} row={r} t={t} folder={folder} sel={selected.has(r.key)} cursor={cursor === i} compact={compact} canDrag={canDrag}
            density={settings.density} labelColor={labelColor}
            onToggle={(row) => setSelected((s) => { const n = new Set(s); n.has(row.key) ? n.delete(row.key) : n.add(row.key); return n; })}
            onOpen={onOpen} onAct={(rs, a, tg) => onAct({ rows: rs, all: false }, a, tg)} onSnooze={onSnooze} onDragStart={onDragStart} />
        ))}
      </Box>

      <Menu anchorEl={selMenu} open={Boolean(selMenu)} onClose={() => setSelMenu(null)}>
        <MenuItem onClick={() => choose(() => true)}>All</MenuItem>
        <MenuItem onClick={() => choose(() => false)}>None</MenuItem>
        <MenuItem onClick={() => choose((r) => !r.unread)}>Read</MenuItem>
        <MenuItem onClick={() => choose((r) => r.unread)}>Unread</MenuItem>
        <MenuItem onClick={() => choose((r) => r.starred)}>Starred</MenuItem>
        <MenuItem onClick={() => choose((r) => !r.starred)}>Unstarred</MenuItem>
      </Menu>
      <Menu anchorEl={moreEl} open={Boolean(moreEl)} onClose={() => setMoreEl(null)}>
        {someSel ? [
          <MenuItem key="imp" onClick={() => { setMoreEl(null); onAct(target, "important"); }}><ListItemIcon><ImportantIcon fontSize="small" /></ListItemIcon>Mark as important</MenuItem>,
          <MenuItem key="unimp" onClick={() => { setMoreEl(null); onAct(target, "unimportant"); }}><ListItemIcon><ImportantOutlineIcon fontSize="small" /></ListItemIcon>Mark as not important</MenuItem>,
          <MenuItem key="star" onClick={() => { setMoreEl(null); onAct(target, "star"); }}><ListItemIcon><StarIcon fontSize="small" /></ListItemIcon>Add star</MenuItem>,
          <MenuItem key="unstar" onClick={() => { setMoreEl(null); onAct(target, "unstar"); }}><ListItemIcon><StarBorderIcon fontSize="small" /></ListItemIcon>Remove star</MenuItem>,
          <MenuItem key="mute" disabled={selectAll} onClick={() => { setMoreEl(null); onAct(target, "mute"); }}><ListItemIcon><MuteIcon fontSize="small" /></ListItemIcon>Mute</MenuItem>,
        ] : (
          <MenuItem onClick={() => { setMoreEl(null); onMarkAllRead(); }}><ListItemIcon><MarkReadIcon fontSize="small" /></ListItemIcon>Mark all as read</MenuItem>
        )}
      </Menu>
    </>
  );
}
