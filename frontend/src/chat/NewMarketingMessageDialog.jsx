// src/chat/NewMarketingMessageDialog.jsx
//
// The sidebar's "+" button: send the approved `shop_now` WhatsApp marketing
// template to a number that may not have written to us yet. Same template the
// affiliate lead trigger fires (services/affiliate_lead_poller.py) — a product
// photo, its name and price, and two buttons ("Order Now" / "View Details").
//
// Why a template and not a normal message: WhatsApp only lets a business send
// free-form text inside 24 hours of the customer's last message. A cold number
// can only be reached with an approved template, which is exactly what this is.
//
// Three steps, in this order on purpose:
//
//   1. Number   — checked against existing conversations, so staff know whether
//                 this starts a thread or lands in one that already exists.
//   2. Product  — searched against the live store catalogue.
//   3. Preview  — resolved by the SERVER, not assembled here. A marketing
//                 template cannot be unsent, so the price and photo shown at the
//                 point of no return have to be the ones that will actually go
//                 out. The Send button stays disabled until that preview loads.
//
// On success the new (or existing) conversation is opened via the
// `chat:open-session-by-id` event ChatPage already listens for.
import { useCallback, useEffect, useRef, useState } from "react";
import { Box, Typography } from "@mui/material";
import { ArrowLeft, Check, Search, Send, X } from "lucide-react";

import { WA, chatStyles } from "./styles";
import {
  fetchWaTemplates,
  previewShopNowTemplate,
  searchChatProducts,
  sendShopNowTemplate,
  sendWaTemplate,
} from "./chatApi";
import TemplatePreview from "../marketing/whatsapp/TemplatePreview";
import TemplateValuesForm from "../marketing/whatsapp/TemplateValuesForm";
import { valuesComplete } from "../marketing/whatsapp/templateShape";

const API_BASE = (import.meta.env.VITE_API_URL || "").replace(/\/$/, "");

function resolveMediaUrl(url) {
  if (!url) return "";
  if (/^(blob:|data:)/i.test(url)) return url;
  if (/^https?:\/\//i.test(url)) return url;
  const base = API_BASE || window.location.origin;
  return `${base}${url.startsWith("/") ? "" : "/"}${url}`;
}

// Mirrors services/chat_service.normalize_local_phone: the server is the
// authority, this only decides when the Next button lights up.
function localDigits(raw) {
  let digits = String(raw || "").replace(/\D/g, "").replace(/^0+/, "");
  if (digits.length > 10) digits = digits.slice(-10);
  return digits;
}

function errorText(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.message) return detail.message;
  return fallback;
}

