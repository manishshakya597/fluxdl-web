/* ==========================================================================
   FLUX // Interactive GPU Liquid Mercury Simulation (Start / True-Teardown Lifecycle)
   ========================================================================== */

(() => {
  let canvas = document.getElementById("liquid-canvas");
  if (!canvas) return;

  let bootLiquidEnabled = true;
  if (window.__FLUX_BOOT_CONFIG?.theme?.liquid === false) {
    bootLiquidEnabled = false;
  } else {
    try {
      const cached = JSON.parse(localStorage.getItem("flux_theme_backup") || "null");
      if (cached && cached.liquid === false) {
        bootLiquidEnabled = false;
      }
    } catch (_) {}
  }

  const state = {
    enabled: false,
    reactivity: 1.0,
    viscosity: 0.975,
    accent: [56 / 255, 232 / 255, 255 / 255],
    targetAccent: [56 / 255, 232 / 255, 255 / 255],
    accent2: [167 / 255, 139 / 255, 250 / 255],
    targetAccent2: [167 / 255, 139 / 255, 250 / 255],
    multicolor: 0.0,
    targetMulticolor: 0.0,
    mouseX: 0.5,
    mouseY: 0.5,
    prevMouseX: 0.5,
    prevMouseY: 0.5,
    velX: 0,
    velY: 0,
    pointerActive: false,
    pulseQueue: []
  };

  let cleanupRuntime = null;
  let contextLostOnce = false;

  const updatePointer = (e) => {
    const nx = Math.min(Math.max(e.clientX / Math.max(window.innerWidth, 1), 0), 1);
    const ny = 1.0 - Math.min(Math.max(e.clientY / Math.max(window.innerHeight, 1), 0), 1);
    if (!state.pointerActive) {
      state.prevMouseX = nx;
      state.prevMouseY = ny;
      state.pointerActive = true;
    }
    state.mouseX = nx;
    state.mouseY = ny;
  };

  const handlePointerDown = (e) => {
    updatePointer(e);
    window.FluxLiquid.pulse(e.clientX, e.clientY, 0.95);
  };

  function bindInputListeners(bind) {
    if (bind) {
      window.addEventListener("pointermove", updatePointer, { passive: true });
      window.addEventListener("pointerdown", handlePointerDown, { passive: true });
    } else {
      window.removeEventListener("pointermove", updatePointer);
      window.removeEventListener("pointerdown", handlePointerDown);
      state.pointerActive = false;
    }
  }

  function replaceCanvasNodeIfNeeded() {
    if (!contextLostOnce || !canvas?.parentNode) return canvas;
    const fresh = document.createElement("canvas");
    fresh.id = "liquid-canvas";
    fresh.setAttribute("aria-hidden", "true");
    canvas.parentNode.replaceChild(fresh, canvas);
    canvas = fresh;
    contextLostOnce = false;
    return canvas;
  }

  function stopLiquidSimulation() {
    state.enabled = false;
    state.pulseQueue.length = 0;
    bindInputListeners(false);
    if (cleanupRuntime) {
      cleanupRuntime();
      cleanupRuntime = null;
    }
    if (canvas) {
      canvas.width = 0;
      canvas.height = 0;
      canvas.style.display = "none";
    }
  }

  function startLiquidSimulation() {
    if (state.enabled) return;
    canvas = replaceCanvasNodeIfNeeded();
    if (!canvas) return;
    canvas.style.display = "block";
    state.enabled = true;
    state.pointerActive = false;
    state.velX = 0;
    state.velY = 0;
    bindInputListeners(true);
    cleanupRuntime = initEngine(canvas, state);
  }

  window.FluxLiquid = {
    setEnabled(flag) {
      const next = flag !== false;
      if (next) {
        startLiquidSimulation();
      } else {
        stopLiquidSimulation();
      }
    },
    isEnabled() {
      return state.enabled;
    },
    setConfig({ reactivity, viscosity }) {
      if (typeof reactivity === "number") state.reactivity = reactivity;
      if (typeof viscosity === "number") state.viscosity = viscosity;
    },
    setAccent(rgb255) {
      state.targetAccent = [rgb255[0] / 255, rgb255[1] / 255, rgb255[2] / 255];
    },
    setPalette({ accentRgb, accent2Rgb, multicolor }) {
      if (Array.isArray(accentRgb)) {
        state.targetAccent = [accentRgb[0] / 255, accentRgb[1] / 255, accentRgb[2] / 255];
      }
      if (Array.isArray(accent2Rgb)) {
        state.targetAccent2 = [accent2Rgb[0] / 255, accent2Rgb[1] / 255, accent2Rgb[2] / 255];
      }
      if (typeof multicolor === "boolean") {
        state.targetMulticolor = multicolor ? 1.0 : 0.0;
      }
    },
    pulse(clientX, clientY, strength = 1.0) {
      if (!state.enabled) return;
      const nx = clientX / Math.max(window.innerWidth, 1);
      const ny = 1.0 - clientY / Math.max(window.innerHeight, 1);
      state.pulseQueue.push({ x: nx, y: ny, strength, born: performance.now() });
      if (state.pulseQueue.length > 24) state.pulseQueue.shift();
    }
  };

  function initEngine(targetCanvas, st) {
    const gl = targetCanvas.getContext("webgl2", {
      alpha: false,
      antialias: false,
      depth: false,
      stencil: false,
      powerPreference: "high-performance"
    });

    if (!gl) {
      return initCanvas2DFallback(targetCanvas, st);
    }

    const floatExt = gl.getExtension("EXT_color_buffer_float");
    const halfFloatExt = gl.getExtension("EXT_color_buffer_half_float");
    const linearFloat = gl.getExtension("OES_texture_float_linear");
    const supportsFBO = Boolean(floatExt || halfFloatExt);

    const QUAD_VERT = `#version 300 es
      in vec2 a_pos;
      out vec2 v_uv;
      void main() {
        v_uv = a_pos * 0.5 + 0.5;
        gl_Position = vec4(a_pos, 0.0, 1.0);
      }
    `;

    const SIM_FRAG = `#version 300 es
      precision highp float;

      in vec2 v_uv;
      out vec4 fragColor;

      uniform sampler2D u_prev;
      uniform vec2 u_texel;
      uniform vec2 u_aspect;
      uniform vec2 u_mouse;
      uniform vec2 u_prevMouse;
      uniform vec2 u_mouseVel;
      uniform float u_reactivity;
      uniform float u_viscosity;
      uniform vec3 u_pulse;

      float distToSegment(vec2 p, vec2 a, vec2 b) {
        vec2 pa = (p - a) * u_aspect;
        vec2 ba = (b - a) * u_aspect;
        float denom = dot(ba, ba);
        float h = denom > 1e-7 ? clamp(dot(pa, ba) / denom, 0.0, 1.0) : 0.0;
        return length(pa - ba * h);
      }

      void main() {
        vec4 center = texture(u_prev, v_uv);
        float h = center.r;
        float v = center.g;
        vec2 flow = center.ba;

        vec2 advUv = clamp(v_uv - flow * u_texel * 2.4, vec2(0.002), vec2(0.998));
        vec4 adv = texture(u_prev, advUv);
        h = mix(h, adv.r, 0.45);
        flow = mix(flow, adv.ba, 0.55);

        float n = texture(u_prev, v_uv + vec2(0.0, u_texel.y)).r;
        float s = texture(u_prev, v_uv - vec2(0.0, u_texel.y)).r;
        float e = texture(u_prev, v_uv + vec2(u_texel.x, 0.0)).r;
        float w = texture(u_prev, v_uv - vec2(u_texel.x, 0.0)).r;

        float ne = texture(u_prev, v_uv + vec2(u_texel.x, u_texel.y)).r;
        float nw = texture(u_prev, v_uv + vec2(-u_texel.x, u_texel.y)).r;
        float se = texture(u_prev, v_uv + vec2(u_texel.x, -u_texel.y)).r;
        float sw = texture(u_prev, v_uv + vec2(-u_texel.x, -u_texel.y)).r;

        float avg = (n + s + e + w) * 0.2 + (ne + nw + se + sw) * 0.05;
        float accel = (avg - h) * 1.48;

        v = (v + accel) * u_viscosity;
        h = clamp((h + v) * 0.995, -1.6, 1.6);
        flow *= 0.972;

        float speed = length(u_mouseVel * u_aspect);
        float segDist = distToSegment(v_uv, u_prevMouse, u_mouse);
        float brush = exp(-segDist * segDist * 260.0);

        if (speed > 0.00025) {
          float push = clamp(speed * 26.0, 0.0, 1.15) * u_reactivity;
          h -= brush * push * 0.24;
          v += brush * push * 0.06;
          flow += normalize(u_mouseVel + vec2(1e-6)) * brush * clamp(speed * 42.0, 0.0, 1.4) * u_reactivity;
        }

        float hoverDist = length((v_uv - u_mouse) * u_aspect);
        h += exp(-hoverDist * hoverDist * 190.0) * 0.004 * u_reactivity;

        if (u_pulse.z > 0.001) {
          float pd = length((v_uv - u_pulse.xy) * u_aspect);
          float ring = exp(-pow(pd - 0.025, 2.0) * 780.0) - 0.55 * exp(-pd * pd * 420.0);
          v += ring * 0.34 * u_pulse.z * u_reactivity;
        }

        vec2 edge = smoothstep(vec2(0.0), vec2(0.05), v_uv) * smoothstep(vec2(1.0), vec2(0.95), v_uv);
        float mask = edge.x * edge.y;
        h *= mix(0.92, 1.0, mask);
        v *= mix(0.9, 1.0, mask);

        fragColor = vec4(h, v, clamp(flow, -1.5, 1.5));
      }
    `;

    const RENDER_FRAG = `#version 300 es
      precision highp float;

      in vec2 v_uv;
      out vec4 fragColor;

      uniform sampler2D u_sim;
      uniform vec2 u_texel;
      uniform vec2 u_resolution;
      uniform vec2 u_mouse;
      uniform float u_time;
      uniform float u_reactivity;
      uniform vec3 u_accent;
      uniform vec3 u_accent2;
      uniform float u_multicolor;

      float hash(vec2 p) {
        p = fract(p * vec2(123.34, 456.21));
        p += dot(p, p + 45.32);
        return fract(p.x * p.y);
      }

      float noise(vec2 p) {
        vec2 i = floor(p);
        vec2 f = fract(p);
        f = f * f * (3.0 - 2.0 * f);
        float a = hash(i);
        float b = hash(i + vec2(1.0, 0.0));
        float c = hash(i + vec2(0.0, 1.0));
        float d = hash(i + vec2(1.0, 1.0));
        return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
      }

      float fbm(vec2 p) {
        float val = 0.0;
        float amp = 0.52;
        mat2 rot = mat2(0.80, 0.60, -0.60, 0.80);
        for (int i = 0; i < 4; i++) {
          val += amp * noise(p);
          p = rot * p * 2.04 + vec2(1.7, 9.2);
          amp *= 0.5;
        }
        return val;
      }

      float liquidField(vec2 uv, vec2 flow, float simH) {
        vec2 p = uv * vec2(u_resolution.x / max(u_resolution.y, 1.0), 1.0);
        vec2 warp = flow * 0.34;
        float t = u_time * 0.14;
        float n1 = fbm(p * 2.1 + warp + vec2(t, -t * 0.6));
        float n2 = fbm(p * 3.4 - warp * 1.4 + vec2(n1 * 1.15, t * 0.45));
        return n2 * 0.28 + simH * 0.85;
      }

      void main() {
        vec4 sim = texture(u_sim, v_uv);
        float hC = sim.r;
        vec2 flow = sim.ba;

        float hL = texture(u_sim, v_uv - vec2(u_texel.x, 0.0)).r;
        float hR = texture(u_sim, v_uv + vec2(u_texel.x, 0.0)).r;
        float hD = texture(u_sim, v_uv - vec2(0.0, u_texel.y)).r;
        float hU = texture(u_sim, v_uv + vec2(0.0, u_texel.y)).r;

        float eps = 0.006;
        float fC = liquidField(v_uv, flow, hC);
        float fX = liquidField(v_uv + vec2(eps, 0.0), flow, hR);
        float fY = liquidField(v_uv + vec2(0.0, eps), flow, hU);

        vec2 simGrad = vec2(hR - hL, hU - hD) * 2.6;
        vec2 oilGrad = vec2(fX - fC, fY - fC) * 9.5;
        vec3 normal = normalize(vec3(-(simGrad.x + oilGrad.x), -(simGrad.y + oilGrad.y), 0.36));

        vec3 viewDir = normalize(vec3(0.0, 0.0, 1.0));
        vec3 keyDir = normalize(vec3(-0.42, 0.58, 0.72));
        vec3 rimDir = normalize(vec3(0.65, -0.45, 0.55));

        float diff = max(dot(normal, keyDir), 0.0);
        vec3 halfKey = normalize(keyDir + viewDir);
        vec3 halfRim = normalize(rimDir + viewDir);

        float specKey = pow(max(dot(normal, halfKey), 0.0), 42.0);
        float specRim = pow(max(dot(normal, halfRim), 0.0), 26.0);
        float fresnel = pow(1.0 - max(dot(normal, viewDir), 0.0), 3.1);

        vec3 baseObsidian = vec3(0.018, 0.024, 0.036);
        vec3 slateMid     = vec3(0.045, 0.062, 0.088);
        vec3 silverSpec   = vec3(0.42, 0.49, 0.58);

        float waveEnergy = clamp(abs(hC) * 1.45 + length(flow) * 0.75, 0.0, 1.0);
        float dualBlend = clamp(0.5 + 0.5 * sin(v_uv.x * 3.1 + v_uv.y * 2.2 - u_time * 0.45 + fC * 4.0), 0.0, 1.0);
        vec3 dynAccent = mix(u_accent, mix(u_accent, u_accent2, dualBlend), u_multicolor);

        vec3 col = mix(baseObsidian, slateMid, diff * 0.65 + fC * 0.38);
        col += silverSpec * specKey * (0.28 + waveEnergy * 0.55);
        col += dynAccent * specRim * (0.09 + waveEnergy * 0.62 * u_reactivity);
        col += mix(dynAccent, u_accent2, u_multicolor * 0.5) * fresnel * (0.04 + waveEnergy * 0.28);

        vec2 aspect = vec2(u_resolution.x / max(u_resolution.y, 1.0), 1.0);
        float cursorDist = length((v_uv - u_mouse) * aspect);
        float cursorGlow = exp(-cursorDist * cursorDist * 11.0);
        col += dynAccent * cursorGlow * (0.055 + length(flow) * 0.09) * u_reactivity;

        col = col / (col + vec3(0.85));
        col = pow(clamp(col, 0.0, 1.0), vec3(0.95));

        fragColor = vec4(col, 1.0);
      }
    `;

    const FALLBACK_FRAG = `#version 300 es
      precision highp float;
      in vec2 v_uv;
      out vec4 fragColor;

      uniform vec2 u_resolution;
      uniform vec2 u_mouse;
      uniform float u_time;
      uniform float u_reactivity;
      uniform vec3 u_accent;
      uniform vec3 u_accent2;
      uniform float u_multicolor;
      uniform vec4 u_impulses[16];

      float hash(vec2 p) {
        p = fract(p * vec2(127.1, 311.7));
        p += dot(p, p + 34.23);
        return fract(p.x * p.y);
      }

      float noise(vec2 p) {
        vec2 i = floor(p);
        vec2 f = fract(p);
        f = f * f * (3.0 - 2.0 * f);
        return mix(
          mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x),
          mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x),
          f.y
        );
      }

      float fbm(vec2 p) {
        float v = 0.0;
        float a = 0.5;
        for (int i = 0; i < 4; i++) {
          v += a * noise(p);
          p = p * 2.02 + vec2(4.1, 1.7);
          a *= 0.5;
        }
        return v;
      }

      float surfaceHeight(vec2 uv) {
        vec2 aspect = vec2(u_resolution.x / max(u_resolution.y, 1.0), 1.0);
        vec2 p = uv * aspect;
        vec2 m = u_mouse * aspect;

        float wave = 0.0;
        for (int i = 0; i < 16; i++) {
          vec4 imp = u_impulses[i];
          if (imp.w > 0.001 && imp.z < 3.2) {
            vec2 d = p - imp.xy * aspect;
            float dist = length(d);
            float radius = imp.z * 0.42;
            float env = exp(-pow(dist - radius, 2.0) * 65.0) * exp(-imp.z * 1.15);
            wave += sin((dist - radius) * 32.0) * env * imp.w * 0.14 * u_reactivity;
          }
        }

        float mDist = length(p - m);
        vec2 warp = normalize(p - m + vec2(1e-5)) * exp(-mDist * 4.5) * 0.18 * u_reactivity;
        float t = u_time * 0.16;
        float oil = fbm(p * 2.4 + warp + vec2(t, -t * 0.7));
        return oil * 0.35 + wave;
      }

      void main() {
        float eps = 0.004;
        float hC = surfaceHeight(v_uv);
        float hX = surfaceHeight(v_uv + vec2(eps, 0.0));
        float hY = surfaceHeight(v_uv + vec2(0.0, eps));
        vec3 normal = normalize(vec3((hC - hX) * 14.0, (hC - hY) * 14.0, 0.42));

        vec3 keyDir = normalize(vec3(-0.4, 0.6, 0.7));
        vec3 rimDir = normalize(vec3(0.6, -0.4, 0.55));
        float diff = max(dot(normal, keyDir), 0.0);
        float spec = pow(max(dot(normal, normalize(keyDir + vec3(0,0,1))), 0.0), 34.0);
        float rim = pow(max(dot(normal, normalize(rimDir + vec3(0,0,1))), 0.0), 22.0);

        vec3 col = mix(vec3(0.018, 0.024, 0.036), vec3(0.045, 0.062, 0.088), diff * 0.7 + hC * 0.5);
        vec3 dynAccent = mix(u_accent, mix(u_accent, u_accent2, 0.5 + 0.5 * sin(v_uv.x * 3.0 + u_time * 0.4 + hC * 5.0)), u_multicolor);
        col += vec3(0.45, 0.52, 0.6) * spec * 0.42;
        col += dynAccent * rim * 0.26 * u_reactivity;

        fragColor = vec4(col, 1.0);
      }
    `;

    function compileShader(type, source) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
        gl.deleteShader(shader);
        return null;
      }
      return shader;
    }

    function createProgram(vsSrc, fsSrc) {
      const vs = compileShader(gl.VERTEX_SHADER, vsSrc);
      const fs = compileShader(gl.FRAGMENT_SHADER, fsSrc);
      if (!vs || !fs) return null;
      const prog = gl.createProgram();
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.linkProgram(prog);
      gl.deleteShader(vs);
      gl.deleteShader(fs);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        gl.deleteProgram(prog);
        return null;
      }
      return prog;
    }

    const quadBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);

    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

    let simProg = null;
    let renderProg = null;
    let fallbackProg = null;
    let fboA = null;
    let fboB = null;
    let simW = 320;
    let simH = 180;

    function createFBO(w, h) {
      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      const filter = linearFloat ? gl.LINEAR : gl.NEAREST;
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);

      const fbo = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
      const status = gl.checkFramebufferStatus(gl.FRAMEBUFFER);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);

      if (status !== gl.FRAMEBUFFER_COMPLETE) {
        gl.deleteTexture(tex);
        gl.deleteFramebuffer(fbo);
        return null;
      }
      return { fbo, tex, w, h };
    }

    let usePingPong = supportsFBO;
    if (usePingPong) {
      simProg = createProgram(QUAD_VERT, SIM_FRAG);
      renderProg = createProgram(QUAD_VERT, RENDER_FRAG);
      if (!simProg || !renderProg) usePingPong = false;
    }

    function resize() {
      if (!st.enabled) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 1.75);
      const w = Math.max(Math.floor(window.innerWidth * dpr), 1);
      const h = Math.max(Math.floor(window.innerHeight * dpr), 1);
      targetCanvas.width = w;
      targetCanvas.height = h;

      if (usePingPong) {
        const aspect = window.innerWidth / Math.max(window.innerHeight, 1);
        simW = 300;
        simH = Math.max(Math.round(simW / aspect), 120);
        if (fboA) { gl.deleteTexture(fboA.tex); gl.deleteFramebuffer(fboA.fbo); }
        if (fboB) { gl.deleteTexture(fboB.tex); gl.deleteFramebuffer(fboB.fbo); }
        fboA = createFBO(simW, simH);
        fboB = createFBO(simW, simH);
        if (!fboA || !fboB) {
          usePingPong = false;
        }
      }

      if (!usePingPong && !fallbackProg) {
        fallbackProg = createProgram(QUAD_VERT, FALLBACK_FRAG);
      }
    }

    window.addEventListener("resize", resize);
    resize();

    if (!usePingPong && !fallbackProg) {
      window.removeEventListener("resize", resize);
      gl.deleteBuffer(quadBuf);
      gl.deleteVertexArray(vao);
      if (simProg) gl.deleteProgram(simProg);
      if (renderProg) gl.deleteProgram(renderProg);
      return initCanvas2DFallback(targetCanvas, st);
    }

    const simLocs = usePingPong ? {
      prev: gl.getUniformLocation(simProg, "u_prev"),
      texel: gl.getUniformLocation(simProg, "u_texel"),
      aspect: gl.getUniformLocation(simProg, "u_aspect"),
      mouse: gl.getUniformLocation(simProg, "u_mouse"),
      prevMouse: gl.getUniformLocation(simProg, "u_prevMouse"),
      mouseVel: gl.getUniformLocation(simProg, "u_mouseVel"),
      reactivity: gl.getUniformLocation(simProg, "u_reactivity"),
      viscosity: gl.getUniformLocation(simProg, "u_viscosity"),
      pulse: gl.getUniformLocation(simProg, "u_pulse")
    } : null;

    const renderLocs = usePingPong ? {
      sim: gl.getUniformLocation(renderProg, "u_sim"),
      texel: gl.getUniformLocation(renderProg, "u_texel"),
      resolution: gl.getUniformLocation(renderProg, "u_resolution"),
      mouse: gl.getUniformLocation(renderProg, "u_mouse"),
      time: gl.getUniformLocation(renderProg, "u_time"),
      reactivity: gl.getUniformLocation(renderProg, "u_reactivity"),
      accent: gl.getUniformLocation(renderProg, "u_accent"),
      accent2: gl.getUniformLocation(renderProg, "u_accent2"),
      multicolor: gl.getUniformLocation(renderProg, "u_multicolor")
    } : null;

    const fbLocs = !usePingPong && fallbackProg ? {
      resolution: gl.getUniformLocation(fallbackProg, "u_resolution"),
      mouse: gl.getUniformLocation(fallbackProg, "u_mouse"),
      time: gl.getUniformLocation(fallbackProg, "u_time"),
      reactivity: gl.getUniformLocation(fallbackProg, "u_reactivity"),
      accent: gl.getUniformLocation(fallbackProg, "u_accent"),
      accent2: gl.getUniformLocation(fallbackProg, "u_accent2"),
      multicolor: gl.getUniformLocation(fallbackProg, "u_multicolor"),
      impulses: gl.getUniformLocation(fallbackProg, "u_impulses")
    } : null;

    const startTime = performance.now();
    let lastMoveTrailTime = 0;
    let rafId = 0;
    let disposed = false;

    function frame(now) {
      if (disposed || !st.enabled) return;
      const t = (now - startTime) * 0.001;

      for (let i = 0; i < 3; i++) {
        st.accent[i] += (st.targetAccent[i] - st.accent[i]) * 0.08;
        st.accent2[i] += (st.targetAccent2[i] - st.accent2[i]) * 0.08;
      }
      st.multicolor += (st.targetMulticolor - st.multicolor) * 0.08;

      const vx = st.mouseX - st.prevMouseX;
      const vy = st.mouseY - st.prevMouseY;
      st.velX = st.velX * 0.45 + vx * 0.55;
      st.velY = st.velY * 0.45 + vy * 0.55;

      const aspectX = window.innerWidth / Math.max(window.innerHeight, 1);

      if (usePingPong && fboA && fboB) {
        const pulse = st.pulseQueue.shift() || { x: 0.5, y: 0.5, strength: 0 };

        gl.bindFramebuffer(gl.FRAMEBUFFER, fboB.fbo);
        gl.viewport(0, 0, simW, simH);
        gl.useProgram(simProg);
        gl.bindVertexArray(vao);

        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, fboA.tex);
        gl.uniform1i(simLocs.prev, 0);
        gl.uniform2f(simLocs.texel, 1 / simW, 1 / simH);
        gl.uniform2f(simLocs.aspect, aspectX, 1.0);
        gl.uniform2f(simLocs.mouse, st.mouseX, st.mouseY);
        gl.uniform2f(simLocs.prevMouse, st.prevMouseX, st.prevMouseY);
        gl.uniform2f(simLocs.mouseVel, st.velX, st.velY);
        gl.uniform1f(simLocs.reactivity, st.reactivity);
        gl.uniform1f(simLocs.viscosity, st.viscosity);
        gl.uniform3f(simLocs.pulse, pulse.x, pulse.y, pulse.strength);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

        const tmp = fboA;
        fboA = fboB;
        fboB = tmp;

        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.viewport(0, 0, targetCanvas.width, targetCanvas.height);
        gl.useProgram(renderProg);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, fboA.tex);
        gl.uniform1i(renderLocs.sim, 0);
        gl.uniform2f(renderLocs.texel, 1 / simW, 1 / simH);
        gl.uniform2f(renderLocs.resolution, targetCanvas.width, targetCanvas.height);
        gl.uniform2f(renderLocs.mouse, st.mouseX, st.mouseY);
        gl.uniform1f(renderLocs.time, t);
        gl.uniform1f(renderLocs.reactivity, st.reactivity);
        gl.uniform3fv(renderLocs.accent, st.accent);
        gl.uniform3fv(renderLocs.accent2, st.accent2);
        gl.uniform1f(renderLocs.multicolor, st.multicolor);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      } else if (fallbackProg) {
        const speed = Math.hypot(vx, vy);
        if (speed > 0.008 && now - lastMoveTrailTime > 38) {
          st.pulseQueue.push({ x: st.mouseX, y: st.mouseY, strength: Math.min(speed * 18, 0.8), born: now });
          if (st.pulseQueue.length > 16) st.pulseQueue.shift();
          lastMoveTrailTime = now;
        }
        const impArr = new Float32Array(16 * 4);
        for (let i = 0; i < 16; i++) {
          const p = st.pulseQueue[i];
          if (p) {
            impArr[i * 4 + 0] = p.x;
            impArr[i * 4 + 1] = p.y;
            impArr[i * 4 + 2] = (now - p.born) * 0.001;
            impArr[i * 4 + 3] = p.strength;
          }
        }
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.viewport(0, 0, targetCanvas.width, targetCanvas.height);
        gl.useProgram(fallbackProg);
        gl.bindVertexArray(vao);
        gl.uniform2f(fbLocs.resolution, targetCanvas.width, targetCanvas.height);
        gl.uniform2f(fbLocs.mouse, st.mouseX, st.mouseY);
        gl.uniform1f(fbLocs.time, t);
        gl.uniform1f(fbLocs.reactivity, st.reactivity);
        gl.uniform3fv(fbLocs.accent, st.accent);
        gl.uniform3fv(fbLocs.accent2, st.accent2);
        gl.uniform1f(fbLocs.multicolor, st.multicolor);
        gl.uniform4fv(fbLocs.impulses, impArr);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      }

      st.prevMouseX = st.mouseX;
      st.prevMouseY = st.mouseY;
      rafId = requestAnimationFrame(frame);
    }

    rafId = requestAnimationFrame(frame);

    return () => {
      disposed = true;
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize);
      try {
        if (fboA) { gl.deleteTexture(fboA.tex); gl.deleteFramebuffer(fboA.fbo); fboA = null; }
        if (fboB) { gl.deleteTexture(fboB.tex); gl.deleteFramebuffer(fboB.fbo); fboB = null; }
        if (simProg) gl.deleteProgram(simProg);
        if (renderProg) gl.deleteProgram(renderProg);
        if (fallbackProg) gl.deleteProgram(fallbackProg);
        if (quadBuf) gl.deleteBuffer(quadBuf);
        if (vao) gl.deleteVertexArray(vao);
        const loseExt = gl.getExtension("WEBGL_lose_context");
        if (loseExt) {
          loseExt.loseContext();
          contextLostOnce = true;
        }
      } catch (_) {}
    };
  }

  function initCanvas2DFallback(cvs, st) {
    const ctx = cvs.getContext("2d");
    if (!ctx) return null;
    const drops = [];
    let rafId = 0;
    let disposed = false;

    const resize2d = () => {
      if (!st.enabled) return;
      cvs.width = window.innerWidth;
      cvs.height = window.innerHeight;
    };
    window.addEventListener("resize", resize2d);
    resize2d();

    const draw2d = () => {
      if (disposed || !st.enabled) return;
      const w = cvs.width;
      const h = cvs.height;
      ctx.fillStyle = "#05070b";
      ctx.fillRect(0, 0, w, h);

      const dx = st.mouseX - st.prevMouseX;
      const dy = st.mouseY - st.prevMouseY;
      if (Math.hypot(dx, dy) > 0.002) {
        drops.push({ x: st.mouseX * w, y: (1 - st.mouseY) * h, r: 10, maxR: 220, a: 0.25 });
        if (drops.length > 26) drops.shift();
      }
      while (st.pulseQueue.length) {
        const p = st.pulseQueue.shift();
        drops.push({ x: p.x * w, y: (1 - p.y) * h, r: 14, maxR: 320, a: 0.4 });
      }
      const [ar, ag, ab] = st.accent.map((c) => Math.round(c * 255));
      for (let i = drops.length - 1; i >= 0; i--) {
        const d = drops[i];
        d.r += (d.maxR - d.r) * 0.06;
        d.a *= 0.94;
        const g = ctx.createRadialGradient(d.x, d.y, 0, d.x, d.y, d.r);
        g.addColorStop(0, `rgba(${ar},${ag},${ab},${d.a * 0.45})`);
        g.addColorStop(0.6, `rgba(28, 38, 54, ${d.a * 0.6})`);
        g.addColorStop(1, "rgba(5,7,11,0)");
        ctx.fillStyle = g;
        ctx.beginPath();
        ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2);
        ctx.fill();
        if (d.a < 0.01) drops.splice(i, 1);
      }
      st.prevMouseX = st.mouseX;
      st.prevMouseY = st.mouseY;
      rafId = requestAnimationFrame(draw2d);
    };
    rafId = requestAnimationFrame(draw2d);

    return () => {
      disposed = true;
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize2d);
      drops.length = 0;
    };
  }

  if (bootLiquidEnabled) {
    startLiquidSimulation();
  } else {
    canvas.width = 0;
    canvas.height = 0;
    canvas.style.display = "none";
    document.body?.classList.add("liquid-off");
  }
})();
