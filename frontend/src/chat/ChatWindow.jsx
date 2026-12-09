// src/chat/ChatWindow.jsx
import { useState, useEffect, useMemo, useRef, useCallback } from "react";
import { Box, Typography } from "@mui/material";
import {
  ArrowLeft,
  Bookmark,
  Camera,
  Download,
  FileText,
  Film,
  FolderOpen,
  ImagePlus,
  IndianRupee,
  Music,
  Megaphone,
  MoreVertical,
  Package,
  Plus,
  QrCode,
  Save,
  Search,
  Send,
  ShoppingCart,
  Sparkles,
  Check,
  Clock,
  Copy,
  TextSelect,
  Trash2,
  X,
} from "lucide-react";
import {
  createSavedReply,
  deleteSavedReply,
  fetchSavedReplies,
  fetchMessages,
  refineChatMessage,
  fetchChatPosts,
  searchChatProducts,
  sendChatMessage,
  sendChatInvoice,
  sendChatPaymentRequest,
  sendChatPost,
  sendChatProduct,
  sendSavedReply,
  readImageText,
  uploadChatMedia,
  appThreadKind,
  fetchAppSession,
  postAppTyping,
} from "./chatApi";
import { useUser } from "@clerk/clerk-react";
import { chatStyles, avatarColor, WA } from "./styles";
import { rankPosts } from "./postSearch";

// mTm/2026-27/2227 — the FY in the middle rolls over every April.
const INVOICE_NO_RE = /\bmTm\/\d{4}-\d{2}\/\d+\b/i;

const OPERATOR_FLOWS = [
  "operator_template",
  "operator",
  "saved_reply",
  "operator_product_share",
  "operator_post_share",
  "operator_media",
  "operator_payment_link",
  "dispatch_saved_reply",
  "dispatch_tracking",
  "dispatch_slip",
  "dispatch_support",
  "dispatch_tracking_template",
  "review_request",
  "review_reminder",
  "review_opt_out",
];

// ── 24h WhatsApp service-window countdown ──────────────────────────────────────
// WhatsApp only delivers free-form (non-template) messages within 24h of the
// customer's last inbound message. This pill shows the admin a live countdown so
// they instantly know whether a normal reply will actually be delivered.
const SERVICE_WINDOW_MS = 24 * 60 * 60 * 1000;

function ServiceWindowTimer({ lastUserTs }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30 * 1000); // refresh every 30s
    return () => clearInterval(id);
  }, []);

  if (!lastUserTs) return null;
  const last = new Date(lastUserTs).getTime();
  if (Number.isNaN(last)) return null;

  const remaining = SERVICE_WINDOW_MS - (now - last);
  const open = remaining > 0;
  const hrs = Math.floor(Math.abs(remaining) / 3_600_000);
  const mins = Math.floor((Math.abs(remaining) % 3_600_000) / 60_000);

  // Colour: green (>3h left), amber (<3h left), red (window closed).
  const closed = !open;
  const warning = open && remaining < 3 * 60 * 60 * 1000;
  const color = closed ? "#dc2626" : warning ? "#d97706" : "#16a34a";
  const bg = closed
    ? "rgba(220,38,38,.12)"
    : warning
      ? "rgba(217,119,6,.12)"
      : "rgba(22,163,74,.12)";

  const label = open ? `${hrs}h ${mins}m left` : "Chat Timeout — template only";

  return (
    <Box
      title={
        open
          ? "Free-form replies will be delivered. Time left in the 24h WhatsApp service window."
          : "The 24h window has closed. Only approved WhatsApp templates will be delivered now."
      }
      sx={{
        display: "inline-flex",
        alignItems: "center",
        gap: "5px",
        px: "9px",
        height: 26,
        borderRadius: "13px",
        background: bg,
        color,
        fontSize: 12,
        fontWeight: 600,
        whiteSpace: "nowrap",
        mr: 0.5,
      }}
    >
      <Clock size={13} strokeWidth={2.4} />
      {label}
    </Box>
  );
}

// The backend's own origin — used to resolve root-relative /media/... paths.
// VITE_API_URL must point to your FastAPI server, e.g. https://api.example.com
const API_BASE = (import.meta.env.VITE_API_URL || "").replace(/\/$/, "");

// ── URL resolver ──────────────────────────────────────────────────────────────
/**
 * Turn any URL variant into something the browser can actually fetch.
 *
 * Variants we receive from the backend:
 *   1. Already absolute:  https://api.example.com/media/chat/42/abc.jpg
 *   2. Root-relative:     /media/chat/42/abc.jpg   (PUBLIC_BASE_URL not set)
 *   3. Old relative_url:  media/chat/42/abc.jpg    (no leading slash — legacy)
 *   4. External CDN:      https://... (WhatsApp temp URLs that are already full)
 *   5. Blob / data URLs:  blob:... / data:...
 */
