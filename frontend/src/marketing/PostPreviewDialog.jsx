// src/marketing/PostPreviewDialog.jsx
// See a post the way the audience will, then change it, then approve it.
//
// Approving used to be a decision made from a title and a one-line summary, which
// is not enough to judge a post: the caption is most of the post, and the image is
// the rest. This shows both, rendered the way the feed will render them, and lets
// the caption be rewritten — or moved to another language — before sign-off.
//
// Editing is deliberately only possible while the item is still pending. Once
// approved it is on its way out, and a caption edited after approval would mean
// the text a human signed off is not the text that published.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Box, Paper, Stack, Typography, Button, IconButton, Dialog, DialogTitle,
  DialogContent, DialogActions, TextField, Chip, Alert, CircularProgress,
  MenuItem, Tooltip, Divider,
} from "@mui/material";
import {
  Close as CloseIcon, Check as ApproveIcon, Translate as TranslateIcon,
  Edit as EditIcon, Undo as UndoIcon, Instagram as InstagramIcon,
  Facebook as FacebookIcon, YouTube as YouTubeIcon, WhatsApp as WhatsAppIcon,
  Image as ImageIcon,
} from "@mui/icons-material";
import {
  resolveMediaUrl, updateCaption, translateCaption, getCaptionLanguages,
  getWork, PLATFORM_LABELS,
} from "./marketingApi";

const PLATFORM_ICON = {
  instagram: <InstagramIcon fontSize="small" />,
  facebook: <FacebookIcon fontSize="small" />,
  youtube: <YouTubeIcon fontSize="small" />,
  whatsapp: <WhatsAppIcon fontSize="small" />,
};

// The languages worth offering first for this store. The full list from
// services/language.py is still available below the divider — this is only about
// what the reader reaches for most.
const COMMON = ["en", "hi", "mr", "bn", "ta", "te", "gu", "kn", "ml", "pa"];

// This dialog is lifted above the agent lightbox it is opened from. A Select's
// menu portals at the plain modal z-index, so it lands *under* this dialog
// unless it is lifted further — these two move together.
const DIALOG_Z = 10;
const MENU_Z = 20;

/**
 * `work` is a pending mkt_work row (post or creative). `assetUrl` is resolved by
 * the caller because only it knows how to find a creative's image.
 */
