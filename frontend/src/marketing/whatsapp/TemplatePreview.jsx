// src/marketing/whatsapp/TemplatePreview.jsx
//
// A WhatsApp-style bubble of a template, the way Meta Business previews one.
// Takes EITHER the dashboard's create spec OR a template definition as Meta
// returns it (components[]), plus optional send values — so the same picture
// sits beside the create form, the templates list, the send step and the chat
// sidebar's dialog.

import { Box, Typography } from "@mui/material";
import { ContentCopy as CopyIcon, OpenInNew as LinkIcon, Reply as ReplyIcon } from "@mui/icons-material";
import { OTP_BODY, OTP_FOOTER, OTP_SECURITY_LINE } from "./templateSamples";
import { normalizeTemplate } from "./templateShape";

const VAR_RE = /\{\{(\d+)\}\}/g;

// {{n}} → the value for this send, or a highlighted chip when there is none.
function Vars({ text, values, samples, dark }) {
  const parts = [];
  let last = 0;
  let m;
  VAR_RE.lastIndex = 0;
  while ((m = VAR_RE.exec(text))) {
    parts.push(text.slice(last, m.index));
    const i = Number(m[1]) - 1;
    const v = (values && values[i]) || (samples && samples[i]);
    parts.push(
      v ? (
        <Box key={m.index} component="span" sx={{ fontWeight: 600 }}>{v}</Box>
      ) : (
        <Box key={m.index} component="span"
             sx={{ px: 0.6, borderRadius: 0.75, bgcolor: "rgba(37,211,102,0.18)", color: dark ? "#8fe8b4" : "#0b6b3a", fontFamily: "monospace", fontSize: 12 }}>
          {m[0]}
        </Box>
      ),
    );
    last = m.index + m[0].length;
  }
  parts.push(text.slice(last));
  return <>{parts}</>;
}

export default function TemplatePreview({ template, values, samples, dark, width = 300 }) {
  const t = normalizeTemplate(template);
  if (!t) return null;
  const v = values || {};
  const isOtp = t.category === "AUTHENTICATION";
  const mediaUrl = v.header_media_url || t.header?.sample_url || "";
  const bodyText = isOtp
    ? OTP_BODY + (t.otp?.security_recommendation ? OTP_SECURITY_LINE : "")
    : t.body;
  const bodyValues = isOtp ? [v.code || ""] : v.body;
  const footerText = isOtp ? OTP_FOOTER(t.otp?.expiry_minutes || 10) : t.footer;

  const bubble = dark ? "#1f2c34" : "#ffffff";
  const ink = dark ? "#e9edef" : "#111b21";
  const sub = dark ? "#8696a0" : "#667781";
  const btnColor = dark ? "#53bdeb" : "#027eb5";

  return (
    <Box sx={{ width, maxWidth: "100%", p: 1.5, borderRadius: 2,
               background: dark ? "#0b141a" : "#e5ddd5",
               backgroundImage: dark ? "none" : "radial-gradient(rgba(0,0,0,0.04) 1px, transparent 1px)",
               backgroundSize: "14px 14px" }}>
      <Box sx={{ bgcolor: bubble, color: ink, borderRadius: "8px 8px 8px 8px", boxShadow: "0 1px 1px rgba(0,0,0,0.13)", overflow: "hidden", fontSize: 14, lineHeight: 1.4 }}>
        {t.header?.format === "image" && (
          mediaUrl
            ? <Box component="img" src={mediaUrl} alt="" sx={{ display: "block", width: "100%", maxHeight: 220, objectFit: "cover" }} />
            : <Media label="Image" sub={sub} />
        )}
        {t.header?.format === "video" && (
          mediaUrl
            ? <Box component="video" src={mediaUrl} muted playsInline controls sx={{ display: "block", width: "100%", maxHeight: 220, bgcolor: "#000" }} />
            : <Media label="Video" sub={sub} />
        )}
        <Box sx={{ p: "8px 10px 6px" }}>
          {t.header?.format === "text" && t.header.text && (
            <Typography sx={{ fontWeight: 700, fontSize: 14, mb: 0.5 }}>
              <Vars text={t.header.text} values={v.header_text ? [v.header_text] : null} dark={dark} />
            </Typography>
          )}
          <Typography sx={{ fontSize: 14, whiteSpace: "pre-wrap", wordBreak: "break-word", minHeight: 20 }}>
            {bodyText ? <Vars text={bodyText} values={bodyValues} samples={samples} dark={dark} /> : <Box component="span" sx={{ color: sub }}>Body text…</Box>}
          </Typography>
          {footerText && (
            <Typography sx={{ fontSize: 12, color: sub, mt: 0.5 }}>{footerText}</Typography>
          )}
          <Typography sx={{ fontSize: 11, color: sub, textAlign: "right", mt: 0.25 }}>10:30</Typography>
        </Box>
        {t.buttons?.length > 0 && (
          <Box sx={{ borderTop: `1px solid ${dark ? "rgba(255,255,255,0.08)" : "rgba(0,0,0,0.08)"}` }}>
            {t.buttons.map((b, i) => (
              <Box key={i} sx={{ display: "flex", alignItems: "center", justifyContent: "center", gap: 0.75,
                                 py: 1, color: btnColor, fontWeight: 500, fontSize: 14,
                                 borderTop: i ? `1px solid ${dark ? "rgba(255,255,255,0.08)" : "rgba(0,0,0,0.08)"}` : "none" }}>
                {b.type === "url" ? <LinkIcon sx={{ fontSize: 16 }} /> : b.type === "otp" ? <CopyIcon sx={{ fontSize: 16 }} /> : <ReplyIcon sx={{ fontSize: 16 }} />}
                {b.text || (isOtp ? (t.otp?.button_text || "Copy code") : "Button")}
              </Box>
            ))}
          </Box>
        )}
      </Box>
    </Box>
  );
}

function Media({ label, sub }) {
  return (
    <Box sx={{ height: 140, display: "grid", placeItems: "center", bgcolor: "rgba(0,0,0,0.08)", color: sub, fontSize: 13 }}>
      {label}
    </Box>
  );
}
