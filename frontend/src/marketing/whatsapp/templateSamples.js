// src/marketing/whatsapp/templateSamples.js
//
// The template gallery on the Create step — the same idea as Meta Business's
// "template library": pick a type, get a pre-filled form and a live preview,
// change what you like, submit for review.
//
// A spec here is exactly what POST /marketing/whatsapp/templates takes. Body
// text may use {{1}}, {{2}}…; a URL button may end in {{1}} (filled per send).
// A media header needs a sample — the form fills it from the newest published
// post of the right kind, and it can be pasted over.

export const CATEGORY_LABELS = {
  MARKETING: "Marketing",
  UTILITY: "Utility",
  AUTHENTICATION: "Authentication",
};

export const CATEGORY_HELP = {
  MARKETING:
    "Promotions, new posts, offers. Meta reviews the wording; the customer can opt out.",
  UTILITY:
    "Transactional updates about something the customer already did — orders, payments, deliveries.",
  AUTHENTICATION:
    "One-time passcodes. Meta writes the message; you only choose the expiry and the copy-code button.",
};

// Meta's own wording for an authentication template — shown read-only, the way
// Meta Business does, so nobody wonders why the body cannot be typed.
export const OTP_BODY = "{{1}} is your verification code.";
export const OTP_SECURITY_LINE = " For your security, do not share this code.";
export const OTP_FOOTER = (minutes) => `This code expires in ${minutes} minutes.`;

export const TEMPLATE_SAMPLES = [
  {
    id: "instagram_post",
    category: "MARKETING",
    title: "Instagram post",
    blurb: "A photo we published, with a button that opens the post.",
    spec: {
      name: "instagram_post",
      language: "en",
      category: "MARKETING",
      header: { format: "image", sample_url: "" },
      body: "We just posted something new on Instagram 📸 Tap below to take a look!",
      footer: "",
      buttons: [{ type: "url", text: "View Post", url: "https://www.instagram.com/{{1}}" }],
    },
    sampleFrom: "instagram:image",
  },
  {
    id: "instagram_reel",
    category: "MARKETING",
    title: "Instagram reel",
    blurb: "A reel we published, playable in the chat, with a button to open it.",
    spec: {
      name: "instagram_reel",
      language: "en",
      category: "MARKETING",
      header: { format: "video", sample_url: "" },
      body: "New reel just dropped 🎬 Watch it here and tell us what you think!",
      footer: "",
      buttons: [{ type: "url", text: "Watch on Instagram", url: "https://www.instagram.com/{{1}}" }],
    },
    sampleFrom: "instagram:video",
  },
  {
    id: "product_promotion",
    category: "MARKETING",
    title: "Product promotion",
    blurb: "Product photo, name and price, with Order Now and View Details.",
    spec: {
      name: "product_promo",
      language: "en",
      category: "MARKETING",
      header: { format: "image", sample_url: "" },
      body: "{{1}} is now available at {{2}} — delivery included. Order today and we ship within 24 hours.",
      body_samples: ["Wi-Fi Dash Cam", "₹2,499"],
      footer: "Reply STOP to opt out",
      buttons: [
        { type: "url", text: "Order Now", url: "https://mtm-store.com/{{1}}" },
        { type: "url", text: "View Details", url: "https://mtm-store.com/" },
      ],
    },
    sampleFrom: "instagram:image",
  },
  {
    id: "offer",
    category: "MARKETING",
    title: "Offer / announcement",
    blurb: "A headline, a short message and a Shop Now button. No media.",
    spec: {
      name: "festive_offer",
      language: "en",
      category: "MARKETING",
      header: { format: "text", text: "Festive offer ends Sunday" },
      body: "Hi {{1}}, get {{2}} off on every dash cam this week. Use code {{3}} at checkout.",
      body_samples: ["Asha", "15%", "FEST15"],
      footer: "Reply STOP to opt out",
      buttons: [{ type: "url", text: "Shop Now", url: "https://mtm-store.com/" }],
    },
  },
  {
    id: "order_update",
    category: "UTILITY",
    title: "Order update",
    blurb: "Status of an order the customer placed, with a tracking button.",
    spec: {
      name: "order_update",
      language: "en",
      category: "UTILITY",
      header: { format: "none" },
      body: "Hi {{1}}, your order {{2}} is {{3}}. Tap below to track it.",
      body_samples: ["Asha", "#10234", "out for delivery"],
      footer: "",
      buttons: [{ type: "url", text: "Track order", url: "https://mtm-store.com/track/{{1}}" }],
    },
  },
  {
    id: "payment_reminder",
    category: "UTILITY",
    title: "Payment reminder",
    blurb: "A pending amount on an existing order, with a Pay Now button.",
    spec: {
      name: "payment_reminder",
      language: "en",
      category: "UTILITY",
      header: { format: "none" },
      body: "{{1}}, a payment of {{2}} is pending for order {{3}}. Pay now to keep your dispatch on schedule.",
      body_samples: ["Asha", "₹2,499", "#10234"],
      footer: "",
      buttons: [{ type: "url", text: "Pay Now", url: "https://mtm-store.com/pay/{{1}}" }],
    },
  },
  {
    id: "otp",
    category: "AUTHENTICATION",
    title: "One-time passcode",
    blurb: "Login / verification code with a Copy code button. Wording is Meta's.",
    spec: {
      name: "login_code",
      language: "en",
      category: "AUTHENTICATION",
      header: { format: "none" },
      body: "",
      footer: "",
      buttons: [],
      otp: { expiry_minutes: 10, security_recommendation: true, button_text: "Copy code" },
    },
  },
  {
    id: "custom",
    category: "MARKETING",
    title: "Custom",
    blurb: "Start from a blank template.",
    spec: {
      name: "",
      language: "en",
      category: "MARKETING",
      header: { format: "none" },
      body: "",
      footer: "",
      buttons: [],
    },
  },
];
