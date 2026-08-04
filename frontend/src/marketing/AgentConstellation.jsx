// src/marketing/AgentConstellation.jsx
// The marketing team as a live constellation: four agent nodes around the Top
// Manager, with work visibly travelling between them.
//
// This is not decoration. The thing that was hardest to see on the old card grid
// was the *relationship* — that the Manager delegates, that the Content Creator
// feeds the Social Media Manager, that an agent is busy right now. Each of those
// is a property of the data, so each gets a visual channel:
//
//   node size + glow   → the agent is enabled, and how much is in flight
//   ring pulse         → work is queued or running on that agent right now
//   travelling pulses  → a real parent→child edge in mkt_work, animated along it
//   dimmed node        → the agent is switched off
//
// Written against three.js directly (the dependency the project already has) with
// no react-three-fiber, so it adds nothing to the bundle beyond what is installed.
//
// Everything is disposed on unmount — geometries, materials, renderer, and the
// RAF loop — because this component remounts on every tab switch and a leaked
// WebGL context is only ~16 contexts away from the browser refusing new ones.

import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";

// Brand-ish hues per agent, kept stable so the same agent is always the same
// colour across renders and themes.
const AGENT_COLOR = {
  manager: 0x8b5cf6,
  social: 0x38bdf8,
  content: 0xf59e0b,
  ads: 0xf43f5e,
};
const FALLBACK_COLOR = 0x94a3b8;

const ACTIVE_STATUSES = new Set(["queued", "running", "scheduled", "approved"]);

/** A text sprite, so the constellation labels itself instead of needing a legend. */
function makeLabelTexture(text, subtitle, dark, align = "center") {
  const w = 512;
  const h = 160;
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  ctx.textAlign = align;
  ctx.textBaseline = "middle";

  ctx.font = "600 46px system-ui, -apple-system, Segoe UI, sans-serif";
  ctx.fillStyle = dark ? "#e9eef8" : "#1e293b";
  const x = align === "left" ? 8 : w / 2;
  ctx.fillText(text, x, subtitle ? h / 2 - 22 : h / 2);

  if (subtitle) {
    ctx.font = "400 34px system-ui, -apple-system, Segoe UI, sans-serif";
    ctx.fillStyle = dark ? "#aab6cf" : "#64748b";
    ctx.fillText(subtitle, x, h / 2 + 30);
  }

  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  return texture;
}

/** A radial-gradient sprite used as an additive halo behind each node. */
function makeGlowTexture() {
  const size = 128;
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  const gradient = ctx.createRadialGradient(
    size / 2, size / 2, 0, size / 2, size / 2, size / 2,
  );
  gradient.addColorStop(0, "rgba(255,255,255,0.9)");
  gradient.addColorStop(0.35, "rgba(255,255,255,0.25)");
  gradient.addColorStop(1, "rgba(255,255,255,0)");
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, size, size);
  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  return texture;
}

