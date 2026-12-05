// src/inbox/mail/Composer.jsx — Gmail's compose window: recipient chips with
// autocomplete, rich text, attachments (picked, dropped, pasted images, or kept
// from the forwarded original), draft autosave, Send with Undo, Schedule send,
// minimise / full screen, and an inline variant for replies inside a thread.
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert, Box, Button, ButtonGroup, Chip, CircularProgress, Divider, IconButton, InputBase, Menu, MenuItem,
  Paper, Tooltip, Typography,
} from "@mui/material";
import {
  ArrowDropDown as ArrowDropDownIcon, AttachFile as AttachFileIcon, Close as CloseIcon,
  CloseFullscreen as ExitFullIcon, Delete as DeleteIcon, FormatAlignCenter, FormatAlignLeft, FormatAlignRight,
  FormatBold, FormatClear, FormatColorFill, FormatColorText, FormatIndentDecrease, FormatIndentIncrease,
  FormatItalic, FormatListBulleted, FormatListNumbered, FormatQuote, FormatSize, FormatUnderlined,
  InsertLink, LinkOff, Minimize as MinimizeIcon, OpenInFull as FullIcon, OpenInNew as PopOutIcon,
  Redo as RedoIcon, ScheduleSend as ScheduleSendIcon, StrikethroughS, TextFormat as TextFormatIcon,
  Undo as UndoIcon,
} from "@mui/icons-material";
import { errText, mailAction, mailContacts, mailSaveDraft, mailSend } from "../inboxApi";
import { fmtBytes } from "../inboxUtils";
import { WhenMenu } from "./mailCommon";
import { schedulePresets, secondsUntil } from "./mailUtils";

const COLORS = ["#000000", "#444444", "#666666", "#999999", "#cc0000", "#e69138", "#f1c232", "#6aa84f",
  "#45818e", "#3d85c6", "#674ea7", "#a64d79", "#ffffff", "#ea9999", "#ffe599", "#b6d7a8", "#9fc5e8", "#b4a7d6"];