function resolveMediaUrl(url) {
  if (!url) return "";
  if (/^(blob:|data:)/i.test(url)) return url; // local blob/data
  if (/^https?:\/\//i.test(url)) return url; // already absolute
  // Root-relative or legacy relative — prepend the API origin
  const base = API_BASE || window.location.origin;
  const slash = url.startsWith("/") ? "" : "/";
  return `${base}${slash}${url}`;
}

// ── Date grouping helpers ─────────────────────────────────────────────────────
function getDateLabel(iso) {
  const d = new Date(iso);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const msgDay = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const diff = Math.round((today - msgDay) / 86400000);
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  return d.toLocaleDateString([], {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}

function groupByDate(messages) {
  const groups = [];
  let lastLabel = null;
  for (const msg of messages) {
    const label = msg.timestamp ? getDateLabel(msg.timestamp) : null;
    if (label && label !== lastLabel) {
      groups.push({ type: "divider", label, id: `div-${label}` });
      lastLabel = label;
    }
    groups.push({ type: "msg", msg });
  }
  return groups;
}

// ── Tick icon ─────────────────────────────────────────────────────────────────
function Ticks({ status }) {
  if (!status) return null;
  const color = status === "read" ? WA.textTick : WA.textSub;
  if (status === "sent")
    return <span style={{ color: WA.textSub, fontSize: 12 }}>✓</span>;
  return <span style={{ color, fontSize: 12 }}>✓✓</span>;
}

// ── Meta parser ───────────────────────────────────────────────────────────────
function parseMeta(meta) {
  if (!meta) return {};
  if (typeof meta === "object") return meta;
  try {
    return JSON.parse(meta);
  } catch {
    return {};
  }
}

function formatBytes(size) {
  const bytes = Number(size) || 0;
  if (!bytes) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function isMediaPlaceholder(message) {
  return /^\[(image|file|media:|video:|audio:)/i.test((message || "").trim());
}

function hostFromUrl(url) {
  try {
    return new URL(url).host.replace(/^www\./, "");
  } catch {
    return "Product link";
  }
}

// ── Media extraction from meta ────────────────────────────────────────────────
/**
 * Pull all media-related fields out of a message's meta blob.
 * Handles every field name variant produced by the backend.
 */
function mediaFromMeta(meta = {}) {
  // Prefer the most specific URL fields first
  const rawUrl =
    meta.media_url ||
    meta.public_url ||
    meta.url ||
    meta.link ||
    meta.file_url ||
    meta.image_url ||
    meta.qr_url ||
    "";

  // download_url may have ?dl=1 already, or fall back to rawUrl
  const rawDownload = meta.download_url || rawUrl;

  const mime = meta.mime_type || meta.content_type || "";
  const mediaType = meta.media_type || meta.type || "";
  const fileName = meta.file_name || meta.filename || meta.name || "";

  // Determine rendering type
  const isImage =
    mediaType === "image" ||
    mediaType === "photo" ||
    mime.startsWith("image/") ||
    /\.(png|jpe?g|webp|gif|heic|heif|avif)$/i.test(fileName || rawUrl);

  const isVideo =
    mediaType === "video" ||
    mime.startsWith("video/") ||
    /\.(mp4|webm|mov|avi|mkv)$/i.test(fileName || rawUrl);

  const isAudio =
    mediaType === "audio" ||
    mime.startsWith("audio/") ||
    /\.(mp3|ogg|wav|m4a|aac|opus)$/i.test(fileName || rawUrl);

  const isPdf =
    mime === "application/pdf" || /\.pdf$/i.test(fileName || rawUrl);

  const displayName =
    fileName ||
    (isImage
      ? "Photo"
      : isVideo
        ? "Video"
        : isAudio
          ? "Voice message"
          : "Attachment");

  return {
    url: resolveMediaUrl(rawUrl),
    downloadUrl: resolveMediaUrl(rawDownload),
    mime,
    mediaType,
    fileName: displayName,
    fileSize: meta.file_size || meta.size,
    isImage,
    isVideo,
    isAudio,
    isPdf,
  };
}

// ── Media components ──────────────────────────────────────────────────────────

function ImageAttachment({ url, downloadUrl, fileName, onPreview }) {
  const [errored, setErrored] = useState(false);

  if (errored) {
    return (
      <Box
        component="a"
        href={downloadUrl || url}
        target="_blank"
        rel="noreferrer"
        sx={{
          display: "inline-flex",
          alignItems: "center",
          gap: "6px",
          color: WA.greenDark,
          fontSize: "13px",
          textDecoration: "none",
          padding: "6px 10px",
          borderRadius: "8px",
          border: `1px solid ${WA.borderMid}`,
          background: "rgba(255,255,255,0.7)",
        }}
      >
        <Download size={15} />
        {fileName}
      </Box>
    );
  }

  return (
    <Box
      component="button"
      type="button"
      onClick={() => onPreview?.({ url, downloadUrl, fileName })}
      sx={{
        display: "block",
        border: "none",
        padding: 0,
        margin: 0,
        background: "transparent",
        cursor: "zoom-in",
        lineHeight: 0,
        textAlign: "left",
      }}
    >
      <Box
        component="img"
        src={url}
        alt={fileName}
        onError={() => setErrored(true)}
        sx={{
          display: "block",
          width: "min(280px, 100%)",
          maxHeight: "320px",
          objectFit: "cover",
          borderRadius: "7px",
          border: `1px solid ${WA.borderMid}`,
          background: "#f0f0f0",
        }}
      />
    </Box>
  );
}

function VideoAttachment({ url, downloadUrl, fileName, fileSize }) {
  return (
    <Box sx={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      <Box
        component="video"
        src={url}
        controls
        preload="metadata"
        sx={{
          display: "block",
          width: "min(300px, 100%)",
          maxHeight: "240px",
          borderRadius: "8px",
          border: `1px solid ${WA.borderMid}`,
          background: "#000",
          outline: "none",
        }}
      >
        <Box
          component="a"
          href={downloadUrl || url}
          target="_blank"
          rel="noreferrer"
        >
          Download video
        </Box>
      </Box>
      <Box sx={{ display: "flex", alignItems: "center", gap: "6px" }}>
        <Film size={13} color={WA.textSub} />
        <Typography sx={{ fontSize: "11px", color: WA.textSub }}>
          {fileName}
          {fileSize ? ` · ${formatBytes(fileSize)}` : ""}
        </Typography>
        <Box
          component="a"
          href={downloadUrl || url}
          download={fileName}
          target="_blank"
          rel="noreferrer"
          sx={{ color: WA.greenDark, display: "flex", alignItems: "center" }}
        >
          <Download size={13} />
        </Box>
      </Box>
    </Box>
  );
}

function AudioAttachment({ url, fileName, fileSize }) {
  return (
    <Box
      sx={{
        display: "flex",
        flexDirection: "column",
        gap: "4px",
        minWidth: "200px",
      }}
    >
      <Box
        component="audio"
        src={url}
        controls
        preload="metadata"
        sx={{
          width: "100%",
          height: "36px",
          outline: "none",
          borderRadius: "18px",
        }}
      />
      <Box sx={{ display: "flex", alignItems: "center", gap: "5px" }}>
        <Music size={12} color={WA.textSub} />
        <Typography sx={{ fontSize: "11px", color: WA.textSub }}>
          {fileName}
          {fileSize ? ` · ${formatBytes(fileSize)}` : ""}
        </Typography>
      </Box>
    </Box>
  );
}

function DocumentAttachment({ url, downloadUrl, mime, fileName, fileSize }) {
  const sizeLabel = formatBytes(fileSize);
  const isPdf = mime === "application/pdf" || /\.pdf$/i.test(fileName);

  return (
    <Box
      sx={{
        width: "min(300px, 100%)",
        display: "flex",
        alignItems: "center",
        gap: "10px",
        padding: "10px",
        borderRadius: "8px",
        border: `1px solid ${WA.borderMid}`,
        background: "rgba(255,255,255,0.75)",
      }}
    >
      <FileText size={26} color={isPdf ? "#E53935" : WA.greenDark} />
      <Box sx={{ flex: 1, minWidth: 0 }}>
        {/* Clicking the name opens inline (PDF in new tab, etc.) */}
        <Box
          component="a"
          href={url}
          target="_blank"
          rel="noreferrer"
          sx={{
            display: "block",
            color: WA.textPrimary,
            fontSize: "13px",
            fontWeight: 600,
            textDecoration: "none",
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
            "&:hover": { textDecoration: "underline" },
          }}
        >
          {fileName}
        </Box>
        <Typography sx={{ fontSize: "11px", color: WA.textSub }}>
          {mime || "file"}
          {sizeLabel ? ` · ${sizeLabel}` : ""}
        </Typography>
      </Box>
      {/* Download button always triggers save-as */}
      <Box
        component="a"
        href={downloadUrl}
        download={fileName}
        target="_blank"
        rel="noreferrer"
        aria-label={`Download ${fileName}`}
        sx={{
          width: "34px",
          height: "34px",
          borderRadius: "50%",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: WA.greenDark,
          textDecoration: "none",
          flexShrink: 0,
          "&:hover": { background: WA.border },
        }}
      >
        <Download size={16} />
      </Box>
    </Box>
  );
}

/**
 * Top-level media dispatcher — picks the right component for the mime/type.
 */
function MediaAttachment({ meta, onPreview }) {
  const media = mediaFromMeta(meta);

  // Nothing to show
  if (!media.url) {
    if (!media.fileName || media.fileName === "Attachment") return null;
    return (
      <Box
        sx={{
          display: "inline-flex",
          alignItems: "center",
          gap: "6px",
          padding: "7px 10px",
          borderRadius: "8px",
          background: "rgba(255,255,255,0.68)",
          border: `1px solid ${WA.borderMid}`,
          color: WA.textSub,
          fontSize: "12px",
        }}
      >
        <FileText size={16} />
        <span>{media.fileName}</span>
      </Box>
    );
  }

  if (media.isImage) {
    return (
      <ImageAttachment
        url={media.url}
        downloadUrl={media.downloadUrl}
        fileName={media.fileName}
        onPreview={onPreview}
      />
    );
  }

  if (media.isVideo) {
    return (
      <VideoAttachment
        url={media.url}
        downloadUrl={media.downloadUrl}
        fileName={media.fileName}
        fileSize={media.fileSize}
      />
    );
  }

  if (media.isAudio) {
    return (
      <AudioAttachment
        url={media.url}
        fileName={media.fileName}
        fileSize={media.fileSize}
      />
    );
  }

  return (
    <DocumentAttachment
      url={media.url}
      downloadUrl={media.downloadUrl}
      mime={media.mime}
      fileName={media.fileName}
      fileSize={media.fileSize}
    />
  );
}

function ProductLinkPreview({ meta }) {
  const link = meta.product_link || meta.link || "";
  if (!link) return null;
  const title = meta.product_name || "Product";
  const price = meta.product_price || "";
  const sku = meta.sku || "";
  const stock = meta.product_in_stock;

  return (
    <Box
      component="a"
      href={link}
      target="_blank"
      rel="noreferrer"
      sx={{
        display: "grid",
        gridTemplateColumns: "42px 1fr",
        gap: "9px",
        width: "min(320px, 100%)",
        padding: "9px",
        marginTop: "6px",
        borderRadius: "8px",
        background: "rgba(255,255,255,0.72)",
        border: `1px solid ${WA.borderMid}`,
        color: WA.textPrimary,
        textDecoration: "none",
        boxSizing: "border-box",
      }}
    >
      <Box
        sx={{
          width: 42,
          height: 42,
          borderRadius: "8px",
          background: WA.greenTint,
          border: `1px solid ${WA.border}`,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: WA.greenDark,
        }}
      >
        <Package size={19} />
      </Box>
      <Box sx={{ minWidth: 0 }}>
        <Typography
          sx={{
            fontSize: 13,
            fontWeight: 700,
            color: WA.textPrimary,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          {title}
        </Typography>
        <Typography
          sx={{
            fontSize: 12,
            color: WA.textSub,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          {[
            sku,
            price,
            stock === true ? "In stock" : stock === false ? "Out of stock" : "",
          ]
            .filter(Boolean)
            .join(" · ")}
        </Typography>
        <Typography
          sx={{
            fontSize: 11,
            color: WA.greenDark,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
            mt: "2px",
          }}
        >
          {hostFromUrl(link)}
        </Typography>
      </Box>
    </Box>
  );
}

// ── WhatsApp catalogue order ──────────────────────────────────────────────────
// The cart a customer sends from the in-WhatsApp product catalogue. Drawn the way
// WhatsApp draws it — thumbnail, item, quantity × price, order total — because
// the team reads this thread to answer the customer and needs to see what they
// see. Before this the message never reached the transcript at all.
function CatalogueOrderCard({ meta, onPreview }) {
  const items = Array.isArray(meta.items) ? meta.items : [];
  // A product photo that 404s (a delisted or renamed image) must fall back to the
  // placeholder, not leave a broken-image icon sitting in the customer's order.
  const [broken, setBroken] = useState({});
  const money = (n) =>
    `₹${Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
  const total =
    meta.total != null
      ? Number(meta.total)
      : items.reduce((sum, it) => sum + Number(it.total_price || 0), 0);

  if (!items.length) return null;

  return (
    <Box
      sx={{
        width: "min(320px, 100%)",
        marginTop: "2px",
        borderRadius: "8px",
        overflow: "hidden",
        background: "rgba(255,255,255,0.72)",
        border: `1px solid ${WA.borderMid}`,
        boxSizing: "border-box",
      }}
    >
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          gap: "6px",
          padding: "7px 10px",
          background: WA.greenTint,
          borderBottom: `1px solid ${WA.border}`,
          color: WA.greenDark,
          fontSize: 11.5,
          fontWeight: 800,
          letterSpacing: ".02em",
        }}
      >
        <ShoppingCart size={14} />
        {`Catalogue order · ${items.length} ${items.length === 1 ? "item" : "items"}`}
      </Box>

      {items.map((item, index) => {
        const image = broken[index] ? "" : resolveMediaUrl(item.image_url);
        return (
          <Box
            key={`${item.sku || item.name}-${index}`}
            sx={{
              display: "grid",
              gridTemplateColumns: "46px 1fr auto",
              gap: "9px",
              alignItems: "center",
              padding: "8px 10px",
              borderTop: index ? `1px solid ${WA.border}` : "none",
            }}
          >
            {image ? (
              <Box
                component="img"
                src={image}
                alt={item.name || "product"}
                onClick={() =>
                  onPreview && onPreview({ url: image, fileName: item.name })
                }
                onError={() => setBroken((b) => ({ ...b, [index]: true }))}
                sx={{
                  width: 46,
                  height: 46,
                  borderRadius: "6px",
                  objectFit: "cover",
                  border: `1px solid ${WA.border}`,
                  cursor: onPreview ? "zoom-in" : "default",
                  background: "#fff",
                }}
              />
            ) : (
              <Box
                sx={{
                  width: 46,
                  height: 46,
                  borderRadius: "6px",
                  background: WA.greenTint,
                  border: `1px solid ${WA.border}`,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  color: WA.greenDark,
                }}
              >
                <Package size={19} />
              </Box>
            )}

            <Box sx={{ minWidth: 0 }}>
              <Typography
                sx={{
                  fontSize: 12.5,
                  fontWeight: 700,
                  color: WA.textPrimary,
                  lineHeight: 1.3,
                  display: "-webkit-box",
                  WebkitLineClamp: 2,
                  WebkitBoxOrient: "vertical",
                  overflow: "hidden",
                }}
              >
                {item.name}
              </Typography>
              <Typography sx={{ fontSize: 11.5, color: WA.textSub, mt: "2px" }}>
                {`${item.quantity} × ${money(item.unit_price)}`}
              </Typography>
            </Box>

            <Typography
              sx={{ fontSize: 12.5, fontWeight: 700, color: WA.textPrimary }}
            >
              {money(item.total_price)}
            </Typography>
          </Box>
        );
      })}

      <Box
        sx={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          padding: "8px 10px",
          borderTop: `1px solid ${WA.borderMid}`,
          background: "rgba(255,255,255,0.5)",
        }}
      >
        <Typography sx={{ fontSize: 12, fontWeight: 700, color: WA.textSub }}>
          Total
        </Typography>
        <Typography sx={{ fontSize: 14, fontWeight: 800, color: WA.greenDark }}>
          {money(total)}
        </Typography>
      </Box>

      {meta.note ? (
        <Box
          sx={{
            padding: "7px 10px",
            borderTop: `1px solid ${WA.border}`,
            fontSize: 12,
            color: WA.textPrimary,
            lineHeight: 1.4,
          }}
        >
          {meta.note}
        </Box>
      ) : null}
    </Box>
  );
}

// ── Full-screen image preview ─────────────────────────────────────────────────
function ImagePreview({ media, onClose }) {
  if (!media) return null;
  return (
    <Box
      onClick={onClose}
      sx={{
        position: "fixed",
        inset: 0,
        zIndex: 1800,
        background: "rgba(17,27,33,0.94)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: "20px",
      }}
    >
      {/* Close */}
      <Box
        component="button"
        type="button"
        onClick={onClose}
        aria-label="Close preview"
        sx={{
          position: "absolute",
          top: 16,
          right: 16,
          width: 40,
          height: 40,
          borderRadius: "50%",
          border: "none",
          background: "rgba(255,255,255,0.12)",
          color: "#fff",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          cursor: "pointer",
        }}
      >
        <X size={22} />
      </Box>

      {/* Download */}
      <Box
        component="a"
        href={media.downloadUrl || media.url}
        download={media.fileName}
        target="_blank"
        rel="noreferrer"
        onClick={(e) => e.stopPropagation()}
        sx={{
          position: "absolute",
          top: 16,
          right: 64,
          width: 40,
          height: 40,
          borderRadius: "50%",
          background: "rgba(255,255,255,0.12)",
          color: "#fff",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          textDecoration: "none",
        }}
      >
        <Download size={20} />
      </Box>

      <ZoomableImage key={media.url} src={media.url} alt={media.fileName || "Preview"} />
    </Box>
  );
}

// Pinch (touch), wheel/trackpad pinch, double-click/tap and drag-to-pan.
// The image is flex-centred in the overlay, so its untransformed centre is the
// viewport centre — zoom math anchors around that.
const MIN_ZOOM = 1;
const MAX_ZOOM = 6;
function ZoomableImage({ src, alt }) {
  const [view, setView] = useState({ s: 1, x: 0, y: 0 });
  const [selecting, setSelecting] = useState(false);
  const pointers = useRef(new Map());
  const pinch = useRef(null); // { d, mx, my } from the previous two-finger move

  // Scale by `factor` keeping client point (px, py) fixed on screen.
  const zoomAt = useCallback((factor, px, py) => {
    setView((v) => {
      const s = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, v.s * factor));
      if (s === MIN_ZOOM) return { s, x: 0, y: 0 };
      const cx = window.innerWidth / 2;
      const cy = window.innerHeight / 2;
      const k = s / v.s;
      return { s, x: px - cx - k * (px - cx - v.x), y: py - cy - k * (py - cy - v.y) };
    });
  }, []);

  const onPointerDown = (e) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    pinch.current = null;
  };

  const onPointerMove = (e) => {
    const prev = pointers.current.get(e.pointerId);
    if (!prev) return;
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const pts = [...pointers.current.values()];
    if (pts.length >= 2) {
      const [a, b] = pts;
      const d = Math.hypot(a.x - b.x, a.y - b.y);
      const mx = (a.x + b.x) / 2;
      const my = (a.y + b.y) / 2;
      const last = pinch.current;
      pinch.current = { d, mx, my };
      if (!last || !last.d) return;
      setView((v) => ({ ...v, x: v.x + mx - last.mx, y: v.y + my - last.my }));
      zoomAt(d / last.d, mx, my);
    } else {
      setView((v) =>
        v.s > 1 ? { ...v, x: v.x + e.clientX - prev.x, y: v.y + e.clientY - prev.y } : v,
      );
    }
  };

  const onPointerUp = (e) => {
    pointers.current.delete(e.pointerId);
    pinch.current = null;
  };

  // Select text: the vision model transcribes the image once and staff copy a
  // line from the panel. Native Live Text/Lens only exists on some devices
  // (never on Windows Chrome), so we don't rely on it.
  const [ocr, setOcr] = useState({ status: "idle", lines: [], error: "" });
  const [copied, setCopied] = useState(-1);
  const toggleSelect = () => {
    setSelecting((v) => !v);
    if (ocr.status === "idle" || ocr.status === "error") {
      setOcr({ status: "loading", lines: [], error: "" });
      readImageText(src)
        .then((text) =>
          setOcr({
            status: "done",
            lines: text.split("\n").map((l) => l.trim()).filter(Boolean),
            error: "",
          }),
        )
        .catch((err) =>
          setOcr({
            status: "error",
            lines: [],
            error: err?.response?.data?.detail || "Could not read the text in this image",
          }),
        );
    }
  };
  const copyLine = async (line, i) => {
    try {
      await navigator.clipboard.writeText(line);
      setCopied(i);
      setTimeout(() => setCopied((c) => (c === i ? -1 : c)), 1500);
    } catch {
      // Clipboard blocked (non-https / old browser): the text is still selectable.
    }
  };

  return (
    <>
    <Box
      component="button"
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        toggleSelect();
      }}
      aria-pressed={selecting}
      sx={{
        position: "absolute",
        top: 16,
        left: 16,
        height: 40,
        px: "14px",
        borderRadius: "20px",
        border: "none",
        background: selecting ? "#25d366" : "rgba(255,255,255,0.12)",
        color: selecting ? "#0b141a" : "#fff",
        display: "flex",
        alignItems: "center",
        gap: "6px",
        fontSize: 14,
        fontWeight: 600,
        cursor: "pointer",
        zIndex: 1,
      }}
    >
      <TextSelect size={18} />
      {selecting ? "Done" : "Select text"}
    </Box>
    {selecting && (
      <Box
        onClick={(e) => e.stopPropagation()}
        sx={{
          position: "absolute",
          zIndex: 2,
          background: "#1f2c34",
          color: "#e9edef",
          boxShadow: "0 -8px 30px rgba(0,0,0,0.4)",
          display: "flex",
          flexDirection: "column",
          // Phone: bottom sheet. Desktop: right-hand column beside the image.
          left: { xs: 0, md: "auto" },
          right: 0,
          bottom: 0,
          top: { xs: "auto", md: 0 },
          width: { xs: "100%", md: 340 },
          maxHeight: { xs: "45vh", md: "100%" },
          borderRadius: { xs: "16px 16px 0 0", md: 0 },
        }}
      >
        <Typography sx={{ px: 2, pt: 1.5, pb: 1, fontSize: 13, color: "#8696a0" }}>
          Tap a line to copy it. Check it against the image.
        </Typography>
        <Box sx={{ overflowY: "auto", px: 1, pb: 2, userSelect: "text" }}>
          {ocr.status === "loading" && (
            <Typography sx={{ px: 1, py: 2, fontSize: 14 }}>Reading the text…</Typography>
          )}
          {ocr.status === "error" && (
            <Typography sx={{ px: 1, py: 2, fontSize: 14, color: "#f15c6d" }}>
              {ocr.error} — tap Done and Select text to retry.
            </Typography>
          )}
          {ocr.status === "done" && !ocr.lines.length && (
            <Typography sx={{ px: 1, py: 2, fontSize: 14 }}>No text found in this image.</Typography>
          )}
          {ocr.lines.map((line, i) => (
            <Box
              key={i}
              component="button"
              type="button"
              onClick={() => copyLine(line, i)}
              sx={{
                width: "100%",
                display: "flex",
                alignItems: "center",
                gap: 1,
                textAlign: "left",
                border: "none",
                borderRadius: "8px",
                background: copied === i ? "rgba(37,211,102,0.18)" : "transparent",
                color: "inherit",
                px: 1,
                py: 1,
                fontSize: 15,
                fontFamily: "inherit",
                userSelect: "text",
                cursor: "pointer",
                "&:hover": { background: "rgba(255,255,255,0.06)" },
              }}
            >
              <Box component="span" sx={{ flex: 1, wordBreak: "break-all" }}>{line}</Box>
              {copied === i ? <Check size={16} color="#25d366" /> : <Copy size={15} color="#8696a0" />}
            </Box>
          ))}
        </Box>
      </Box>
    )}
    <Box
      component="img"
      src={src}
      alt={alt}
      // Never draggable: Chrome tags an <img> drag as "Files",
      // so dragging it trips the chat's drop-to-send zone and would queue the
      // screenshot back to the customer. Text drag-select still works.
      draggable={false}
      onDragStart={(e) => e.preventDefault()}
      onClick={(e) => e.stopPropagation()}
      onDoubleClick={(e) =>
        view.s > 1 ? setView({ s: 1, x: 0, y: 0 }) : zoomAt(2.5, e.clientX, e.clientY)
      }
      onWheel={(e) => zoomAt(Math.exp(-e.deltaY * 0.01), e.clientX, e.clientY)}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      sx={{
        maxWidth: "100%",
        maxHeight: "90vh",
        objectFit: "contain",
        borderRadius: "8px",
        boxShadow: "0 20px 80px rgba(0,0,0,0.4)",
        touchAction: "none",
        userSelect: "none",
        WebkitUserDrag: "none",
        cursor: view.s > 1 ? "grab" : "zoom-in",
        transform: `translate(${view.x}px, ${view.y}px) scale(${view.s})`,
        transition: pointers.current.size ? "none" : "transform 0.12s ease-out",
      }}
    />
    </>
  );
}

// ── Outgoing file preview ────────────────────────────────────────────────────
// Nothing reaches the customer's phone until Send is pressed here. Every path
// into an upload (attach menu, drag-drop, camera) lands on this screen first,
// so a mis-dropped file is a cancel instead of an unsendable WhatsApp message.
function FilePreviewDialog({
  pending,
  caption,
  sending,
  onCaptionChange,
  onSend,
  onCancel,
}) {
  useEffect(() => {
    if (!pending) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape" && !sending) onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pending, sending, onCancel]);

  if (!pending) return null;
  const { file, url } = pending;
  const isImage = file.type.startsWith("image/");
  const isVideo = file.type.startsWith("video/");

  return (
    <Box
      sx={{
        position: "fixed",
        inset: 0,
        zIndex: 1900,
        background: "rgba(17,27,33,0.97)",
        display: "flex",
        flexDirection: "column",
      }}
    >
      {/* Header */}
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          gap: "10px",
          padding: "12px 14px",
          paddingTop: "max(12px, env(safe-area-inset-top, 12px))",
          color: "#fff",
          flexShrink: 0,
        }}
      >
        <Box
          component="button"
          type="button"
          onClick={onCancel}
          disabled={sending}
          aria-label="Cancel"
          title="Cancel"
          sx={{
            width: 38,
            height: 38,
            borderRadius: "50%",
            border: "none",
            background: "rgba(255,255,255,0.12)",
            color: "#fff",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            cursor: sending ? "not-allowed" : "pointer",
            flexShrink: 0,
          }}
        >
          <X size={20} />
        </Box>
        <Box sx={{ minWidth: 0 }}>
          <Box
            sx={{
              fontSize: 14,
              fontWeight: 700,
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
            }}
          >
            {file.name}
          </Box>
          <Box sx={{ fontSize: 12, opacity: 0.65 }}>
            {formatBytes(file.size)}
          </Box>
        </Box>
      </Box>

      {/* Preview */}
      <Box
        sx={{
          flex: 1,
          minHeight: 0,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: "8px 16px",
          overflow: "auto",
        }}
      >
        {isImage ? (
          <Box
            component="img"
            src={url}
            alt={file.name}
            sx={{
              maxWidth: "100%",
              maxHeight: "100%",
              objectFit: "contain",
              borderRadius: "8px",
            }}
          />
        ) : isVideo ? (
          <Box
            component="video"
            src={url}
            controls
            playsInline
            sx={{
              maxWidth: "100%",
              maxHeight: "100%",
              borderRadius: "8px",
              background: "#000",
            }}
          />
        ) : (
          <Box
            sx={{
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              gap: "12px",
              color: "rgba(255,255,255,0.85)",
            }}
          >
            <FileText size={72} strokeWidth={1.4} />
            <Box sx={{ fontSize: 13, textAlign: "center", maxWidth: 280 }}>
              {file.name}
            </Box>
          </Box>
        )}
      </Box>

      {/* Caption + send */}
      <Box
        sx={{
          display: "flex",
          alignItems: "flex-end",
          gap: "10px",
          padding: "10px 14px",
          paddingBottom: "max(12px, env(safe-area-inset-bottom, 12px))",
          flexShrink: 0,
        }}
      >
        <Box
          component="textarea"
          value={caption}
          onChange={(e) => onCaptionChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              onSend();
            }
          }}
          placeholder="Add a caption"
          rows={1}
          disabled={sending}
          spellCheck
          lang="en-IN"
          autoCorrect="on"
          autoCapitalize="sentences"
          sx={{
            flex: 1,
            minWidth: 0,
            resize: "none",
            border: "none",
            outline: "none",
            borderRadius: "22px",
            background: "rgba(255,255,255,0.12)",
            color: "#fff",
            padding: "12px 16px",
            fontFamily: "inherit",
            fontSize: "16px",
            lineHeight: 1.35,
            maxHeight: "108px",
            "&::placeholder": { color: "rgba(255,255,255,0.5)" },
          }}
        />
        <Box
          component="button"
          type="button"
          onClick={onSend}
          disabled={sending}
          aria-label="Send file"
          title="Send file"
          sx={{ ...chatStyles.sendBtn, opacity: sending ? 0.55 : 1 }}
        >
          <Send size={18} strokeWidth={2.5} />
        </Box>
      </Box>
    </Box>
  );
}

// ── Saved replies ────────────────────────────────────────────────────────────
function SavedRepliesPanel({
  replies,
  title,
  message,
  file,
  saving,
  sendingReplyId,
  onTitleChange,
  onMessageChange,
  onPickFile,
  onClearFile,
  onSave,
  onInsert,
  onSend,
  onDelete,
  onClose,
}) {
  const canSave = Boolean(title.trim() && (message.trim() || file));

  return (
    <Box
      sx={{
        background: WA.bgSidebar,
        borderTop: `1px solid ${WA.border}`,
        boxShadow: "0 -8px 24px rgba(17,27,33,0.08)",
        zIndex: 3,
        flexShrink: 0,
        "@media (max-width: 768px)": {
          borderRadius: "16px 16px 0 0",
          overflow: "hidden",
          maxHeight: "58dvh",
          display: "flex",
          flexDirection: "column",
        },
      }}
    >
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "10px 12px",
          borderBottom: `1px solid ${WA.border}`,
        }}
      >
        <Typography
          sx={{ fontSize: 14, fontWeight: 700, color: WA.textPrimary }}
        >
          Saved replies
        </Typography>
        <Box
          component="button"
          type="button"
          onClick={onClose}
          aria-label="Close saved replies"
          sx={{ ...chatStyles.iconCircleBtn, width: 32, height: 32 }}
        >
          <X size={17} />
        </Box>
      </Box>

      <Box
        sx={{
          maxHeight: "230px",
          overflowY: "auto",
          padding: replies.length ? "6px 8px" : "12px",
          borderBottom: `1px solid ${WA.border}`,
          "@media (max-width: 768px)": {
            maxHeight: "30dvh",
            flex: "1 1 auto",
            padding: replies.length ? "6px" : "12px",
          },
        }}
      >
        {replies.length === 0 ? (
          <Typography sx={{ fontSize: 13, color: WA.textSub }}>
            No saved replies yet.
          </Typography>
        ) : (
          replies.map((reply) => {
            const mediaUrl = resolveMediaUrl(reply.media_url);
            const isSending = Number(sendingReplyId) === Number(reply.id);
            return (
              <Box
                key={reply.id}
                sx={{
                  display: "grid",
                  gridTemplateColumns: mediaUrl ? "44px 1fr auto" : "1fr auto",
                  gap: "10px",
                  alignItems: "center",
                  padding: "8px",
                  borderRadius: "8px",
                  "&:hover": { background: WA.bgHeader },
                  "@media (max-width: 520px)": {
                    gridTemplateColumns: mediaUrl
                      ? "40px minmax(0, 1fr) auto"
                      : "minmax(0, 1fr) auto",
                    gap: "8px",
                  },
                }}
              >
                {mediaUrl && (
                  <Box
                    component="img"
                    src={mediaUrl}
                    alt={reply.title}
                    sx={{
                      width: 44,
                      height: 44,
                      borderRadius: "6px",
                      objectFit: "cover",
                      border: `1px solid ${WA.border}`,
                    }}
                  />
                )}
                <Box sx={{ minWidth: 0 }}>
                  <Typography
                    sx={{
                      fontSize: 13,
                      fontWeight: 700,
                      color: WA.textPrimary,
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {reply.title}
                  </Typography>
                  <Typography
                    sx={{
                      fontSize: 12,
                      color: WA.textSub,
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {reply.message || (mediaUrl ? "Photo reply" : "")}
                  </Typography>
                </Box>
                <Box
                  sx={{
                    display: "flex",
                    alignItems: "center",
                    gap: "4px",
                    justifyContent: "flex-end",
                    "@media (max-width: 520px)": {
                      gridColumn: "auto",
                      justifyContent: "flex-end",
                    },
                  }}
                >
                  <Box
                    component="button"
                    type="button"
                    onClick={() => (mediaUrl ? onSend(reply) : onInsert(reply))}
                    disabled={mediaUrl ? isSending : !reply.message}
                    sx={{
                      border: `1px solid ${WA.borderMid}`,
                      background: WA.bgSidebar,
                      color: WA.textPrimary,
                      borderRadius: "16px",
                      height: 30,
                      padding: "0 11px",
                      fontSize: 12,
                      fontWeight: 700,
                      cursor:
                        mediaUrl || reply.message ? "pointer" : "not-allowed",
                      opacity: mediaUrl || reply.message ? 1 : 0.45,
                    }}
                  >
                    {mediaUrl ? "Send" : "Use"}
                  </Box>
                  <Box
                    component="button"
                    type="button"
                    onClick={() => onSend(reply)}
                    disabled={isSending}
                    title="Send saved reply"
                    aria-label="Send saved reply"
                    sx={{
                      ...chatStyles.iconCircleBtn,
                      width: 32,
                      height: 32,
                      color: WA.greenDark,
                      opacity: isSending ? 0.55 : 1,
                    }}
                  >
                    <Send size={15} />
                  </Box>
                  <Box
                    component="button"
                    type="button"
                    onClick={() => onDelete(reply)}
                    title="Delete saved reply"
                    aria-label="Delete saved reply"
                    sx={{
                      ...chatStyles.iconCircleBtn,
                      width: 32,
                      height: 32,
                      color: "#C62828",
                    }}
                  >
                    <Trash2 size={15} />
                  </Box>
                </Box>
              </Box>
            );
          })
        )}
      </Box>

      <Box
        sx={{
          display: "grid",
          gridTemplateColumns: "180px 1fr auto",
          gap: "8px",
          alignItems: "end",
          padding: "10px 12px",
          background: WA.bgHeader,
          "@media (max-width: 768px)": {
            gridTemplateColumns: "1fr",
            gap: "7px",
            padding: "9px 10px max(9px, env(safe-area-inset-bottom, 9px))",
          },
        }}
      >
        <Box
          component="input"
          value={title}
          onChange={(e) => onTitleChange(e.target.value)}
          placeholder="Reply title"
          spellCheck
          lang="en-IN"
          sx={{
            width: "100%",
            border: `1px solid ${WA.borderMid}`,
            borderRadius: "8px",
            padding: "9px 10px",
            font: "inherit",
            fontSize: 13,
            background: WA.bgField,
            color: WA.textPrimary,
            outline: "none",
            boxSizing: "border-box",
          }}
        />
        <Box
          component="textarea"
          value={message}
          onChange={(e) => onMessageChange(e.target.value)}
          placeholder="Saved message"
          rows={1}
          spellCheck
          lang="en-IN"
          autoCorrect="on"
          autoCapitalize="sentences"
          sx={{
            width: "100%",
            minHeight: 38,
            maxHeight: 84,
            border: `1px solid ${WA.borderMid}`,
            borderRadius: "8px",
            padding: "8px 10px",
            font: "inherit",
            fontSize: 13,
            lineHeight: 1.35,
            background: WA.bgField,
            color: WA.textPrimary,
            resize: "vertical",
            outline: "none",
            boxSizing: "border-box",
          }}
        />
        <Box
          sx={{
            display: "flex",
            alignItems: "center",
            gap: "6px",
            minWidth: 0,
            "@media (max-width: 768px)": {
              justifyContent: "space-between",
            },
          }}
        >
          {file && (
            <Typography
              sx={{
                maxWidth: 150,
                fontSize: 11,
                color: WA.textSub,
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
                "@media (max-width: 768px)": {
                  maxWidth: "calc(100vw - 170px)",
                },
              }}
              title={file.name}
            >
              {file.name}
            </Typography>
          )}
          {file && (
            <Box
              component="button"
              type="button"
              onClick={onClearFile}
              aria-label="Remove saved reply photo"
              sx={{ ...chatStyles.iconCircleBtn, width: 32, height: 32 }}
            >
              <X size={15} />
            </Box>
          )}
          <Box
            component="button"
            type="button"
            onClick={onPickFile}
            aria-label="Attach saved reply photo"
            title="Attach saved reply photo"
            sx={{ ...chatStyles.iconCircleBtn, width: 36, height: 36 }}
          >
            <ImagePlus size={17} />
          </Box>
          <Box
            component="button"
            type="button"
            onClick={onSave}
            disabled={saving || !canSave}
            aria-label="Save reply"
            title="Save reply"
            sx={{
              ...chatStyles.sendBtn,
              width: 38,
              height: 38,
              opacity: saving || !canSave ? 0.55 : 1,
            }}
          >
            <Save size={16} />
          </Box>
        </Box>
      </Box>
    </Box>
  );
}

function ChatToast({ toast, onClose }) {
  if (!toast) return null;
  const colors =
    toast.type === "error"
      ? { bg: "#FCEBEB", border: "#F2B8B5", text: "#8A1C1C" }
      : { bg: "#E8F5E9", border: "#B8E0C1", text: "#1B5E20" };
  return (
    <Box
      sx={{
        position: "absolute",
        left: "50%",
        bottom: "86px",
        transform: "translateX(-50%)",
        zIndex: 20,
        maxWidth: "min(420px, calc(100% - 28px))",
        display: "flex",
        alignItems: "center",
        gap: "10px",
        padding: "10px 12px",
        borderRadius: "8px",
        background: colors.bg,
        border: `1px solid ${colors.border}`,
        color: colors.text,
        boxShadow: "0 10px 30px rgba(17,27,33,0.16)",
        fontSize: 13,
        fontWeight: 700,
        "@media (max-width: 768px)": {
          bottom: "132px",
        },
      }}
    >
      <span style={{ flex: 1 }}>{toast.message}</span>
      <Box
        component="button"
        type="button"
        onClick={onClose}
        aria-label="Close notification"
        sx={{
          border: "none",
          background: "transparent",
          color: "inherit",
          cursor: "pointer",
          padding: 0,
          display: "flex",
        }}
      >
        <X size={15} />
      </Box>
    </Box>
  );
}

function SlashSavedReplyPanel({ query, replies, sendingReplyId, onSend }) {
  const needle = (query || "").trim().toLowerCase();
  const filtered = replies
    .filter((reply) => {
      if (!needle) return true;
      return String(reply.title || "")
        .toLowerCase()
        .includes(needle);
    })
    .slice(0, 6);

  return (
    <Box
      sx={{
        margin: "0 12px 8px",
        background: WA.bgSidebar,
        border: `1px solid ${WA.border}`,
        borderRadius: "10px",
        boxShadow: "0 12px 32px rgba(17,27,33,0.12)",
        overflow: "hidden",
        zIndex: 4,
        flexShrink: 0,
        "@media (max-width: 768px)": {
          margin: "0 10px 7px",
          borderRadius: "14px",
          maxHeight: "34dvh",
        },
      }}
    >
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          gap: "8px",
          padding: "8px 10px",
          color: WA.textSub,
          fontSize: 12,
          borderBottom: `1px solid ${WA.border}`,
          background: WA.bgHeader,
        }}
      >
        <Search size={14} />
        <span>
          {needle ? `Saved replies matching "${query}"` : "Saved replies"}
        </span>
      </Box>
      {filtered.length === 0 ? (
        <Typography sx={{ p: "10px 12px", fontSize: 13, color: WA.textSub }}>
          No saved reply found.
        </Typography>
      ) : (
        filtered.map((reply) => {
          const mediaUrl = resolveMediaUrl(reply.media_url);
          const isSending = Number(sendingReplyId) === Number(reply.id);
          return (
            <Box
              key={reply.id}
              component="button"
              type="button"
              onClick={() => onSend(reply)}
              disabled={isSending}
              sx={{
                width: "100%",
                border: "none",
                borderBottom: `1px solid ${WA.border}`,
                background: WA.bgSidebar,
                padding: "9px 10px",
                display: "grid",
                gridTemplateColumns: mediaUrl ? "36px 1fr auto" : "1fr auto",
                gap: "9px",
                alignItems: "center",
                textAlign: "left",
                cursor: isSending ? "wait" : "pointer",
                "&:hover": { background: WA.bgHeader },
                "&:last-of-type": { borderBottom: "none" },
              }}
            >
              {mediaUrl && (
                <Box
                  component="img"
                  src={mediaUrl}
                  alt={reply.title}
                  sx={{
                    width: 36,
                    height: 36,
                    borderRadius: "6px",
                    objectFit: "cover",
                    border: `1px solid ${WA.border}`,
                  }}
                />
              )}
              <Box sx={{ minWidth: 0 }}>
                <Typography
                  sx={{
                    fontSize: 13,
                    fontWeight: 700,
                    color: WA.textPrimary,
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                  }}
                >
                  {reply.title}
                </Typography>
                <Typography
                  sx={{
                    fontSize: 12,
                    color: WA.textSub,
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                  }}
                >
                  {reply.message || (mediaUrl ? "Photo reply" : "")}
                </Typography>
              </Box>
              <Send size={15} color={WA.greenDark} />
            </Box>
          );
        })
      )}
    </Box>
  );
}

// The "+" tray. On phones this is the only home for the secondary actions —
// camera and saved replies have no composer button there, so the two items
// below are phone-only rather than duplicating buttons that are already
// visible on desktop.
function AttachMenu({
  onProduct,
  onPost,
  onPayment,
  onFile,
  onCamera,
  onSavedReplies,
  onClose,
}) {
  const itemSx = {
    border: `1px solid ${WA.borderMid}`,
    background: WA.bgHeader,
    borderRadius: "10px",
    padding: "12px",
    display: "flex",
    alignItems: "center",
    gap: "10px",
    cursor: "pointer",
    color: WA.textPrimary,
    fontWeight: 700,
    fontSize: 13,
    minWidth: 0,
    "@media (max-width: 620px)": {
      flexDirection: "column",
      justifyContent: "center",
      gap: "5px",
      minHeight: 68,
      padding: "9px 6px",
      fontSize: 12,
      lineHeight: 1.15,
    },
  };
  const phoneOnlyItemSx = {
    ...itemSx,
    "@media (min-width: 769px)": { display: "none" },
  };

  return (
    <Box
      sx={{
        margin: "0 12px 8px",
        background: WA.bgSidebar,
        border: `1px solid ${WA.border}`,
        borderRadius: "12px",
        boxShadow: "0 12px 32px rgba(17,27,33,0.14)",
        padding: "8px",
        display: "grid",
        gridTemplateColumns: "1fr 1fr 1fr",
        gap: "8px",
        zIndex: 4,
        flexShrink: 0,
        position: "relative",
        "@media (max-width: 620px)": {
          margin: "0 10px 7px",
          gridTemplateColumns: "repeat(3, minmax(0, 1fr))",
          gap: "7px",
          padding: "9px 34px 9px 9px",
          borderRadius: "14px",
        },
      }}
    >
      <Box component="button" type="button" onClick={onProduct} sx={itemSx}>
        <Package size={18} color={WA.greenDark} />
        Product
      </Box>
      <Box component="button" type="button" onClick={onPost} sx={itemSx}>
        <Megaphone size={18} color={WA.greenDark} />
        Post
      </Box>
      <Box component="button" type="button" onClick={onPayment} sx={itemSx}>
        <QrCode size={18} color={WA.greenDark} />
        Payment
      </Box>
      <Box component="button" type="button" onClick={onFile} sx={itemSx}>
        <FolderOpen size={18} color={WA.greenDark} />
        File
      </Box>
      <Box
        component="button"
        type="button"
        onClick={onCamera}
        sx={phoneOnlyItemSx}
      >
        <Camera size={18} color={WA.greenDark} />
        Camera
      </Box>
      <Box
        component="button"
        type="button"
        onClick={onSavedReplies}
        sx={phoneOnlyItemSx}
      >
        <Bookmark size={18} color={WA.greenDark} />
        Saved
      </Box>
      <Box
        component="button"
        type="button"
        onClick={onClose}
        aria-label="Close attach menu"
        sx={{
          position: "absolute",
          right: 16,
          top: 10,
          border: "none",
          background: "transparent",
          color: WA.textSub,
          cursor: "pointer",
          display: "flex",
          "@media (max-width: 620px)": {
            right: 8,
            top: 8,
            width: 24,
            height: 24,
            alignItems: "center",
            justifyContent: "center",
            borderRadius: "50%",
            background: WA.bgHeader,
          },
        }}
      >
        <X size={15} />
      </Box>
    </Box>
  );
}

function PaymentRequestPanel({
  amount,
  sending,
  onAmountChange,
  onSend,
  onClose,
}) {
  return (
    <Box
      sx={{
        margin: "0 12px 8px",
        background: WA.bgSidebar,
        border: `1px solid ${WA.border}`,
        borderRadius: "12px",
        boxShadow: "0 12px 32px rgba(17,27,33,0.14)",
        overflow: "hidden",
        zIndex: 4,
        flexShrink: 0,
        "@media (max-width: 768px)": {
          margin: "0 10px 7px",
          borderRadius: "14px",
        },
      }}
    >
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          gap: "8px",
          padding: "10px 12px",
          borderBottom: `1px solid ${WA.border}`,
          background: WA.bgHeader,
        }}
      >
        <QrCode size={17} color={WA.greenDark} />
        <Typography
          sx={{ flex: 1, fontSize: 14, fontWeight: 700, color: WA.textPrimary }}
        >
          UPI payment
        </Typography>
        <Box
          component="button"
          type="button"
          onClick={onClose}
          aria-label="Close payment request"
          sx={{ ...chatStyles.iconCircleBtn, width: 32, height: 32 }}
        >
          <X size={16} />
        </Box>
      </Box>
      <Box
        sx={{
          display: "grid",
          gridTemplateColumns: "1fr auto",
          gap: "8px",
          padding: "12px",
          alignItems: "center",
          "@media (max-width: 520px)": { gridTemplateColumns: "1fr" },
        }}
      >
        <Box
          sx={{
            display: "flex",
            alignItems: "center",
            gap: "8px",
            border: `1px solid ${WA.borderMid}`,
            borderRadius: "10px",
            padding: "0 10px",
            background: WA.bgSidebar,
            minHeight: 42,
          }}
        >
          <IndianRupee size={16} color={WA.textSub} />
          <Box
            component="input"
            type="number"
            min="1"
            step="1"
            value={amount}
            onChange={(e) => onAmountChange(e.target.value)}
            placeholder="Enter amount"
            sx={{
              flex: 1,
              minWidth: 0,
              border: "none",
              outline: "none",
              background: "transparent",
              font: "inherit",
              fontSize: 15,
              color: WA.textPrimary,
            }}
          />
        </Box>
        <Box
          component="button"
          type="button"
          onClick={onSend}
          disabled={sending || !Number(amount)}
          sx={{
            ...chatStyles.sendBtn,
            borderRadius: "10px",
            width: "auto",
            minWidth: 104,
            height: 42,
            gap: "7px",
            padding: "0 14px",
            opacity: sending || !Number(amount) ? 0.55 : 1,
          }}
        >
          <Send size={16} />
          Send
        </Box>
      </Box>
    </Box>
  );
}

function ProductPickerPanel({
  query,
  products,
  loading,
  sendingProductKey,
  onQueryChange,
  onSendProduct,
  onClose,
}) {
  return (
    <Box
      sx={{
        margin: "0 12px 8px",
        background: WA.bgSidebar,
        border: `1px solid ${WA.border}`,
        borderRadius: "12px",
        boxShadow: "0 12px 32px rgba(17,27,33,0.14)",
        overflow: "hidden",
        zIndex: 4,
        flexShrink: 0,
        "@media (max-width: 768px)": {
          margin: "0 10px 7px",
          borderRadius: "14px",
          maxHeight: "42dvh",
          display: "flex",
          flexDirection: "column",
        },
      }}
    >
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          gap: "8px",
          padding: "9px 10px",
          borderBottom: `1px solid ${WA.border}`,
          background: WA.bgHeader,
        }}
      >
        <Search size={16} color={WA.textSub} />
        <Box
          component="input"
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          autoFocus
          placeholder="Search product or SKU"
          sx={{
            flex: 1,
            border: "none",
            outline: "none",
            background: "transparent",
            font: "inherit",
            fontSize: 16,
            color: WA.textPrimary,
            minWidth: 0,
          }}
        />
        <Box
          component="button"
          type="button"
          onClick={onClose}
          aria-label="Close product picker"
          sx={{ ...chatStyles.iconCircleBtn, width: 32, height: 32 }}
        >
          <X size={16} />
        </Box>
      </Box>
      <Box
        sx={{
          maxHeight: "280px",
          overflowY: "auto",
          "@media (max-width: 768px)": {
            maxHeight: "32dvh",
            flex: "1 1 auto",
          },
        }}
      >
        {loading ? (
          <Typography sx={{ p: "12px", fontSize: 13, color: WA.textSub }}>
            Loading products…
          </Typography>
        ) : products.length === 0 ? (
          <Typography sx={{ p: "12px", fontSize: 13, color: WA.textSub }}>
            No products found.
          </Typography>
        ) : (
          products.map((product) => {
            const key = product.sku || product.id || product.name;
            const imageUrl = resolveMediaUrl(product.image_url);
            const isSending = String(sendingProductKey) === String(key);
            return (
              <Box
                key={key}
                component="button"
                type="button"
                onClick={() => onSendProduct(product)}
                disabled={isSending}
                sx={{
                  width: "100%",
                  border: "none",
                  borderBottom: `1px solid ${WA.border}`,
                  background: WA.bgSidebar,
                  padding: "9px 10px",
                  display: "grid",
                  gridTemplateColumns: imageUrl ? "42px 1fr auto" : "1fr auto",
                  gap: "10px",
                  alignItems: "center",
                  textAlign: "left",
                  cursor: isSending ? "wait" : "pointer",
                  "&:hover": { background: WA.bgHeader },
                  "@media (max-width: 520px)": {
                    gridTemplateColumns: imageUrl
                      ? "38px minmax(0, 1fr) 28px"
                      : "minmax(0, 1fr) 28px",
                    padding: "8px 9px",
                    gap: "8px",
                  },
                }}
              >
                {imageUrl && (
                  <Box
                    component="img"
                    src={imageUrl}
                    alt={product.name}
                    sx={{
                      width: 42,
                      height: 42,
                      borderRadius: "7px",
                      objectFit: "cover",
                      border: `1px solid ${WA.border}`,
                      "@media (max-width: 520px)": {
                        width: 38,
                        height: 38,
                      },
                    }}
                  />
                )}
                <Box sx={{ minWidth: 0 }}>
                  <Typography
                    sx={{
                      fontSize: 13,
                      fontWeight: 700,
                      color: WA.textPrimary,
                      whiteSpace: "nowrap",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                  >
                    {product.name}
                  </Typography>
                  <Typography
                    sx={{
                      fontSize: 12,
                      color: WA.textSub,
                      whiteSpace: "nowrap",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                  >
                    {product.sku || "No SKU"} ·{" "}
                    {product.price_display || "Price unavailable"}
                  </Typography>
                </Box>
                <Send size={15} color={WA.greenDark} />
              </Box>
            );
          })
        )}
      </Box>
    </Box>
  );
}

// Picking one of OUR already-published Facebook/Instagram posts to forward.
// Same shell as the product picker so it behaves identically on a phone; the
// body is a thumbnail grid instead of a list, because a post is chosen by
// looking at it, not by reading its caption.
const POST_PLATFORMS = [
  { id: "facebook", label: "Facebook" },
  { id: "instagram", label: "Instagram" },
];

function PostPickerPanel({
  platform,
  query,
  posts,
  loading,
  sendingPostId,
  onPlatformChange,
  onQueryChange,
  onSendPost,
  onClose,
}) {
  return (
    <Box
      sx={{
        margin: "0 12px 8px",
        background: WA.bgSidebar,
        border: `1px solid ${WA.border}`,
        borderRadius: "12px",
        boxShadow: "0 12px 32px rgba(17,27,33,0.14)",
        overflow: "hidden",
        zIndex: 4,
        flexShrink: 0,
        display: "flex",
        flexDirection: "column",
        "@media (max-width: 768px)": {
          margin: "0 10px 7px",
          borderRadius: "14px",
          maxHeight: "52dvh",
        },
      }}
    >
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          gap: "8px",
          padding: "9px 10px",
          borderBottom: `1px solid ${WA.border}`,
          background: WA.bgHeader,
        }}
      >
        <Search size={16} color={WA.textSub} />
        <Box
          component="input"
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          autoFocus
          placeholder="Search posts by product or caption"
          sx={{
            flex: 1,
            border: "none",
            outline: "none",
            background: "transparent",
            font: "inherit",
            fontSize: 16,
            color: WA.textPrimary,
            minWidth: 0,
          }}
        />
        <Box
          component="button"
          type="button"
          onClick={onClose}
          aria-label="Close post picker"
          sx={{ ...chatStyles.iconCircleBtn, width: 32, height: 32 }}
        >
          <X size={16} />
        </Box>
      </Box>

      {/* Platform tabs */}
      <Box
        sx={{
          display: "flex",
          gap: "6px",
          padding: "7px 10px",
          borderBottom: `1px solid ${WA.border}`,
        }}
      >
        {POST_PLATFORMS.map((p) => {
          const active = platform === p.id;
          return (
            <Box
              key={p.id}
              component="button"
              type="button"
              onClick={() => onPlatformChange(p.id)}
              sx={{
                flex: 1,
                border: `1px solid ${active ? WA.greenDark : WA.border}`,
                background: active ? WA.greenDark : "transparent",
                color: active ? "#fff" : WA.textSub,
                borderRadius: "999px",
                padding: "6px 10px",
                fontSize: 12.5,
                fontWeight: 700,
                cursor: "pointer",
                minWidth: 0,
              }}
            >
              {p.label}
            </Box>
          );
        })}
      </Box>

      <Box
        sx={{
          maxHeight: "320px",
          overflowY: "auto",
          padding: "8px",
          "@media (max-width: 768px)": { maxHeight: "38dvh", flex: "1 1 auto" },
        }}
      >
        {loading ? (
          <Typography sx={{ p: "10px", fontSize: 13, color: WA.textSub }}>
            Loading posts…
          </Typography>
        ) : posts.length === 0 ? (
          <Typography sx={{ p: "10px", fontSize: 13, color: WA.textSub }}>
            {query ? `No posts match "${query}".` : "No published posts yet."}
          </Typography>
        ) : (
          <Box
            sx={{
              display: "grid",
              gridTemplateColumns: "repeat(3, minmax(0, 1fr))",
              gap: "8px",
              "@media (max-width: 520px)": {
                gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
                gap: "7px",
              },
            }}
          >
            {posts.map((post) => {
              const mediaUrl = resolveMediaUrl(post.media_url);
              const isVideo = post.media_kind === "video";
              const isSending = String(sendingPostId) === String(post.id);
              return (
                <Box
                  key={post.id}
                  component="button"
                  type="button"
                  onClick={() => onSendPost(post)}
                  disabled={isSending}
                  title={post.caption}
                  sx={{
                    border: `1px solid ${WA.border}`,
                    borderRadius: "10px",
                    overflow: "hidden",
                    background: WA.bgHeader,
                    padding: 0,
                    textAlign: "left",
                    cursor: isSending ? "wait" : "pointer",
                    opacity: isSending ? 0.55 : 1,
                    minWidth: 0,
                    "&:hover": { borderColor: WA.greenDark },
                  }}
                >
                  <Box sx={{ position: "relative", aspectRatio: "1 / 1" }}>
                    <Box
                      component={isVideo ? "video" : "img"}
                      src={mediaUrl}
                      {...(isVideo
                        ? { muted: true, playsInline: true, preload: "metadata" }
                        : { alt: post.caption || "Post", loading: "lazy" })}
                      sx={{
                        width: "100%",
                        height: "100%",
                        objectFit: "cover",
                        display: "block",
                        background: WA.border,
                      }}
                    />
                    <Box
                      sx={{
                        position: "absolute",
                        top: 4,
                        right: 4,
                        display: "flex",
                        alignItems: "center",
                        gap: "3px",
                        background: "rgba(17,27,33,0.62)",
                        color: "#fff",
                        borderRadius: "6px",
                        padding: "2px 5px",
                        fontSize: 10,
                        fontWeight: 700,
                      }}
                    >
                      {isVideo ? <Film size={11} /> : <ImagePlus size={11} />}
                      {isVideo ? "Video" : "Photo"}
                    </Box>
                    {isSending && (
                      <Box
                        sx={{
                          position: "absolute",
                          inset: 0,
                          display: "grid",
                          placeItems: "center",
                          background: "rgba(255,255,255,0.65)",
                          color: WA.greenDark,
                          fontSize: 11,
                          fontWeight: 700,
                        }}
                      >
                        Sending…
                      </Box>
                    )}
                  </Box>
                  <Typography
                    sx={{
                      fontSize: 11.5,
                      color: WA.textSub,
                      padding: "5px 6px 6px",
                      display: "-webkit-box",
                      WebkitLineClamp: 2,
                      WebkitBoxOrient: "vertical",
                      overflow: "hidden",
                      lineHeight: 1.3,
                      minHeight: "2.6em",
                    }}
                  >
                    {post.caption || "No caption"}
                  </Typography>
                </Box>
              );
            })}
          </Box>
        )}
      </Box>
    </Box>
  );
}

// ── Message bubble ────────────────────────────────────────────────────────────
function QuotedReply({ replyTo, onJump }) {
  if (!replyTo) return null;
  if (replyTo.missing || replyTo.matched_approximately) return null;
  const who =
    replyTo.sender === "user"
      ? "Customer"
      : replyTo.sender === "unknown"
        ? "Quoted message"
        : "You";
  const text =
    replyTo.text ||
    (replyTo.wa_id
      ? `WhatsApp message ${String(replyTo.wa_id).slice(-10)}`
      : "(message)");
  return (
    <Box
      onClick={replyTo.wa_id && onJump ? () => onJump(replyTo.wa_id) : undefined}
      sx={{
        borderLeft: `3px solid ${WA.greenDark}`,
        background: "rgba(0,0,0,0.04)",
        borderRadius: "6px",
        px: "8px",
        py: "4px",
        mb: "4px",
        maxWidth: "100%",
        cursor: replyTo.wa_id && onJump ? "pointer" : "default",
      }}
    >
      <Box sx={{ fontSize: 11, fontWeight: 700, color: WA.greenDark }}>
        {who}
      </Box>
      <Box
        sx={{
          fontSize: 12,
          color: WA.textSub,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
          maxWidth: 240,
        }}
      >
        {text}
      </Box>
    </Box>
  );
}

function MessageBubble({ msg: rawMsg, onPreview, operatorImage, onReply, onJump }) {
  const meta = parseMeta(rawMsg.meta);
  // A staff-sent template is a real outgoing message: show it as one, in full.
  const msg =
    rawMsg.sender === "system" && meta.flow === "operator_template"
      ? {
          ...rawMsg,
          sender: "ai",
          message: (rawMsg.message || "").replace(/^\[template:[^\]]*\]\s*/, ""),
        }
      : rawMsg;
  const { sender } = msg;
  const replyTo = meta.reply_to || null;
  const canReply = sender !== "system" && msg.wa_message_id && onReply;
  const isOperator =
    sender === "ai" &&
    (meta.operator === true ||
      meta.operator === 1 ||
      OPERATOR_FLOWS.includes(meta.flow));
  const hasMedia = Boolean(
    meta.media_url ||
    meta.public_url ||
    meta.url ||
    meta.link ||
    meta.file_url ||
    meta.image_url ||
    meta.qr_url,
  );
  const hasProductLinkPreview =
    meta.flow === "operator_product_share" && meta.product_link && !hasMedia;
  const hasCatalogueOrder =
    meta.flow === "catalogue_order" &&
    Array.isArray(meta.items) &&
    meta.items.length > 0;
  // Only show the text if it's NOT a pure media placeholder string. The
  // catalogue-order stub ("[catalogue_order] …") is the card's own summary, so
  // showing it above the card would print the order twice.
  const showText =
    msg.message &&
    !hasCatalogueOrder &&
    (!hasMedia || !isMediaPlaceholder(msg.message));
  // Any attachment-shaped body: the bubble gets card padding rather than text padding.
  const hasRichCard = hasMedia || hasProductLinkPreview || hasCatalogueOrder;

  // ── System messages ────────────────────────────────────────────────────────
  if (sender === "system") {
    const isPaymentQr = meta.flow === "payment_qr" && meta.qr_url;
    const paymentUrl = meta.payment_url || "";

    // Internal warning banner — never sent to the customer, only shown to staff
    // reading the thread. Distinct from the ordinary system bubble (which is
    // already faintly amber) so a routing change can't be skimmed past.
    if (meta.level === "warning") {
      return (
        <Box sx={{ ...chatStyles.msgWrapper("system"), my: "8px" }}>
          <Box
            sx={{
              display: "flex", alignItems: "flex-start", gap: "8px",
              maxWidth: "88%", padding: "8px 12px", borderRadius: "8px",
              background: "rgba(245,158,11,0.14)",
              border: "1px solid rgba(245,158,11,0.55)",
              borderLeft: "4px solid #f59e0b",
              fontSize: "12.5px", lineHeight: 1.45,
              color: WA.textPrimary, textAlign: "left",
            }}
          >
            <span style={{ fontSize: "14px", lineHeight: 1.2 }}>⚠️</span>
            <span>
              <b style={{ color: "#b45309" }}>
                {meta.flow === "wholesale_handover"
                  ? "Forwarded to Wholesale Agent"
                  : "Internal notice"}
              </b>
              <span style={{ opacity: 0.6, fontWeight: 600 }}> · admin only</span>
              <br />
              {msg.message.replace(/^\[[a-z_]+\]\s*/i, "")}
            </span>
          </Box>
        </Box>
      );
    }

    return (
      <Box sx={{ ...chatStyles.msgWrapper("system"), my: "6px" }}>
        <Box
          sx={{
            ...chatStyles.bubble("system"),
            display: "inline-flex",
            flexDirection: "column",
            alignItems: "center",
            gap: hasMedia || isPaymentQr ? "8px" : 0,
            maxWidth:
              hasMedia || isPaymentQr
                ? "320px"
                : chatStyles.bubble("system").maxWidth,
            textAlign: hasMedia
              ? "left"
              : chatStyles.bubble("system").textAlign,
          }}
        >
          {(isPaymentQr || showText) && (
            <span>
              {isPaymentQr
                ? `Payment QR for ${meta.order_id || "order"}`
                : msg.message}
            </span>
          )}

          {isPaymentQr && (
            <Box
              component="img"
              src={resolveMediaUrl(meta.qr_url)}
              alt="Payment QR"
              sx={{
                width: "190px",
                maxWidth: "100%",
                borderRadius: "8px",
                border: `1px solid ${WA.borderMid}`,
                background: "#fff",
              }}
            />
          )}

          {isPaymentQr && paymentUrl && (
            <Box
              component="a"
              href={paymentUrl}
              target="_blank"
              rel="noreferrer"
              sx={{
                color: WA.greenDark,
                fontWeight: 700,
                textDecoration: "none",
              }}
            >
              Open Razorpay link
            </Box>
          )}

          {hasMedia && !isPaymentQr && (
            <MediaAttachment meta={meta} onPreview={onPreview} />
          )}
        </Box>
      </Box>
    );
  }

  // ── User / AI messages ─────────────────────────────────────────────────────
  const time = msg.timestamp
    ? new Date(msg.timestamp).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      })
    : "";

  return (
    <Box
      id={msg.wa_message_id ? `wa-${msg.wa_message_id}` : undefined}
      sx={{
        ...chatStyles.msgWrapper(sender),
        "&:hover .fol-reply-btn": { opacity: 1 },
      }}
    >
      <Box
        sx={{
          ...chatStyles.bubble(sender),
          display: "flex",
          flexDirection: "column",
          gap: hasRichCard ? "8px" : 0,
          padding: hasRichCard ? "6px" : chatStyles.bubble(sender).padding,
        }}
      >
        {replyTo && <QuotedReply replyTo={replyTo} onJump={onJump} />}
        {showText && (
          <span style={{ padding: hasRichCard ? "2px 4px" : 0 }}>
            {msg.message}
          </span>
        )}
        {hasMedia && <MediaAttachment meta={meta} onPreview={onPreview} />}
        {hasProductLinkPreview && <ProductLinkPreview meta={meta} />}
        {hasCatalogueOrder && (
          <CatalogueOrderCard meta={meta} onPreview={onPreview} />
        )}
      </Box>
      {canReply && (
        <Box
          component="button"
          type="button"
          className="fol-reply-btn"
          onClick={() => onReply(msg)}
          title="Reply to this message"
          sx={{
            opacity: 0,
            transition: "opacity .12s",
            border: "none",
            background: "transparent",
            cursor: "pointer",
            color: WA.textSub,
            fontSize: 15,
            px: "4px",
            alignSelf: "center",
          }}
        >
          ↩
        </Box>
      )}
      <Box sx={chatStyles.msgMeta(sender)}>
        {sender === "ai" &&
          (isOperator ? (
            <Box
              component="span"
              sx={{
                display: "inline-flex",
                alignItems: "center",
                gap: "3px",
                mr: "2px",
              }}
              title="Sent by a human agent"
            >
              {operatorImage ? (
                <Box
                  component="img"
                  src={operatorImage}
                  alt="agent"
                  sx={{
                    width: 13,
                    height: 13,
                    borderRadius: "50%",
                    objectFit: "cover",
                  }}
                />
              ) : null}
              <span
                style={{ fontSize: 9, fontWeight: 800, color: WA.greenDark }}
              >
                Agent
              </span>
            </Box>
          ) : (
            <span
              title="Sent by AI"
              style={{
                fontSize: 9,
                fontWeight: 800,
                color: "#7C3AED",
                marginRight: 2,
              }}
            >
              🤖 AI
            </span>
          ))}
        <span>{time}</span>
        {sender === "ai" && <Ticks status={msg.status} />}
      </Box>
    </Box>
  );
}

// ── Empty state ───────────────────────────────────────────────────────────────
function EmptyState() {
  return (
    <Box
      sx={{
        flex: 1,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        background: WA.bgChat,
        gap: "16px",
        userSelect: "none",
      }}
    >
      <Box
        sx={{
          width: "100px",
          height: "100px",
          borderRadius: "50%",
          background: WA.greenTint,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: "44px",
        }}
      >
        💬
      </Box>
      <Box sx={{ textAlign: "center" }}>
        <Typography
          sx={{
            fontSize: "22px",
            fontWeight: 500,
            color: WA.textPrimary,
            mb: "8px",
          }}
        >
          DāSh Chat
        </Typography>
        <Typography
          sx={{ fontSize: "14px", color: WA.textSub, maxWidth: "280px" }}
        >
          Select a conversation to start chatting with your customers.
        </Typography>
      </Box>
    </Box>
  );
}

// ── Main component ────────────────────────────────────────────────────────────
export default function ChatWindow({
  chat,
  fillInputRef,
  onBackToList,
  onOpenInfo,
}) {
  const { user } = useUser();
  // Customer chat-app thread ('md:'/'st:' phone)? Then WhatsApp-only bits
  // (24h window) don't apply, and typing/last-seen come from the app.
  const appKind = appThreadKind(chat?.phone);
  const [appInfo, setAppInfo] = useState(null);
  const appTypingAt = useRef(0);
  useEffect(() => {
    setAppInfo(null);
    if (!appKind || !chat?.id) return undefined;
    let alive = true;
    const poll = () =>
      fetchAppSession(chat.id)
        .then((d) => alive && setAppInfo(d))
        .catch(() => {});
    poll();
    const t = setInterval(poll, 4000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [appKind, chat?.id]);
  const [messages, setMessages] = useState([]);
  const [typing, setTyping] = useState(false);
  const typingTimerRef = useRef(null);
  const [input, setInput] = useState("");
  const [replyTo, setReplyTo] = useState(null); // message being quote-replied to
  const [sending, setSending] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [mediaPreview, setMediaPreview] = useState(null);
  const [savedReplies, setSavedReplies] = useState([]);
  const [savedRepliesOpen, setSavedRepliesOpen] = useState(false);
  const [savedRepliesLoaded, setSavedRepliesLoaded] = useState(false);
  const [savedReplyTitle, setSavedReplyTitle] = useState("");
  const [savedReplyMessage, setSavedReplyMessage] = useState("");
  const [savedReplyFile, setSavedReplyFile] = useState(null);
  const [savingReply, setSavingReply] = useState(false);
  const [sendingSavedReplyId, setSendingSavedReplyId] = useState(null);
  const [toast, setToast] = useState(null);
  const [attachMenuOpen, setAttachMenuOpen] = useState(false);
  const [productPickerOpen, setProductPickerOpen] = useState(false);
  const [productQuery, setProductQuery] = useState("");
  const [productResults, setProductResults] = useState([]);
  const [productLoading, setProductLoading] = useState(false);
  const [sendingProductKey, setSendingProductKey] = useState(null);
  const [postPickerOpen, setPostPickerOpen] = useState(false);
  const [postPlatform, setPostPlatform] = useState("facebook");
  const [postQuery, setPostQuery] = useState("");
  const [postIndex, setPostIndex] = useState([]);
  const [postLoading, setPostLoading] = useState(false);
  const [sendingPostId, setSendingPostId] = useState(null);
  // platform → its full index, so switching tabs back and forth is free.
  const postIndexRef = useRef({});
  const [paymentPanelOpen, setPaymentPanelOpen] = useState(false);
  const [paymentAmount, setPaymentAmount] = useState("");
  const [sendingPayment, setSendingPayment] = useState(false);
  const [sendingInvoice, setSendingInvoice] = useState(false);
  const [refiningInput, setRefiningInput] = useState(false);
  const [pendingFile, setPendingFile] = useState(null); // { file, url } awaiting confirm
  const [pendingCaption, setPendingCaption] = useState("");
  const [dragActive, setDragActive] = useState(false);

  const scrollRef = useRef(null);
  const textareaRef = useRef(null);
  const fileInputRef = useRef(null);
  const cameraInputRef = useRef(null);
  const savedReplyFileInputRef = useRef(null);
  const toastTimerRef = useRef(null);

  // Expose fill handle for quick replies
  useEffect(() => {
    if (fillInputRef)
      fillInputRef.current = (text) => {
        setInput(text);
        textareaRef.current?.focus();
      };
    return () => {
      if (fillInputRef) fillInputRef.current = null;
    };
  }, [fillInputRef]);

  const scrollToBottom = useCallback(() => {
    requestAnimationFrame(() => {
      if (scrollRef.current)
        scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    });
  }, []);

  const showToast = useCallback((message, type = "success") => {
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    setToast({ message, type });
    toastTimerRef.current = setTimeout(() => setToast(null), 3200);
  }, []);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    };
  }, []);

  // Clicking a quoted message scrolls to the original and flashes it. Only the
  // last 100 messages are loaded, so an older original just gets a toast.
  const jumpToMessage = useCallback((waId) => {
    const el = document.getElementById(`wa-${waId}`);
    if (!el) {
      showToast("Original message isn't loaded in this view.", "error");
      return;
    }
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.animate(
      [
        { background: "rgba(37,211,102,0.35)" },
        { background: "rgba(37,211,102,0.35)", offset: 0.6 },
        { background: "transparent" },
      ],
      { duration: 1600, easing: "ease-out" },
    );
  }, [showToast]);

  const loadMessages = useCallback(
    async (sessionId, reset = false) => {
      if (!sessionId) return;
      if (reset) setLoading(true);
      try {
        const data = await fetchMessages(sessionId, { limit: 100 });
        setMessages(data);
        setError(null);
        if (reset) setTimeout(scrollToBottom, 60);
      } catch {
        setError("Failed to load messages.");
      } finally {
        setLoading(false);
      }
    },
    [scrollToBottom],
  );

  const loadSavedReplies = useCallback(async () => {
    try {
      const data = await fetchSavedReplies();
      setSavedReplies(data);
      setSavedRepliesLoaded(true);
    } catch (err) {
      setError(err?.response?.data?.detail || "Failed to load saved replies.");
    }
  }, []);

  useEffect(() => {
    if (savedRepliesOpen && !savedRepliesLoaded) loadSavedReplies();
  }, [savedRepliesOpen, savedRepliesLoaded, loadSavedReplies]);

  const slashActive = input.startsWith("/");
  const slashQuery = slashActive ? input.slice(1).trim() : "";

  useEffect(() => {
    if (slashActive && !savedRepliesLoaded) loadSavedReplies();
  }, [slashActive, savedRepliesLoaded, loadSavedReplies]);

  useEffect(() => {
    if (!productPickerOpen) return undefined;
    let cancelled = false;
    setProductLoading(true);
    const timer = setTimeout(async () => {
      try {
        const data = await searchChatProducts(productQuery.trim());
        if (!cancelled) setProductResults(data);
      } catch (err) {
        if (!cancelled) {
          setProductResults([]);
          setError(err?.response?.data?.detail || "Failed to load products.");
        }
      } finally {
        if (!cancelled) setProductLoading(false);
      }
    }, 220);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [productPickerOpen, productQuery]);

  useEffect(() => {
    if (!postPickerOpen) return undefined;
    const cached = postIndexRef.current[postPlatform];
    if (cached) {
      setPostIndex(cached);
      return undefined;
    }
    let cancelled = false;
    setPostLoading(true);
    (async () => {
      try {
        const data = await fetchChatPosts(postPlatform);
        if (cancelled) return;
        postIndexRef.current[postPlatform] = data;
        setPostIndex(data);
      } catch (err) {
        if (cancelled) return;
        setPostIndex([]);
        setError(err?.response?.data?.detail || "Failed to load posts.");
      } finally {
        if (!cancelled) setPostLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [postPickerOpen, postPlatform]);

  const postResults = useMemo(
    () => rankPosts(postIndex, postQuery),
    [postIndex, postQuery],
  );

  useEffect(() => {
    if (!chat?.id) return;
    window.__folActiveChatId = chat.id;
    setMessages([]);
    setError("");
    setInput("");
    setAttachMenuOpen(false);
    setProductPickerOpen(false);
    setPaymentPanelOpen(false);
    setSavedRepliesOpen(false);
    loadMessages(chat.id, true);
    return () => {
      if (Number(window.__folActiveChatId) === Number(chat.id)) {
        window.__folActiveChatId = null;
      }
    };
  }, [chat?.id, loadMessages]);

  // Light fallback. Realtime updates come from the single app-level chat listener.
  useEffect(() => {
    if (!chat?.id) return;
    const t = setInterval(() => loadMessages(chat.id, false), 60000);
    return () => clearInterval(t);
  }, [chat?.id, loadMessages]);

  // App-level realtime fanout.
  useEffect(() => {
    if (!chat?.id) return undefined;
    const onChatChanged = (event) => {
      const d = event.detail || {};
      if (Number(d.session_id) !== Number(chat.id)) return;
      if (d.action === "ai_typing") {
        setTyping(true);
        if (typingTimerRef.current) clearTimeout(typingTimerRef.current);
        typingTimerRef.current = setTimeout(() => setTyping(false), 15000);
        return;
      }
      setTyping(false);
      loadMessages(chat.id, false);
    };
    window.addEventListener("chat:changed", onChatChanged);
    return () => {
      window.removeEventListener("chat:changed", onChatChanged);
      if (typingTimerRef.current) clearTimeout(typingTimerRef.current);
    };
  }, [chat?.id, loadMessages]);

  useEffect(() => {
    if (messages.length > 0) scrollToBottom();
  }, [messages.length, scrollToBottom]);

  // Auto-grow textarea
  const handleInput = (e) => {
    setInput(e.target.value);
    if (appKind && chat?.id && Date.now() - appTypingAt.current > 4000) {
      appTypingAt.current = Date.now();
      postAppTyping(chat.id).catch(() => {});
    }
    const el = textareaRef.current;
    if (el) {
      el.style.height = "24px";
      el.style.height = Math.min(el.scrollHeight, 120) + "px";
    }
  };

  const handleSend = async () => {
    const msg = input.trim();
    if (!msg || sending || !chat) return;
    if (msg.startsWith("/")) {
      const needle = msg.slice(1).trim().toLowerCase();
      const match = savedReplies
        .filter((reply) => {
          if (!needle) return true;
          return String(reply.title || "")
            .toLowerCase()
            .includes(needle);
        })
        .slice(0, 1)[0];
      if (match) {
        await handleSendSavedReply(match, { clearInput: true });
      } else {
        showToast("No saved reply found for that title.", "error");
      }
      return;
    }
    const tempId = Date.now();
    const replyWaId = replyTo?.wa_message_id || null;
    const replyMeta = replyTo
      ? {
          reply_to: {
            wa_id: replyTo.wa_message_id,
            text: replyTo.message,
            sender: replyTo.sender,
          },
        }
      : null;
    setMessages((prev) => [
      ...prev,
      {
        id: tempId,
        session_id: chat.id,
        sender: "ai",
        message: msg,
        timestamp: new Date().toISOString(),
        status: "sent",
        meta: replyMeta ? JSON.stringify(replyMeta) : null,
      },
    ]);
    setInput("");
    setReplyTo(null);
    if (textareaRef.current) textareaRef.current.style.height = "24px";
    setSending(true);
    try {
      await sendChatMessage(chat.id, msg, replyWaId);
      await loadMessages(chat.id, false);
    } catch {
      setMessages((prev) => prev.filter((m) => m.id !== tempId));
      setError("Failed to send message.");
      showToast("Failed to send message.", "error");
    } finally {
      setSending(false);
    }
  };

  // Every pick — attach menu, camera, drag-drop — stages the file for confirm
  // instead of sending it. Only images/videos get an object URL to preview.
  const stageFile = useCallback(
    (file) => {
      if (!file || !chat?.id || uploading) return;
      setAttachMenuOpen(false);
      setPendingFile((prev) => {
        if (prev?.url) URL.revokeObjectURL(prev.url);
        const previewable =
          file.type.startsWith("image/") || file.type.startsWith("video/");
        return { file, url: previewable ? URL.createObjectURL(file) : null };
      });
      setPendingCaption(input.trim());
    },
    [chat?.id, uploading, input],
  );

  const clearPendingFile = useCallback(() => {
    setPendingFile((prev) => {
      if (prev?.url) URL.revokeObjectURL(prev.url);
      return null;
    });
    setPendingCaption("");
  }, []);

  // Object URLs outlive the component otherwise.
  useEffect(() => clearPendingFile, [chat?.id, clearPendingFile]);

  const handleFileChange = (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    stageFile(file);
  };

  const handleDrop = (e) => {
    e.preventDefault();
    setDragActive(false);
    stageFile(e.dataTransfer?.files?.[0]);
  };

  const handleSendPendingFile = async () => {
    if (!pendingFile || !chat?.id || uploading) return;

    setUploading(true);
    setError(null);
    try {
      const caption = pendingCaption.trim();
      const result = await uploadChatMedia(chat.id, pendingFile.file, caption);
      clearPendingFile();
      setInput("");
      if (textareaRef.current) textareaRef.current.style.height = "24px";
      await loadMessages(chat.id, false);
      if (!result?.success) {
        setError("File saved in chat, but WhatsApp send may have failed.");
        showToast("File saved, but WhatsApp send may have failed.", "error");
      } else {
        showToast("File sent.");
      }
    } catch (err) {
      const detail = err?.response?.data?.detail || "Failed to upload file.";
      setError(detail);
      showToast(detail, "error");
    } finally {
      setUploading(false);
    }
  };

  const openProductPicker = () => {
    setAttachMenuOpen(false);
    setPaymentPanelOpen(false);
    setPostPickerOpen(false);
    setProductPickerOpen(true);
    setSavedRepliesOpen(false);
    setProductQuery("");
  };

  const openPostPicker = () => {
    setAttachMenuOpen(false);
    setPaymentPanelOpen(false);
    setProductPickerOpen(false);
    setSavedRepliesOpen(false);
    setPostPickerOpen(true);
    setPostQuery("");
    postIndexRef.current = {};
  };

  const openPaymentPanel = () => {
    setAttachMenuOpen(false);
    setProductPickerOpen(false);
    setPostPickerOpen(false);
    setSavedRepliesOpen(false);
    setPaymentPanelOpen(true);
  };

  const handleToggleSavedReplies = () => {
    setAttachMenuOpen(false);
    setProductPickerOpen(false);
    setPostPickerOpen(false);
    setPaymentPanelOpen(false);
    setSavedRepliesOpen((open) => {
      const next = !open;
      if (next && input.trim() && !savedReplyMessage.trim()) {
        setSavedReplyMessage(input.trim());
      }
      return next;
    });
  };

  const handleSavedReplyFileChange = (e) => {
    const file = e.target.files?.[0] || null;
    e.target.value = "";
    if (!file) return;
    if (!file.type.startsWith("image/")) {
      setError("Saved reply media must be a photo.");
      return;
    }
    setSavedReplyFile(file);
  };

  const handleSaveSavedReply = async () => {
    const title = savedReplyTitle.trim();
    const message = savedReplyMessage.trim();
    if (!title) {
      setError("Saved reply title is required.");
      return;
    }
    if (!message && !savedReplyFile) {
      setError("Add a saved message or photo.");
      return;
    }
    setSavingReply(true);
    setError(null);
    try {
      const created = await createSavedReply({
        title,
        message,
        file: savedReplyFile,
      });
      setSavedReplies((prev) =>
        [...prev, created].sort((a, b) =>
          String(a.title || "").localeCompare(String(b.title || "")),
        ),
      );
      setSavedRepliesLoaded(true);
      setSavedReplyTitle("");
      setSavedReplyMessage("");
      setSavedReplyFile(null);
      showToast("Saved reply created.");
    } catch (err) {
      const detail = err?.response?.data?.detail || "Failed to save reply.";
      setError(detail);
      showToast(detail, "error");
    } finally {
      setSavingReply(false);
    }
  };

  const handleInsertSavedReply = (reply) => {
    if (!reply?.message) return;
    setInput(reply.message);
    setSavedRepliesOpen(false);
    requestAnimationFrame(() => {
      textareaRef.current?.focus();
      if (textareaRef.current) {
        textareaRef.current.style.height = "24px";
        textareaRef.current.style.height =
          Math.min(textareaRef.current.scrollHeight, 120) + "px";
      }
    });
  };

  const handleSendSavedReply = async (reply, options = {}) => {
    if (!reply?.id || !chat?.id || sendingSavedReplyId) return;
    setSendingSavedReplyId(reply.id);
    setError(null);
    try {
      const result = await sendSavedReply(chat.id, reply.id);
      await loadMessages(chat.id, false);
      setSavedRepliesOpen(false);
      if (options.clearInput) setInput("");
      if (textareaRef.current && options.clearInput)
        textareaRef.current.style.height = "24px";
      if (!result?.success) {
        setError("Saved reply logged, but WhatsApp send failed.");
        showToast("Saved reply logged, but WhatsApp send failed.", "error");
      } else {
        showToast("Saved reply sent.");
      }
    } catch (err) {
      const detail =
        err?.response?.data?.detail || "Failed to send saved reply.";
      setError(detail);
      showToast(detail, "error");
    } finally {
      setSendingSavedReplyId(null);
    }
  };

  const handleDeleteSavedReply = async (reply) => {
    if (!reply?.id) return;
    const ok = window.confirm(`Delete saved reply "${reply.title}"?`);
    if (!ok) return;
    try {
      await deleteSavedReply(reply.id);
      setSavedReplies((prev) => prev.filter((item) => item.id !== reply.id));
      showToast("Saved reply deleted.");
    } catch (err) {
      const detail =
        err?.response?.data?.detail || "Failed to delete saved reply.";
      setError(detail);
      showToast(detail, "error");
    }
  };

  const handleSendPost = async (post) => {
    if (!chat?.id || !post || sendingPostId) return;
    setSendingPostId(post.id);
    setError("");
    try {
      const result = await sendChatPost(chat.id, post);
      await loadMessages(chat.id, false);
      setPostPickerOpen(false);
      if (!result?.success) {
        setError("Post saved in chat, but WhatsApp send failed.");
        showToast("Post saved in chat, but WhatsApp send failed.", "error");
      } else {
        showToast("Post shared.");
      }
    } catch (err) {
      const detail = err?.response?.data?.detail || "Failed to share post.";
      setError(detail);
      showToast(detail, "error");
    } finally {
      setSendingPostId(null);
    }
  };

  const handleSendProduct = async (product) => {
    if (!chat?.id || !product || sendingProductKey) return;
    const key = product.sku || product.id || product.name;
    setSendingProductKey(key);
    setError(null);
    try {
      const result = await sendChatProduct(chat.id, product);
      await loadMessages(chat.id, false);
      setProductPickerOpen(false);
      if (!result?.success) {
        setError("Product saved in chat, but WhatsApp send failed.");
        showToast("Product saved in chat, but WhatsApp send failed.", "error");
      } else {
        showToast("Product shared.");
      }
    } catch (err) {
      const detail = err?.response?.data?.detail || "Failed to share product.";
      setError(detail);
      showToast(detail, "error");
    } finally {
      setSendingProductKey(null);
    }
  };

  const handleSendPaymentRequest = async () => {
    const amount = Number(paymentAmount);
    if (!chat?.id || sendingPayment || !amount || amount <= 0) return;
    setSendingPayment(true);
    setError(null);
    try {
      const result = await sendChatPaymentRequest(chat.id, amount);
      await loadMessages(chat.id, false);
      setPaymentPanelOpen(false);
      setPaymentAmount("");
      if (!result?.success) {
        const detail =
          result?.errors?.join(", ") ||
          "Payment request saved, but WhatsApp send failed.";
        setError(detail);
        showToast(detail, "error");
      } else {
        showToast("UPI payment request and QR sent.");
      }
    } catch (err) {
      const detail =
        err?.response?.data?.detail || "Failed to send payment request.";
      setError(detail);
      showToast(detail, "error");
    } finally {
      setSendingPayment(false);
    }
  };

  const invoiceInInput = input.match(INVOICE_NO_RE)?.[0] || "";

  const handleSendInvoice = async () => {
    if (!chat?.id || !invoiceInInput || sendingInvoice) return;
    setSendingInvoice(true);
    setError(null);
    try {
      const result = await sendChatInvoice(chat.id, invoiceInInput);
      if (result?.success) {
        setInput((text) => text.replace(invoiceInInput, "").trim());
        await loadMessages(chat.id, false);
        showToast(`Invoice ${result.invoice_number} sent.`);
      } else {
        showToast(result?.detail || "Invoice not sent.", "error");
      }
    } catch (err) {
      const detail = err?.response?.data?.detail || "Failed to send invoice.";
      setError(detail);
      showToast(detail, "error");
    } finally {
      setSendingInvoice(false);
    }
  };

  const handleRefineInput = async () => {
    const draft = input.trim();
    if (!draft || refiningInput) return;
    setRefiningInput(true);
    setError(null);
    try {
      const result = await refineChatMessage(draft);
      const refined = (result?.message || "").trim();
      if (refined) {
        setInput(refined);
        requestAnimationFrame(() => {
          if (textareaRef.current) {
            textareaRef.current.style.height = "24px";
            textareaRef.current.style.height =
              Math.min(textareaRef.current.scrollHeight, 120) + "px";
            textareaRef.current.focus();
          }
        });
        showToast("Message refined.");
      }
    } catch (err) {
      const detail = err?.response?.data?.detail || "AI refine failed.";
      setError(detail);
      showToast(detail, "error");
    } finally {
      setRefiningInput(false);
    }
  };

  if (!chat) return <EmptyState />;

  const { bg, text: textColor } = avatarColor(chat.name);
  const initials = (chat.name || "?")
    .split(" ")
    .map((w) => w[0])
    .slice(0, 2)
    .join("")
    .toUpperCase();
  const grouped = groupByDate(messages);

  // ── 24h WhatsApp service window ──────────────────────────────────────────────
  // Free-form messages can only be delivered within 24h of the customer's LAST
  // inbound message. After that, only approved templates go through. Show the
  // admin a live countdown so they know whether a normal reply will be delivered.
  let lastUserTs = null;
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i]?.sender === "user" && messages[i]?.timestamp) {
      lastUserTs = messages[i].timestamp;
      break;
    }
  }

  return (
    <Box
      onDragOver={(e) => {
        // types is a plain array in modern browsers, a DOMStringList in older
        // Safari — Array.from handles both.
        if (!Array.from(e.dataTransfer?.types || []).includes("Files")) return;
        e.preventDefault();
        if (!uploading) setDragActive(true);
      }}
      sx={{
        display: "flex",
        flexDirection: "column",
        height: "100%",
        overflow: "hidden",
        position: "relative",
      }}
    >
      <ImagePreview
        media={mediaPreview}
        onClose={() => setMediaPreview(null)}
      />
      <FilePreviewDialog
        pending={pendingFile}
        caption={pendingCaption}
        sending={uploading}
        onCaptionChange={setPendingCaption}
        onSend={handleSendPendingFile}
        onCancel={clearPendingFile}
      />
      <ChatToast toast={toast} onClose={() => setToast(null)} />

      {/* Drop target. Covers the pane while dragging so no child steals the
          dragleave and makes the overlay flicker. */}
      {dragActive && (
        <Box
          onDragOver={(e) => e.preventDefault()}
          onDragLeave={() => setDragActive(false)}
          onDrop={handleDrop}
          sx={{
            position: "absolute",
            inset: 0,
            zIndex: 1700,
            background: "rgba(17,27,33,0.72)",
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: "12px",
            color: "#fff",
            border: `3px dashed ${WA.greenMid}`,
            borderRadius: "10px",
            pointerEvents: "auto",
          }}
        >
          <FolderOpen size={44} strokeWidth={1.6} />
          <Box sx={{ fontSize: 15, fontWeight: 700 }}>Drop to attach</Box>
          <Box sx={{ fontSize: 12.5, opacity: 0.75 }}>
            You can add a caption before it sends
          </Box>
        </Box>
      )}

      {/* ── Header ── */}
      <Box sx={chatStyles.chatHeader}>
        {onBackToList && (
          <Box
            component="button"
            type="button"
            onClick={onBackToList}
            aria-label="Back"
            sx={chatStyles.mobileBackButton}
          >
            <ArrowLeft size={20} strokeWidth={2} />
          </Box>
        )}
        <Box onClick={onOpenInfo} sx={chatStyles.chatHeaderAvatar}>
          <Box sx={chatStyles.avatar(bg, textColor, 40)}>{initials}</Box>
        </Box>
        <Box sx={chatStyles.chatHeaderInfo} onClick={onOpenInfo}>
          <p>{chat.name}</p>
          <span>
            {appKind
              ? appInfo?.customer_typing
                ? "typing…"
                : `📱 App · ${appKind === "md" ? "MD" : "Staff"} · +91 ${String(chat.phone).slice(3)}${
                    appInfo?.last_seen ? ` · last seen ${new Date(String(appInfo.last_seen).replace(" ", "T")).toLocaleString([], { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })}` : ""
                  }`
              : chat.phone}
          </span>
        </Box>
        <Box sx={chatStyles.headerActions}>
          {!appKind && <ServiceWindowTimer lastUserTs={lastUserTs} />}
          <Box
            component="button"
            type="button"
            onClick={onOpenInfo}
            aria-label="Contact info"
            sx={chatStyles.iconCircleBtn}
          >
            <MoreVertical size={18} strokeWidth={2} />
          </Box>
        </Box>
      </Box>

      {/* ── Messages ── */}
      <Box ref={scrollRef} sx={chatStyles.messages}>
        <Box sx={chatStyles.chatWallpaper} />

        {loading && (
          <Typography
            sx={{ textAlign: "center", fontSize: 13, color: WA.textSub, py: 4 }}
          >
            Loading messages…
          </Typography>
        )}
        {!loading && messages.length === 0 && (
          <Typography
            sx={{ textAlign: "center", fontSize: 13, color: WA.textSub, py: 6 }}
          >
            No messages yet. Say hello! 👋
          </Typography>
        )}

        {grouped.map((item) =>
          item.type === "divider" ? (
            <Box key={item.id} sx={chatStyles.dateDivider}>
              <Box sx={chatStyles.datePill}>{item.label}</Box>
            </Box>
          ) : (
            <MessageBubble
              key={item.msg.id}
              msg={item.msg}
              onPreview={setMediaPreview}
              operatorImage={user?.imageUrl}
              onReply={(m) => {
                setReplyTo(m);
                textareaRef.current?.focus();
              }}
              onJump={jumpToMessage}
            />
          ),
        )}

        {typing && (
          <Box sx={chatStyles.msgWrapper("ai")}>
            <Box
              sx={{
                ...chatStyles.bubble("ai"),
                display: "inline-flex",
                alignItems: "center",
                gap: "6px",
              }}
            >
              <span style={{ fontSize: 12, color: WA.textSub }}>
                AI is typing
              </span>
              <span
                className="fol-typing-dots"
                style={{ fontSize: 16, color: WA.textSub, letterSpacing: 1 }}
              >
                …
              </span>
            </Box>
          </Box>
        )}

        {error && (
          <Typography
            sx={{ textAlign: "center", fontSize: 12, color: "#E53935", py: 1 }}
          >
            {error}
          </Typography>
        )}
      </Box>

      {savedRepliesOpen && (
        <SavedRepliesPanel
          replies={savedReplies}
          title={savedReplyTitle}
          message={savedReplyMessage}
          file={savedReplyFile}
          saving={savingReply}
          sendingReplyId={sendingSavedReplyId}
          onTitleChange={setSavedReplyTitle}
          onMessageChange={setSavedReplyMessage}
          onPickFile={() => savedReplyFileInputRef.current?.click()}
          onClearFile={() => setSavedReplyFile(null)}
          onSave={handleSaveSavedReply}
          onInsert={handleInsertSavedReply}
          onSend={handleSendSavedReply}
          onDelete={handleDeleteSavedReply}
          onClose={() => setSavedRepliesOpen(false)}
        />
      )}

      {slashActive && (
        <SlashSavedReplyPanel
          query={slashQuery}
          replies={savedReplies}
          sendingReplyId={sendingSavedReplyId}
          onSend={(reply) => handleSendSavedReply(reply, { clearInput: true })}
        />
      )}

      {productPickerOpen && (
        <ProductPickerPanel
          query={productQuery}
          products={productResults}
          loading={productLoading}
          sendingProductKey={sendingProductKey}
          onQueryChange={setProductQuery}
          onSendProduct={handleSendProduct}
          onClose={() => setProductPickerOpen(false)}
        />
      )}

      {postPickerOpen && (
        <PostPickerPanel
          platform={postPlatform}
          query={postQuery}
          posts={postResults}
          loading={postLoading}
          sendingPostId={sendingPostId}
          onPlatformChange={setPostPlatform}
          onQueryChange={setPostQuery}
          onSendPost={handleSendPost}
          onClose={() => setPostPickerOpen(false)}
        />
      )}

      {paymentPanelOpen && (
        <PaymentRequestPanel
          amount={paymentAmount}
          sending={sendingPayment}
          onAmountChange={setPaymentAmount}
          onSend={handleSendPaymentRequest}
          onClose={() => setPaymentPanelOpen(false)}
        />
      )}

      {attachMenuOpen && (
        <AttachMenu
          onProduct={openProductPicker}
          onPost={openPostPicker}
          onPayment={openPaymentPanel}
          onFile={() => {
            setAttachMenuOpen(false);
            fileInputRef.current?.click();
          }}
          onCamera={() => {
            setAttachMenuOpen(false);
            cameraInputRef.current?.click();
          }}
          onSavedReplies={handleToggleSavedReplies}
          onClose={() => setAttachMenuOpen(false)}
        />
      )}

      {/* ── Reply / tag preview ── */}
      {replyTo && (
        <Box
          sx={{
            display: "flex",
            alignItems: "center",
            gap: "8px",
            px: "14px",
            py: "8px",
            borderTop: `1px solid ${WA.border}`,
            background: WA.bgHeader,
          }}
        >
          <Box
            sx={{
              flex: 1,
              minWidth: 0,
              borderLeft: `3px solid ${WA.greenDark}`,
              pl: "8px",
            }}
          >
            <Box sx={{ fontSize: 11, fontWeight: 700, color: WA.greenDark }}>
              Replying to {replyTo.sender === "user" ? "Customer" : "You"}
            </Box>
            <Box
              sx={{
                fontSize: 12.5,
                color: WA.textSub,
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
            >
              {replyTo.message || "(message)"}
            </Box>
          </Box>
          <Box
            component="button"
            type="button"
            onClick={() => setReplyTo(null)}
            aria-label="Cancel reply"
            title="Cancel reply"
            sx={{
              border: "none",
              background: "transparent",
              cursor: "pointer",
              color: WA.textSub,
              fontSize: 16,
            }}
          >
            ✕
          </Box>
        </Box>
      )}

      {invoiceInInput && (
        <Box sx={{ display: "flex", justifyContent: "flex-end", px: "14px", py: "6px", background: WA.bgHeader }}>
          <Box
            component="button"
            type="button"
            onClick={handleSendInvoice}
            disabled={sendingInvoice}
            sx={{
              display: "flex",
              alignItems: "center",
              gap: "6px",
              border: "none",
              borderRadius: "16px",
              px: "12px",
              py: "6px",
              background: WA.greenDark,
              color: "#fff",
              fontSize: 13,
              fontWeight: 600,
              cursor: sendingInvoice ? "wait" : "pointer",
              opacity: sendingInvoice ? 0.6 : 1,
            }}
          >
            <FileText size={15} />
            {sendingInvoice ? "Sending…" : `Send invoice ${invoiceInInput}`}
          </Box>
        </Box>
      )}

      {/* ── Input bar ── */}
      <Box sx={chatStyles.inputArea}>
        <input
          ref={fileInputRef}
          type="file"
          onChange={handleFileChange}
          style={{ display: "none" }}
        />
        {/* capture= opens the rear camera on phones; desktop browsers ignore it
            and the button is hidden there anyway. */}
        <input
          ref={cameraInputRef}
          type="file"
          accept="image/*"
          capture="environment"
          onChange={handleFileChange}
          style={{ display: "none" }}
        />
        <input
          ref={savedReplyFileInputRef}
          type="file"
          accept="image/*"
          onChange={handleSavedReplyFileChange}
          style={{ display: "none" }}
        />
        <Box sx={chatStyles.composerTools}>
          <Box
            component="button"
            type="button"
            onClick={handleToggleSavedReplies}
            disabled={uploading || sending}
            aria-label="Saved replies"
            title="Saved replies"
            sx={{
              ...chatStyles.iconCircleBtn,
              ...chatStyles.composerToolBtn,
              background: savedRepliesOpen ? WA.border : "transparent",
              // Phones reach saved replies through the "+" tray instead.
              "@media (max-width: 768px)": { display: "none" },
            }}
          >
            <Bookmark size={18} strokeWidth={2.2} />
          </Box>
          <Box
            component="button"
            type="button"
            onClick={() => {
              setAttachMenuOpen((open) => !open);
              setProductPickerOpen(false);
              setPaymentPanelOpen(false);
            }}
            disabled={uploading || sending}
            aria-label={attachMenuOpen ? "Close attach tray" : "Attach"}
            title="Attach"
            sx={{
              ...chatStyles.iconCircleBtn,
              ...chatStyles.composerToolBtn,
              background: attachMenuOpen ? WA.border : "transparent",
              opacity: uploading ? 0.55 : 1,
              cursor: uploading ? "not-allowed" : "pointer",
              // The plus turns into the close X on its own.
              transform: attachMenuOpen ? "rotate(45deg)" : "none",
              transition: "transform 0.18s, background 0.15s",
            }}
          >
            <Plus size={22} strokeWidth={2.2} />
          </Box>
        </Box>
        <Box sx={chatStyles.composerMain}>
          <Box sx={chatStyles.textareaWrap}>
            <Box
              ref={textareaRef}
              component="textarea"
              value={input}
              onChange={handleInput}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleSend();
                }
              }}
              placeholder="Type a message"
              rows={1}
              spellCheck
              lang="en-IN"
              autoCorrect="on"
              autoCapitalize="sentences"
              inputMode="text"
              sx={chatStyles.textarea}
            />
            <Box
              component="button"
              type="button"
              onClick={handleRefineInput}
              disabled={refiningInput || sending || uploading || !input.trim()}
              aria-label="Refine with AI"
              title="Refine with AI"
              sx={chatStyles.refineBtn(
                refiningInput,
                sending || uploading || !input.trim(),
              )}
            >
              <Sparkles size={17} />
            </Box>
          </Box>
          <Box
            component="button"
            type="button"
            onClick={handleSend}
            disabled={sending || uploading || !input.trim()}
            aria-label="Send"
            sx={{
              ...chatStyles.sendBtn,
              opacity: sending || uploading || !input.trim() ? 0.55 : 1,
            }}
          >
            <Send size={18} strokeWidth={2.5} />
          </Box>
        </Box>
      </Box>
    </Box>
  );
}
