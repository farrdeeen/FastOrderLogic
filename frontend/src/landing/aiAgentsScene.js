// src/landing/aiAgentsScene.js
// ─────────────────────────────────────────────────────────────────────────────
// The real-time 3D backdrop for the "Our AI Agents" pitch page.
//
// What it draws: a neural core (icosahedron wireframe) wrapped in a drifting
// particle field, with a pipeline of six stations strung out along -Z. Scrolling
// the page dollies the camera down that pipeline, so the page reads as an
// Apple-style fly-through rather than a slideshow.
//
// Why plain JS and not a React component: the render loop must never cause a
// React re-render. The page owns a <canvas>, hands it here once, and afterwards
// only pushes two numbers in (scroll progress and theme). Everything else stays
// inside this module.
//
// Mobile is the constraint that shaped the rest: particle count and pixel ratio
// are both derived from the viewport, the loop pauses when the canvas scrolls
// out of view or the tab is hidden, and `prefers-reduced-motion` drops the
// ambient drift while keeping the scroll-driven camera (which is the content,
// not decoration).
// ─────────────────────────────────────────────────────────────────────────────

import * as THREE from "three";

const STATION_COUNT = 6;
const STATION_GAP = 26; // world units between pipeline stations

// Palette per theme. Kept here rather than read from CSS because three.js needs
// numeric colours, and re-parsing computed styles every frame would be wasteful.
const PALETTE = {
  dark: {
    core: 0xa78bfa,
    coreGlow: 0x7c3aed,
    particle: 0x818cf8,
    particleAlt: 0x22d3ee,
    link: 0x6366f1,
    station: 0x22d3ee,
    fog: 0x05070f,
    particleOpacity: 0.85,
    linkOpacity: 0.4,
    coreOpacity: 0.55,
    innerOpacity: 0.32,
    ringOpacity: 0.42,
    // Additive blending only reads as "glow" against a dark page. On a light
    // page it lightens toward white, which is why light mode blends normally.
    additive: true,
  },
  light: {
    // Deeper, more saturated hues than the UI tokens: a 1px wireframe on a near
    // white page needs far more contrast than the same line on near black.
    core: 0x4338ca,
    coreGlow: 0x6d28d9,
    particle: 0x4f46e5,
    particleAlt: 0x0369a1,
    link: 0x4338ca,
    station: 0x0369a1,
    fog: 0xf7f8fc,
    particleOpacity: 0.95,
    linkOpacity: 0.55,
    coreOpacity: 0.95,
    innerOpacity: 0.6,
    ringOpacity: 0.8,
    additive: false,
  },
};