export default function PostPreviewDialog({
  open, work, assetUrl, t, onClose, onApprove, onChanged, busy,
}) {
  // A gated row keeps its fields under `arguments`; a direct one has them flat.
  const args = useMemo(
    () => (work?.payload?.arguments && typeof work.payload.arguments === "object"
      ? { ...work.payload, ...work.payload.arguments }
      : work?.payload || {}),
    [work],
  );

  const [caption, setCaption] = useState("");
  const [original, setOriginal] = useState("");
  const [language, setLanguage] = useState("en");
  const [languages, setLanguages] = useState([]);
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [translating, setTranslating] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (!open) return;
    const text = args.caption || args.body || "";
    setCaption(text);
    setOriginal(text);
    setLanguage(args.language || "en");
    setEditing(false);
    setError("");
    setNotice("");
  }, [open, args]);

  useEffect(() => {
    if (!open || languages.length) return;
    getCaptionLanguages().then(setLanguages).catch(() => setLanguages([]));
  }, [open, languages.length]);

  // A post row stores creative_id, not the picture — the executor resolves it at
  // publish time. The preview has to do the same lookup, or every post looks
  // imageless right at the moment someone is deciding whether to publish it.
  const [resolvedAsset, setResolvedAsset] = useState("");
  useEffect(() => {
    if (!open) return;
    setResolvedAsset("");
    if (assetUrl || args.image_url || !args.creative_id) return;
    let alive = true;
    getWork(args.creative_id)
      .then((data) => {
        if (!alive) return;
        const cp = data?.work?.payload || data?.payload || {};
        const inner = cp.arguments && typeof cp.arguments === "object" ? cp.arguments : {};
        setResolvedAsset(cp.image_url || inner.image_url || cp.video_url || "");
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [open, assetUrl, args.image_url, args.creative_id]);

  const platforms = useMemo(() => {
    const list = args.platforms || [];
    return Array.isArray(list) ? list : [list];
  }, [args]);

  const dirty = caption !== original;

  const save = useCallback(async () => {
    setSaving(true);
    setError("");
    try {
      await updateCaption(work.id, caption, language);
      setOriginal(caption);
      setEditing(false);
      setNotice("Caption saved.");
      onChanged?.();
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not save the caption.");
    } finally {
      setSaving(false);
    }
  }, [work, caption, language, onChanged]);

  const switchLanguage = useCallback(async (code) => {
    if (!caption.trim() || code === language) return;
    setTranslating(true);
    setError("");
    setNotice("");
    try {
      const data = await translateCaption(caption, code);
      setCaption(data.caption);
      setLanguage(code);
      setNotice(
        `Rewritten in ${data.language_name}. Not saved yet — press Save caption.`,
      );
      setEditing(true);
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not rewrite the caption.");
    } finally {
      setTranslating(false);
    }
  }, [caption, language]);

  if (!work) return null;

  const src = resolveMediaUrl(assetUrl || args.image_url || resolvedAsset || "");
  const commonLangs = languages.filter((l) => COMMON.includes(l.code));
  const otherLangs = languages.filter((l) => !COMMON.includes(l.code));

  return (
    <Dialog
      open={open} onClose={onClose} fullWidth maxWidth="md" scroll="paper"
      // Above the agent lightbox: this is opened FROM it, so it has to sit on
      // top rather than behind the thing that launched it.
      sx={{ zIndex: (theme) => theme.zIndex.modal + DIALOG_Z }}
    >
      <DialogTitle sx={{ pr: 6 }}>
        <Stack direction="row" alignItems="center" spacing={1} flexWrap="wrap" useFlexGap>
          <Typography variant="h6" sx={{ fontWeight: 700 }}>
            Preview before approving
          </Typography>
          {platforms.map((p) => (
            <Chip key={p} size="small" icon={PLATFORM_ICON[p]}
                  label={PLATFORM_LABELS[p] || p} />
          ))}
        </Stack>
        <IconButton onClick={onClose} sx={{ position: "absolute", right: 8, top: 8 }}>
          <CloseIcon />
        </IconButton>
      </DialogTitle>

      <DialogContent dividers>
        {error && <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError("")}>{error}</Alert>}
        {notice && <Alert severity="info" sx={{ mb: 2 }} onClose={() => setNotice("")}>{notice}</Alert>}

        <Box sx={{
          display: "grid", gap: 2.5,
          gridTemplateColumns: { xs: "1fr", md: "minmax(0, 340px) minmax(0, 1fr)" },
        }}>
          {/* ── The post as a feed renders it ── */}
          <Box sx={{ minWidth: 0 }}>
            <Paper variant="outlined"
                   sx={{ borderColor: t.border, bgcolor: t.card, overflow: "hidden" }}>
              <Box sx={{
                aspectRatio: "1 / 1", bgcolor: t.slot, display: "flex",
                alignItems: "center", justifyContent: "center",
              }}>
                {src ? (
                  <img src={src} alt="creative"
                       style={{ width: "100%", height: "100%", objectFit: "cover" }} />
                ) : (
                  <Stack alignItems="center" spacing={1} sx={{ color: t.sub }}>
                    <ImageIcon fontSize="large" />
                    <Typography variant="caption">No image attached</Typography>
                  </Stack>
                )}
              </Box>
              <Box sx={{ p: 1.5 }}>
                <Typography variant="caption" sx={{ color: t.sub, display: "block", mb: 0.5 }}>
                  mtm_store
                </Typography>
                <Typography variant="body2" sx={{
                  whiteSpace: "pre-wrap", wordBreak: "break-word",
                  maxHeight: 260, overflowY: "auto",
                }}>
                  {caption || "No caption yet."}
                </Typography>
              </Box>
            </Paper>
            {!src && (
              <Alert severity="warning" sx={{ mt: 1.5 }}>
                This post has no image. It would publish as text only.
              </Alert>
            )}
          </Box>

          {/* ── Caption controls ── */}
          <Box sx={{ minWidth: 0 }}>
            <Stack direction="row" alignItems="center" spacing={1} mb={1}>
              <Typography variant="subtitle2" sx={{ fontWeight: 700, flex: 1 }}>
                Caption
              </Typography>
              <Typography variant="caption" sx={{ color: t.sub }}>
                {caption.length} chars
              </Typography>
              {!editing && (
                <Button size="small" startIcon={<EditIcon />}
                        onClick={() => setEditing(true)}>
                  Edit
                </Button>
              )}
            </Stack>

            {editing ? (
              <TextField
                fullWidth multiline minRows={12} maxRows={20} value={caption}
                onChange={(e) => setCaption(e.target.value)}
                sx={{ "& textarea": { fontSize: 14, lineHeight: 1.55 } }}
              />
            ) : (
              <Paper variant="outlined" sx={{
                p: 1.5, borderColor: t.border, bgcolor: t.slot,
                maxHeight: 340, overflowY: "auto",
              }}>
                <Typography variant="body2" sx={{
                  whiteSpace: "pre-wrap", wordBreak: "break-word",
                }}>
                  {caption || "No caption yet."}
                </Typography>
              </Paper>
            )}

            <Divider sx={{ my: 2 }} />

            <Stack direction="row" alignItems="center" spacing={1} mb={1}>
              <TranslateIcon fontSize="small" sx={{ color: t.sub }} />
              <Typography variant="subtitle2" sx={{ fontWeight: 700, flex: 1 }}>
                Language
              </Typography>
              {translating && <CircularProgress size={16} />}
            </Stack>
            <TextField
              select fullWidth size="small" value={language}
              disabled={translating || !caption.trim()}
              onChange={(e) => switchLanguage(e.target.value)}
              helperText="Rewrites the caption, keeping hashtags, links and the product name intact."
              SelectProps={{
                MenuProps: {
                  sx: { zIndex: (theme) => theme.zIndex.modal + MENU_Z },
                  // 22 languages is taller than most screens; cap it and scroll.
                  PaperProps: { sx: { maxHeight: 360 } },
                },
              }}
            >
              {commonLangs.map((l) => (
                <MenuItem key={l.code} value={l.code}>{l.name}</MenuItem>
              ))}
              {otherLangs.length > 0 && <Divider />}
              {otherLangs.map((l) => (
                <MenuItem key={l.code} value={l.code}>{l.name}</MenuItem>
              ))}
            </TextField>

            {dirty && (
              <Stack direction="row" spacing={1} mt={2}>
                <Button variant="contained" size="small" disabled={saving}
                        onClick={save}>
                  {saving ? "Saving…" : "Save caption"}
                </Button>
                <Tooltip title="Discard your changes">
                  <Button size="small" startIcon={<UndoIcon />} disabled={saving}
                          onClick={() => { setCaption(original); setEditing(false); }}>
                    Revert
                  </Button>
                </Tooltip>
              </Stack>
            )}
          </Box>
        </Box>
      </DialogContent>

      <DialogActions sx={{ px: 3, py: 2 }}>
        {dirty && (
          <Typography variant="caption" sx={{ color: "warning.main", flex: 1 }}>
            You have unsaved caption changes — approving will publish the saved
            version.
          </Typography>
        )}
        <Button onClick={onClose}>Close</Button>
        <Button variant="contained" color="success" startIcon={<ApproveIcon />}
                disabled={busy || saving || translating}
                onClick={() => onApprove?.(work)}>
          Approve &amp; publish
        </Button>
      </DialogActions>
    </Dialog>
  );
}
