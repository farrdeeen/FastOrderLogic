// src/landing/aiAgentsContent.js
// ─────────────────────────────────────────────────────────────────────────────
// Every word on the "Our AI Agents" pitch page.
//
// The copy lives apart from the layout because it is the part that gets revised
// most — a wording pass should never mean touching JSX. House style, agreed with
// the business side:
//   • the product is always "Aria AI", never bare "Aria"
//   • "specification", never "spec"
//   • no ", and" — a comma and the word "and" are not used together
//   • leaks are "operational", never "mechanical"
//   • the buyer is "the customer", never "he"
// ─────────────────────────────────────────────────────────────────────────────

export const HERO = {
  eyebrow: "FastOrderLogic · AI Commerce OS",
  title: ["A sales team that never sleeps,", "never forgets a follow-up,"],
  titleAccent: "never quotes the wrong price.",
  lede:
    "Aria AI negotiates and sells on WhatsApp. It answers specification questions. " +
    "It collects the full order. It takes the payment. It books the courier. It tells your " +
    "customer exactly where the parcel is — in their own language, at any hour of the night.",
  lede2:
    "Behind it: a brain you can click and edit, plus a marketing department of four more agents.",
  chips: [
    "WhatsApp-native",
    "22 Indian languages",
    "Delhivery + Ekart",
    "Razorpay",
    "Editable AI brain",
    "Meta & Google Ads",
  ],
  scrollHint: "Scroll to begin",
};

// The zero-friction promise. This is the objection every retailer raises first,
// so it gets its own band directly under the hero.
export const NO_APP = {
  title: "Your customer downloads nothing.",
  body:
    "No app to install. No login. No portal. No link to a system they have never seen. " +
    "Everything happens inside WhatsApp — the one app already open on their phone. " +
    "Your side gets the full dashboard. Their side is just a chat.",
  points: [
    { k: "No app download", v: "Nothing to install, ever" },
    { k: "No account to create", v: "No password, no OTP wall" },
    { k: "No new habit", v: "They already use WhatsApp daily" },
    { k: "Works on any phone", v: "₹6,000 Android to the newest iPhone" },
  ],
};

export const PROBLEM = {
  eyebrow: "The problem",
  title: "Every order you lose, you lose it for",
  titleAccent: "one of 8 reasons.",
  sub:
    "None of these are people problems. They are operational leaks. Each one has an operational fix.",
  reasons: [
    {
      n: "01",
      icon: "⏳",
      title: "Delayed response",
      body:
        "A customer asks for a price after your shift has ended. Nobody replies until the next " +
        "working morning. By that time the customer has already bought it from whoever answered first.",
    },
    {
      n: "02",
      icon: "🗣️",
      title: "Wrong language",
      body:
        "A Telugu enquiry gets an English reply. The thread goes quiet. You never know why — " +
        "it is recorded as no response rather than as a lost sale.",
    },
    {
      n: "03",
      icon: "📉",
      title: "No follow-up from the system",
      body:
        "The customer stopped replying halfway through. Nothing chased them. That is how a warm " +
        "lead goes cold — not through rejection but through silence.",
    },
    {
      n: "04",
      icon: "⌨️",
      title: "Improper customer order processing",
      body:
        "Chat to notepad to order form. Wrong pincode. Wrong variant. Wrong SKU. " +
        "Then a return, a refund plus a customer who will not come back.",
    },
    {
      n: "05",
      icon: "📦",
      title: "Improper order delivery",
      body:
        "A large share of your inbox is asking where the parcel is — a question the courier " +
        "already answered, retyped by a human who had to go and look it up.",
    },
    {
      n: "06",
      icon: "🤝",
      title: "Wrong negotiation",
      body:
        "Your junior gives ₹200 off a ₹150 margin, because nobody ever told the team where the " +
        "floor actually was. The deal closes. The order loses money.",
    },
    {
      n: "07",
      icon: "🎨",
      title: "Marketing inconsistency",
      body:
        "The designer left. The calendar has been empty ever since. Campaigns run untouched " +
        "for months because reviewing them is nobody's named job.",
    },
    {
      n: "08",
      icon: "🌙",
      title: "24×7 support inability",
      body:
        "Your team works fixed hours. Enquiries do not. Every hour outside the shift is an " +
        "unanswered customer, plus a competitor one message away.",
    },
  ],
  close:
    "Every leak above happens between the enquiry plus the invoice — the exact stretch where you " +
    "have no software, only staff. That gap is the product.",
};