export function createScene(canvas, initialTheme = "dark") {
  const reduceMotion =
    typeof window !== "undefined" &&
    window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const isSmall = () => window.innerWidth < 760;

  const renderer = new THREE.WebGLRenderer({
    canvas,
    antialias: !isSmall(),
    alpha: true,
    powerPreference: "high-performance",
  });
  // Capping DPR at 1.6 is the single biggest win on mid-range Android; above
  // that the fragment cost doubles for a difference nobody can see.
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, isSmall() ? 1.4 : 1.6));

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(58, 1, 0.1, 400);
  camera.position.set(0, 0, 18);

  let theme = initialTheme === "light" ? "light" : "dark";
  let pal = PALETTE[theme];

  scene.fog = new THREE.Fog(pal.fog, 40, 190);

  // ── Neural core ────────────────────────────────────────────────────────────
  const coreGroup = new THREE.Group();
  scene.add(coreGroup);

  const coreGeo = new THREE.IcosahedronGeometry(4.2, 2);
  const coreMat = new THREE.MeshBasicMaterial({
    color: pal.core,
    wireframe: true,
    transparent: true,
    opacity: 0.55,
  });
  const core = new THREE.Mesh(coreGeo, coreMat);
  coreGroup.add(core);

  const innerGeo = new THREE.IcosahedronGeometry(2.5, 1);
  const innerMat = new THREE.MeshBasicMaterial({
    color: pal.coreGlow,
    wireframe: true,
    transparent: true,
    opacity: 0.32,
  });
  const inner = new THREE.Mesh(innerGeo, innerMat);
  coreGroup.add(inner);

  // Two counter-rotating rings — cheap, and they sell "this thing is running".
  const ringMat = new THREE.MeshBasicMaterial({
    color: pal.particleAlt,
    transparent: true,
    opacity: 0.42,
    side: THREE.DoubleSide,
  });
  const ringA = new THREE.Mesh(new THREE.TorusGeometry(6.4, 0.035, 8, 96), ringMat);
  ringA.rotation.x = Math.PI / 2.4;
  const ringB = new THREE.Mesh(new THREE.TorusGeometry(7.8, 0.028, 8, 96), ringMat.clone());
  ringB.rotation.x = Math.PI / 1.7;
  ringB.rotation.y = Math.PI / 5;
  coreGroup.add(ringA, ringB);

  // ── Particle field ─────────────────────────────────────────────────────────
  const particleCount = isSmall() ? 900 : 2600;
  const pGeo = new THREE.BufferGeometry();
  const positions = new Float32Array(particleCount * 3);
  const seeds = new Float32Array(particleCount);
  const spread = STATION_GAP * STATION_COUNT;
  for (let i = 0; i < particleCount; i++) {
    positions[i * 3] = (Math.random() - 0.5) * 90;
    positions[i * 3 + 1] = (Math.random() - 0.5) * 60;
    positions[i * 3 + 2] = -Math.random() * spread + 20;
    seeds[i] = Math.random();
  }
  pGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  const pMat = new THREE.PointsMaterial({
    color: pal.particle,
    size: isSmall() ? 0.16 : 0.13,
    transparent: true,
    opacity: pal.particleOpacity,
    sizeAttenuation: true,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  const particles = new THREE.Points(pGeo, pMat);
  scene.add(particles);

  // ── Pipeline stations ──────────────────────────────────────────────────────
  // One ring per stage of the journey: WhatsApp → Aria AI → order → payment →
  // courier → delivered. The camera flies through the middle of each.
  const stations = [];
  const stationMat = new THREE.MeshBasicMaterial({
    color: pal.station,
    transparent: true,
    opacity: 0.5,
    side: THREE.DoubleSide,
  });
  for (let i = 0; i < STATION_COUNT; i++) {
    const g = new THREE.Group();
    const ring = new THREE.Mesh(new THREE.TorusGeometry(7, 0.05, 8, 72), stationMat.clone());
    g.add(ring);
    const halo = new THREE.Mesh(new THREE.TorusGeometry(9.2, 0.02, 6, 64), stationMat.clone());
    halo.material.opacity = 0.22;
    g.add(halo);
    g.position.z = -(i + 1) * STATION_GAP;
    g.rotation.z = Math.random() * Math.PI;
    scene.add(g);
    stations.push(g);
  }

  // ── Link lines between stations ────────────────────────────────────────────
  const linkPts = [];
  for (let i = 0; i < STATION_COUNT; i++) {
    linkPts.push(new THREE.Vector3(0, 0, -i * STATION_GAP));
    linkPts.push(new THREE.Vector3(0, 0, -(i + 1) * STATION_GAP));
  }
  const linkGeo = new THREE.BufferGeometry().setFromPoints(linkPts);
  const linkMat = new THREE.LineBasicMaterial({
    color: pal.link,
    transparent: true,
    opacity: pal.linkOpacity,
  });
  const links = new THREE.LineSegments(linkGeo, linkMat);
  scene.add(links);

  // ── State pushed in from React ─────────────────────────────────────────────
  let progress = 0; // 0..1 scroll through the page
  let targetProgress = 0;
  let running = true;
  let visible = true;
  let raf = 0;
  const clock = new THREE.Clock();

  function applyTheme(next) {
    theme = next === "light" ? "light" : "dark";
    pal = PALETTE[theme];
    coreMat.color.setHex(pal.core);
    innerMat.color.setHex(pal.coreGlow);
    pMat.color.setHex(pal.particle);
    pMat.opacity = pal.particleOpacity;
    pMat.blending = pal.additive ? THREE.AdditiveBlending : THREE.NormalBlending;
    pMat.needsUpdate = true;
    linkMat.color.setHex(pal.link);
    linkMat.opacity = pal.linkOpacity;
    ringA.material.color.setHex(pal.particleAlt);
    ringB.material.color.setHex(pal.particleAlt);
    stations.forEach((g) => {
      g.children.forEach((m, idx) => {
        m.material.color.setHex(pal.station);
        m.material.opacity = (idx === 0 ? 0.5 : 0.22) * (pal.additive ? 1 : 1.6);
      });
    });
    scene.fog.color.setHex(pal.fog);
  }
  applyTheme(theme);

  // How far back the camera starts. On a portrait phone a 58° FOV puts the core
  // right in the reader's face — it swallows the headline, which is the actual
  // hero. Pull back until the core is a backdrop again.
  let zBase = 18;

  function resize() {
    const w = canvas.clientWidth || window.innerWidth;
    const h = canvas.clientHeight || window.innerHeight;
    if (!w || !h) return;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, isSmall() ? 1.4 : 1.6));
    renderer.setSize(w, h, false);
    const aspect = w / h;
    camera.aspect = aspect;
    // Portrait (< 0.85) needs the most distance; square-ish tablets a little.
    zBase = aspect < 0.85 ? 40 : aspect < 1.25 ? 28 : 18;
    camera.updateProjectionMatrix();
  }
  resize();

  function frame() {
    raf = requestAnimationFrame(frame);
    if (!running || !visible) return;

    const t = clock.getElapsedTime();
    // Ease toward the scroll target so a flick of the wheel glides instead of
    // snapping — this is what makes it feel like a camera and not a scrollbar.
    progress += (targetProgress - progress) * 0.075;

    const travel = STATION_GAP * (STATION_COUNT - 0.4);
    camera.position.z = zBase - progress * travel;
    if (!reduceMotion) {
      camera.position.x = Math.sin(t * 0.18) * 1.1 + Math.sin(progress * Math.PI * 2) * 1.6;
      camera.position.y = Math.cos(t * 0.14) * 0.8;
    }
    camera.lookAt(0, 0, camera.position.z - 20);

    if (!reduceMotion) {
      core.rotation.y = t * 0.14;
      core.rotation.x = t * 0.07;
      inner.rotation.y = -t * 0.22;
      inner.rotation.z = t * 0.1;
      ringA.rotation.z = t * 0.3;
      ringB.rotation.z = -t * 0.22;
      particles.rotation.y = t * 0.012;
      stations.forEach((g, i) => {
        g.rotation.z += 0.0015 * (i % 2 ? 1 : -1);
      });
    }

    // The core fades out as the camera leaves it behind, so it never clips
    // through the reader's face on the way past.
    const coreFade = Math.max(0, 1 - progress * 3.2);
    coreMat.opacity = pal.coreOpacity * coreFade;
    innerMat.opacity = pal.innerOpacity * coreFade;
    ringA.material.opacity = pal.ringOpacity * coreFade;
    ringB.material.opacity = pal.ringOpacity * coreFade;

    renderer.render(scene, camera);
  }
  frame();

  // Pause when the canvas is off-screen or the tab is hidden. A 3D loop running
  // behind a backgrounded tab is pure battery burn on a phone.
  const io = new IntersectionObserver(
    (entries) => entries.forEach((e) => { visible = e.isIntersecting; }),
    { threshold: 0 },
  );
  io.observe(canvas);
  const onVis = () => { running = document.visibilityState !== "hidden"; };
  document.addEventListener("visibilitychange", onVis);
  window.addEventListener("resize", resize);

  return {
    setProgress(p) { targetProgress = Math.max(0, Math.min(1, p)); },
    setTheme(next) { applyTheme(next); },
    resize,
    dispose() {
      cancelAnimationFrame(raf);
      io.disconnect();
      document.removeEventListener("visibilitychange", onVis);
      window.removeEventListener("resize", resize);
      scene.traverse((obj) => {
        if (obj.geometry) obj.geometry.dispose();
        if (obj.material) {
          if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose());
          else obj.material.dispose();
        }
      });
      renderer.dispose();
    },
  };
}
