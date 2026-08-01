// src/landing/AiAgentsPage.jsx
// ─────────────────────────────────────────────────────────────────────────────
// The public "Our AI Agents" pitch page, served at /ai-agents.
//
// Shape: a scroll-driven pitch deck rather than a slide deck. The original
// keyboard-driven deck (arrow keys, one 16:9 frame at a time) has no sensible
// mobile equivalent — a phone has no arrow keys and no 16:9 viewport. Scrolling
// IS the mobile navigation model, and it is also what makes the Apple-style
// camera fly-through possible: one continuous scroll position drives one
// continuous camera dolly through the three.js scene behind the content.
//
// Everything is theme-aware (dark default, light supported, remembered in
// localStorage) and everything is fluid down to a 320px viewport. Type scales
// with clamp() rather than breakpoints so there is no width where it looks
// broken between two rules.
//
// SEO: this is a client-rendered SPA with no prerender step, so the crawler has
// to execute JS to see the copy. Title/description/canonical/OG/JSON-LD are all
// injected on mount and cleaned up on unmount — see useSeo below.
// ─────────────────────────────────────────────────────────────────────────────

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import logo from "../assets/logo.png";
import { createScene } from "./aiAgentsScene";
import AiAgentsLeadForm from "./AiAgentsLeadForm";
import {
  HERO, NO_APP, PROBLEM, PILLARS, WHOLESALE, OPS, BRAIN,
  AGENTS, DASHBOARD, COST, ROLLOUT, PRICING, CTA,
} from "./aiAgentsContent";

const THEME_KEY = "fol_agents_theme";
const rupee = (n) => "₹" + Number(n).toLocaleString("en-IN");

/* ═══════════════════════════════════════════════════════════════════════════
   SEO — injected head tags, removed again on unmount so they never leak into
   the signed-in dashboard that shares this document.
   ═══════════════════════════════════════════════════════════════════════════ */
function useSeo() {
  useEffect(() => {
    const origin = window.location.origin;
    const url = `${origin}/ai-agents`;
    const title =
      "AI Sales Agent for WhatsApp | Order, Courier & Marketing Automation — FastOrderLogic";
    const description =
      "Aria AI sells and negotiates on WhatsApp in 22 Indian languages, collects the full order, " +
      "takes payment, books Delhivery or Ekart and updates your customer automatically. " +
      "No app download for your customer. Built for e-commerce brands and wholesale suppliers in India.";

    const prevTitle = document.title;
    document.title = title;

    const created = [];
    const setMeta = (attr, key, content) => {
      let el = document.head.querySelector(`meta[${attr}="${key}"]`);
      if (!el) {
        el = document.createElement("meta");
        el.setAttribute(attr, key);
        document.head.appendChild(el);
        created.push(el);
      }
      el.setAttribute("content", content);
    };

    setMeta("name", "description", description);
    setMeta("name", "keywords",
      "AI sales agent, WhatsApp sales automation, WhatsApp order collection, AI chatbot for ecommerce India, " +
      "wholesale price negotiation AI, Delhivery Ekart integration, AI marketing agents, " +
      "WhatsApp commerce, order management software India, AI customer support 24x7");
    setMeta("name", "robots", "index, follow, max-image-preview:large");
    setMeta("property", "og:type", "website");
    setMeta("property", "og:title", title);
    setMeta("property", "og:description", description);
    setMeta("property", "og:url", url);
    setMeta("property", "og:site_name", "FastOrderLogic");
    setMeta("property", "og:image", `${origin}/logo.png`);
    setMeta("name", "twitter:card", "summary_large_image");
    setMeta("name", "twitter:title", title);
    setMeta("name", "twitter:description", description);

    let canonical = document.head.querySelector('link[rel="canonical"]');
    if (!canonical) {
      canonical = document.createElement("link");
      canonical.rel = "canonical";
      document.head.appendChild(canonical);
      created.push(canonical);
    }
    const prevCanonical = canonical.getAttribute("href");
    canonical.setAttribute("href", url);

    // Structured data. SoftwareApplication + FAQPage are the two that actually
    // earn rich results for a product page like this.
    const ld = document.createElement("script");
    ld.type = "application/ld+json";
    ld.textContent = JSON.stringify([
      {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        name: "FastOrderLogic — Aria AI",
        applicationCategory: "BusinessApplication",
        operatingSystem: "Web, WhatsApp",
        description,
        url,
        offers: { "@type": "Offer", priceCurrency: "INR", availability: "https://schema.org/InStock" },
        featureList: [
          "AI sales agent on WhatsApp",
          "22 Indian languages",
          "Automated order collection and payment",
          "Delhivery and Ekart courier integration",
          "Wholesale price negotiation with a server-side floor",
          "Editable AI brain",
          "Four AI marketing agents",
        ],
      },
      {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        mainEntity: [
          {
            "@type": "Question",
            name: "Does my customer need to download an app?",
            acceptedAnswer: {
              "@type": "Answer",
              text: "No. There is no app to install, no login and no portal. Everything happens inside WhatsApp, the app already on your customer's phone. Your team gets the full dashboard.",
            },
          },
          {
            "@type": "Question",
            name: "Which languages does the AI sales agent support?",
            acceptedAnswer: {
              "@type": "Answer",
              text: "22 Indian languages, detected from the script the customer writes in, including Hindi, Tamil, Telugu, Bangla, Marathi, Gujarati, Kannada, Malayalam, Odia, Punjabi plus Hinglish.",
            },
          },
          {
            "@type": "Question",
            name: "Can the AI negotiate with wholesale buyers?",
            acceptedAnswer: {
              "@type": "Answer",
              text: "Yes. Bulk quantities trigger a negotiation ladder that walks from your maximum price down to your floor. The floor is enforced server-side and is never given to the AI model, so it cannot be talked below it.",
            },
          },
          {
            "@type": "Question",
            name: "Which couriers are integrated?",
            acceptedAnswer: {
              "@type": "Answer",
              text: "Delhivery and Ekart, through live APIs. Orders are pushed to the carrier, the AWB comes back, dispatch slips print and the customer is updated on WhatsApp automatically.",
            },
          },
        ],
      },
    ]);
    document.head.appendChild(ld);
    created.push(ld);

    return () => {
      document.title = prevTitle;
      if (prevCanonical) canonical.setAttribute("href", prevCanonical);
      created.forEach((el) => el.remove());
    };
  }, []);
}