export const PILLARS = [
  {
    id: "sells",
    eyebrow: "Meet the agent",
    icon: "🤖",
    title: "Aria AI negotiates and sells",
    lede:
      "It works the way your best salesperson works, at the hour your best salesperson is asleep.",
    points: [
      "Answers product plus specification questions from your live catalogue",
      "Recommends the right model rather than listing everything you stock",
      "Suggests a genuine add-on once — never nags, never blocks the order over it",
      "Moves every conversation toward a clear next step",
      "Sends real product photos automatically when asked",
    ],
  },
  {
    id: "protected",
    eyebrow: "Accuracy by design",
    icon: "🛡️",
    title: "It works in a protected sphere",
    lede:
      "The reason businesses distrust chatbots is that they make things up. This one is fenced.",
    points: [
      "Every price, SKU, delivery charge plus specification value is read from your live catalogue",
      "It never assumes a variant — it lists the real options then asks which one",
      "If a specification is not in your data it says the team will confirm it",
      "Only your own domains plus your official numbers can ever leave the bot",
      "It never asks for a card number, a UPI PIN or an OTP in chat",
    ],
  },
  {
    id: "orders",
    eyebrow: "Order collection",
    icon: "🧾",
    title: "Human-less conversation with the customer",
    lede:
      "From the first price question to a paid order, with nobody in the middle at any point.",
    points: [
      "Collects name, mobile, email, full address, product, variant plus quantity",
      "Returning customers skip the interview — details already on file are reused",
      "Confirms once then places the order. No second loop, no repeated questions",
      "A secure Razorpay link is generated plus sent automatically",
      "The order lands in your system with the correct SKU because nobody retyped it",
    ],
  },
  {
    id: "truth",
    eyebrow: "Truthfulness",
    icon: "📡",
    title: "It never assumes where your parcel is",
    lede:
      "Before answering any question about payment, dispatch or tracking, the system looks the " +
      "order up then hands Aria AI the facts.",
    points: [
      "Never says delivered unless the courier says delivered",
      "Never says paid unless the payment actually cleared",
      "Never invents an AWB, a carrier status or a delivery date",
      "Asking again for an item on an unpaid order pushes the payment rather than creating a duplicate",
      "Repairs, replacements plus GST corrections go straight to your human team",
    ],
  },
];

export const WHOLESALE = {
  eyebrow: "For wholesale suppliers",
  title: "A bulk buyer starts haggling.",
  titleAccent: "The floor holds.",
  sub:
    "Ask for more than your threshold — 10 pieces by default — of any product with a price band, " +
    "then the conversation switches into a negotiating branch. The customer is tagged a wholesaler " +
    "plus the agent walks a fixed ladder.",
  ladder: [
    { stage: "Stage 0 · Opening", value: "MAX", note: "Your maximum price per unit, plus the real delivery charge.", tone: "good" },
    { stage: "Stage 1 · First push-back", value: "MAX", sub: "+ free shipping", note: "Same price, delivery now waived. Give away the cheap thing first.", tone: "good" },
    { stage: "Stage 2 · First real cut", value: "▼", note: "The first genuine price concession.", tone: "warn" },
    { stage: "Stage 3 · Second cut", value: "▼▼", note: "One rung per push-back. Never two. Never skipped.", tone: "warn" },
    { stage: "Stage 4 · The floor 🔒", value: "FLOOR", note: "Your minimum. The ladder stops here for good — asking a fifth time changes nothing.", tone: "bad" },
  ],
  secret: {
    title: "The floor is never in the prompt",
    body1:
      "This is the part that matters. A prompt cannot keep a secret. Write “the minimum is ₹1,850, " +
      "never go below” then that number is one clever question away from your customer. Models leak " +
      "exactly this kind of anchor under pressure.",
    body2:
      "So the AI is never told your band at all. The server computes the one price it is allowed to " +
      "say next. That is the only number it receives. A jailbreak cannot move a number the model was " +
      "never given.",
  },
  book: {
    title: "Your wholesale price book",
    body:
      "MOQ price bands per product, managed in the dashboard. Everyone on your team can see the " +
      "book. Only the people you allow can edit it. GSTIN is collected on wholesale orders automatically.",
  },
};