// ── recipients ────────────────────────────────────────────────────────────────
const splitAddrs = (s) => (s || "").match(/(?:[^,"<]|"[^"]*"|<[^>]*>)+/g)?.map((x) => x.trim()).filter(Boolean) || [];
const validAddr = (s) => /[^@\s<>"]+@[^@\s<>"]+\.[^@\s<>"]+/.test(s);

function RecipientField({ label, value, onChange, t, autoFocus, trailing }) {
  const [chips, setChips] = useState(() => splitAddrs(value));
  const [text, setText] = useState("");
  const [sugg, setSugg] = useState([]);
  const [hi, setHi] = useState(0);
  const timer = useRef(null);
  const emit = (list, pending = text) => onChange([...list, pending.trim()].filter(Boolean).join(", "));

  useEffect(() => {
    clearTimeout(timer.current);
    const q = text.trim();
    if (q.length < 1) { setSugg([]); return undefined; }
    timer.current = setTimeout(() => mailContacts(q).then((r) => { setSugg(r); setHi(0); }).catch(() => setSugg([])), 180);
    return () => clearTimeout(timer.current);
  }, [text]);

  const commit = (val) => {
    const v = (val ?? text).trim().replace(/[,;]$/, "");
    if (!v) return;
    const next = [...chips, ...splitAddrs(v)];
    setChips(next);
    setText("");
    setSugg([]);
    emit(next, "");
  };
  const pickSugg = (s) => commit(s.name ? `${s.name} <${s.email}>` : s.email);
  const remove = (i) => { const next = chips.filter((_, j) => j !== i); setChips(next); emit(next); };

  return (
    <Box sx={{ position: "relative", display: "flex", alignItems: "center", flexWrap: "wrap", gap: 0.5, px: 1.5, py: 0.5, minHeight: 38, borderBottom: `1px solid ${t.border}` }}>
      <Typography sx={{ fontSize: 13.5, color: t.sub, mr: 0.5 }}>{label}</Typography>
      {chips.map((c, i) => (
        <Chip key={`${c}-${i}`} size="small" label={c.replace(/^"?([^"<]+)"?\s*<.*>$/, "$1").trim()} title={c}
          onDelete={() => remove(i)} color={validAddr(c) ? "default" : "error"} variant={validAddr(c) ? "filled" : "outlined"}
          sx={{ maxWidth: 240 }} />
      ))}
      <InputBase value={text} autoFocus={autoFocus} inputProps={{ "aria-label": label }}
        onChange={(e) => {
          const v = e.target.value;
          if (/[,;]$/.test(v)) commit(v);
          else { setText(v); onChange([...chips, v.trim()].filter(Boolean).join(", ")); }
        }}
        onKeyDown={(e) => {
          if (sugg.length && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            setHi((h) => (h + (e.key === "ArrowDown" ? 1 : -1) + sugg.length) % sugg.length);
          } else if ((e.key === "Enter" || e.key === "Tab") && (sugg.length || text.trim())) {
            if (sugg.length) { e.preventDefault(); pickSugg(sugg[hi]); } else if (e.key === "Enter") { e.preventDefault(); commit(); } else commit();
          } else if (e.key === "Backspace" && !text && chips.length) remove(chips.length - 1);
        }}
        onBlur={() => setTimeout(() => { if (text.trim()) commit(); setSugg([]); }, 150)}
        sx={{ flex: 1, minWidth: 120, fontSize: 14, color: t.text }} />
      {trailing}
      {sugg.length > 0 && (
        <Paper elevation={8} sx={{ position: "absolute", left: 40, top: "100%", zIndex: 20, minWidth: 280, maxWidth: "90%", py: 0.5, bgcolor: t.card }}>
          {sugg.map((s, i) => (
            <Box key={s.email} onMouseDown={(e) => { e.preventDefault(); pickSugg(s); }}
              sx={{ px: 1.5, py: 0.75, cursor: "pointer", bgcolor: i === hi ? t.accentSoft : "transparent" }}>
              <Typography sx={{ fontSize: 13.5, color: t.text }}>{s.name || s.email}</Typography>
              {s.name && <Typography sx={{ fontSize: 12, color: t.sub }}>{s.email}</Typography>}
            </Box>
          ))}
        </Paper>
      )}
    </Box>
  );
}

// ── rich text ─────────────────────────────────────────────────────────────────
function ToolBtn({ title, icon, onClick, active }) {
  return (
    <Tooltip title={title}>
      <IconButton size="small" aria-label={title} onMouseDown={(e) => e.preventDefault()} onClick={onClick}
        sx={{ borderRadius: 1, bgcolor: active ? "action.selected" : "transparent" }}>
        {React.createElement(icon, { sx: { fontSize: 19 } })}
      </IconButton>
    </Tooltip>
  );
}

export function RichEditor({ html, onChange, onFiles, t, minHeight, editorRef, placeholder, toolbar = true }) {
  const ref = useRef(null);
  const [menu, setMenu] = useState(null); // {el, kind}
  useEffect(() => {
    if (ref.current && ref.current.innerHTML !== html) ref.current.innerHTML = html || "";
    if (editorRef) editorRef.current = ref.current;
    // only on mount: the editor owns its DOM afterwards
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const exec = (cmd, val = null) => {
    ref.current?.focus();
    document.execCommand("styleWithCSS", false, true);
    document.execCommand(cmd, false, val);
    onChange(ref.current.innerHTML);
  };
  const link = () => {
    const url = window.prompt("Link URL (https://…)");
    if (!url) return;
    const safe = /^(https?:|mailto:|tel:)/i.test(url) ? url : `https://${url}`;
    const sel = window.getSelection();
    if (sel && sel.toString()) exec("createLink", safe);
    else exec("insertHTML", `<a href="${safe.replace(/"/g, "&quot;")}">${safe.replace(/</g, "&lt;")}</a>`);
  };
  const onPaste = (e) => {
    const files = Array.from(e.clipboardData?.files || []);
    const imgs = files.filter((f) => f.type.startsWith("image/"));
    if (!imgs.length) return;
    e.preventDefault();
    imgs.forEach((f) => {
      const r = new FileReader();
      r.onload = () => exec("insertImage", r.result);
      r.readAsDataURL(f);
    });
  };
  return (
    <Box sx={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}>
      <Box ref={ref} contentEditable suppressContentEditableWarning role="textbox" aria-multiline="true" aria-label="Message body"
        data-placeholder={placeholder || ""}
        onInput={() => onChange(ref.current.innerHTML)} onPaste={onPaste}
        onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) e.preventDefault(); }}
        onDrop={(e) => { const f = Array.from(e.dataTransfer.files || []); if (f.length) { e.preventDefault(); onFiles(f); } }}
        sx={{
          flex: 1, minHeight: minHeight || 0, overflowY: "auto", px: 1.5, py: 1, outline: "none", fontSize: 14,
          fontFamily: "Arial, Helvetica, sans-serif",
          lineHeight: 1.55, color: t.text, overflowWrap: "anywhere",
          "&:empty::before": { content: "attr(data-placeholder)", color: t.faint },
          "& img": { maxWidth: "100%" }, "& blockquote": { m: "0 0 0 .8ex", pl: "1ex", borderLeft: `1px solid ${t.borderStrong}` },
          "& a": { color: t.accent },
        }} />
      <Box onMouseDown={(e) => e.target.closest("button") && e.preventDefault()}
        sx={{ display: toolbar ? "flex" : "none", flexWrap: "wrap", alignItems: "center", gap: 0.25, px: 1, py: 0.5, borderTop: `1px solid ${t.border}` }}>
        <ToolBtn title="Undo (Ctrl+Z)" icon={UndoIcon} onClick={() => exec("undo")} />
        <ToolBtn title="Redo (Ctrl+Y)" icon={RedoIcon} onClick={() => exec("redo")} />
        <Divider orientation="vertical" flexItem sx={{ mx: 0.5 }} />
        <ToolBtn title="Size" icon={FormatSize} onClick={(e) => setMenu({ el: e.currentTarget, kind: "size" })} />
        <ToolBtn title="Bold (Ctrl+B)" icon={FormatBold} onClick={() => exec("bold")} />
        <ToolBtn title="Italic (Ctrl+I)" icon={FormatItalic} onClick={() => exec("italic")} />
        <ToolBtn title="Underline (Ctrl+U)" icon={FormatUnderlined} onClick={() => exec("underline")} />
        <ToolBtn title="Strikethrough" icon={StrikethroughS} onClick={() => exec("strikeThrough")} />
        <ToolBtn title="Text colour" icon={FormatColorText} onClick={(e) => setMenu({ el: e.currentTarget, kind: "foreColor" })} />
        <ToolBtn title="Highlight" icon={FormatColorFill} onClick={(e) => setMenu({ el: e.currentTarget, kind: "hiliteColor" })} />
        <Divider orientation="vertical" flexItem sx={{ mx: 0.5 }} />
        <ToolBtn title="Align left" icon={FormatAlignLeft} onClick={() => exec("justifyLeft")} />
        <ToolBtn title="Align centre" icon={FormatAlignCenter} onClick={() => exec("justifyCenter")} />
        <ToolBtn title="Align right" icon={FormatAlignRight} onClick={() => exec("justifyRight")} />
        <ToolBtn title="Numbered list" icon={FormatListNumbered} onClick={() => exec("insertOrderedList")} />
        <ToolBtn title="Bulleted list" icon={FormatListBulleted} onClick={() => exec("insertUnorderedList")} />
        <ToolBtn title="Indent less" icon={FormatIndentDecrease} onClick={() => exec("outdent")} />
        <ToolBtn title="Indent more" icon={FormatIndentIncrease} onClick={() => exec("indent")} />
        <ToolBtn title="Quote" icon={FormatQuote} onClick={() => exec("formatBlock", "blockquote")} />
        <Divider orientation="vertical" flexItem sx={{ mx: 0.5 }} />
        <ToolBtn title="Insert link (Ctrl+K)" icon={InsertLink} onClick={link} />
        <ToolBtn title="Remove link" icon={LinkOff} onClick={() => exec("unlink")} />
        <ToolBtn title="Remove formatting" icon={FormatClear} onClick={() => exec("removeFormat")} />
      </Box>
      <Menu anchorEl={menu?.el} open={Boolean(menu)} onClose={() => setMenu(null)}>
        {menu?.kind === "size"
          ? [["Small", 2], ["Normal", 3], ["Large", 5], ["Huge", 6]].map(([l, v]) => (
            <MenuItem key={l} onClick={() => { setMenu(null); exec("fontSize", v); }} sx={{ fontSize: { 2: 12, 3: 14, 5: 18, 6: 24 }[v] }}>{l}</MenuItem>
          ))
          : (
            <Box sx={{ display: "grid", gridTemplateColumns: "repeat(6, 22px)", gap: 0.5, p: 1 }}>
              {COLORS.map((c) => (
                <Box key={c} role="button" aria-label={c} onMouseDown={(e) => e.preventDefault()}
                  onClick={() => { const k = menu.kind; setMenu(null); exec(k, c); }}
                  sx={{ width: 22, height: 22, borderRadius: 0.5, bgcolor: c, border: "1px solid rgba(0,0,0,.2)", cursor: "pointer" }} />
              ))}
            </Box>
          )}
      </Menu>
    </Box>
  );
}

// ── the composer ──────────────────────────────────────────────────────────────
export default function Composer({
  t, initial, account, inline = false, fill = false, rightOffset = 16, onClose, onSent, onSaved, notify, onPopOut,
}) {
  const [c, setC] = useState(() => ({
    to: "", cc: "", bcc: "", subject: "", body_html: "", files: [], src_attachments: [], ...initial,
  }));
  const [showCc, setShowCc] = useState(Boolean(initial.cc || initial.bcc));
  const [showFmt, setShowFmt] = useState(true);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedAt, setSavedAt] = useState(null);
  const [err, setErr] = useState("");
  const [min, setMin] = useState(false);
  const [max, setMax] = useState(false);
  const [schedEl, setSchedEl] = useState(null);
  const fileRef = useRef(null);
  const latest = useRef(c);
  latest.current = c;
  const dirtyRef = useRef(false);
  const savingRef = useRef(false);

  const set = (k, v) => { dirtyRef.current = true; setC((p) => ({ ...p, [k]: v })); };
  const addFiles = (list) => { dirtyRef.current = true; setC((p) => ({ ...p, files: [...p.files, ...list] })); };
  const hasContent = (x) => Boolean(x.to || x.cc || x.bcc || x.subject || (x.body_html || "").replace(/<[^>]*>|&nbsp;|\s/g, "") || x.files.length);

  const saveDraft = useCallback(async () => {
    const x = latest.current;
    if (savingRef.current || !dirtyRef.current || !hasContent(x)) return null;
    savingRef.current = true;
    setSaving(true);
    dirtyRef.current = false;
    try {
      const r = await mailSaveDraft(x);
      // From now on the saved draft is where the attachments live: the next save
      // or the send copies them from it, so uploaded files are not sent twice.
      const saved = new Set(x.files);
      setC((p) => ({ ...p, draft_uid: r.uid, draft_folder: r.folder, src_folder: r.folder, src_uid: r.uid,
        src_attachments: r.attachments || [], files: p.files.filter((f) => !saved.has(f)) }));
      setSavedAt(new Date());
      onSaved?.();
      return r;
    } catch (e) {
      dirtyRef.current = true;
      setErr(errText(e, "Could not save the draft"));
      return null;
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }, [onSaved]);

  // Autosave, like Gmail: a few seconds after the last change.
  useEffect(() => {
    if (!dirtyRef.current) return undefined;
    const id = setTimeout(saveDraft, 4000);
    return () => clearTimeout(id);
  }, [c.to, c.cc, c.bcc, c.subject, c.body_html, c.files.length, saveDraft]);

  const doSend = async (scheduleAt) => {
    setBusy(true);
    setErr("");
    try {
      const payload = { ...latest.current };
      if (scheduleAt) payload.schedule_in = secondsUntil(scheduleAt);
      const r = await mailSend(payload);
      onSent?.(r, payload, scheduleAt);
      onClose(true);
    } catch (e) {
      setErr(errText(e, "Could not send"));
      setBusy(false);
    }
  };

  const close = async () => {
    if (dirtyRef.current && hasContent(latest.current)) {
      setBusy(true);
      await saveDraft();
      notify?.("Draft saved");
    }
    onClose(false);
  };

  const discard = async () => {
    const x = latest.current;
    if (x.draft_uid && x.draft_folder) {
      try { await mailAction(x.draft_folder, [x.draft_uid], "delete_forever"); } catch { /* already gone */ }
      onSaved?.();
    }
    notify?.("Draft discarded");
    onClose(false);
  };

  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !busy) { e.preventDefault(); doSend(); }
    };
    const el = document.getElementById(`composer-${initial.key}`);
    el?.addEventListener("keydown", onKey);
    return () => el?.removeEventListener("keydown", onKey);
  });

  const title = c.subject || (inline ? `Reply to ${c.to || ""}` : "New message");
  const header = (
    <Box onClick={() => min && setMin(false)}
      sx={{ display: "flex", alignItems: "center", gap: 0.5, px: 1.5, py: 0.6, bgcolor: inline ? "transparent" : t.cardAlt,
        borderBottom: min ? 0 : `1px solid ${t.border}`, cursor: min ? "pointer" : "default", flexShrink: 0 }}>
      <Typography sx={{ flex: 1, fontWeight: 650, fontSize: 14, color: t.text }} noWrap>{title}</Typography>
      {!inline && (
        <>
          <Tooltip title={min ? "Restore" : "Minimise"}><IconButton size="small" onClick={(e) => { e.stopPropagation(); setMin((v) => !v); setMax(false); }} aria-label="Minimise"><MinimizeIcon fontSize="small" /></IconButton></Tooltip>
          {!fill && <Tooltip title={max ? "Exit full screen" : "Full screen"}><IconButton size="small" onClick={(e) => { e.stopPropagation(); setMax((v) => !v); setMin(false); }} aria-label="Full screen">{max ? <ExitFullIcon fontSize="small" /> : <FullIcon fontSize="small" />}</IconButton></Tooltip>}
        </>
      )}
      {inline && onPopOut && <Tooltip title="Pop out reply"><IconButton size="small" onClick={() => onPopOut(latest.current)} aria-label="Pop out reply"><PopOutIcon fontSize="small" /></IconButton></Tooltip>}
      <Tooltip title="Save & close"><IconButton size="small" onClick={(e) => { e.stopPropagation(); close(); }} disabled={busy} aria-label="Save draft and close"><CloseIcon fontSize="small" /></IconButton></Tooltip>
    </Box>
  );

  const frame = inline
    ? { position: "relative", border: `1px solid ${t.borderStrong}`, borderRadius: 3, minHeight: 300, boxShadow: t.shadow, mt: 2 }
    : min
      ? { position: "absolute", right: rightOffset, bottom: 0, width: 280, borderRadius: "10px 10px 0 0" }
      : max
        ? { position: "absolute", inset: 24, borderRadius: 3 }
        : fill
          ? { position: "absolute", inset: 0, borderRadius: 0 }
          : { position: "absolute", right: rightOffset, bottom: 0, width: "min(560px, calc(100% - 32px))", height: "min(600px, calc(100% - 16px))", borderRadius: "10px 10px 0 0" };

  return (
    <>
      {max && <Box onClick={() => setMax(false)} sx={{ position: "absolute", inset: 0, zIndex: 8, bgcolor: "rgba(0,0,0,.45)" }} />}
      <Box id={`composer-${initial.key}`} role="dialog" aria-label={title}
        onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) e.preventDefault(); }}
        onDrop={(e) => { const f = Array.from(e.dataTransfer.files || []); if (f.length) { e.preventDefault(); addFiles(f); } }}
        sx={{ zIndex: inline ? 1 : 9, display: "flex", flexDirection: "column", bgcolor: t.card, border: inline ? undefined : `1px solid ${t.borderStrong}`,
          boxShadow: t.shadow, overflow: "hidden", ...frame }}>
        {header}
        {!min && (
          <>
            {(busy || saving) && <Box sx={{ height: 2, bgcolor: t.accent, opacity: 0.6, flexShrink: 0 }} />}
            {!inline && <Typography sx={{ px: 1.5, py: 0.75, fontSize: 13, color: t.sub, borderBottom: `1px solid ${t.border}` }}>From: {account}</Typography>}
            <RecipientField label="To" value={c.to} onChange={(v) => set("to", v)} t={t} autoFocus={!c.to}
              trailing={!showCc && <Button size="small" onClick={() => setShowCc(true)} sx={{ minWidth: 0, color: t.sub }}>Cc Bcc</Button>} />
            {showCc && <RecipientField label="Cc" value={c.cc} onChange={(v) => set("cc", v)} t={t} />}
            {showCc && <RecipientField label="Bcc" value={c.bcc} onChange={(v) => set("bcc", v)} t={t} />}
            {!inline && (
              <InputBase placeholder="Subject" value={c.subject} onChange={(e) => set("subject", e.target.value)}
                inputProps={{ "aria-label": "Subject" }} sx={{ fontSize: 14, color: t.text, px: 1.5, py: 0.9, borderBottom: `1px solid ${t.border}` }} />
            )}
            <Box sx={{ flex: 1, minHeight: inline ? 180 : 0, display: "flex", flexDirection: "column" }}>
              <RichEditor key={initial.key} html={c.body_html} onChange={(v) => set("body_html", v)} onFiles={addFiles} t={t}
                minHeight={inline ? 140 : 0} toolbar={showFmt} />
            </Box>
            {c.quoted_html && (
              <Box sx={{ px: 1.5, pb: 0.5 }}>
                <Chip size="small" label="Trimmed content (original message)" onDelete={() => set("quoted_html", "")} />
              </Box>
            )}
            {(c.files.length > 0 || c.src_attachments.length > 0) && (
              <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75, px: 1.5, pb: 1, maxHeight: 96, overflow: "auto" }}>
                {c.src_attachments.map((a, i) => (
                  <Chip key={`s${i}`} size="small" icon={<AttachFileIcon />} label={`${a.filename}${a.size ? ` · ${fmtBytes(a.size)}` : ""}`}
                    onDelete={() => { dirtyRef.current = true; setC((p) => ({ ...p, src_attachments: p.src_attachments.filter((_, j) => j !== i) })); }}
                    sx={{ maxWidth: 260 }} />
                ))}
                {c.files.map((f, i) => (
                  <Chip key={`f${i}`} size="small" icon={<AttachFileIcon />} label={`${f.name} · ${fmtBytes(f.size)}`}
                    onDelete={() => { dirtyRef.current = true; setC((p) => ({ ...p, files: p.files.filter((_, j) => j !== i) })); }}
                    sx={{ maxWidth: 260 }} />
                ))}
              </Box>
            )}
            {err && <Alert severity="error" sx={{ mx: 1.5, mb: 1 }} onClose={() => setErr("")}>{err}</Alert>}
            <Box sx={{ display: "flex", alignItems: "center", gap: 0.5, px: 1.5, py: 1, borderTop: `1px solid ${t.border}`, flexShrink: 0 }}>
              <ButtonGroup variant="contained" disableElevation disabled={busy} sx={{ borderRadius: 5, overflow: "hidden" }}>
                <Button onClick={() => doSend()} sx={{ px: 2.5 }}>{busy ? <CircularProgress size={18} color="inherit" /> : "Send"}</Button>
                <Button size="small" aria-label="Schedule send" onClick={(e) => setSchedEl(e.currentTarget)} sx={{ px: 0.5, minWidth: 0 }}>
                  <ArrowDropDownIcon />
                </Button>
              </ButtonGroup>
              <Tooltip title="Formatting options"><IconButton onClick={() => setShowFmt((v) => !v)} aria-label="Formatting"><TextFormatIcon /></IconButton></Tooltip>
              <Tooltip title="Attach files"><IconButton onClick={() => fileRef.current?.click()} aria-label="Attach files"><AttachFileIcon /></IconButton></Tooltip>
              <input ref={fileRef} type="file" multiple hidden onChange={(e) => { addFiles(Array.from(e.target.files || [])); e.target.value = ""; }} />
              <Box sx={{ flex: 1 }} />
              <Typography sx={{ fontSize: 12, color: t.faint, whiteSpace: "nowrap" }}>
                {saving ? "Saving…" : savedAt ? `Draft saved ${savedAt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}` : ""}
              </Typography>
              <Tooltip title="Discard draft"><IconButton onClick={discard} disabled={busy} aria-label="Discard draft"><DeleteIcon /></IconButton></Tooltip>
            </Box>
          </>
        )}
      </Box>
      <WhenMenu anchorEl={schedEl} open={Boolean(schedEl)} onClose={() => setSchedEl(null)} title="Schedule send"
        presets={schedulePresets()} onPick={(d) => doSend(d)} icon={ScheduleSendIcon} />
    </>
  );
}