/* ═══════════════════════════════════════════════════════════════════════════
   Document chrome.

   src/index.css paints html, body AND #root a hard-coded #f8f8f8, and gives the
   scrollbar track a light #f3f4f6. Those are global app styles this page cannot
   edit without touching the dashboard, so in dark mode they leak as a pale frame
   around the page plus a white strip down the scrollbar. index.html also carries
   Tailwind's bg-gray-100 on <body>.

   Rather than fight those with !important inside the component's scoped sheet
   (which cannot reach html/body/#root or the scrollbar pseudo-elements anyway),
   this injects one document-level sheet while the page is mounted and removes it
   on unmount, so the dashboard is never affected.
   ═══════════════════════════════════════════════════════════════════════════ */
function usePageChrome(theme) {
  useLayoutEffect(() => {
    const page = theme === "light" ? "#f7f8fc" : "#05070f";
    const thumb = theme === "light" ? "#c3cad8" : "#2a3350";
    const thumbHover = theme === "light" ? "#a7b0c2" : "#3b4670";

    let el = document.getElementById("ag-doc-chrome");
    if (!el) {
      el = document.createElement("style");
      el.id = "ag-doc-chrome";
      document.head.appendChild(el);
    }
    el.textContent = `
      html, body, #root {
        background-color: ${page} !important;
        /* color-scheme also drives form controls and the default scrollbar on
           Firefox and Safari, where the webkit pseudo-elements do not apply. */
        color-scheme: ${theme};
      }
      body { display: block !important; }
      #root { height: auto !important; min-height: 100%; }
      ::-webkit-scrollbar-track { background-color: ${page} !important; }
      ::-webkit-scrollbar-thumb { background-color: ${thumb} !important; }
      ::-webkit-scrollbar-thumb:hover { background-color: ${thumbHover} !important; }
    `;

    // Mobile browser chrome (the status/URL bar) should match, or the dark page
    // sits inside a teal bar left over from the PWA manifest colour.
    const meta = document.querySelector('meta[name="theme-color"]');
    const prev = meta ? meta.getAttribute("content") : null;
    if (meta) meta.setAttribute("content", page);

    return () => {
      el.remove();
      if (meta && prev !== null) meta.setAttribute("content", prev);
    };
  }, [theme]);
}

/* ═══════════════════════════════════════════════════════════════════════════
   Reveal-on-scroll. One shared IntersectionObserver for the whole page rather
   than one per element — with ~150 revealed nodes, per-element observers show
   up on a mid-range phone.
   ═══════════════════════════════════════════════════════════════════════════ */
function useReveal() {
  // useLayoutEffect, not useEffect: arming happens before the browser paints, so
  // there is no flash of fully-visible content collapsing into the hidden state.
  useLayoutEffect(() => {
    const root = document.querySelector(".ag");
    if (!root) return;
    // Progressive enhancement. The hidden state lives behind `.ag-anim`, which
    // only JS can add — so a failed bundle, a JS error or a crawler that does
    // not execute scripts still sees every word on the page rather than 112
    // elements stuck at opacity 0.
    root.classList.add("ag-anim");

    const els = root.querySelectorAll(".ag-r");
    if (!("IntersectionObserver" in window)) {
      els.forEach((e) => e.classList.add("in"));
      return;
    }
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((e) => {
          if (e.isIntersecting) {
            e.target.classList.add("in");
            io.unobserve(e.target);
          }
        });
      },
      { rootMargin: "0px 0px -12% 0px", threshold: 0.08 },
    );
    els.forEach((e) => io.observe(e));
    return () => {
      io.disconnect();
      root.classList.remove("ag-anim");
    };
  }, []);
}

/* Count-up numbers, triggered when the tile scrolls in. */
function Counter({ to, dec = 0, pre = "", post = "", dur = 1400 }) {
  const ref = useRef(null);
  const [val, setVal] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    let raf = 0, t0 = null, done = false;
    const step = (ts) => {
      if (t0 === null) t0 = ts;
      const p = Math.min(1, (ts - t0) / dur);
      setVal(to * (1 - Math.pow(1 - p, 3)));
      if (p < 1) raf = requestAnimationFrame(step);
    };
    const io = new IntersectionObserver((entries) => {
      entries.forEach((e) => {
        if (e.isIntersecting && !done) { done = true; raf = requestAnimationFrame(step); io.unobserve(el); }
      });
    }, { threshold: 0.3 });
    io.observe(el);
    return () => { cancelAnimationFrame(raf); io.disconnect(); };
  }, [to, dur]);
  const shown = dec ? val.toFixed(dec) : Math.round(val).toLocaleString("en-IN");
  return <span ref={ref}>{pre}{shown}{post}</span>;
}