export const OPS = {
  eyebrow: "Fulfilment",
  title: "Delhivery plus Ekart,",
  titleAccent: "wired straight in.",
  sub:
    "Not a tracking link in a footer. Live API integrations: push the shipment, get the AWB back, " +
    "print the slip, then let the customer's question answer itself.",
  steps: [
    { icon: "🧾", title: "Order paid", note: "Razorpay confirms" },
    { icon: "📤", title: "Pushed to courier", note: "One click, either carrier" },
    { icon: "🏷️", title: "AWB assigned", note: "Label plus dispatch slip" },
    { icon: "📲", title: "Customer told", note: "Automatic WhatsApp update" },
    { icon: "🔎", title: "Where is it?", note: "Answered from live data" },
    { icon: "✅", title: "Delivered", note: "POD recorded" },
  ],
  extras: [
    { title: "The right link, every time", body: "Each carrier's tracking URL is built in exactly one place, so an Ekart parcel can never be sent a Delhivery link." },
    { title: "Paperwork handled", body: "Dispatch slips, barcodes, offline proof-of-delivery plus serial-number search across every device you have shipped." },
    { title: "Exceptions surfaced", body: "Invoice-pending, stock reconciliation, COD requests plus orders needing attention each get their own view." },
    { title: "Follow-ups that fire", body: "One payment reminder for an unpaid order. One warm nudge for an unplaced one. Exactly one, never five." },
  ],
};

export const BRAIN = {
  eyebrow: "Brain setup",
  title: "Everything your AI knows,",
  titleAccent: "on one map you can click.",
  sub:
    "Most AI products give you a text box plus a shrug. This one gives you the actual brain — a live " +
    "graph where every instruction that reaches the model is a node you can open then rewrite.",
  regions: [
    { icon: "⚡", name: "Core Rules", body: "Persona, selling rules, greeting, payment message, handoff wording plus office hours. Every instruction that reaches a model lives here." },
    { icon: "📦", name: "Products", body: "Your live catalogue — names, prices, variants, delivery charges plus specifications." },
    { icon: "📖", name: "FAQ & Policy", body: "Warranty, returns, replacement, servicing plus delivery timelines. The source of truth for after-sales answers." },
    { icon: "🎓", name: "Team Answers", body: "Curated question to answer pairs your team has taught it. It never forgets one." },
    { icon: "❗", name: "Gaps", body: "Questions it could not answer, captured automatically. Your to-do list for making it smarter." },
    { icon: "👥", name: "Customer Memory", body: "Relationship tags plus thresholds — who is a wholesaler, who is a repeat buyer, who to treat how." },
  ],
  teach: [
    { title: "Click a node. Edit. Save.", body: "Live on every server in about a second. No release, no engineer, no ticket. Decide on Monday that you want a harder close, then you have a harder close on Monday." },
    { title: "Trace a question", body: "Type what a customer would say. The map lights up exactly which memories fire. You can finally see why it answered the way it did." },
    { title: "It tells you what it does not know", body: "Every unanswered question becomes a gap. Answer it once, from the map. It knows that answer forever, in every language." },
  ],
};

export const AGENTS = {
  eyebrow: "Marketing agents",
  title: "Four more agents.",
  titleAccent: "One marketing department.",
  sub:
    "A manager who owns the numbers, a planner who owns the calendar, a creative who makes the " +
    "assets plus a buyer who runs the ads. Each has its own editable charter, its own AI model " +
    "along with its own daily spend cap.",
  team: [
    {
      icon: "📊", name: "Top Manager", tone: "indigo",
      role: "Keeps the other three honest",
      points: [
        "Reads sales, spend plus campaign metrics on every run",
        "Reports ROAS, revenue, orders, customers closed plus spend per agent",
        "Delegates specific work to the other agents",
        "Says unavailable rather than estimating a number",
      ],
    },
    {
      icon: "📅", name: "Social Media Manager", tone: "cyan",
      role: "Owns what goes out, plus when",
      points: [
        "Posting calendar across Instagram, Facebook, YouTube plus WhatsApp",
        "Captions in the register your audience actually uses",
        "Schedules for Indian business hours",
        "Quotes prices only when a tool gave it the price",
      ],
    },
    {
      icon: "🎨", name: "Content Creator", tone: "violet",
      role: "Makes the postable assets",
      points: [
        "Product images with one clear message",
        "Product reels — AI video, only when a human authorised the spend",
        "Every creative is about a product that actually exists",
        "Editable text overlays before anything ships",
      ],
    },
    {
      icon: "📣", name: "Ad Agent", tone: "amber",
      role: "Runs Meta plus Google",
      points: [
        "Proposes, launches plus improves campaigns inside a budget you authorised",
        "Never raises a budget on its own initiative. It recommends then waits",
        "Every proposal states objective, daily budget in ₹, audience plus creatives",
        "Compares against the previous period then says what it would change",
      ],
    },
  ],
  autonomy: {
    title: "You decide how much rope each agent gets",
    modes: [
      { icon: "⏻", name: "Off", body: "The agent does nothing at all." },
      { icon: "🛡️", name: "Needs approval", body: "It does the thinking plus the making, then stops. Everything waits in one approval queue for a human click.", isDefault: true },
      { icon: "⚡", name: "Auto", body: "It acts on its own, inside its daily cap. Turn this on per agent, when that agent has earned it." },
    ],
    failClosed:
      "If a setting is ever unreadable or half-written, the system falls back to “needs approval”, " +
      "never to “auto”. A configuration accident can make an agent too cautious. It cannot make one reckless.",
    wallet:
      "Chat, product videos plus all four marketing agents bill into one ledger with a global monthly " +
      "ceiling. Hit it then the kill switch trips itself, survives a restart along with waiting for a " +
      "human to resume.",
  },
};