export default function NewMarketingMessageDialog({ onClose, onSent }) {
  // number → template → (product → preview | values). shop_now keeps its
  // server-resolved product flow; every other approved template takes the
  // generic values step (Marketing → WhatsApp Templates owns the definitions).
  const [step, setStep] = useState("number");
  const [phone, setPhone] = useState("");
  const [name, setName] = useState("");

  const [templates, setTemplates] = useState(null);
  const [templatesError, setTemplatesError] = useState(null);
  const [template, setTemplate] = useState(null);
  const [values, setValues] = useState({});

  const [query, setQuery] = useState("");
  const [products, setProducts] = useState([]);
  const [loadingProducts, setLoadingProducts] = useState(false);

  const [selected, setSelected] = useState(null);
  const [preview, setPreview] = useState(null);
  const [loadingPreview, setLoadingPreview] = useState(false);

  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  const phoneRef = useRef(null);

  const digits = localDigits(phone);
  const phoneValid = digits.length === 10;

  // Escape closes, and the page behind must not scroll under the sheet on mobile.
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "Escape") onClose?.();
    };
    document.addEventListener("keydown", onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    phoneRef.current?.focus();
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prevOverflow;
    };
  }, [onClose]);

  // ── Approved templates, once ──
  useEffect(() => {
    if (step !== "template" || templates) return;
    fetchWaTemplates()
      .then((list) => {
        // shop_now first: it is the one with its own product picker.
        const sorted = [...list].sort((a, b) => (a.name === "shop_now" ? -1 : b.name === "shop_now" ? 1 : 0));
        setTemplates(sorted);
        setTemplatesError(null);
      })
      .catch((err) => {
        // No WABA connected (or Meta down): shop_now still works on its own.
        setTemplates([{ name: "shop_now", language: "en", category: "MARKETING", status: "APPROVED", components: [] }]);
        setTemplatesError(errorText(err, "Could not load the template list."));
      });
  }, [step, templates]);

  const chooseTemplate = (tpl) => {
    setTemplate(tpl);
    setValues({});
    setError(null);
    setStep(tpl.name === "shop_now" ? "product" : "values");
  };

  // ── Product search (debounced) ──
  useEffect(() => {
    if (step !== "product") return undefined;
    let cancelled = false;
    setLoadingProducts(true);
    const t = setTimeout(async () => {
      try {
        const data = await searchChatProducts(query.trim());
        if (!cancelled) setProducts(data || []);
      } catch (err) {
        if (!cancelled) setError(errorText(err, "Could not load products."));
      } finally {
        if (!cancelled) setLoadingProducts(false);
      }
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [step, query]);

  // ── Server-resolved preview ──
  const loadPreview = useCallback(
    async (product) => {
      setLoadingPreview(true);
      setPreview(null);
      setError(null);
      try {
        const data = await previewShopNowTemplate({
          sku: product?.sku || "",
          productId: product?.id ? String(product.id) : "",
          phone: digits,
        });
        setPreview(data);
        if (data?.missing?.length) {
          setError(
            `This product has no ${data.missing.join(", ")} in the store catalogue, ` +
              "so the template cannot be sent. Pick a different product.",
          );
        }
      } catch (err) {
        setError(errorText(err, "Could not build the message preview."));
      } finally {
        setLoadingPreview(false);
      }
    },
    [digits],
  );

  const chooseProduct = (product) => {
    setSelected(product);
    setStep("preview");
    loadPreview(product);
  };

  const handleSend = async () => {
    const generic = step === "values";
    if (generic ? !valuesComplete(template, values) : !preview || preview.missing?.length) return;
    setSending(true);
    setError(null);

    let result;
    try {
      result = generic
        ? await sendWaTemplate({
            phone: digits,
            name: name.trim(),
            templateName: template.name,
            values,
          })
        : await sendShopNowTemplate({
            phone: digits,
            name: name.trim(),
            sku: selected?.sku || "",
            productId: selected?.id ? String(selected.id) : "",
          });
    } catch (err) {
      setError(errorText(err, "Could not send the message. Please try again."));
      return;
    } finally {
      setSending(false);
    }

    // Past this line the template has already gone out and cannot be unsent.
    // `onSent` dispatches `chat:open-session-by-id`, which runs ChatPage's
    // listener SYNCHRONOUSLY — inside the try above, one throw in there would
    // have left this dialog open reading "could not send", and staff would
    // resend a message the customer already has. Opening the new chat is a
    // convenience; failing at it must never look like a failed send.
    try {
      onSent?.(result);
    } catch {
      // The conversation list refreshes on its own; nothing to recover here.
    }
    onClose?.();
  };

  // A preview that came back unsendable — or never came back at all — is a dead
  // end on this screen: no amount of waiting lights the Send button up, because
  // the product itself is what the server refused. Offer the one move that gets
  // anywhere (a different product) rather than a greyed-out button and no exit.
  const previewBlocked =
    step === "preview" && !loadingPreview && (!preview || preview.missing?.length > 0);

  const stepTitle =
    step === "number"
      ? "New marketing message"
      : step === "template"
        ? "Choose a template"
        : step === "product"
          ? "Choose a product"
          : step === "values"
            ? `Fill in ${template?.name || "the template"}`
            : "Review before sending";
  const backTo = { template: "number", product: "template", values: "template", preview: "product" };
  const genericReady = step === "values" && template && valuesComplete(template, values);

  return (
    <Box
      sx={S.overlay}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <Box sx={S.sheet} role="dialog" aria-modal="true" aria-label="New marketing message">
        {/* ── Header ── */}
        <Box sx={S.head}>
          {step !== "number" ? (
            <Box
              component="button"
              type="button"
              onClick={() => {
                setError(null);
                setStep(backTo[step] || "number");
              }}
              aria-label="Back"
              sx={{ ...chatStyles.iconCircleBtn, width: 30, height: 30 }}
            >
              <ArrowLeft size={16} />
            </Box>
          ) : null}
          <Box sx={{ minWidth: 0, flex: 1 }}>
            <Typography sx={S.title}>{stepTitle}</Typography>
            <Typography sx={S.subtitle}>
              {step === "number"
                ? "Reaches a customer even outside the 24-hour window"
                : phoneValid
                  ? `+91 ${digits}`
                  : ""}
            </Typography>
          </Box>
          <Box
            component="button"
            type="button"
            onClick={onClose}
            aria-label="Close"
            sx={{ ...chatStyles.iconCircleBtn, width: 30, height: 30 }}
          >
            <X size={16} />
          </Box>
        </Box>

        {/* ── Body ── */}
        <Box sx={S.body}>
          {step === "number" && (
            <>
              <Typography sx={S.label}>Mobile number</Typography>
              <Box sx={S.phoneRow}>
                <Typography sx={S.phonePrefix}>+91</Typography>
                <Box
                  component="input"
                  ref={phoneRef}
                  value={phone}
                  onChange={(e) => setPhone(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && phoneValid) setStep("template");
                  }}
                  inputMode="numeric"
                  placeholder="10-digit mobile number"
                  aria-label="Customer mobile number"
                  sx={S.phoneInput}
                />
              </Box>

              <Typography sx={{ ...S.label, mt: "14px" }}>
                Name <Box component="span" sx={S.optional}>optional</Box>
              </Typography>
              <Box
                component="input"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Saved on the new conversation"
                aria-label="Customer name"
                sx={S.input}
              />

              <Typography sx={S.note}>
                Sends an approved WhatsApp template — <strong>shop_now</strong>{" "}
                (product photo, price, Order Now / View Details) or any other one
                from Marketing → WhatsApp Templates.
              </Typography>
            </>
          )}

          {step === "template" && (
            <Box sx={S.productList}>
              {templatesError && <Typography sx={S.errorBox}>{templatesError}</Typography>}
              {!templates ? (
                <Typography sx={S.muted}>Loading templates…</Typography>
              ) : templates.length === 0 ? (
                <Typography sx={S.muted}>No approved templates yet.</Typography>
              ) : (
                templates.map((tpl) => (
                  <Box
                    key={`${tpl.name}:${tpl.language}`}
                    component="button"
                    type="button"
                    onClick={() => chooseTemplate(tpl)}
                    sx={{ ...S.productRow, gridTemplateColumns: "1fr auto" }}
                  >
                    <Box sx={{ minWidth: 0 }}>
                      <Typography sx={S.productName}>{tpl.name}</Typography>
                      <Typography sx={S.productMeta}>
                        {tpl.name === "shop_now"
                          ? "Product photo, price, Order Now / View Details"
                          : `${(tpl.category || "").toLowerCase()} · ${tpl.language}`}
                      </Typography>
                    </Box>
                    <Check size={15} color={WA.greenDark} />
                  </Box>
                ))
              )}
            </Box>
          )}

          {step === "values" && template && (
            <>
              <TemplateValuesForm template={template} values={values} onChange={setValues} />
              <Box sx={{ mt: "12px" }}>
                <TemplatePreview template={template} values={values} width="100%" />
              </Box>
              <Typography sx={S.infoBox}>
                Goes to +91 {digits}. If this number already has a conversation the message lands there.
              </Typography>
            </>
          )}

          {step === "product" && (
            <>
              <Box sx={S.searchRow}>
                <Search size={15} color={WA.textSub} />
                <Box
                  component="input"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  autoFocus
                  placeholder="Search product or SKU"
                  aria-label="Search products"
                  sx={S.searchInput}
                />
              </Box>
              <Box sx={S.productList}>
                {loadingProducts ? (
                  <Typography sx={S.muted}>Loading products…</Typography>
                ) : products.length === 0 ? (
                  <Typography sx={S.muted}>No products found.</Typography>
                ) : (
                  products.map((product) => {
                    const key = product.sku || product.id || product.name;
                    const imageUrl = resolveMediaUrl(product.image_url);
                    return (
                      <Box
                        key={key}
                        component="button"
                        type="button"
                        onClick={() => chooseProduct(product)}
                        sx={{
                          ...S.productRow,
                          gridTemplateColumns: imageUrl ? "42px 1fr auto" : "1fr auto",
                        }}
                      >
                        {imageUrl && (
                          <Box component="img" src={imageUrl} alt={product.name} sx={S.thumb} />
                        )}
                        <Box sx={{ minWidth: 0 }}>
                          <Typography sx={S.productName}>{product.name}</Typography>
                          <Typography sx={S.productMeta}>
                            {product.sku || "No SKU"} ·{" "}
                            {product.price_display || "Price unavailable"}
                          </Typography>
                        </Box>
                        <Check size={15} color={WA.greenDark} />
                      </Box>
                    );
                  })
                )}
              </Box>
            </>
          )}

          {step === "preview" && (
            <>
              {loadingPreview ? (
                <Typography sx={S.muted}>Building the preview…</Typography>
              ) : preview ? (
                <>
                  {/* A rough likeness of the WhatsApp card, so what staff approve
                      is what the customer will see. */}
                  <Box sx={S.card}>
                    {preview.image_url ? (
                      <Box
                        component="img"
                        src={resolveMediaUrl(preview.image_url)}
                        alt={preview.product_name}
                        sx={S.cardImage}
                      />
                    ) : null}
                    <Box sx={{ p: "10px 12px" }}>
                      <Typography sx={S.cardName}>{preview.product_name}</Typography>
                      <Typography sx={S.cardPrice}>{preview.offer_price}</Typography>
                    </Box>
                    <Box sx={S.cardButtons}>
                      <Typography sx={S.cardButton}>Order Now</Typography>
                      <Typography sx={S.cardButton}>View Details</Typography>
                    </Box>
                  </Box>

                  <Typography sx={S.note}>
                    Price includes delivery, matching what the affiliate link
                    quotes for the same product.
                  </Typography>

                  {preview.existing_conversation ? (
                    <Typography sx={S.infoBox}>
                      This number already has a conversation
                      {preview.existing_conversation.name
                        ? ` with ${preview.existing_conversation.name}`
                        : ""}
                      . The message will be added to that chat.
                    </Typography>
                  ) : (
                    <Typography sx={S.infoBox}>
                      Starts a new conversation with +91 {digits}.
                    </Typography>
                  )}
                </>
              ) : error ? null : (
                // Neither a card nor a reason to show is a blank panel, which
                // reads as a broken screen rather than a step that failed.
                <Typography sx={S.muted}>The preview could not be built.</Typography>
              )}
            </>
          )}

          {error && <Typography sx={S.errorBox}>{error}</Typography>}
        </Box>

        {/* ── Footer ──
            The product step advances on tap, so it has no button — and an empty
            footer bar there just reads as a rendering fault. */}
        <Box sx={step === "product" || step === "template" ? { ...S.foot, display: "none" } : S.foot}>
          {step === "number" && (
            <Box
              component="button"
              type="button"
              onClick={() => setStep("template")}
              disabled={!phoneValid}
              sx={{ ...S.primaryBtn, ...(phoneValid ? {} : S.btnDisabled) }}
            >
              Choose template
            </Box>
          )}
          {step === "values" && (
            <Box
              component="button"
              type="button"
              onClick={handleSend}
              disabled={sending || !genericReady}
              sx={{ ...S.primaryBtn, ...(sending || !genericReady ? S.btnDisabled : {}) }}
            >
              <Send size={14} />
              {sending ? "Sending…" : "Send template"}
            </Box>
          )}
          {step === "preview" && previewBlocked && (
            <Box
              component="button"
              type="button"
              onClick={() => {
                setError(null);
                setPreview(null);
                setStep("product");
              }}
              sx={S.primaryBtn}
            >
              <ArrowLeft size={14} />
              Choose another product
            </Box>
          )}
          {step === "preview" && !previewBlocked && (
            <Box
              component="button"
              type="button"
              onClick={handleSend}
              disabled={sending || loadingPreview || !preview}
              sx={{
                ...S.primaryBtn,
                ...(sending || loadingPreview || !preview ? S.btnDisabled : {}),
              }}
            >
              <Send size={14} />
              {sending ? "Sending…" : "Send template"}
            </Box>
          )}
        </Box>
      </Box>
    </Box>
  );
}

const S = {
  overlay: {
    position: "fixed",
    inset: 0,
    background: "rgba(8,12,20,0.5)",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    padding: "12px",
    zIndex: 1300,
  },
  sheet: {
    width: "100%",
    maxWidth: 420,
    maxHeight: "88dvh",
    display: "flex",
    flexDirection: "column",
    background: WA.bgSidebar,
    border: `1px solid ${WA.border}`,
    borderRadius: "14px",
    boxShadow: "0 24px 60px -20px rgba(8,12,20,0.55)",
    overflow: "hidden",
  },
  head: {
    display: "flex",
    alignItems: "center",
    gap: "8px",
    padding: "12px 12px 10px",
    borderBottom: `1px solid ${WA.border}`,
    background: WA.bgHeader,
    flexShrink: 0,
  },
  title: {
    fontSize: 14.5,
    fontWeight: 700,
    color: WA.textPrimary,
    lineHeight: 1.3,
  },
  subtitle: {
    fontSize: 11.5,
    color: WA.textSub,
    lineHeight: 1.4,
  },
  body: {
    padding: "14px 14px 4px",
    overflowY: "auto",
    flex: "1 1 auto",
  },
  label: {
    fontSize: 11,
    fontWeight: 700,
    textTransform: "uppercase",
    letterSpacing: "0.4px",
    color: WA.textSub,
    marginBottom: "6px",
  },
  optional: {
    textTransform: "none",
    letterSpacing: 0,
    fontWeight: 500,
    marginLeft: "5px",
  },
  phoneRow: {
    display: "flex",
    alignItems: "center",
    gap: "8px",
    border: `1px solid ${WA.borderMid}`,
    borderRadius: "9px",
    background: WA.bgField,
    padding: "0 10px",
  },
  phonePrefix: {
    fontSize: 15,
    fontWeight: 700,
    color: WA.textSub,
    flexShrink: 0,
  },
  phoneInput: {
    flex: 1,
    border: "none",
    outline: "none",
    background: "transparent",
    font: "inherit",
    fontSize: 16,
    letterSpacing: "0.5px",
    color: WA.textPrimary,
    padding: "11px 0",
    minWidth: 0,
  },
  input: {
    width: "100%",
    boxSizing: "border-box",
    border: `1px solid ${WA.borderMid}`,
    borderRadius: "9px",
    background: WA.bgField,
    outline: "none",
    font: "inherit",
    fontSize: 16,
    color: WA.textPrimary,
    padding: "11px 10px",
  },
  note: {
    marginTop: "12px",
    fontSize: 11.5,
    lineHeight: 1.55,
    color: WA.textSub,
  },
  searchRow: {
    display: "flex",
    alignItems: "center",
    gap: "8px",
    border: `1px solid ${WA.borderMid}`,
    borderRadius: "9px",
    background: WA.bgField,
    padding: "0 10px",
    marginBottom: "10px",
  },
  searchInput: {
    flex: 1,
    border: "none",
    outline: "none",
    background: "transparent",
    font: "inherit",
    fontSize: 16,
    color: WA.textPrimary,
    padding: "10px 0",
    minWidth: 0,
  },
  productList: {
    border: `1px solid ${WA.border}`,
    borderRadius: "10px",
    overflow: "hidden",
    maxHeight: "46dvh",
    overflowY: "auto",
  },
  productRow: {
    width: "100%",
    border: "none",
    borderBottom: `1px solid ${WA.border}`,
    background: WA.bgSidebar,
    padding: "9px 10px",
    display: "grid",
    gap: "10px",
    alignItems: "center",
    textAlign: "left",
    cursor: "pointer",
    "&:hover": { background: WA.bgHeader },
  },
  thumb: {
    width: 42,
    height: 42,
    borderRadius: "7px",
    objectFit: "cover",
    border: `1px solid ${WA.border}`,
  },
  productName: {
    fontSize: 13,
    fontWeight: 700,
    color: WA.textPrimary,
    whiteSpace: "nowrap",
    overflow: "hidden",
    textOverflow: "ellipsis",
  },
  productMeta: {
    fontSize: 12,
    color: WA.textSub,
    whiteSpace: "nowrap",
    overflow: "hidden",
    textOverflow: "ellipsis",
  },
  muted: {
    padding: "14px 12px",
    fontSize: 13,
    color: WA.textSub,
    textAlign: "center",
  },
  card: {
    border: `1px solid ${WA.border}`,
    borderRadius: "10px",
    overflow: "hidden",
    background: WA.bubbleOut,
  },
  cardImage: {
    width: "100%",
    maxHeight: 190,
    objectFit: "cover",
    display: "block",
  },
  cardName: {
    fontSize: 13.5,
    fontWeight: 700,
    color: WA.textPrimary,
    lineHeight: 1.35,
  },
  // okText, not greenDark: this text sits on the outgoing-bubble green, and
  // greenDark measures 2.6:1 against it in dark mode. okText is the token that
  // already exists for "a green that stays readable in both themes".
  cardPrice: {
    marginTop: "3px",
    fontSize: 13,
    fontWeight: 700,
    color: WA.okText,
  },
  cardButtons: {
    display: "grid",
    gridTemplateColumns: "1fr 1fr",
    borderTop: `1px solid ${WA.border}`,
  },
  cardButton: {
    padding: "9px 4px",
    textAlign: "center",
    fontSize: 12.5,
    fontWeight: 700,
    color: WA.okText, // same reason as cardPrice
    borderRight: `1px solid ${WA.border}`,
    "&:last-of-type": { borderRight: "none" },
  },
  infoBox: {
    marginTop: "10px",
    fontSize: 11.5,
    lineHeight: 1.5,
    color: WA.textSub,
  },
  errorBox: {
    marginTop: "12px",
    fontSize: 12,
    fontWeight: 600,
    lineHeight: 1.5,
    borderRadius: "8px",
    padding: "9px 11px",
    background: WA.errBg,
    color: WA.errText,
    border: `1px solid ${WA.errBorder}`,
  },
  foot: {
    display: "flex",
    justifyContent: "flex-end",
    gap: "8px",
    padding: "12px 14px",
    borderTop: `1px solid ${WA.border}`,
    background: WA.bgHeader,
    flexShrink: 0,
    minHeight: 0,
  },
  primaryBtn: {
    display: "inline-flex",
    alignItems: "center",
    gap: "7px",
    border: "none",
    borderRadius: "9px",
    background: WA.greenDark,
    color: "#fff",
    padding: "10px 18px",
    font: "inherit",
    fontSize: 13,
    fontWeight: 700,
    cursor: "pointer",
    // A tapped label must not turn into a text selection on touch — the send
    // button is the one control here nobody should have to tap twice.
    userSelect: "none",
  },
  // Greying the surface, not fading the green: a half-opacity green button still
  // reads as "green button" and invites the tap it will refuse. Matches the
  // composer's send button (chatStyles.sendBtn), which disables the same way.
  btnDisabled: {
    background: WA.borderMid,
    color: WA.textSub,
    cursor: "not-allowed",
  },
};
