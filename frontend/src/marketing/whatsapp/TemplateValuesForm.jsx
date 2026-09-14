// src/marketing/whatsapp/TemplateValuesForm.jsx
//
// The inputs one send of a template needs, derived from the template's own
// definition (as Meta returns it): a photo/video for a media header, a value
// per {{n}} in the body, the tail of every URL button that ends in {{1}}, or —
// for an authentication template — just the code.
//
// A media header can be filled from a post we already published on Instagram
// (same index the chat's Post button uses). Picking one also fills a button
// whose URL points at instagram.com with the post's own path, so the
// "View Post" button opens exactly that post.
//
// `values` is the object POST /chat/templates/send and /marketing/whatsapp/send
// take: {header_media_url, header_text, body:[…], buttons:{"0": suffix}, code}.

import { useEffect, useMemo, useState } from "react";
import { Box, Button, Stack, TextField, Typography } from "@mui/material";
import { fetchChatPosts } from "../../chat/chatApi";
import { rankPosts } from "../../chat/postSearch";
import { templateNeeds } from "./templateShape";

export default function TemplateValuesForm({ template, values, onChange, t, rowHint = false }) {
  const needs = useMemo(() => templateNeeds(template), [template]);
  const v = values || {};
  const set = (patch) => onChange({ ...v, ...patch });

  const [posts, setPosts] = useState(null);
  const [query, setQuery] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);

  useEffect(() => {
    if (!needs.header || !pickerOpen || posts) return;
    fetchChatPosts("instagram").then(setPosts).catch(() => setPosts([]));
  }, [needs.header, pickerOpen, posts]);

  const candidates = useMemo(() => {
    if (!posts) return [];
    const kind = needs.header;
    return rankPosts(posts.filter((p) => p.media_kind === kind), query);
  }, [posts, query, needs.header]);

  const pick = (post) => {
    const patch = { header_media_url: post.media_url };
    const igButton = needs.urlButtons.find((b) => /instagram\.com/i.test(b.base));
    if (igButton && post.permalink) {
      try {
        patch.buttons = { ...(v.buttons || {}), [String(igButton.idx)]: new URL(post.permalink).pathname.replace(/^\//, "") };
      } catch { /* not a URL — leave the button field for the staffer */ }
    }
    set(patch);
    setPickerOpen(false);
  };

  const hint = rowHint ? " — or {column} from the query" : "";

  if (needs.otp) {
    return (
      <TextField size="small" label="One-time code" value={v.code || ""} fullWidth
                 onChange={(e) => set({ code: e.target.value })}
                 helperText={`Goes into the message and the Copy code button${rowHint ? " — or {otp} from the query" : ""}`} />
    );
  }

  return (
    <Stack spacing={1.5}>
      {needs.header && (
        <Box>
          <TextField size="small" fullWidth label={`Header ${needs.header} URL`}
                     value={v.header_media_url || ""} onChange={(e) => set({ header_media_url: e.target.value })}
                     helperText={`A public https:// ${needs.header} link. WhatsApp fetches it when the message is sent.`} />
          <Button size="small" sx={{ mt: 0.5 }} onClick={() => setPickerOpen((o) => !o)}>
            {pickerOpen ? "Hide published posts" : `Pick a published Instagram ${needs.header === "video" ? "reel" : "photo"}`}
          </Button>
          {pickerOpen && (
            <Box sx={{ mt: 1, p: 1, border: `1px solid ${t?.border || "#e5e7eb"}`, borderRadius: 1.5, bgcolor: t?.slot }}>
              <TextField size="small" fullWidth placeholder="Search caption…" value={query}
                         onChange={(e) => setQuery(e.target.value)} sx={{ mb: 1 }} />
              {posts === null && <Typography variant="body2" color="text.secondary">Loading…</Typography>}
              {posts && !candidates.length && (
                <Typography variant="body2" color="text.secondary">No published {needs.header === "video" ? "reels" : "photos"} found.</Typography>
              )}
              <Box sx={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(96px, 1fr))", gap: 1, maxHeight: 260, overflowY: "auto" }}>
                {candidates.map((p) => (
                  <Box key={p.id} onClick={() => pick(p)} title={p.caption}
                       sx={{ cursor: "pointer", borderRadius: 1, overflow: "hidden", border: `2px solid ${v.header_media_url === p.media_url ? "#25d366" : "transparent"}`, aspectRatio: "1", bgcolor: "#000" }}>
                    {p.media_kind === "video"
                      ? <Box component="video" src={p.media_url} muted playsInline preload="metadata" sx={{ width: "100%", height: "100%", objectFit: "cover" }} />
                      : <Box component="img" src={p.media_url} alt="" sx={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }} />}
                  </Box>
                ))}
              </Box>
            </Box>
          )}
        </Box>
      )}

      {needs.headerText && (
        <TextField size="small" fullWidth label="Header {{1}}" value={v.header_text || ""}
                   onChange={(e) => set({ header_text: e.target.value })} helperText={`Value for the header variable${hint}`} />
      )}

      {Array.from({ length: needs.bodyVars }, (_, i) => (
        <TextField key={i} size="small" fullWidth label={`Body {{${i + 1}}}`}
                   value={(v.body || [])[i] || ""}
                   onChange={(e) => {
                     const body = [...(v.body || [])];
                     body[i] = e.target.value;
                     set({ body });
                   }}
                   helperText={i === 0 ? `Text for each variable${hint}` : undefined} />
      ))}

      {needs.urlButtons.map((b) => (
        <TextField key={b.idx} size="small" fullWidth label={`${b.text} link`}
                   value={(v.buttons || {})[String(b.idx)] || ""}
                   onChange={(e) => set({ buttons: { ...(v.buttons || {}), [String(b.idx)]: e.target.value } })}
                   InputProps={{ startAdornment: <Box component="span" sx={{ color: "text.secondary", fontSize: 12, mr: 0.5, whiteSpace: "nowrap" }}>{b.base}</Box> }}
                   helperText={`Appended to the button's fixed link${hint}`} />
      ))}

      {!needs.header && !needs.headerText && !needs.bodyVars && !needs.urlButtons.length && (
        <Typography variant="body2" color="text.secondary">This template has no variables — it sends as-is.</Typography>
      )}
    </Stack>
  );
}