export const DASHBOARD = {
  eyebrow: "Visibility",
  title: "Business overview",
  titleAccent: "on one screen.",
  kpis: [
    { value: 1284, label: "Orders · this month", tone: "indigo", pct: 78 },
    { value: 41.7, label: "Revenue · this month", tone: "cyan", pre: "₹", post: "L", dec: 1, pct: 64 },
    { value: 37, label: "Orders closed by AI", tone: "green", post: "%", pct: 37 },
    { value: 86, label: "Recoverable drop-offs", tone: "amber", pct: 28 },
  ],
  note: "Illustrative figures shown for layout.",
  cols: [
    {
      title: "Sales by channel",
      body: "See exactly what the AI earned, next to your website, your marketplace plus your offline counter. The bot's contribution is a number rather than a feeling.",
      bars: [
        { k: "AI Assistant", v: 37, tone: "indigo" },
        { k: "Own store", v: 31, tone: "green" },
        { k: "Marketplace", v: 21, tone: "rose" },
        { k: "Offline", v: 11, tone: "cyan" },
      ],
    },
    {
      title: "Where money leaks",
      list: [
        "Carts abandoned before payment was started",
        "Payments abandoned at the gateway — they meant to buy",
        "COD requests against your policy",
        "AI failures — every question it could not handle",
        "Needs attention — the exception list rather than the whole list",
      ],
    },
    {
      title: "Built for a real team",
      list: [
        "Periods from Today out to 12 months, side by side",
        "New versus repeat customers, conversion plus growth",
        "Role-based access down to an individual tab",
        "Wholesale price book: everyone views, only who you allow edits",
        "Light plus dark, desktop plus phone",
      ],
    },
  ],
};

export const COST = {
  eyebrow: "The economics",
  title: "What this team costs you",
  titleAccent: "every single month.",
  sub: "To cover the same jobs with people — this is only Monday to Saturday, 11 AM to 8 PM.",
  rows: [
    { role: "Chat & sales executives × 2", note: "shift cover", m: 48000, y: 576000 },
    { role: "Order-entry / data operator", m: 18000, y: 216000 },
    { role: "Dispatch & courier coordinator", m: 22000, y: 264000 },
    { role: "Tele-caller", note: "follow-ups, payment chasing", m: 20000, y: 240000 },
    { role: "Social media executive", m: 28000, y: 336000 },
    { role: "Graphic designer", m: 30000, y: 360000 },
    { role: "Performance marketer / agency retainer", m: 40000, y: 480000 },
    { role: "EPF / ESI, seat, laptop, internet", note: "≈22%", m: 45320, y: 543840, muted: true },
  ],
  totalM: 251320,
  totalY: 3015840,
  disclaimer:
    "Illustrative Indian metro salary bands — replace with your own figures. Excludes recruitment " +
    "fees, notice-period overlap, attrition plus retraining. Running 24×7 instead of 54 hours a week " +
    "roughly triples the chat headcount alone.",
  covers: [
    "24 × 7 × 365",
    "22 languages",
    "Unlimited chats at once",
    "Never mistypes an order",
    "Never forgets a follow-up",
    "Never quotes below your floor",
    "Zero attrition",
    "Live reporting",
  ],
  compare: [
    { k: "Hours covered", people: "About 54 hours a week, Monday to Saturday", ai: "168 hours a week, every week" },
    { k: "First response", people: "Minutes, or the next working morning", ai: "Seconds, always" },
    { k: "Languages handled well", people: "One or two", ai: "22, detected from the script" },
    { k: "Conversations at once", people: "One each", ai: "Unlimited, in parallel" },
    { k: "Price discipline", people: "Varies by person, mood plus how hard the buyer pushes", ai: "Floor enforced server-side. It cannot be talked below it" },
    { k: "Follow-ups made", people: "Whoever remembers", ai: "Every one, automatically" },
    { k: "Product knowledge", people: "3 to 6 weeks to onboard, then partial", ai: "Complete from your catalogue, day one" },
    { k: "Changing a policy", people: "Brief seven people then hope it sticks", ai: "Edit one node. Live in about a second" },
    { k: "Remembering a customer", people: "Whatever is in someone's head", ai: "Full history, every single time" },
    { k: "Order accuracy", people: "Retyped by hand from a chat", ai: "Never retyped, so never mistyped" },
    { k: "Attrition plus notice periods", people: "Constant", ai: "None" },
    { k: "Scaling to 3× volume", people: "Hire, train, wait two months", ai: "Nothing changes" },
  ],
  closer:
    "Your people are not the problem. They are stuck doing work that should never have been human " +
    "work. Put them on the deals, the relationships plus the escalations. Let the agents do the " +
    "typing, chasing, tracking along with the reporting.",
};

