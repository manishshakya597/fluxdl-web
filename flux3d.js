/* ==========================================================================
   FLUX // 3D Spatial Torus Reactor, Starfield & Interactive Glass Tilt Engine
   ========================================================================== */

(() => {
  const canvas = document.getElementById("flux3d-canvas");
  if (!canvas) return;

  const ctx = canvas.getContext("2d", { alpha: true });
  if (!ctx) return;

  const state = {
    enabled: true,
    accent: "#38e8ff",
    accent2: "#a78bfa",
    multicolor: false,
    tiltStrength: 1.0,
    activeCount: 0,
    speedBps: 0,
    rotX: 0.35,
    rotY: 0.0,
    targetCamX: 0,
    targetCamY: 0,
    camX: 0,
    camY: 0,
    pulseEnergy: 0,
    rafId: 0,
  };

  try {
    const cached = JSON.parse(localStorage.getItem("flux_theme_backup") || "null");
    if (cached && cached.liquid === false) state.enabled = false;
  } catch (_) {}

  // Precompute 3D Torus-Knot Lattice (p=2, q=3) + Orbital Rings + Z-Depth Particles
  const KNOT_STEPS = 120;
  const knotPts = [];
  for (let i = 0; i < KNOT_STEPS; i++) {
    const u = (i / KNOT_STEPS) * Math.PI * 2;
    const p = 2, q = 3;
    const r = 1.05 + 0.36 * Math.cos(q * u);
    const x = r * Math.cos(p * u);
    const y = r * Math.sin(p * u);
    const z = 0.42 * Math.sin(q * u);
    knotPts.push({ x, y, z, phase: u });
  }

  const RING_STEPS = 64;
  const ringA = [];
  const ringB = [];
  for (let i = 0; i < RING_STEPS; i++) {
    const a = (i / RING_STEPS) * Math.PI * 2;
    ringA.push({ x: Math.cos(a) * 1.95, y: Math.sin(a) * 1.95 * 0.42, z: Math.sin(a) * 1.95 * 0.9 });
    ringB.push({ x: Math.sin(a) * 2.35 * 0.85, y: Math.cos(a) * 2.35, z: Math.sin(a) * 2.35 * 0.52 });
  }

  const particles = Array.from({ length: 84 }, (_, idx) => ({
    x: (Math.random() - 0.5) * 8.5,
    y: (Math.random() - 0.5) * 6.5,
    z: Math.random() * 8.0 + 1.0,
    size: 1.0 + (idx % 3) * 0.65,
    hueMix: idx % 2 === 0 ? 0 : 1,
  }));

  function hexToRgba(hex, alpha) {
    const clean = String(hex || "").replace("#", "").trim();
    if (!/^[0-9a-fA-F]{6}$/.test(clean)) return `rgba(56, 232, 255, ${alpha})`;
    const r = parseInt(clean.slice(0, 2), 16);
    const g = parseInt(clean.slice(2, 4), 16);
    const b = parseInt(clean.slice(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function resize() {
    if (!state.enabled) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 1.75);
    const w = window.innerWidth;
    const h = window.innerHeight;
    canvas.width = Math.max(1, Math.floor(w * dpr));
    canvas.height = Math.max(1, Math.floor(h * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function project3D(pt, rx, ry, rz, cx, cy, focal) {
    const cosX = Math.cos(rx), sinX = Math.sin(rx);
    const cosY = Math.cos(ry), sinY = Math.sin(ry);
    const cosZ = Math.cos(rz), sinZ = Math.sin(rz);

    // Rotate Y
    const x1 = pt.x * cosY - pt.z * sinY;
    const z1 = pt.x * sinY + pt.z * cosY;
    // Rotate X
    const y2 = pt.y * cosX - z1 * sinX;
    const z2 = pt.y * sinX + z1 * cosX;
    // Rotate Z
    const x3 = x1 * cosZ - y2 * sinZ;
    const y3 = x1 * sinZ + y2 * cosZ;

    const camDist = 5.4;
    const denom = Math.max(0.65, camDist + z2);
    const scale = focal / denom;
    return {
      sx: cx + (x3 - state.camX) * scale,
      sy: cy + (y3 - state.camY) * scale,
      z: z2,
      scale,
    };
  }

  function renderFrame() {
    if (!state.enabled) {
      state.rafId = 0;
      return;
    }

    const w = window.innerWidth;
    const h = window.innerHeight;
    ctx.clearRect(0, 0, w, h);

    const speedBoost = 1 + Math.min(3.5, state.speedBps / (15 * 1024 * 1024)) + (state.activeCount > 0 ? 0.65 : 0);
    state.rotY += 0.0048 * speedBoost;
    state.rotX += 0.0021 * speedBoost;
    state.camX += (state.targetCamX - state.camX) * 0.06;
    state.camY += (state.targetCamY - state.camY) * 0.06;
    state.pulseEnergy *= 0.94;

    const isMobile = w < 900;
    const centerX = isMobile ? w * 0.5 : w * 0.72;
    const centerY = isMobile ? h * 0.34 : h * 0.46;
    const focal = Math.min(w, h) * (isMobile ? 0.72 : 0.88);
    const colA = state.accent;
    const colB = state.multicolor ? state.accent2 : state.accent;

    // 1. 3D Warp Starfield / Socket Data Nodes
    const particleDz = 0.025 * speedBoost;
    for (const p of particles) {
      p.z -= particleDz;
      if (p.z < 0.8) {
        p.z = 8.8;
        p.x = (Math.random() - 0.5) * 8.5;
        p.y = (Math.random() - 0.5) * 6.5;
      }
      const sc = focal / (p.z + 1.4);
      const px = centerX + (p.x - state.camX * 2.2) * sc;
      const py = centerY + (p.y - state.camY * 2.2) * sc;
      if (px < -20 || px > w + 20 || py < -20 || py > h + 20) continue;
      const depthAlpha = Math.max(0.05, Math.min(0.62, (9.0 - p.z) / 8.5)) * (0.45 + state.pulseEnergy * 0.4);
      ctx.fillStyle = hexToRgba(p.hueMix ? colB : colA, depthAlpha.toFixed(3));
      ctx.beginPath();
      ctx.arc(px, py, Math.max(0.7, p.size * (sc / 140)), 0, Math.PI * 2);
      ctx.fill();
    }

    // 2. Dual Counter-Rotating 3D Orbital Rings
    const drawRing = (pts, rx, ry, rz, colorHex, baseAlpha) => {
      ctx.beginPath();
      for (let i = 0; i <= pts.length; i++) {
        const pt = pts[i % pts.length];
        const pr = project3D(pt, rx, ry, rz, centerX, centerY, focal);
        if (i === 0) ctx.moveTo(pr.sx, pr.sy);
        else ctx.lineTo(pr.sx, pr.sy);
      }
      ctx.strokeStyle = hexToRgba(colorHex, baseAlpha);
      ctx.lineWidth = 1.15;
      ctx.stroke();
    };
    drawRing(ringA, state.rotX * 0.7, state.rotY * 1.15, 0.3, colA, 0.17 + state.pulseEnergy * 0.16);
    drawRing(ringB, -state.rotX * 0.85, -state.rotY * 0.9, -0.5, colB, 0.15 + state.pulseEnergy * 0.16);

    // 3. 3D Torus-Knot Energy Lattice with Depth Shading
    const projected = knotPts.map((pt) => project3D(pt, state.rotX, state.rotY, state.rotY * 0.35, centerX, centerY, focal));
    for (let i = 0; i < projected.length; i++) {
      const a = projected[i];
      const b = projected[(i + 1) % projected.length];
      const depthFade = Math.max(0.08, Math.min(0.78, (2.2 - (a.z + b.z) * 0.5) / 3.4));
      const useSecond = state.multicolor && i % 2 === 0;
      ctx.beginPath();
      ctx.moveTo(a.sx, a.sy);
      ctx.lineTo(b.sx, b.sy);
      ctx.strokeStyle = hexToRgba(useSecond ? colB : colA, (depthFade * (0.48 + state.pulseEnergy * 0.35)).toFixed(3));
      ctx.lineWidth = Math.max(0.8, (a.scale / focal) * 9.5);
      ctx.stroke();

      // Highlight periodic lattice vertices + cross-chords
      if (i % 6 === 0) {
        const across = projected[(i + 40) % projected.length];
        ctx.beginPath();
        ctx.moveTo(a.sx, a.sy);
        ctx.lineTo(across.sx, across.sy);
        ctx.strokeStyle = hexToRgba(colB, (depthFade * 0.12).toFixed(3));
        ctx.lineWidth = 0.7;
        ctx.stroke();

        ctx.fillStyle = hexToRgba(i % 12 === 0 ? colA : colB, Math.min(0.95, depthFade + 0.18).toFixed(3));
        ctx.beginPath();
        ctx.arc(a.sx, a.sy, Math.max(1.4, (a.scale / focal) * 14), 0, Math.PI * 2);
        ctx.fill();
      }
    }

    state.rafId = window.requestAnimationFrame(renderFrame);
  }

  function onPointer(e) {
    if (!state.enabled) return;
    const nx = (e.clientX / Math.max(window.innerWidth, 1)) - 0.5;
    const ny = (e.clientY / Math.max(window.innerHeight, 1)) - 0.5;
    state.targetCamX = nx * 0.85;
    state.targetCamY = ny * 0.65;
  }

  function onOrientation(e) {
    if (!state.enabled) return;
    if (typeof e.gamma === "number" && typeof e.beta === "number") {
      state.targetCamX = Math.max(-0.5, Math.min(0.5, e.gamma / 55));
      state.targetCamY = Math.max(-0.4, Math.min(0.4, (e.beta - 35) / 65));
    }
  }

  window.addEventListener("pointermove", onPointer, { passive: true });
  window.addEventListener("deviceorientation", onOrientation, { passive: true });
  window.addEventListener("resize", resize);

  // Subtle 3D Spatial Tilt on [data-tilt] cards (Desktop fine pointer only)
  document.addEventListener("pointermove", (e) => {
    if (!state.enabled || window.innerWidth < 800 || e.pointerType === "touch") return;
    const card = e.target.closest?.(".stat-card, .yt-video-card, .studio-panel, .gauge-card");
    document.querySelectorAll(".tilted-3d").forEach((el) => {
      if (el !== card) {
        el.classList.remove("tilted-3d");
        el.style.removeProperty("--rx");
        el.style.removeProperty("--ry");
        el.style.removeProperty("--glare-x");
        el.style.removeProperty("--glare-y");
      }
    });
    if (!card) return;
    const rect = card.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const xPct = (e.clientX - rect.left) / rect.width;
    const yPct = (e.clientY - rect.top) / rect.height;
    const ry = ((xPct - 0.5) * 6.5 * state.tiltStrength).toFixed(2);
    const rx = (-(yPct - 0.5) * 6.5 * state.tiltStrength).toFixed(2);
    card.classList.add("tilted-3d");
    card.style.setProperty("--rx", `${rx}deg`);
    card.style.setProperty("--ry", `${ry}deg`);
    card.style.setProperty("--glare-x", `${(xPct * 100).toFixed(1)}%`);
    card.style.setProperty("--glare-y", `${(yPct * 100).toFixed(1)}%`);
  }, { passive: true });

  document.addEventListener("pointerleave", () => {
    document.querySelectorAll(".tilted-3d").forEach((el) => {
      el.classList.remove("tilted-3d");
      el.style.removeProperty("--rx");
      el.style.removeProperty("--ry");
    });
  });

  window.Flux3D = {
    setEnabled(enabled) {
      state.enabled = Boolean(enabled);
      canvas.style.display = state.enabled ? "block" : "none";
      if (!state.enabled) {
        if (state.rafId) window.cancelAnimationFrame(state.rafId);
        state.rafId = 0;
        canvas.width = 0;
        canvas.height = 0;
        document.querySelectorAll(".tilted-3d").forEach((el) => el.classList.remove("tilted-3d"));
      } else {
        resize();
        if (!state.rafId) state.rafId = window.requestAnimationFrame(renderFrame);
      }
    },
    setTheme(opts = {}) {
      if (opts.accent) state.accent = opts.accent;
      if (opts.accent2) state.accent2 = opts.accent2;
      if (typeof opts.multicolor === "boolean") state.multicolor = opts.multicolor;
      if (typeof opts.tiltStrength === "number") state.tiltStrength = opts.tiltStrength;
    },
    setActivity(activeCount, speedBps) {
      state.activeCount = Number(activeCount || 0);
      state.speedBps = Number(speedBps || 0);
    },
    pulse() {
      state.pulseEnergy = 1.0;
    },
  };

  if (state.enabled) {
    resize();
    state.rafId = window.requestAnimationFrame(renderFrame);
  } else {
    canvas.style.display = "none";
  }
})();