export default function AgentConstellation({
  agents, work, dark, height = 300, onSelect,
}) {
  const mountRef = useRef(null);
  // Live data is handed to the render loop through a ref so new props never tear
  // down and rebuild the scene — rebuilding on every poll would strobe.
  const dataRef = useRef({ agents: [], busy: {}, pending: {}, edges: [] });
  // Same reason: the click handler changes identity every render, and rebuilding
  // the whole WebGL scene on every parent render would be catastrophic.
  const selectRef = useRef(onSelect);
  selectRef.current = onSelect;

  // Only the *layout mode* triggers a rebuild, not every pixel of resize —
  // onResize below handles ordinary width changes without touching the scene.
  //
  // This one measurement decides the orientation, and the scene effect reads it
  // rather than measuring again. They used to measure separately: the scene fell
  // back to a 600px default when clientWidth was still 0 on first layout, so on a
  // phone it built the wide layout while this said "tall", and the nodes ended up
  // in a row off both edges of the screen.
  const [layoutKey, setLayoutKey] = useState(null);
  useEffect(() => {
    const measure = () => {
      const w = mountRef.current?.clientWidth || 0;
      if (!w) return; // not laid out yet — the observer fires again when it is
      setLayoutKey(w / height < 1.25 ? "tall" : "wide");
    };
    measure();
    const observer = new ResizeObserver(measure);
    if (mountRef.current) observer.observe(mountRef.current);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [height]);

  const model = useMemo(() => {
    const list = (agents || []).filter(Boolean);
    const byId = new Map(list.map((a) => [a.id, a]));

    // Count what is genuinely in flight per agent — that is what "busy" means —
    // and separately what is stopped waiting for a human, which is the thing a
    // reader most needs to notice.
    const busy = {};
    const pending = {};
    for (const w of work || []) {
      if (ACTIVE_STATUSES.has(w.status)) {
        busy[w.agent] = (busy[w.agent] || 0) + 1;
      } else if (w.status === "pending_approval") {
        pending[w.agent] = (pending[w.agent] || 0) + 1;
      }
    }

    // Real edges: a child row whose parent belongs to a different agent is one
    // agent handing work to another. Deduplicated, because ten creatives from
    // one delegation is still one relationship.
    const byWorkId = new Map((work || []).map((w) => [w.id, w]));
    const edges = new Map();
    for (const w of work || []) {
      const parent = w.parent_id ? byWorkId.get(w.parent_id) : null;
      if (!parent || parent.agent === w.agent) continue;
      if (!byId.has(parent.agent) || !byId.has(w.agent)) continue;
      const key = `${parent.agent}->${w.agent}`;
      const existing = edges.get(key) || { from: parent.agent, to: w.agent, count: 0, live: false };
      existing.count += 1;
      if (ACTIVE_STATUSES.has(w.status)) existing.live = true;
      edges.set(key, existing);
    }

    return { agents: list, busy, pending, edges: [...edges.values()] };
  }, [agents, work]);

  dataRef.current = model;

  useEffect(() => {
    const mount = mountRef.current;
    // Wait for the first real measurement — building the scene against a guessed
    // width is what put the phone layout in a row.
    if (!mount || !layoutKey) return undefined;

    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    } catch {
      return undefined; // no WebGL — the caller renders the plain cards instead
    }

    const width = mount.clientWidth || 600;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(width, height);
    mount.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(46, width / height, 0.1, 100);
    camera.position.set(0, 0, 7.4);
    camera.lookAt(0, 0, 0);

    scene.add(new THREE.AmbientLight(0xffffff, dark ? 0.75 : 1.05));
    const key = new THREE.PointLight(0xffffff, dark ? 55 : 40, 100);
    key.position.set(4, 6, 8);
    scene.add(key);

    const disposables = [];
    const track = (obj) => {
      disposables.push(obj);
      return obj;
    };

    // ── Layout: a left-to-right spine ────────────────────────────────────────
    // A ring around the Manager was the obvious first shape and the wrong one:
    // with three satellites one always lands directly above the centre, so the
    // team stacked vertically in the middle of a 4:1 panel and left both ends
    // empty. A spine uses the whole strip and carries more meaning — the order is
    // the workflow, so delegation reads left to right, the way it actually flows.
    //
    // Sized from what the camera can see, not hard-coded, because the panel's
    // aspect ratio changes with the window.
    const visibleHeight =
      2 * Math.tan((camera.fov * Math.PI) / 360) * camera.position.z;
    const visibleWidth = visibleHeight * camera.aspect;

    const ORDER = ["manager", "content", "social", "ads"];
    const list = [...dataRef.current.agents].sort(
      (a, b) => ORDER.indexOf(a.id) - ORDER.indexOf(b.id),
    );

    // On a phone the panel is taller than it is wide, so the spine runs down it
    // instead of across. Four nodes side by side on a 375px screen are too small
    // to read and far too small to tap.
    const vertical = layoutKey === "tall";
    const positions = new Map();
    const lastIndex = Math.max(list.length - 1, 1);

    if (vertical) {
      // A straight column, not a staggered one. There is no room to stagger on a
      // phone: any horizontal offset pushes a node under its neighbour's label.
      const span = visibleHeight * 0.78;
      list.forEach((a, i) => {
        const ratio = list.length === 1 ? 0.5 : i / lastIndex;
        positions.set(
          a.id,
          new THREE.Vector3(-visibleWidth * 0.30, span / 2 - span * ratio, 0),
        );
      });
    } else {
      const span = Math.min(visibleWidth * 0.74, 15);
      const RY = visibleHeight * 0.22;
      list.forEach((a, i) => {
        const ratio = list.length === 1 ? 0.5 : i / lastIndex;
        positions.set(
          a.id,
          new THREE.Vector3(
            -span / 2 + span * ratio,
            // Gentle stagger so the row is a constellation, not a shelf.
            Math.sin(i * 1.9) * RY,
            Math.cos(i * 1.3) * 0.5,
          ),
        );
      });
    }

    // ── Depth: a faint particle field so the nodes sit in space, not on a wall ─
    const starCount = 220;
    const starPositions = new Float32Array(starCount * 3);
    for (let i = 0; i < starCount; i += 1) {
      starPositions[i * 3] = (Math.random() - 0.5) * 16;
      starPositions[i * 3 + 1] = (Math.random() - 0.5) * 8;
      starPositions[i * 3 + 2] = -2 - Math.random() * 8;
    }
    const starGeometry = track(new THREE.BufferGeometry());
    starGeometry.setAttribute(
      "position", new THREE.BufferAttribute(starPositions, 3),
    );
    const starMaterial = track(
      new THREE.PointsMaterial({
        color: dark ? 0x9fb3d9 : 0x64748b,
        size: 0.035,
        transparent: true,
        opacity: dark ? 0.55 : 0.35,
      }),
    );
    const stars = new THREE.Points(starGeometry, starMaterial);
    scene.add(stars);

    // ── Edges ────────────────────────────────────────────────────────────────
    const edgeLines = [];
    dataRef.current.edges.forEach((edge) => {
      const from = positions.get(edge.from);
      const to = positions.get(edge.to);
      if (!from || !to) return;
      const geometry = track(new THREE.BufferGeometry().setFromPoints([from, to]));
      const material = track(
        new THREE.LineBasicMaterial({
          color: edge.live ? AGENT_COLOR[edge.from] || FALLBACK_COLOR : FALLBACK_COLOR,
          transparent: true,
          opacity: edge.live ? 0.5 : dark ? 0.22 : 0.3,
        }),
      );
      const line = new THREE.Line(geometry, material);
      scene.add(line);
      edgeLines.push({ ...edge, from3: from, to3: to });
    });

    // ── Travelling pulses: one per live edge ─────────────────────────────────
    const pulseGeometry = track(new THREE.SphereGeometry(0.075, 12, 12));
    const pulses = edgeLines
      .filter((e) => e.live)
      .map((edge, i) => {
        const material = track(
          new THREE.MeshBasicMaterial({
            color: AGENT_COLOR[edge.from] || FALLBACK_COLOR,
          }),
        );
        const mesh = new THREE.Mesh(pulseGeometry, material);
        scene.add(mesh);
        return { mesh, edge, offset: i * 0.27 };
      });

    // ── Nodes ────────────────────────────────────────────────────────────────
    // A soft additive halo behind each node. Cheaper and more robust than a
    // post-processing bloom pass, which would mean pulling in the whole
    // examples/jsm chain for one effect.
    const glowTexture = track(makeGlowTexture());
    const nodeGeometry = track(new THREE.IcosahedronGeometry(0.52, 1));
    const orbiterGeometry = track(new THREE.SphereGeometry(0.062, 10, 10));
    const ringGeometry = track(new THREE.TorusGeometry(0.86, 0.018, 8, 64));
    // On a phone the column is tall and narrow, so everything shrinks together —
    // node, ring, halo and label — rather than the node filling the width and
    // pushing its own label out of the panel.
    const sizeFactor = vertical ? 0.62 : 1;

    const nodes = list.map((agent) => {
      const home = positions.get(agent.id) || new THREE.Vector3();
      const colour = AGENT_COLOR[agent.id] || FALLBACK_COLOR;
      const enabled = agent.enabled !== false;
      const inFlight = dataRef.current.busy[agent.id] || 0;

      const material = track(
        new THREE.MeshStandardMaterial({
          color: colour,
          emissive: colour,
          emissiveIntensity: enabled ? 0.55 : 0.12,
          roughness: 0.35,
          metalness: 0.25,
          transparent: true,
          opacity: enabled ? 1 : 0.35,
          flatShading: true,
        }),
      );
      const mesh = new THREE.Mesh(nodeGeometry, material);
      const scale = (agent.id === "manager" ? 1.22 : 1) * sizeFactor;
      mesh.scale.setScalar(scale);
      mesh.position.copy(home);
      scene.add(mesh);

      const ringMaterial = track(
        new THREE.MeshBasicMaterial({
          color: colour,
          transparent: true,
          opacity: inFlight > 0 ? 0.55 : dark ? 0.16 : 0.22,
        }),
      );
      const ring = new THREE.Mesh(ringGeometry, ringMaterial);
      ring.position.copy(home);
      ring.scale.setScalar(scale);
      scene.add(ring);

      const glowMaterial = track(
        new THREE.SpriteMaterial({
          map: glowTexture,
          color: colour,
          transparent: true,
          blending: THREE.AdditiveBlending,
          depthWrite: false,
          opacity: enabled ? (inFlight > 0 ? 0.55 : 0.32) : 0.08,
        }),
      );
      const glow = new THREE.Sprite(glowMaterial);
      glow.position.copy(home);
      glow.scale.setScalar(scale * 3.4);
      scene.add(glow);

      // The name sits under the node. With the cards gone this is the only thing
      // telling the reader which agent they are about to click.
      const pending = dataRef.current.pending[agent.id] || 0;
      const subtitle = !enabled
        ? "switched off"
        : pending > 0
        ? `${pending} awaiting you`
        : inFlight > 0
        ? `${inFlight} in progress`
        : "idle";
      const labelTexture = track(
        makeLabelTexture(agent.name, subtitle, dark, vertical ? "left" : "center"),
      );
      const labelMaterial = track(
        new THREE.SpriteMaterial({
          map: labelTexture,
          transparent: true,
          depthWrite: false,
          opacity: enabled ? 1 : 0.55,
        }),
      );
      const label = new THREE.Sprite(labelMaterial);
      // In a column the free space is horizontal, so the label sits beside the
      // node. Stacked underneath it landed on the next node down — four labels
      // and four nodes do not both fit in one narrow strip.
      const labelWidth = vertical ? 2.7 : 3.1;
      label.scale.set(labelWidth, labelWidth * 0.3125, 1);
      if (vertical) {
        label.center.set(0, 0.5);
        label.position.set(home.x + 0.78 * scale, home.y, home.z);
      } else {
        label.center.set(0.5, 1);
        label.position.set(home.x, home.y - 1.24 * scale, home.z);
      }
      scene.add(label);

      // A busy agent gets orbiting motes — motion that reads as "working" from
      // across the room, where a slow opacity pulse alone did not. An idle one
      // gets none, so idle and busy are different in KIND, not just in degree.
      const orbiters = [];
      if (enabled && inFlight > 0) {
        const count = Math.min(inFlight, 3);
        for (let k = 0; k < count; k += 1) {
          const orbMaterial = track(
            new THREE.MeshBasicMaterial({ color: colour, transparent: true, opacity: 0.9 }),
          );
          const orb = new THREE.Mesh(orbiterGeometry, orbMaterial);
          orb.scale.setScalar(scale);
          scene.add(orb);
          orbiters.push({ mesh: orb, phase: (Math.PI * 2 * k) / count });
        }
      }

      return {
        agent, mesh, ring, ringMaterial, glow, glowMaterial, label, vertical,
        home, inFlight, scale, enabled, orbiters, colour,
      };
    });

    // ── Loop ─────────────────────────────────────────────────────────────────
    let raf = 0;
    const clock = new THREE.Clock();
    let visible = true;
    const onVisibility = () => {
      visible = document.visibilityState === "visible";
    };
    document.addEventListener("visibilitychange", onVisibility);

    const tick = () => {
      raf = requestAnimationFrame(tick);
      if (!visible) return; // a hidden tab should not burn a GPU
      const time = clock.getElapsedTime();

      nodes.forEach((node, i) => {
        // Idle drift, so the scene is alive without being busy.
        node.mesh.position.y = node.home.y + Math.sin(time * 0.9 + i) * 0.055;
        node.ring.position.y = node.mesh.position.y;
        node.glow.position.y = node.mesh.position.y;
        node.label.position.y = node.vertical
          ? node.mesh.position.y
          : node.mesh.position.y - 1.24 * node.scale;
        if (node.inFlight > 0) {
          // Breathe the halo in time with the ring, so "working" is legible from
          // across the room rather than only on close inspection.
          node.glowMaterial.opacity =
            0.4 + Math.abs(Math.sin(time * 2.6 + i)) * 0.35;
        }
        node.mesh.rotation.y = time * (node.enabled ? 0.36 : 0.08) + i;
        node.mesh.rotation.x = Math.sin(time * 0.4 + i) * 0.16;

        if (node.inFlight > 0) {
          // Working: a quick ring pulse, a faster spin, and motes in orbit.
          const pulse = 1 + Math.sin(time * 2.6 + i) * 0.06;
          node.ring.scale.setScalar(node.scale * pulse);
          node.ringMaterial.opacity = 0.35 + Math.abs(Math.sin(time * 2.6 + i)) * 0.4;
          node.ring.rotation.z = time * 0.85 + i;
          node.orbiters.forEach((orb, k) => {
            const a = time * 1.5 + orb.phase;
            const r = 0.95 * node.scale;
            orb.mesh.position.set(
              node.mesh.position.x + Math.cos(a) * r,
              node.mesh.position.y + Math.sin(a) * r * 0.55,
              node.home.z + Math.sin(a) * 0.45,
            );
            // Fade as it passes behind, so the orbit reads as three-dimensional.
            orb.mesh.material.opacity = 0.45 + (Math.sin(a) + 1) * 0.3;
            void k;
          });
        } else if (node.enabled) {
          // Idle but alive: a slow breath, roughly one cycle every five seconds.
          const breath = 1 + Math.sin(time * 0.62 + i) * 0.035;
          node.ring.scale.setScalar(node.scale * breath);
          node.ringMaterial.opacity =
            (dark ? 0.14 : 0.2) + Math.abs(Math.sin(time * 0.62 + i)) * 0.14;
          node.glowMaterial.opacity = 0.24 + Math.abs(Math.sin(time * 0.62 + i)) * 0.12;
          node.ring.rotation.z = time * 0.12 + i;
        } else {
          node.ring.rotation.z = time * 0.05 + i;
        }
      });

      pulses.forEach((p) => {
        // Travel from → to on a loop, so delegation reads as direction.
        const progress = (time * 0.35 + p.offset) % 1;
        p.mesh.position.lerpVectors(p.edge.from3, p.edge.to3, progress);
        const fade = Math.sin(progress * Math.PI);
        p.mesh.scale.setScalar(0.6 + fade * 0.9);
        p.mesh.material.opacity = fade;
      });

      stars.rotation.z = time * 0.012;
      renderer.render(scene, camera);
    };
    tick();

    const onResize = () => {
      const w = mount.clientWidth || width;
      camera.aspect = w / height;
      camera.updateProjectionMatrix();
      renderer.setSize(w, height);
    };
    window.addEventListener("resize", onResize);

    // ── Picking ──────────────────────────────────────────────────────────────
    // Raycast against a generous invisible hit sphere per node rather than the
    // node mesh: the visible icosahedron is small, and on a phone a fingertip
    // that has to land on it exactly is a control nobody can use.
    const hitGeometry = track(new THREE.SphereGeometry(1.05, 12, 12));
    const hitMaterial = track(
      new THREE.MeshBasicMaterial({ visible: false, depthWrite: false }),
    );
    const targets = nodes.map((node) => {
      const hit = new THREE.Mesh(hitGeometry, hitMaterial);
      hit.position.copy(node.home);
      hit.scale.setScalar(node.scale);
      hit.userData.agentId = node.agent.id;
      scene.add(hit);
      return hit;
    });

    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();

    const pick = (event) => {
      const rect = renderer.domElement.getBoundingClientRect();
      const point = event.changedTouches?.[0] || event;
      pointer.x = ((point.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((point.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, camera);
      return raycaster.intersectObjects(targets, false)[0]?.object.userData.agentId;
    };

    const onPointerDown = (event) => {
      const id = pick(event);
      if (id) selectRef.current?.(id);
    };
    const onPointerMove = (event) => {
      renderer.domElement.style.cursor = pick(event) ? "pointer" : "default";
    };
    renderer.domElement.addEventListener("pointerdown", onPointerDown);
    renderer.domElement.addEventListener("pointermove", onPointerMove);
    // Let a vertical swipe scroll the page instead of being eaten by the canvas.
    renderer.domElement.style.touchAction = "pan-y";

    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("resize", onResize);
      document.removeEventListener("visibilitychange", onVisibility);
      renderer.domElement.removeEventListener("pointerdown", onPointerDown);
      renderer.domElement.removeEventListener("pointermove", onPointerMove);
      disposables.forEach((d) => d.dispose?.());
      renderer.dispose();
      if (renderer.domElement.parentNode === mount) {
        mount.removeChild(renderer.domElement);
      }
    };
    // Rebuilds only when the shape of the team or its edges changes, not on every
    // poll — see dataRef above.
  }, [
    dark,
    height,
    // Crossing the portrait/landscape threshold changes the whole layout, so the
    // scene has to be rebuilt rather than just resized.
    layoutKey,
    model.agents.length,
    model.edges.map((e) => `${e.from}->${e.to}:${e.live}`).join("|"),
    model.agents
      .map((a) => `${a.id}:${a.enabled}:${model.busy[a.id] || 0}:${model.pending[a.id] || 0}`)
      .join("|"),
  ]);

  return <div ref={mountRef} style={{ width: "100%", height }} aria-hidden="true" />;
}