export const ROLLOUT = {
  eyebrow: "Getting started",
  title: "Live in weeks,",
  titleAccent: "not quarters.",
  sub:
    "You are never asked to trust it on day one. Autonomy is dialled up only as it earns it. You can " +
    "turn any part of it back down in a click.",
  weeks: [
    { tag: "Week 1", title: "Wire it up", points: ["Your catalogue imported — prices, variants, delivery charges plus specifications", "WhatsApp Business number connected", "Brain seeded from your existing policy plus FAQ documents"] },
    { tag: "Week 2", title: "Watch it work", points: ["Aria AI answers on limited hours while your team reviews every reply", "You correct it live from the Brain Map", "Gaps get answered. Tone gets tuned to your brand"] },
    { tag: "Week 3", title: "Let it close", points: ["Order collection plus payment links switched on", "Courier push plus automatic dispatch updates live", "Follow-ups start running"] },
    { tag: "Week 4 →", title: "Turn on the rest", points: ["Wholesale ladder tuned to your real margins", "Marketing agents on needs-approval", "Autonomy raised agent by agent, as trust builds"] },
  ],
  need: ["A WhatsApp Business number", "Your product catalogue", "A Razorpay account", "Your Delhivery / Ekart account", "Your policy plus FAQ documents", "One person to review in week 2"],
  keep: ["Your customer relationships", "Your own WhatsApp number", "Your data", "Full control of every rule", "The off switch, always"],
};

export const PRICING = {
  eyebrow: "Investment",
  title: "Three numbers.",
  titleAccent: "Nothing hidden behind them.",
  sub:
    "One payment to build it around your business, a running balance for what the AI actually " +
    "consumes plus an annual licence for the platform.",
  cards: [
    {
      tag: "ONE-TIME", tone: "indigo",
      title: "Setup & integration",
      note: "Paid once, at the start",
      unit: "",
      includes: [
        "Catalogue import plus variant mapping",
        "WhatsApp Business onboarding",
        "Razorpay plus courier account wiring",
        "Brain built from your policies plus FAQs",
        "Wholesale bands configured to your margins",
        "Team training plus go-live support",
      ],
    },
    {
      tag: "MONTHLY · TOP-UP", tone: "cyan", featured: true,
      title: "AI wallet balance",
      note: "What the agents actually consume",
      unit: "/mo",
      includes: [
        "Funds every AI conversation, image, video plus agent run",
        "One ledger — chat, creatives plus marketing agents together",
        "Your ceiling, your per-agent daily caps",
        "Kill switch trips automatically at the limit",
        "Fully visible: cost per conversation, spend per agent",
        "Top up when you want more. It never overruns",
      ],
    },
    {
      tag: "ANNUAL", tone: "green",
      title: "Platform subscription",
      note: "The app, hosted plus maintained",
      unit: "/yr",
      includes: [
        "Sales agent, wholesale agent plus the four marketing agents",
        "Brain Map, dashboard plus wholesale price book",
        "Delhivery, Ekart plus Razorpay integrations",
        "Unlimited users with role-based access",
        "All updates plus new features",
        "Ongoing support",
      ],
    },
  ],
  footnote:
    "WhatsApp Business template charges, Razorpay transaction fees plus courier freight are billed " +
    "by those providers directly, at their rates.",
};

export const CTA = {
  eyebrow: "Book a call",
  title: "Somebody is typing into your WhatsApp",
  titleAccent: "right now.",
  sub: "The only question is whether anyone answers.",
  body:
    "Give us four weeks plus one WhatsApp number. We will show you what your inbox has been costing you.",
};