/* ═══════════════════════════════════════════════════════════════════════════ */
export default function AiAgentsPage() {
  const [theme, setTheme] = useState(() => {
    try { return localStorage.getItem(THEME_KEY) || "dark"; } catch { return "dark"; }
  });
  const [navOpen, setNavOpen] = useState(false);
  const canvasRef = useRef(null);
  const sceneRef = useRef(null);

  useSeo();
  usePageChrome(theme);
  useReveal();

  useEffect(() => {
    try { localStorage.setItem(THEME_KEY, theme); } catch { /* private mode */ }
    sceneRef.current?.setTheme(theme);
  }, [theme]);

  // three.js lifecycle. Created once; the scroll handler only pushes a number.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let scene = null;
    try {
      scene = createScene(canvas, theme);
      sceneRef.current = scene;
    } catch (err) {
      // WebGL can be unavailable (old device, blocklisted driver, GPU crash).
      // The page must still read perfectly — the canvas is decoration.
      console.warn("AI agents scene unavailable:", err);
      canvas.style.display = "none";
      return;
    }
    let ticking = false;
    const onScroll = () => {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(() => {
        const max = document.documentElement.scrollHeight - window.innerHeight;
        scene.setProgress(max > 0 ? window.scrollY / max : 0);
        ticking = false;
      });
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
    return () => {
      window.removeEventListener("scroll", onScroll);
      scene.dispose();
      sceneRef.current = null;
    };
    // theme is applied through setTheme, not by rebuilding the scene.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const jump = useCallback((id) => {
    setNavOpen(false);
    document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, []);

  const sections = useMemo(() => ([
    { id: "ag-problem", label: "The problem" },
    { id: "ag-agent", label: "Aria AI" },
    { id: "ag-wholesale", label: "Wholesale" },
    { id: "ag-brain", label: "The brain" },
    { id: "ag-team", label: "Agents" },
    { id: "ag-cost", label: "Cost" },
    { id: "ag-pricing", label: "Pricing" },
  ]), []);

  return (
    <main className="ag" data-theme={theme}>
      <style>{CSS}</style>

      <canvas ref={canvasRef} className="ag-canvas" aria-hidden="true" />
      <div className="ag-veil" aria-hidden="true" />

      {/* ── Nav ─────────────────────────────────────────────────────────── */}
      <header className="ag-nav">
        <a className="ag-brand" href="/">
          <img src={logo} alt="" width="34" height="34" />
          <span>FastOrderLogic</span>
        </a>

        <nav className={`ag-nav-links ${navOpen ? "open" : ""}`}>
          {sections.map((s) => (
            <button key={s.id} type="button" onClick={() => jump(s.id)}>{s.label}</button>
          ))}
        </nav>

        <div className="ag-nav-actions">
          <button
            type="button"
            className="ag-icon-btn"
            aria-label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
          >
            {theme === "dark" ? "☀" : "☾"}
          </button>
          <button type="button" className="ag-cta-btn" onClick={() => jump("ag-book")}>Book a call</button>
          <button
            type="button"
            className="ag-burger"
            aria-label="Menu"
            aria-expanded={navOpen}
            onClick={() => setNavOpen((v) => !v)}
          >
            <span /><span /><span />
          </button>
        </div>
      </header>

      {/* ── Hero ────────────────────────────────────────────────────────── */}
      <section className="ag-hero">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{HERO.eyebrow}</p>
          <h1 className="ag-r" style={{ "--d": ".08s" }}>
            {HERO.title.map((line) => <span key={line}>{line}<br /></span>)}
            <em className="ag-grad">{HERO.titleAccent}</em>
          </h1>
          <p className="ag-lede ag-r" style={{ "--d": ".18s" }}>{HERO.lede}</p>
          <p className="ag-lede ag-r" style={{ "--d": ".24s" }}>{HERO.lede2}</p>
          <div className="ag-chips ag-r" style={{ "--d": ".3s" }}>
            {HERO.chips.map((c) => <span className="ag-chip" key={c}>{c}</span>)}
          </div>
          <button type="button" className="ag-primary ag-r" style={{ "--d": ".36s" }} onClick={() => jump("ag-book")}>
            Book a live walkthrough
          </button>
          <p className="ag-scrollhint ag-r" style={{ "--d": ".5s" }}>
            <span className="ag-mouse" /> {HERO.scrollHint}
          </p>
        </div>
      </section>

      {/* ── No app download ─────────────────────────────────────────────── */}
      <section className="ag-sec ag-band">
        <div className="ag-wrap">
          <div className="ag-noapp">
            <div className="ag-r">
              <p className="ag-eyebrow">Zero friction</p>
              <h2>{NO_APP.title}</h2>
              <p className="ag-body">{NO_APP.body}</p>
            </div>
            <div className="ag-noapp-grid">
              {NO_APP.points.map((p, i) => (
                <div className="ag-card ag-r" key={p.k} style={{ "--d": `${0.06 * i}s` }}>
                  <strong>{p.k}</strong>
                  <span>{p.v}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </section>

      {/* ── Problem: 8 reasons ──────────────────────────────────────────── */}
      <section className="ag-sec" id="ag-problem">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{PROBLEM.eyebrow}</p>
          <h2 className="ag-r">{PROBLEM.title} <em className="ag-grad">{PROBLEM.titleAccent}</em></h2>
          <p className="ag-sub ag-r">{PROBLEM.sub}</p>
          <div className="ag-reasons">
            {PROBLEM.reasons.map((r, i) => (
              <article className="ag-card ag-reason ag-r" key={r.n} style={{ "--d": `${0.05 * i}s` }}>
                <div className="ag-reason-top">
                  <span className="ag-reason-ico">{r.icon}</span>
                  <span className="ag-reason-n">{r.n}</span>
                </div>
                <h3>{r.title}</h3>
                <p>{r.body}</p>
              </article>
            ))}
          </div>
          <div className="ag-quote ag-r">{PROBLEM.close}</div>
        </div>
      </section>

      {/* ── Pillars ─────────────────────────────────────────────────────── */}
      <section className="ag-sec" id="ag-agent">
        <div className="ag-wrap ag-pillars">
          {PILLARS.map((p, i) => (
            <article className={`ag-pillar ag-r ${i % 2 ? "flip" : ""}`} key={p.id}>
              <div className="ag-pillar-head">
                <span className="ag-pillar-ico">{p.icon}</span>
                <p className="ag-eyebrow">{p.eyebrow}</p>
                <h2>{p.title}</h2>
                <p className="ag-body">{p.lede}</p>
              </div>
              <ul className="ag-list">
                {p.points.map((pt) => <li key={pt}>{pt}</li>)}
              </ul>
            </article>
          ))}
        </div>
      </section>

      {/* ── Wholesale ladder ────────────────────────────────────────────── */}
      <section className="ag-sec ag-band" id="ag-wholesale">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{WHOLESALE.eyebrow}</p>
          <h2 className="ag-r">{WHOLESALE.title} <em className="ag-grad">{WHOLESALE.titleAccent}</em></h2>
          <p className="ag-sub ag-r">{WHOLESALE.sub}</p>
          <div className="ag-two">
            <div className="ag-ladder">
              {WHOLESALE.ladder.map((s, i) => (
                <div className={`ag-rung ag-r t-${s.tone}`} key={s.stage} style={{ "--d": `${0.08 * i}s` }}>
                  <div>
                    <span className={`ag-tag t-${s.tone}`}>{s.stage}</span>
                    <p>{s.note}</p>
                  </div>
                  <div className="ag-rung-v">
                    {s.value}{s.sub && <em>{s.sub}</em>}
                  </div>
                </div>
              ))}
            </div>
            <div className="ag-stack">
              <div className="ag-card ag-glow ag-r">
                <h3>🔐 {WHOLESALE.secret.title}</h3>
                <p>{WHOLESALE.secret.body1}</p>
                <p>{WHOLESALE.secret.body2}</p>
              </div>
              <div className="ag-card ag-r">
                <h3>📕 {WHOLESALE.book.title}</h3>
                <p>{WHOLESALE.book.body}</p>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* ── Fulfilment ──────────────────────────────────────────────────── */}
      <section className="ag-sec">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{OPS.eyebrow}</p>
          <h2 className="ag-r">{OPS.title} <em className="ag-grad">{OPS.titleAccent}</em></h2>
          <p className="ag-sub ag-r">{OPS.sub}</p>
          <ol className="ag-pipeline">
            {OPS.steps.map((s, i) => (
              <li className="ag-r" key={s.title} style={{ "--d": `${0.07 * i}s` }}>
                <span className="ag-pipe-ico">{s.icon}</span>
                <strong>{s.title}</strong>
                <span className="ag-pipe-note">{s.note}</span>
              </li>
            ))}
          </ol>
          <div className="ag-grid4">
            {OPS.extras.map((e, i) => (
              <div className="ag-card ag-r" key={e.title} style={{ "--d": `${0.06 * i}s` }}>
                <h3>{e.title}</h3><p>{e.body}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* ── Brain ───────────────────────────────────────────────────────── */}
      <section className="ag-sec ag-band" id="ag-brain">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{BRAIN.eyebrow}</p>
          <h2 className="ag-r">{BRAIN.title} <em className="ag-grad">{BRAIN.titleAccent}</em></h2>
          <p className="ag-sub ag-r">{BRAIN.sub}</p>
          <div className="ag-grid3">
            {BRAIN.regions.map((r, i) => (
              <div className="ag-card ag-region ag-r" key={r.name} style={{ "--d": `${0.05 * i}s` }}>
                <h3><span>{r.icon}</span> {r.name}</h3>
                <p>{r.body}</p>
              </div>
            ))}
          </div>
          <div className="ag-grid3 ag-mt">
            {BRAIN.teach.map((t, i) => (
              <div className="ag-card ag-glow ag-r" key={t.title} style={{ "--d": `${0.06 * i}s` }}>
                <h3>{t.title}</h3><p>{t.body}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* ── Marketing agents ────────────────────────────────────────────── */}
      <section className="ag-sec" id="ag-team">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{AGENTS.eyebrow}</p>
          <h2 className="ag-r">{AGENTS.title} <em className="ag-grad">{AGENTS.titleAccent}</em></h2>
          <p className="ag-sub ag-r">{AGENTS.sub}</p>
          <div className="ag-grid4">
            {AGENTS.team.map((a, i) => (
              <article className={`ag-card ag-agent ag-r t-${a.tone}`} key={a.name} style={{ "--d": `${0.07 * i}s` }}>
                <span className="ag-agent-ico">{a.icon}</span>
                <h3>{a.name}</h3>
                <p className="ag-agent-role">{a.role}</p>
                <ul className="ag-list sm">{a.points.map((p) => <li key={p}>{p}</li>)}</ul>
              </article>
            ))}
          </div>

          <h3 className="ag-h3 ag-r">{AGENTS.autonomy.title}</h3>
          <div className="ag-grid3">
            {AGENTS.autonomy.modes.map((m, i) => (
              <div className={`ag-card ag-r ${m.isDefault ? "ag-glow" : ""}`} key={m.name} style={{ "--d": `${0.06 * i}s` }}>
                <h3><span>{m.icon}</span> {m.name}{m.isDefault && <em className="ag-default"> · default</em>}</h3>
                <p>{m.body}</p>
              </div>
            ))}
          </div>
          <div className="ag-two ag-mt">
            <div className="ag-card ag-r"><h3>🔒 It fails closed</h3><p>{AGENTS.autonomy.failClosed}</p></div>
            <div className="ag-card ag-r"><h3>💰 One AI wallet</h3><p>{AGENTS.autonomy.wallet}</p></div>
          </div>
        </div>
      </section>

      {/* ── Dashboard ───────────────────────────────────────────────────── */}
      <section className="ag-sec ag-band">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{DASHBOARD.eyebrow}</p>
          <h2 className="ag-r">{DASHBOARD.title} <em className="ag-grad">{DASHBOARD.titleAccent}</em></h2>
          <div className="ag-grid4">
            {DASHBOARD.kpis.map((k, i) => (
              <div className={`ag-card ag-kpi ag-r t-${k.tone}`} key={k.label} style={{ "--d": `${0.06 * i}s` }}>
                <div className="ag-kpi-v">
                  <Counter to={k.value} dec={k.dec || 0} pre={k.pre || ""} post={k.post || ""} />
                </div>
                <div className="ag-kpi-l">{k.label}</div>
                <div className="ag-track"><i style={{ width: `${k.pct}%` }} /></div>
              </div>
            ))}
          </div>
          <p className="ag-note ag-r">{DASHBOARD.note}</p>
          <div className="ag-grid3">
            {DASHBOARD.cols.map((c, i) => (
              <div className="ag-card ag-r" key={c.title} style={{ "--d": `${0.06 * i}s` }}>
                <h3>{c.title}</h3>
                {c.body && <p>{c.body}</p>}
                {c.bars && (
                  <div className="ag-bars">
                    {c.bars.map((b) => (
                      <div key={b.k}>
                        <div className="ag-bar-top"><span>{b.k}</span><span>{b.v}%</span></div>
                        <div className="ag-track"><i className={`t-${b.tone}`} style={{ width: `${b.v}%` }} /></div>
                      </div>
                    ))}
                  </div>
                )}
                {c.list && <ul className="ag-list sm">{c.list.map((x) => <li key={x}>{x}</li>)}</ul>}
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* ── Cost ────────────────────────────────────────────────────────── */}
      <section className="ag-sec" id="ag-cost">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{COST.eyebrow}</p>
          <h2 className="ag-r">{COST.title} <em className="ag-grad">{COST.titleAccent}</em></h2>
          <p className="ag-sub ag-r">{COST.sub}</p>

          <div className="ag-two cost">
            <div className="ag-card ag-r">
              <div className="ag-tablewrap">
                <table className="ag-table">
                  <thead><tr><th>Role you would hire</th><th>Monthly</th><th>Per year</th></tr></thead>
                  <tbody>
                    {COST.rows.map((r) => (
                      <tr key={r.role} className={r.muted ? "muted" : ""}>
                        <td>{r.role}{r.note && <em> ({r.note})</em>}</td>
                        <td className="num">{rupee(r.m)}</td>
                        <td className="num">{rupee(r.y)}</td>
                      </tr>
                    ))}
                    <tr className="tot">
                      <td>Total headcount cost</td>
                      <td className="num bad">{rupee(COST.totalM)}</td>
                      <td className="num bad">{rupee(COST.totalY)}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p className="ag-note">{COST.disclaimer}</p>
            </div>

            <div className="ag-card ag-glow ag-r">
              <h3>FastOrderLogic</h3>
              <p className="ag-note">Same jobs. 24 hours a day, 365 days a year.</p>
              {["One-time setup & integration", "AI wallet · per month", "Platform subscription · per year"].map((l) => (
                <div className="ag-blank" key={l}>
                  <span className="ag-kpi-l">{l}</span>
                  <div><b>₹</b><i /></div>
                </div>
              ))}
              <p className="ag-kpi-l ag-mt">Covers all eight reasons above — and then some</p>
              <div className="ag-chips tight">
                {COST.covers.map((c) => <span className="ag-chip good" key={c}>{c}</span>)}
              </div>
              <p className="ag-body ag-mt">
                Against <b className="bad">{rupee(COST.totalY)} a year</b> of salaries, the question is not
                whether this pays for itself. It is <b className="good">how quickly.</b>
              </p>
            </div>
          </div>

          <h3 className="ag-h3 ag-r">And there are things you cannot hire at any price.</h3>
          <div className="ag-card ag-r">
            <div className="ag-tablewrap">
              <table className="ag-table compare">
                <thead><tr><th /><th className="bad">A 7-person team</th><th className="good">FastOrderLogic</th></tr></thead>
                <tbody>
                  {COST.compare.map((c) => (
                    <tr key={c.k}><td><b>{c.k}</b></td><td>{c.people}</td><td className="good">{c.ai}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
          <div className="ag-quote ag-r">{COST.closer}</div>
        </div>
      </section>

      {/* ── Rollout ─────────────────────────────────────────────────────── */}
      <section className="ag-sec ag-band">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{ROLLOUT.eyebrow}</p>
          <h2 className="ag-r">{ROLLOUT.title} <em className="ag-grad">{ROLLOUT.titleAccent}</em></h2>
          <p className="ag-sub ag-r">{ROLLOUT.sub}</p>
          <div className="ag-grid4">
            {ROLLOUT.weeks.map((w, i) => (
              <div className="ag-card ag-r" key={w.tag} style={{ "--d": `${0.07 * i}s` }}>
                <span className="ag-tag t-good">{w.tag}</span>
                <h3>{w.title}</h3>
                <ul className="ag-list sm">{w.points.map((p) => <li key={p}>{p}</li>)}</ul>
              </div>
            ))}
          </div>
          <div className="ag-two ag-mt">
            <div className="ag-card ag-r"><h3>📋 What we need from you</h3>
              <div className="ag-chips tight">{ROLLOUT.need.map((n) => <span className="ag-chip" key={n}>{n}</span>)}</div></div>
            <div className="ag-card ag-r"><h3>🤝 What you keep</h3>
              <div className="ag-chips tight">{ROLLOUT.keep.map((n) => <span className="ag-chip good" key={n}>{n}</span>)}</div></div>
          </div>
        </div>
      </section>

      {/* ── Pricing ─────────────────────────────────────────────────────── */}
      <section className="ag-sec" id="ag-pricing">
        <div className="ag-wrap">
          <p className="ag-eyebrow ag-r">{PRICING.eyebrow}</p>
          <h2 className="ag-r">{PRICING.title} <em className="ag-grad">{PRICING.titleAccent}</em></h2>
          <p className="ag-sub ag-r">{PRICING.sub}</p>
          <div className="ag-grid3 price">
            {PRICING.cards.map((c, i) => (
              <article className={`ag-card ag-price ag-r t-${c.tone} ${c.featured ? "ag-glow" : ""}`} key={c.title} style={{ "--d": `${0.08 * i}s` }}>
                <span className={`ag-tag t-${c.tone}`}>{c.tag}</span>
                <h3>{c.title}</h3>
                <p className="ag-note">{c.note}</p>
                <div className="ag-price-amt"><b>₹</b><i />{c.unit && <span>{c.unit}</span>}</div>
                <ul className="ag-list sm">{c.includes.map((x) => <li key={x}>{x}</li>)}</ul>
              </article>
            ))}
          </div>
          <p className="ag-note center ag-r">{PRICING.footnote}</p>
        </div>
      </section>

      {/* ── Book a call ─────────────────────────────────────────────────── */}
      <section className="ag-sec ag-band" id="ag-book">
        <div className="ag-wrap">
          <div className="ag-two book">
            <div className="ag-r">
              <p className="ag-eyebrow">{CTA.eyebrow}</p>
              <h2>{CTA.title} <em className="ag-grad">{CTA.titleAccent}</em></h2>
              <p className="ag-lede">{CTA.sub}</p>
              <p className="ag-body">{CTA.body}</p>
              <div className="ag-chips tight ag-mt">
                <span className="ag-chip">💬 Sells 24×7</span>
                <span className="ag-chip">🌏 22 languages</span>
                <span className="ag-chip">🤝 Never below your floor</span>
                <span className="ag-chip">🚚 Ships plus tracks itself</span>
                <span className="ag-chip">📱 No app for your customer</span>
              </div>
            </div>
            <AiAgentsLeadForm />
          </div>
        </div>
      </section>

      <footer className="ag-foot">
        <div className="ag-wrap">
          <span>FastOrderLogic · Maseehum Task Manager Pvt. Ltd.</span>
          <a href="/">Back to main site</a>
        </div>
      </footer>
    </main>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   Styles. Scoped under .ag so nothing here can reach the dashboard or the
   existing public site, both of which share this document.
   ═══════════════════════════════════════════════════════════════════════════ */
const CSS = `
.ag{
  --ink:#eef2fb; --ink2:#cdd6e8; --ink3:#95a1bd; --ink4:#7c89a3;
  --card:rgba(15,21,38,0.80); --line:rgba(148,163,184,0.18); --line2:rgba(148,163,184,0.32);
  --band:rgba(148,163,184,0.035);
  --indigo:#818cf8; --violet:#a78bfa; --cyan:#22d3ee;
  --green:#34d399; --amber:#fbbf24; --rose:#fb7185;
  --page:#05070f;
  --shadow:0 1px 2px rgba(0,0,0,.45),0 20px 48px -26px rgba(0,0,0,.95);
  position:relative; min-height:100dvh; background:var(--page); color:var(--ink);
  font-family:"IBM Plex Sans",Inter,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  overflow-x:hidden; -webkit-font-smoothing:antialiased;
}
.ag[data-theme="light"]{
  --ink:#0f172a; --ink2:#334155; --ink3:#475569; --ink4:#64748b;
  --card:rgba(255,255,255,0.86); --line:#e2e8f0; --line2:#cbd5e1;
  --band:rgba(99,102,241,0.04);
  --indigo:#4f46e5; --violet:#7c3aed; --cyan:#0891b2;
  --green:#059669; --amber:#b45309; --rose:#e11d48;
  --page:#f7f8fc;
  --shadow:0 1px 3px rgba(16,24,40,.06),0 18px 40px -28px rgba(16,24,40,.35);
}
.ag *{box-sizing:border-box}
.ag h1,.ag h2,.ag h3{margin:0;letter-spacing:-.022em;line-height:1.12}
.ag p{margin:0}
.ag em{font-style:normal}

/* 3D canvas sits behind everything, fixed so the camera reads as a fly-through */
.ag-canvas{position:fixed;inset:0;width:100%;height:100%;z-index:0;pointer-events:none}
.ag-veil{position:fixed;inset:0;z-index:1;pointer-events:none;
  background:radial-gradient(120% 80% at 50% 0%,transparent 20%,var(--page) 88%)}
.ag[data-theme="light"] .ag-veil{background:radial-gradient(120% 80% at 50% 0%,transparent 26%,var(--page) 86%)}
.ag > *:not(.ag-canvas):not(.ag-veil){position:relative;z-index:2}

.ag-wrap{width:min(1180px,100% - clamp(28px,7vw,96px));margin-inline:auto}

/* ── Nav ─────────────────────────────────────────────────────────────────── */
.ag-nav{position:sticky;top:0;z-index:40;display:flex;align-items:center;gap:14px;
  padding:12px clamp(14px,4vw,48px);min-height:66px;
  background:color-mix(in srgb,var(--page) 82%,transparent);
  backdrop-filter:blur(16px);border-bottom:1px solid var(--line)}
.ag-brand{display:inline-flex;align-items:center;gap:9px;color:inherit;text-decoration:none;
  font-weight:800;font-size:clamp(14px,2.4vw,17px);white-space:nowrap}
.ag-brand img{border-radius:7px;object-fit:contain}
.ag-nav-links{display:flex;gap:2px;flex:1;justify-content:center;min-width:0}
.ag-nav-links button{background:none;border:0;cursor:pointer;font:inherit;font-size:13.5px;
  font-weight:600;color:var(--ink3);padding:8px 11px;border-radius:8px;white-space:nowrap;
  transition:color .18s,background .18s}
.ag-nav-links button:hover{color:var(--ink);background:var(--band)}
.ag-nav-actions{display:flex;align-items:center;gap:8px;margin-left:auto}
.ag-icon-btn{width:38px;height:38px;border-radius:9px;border:1px solid var(--line2);
  background:var(--card);color:var(--ink2);cursor:pointer;font-size:15px;line-height:1;
  display:grid;place-items:center;transition:transform .15s,border-color .18s}
.ag-icon-btn:hover{transform:translateY(-1px);border-color:var(--indigo)}
.ag-cta-btn{border:0;cursor:pointer;font:inherit;font-size:13.5px;font-weight:700;color:#fff;
  padding:10px 17px;border-radius:9px;white-space:nowrap;
  background:linear-gradient(96deg,var(--indigo),var(--violet));
  box-shadow:0 8px 22px -10px rgba(129,140,248,.9);transition:transform .15s}
.ag-cta-btn:hover{transform:translateY(-1px)}
.ag-burger{display:none;width:38px;height:38px;border-radius:9px;border:1px solid var(--line2);
  background:var(--card);cursor:pointer;flex-direction:column;gap:4px;align-items:center;justify-content:center}
.ag-burger span{width:16px;height:2px;border-radius:2px;background:var(--ink2)}

/* ── Type ────────────────────────────────────────────────────────────────── */
.ag-eyebrow{font-size:12px;font-weight:800;letter-spacing:.18em;text-transform:uppercase;
  color:var(--indigo);display:flex;align-items:center;gap:10px;margin-bottom:14px}
.ag-eyebrow::before{content:"";width:26px;height:2px;border-radius:2px;flex-shrink:0;
  background:linear-gradient(90deg,var(--indigo),var(--cyan))}
.ag h1{font-size:clamp(31px,6.2vw,66px);font-weight:800}
.ag h2{font-size:clamp(25px,4.4vw,44px);font-weight:800;margin-bottom:12px}
.ag h3{font-size:clamp(16px,2.1vw,19px);font-weight:750;margin-bottom:8px}
.ag-h3{font-size:clamp(19px,2.8vw,27px)!important;margin:clamp(34px,5vw,56px) 0 20px}
.ag-grad{background:linear-gradient(96deg,var(--indigo) 0%,var(--violet) 44%,var(--cyan) 92%);
  -webkit-background-clip:text;background-clip:text;color:transparent}
.ag-lede{font-size:clamp(15.5px,1.9vw,20px);line-height:1.58;color:var(--ink2);max-width:62ch;margin-top:16px}
.ag-sub{font-size:clamp(14.5px,1.7vw,17px);line-height:1.6;color:var(--ink3);max-width:70ch;margin-bottom:26px}
.ag-body{font-size:clamp(14.5px,1.65vw,16.5px);line-height:1.62;color:var(--ink2);margin-top:12px}
.ag-note{font-size:12.5px;line-height:1.55;color:var(--ink4);margin-top:12px}
.ag-note.center{text-align:center;margin-top:22px}
.ag .bad{color:var(--rose)} .ag .good{color:var(--green)}
.ag-mt{margin-top:20px}

/* ── Reveal ──────────────────────────────────────────────────────────────── */
/* Hidden only once JS has armed the page (see useReveal). Without .ag-anim every
   .ag-r is simply visible, which is the correct no-JS / bundle-failure state. */
.ag.ag-anim .ag-r{opacity:0;transform:translateY(26px);
  transition:opacity .7s cubic-bezier(.2,.8,.25,1) var(--d,0s),transform .7s cubic-bezier(.2,.8,.25,1) var(--d,0s)}
.ag.ag-anim .ag-r.in{opacity:1;transform:none}

/* ── Sections ────────────────────────────────────────────────────────────── */
.ag-hero{min-height:calc(100dvh - 66px);display:flex;align-items:center;
  padding:clamp(40px,8vw,90px) 0 clamp(50px,8vw,80px)}
.ag-sec{padding:clamp(56px,9vw,110px) 0}
.ag-band{background:var(--band);border-block:1px solid var(--line)}

.ag-chips{display:flex;flex-wrap:wrap;gap:9px;margin-top:26px}
.ag-chips.tight{margin-top:12px;gap:7px}
.ag-chip{font-size:12.5px;font-weight:650;padding:7px 13px;border-radius:999px;
  background:var(--band);border:1px solid var(--line2);color:var(--ink2)}
.ag-chip.good{border-color:color-mix(in srgb,var(--green) 45%,transparent);
  color:var(--green);background:color-mix(in srgb,var(--green) 10%,transparent)}
.ag-primary{margin-top:30px;border:0;cursor:pointer;font:inherit;font-weight:750;color:#fff;
  font-size:clamp(14.5px,1.8vw,16px);padding:14px 28px;border-radius:11px;
  background:linear-gradient(96deg,var(--indigo),var(--violet));
  box-shadow:0 14px 34px -12px rgba(129,140,248,.85);transition:transform .16s}
.ag-primary:hover{transform:translateY(-2px)}
.ag-scrollhint{display:flex;align-items:center;gap:10px;margin-top:clamp(28px,5vw,52px);
  font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--ink4)}
.ag-mouse{width:19px;height:30px;border:1.5px solid var(--line2);border-radius:10px;position:relative;flex-shrink:0}
.ag-mouse::after{content:"";position:absolute;left:50%;top:6px;width:3px;height:6px;border-radius:2px;
  background:var(--indigo);transform:translateX(-50%);animation:agScroll 1.9s ease-in-out infinite}
@keyframes agScroll{0%,100%{opacity:0;transform:translate(-50%,0)}45%{opacity:1;transform:translate(-50%,9px)}}

/* ── Cards + grids ───────────────────────────────────────────────────────── */
.ag-card{background:var(--card);border:1px solid var(--line);border-radius:15px;
  padding:clamp(17px,2.4vw,24px);box-shadow:var(--shadow);backdrop-filter:blur(9px)}
.ag-card h3{color:var(--ink)}
.ag-card p{font-size:clamp(13.8px,1.55vw,15.3px);line-height:1.6;color:var(--ink2);margin-top:8px}
.ag-glow{border-color:color-mix(in srgb,var(--indigo) 42%,transparent);
  box-shadow:var(--shadow),0 0 44px -22px color-mix(in srgb,var(--indigo) 80%,transparent)}
.ag-grid3{display:grid;gap:15px;grid-template-columns:repeat(3,1fr)}
.ag-grid4{display:grid;gap:15px;grid-template-columns:repeat(4,1fr)}
.ag-two{display:grid;gap:18px;grid-template-columns:1fr 1fr;align-items:start}
.ag-two.cost{grid-template-columns:1.5fr 1fr}
.ag-stack{display:flex;flex-direction:column;gap:15px}
/* A grid/flex item defaults to min-width:auto, so it refuses to shrink below its
   content. That silently defeats the overflow-x:auto on .ag-tablewrap: the
   wrapper grows to the table's min-width instead of scrolling, and .ag's
   overflow-x:hidden then CLIPS the table off-screen on a phone. */
.ag-grid3 > *,.ag-grid4 > *,.ag-two > *,.ag-reasons > *,.ag-pillar > *,.ag-pipeline > *{min-width:0}
.ag-card{min-width:0}

.ag-list{list-style:none;display:flex;flex-direction:column;gap:9px;margin:14px 0 0;padding:0}
.ag-list li{position:relative;padding-left:22px;font-size:clamp(13.8px,1.55vw,15.5px);
  line-height:1.55;color:var(--ink2)}
.ag-list.sm li{font-size:13.6px;padding-left:19px}
.ag-list li::before{content:"";position:absolute;left:1px;top:8px;width:7px;height:7px;border-radius:2px;
  background:linear-gradient(135deg,var(--indigo),var(--cyan))}

.ag-quote{margin-top:clamp(24px,4vw,40px);padding:clamp(17px,2.4vw,24px);border-radius:15px;
  background:var(--card);border:1px solid var(--line);border-left:3px solid var(--indigo);
  font-size:clamp(15px,1.8vw,18px);line-height:1.58;color:var(--ink2)}

/* No-app band */
.ag-noapp{display:grid;gap:26px;grid-template-columns:1fr 1fr;align-items:center}
.ag-noapp-grid{display:grid;gap:12px;grid-template-columns:1fr 1fr}
.ag-noapp-grid .ag-card{padding:15px 17px}
.ag-noapp-grid strong{display:block;font-size:14.5px;color:var(--ink)}
.ag-noapp-grid span{display:block;font-size:12.8px;color:var(--ink4);margin-top:4px}

/* Reasons */
.ag-reasons{display:grid;gap:15px;grid-template-columns:repeat(4,1fr)}
.ag-reason-top{display:flex;align-items:center;justify-content:space-between;margin-bottom:10px}
.ag-reason-ico{font-size:22px}
.ag-reason-n{font-size:12px;font-weight:800;letter-spacing:.1em;color:var(--ink4)}
.ag-reason h3{font-size:16.5px}

/* Pillars */
.ag-pillars{display:flex;flex-direction:column;gap:clamp(30px,5vw,58px)}
.ag-pillar{display:grid;gap:clamp(18px,3vw,44px);grid-template-columns:1fr 1fr;align-items:center}
.ag-pillar.flip .ag-pillar-head{order:2}
.ag-pillar-ico{font-size:34px;display:block;margin-bottom:12px}

/* Ladder */
.ag-ladder{display:flex;flex-direction:column;gap:9px}
.ag-rung{display:flex;align-items:center;justify-content:space-between;gap:14px;
  padding:14px 17px;border-radius:13px;background:var(--card);border:1px solid var(--line);
  box-shadow:var(--shadow)}
.ag-rung p{font-size:13.4px;line-height:1.5;color:var(--ink3);margin-top:7px}
.ag-rung-v{font-size:clamp(17px,2.2vw,22px);font-weight:800;text-align:right;white-space:nowrap;line-height:1.15}
.ag-rung-v em{display:block;font-size:12px;font-weight:700;color:var(--ink4)}
.ag-rung.t-good{border-color:color-mix(in srgb,var(--green) 40%,transparent)}
.ag-rung.t-good .ag-rung-v{color:var(--green)}
.ag-rung.t-warn{border-color:color-mix(in srgb,var(--amber) 38%,transparent)}
.ag-rung.t-warn .ag-rung-v{color:var(--amber)}
.ag-rung.t-bad{border-color:color-mix(in srgb,var(--rose) 50%,transparent);
  background:color-mix(in srgb,var(--rose) 7%,var(--card))}
.ag-rung.t-bad .ag-rung-v{color:var(--rose)}
.ag-tag{display:inline-block;font-size:11px;font-weight:800;letter-spacing:.08em;text-transform:uppercase;
  padding:5px 10px;border-radius:999px;background:var(--band);border:1px solid var(--line2);color:var(--ink3)}
.ag-tag.t-good{color:var(--green);border-color:color-mix(in srgb,var(--green) 45%,transparent)}
.ag-tag.t-warn{color:var(--amber);border-color:color-mix(in srgb,var(--amber) 45%,transparent)}
.ag-tag.t-bad{color:var(--rose);border-color:color-mix(in srgb,var(--rose) 45%,transparent)}
.ag-tag.t-indigo{color:var(--indigo);border-color:color-mix(in srgb,var(--indigo) 45%,transparent)}
.ag-tag.t-cyan{color:var(--cyan);border-color:color-mix(in srgb,var(--cyan) 45%,transparent)}
.ag-tag.t-green{color:var(--green);border-color:color-mix(in srgb,var(--green) 45%,transparent)}

/* Pipeline */
.ag-pipeline{list-style:none;display:grid;grid-template-columns:repeat(6,1fr);gap:12px;
  margin:0 0 26px;padding:0;position:relative}
.ag-pipeline li{text-align:center;padding:16px 8px;border-radius:13px;background:var(--card);
  border:1px solid var(--line);box-shadow:var(--shadow)}
.ag-pipe-ico{font-size:24px;display:block;margin-bottom:9px}
.ag-pipeline strong{display:block;font-size:13.8px;color:var(--ink)}
.ag-pipe-note{display:block;font-size:11.8px;color:var(--ink4);margin-top:4px}

/* Agents */
.ag-agent-ico{font-size:30px;display:block;margin-bottom:9px}
.ag-agent-role{font-size:12.6px!important;color:var(--ink4)!important;margin-top:2px!important}
.ag-agent.t-indigo{border-top:2px solid var(--indigo)}
.ag-agent.t-cyan{border-top:2px solid var(--cyan)}
.ag-agent.t-violet{border-top:2px solid var(--violet)}
.ag-agent.t-amber{border-top:2px solid var(--amber)}
.ag-default{font-size:12px;font-weight:600;color:var(--ink4)}
.ag-region h3 span{margin-right:5px}

/* KPI */
.ag-kpi-v{font-size:clamp(26px,3.6vw,40px);font-weight:800;letter-spacing:-.03em;line-height:1}
.ag-kpi.t-green .ag-kpi-v{color:var(--green)}
.ag-kpi.t-amber .ag-kpi-v{color:var(--amber)}
.ag-kpi-l{font-size:11.5px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;
  color:var(--ink4);margin-top:8px}
.ag-track{height:7px;border-radius:999px;background:var(--band);overflow:hidden;margin-top:12px;
  border:1px solid var(--line)}
.ag-track i{display:block;height:100%;border-radius:999px;
  background:linear-gradient(90deg,var(--indigo),var(--cyan));
  transform-origin:left;animation:agGrow 1.1s cubic-bezier(.2,.85,.25,1) both}
.ag-track i.t-indigo{background:var(--indigo)} .ag-track i.t-green{background:var(--green)}
.ag-track i.t-rose{background:var(--rose)} .ag-track i.t-cyan{background:var(--cyan)}
@keyframes agGrow{from{transform:scaleX(0)}to{transform:scaleX(1)}}
.ag-bars{display:flex;flex-direction:column;gap:10px;margin-top:14px}
.ag-bar-top{display:flex;justify-content:space-between;font-size:12.5px;color:var(--ink3);margin-bottom:5px}

/* Tables */
.ag-tablewrap{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%;
  /* Hint to the reader that this scrolls sideways on a narrow screen. */
  overscroll-behavior-x:contain}
.ag-table{width:100%;border-collapse:collapse;font-size:14.5px;min-width:440px}
.ag-table th{font-size:11px;font-weight:800;letter-spacing:.1em;text-transform:uppercase;
  color:var(--ink4);text-align:left;padding:0 12px 11px;border-bottom:1px solid var(--line)}
.ag-table th:not(:first-child){text-align:right}
.ag-table.compare th:not(:first-child){text-align:left}
.ag-table td{padding:10px 12px;border-bottom:1px solid var(--line);color:var(--ink2);vertical-align:top}
.ag-table td.num{text-align:right;font-variant-numeric:tabular-nums;font-weight:700;color:var(--ink);white-space:nowrap}
.ag-table tr.muted td{color:var(--ink4);font-size:13px}
.ag-table tr.tot td{border-top:1.5px solid var(--line2);border-bottom:0;font-weight:800;
  color:var(--ink);padding-top:13px;font-size:15.5px}
.ag-table td em{color:var(--ink4);font-size:12.5px}
.ag-table.compare{min-width:620px}
.ag-table.compare td:first-child{width:26%}

/* Price blanks */
.ag-blank{margin-top:16px}
.ag-blank > div{display:flex;align-items:baseline;gap:10px;margin-top:5px}
.ag-blank b{font-size:26px;font-weight:800;color:var(--ink3)}
.ag-blank i{flex:1;border-bottom:2px dashed var(--line2);height:22px}
.ag-price{display:flex;flex-direction:column}
.ag-price .ag-tag{align-self:flex-start;margin-bottom:14px}
.ag-price-amt{display:flex;align-items:baseline;gap:11px;margin:18px 0 4px}
.ag-price-amt b{font-size:clamp(34px,4.6vw,46px);font-weight:800;color:var(--ink3);line-height:1}
.ag-price-amt i{flex:1;border-bottom:3px dashed var(--line2);height:34px}
.ag-price-amt span{font-size:17px;font-weight:700;color:var(--ink4)}
.ag-two.book{grid-template-columns:1fr 1fr;align-items:start;gap:clamp(20px,4vw,48px)}

/* Footer */
.ag-foot{border-top:1px solid var(--line);padding:26px 0;font-size:13px;color:var(--ink4)}
.ag-foot .ag-wrap{display:flex;justify-content:space-between;gap:14px;flex-wrap:wrap}
.ag-foot a{color:var(--indigo);text-decoration:none;font-weight:650}

/* ── Responsive ──────────────────────────────────────────────────────────── */
@media (max-width:1080px){
  .ag-reasons{grid-template-columns:repeat(2,1fr)}
  .ag-grid4{grid-template-columns:repeat(2,1fr)}
  .ag-pipeline{grid-template-columns:repeat(3,1fr)}
  .ag-nav-links button{padding:8px 8px;font-size:12.8px}
}
@media (max-width:900px){
  .ag-nav-links{position:absolute;top:100%;left:0;right:0;flex-direction:column;gap:2px;
    padding:10px clamp(14px,4vw,48px) 16px;display:none;
    background:color-mix(in srgb,var(--page) 96%,transparent);
    border-bottom:1px solid var(--line);backdrop-filter:blur(16px)}
  .ag-nav-links.open{display:flex}
  .ag-nav-links button{text-align:left;padding:11px 12px;font-size:15px;width:100%}
  .ag-burger{display:flex}
  .ag-grid3{grid-template-columns:1fr 1fr}
  .ag-two,.ag-two.cost,.ag-two.book,.ag-noapp{grid-template-columns:1fr}
  .ag-pillar{grid-template-columns:1fr;gap:16px}
  .ag-pillar.flip .ag-pillar-head{order:0}
}
@media (max-width:680px){
  .ag-reasons{grid-template-columns:1fr}
  .ag-grid3,.ag-grid4,.ag-noapp-grid{grid-template-columns:1fr}
  .ag-grid3.price{grid-template-columns:1fr}
  .ag-pipeline{grid-template-columns:repeat(2,1fr)}
  .ag-cta-btn{display:none}
  .ag-hero{min-height:auto;padding-top:36px}
  .ag-eyebrow::before{width:18px}
}
@media (max-width:400px){
  .ag-pipeline{grid-template-columns:1fr}
  .ag-brand span{display:none}
}
@media (prefers-reduced-motion:reduce){
  .ag-r{transition-duration:.01ms}
  .ag-track i{animation:none}
  .ag-mouse::after{animation:none}
}
`;
