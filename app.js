/* ==========================================================================
   FLUXDL // 3D Cross-Platform Web Studio Controller (PC, Android & iOS PWA)
   ========================================================================== */

(() => {
  "use strict";

  const THEME_PRESETS = {
    cyan: { name: "Glacier Cyan", accent: "#38e8ff", accent2: "#a78bfa" },
    cobalt: { name: "Cobalt Pulse", accent: "#4d8cff", accent2: "#38e8ff" },
    crimson: { name: "Crimson Volt", accent: "#ff3b5c", accent2: "#ff9b42" },
    violet: { name: "Hyper Violet", accent: "#a855f7", accent2: "#ec4899" },
    emerald: { name: "Emerald Flux", accent: "#22e58a", accent2: "#38e8ff" },
    amber: { name: "Solar Amber", accent: "#ffaa2b", accent2: "#ff4e6a" },
  };

  function getClientId() {
    let cid = localStorage.getItem("flux_web_client_id");
    if (!cid) {
      cid = (window.crypto?.randomUUID?.() || `web-${Date.now()}-${Math.random().toString(16).slice(2)}`).replace(/[^a-zA-Z0-9_-]/g, "");
      localStorage.setItem("flux_web_client_id", cid);
    }
    return cid;
  }

  const CLIENT_ID = getClientId();
  const IS_IOS = /iPad|iPhone|iPod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const IS_ANDROID = /Android/i.test(navigator.userAgent);

  function loadStoredConfig() {
    const defaults = {
      threads: 0,
      auto_categorize: true,
      media_folders: true,
      song_mood_folders: true,
      speed_unit: "mbps",
      cookies_txt: "",
      theme: {
        preset: "cyan",
        accent: "#38e8ff",
        accent2: "#a78bfa",
        multicolor: false,
        liquid: true,
        reactivity: 1.0,
        tilt: 1.0,
        glow: 1.0,
      },
    };
    try {
      const saved = JSON.parse(localStorage.getItem("flux_web_config") || "null");
      if (saved && typeof saved === "object") {
        const merged = Object.assign({}, defaults, saved);
        merged.theme = Object.assign({}, defaults.theme, saved.theme || {});
        return merged;
      }
    } catch (_) {}
    return defaults;
  }

  const state = {
    view: "transfers",
    filter: "all",
    speedUnit: "mbps",
    threads: 0,
    transfers: [],
    totalSpeedBps: 0,
    peakSpeedBps: 0,
    speedHistory: new Array(48).fill(0),
    sparkHistory: new Array(24).fill(0),
    config: loadStoredConfig(),
    autoSavedIds: new Set(),
    knownPendingIds: new Set(),
    deferredInstallPrompt: null,
  };

  function saveLocalConfig() {
    try {
      localStorage.setItem("flux_web_config", JSON.stringify(state.config));
      localStorage.setItem("flux_theme_backup", JSON.stringify(state.config.theme));
    } catch (_) {}
  }

  async function apiFetch(path, opts = {}) {
    const headers = new Headers(opts.headers || {});
    headers.set("X-Flux-Client", CLIENT_ID);
    if (opts.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    const resp = await fetch(path, Object.assign({}, opts, { headers }));
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok && !data.error) {
      return { ok: false, error: `Server error (${resp.status})` };
    }
    return data;
  }

  // ========================================================================
  // PWA Service Worker & Install Handling
  // ========================================================================
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  const installBtn = document.getElementById("btn-install-pwa");
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    state.deferredInstallPrompt = e;
    if (installBtn) installBtn.hidden = false;
  });

  installBtn?.addEventListener("click", async () => {
    if (!state.deferredInstallPrompt) return;
    state.deferredInstallPrompt.prompt();
    try { await state.deferredInstallPrompt.userChoice; } catch (_) {}
    state.deferredInstallPrompt = null;
    installBtn.hidden = true;
  });

  // ========================================================================
  // Helpers & Formatting
  // ========================================================================
  const toastStack = document.getElementById("toast-stack");
  function showToast(message) {
    if (!toastStack) return;
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = message;
    toastStack.appendChild(el);
    window.setTimeout(() => el.remove(), 3400);
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function thumbSrc(raw) {
    if (!raw) return "";
    if (/^(https?:)?\/\/i\.ytimg\.com\//i.test(raw)) return raw;
    return `/api/thumb?url=${encodeURIComponent(raw)}`;
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
    if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
    if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
    return `${bytes} B`;
  }

  function formatSpeed(bps) {
    if (!bps || bps <= 0) return state.speedUnit === "mbps" ? "0.0 Mbps" : "0.0 MB/s";
    if (state.speedUnit === "mbps") {
      const mbps = (bps * 8) / 1_000_000;
      return mbps >= 1 ? `${mbps.toFixed(1)} Mbps` : `${((bps * 8) / 1000).toFixed(0)} Kbps`;
    }
    const mbs = bps / (1024 * 1024);
    return mbs >= 1 ? `${mbs.toFixed(1)} MB/s` : `${(bps / 1024).toFixed(0)} KB/s`;
  }

  function formatEta(sec) {
    if (!sec || sec <= 0 || !Number.isFinite(sec)) return "--";
    const s = Math.round(sec);
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m ${s % 60}s`;
    return `${Math.floor(m / 60)}h ${m % 60}m`;
  }

  function formatDuration(sec) {
    const s = Math.max(0, Math.round(Number(sec || 0)));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    return h > 0
      ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`
      : `${m}:${String(r).padStart(2, "0")}`;
  }

  function detectPlatform(raw) {
    const s = String(raw || "").trim();
    if (!s) return null;
    try {
      const u = new URL(/^https?:\/\//i.test(s) ? s : `https://${s}`);
      const h = u.hostname.toLowerCase();
      if (h === "youtu.be" || h === "youtube.com" || h.endsWith(".youtube.com")) return "youtube";
      if (h === "instagram.com" || h.endsWith(".instagram.com") || h === "instagr.am" || h === "www.instagr.am") return "instagram";
      if (h === "pin.it" || h === "www.pin.it" || /(?:^|\.)pinterest\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})$/.test(h)) return "pinterest";
      return null;
    } catch (_) {
      return null;
    }
  }

  function itemPlatform(t) {
    if (!t) return "";
    if (t.platform === "youtube" || t.platform === "instagram" || t.platform === "pinterest") return t.platform;
    return detectPlatform(t.url) || "";
  }

  // ========================================================================
  // 3D Theme & Low-RAM Controller
  // ========================================================================
  function hexToRgb(hex) {
    const clean = String(hex || "").replace("#", "").trim();
    if (!/^[0-9a-fA-F]{6}$/.test(clean)) return [56, 232, 255];
    return [parseInt(clean.slice(0, 2), 16), parseInt(clean.slice(2, 4), 16), parseInt(clean.slice(4, 6), 16)];
  }

  function applyTheme(themeObj, persist = false) {
    const t = Object.assign({}, state.config.theme, themeObj || {});
    state.config.theme = t;

    const rgb1 = hexToRgb(t.accent);
    const rgb2 = hexToRgb(t.accent2);
    const root = document.documentElement;
    root.style.setProperty("--accent", t.accent);
    root.style.setProperty("--accent-rgb", rgb1.join(", "));
    root.style.setProperty("--accent2", t.accent2);
    root.style.setProperty("--accent2-rgb", rgb2.join(", "));
    root.style.setProperty("--accent-soft", `rgba(${rgb1.join(", ")}, 0.14)`);
    root.style.setProperty("--glow-strength", String(t.glow ?? 1.0));

    const liquidOn = t.liquid !== false;
    document.body.classList.toggle("multicolor", Boolean(t.multicolor));
    document.body.classList.toggle("liquid-off", !liquidOn);

    const presetMeta = THEME_PRESETS[t.preset];
    document.getElementById("val-preset-name").textContent = presetMeta ? presetMeta.name : "Custom";
    document.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.preset === t.preset);
    });

    const cp1 = document.getElementById("color-primary");
    const cp2 = document.getElementById("color-secondary");
    if (cp1) cp1.value = t.accent;
    if (cp2) cp2.value = t.accent2;
    document.getElementById("val-color-primary").textContent = t.accent.toUpperCase();
    document.getElementById("val-color-secondary").textContent = t.accent2.toUpperCase();

    const swMulti = document.getElementById("switch-multicolor");
    if (swMulti) {
      swMulti.classList.toggle("active", Boolean(t.multicolor));
      swMulti.setAttribute("aria-pressed", String(Boolean(t.multicolor)));
    }
    document.querySelectorAll("[data-liquid-switch]").forEach((sw) => {
      sw.classList.toggle("active", liquidOn);
      sw.setAttribute("aria-pressed", String(liquidOn));
    });
    document.getElementById("val-liquid-state").textContent = liquidOn ? "3D + LIQUID ON" : "LOW-RAM OFF";

    document.getElementById("slider-reactivity").value = String(t.reactivity ?? 1.0);
    document.getElementById("slider-tilt").value = String(t.tilt ?? 1.0);
    document.getElementById("slider-glow").value = String(t.glow ?? 1.0);
    document.getElementById("val-reactivity").textContent = `${Number(t.reactivity ?? 1.0).toFixed(2)}x`;
    document.getElementById("val-tilt").textContent = `${Number(t.tilt ?? 1.0).toFixed(2)}x`;
    document.getElementById("val-glow").textContent = `${Math.round(Number(t.glow ?? 1.0) * 100)}%`;

    window.FluxLiquid?.setEnabled?.(liquidOn);
    window.FluxLiquid?.setTheme?.({
      accent: t.accent,
      accent2: t.accent2,
      multicolor: Boolean(t.multicolor),
      reactivity: Number(t.reactivity ?? 1.0),
    });

    window.Flux3D?.setEnabled?.(liquidOn);
    window.Flux3D?.setTheme?.({
      accent: t.accent,
      accent2: t.accent2,
      multicolor: Boolean(t.multicolor),
      tiltStrength: Number(t.tilt ?? 1.0),
    });

    if (persist) saveLocalConfig();
  }

  // ========================================================================
  // Shared Media Studios (YouTube + Search, Instagram, Pinterest)
  // ========================================================================
  const STUDIO_DEFS = {
    youtube: {
      platform: "youtube",
      prefix: "yt",
      canSearch: true,
      titleFallback: "YouTube Video",
      uploaderFallback: "YouTube",
      badgeText: "YT Video",
      emptyTitle: "No YouTube downloads yet",
      emptySub: "Search any song by name or paste a YouTube link for MP4 or MP3.",
    },
    instagram: {
      platform: "instagram",
      prefix: "ig",
      canSearch: false,
      titleFallback: "Instagram Reel",
      uploaderFallback: "Instagram",
      badgeText: "Insta Video",
      emptyTitle: "No Instagram downloads yet",
      emptySub: "Paste an Instagram Reel or Post link above and pick MP4 or MP3.",
    },
    pinterest: {
      platform: "pinterest",
      prefix: "pin",
      canSearch: false,
      titleFallback: "Pinterest Video",
      uploaderFallback: "Pinterest",
      badgeText: "Pin Video",
      emptyTitle: "No Pinterest downloads yet",
      emptySub: "Paste a Pinterest Video Pin or pin.it link above and pick MP4 or MP3.",
    },
  };

  const studios = {};

  function createMediaStudio(def) {
    const p = def.prefix;
    const form = document.getElementById(`${p}-form`);
    const urlEl = document.getElementById(`${p}-url-input`);
    const clearBtn = document.getElementById(`btn-${p}-clear`);
    const pasteBtn = document.getElementById(`btn-${p}-paste`);
    const searchBtn = def.canSearch ? document.getElementById(`btn-${p}-search`) : null;
    const searchWrap = def.canSearch ? document.getElementById(`${p}-search-wrap`) : null;
    const searchResultsEl = def.canSearch ? document.getElementById(`${p}-search-results`) : null;
    const searchQueryLabel = def.canSearch ? document.getElementById(`${p}-search-query-label`) : null;
    const clearSearchBtn = def.canSearch ? document.getElementById(`btn-${p}-clear-search`) : null;
    const backSearchBtn = def.canSearch ? document.getElementById(`btn-${p}-back-search`) : null;
    const loadingTextEl = document.getElementById(`${p}-loading-text`);
    const fmtTabs = document.getElementById(`${p}-format-tabs`);
    const fmtThumb = document.getElementById(`${p}-fmt-thumb`);
    const moodTabs = document.getElementById(`${p}-mood-tabs`);
    const moodThumb = document.getElementById(`${p}-mood-thumb`);
    const folderPill = document.getElementById(`${p}-folder-pill`);
    const loadingEl = document.getElementById(`${p}-loading`);
    const placeholderEl = document.getElementById(`${p}-placeholder`);
    const bodyEl = document.getElementById(`${p}-body`);
    const qCaption = document.getElementById(`${p}-q-caption`);
    const qSelectedInfo = document.getElementById(`${p}-q-selected-info`);
    const qGrid = document.getElementById(`${p}-quality-grid`);
    const startBtn = document.getElementById(`btn-${p}-start`);
    const startLabel = document.getElementById(`${p}-start-label`);
    const resetBtn = document.getElementById(`btn-${p}-reset`);

    const st = {
      info: null,
      url: "",
      format: "mp4",
      mood: "auto",
      quality: 1080,
      estBytes: 0,
      searchResults: [],
      searchQuery: "",
    };

    const MOOD_NAMES = { sad: "Sad Songs", dj: "DJ Songs", normal: "Normal Songs" };

    function syncSegmentedPair(wrap, thumb) {
      const active = wrap?.querySelector(".seg-btn.active");
      if (!active || !thumb || !active.offsetWidth) return;
      thumb.style.width = `${active.offsetWidth}px`;
      thumb.style.transform = `translateX(${active.offsetLeft - 3}px)`;
    }

    function syncFmtThumb() {
      syncSegmentedPair(fmtTabs, fmtThumb);
      syncSegmentedPair(moodTabs, moodThumb);
    }

    function updateFormatLabels() {
      const isMp4 = st.format === "mp4";
      if (folderPill) {
        if (isMp4) {
          folderPill.textContent = "Vault: Videos/";
        } else if (MOOD_NAMES[st.mood]) {
          folderPill.textContent = `Vault: Songs/${MOOD_NAMES[st.mood]}/`;
        } else if (st.info?.detected_mood) {
          folderPill.textContent = `Auto -> Songs/${st.info.detected_mood}/`;
        } else {
          folderPill.textContent = "Auto -> Sad / DJ / Normal Songs";
        }
      }
      if (qCaption) qCaption.textContent = isMp4 ? "VIDEO QUALITY (UP TO 1080P)" : "AUDIO BITRATE (UP TO 320 KBPS)";
      if (startLabel) startLabel.textContent = isMp4 ? "Download MP4" : "Download MP3";
    }

    function renderQualityGrid() {
      updateFormatLabels();
      if (!st.info || !qGrid) return;
      const isMp4 = st.format === "mp4";
      const options = isMp4 ? st.info.mp4_options : st.info.mp3_options;
      const avail = options.filter((o) => o.available);
      if (!avail.some((o) => o.quality === st.quality) && avail.length) st.quality = avail[0].quality;
      const sel = options.find((o) => o.quality === st.quality) || avail[0];
      st.estBytes = sel?.est_bytes || 0;
      if (qSelectedInfo) qSelectedInfo.textContent = sel ? `${sel.label} · ${sel.tag}` : "";

      qGrid.innerHTML = options.map((o) => {
        const active = o.available && o.quality === st.quality;
        const disabled = !o.available;
        const tagText = isMp4 && o.available && o.fps >= 50 ? `${o.fps}fps` : o.tag;
        const sizeTxt = o.available && o.est_bytes > 0 ? `~${formatBytes(o.est_bytes)}` : (o.available ? "Auto size" : "--");
        return `
          <button class="yt-q-btn neon-btn neon-outline ${active ? "active" : ""} ${disabled ? "disabled" : ""}" data-mq="${o.quality}" type="button" ${disabled ? "disabled" : ""}>
            <span class="btn-bg"></span><span class="btn-border"></span>
            <span class="btn-content">
              <span class="yt-q-top"><span>${escapeHtml(o.label)}</span><span class="yt-q-tag">${escapeHtml(tagText)}</span></span>
              <span class="yt-q-sub">${escapeHtml(sizeTxt)}</span>
            </span>
          </button>`;
      }).join("");
    }

    function renderSearchResults() {
      if (!searchWrap || !searchResultsEl) return;
      if (!st.searchResults.length) {
        searchWrap.hidden = true;
        searchResultsEl.innerHTML = "";
        return;
      }
      if (searchQueryLabel) searchQueryLabel.textContent = `SEARCH RESULTS · "${st.searchQuery.toUpperCase()}"`;
      searchResultsEl.innerHTML = st.searchResults.map((r, idx) => {
        const moodShort = (r.detected_mood || "Normal Songs").replace(" Songs", "").toUpperCase();
        return `
          <div class="yt-search-row glass-panel" data-sidx="${idx}">
            <div class="yt-thumb-wrap">
              <img src="${escapeHtml(thumbSrc(r.thumbnail))}" alt="" loading="lazy" />
              <span class="yt-dur">${r.duration > 0 ? formatDuration(r.duration) : "YT"}</span>
            </div>
            <div class="yt-meta">
              <h3 title="${escapeHtml(r.title)}">${escapeHtml(r.title)}</h3>
              <p><span class="mood-chip">${escapeHtml(moodShort)}</span> ${escapeHtml(r.uploader)}</p>
            </div>
            <div class="yt-search-actions">
              <button class="neon-btn neon-outline compact" data-sact="mp3" data-sidx="${idx}" type="button"><span class="btn-bg"></span><span class="btn-border"></span><span class="btn-content"><span>MP3 · 320k</span></span></button>
              <button class="neon-btn neon-outline compact" data-sact="mp4" data-sidx="${idx}" type="button"><span class="btn-bg"></span><span class="btn-border"></span><span class="btn-content"><span>MP4 · HD</span></span></button>
              <button class="neon-btn neon-ghost compact" data-sact="inspect" data-sidx="${idx}" type="button"><span class="btn-bg"></span><span class="btn-border"></span><span class="btn-content"><span>Qualities</span></span></button>
            </div>
          </div>`;
      }).join("");
      searchWrap.hidden = false;
      if (placeholderEl) placeholderEl.hidden = true;
      if (bodyEl) bodyEl.hidden = true;
      if (loadingEl) loadingEl.hidden = true;
    }

    function resetPreview(clearInput = false) {
      st.info = null;
      if (loadingEl) loadingEl.hidden = true;
      if (bodyEl) bodyEl.hidden = true;
      if (backSearchBtn) backSearchBtn.hidden = true;
      if (st.searchResults.length > 0 && searchWrap) {
        searchWrap.hidden = false;
        if (placeholderEl) placeholderEl.hidden = true;
      } else if (placeholderEl) {
        placeholderEl.hidden = false;
      }
      if (clearInput && urlEl) {
        urlEl.value = "";
        if (clearBtn) clearBtn.hidden = true;
      }
    }

    async function performSearch(rawQuery) {
      if (!def.canSearch) return;
      const q = String(rawQuery || urlEl?.value || "").trim();
      if (!q || detectPlatform(q) || /^https?:\/\//i.test(q)) {
        urlEl?.focus();
        showToast("Type a song name & tap Search Songs");
        return;
      }
      st.info = null;
      if (placeholderEl) placeholderEl.hidden = true;
      if (bodyEl) bodyEl.hidden = true;
      if (searchWrap) searchWrap.hidden = true;
      if (loadingTextEl) loadingTextEl.textContent = `Searching YouTube for "${q}"...`;
      if (loadingEl) loadingEl.hidden = false;

      try {
        const res = await apiFetch("/api/media/search", {
          method: "POST",
          body: JSON.stringify({ query: q, limit: 8 }),
        });
        if (loadingEl) loadingEl.hidden = true;
        if (!res?.ok || !Array.isArray(res.results) || !res.results.length) {
          resetPreview(false);
          showToast(res?.error || "No songs found");
          return;
        }
        st.searchQuery = res.query || q;
        st.searchResults = res.results;
        renderSearchResults();
      } catch (_) {
        if (loadingEl) loadingEl.hidden = true;
        resetPreview(false);
        showToast("YouTube search failed — check connection");
      }
    }

    async function startMediaJob(targetUrl, mediaFmt, quality, title, estBytes, songQuery = "") {
      window.Flux3D?.pulse?.();
      const res = await apiFetch("/api/media/download", {
        method: "POST",
        body: JSON.stringify({
          url: targetUrl,
          media_type: mediaFmt,
          quality,
          title,
          est_bytes: estBytes,
          threads: state.threads,
          platform: def.platform,
          song_mood: st.mood,
          search_query: songQuery,
          auto_categorize: state.config.auto_categorize,
          media_folders: state.config.media_folders,
          song_mood_folders: state.config.song_mood_folders,
          cookies_txt: state.config.cookies_txt || "",
        }),
      });
      if (!res?.ok) {
        showToast(res?.error || `Could not start ${def.uploaderFallback} job`);
        return;
      }
      if (res.item?.id) state.knownPendingIds.add(res.item.id);
      showToast(`Processing ${mediaFmt.toUpperCase()} (${quality}${mediaFmt === "mp4" ? "p" : "kbps"}) on server...`);
      applySnapshot(await apiFetch(`/api/state?client=${encodeURIComponent(CLIENT_ID)}`));
    }

    async function inspectUrl(rawUrl) {
      const cleaned = String(rawUrl || urlEl?.value || "").trim();
      if (!cleaned) {
        urlEl?.focus();
        showToast(def.canSearch ? "Type a song name OR paste YouTube URL" : `Paste a ${def.uploaderFallback} link first`);
        return;
      }
      const detected = detectPlatform(cleaned);
      if (detected && detected !== def.platform && studios[detected]) {
        switchView(detected);
        studios[detected].setAndInspect(cleaned);
        showToast(`Switched to ${STUDIO_DEFS[detected].badgeText} tab`);
        return;
      }
      if (!detected) {
        if (def.canSearch && !/^https?:\/\//i.test(cleaned)) {
          performSearch(cleaned);
          return;
        }
        showToast(`Paste a valid ${def.uploaderFallback} link`);
        return;
      }

      st.url = cleaned;
      st.info = null;
      if (placeholderEl) placeholderEl.hidden = true;
      if (bodyEl) bodyEl.hidden = true;
      if (searchWrap) searchWrap.hidden = true;
      if (loadingTextEl) loadingTextEl.textContent = `Analyzing ${def.uploaderFallback} streams...`;
      if (loadingEl) loadingEl.hidden = false;

      try {
        const res = await apiFetch("/api/media/probe", {
          method: "POST",
          body: JSON.stringify({
            url: cleaned,
            expected_platform: def.platform,
            cookies_txt: state.config.cookies_txt || "",
          }),
        });
        if (!res?.ok) {
          resetPreview(false);
          showToast(res?.error || `Could not inspect ${def.uploaderFallback} link`);
          return;
        }
        st.info = res;
        st.quality = st.format === "mp4" ? (res.default_mp4 || 1080) : 320;
        document.getElementById(`${p}-thumb`).src = thumbSrc(res.thumbnail || "");
        document.getElementById(`${p}-duration`).textContent = formatDuration(res.duration);
        document.getElementById(`${p}-video-title`).textContent = res.title || def.titleFallback;
        document.getElementById(`${p}-video-channel`).textContent = res.uploader || def.uploaderFallback;

        if (loadingEl) loadingEl.hidden = true;
        if (backSearchBtn) backSearchBtn.hidden = st.searchResults.length === 0;
        if (bodyEl) bodyEl.hidden = false;
        renderQualityGrid();
        window.requestAnimationFrame(syncFmtThumb);
      } catch (_) {
        resetPreview(false);
        showToast(`Failed to inspect ${def.uploaderFallback} link`);
      }
    }

    urlEl?.addEventListener("input", () => {
      if (clearBtn) clearBtn.hidden = urlEl.value.trim().length === 0;
    });
    clearBtn?.addEventListener("click", () => resetPreview(true));
    searchBtn?.addEventListener("click", () => performSearch(urlEl?.value));
    clearSearchBtn?.addEventListener("click", () => {
      st.searchResults = [];
      st.searchQuery = "";
      renderSearchResults();
      resetPreview(false);
    });
    backSearchBtn?.addEventListener("click", () => renderSearchResults());

    searchResultsEl?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-sact]");
      if (!btn) return;
      const entry = st.searchResults[Number(btn.dataset.sidx)];
      if (!entry) return;
      const act = btn.dataset.sact;
      if (act === "mp3" || act === "mp4") {
        startMediaJob(entry.url, act, act === "mp3" ? 320 : 1080, entry.title, 0, st.searchQuery);
      } else {
        urlEl.value = entry.url;
        if (clearBtn) clearBtn.hidden = false;
        inspectUrl(entry.url);
      }
    });

    pasteBtn?.addEventListener("click", async () => {
      let text = "";
      try {
        if (navigator.clipboard?.readText) text = await navigator.clipboard.readText();
      } catch (_) {}
      if (!text || !text.trim()) {
        urlEl?.focus();
        showToast("Long-press / Ctrl+V in box to paste link");
        return;
      }
      const trimmed = text.trim();
      urlEl.value = trimmed;
      if (clearBtn) clearBtn.hidden = false;
      inspectUrl(trimmed);
    });

    form?.addEventListener("submit", (e) => {
      e.preventDefault();
      inspectUrl();
    });

    fmtTabs?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      st.format = btn.dataset.fmt === "mp3" ? "mp3" : "mp4";
      fmtTabs.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      syncFmtThumb();
      renderQualityGrid();
    });

    moodTabs?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      st.mood = btn.dataset.mood || "auto";
      moodTabs.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      syncFmtThumb();
      updateFormatLabels();
      if (st.searchResults.length && st.info == null) renderSearchResults();
    });

    qGrid?.addEventListener("click", (e) => {
      const btn = e.target.closest(".yt-q-btn");
      if (!btn || btn.disabled) return;
      st.quality = Number(btn.dataset.mq);
      renderQualityGrid();
    });

    resetBtn?.addEventListener("click", () => resetPreview(true));
    startBtn?.addEventListener("click", () => {
      if (!st.info) return;
      const url = st.info.url || st.url;
      const fmt = st.format;
      const q = st.quality;
      const title = st.info.title || def.titleFallback;
      const est = st.estBytes || 0;
      resetPreview(true);
      startMediaJob(url, fmt, q, title, est, st.searchQuery);
    });

    updateFormatLabels();
    return {
      syncFmtThumb,
      setAndInspect(url) {
        if (urlEl) {
          urlEl.value = url;
          if (clearBtn) clearBtn.hidden = !url;
        }
        inspectUrl(url);
      },
    };
  }

  studios.youtube = createMediaStudio(STUDIO_DEFS.youtube);
  studios.instagram = createMediaStudio(STUDIO_DEFS.instagram);
  studios.pinterest = createMediaStudio(STUDIO_DEFS.pinterest);

  // ========================================================================
  // Navigation & Sliding Indicators
  // ========================================================================
  function positionNavIndicator() {
    const activeNav = document.querySelector(".nav-item.active");
    const indicator = document.getElementById("nav-indicator");
    if (!activeNav || !indicator) return;
    indicator.style.transform = `translateY(${activeNav.offsetTop + (activeNav.offsetHeight - indicator.offsetHeight) / 2}px)`;
    indicator.style.opacity = "1";
  }

  function positionSegThumb() {
    const container = document.getElementById("thread-selector");
    const active = container?.querySelector(".seg-btn.active");
    const thumb = container?.querySelector(".seg-thumb");
    if (!active || !thumb || !active.offsetWidth) return;
    thumb.style.width = `${active.offsetWidth}px`;
    thumb.style.transform = `translateX(${active.offsetLeft - 3}px)`;
  }

  function positionTabUnderline() {
    const tabs = document.getElementById("filter-tabs");
    const active = tabs?.querySelector(".tab-btn.active");
    const line = document.getElementById("tab-underline");
    if (!active || !line) return;
    line.style.width = `${active.offsetWidth}px`;
    line.style.transform = `translateX(${active.offsetLeft}px)`;
  }

  function syncAllIndicators() {
    positionNavIndicator();
    positionSegThumb();
    positionTabUnderline();
    studios.youtube?.syncFmtThumb();
    studios.instagram?.syncFmtThumb();
    studios.pinterest?.syncFmtThumb();
  }
  window.addEventListener("resize", syncAllIndicators);

  function switchView(target) {
    if (!target) return;
    state.view = target;
    document.querySelectorAll(".nav-item").forEach((el) => el.classList.toggle("active", el.dataset.view === target));
    document.querySelectorAll(".mob-nav-btn").forEach((el) => {
      const v = el.dataset.view;
      const isUtility = v === "appearance" && ["appearance", "telemetry", "storage"].includes(target);
      el.classList.toggle("active", v === target || isUtility);
    });
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${target}`));
    positionNavIndicator();
    if (target === "youtube" || target === "instagram" || target === "pinterest") {
      window.requestAnimationFrame(() => studios[target]?.syncFmtThumb());
    }
    if (target === "telemetry") window.requestAnimationFrame(drawTelemetryChart);
    document.querySelector(".main-stage")?.scrollTo({ top: 0, behavior: "smooth" });
  }

  document.querySelectorAll(".nav-item, .mob-nav-btn, [data-subnav]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view || btn.dataset.subnav));
  });
  document.getElementById("btn-quick-theme")?.addEventListener("click", () => switchView("appearance"));

  // ========================================================================
  // Direct Dock, Clipboard & Bulk Queue
  // ========================================================================
  const urlInput = document.getElementById("url-input");
  const clearUrlBtn = document.getElementById("btn-clear-url");
  const pasteBtn = document.getElementById("btn-paste");
  const downloadForm = document.getElementById("download-form");

  function updateDockBtn() {
    if (clearUrlBtn) clearUrlBtn.hidden = urlInput.value.trim().length === 0;
  }
  urlInput?.addEventListener("input", updateDockBtn);
  clearUrlBtn?.addEventListener("click", () => {
    urlInput.value = "";
    updateDockBtn();
    urlInput.focus();
  });

  function routeSocialLink(trimmed) {
    const plat = detectPlatform(trimmed);
    if (!plat || !studios[plat]) return false;
    urlInput.value = "";
    updateDockBtn();
    switchView(plat);
    studios[plat].setAndInspect(trimmed);
    showToast(`${STUDIO_DEFS[plat].uploaderFallback} link opened in ${STUDIO_DEFS[plat].badgeText}`);
    return true;
  }

  pasteBtn?.addEventListener("click", async () => {
    let text = "";
    try {
      if (navigator.clipboard?.readText) text = await navigator.clipboard.readText();
    } catch (_) {}
    if (!text || !text.trim()) {
      urlInput?.focus();
      showToast("Long-press / Ctrl+V in box to paste URL");
      return;
    }
    const trimmed = text.trim();
    if (routeSocialLink(trimmed)) return;
    urlInput.value = trimmed;
    updateDockBtn();
    showToast("Link pasted");
  });

  downloadForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const trimmed = urlInput.value.trim();
    if (!trimmed) {
      urlInput.focus();
      showToast("Paste a download URL first");
      return;
    }
    if (routeSocialLink(trimmed)) return;
    window.Flux3D?.pulse?.();
    const res = await apiFetch("/api/downloads", {
      method: "POST",
      body: JSON.stringify({
        url: trimmed,
        threads: state.threads,
        auto_categorize: state.config.auto_categorize,
        media_folders: state.config.media_folders,
        song_mood_folders: state.config.song_mood_folders,
      }),
    });
    if (!res?.ok) {
      showToast(res?.error || "Could not start download");
      return;
    }
    if (res.item?.id) state.knownPendingIds.add(res.item.id);
    urlInput.value = "";
    updateDockBtn();
    showToast("Queued — multi-socket server accelerator active");
    applySnapshot(await apiFetch(`/api/state?client=${encodeURIComponent(CLIENT_ID)}`));
  });

  document.querySelectorAll("#thread-selector .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.threads = Number(btn.dataset.threads ?? 0);
      document.querySelectorAll("#thread-selector .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.getElementById("sidebar-threads").textContent = state.threads === 0 ? "Auto Tune" : `${state.threads} Sockets`;
      positionSegThumb();
      saveLocalConfig();
      showToast(state.threads === 0 ? "Auto-Adaptive socket tuning enabled" : `Parallel sockets set to ${state.threads}x`);
    });
  });

  document.querySelectorAll("#filter-tabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filter = btn.dataset.filter;
      document.querySelectorAll("#filter-tabs .tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      positionTabUnderline();
      renderTransfers();
    });
  });

  async function doBulk(action, msg) {
    const res = await apiFetch("/api/jobs/bulk", { method: "POST", body: JSON.stringify({ action }) });
    showToast(`${msg} (${res?.count || 0})`);
    applySnapshot(await apiFetch(`/api/state?client=${encodeURIComponent(CLIENT_ID)}`));
  }
  document.getElementById("btn-pause-all")?.addEventListener("click", () => doBulk("pause_all", "Paused"));
  document.getElementById("btn-resume-all")?.addEventListener("click", () => doBulk("resume_all", "Resumed"));
  document.getElementById("btn-clear-done")?.addEventListener("click", () => doBulk("clear_done", "Cleared done"));

  // Vault ZIP & Device Guidance Banner
  function triggerVaultZip() {
    const doneAny = state.transfers.some((t) => t.status === "done");
    if (!doneAny) {
      showToast("Complete at least 1 download first to export Folder Vault ZIP");
      return;
    }
    const a = document.createElement("a");
    a.href = `/api/vault/zip?client=${encodeURIComponent(CLIENT_ID)}`;
    a.download = "FluxDL_Organized_Vault.zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    showToast("Exporting organized Vault ZIP...");
  }
  document.getElementById("btn-banner-action")?.addEventListener("click", triggerVaultZip);
  document.getElementById("btn-open-vault")?.addEventListener("click", triggerVaultZip);
  document.getElementById("btn-download-vault-zip")?.addEventListener("click", triggerVaultZip);

  if (IS_IOS) {
    document.getElementById("device-badge").textContent = "iPHONE / iPAD SAFARI";
    document.getElementById("device-tip-text").textContent =
      "Tap 'Save File' when finished to save into iOS Files app -> Downloads. Tap Share -> Add to Home Screen for full app mode.";
  } else if (IS_ANDROID) {
    document.getElementById("device-badge").textContent = "ANDROID MOBILE";
    document.getElementById("device-tip-text").textContent =
      "Completed MP4/MP3/files save directly to Android Downloads, or tap Vault ZIP for sorted folders.";
  }

  // ========================================================================
  // Render Transfers + Auto/Manual Save to Device
  // ========================================================================
  const transferListEl = document.getElementById("transfer-list");
  const ytTransferListEl = document.getElementById("yt-transfer-list");
  const igTransferListEl = document.getElementById("ig-transfer-list");
  const pinTransferListEl = document.getElementById("pin-transfer-list");

  function computeDisplay(t) {
    const total = t.total_bytes || 0;
    const done = t.done_bytes || 0;
    const pct = total > 0 ? Math.min(100, (done / total) * 100) : (t.status === "done" ? 100 : 0);
    const isDone = t.status === "done";
    const isActive = t.status === "active";
    const isProbing = t.status === "probing";
    const isError = t.status === "error";
    const speedLabel = isDone
      ? "Ready to Save"
      : isProbing
        ? (t.stage || "Inspecting...")
        : isError
          ? "Error"
          : (isActive ? (t.stage || formatSpeed(t.speed_bps)) : "Paused");
    const subLeft = isError
      ? (t.error || "Download failed")
      : isDone
        ? `Folder: ${t.folder_rel || "Downloads"}/ · ${formatBytes(total)}`
        : `${pct.toFixed(1)}% · ${t.active_sockets || Math.max(1, t.threads || 8)} Sockets`;
    const subRight = isDone ? "Tap Save" : (isActive ? `ETA ${formatEta(t.eta_sec)}` : t.status.toUpperCase());
    return { pct, isDone, isActive, isProbing, sizeText: total > 0 ? `${formatBytes(done)} / ${formatBytes(total)}` : formatBytes(done), speedLabel, subLeft, subRight };
  }

  function renderListInto(el, items, emptyTitle, emptySub) {
    if (!el) return;
    if (!items.length) {
      el.innerHTML = `<div class="empty-state glass-panel"><h3>${escapeHtml(emptyTitle)}</h3><p>${escapeHtml(emptySub)}</p></div>`;
      return;
    }
    el.innerHTML = items.map((t) => {
      const d = computeDisplay(t);
      const saveHref = t.download_url || `/api/jobs/${encodeURIComponent(t.id)}/file?client=${encodeURIComponent(CLIENT_ID)}`;
      const actionHtml = d.isDone
        ? `<a class="neon-btn neon-primary compact" href="${escapeHtml(saveHref)}" download="${escapeHtml(t.name)}">
             <span class="btn-trace" aria-hidden="true"></span><span class="btn-bg"></span><span class="btn-border"></span>
             <span class="btn-content"><span>Save ${escapeHtml(t.ext || "File")}</span></span>
           </a>`
        : `<button class="neon-btn ${(d.isActive || d.isProbing) ? "neon-ghost" : "neon-outline"} compact" data-act="${(d.isActive || d.isProbing) ? "pause" : "resume"}" data-id="${t.id}" type="button">
             <span class="btn-bg"></span><span class="btn-border"></span>
             <span class="btn-content"><span>${(d.isActive || d.isProbing) ? "Pause" : "Resume"}</span></span>
           </button>`;

      return `
        <article class="transfer-card glass-panel state-${t.status}" data-id="${t.id}">
          <div class="file-glyph">${escapeHtml(t.ext || "BIN")}</div>
          <div class="transfer-body">
            <div class="transfer-top">
              <div class="file-title-wrap">
                <span class="file-name" title="${escapeHtml(t.name)}">${escapeHtml(t.name)}</span>
                <span class="host-pill">${escapeHtml(t.host)}</span>
              </div>
              <div class="transfer-stats">
                <span>${d.sizeText}</span>
                <span class="speed-badge">${escapeHtml(d.speedLabel)}</span>
              </div>
            </div>
            <div class="progress-track"><div class="progress-fill" style="width:${d.pct.toFixed(1)}%"></div></div>
            <div class="transfer-sub"><span>${escapeHtml(d.subLeft)}</span><span>${escapeHtml(d.subRight)}</span></div>
          </div>
          <div class="transfer-actions">
            ${actionHtml}
            <button class="neon-btn neon-ghost neon-icon" data-act="remove" data-id="${t.id}" type="button" title="Remove">
              <span class="btn-bg"></span><span class="btn-border"></span>
              <span class="btn-content"><svg class="icon" viewBox="0 0 24 24" fill="none"><path d="M7 7L17 17M17 7L7 17" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg></span>
            </button>
          </div>
        </article>`;
    }).join("");
  }

  function renderTransfers() {
    const directAll = state.transfers.filter((t) => itemPlatform(t) === "");
    const ytAll = state.transfers.filter((t) => itemPlatform(t) === "youtube");
    const igAll = state.transfers.filter((t) => itemPlatform(t) === "instagram");
    const pinAll = state.transfers.filter((t) => itemPlatform(t) === "pinterest");

    const filteredDirect = directAll.filter((t) => {
      if (state.filter === "all") return true;
      if (state.filter === "active") return t.status === "active" || t.status === "probing";
      if (state.filter === "paused") return t.status === "paused" || t.status === "error";
      return t.status === state.filter;
    });

    document.getElementById("nav-count").textContent = String(directAll.length);
    document.getElementById("nav-yt-count").textContent = String(ytAll.length);
    document.getElementById("nav-ig-count").textContent = String(igAll.length);
    document.getElementById("nav-pin-count").textContent = String(pinAll.length);

    const setMobBadge = (id, cnt) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.hidden = cnt <= 0;
      el.textContent = String(cnt);
    };
    setMobBadge("mob-count", directAll.length);
    setMobBadge("mob-yt-count", ytAll.length);
    setMobBadge("mob-ig-count", igAll.length);
    setMobBadge("mob-pin-count", pinAll.length);

    const activeCount = state.transfers.filter((t) => t.status === "active" || t.status === "probing").length;
    const doneCount = state.transfers.filter((t) => t.status === "done").length;
    const totalBytes = state.transfers.reduce((acc, t) => acc + (t.done_bytes || 0), 0);

    document.getElementById("kpi-queue").innerHTML = `${activeCount} <small>Active</small> · ${doneCount} <small>Done</small>`;
    document.getElementById("kpi-volume").innerHTML = `${(totalBytes / 1024 ** 3).toFixed(2)} <small>GB Pulled</small>`;
    document.getElementById("engine-status-text").textContent = activeCount > 0 ? `Running · ${activeCount} Active` : "Multi-Socket Ready";

    renderListInto(transferListEl, filteredDirect, "No transfers yet", "Paste any Google Drive, mirror, or direct download link above.");
    renderListInto(ytTransferListEl, ytAll, STUDIO_DEFS.youtube.emptyTitle, STUDIO_DEFS.youtube.emptySub);
    renderListInto(igTransferListEl, igAll, STUDIO_DEFS.instagram.emptyTitle, STUDIO_DEFS.instagram.emptySub);
    renderListInto(pinTransferListEl, pinAll, STUDIO_DEFS.pinterest.emptyTitle, STUDIO_DEFS.pinterest.emptySub);
  }

  function bindListActions(listEl) {
    listEl?.addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-act]");
      if (!btn) return;
      const id = btn.dataset.id;
      const act = btn.dataset.act;
      if (act === "pause") await apiFetch(`/api/jobs/${encodeURIComponent(id)}/pause`, { method: "POST" });
      else if (act === "resume") await apiFetch(`/api/jobs/${encodeURIComponent(id)}/resume`, { method: "POST" });
      else if (act === "remove") {
        await apiFetch(`/api/jobs/${encodeURIComponent(id)}`, { method: "DELETE" });
        showToast("Transfer removed");
      }
      applySnapshot(await apiFetch(`/api/state?client=${encodeURIComponent(CLIENT_ID)}`));
    });
  }
  [transferListEl, ytTransferListEl, igTransferListEl, pinTransferListEl].forEach(bindListActions);

  // ========================================================================
  // Telemetry & Speed Lab
  // ========================================================================
  const laneGrid = document.getElementById("lane-grid");
  for (let i = 1; i <= 16; i++) {
    const lane = document.createElement("div");
    lane.className = "lane-item";
    lane.innerHTML = `<div class="lane-head"><span>LANE ${String(i).padStart(2, "0")}</span><span data-lane-spd>0 MB/s</span></div><div class="lane-bar"><div></div></div>`;
    laneGrid.appendChild(lane);
  }
  const laneEls = Array.from(laneGrid.querySelectorAll(".lane-item"));
  const eqSpans = Array.from(document.querySelectorAll("#eq-bars span"));

  function drawTelemetryChart() {
    const cvs = document.getElementById("telemetry-canvas");
    if (!cvs) return;
    const ctx = cvs.getContext("2d");
    const w = cvs.width, h = cvs.height;
    ctx.clearRect(0, 0, w, h);

    const accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#38e8ff";
    ctx.strokeStyle = "rgba(255,255,255,0.06)";
    ctx.lineWidth = 1;
    for (let y = 30; y < h; y += 45) {
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
    }

    const hist = state.speedHistory;
    const maxVal = Math.max(1024 * 1024, state.peakSpeedBps, ...hist);
    ctx.beginPath();
    hist.forEach((v, idx) => {
      const x = (idx / (hist.length - 1)) * w;
      const y = h - 14 - (v / maxVal) * (h - 28);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = accent;
    ctx.lineWidth = 2.5;
    ctx.stroke();
  }

  function updateTelemetryViews(totalBps) {
    state.totalSpeedBps = totalBps;
    if (totalBps > state.peakSpeedBps) state.peakSpeedBps = totalBps;
    state.speedHistory.push(totalBps);
    if (state.speedHistory.length > 48) state.speedHistory.shift();
    state.sparkHistory.push(totalBps);
    if (state.sparkHistory.length > 24) state.sparkHistory.shift();

    const formatted = formatSpeed(totalBps);
    const [val, unit] = formatted.split(" ");
    document.getElementById("kpi-speed").innerHTML = `${val} <small>${unit || ""}</small>`;
    document.getElementById("sidebar-speed").textContent = formatted;
    document.getElementById("sidebar-pipe-state").textContent = totalBps > 100 ? "ACTIVE" : "IDLE";
    document.getElementById("throughput-mode").textContent = totalBps > 100 ? "STREAMING" : "IDLE";
    document.getElementById("lab-peak-speed").textContent = `Peak: ${formatSpeed(state.peakSpeedBps)}`;

    const maxSpark = Math.max(1024 * 1024, ...state.sparkHistory);
    const pts = state.sparkHistory.map((v, i) => `${(i / 23) * 120},${30 - (v / maxSpark) * 26}`);
    const sp = document.querySelector("#kpi-sparkline .spark-line");
    const sf = document.querySelector("#kpi-sparkline .spark-fill");
    if (sp && sf) {
      sp.setAttribute("d", `M${pts.join(" L")}`);
      sf.setAttribute("d", `M0,32 L${pts.join(" L")} L120,32 Z`);
    }

    const active = state.transfers.find((t) => t.status === "active");
    const slots = active?.slot_speeds_bps || [];
    const maxSlot = Math.max(512 * 1024, ...slots);
    laneEls.forEach((el, idx) => {
      const s = slots[idx] || 0;
      el.querySelector("[data-lane-spd]").textContent = formatSpeed(s);
      el.querySelector(".lane-bar > div").style.width = `${Math.min(100, (s / maxSlot) * 100).toFixed(0)}%`;
    });
    document.getElementById("lab-active-lanes").textContent = `${active?.active_sockets || 0} LANES`;

    eqSpans.forEach((bar, i) => {
      const frac = totalBps > 0 ? Math.min(1, ((slots[i] || totalBps * 0.12) / maxSlot) * 0.9 + 0.12) : 0.18;
      bar.style.height = `${Math.round(4 + frac * 14)}px`;
    });

    const activeCount = state.transfers.filter((t) => t.status === "active" || t.status === "probing").length;
    window.Flux3D?.setActivity?.(activeCount, totalBps);
    if (state.view === "telemetry") drawTelemetryChart();
  }

  function applySnapshot(snap) {
    if (!snap) return;
    if (Array.isArray(snap.items)) {
      snap.items.forEach((it) => {
        if (it.status === "done" && state.knownPendingIds.has(it.id) && !state.autoSavedIds.has(it.id)) {
          state.autoSavedIds.add(it.id);
          state.knownPendingIds.delete(it.id);
          showToast(`${it.name} ready — tap Save (auto-saving)`);
          if (!IS_IOS) {
            const a = document.createElement("a");
            a.href = it.download_url || `/api/jobs/${encodeURIComponent(it.id)}/file?client=${encodeURIComponent(CLIENT_ID)}`;
            a.download = it.name;
            document.body.appendChild(a);
            a.click();
            a.remove();
          }
        }
      });
      state.transfers = snap.items;
    }
    renderTransfers();
    updateTelemetryViews(Number(snap.total_speed_bps || 0));
  }

  // ========================================================================
  // Controls, Cookies & Theme Wiring
  // ========================================================================
  document.getElementById("btn-unit-toggle")?.addEventListener("click", () => {
    state.speedUnit = state.speedUnit === "mbps" ? "mbs" : "mbps";
    state.config.speed_unit = state.speedUnit;
    document.getElementById("unit-label").textContent = state.speedUnit === "mbps" ? "Mbps" : "MB/s";
    saveLocalConfig();
    renderTransfers();
    updateTelemetryViews(state.totalSpeedBps);
  });

  document.querySelectorAll(".switch-btn[data-switch]").forEach((sw) => {
    sw.addEventListener("click", () => {
      const key = sw.dataset.switch;
      const active = !sw.classList.contains("active");
      sw.classList.toggle("active", active);
      sw.setAttribute("aria-pressed", String(active));
      state.config[key] = active;
      saveLocalConfig();
    });
  });

  const ckBox = document.getElementById("input-cookies-txt");
  const ckTag = document.getElementById("cookies-status-tag");
  function syncCookiesUi() {
    const hasCk = Boolean((state.config.cookies_txt || "").trim());
    if (ckBox) ckBox.value = state.config.cookies_txt || "";
    if (ckTag) ckTag.textContent = hasCk ? "SAVED LOCALLY" : "NOT SET";
  }
  document.getElementById("btn-save-cookies")?.addEventListener("click", () => {
    state.config.cookies_txt = (ckBox?.value || "").trim();
    saveLocalConfig();
    syncCookiesUi();
    showToast("Cookies saved in browser localStorage");
  });
  document.getElementById("btn-clear-cookies")?.addEventListener("click", () => {
    state.config.cookies_txt = "";
    saveLocalConfig();
    syncCookiesUi();
    showToast("Cookies cleared");
  });

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = THEME_PRESETS[btn.dataset.preset];
      if (!p) return;
      applyTheme({ preset: btn.dataset.preset, accent: p.accent, accent2: p.accent2 }, true);
      showToast(`Theme switched to ${p.name}`);
    });
  });

  document.getElementById("color-primary")?.addEventListener("input", (e) => applyTheme({ preset: "custom", accent: e.target.value }, true));
  document.getElementById("color-secondary")?.addEventListener("input", (e) => applyTheme({ accent2: e.target.value, multicolor: true }, true));
  document.getElementById("switch-multicolor")?.addEventListener("click", () => {
    applyTheme({ multicolor: !state.config.theme.multicolor }, true);
  });
  document.querySelectorAll("[data-liquid-switch]").forEach((sw) => {
    sw.addEventListener("click", () => {
      const next = !(state.config.theme.liquid !== false);
      applyTheme({ liquid: next }, true);
      showToast(next ? "3D + Liquid Engine ON" : "Low-RAM Battery Saver ON");
    });
  });
  document.getElementById("slider-reactivity")?.addEventListener("input", (e) => applyTheme({ reactivity: Number(e.target.value) }, true));
  document.getElementById("slider-tilt")?.addEventListener("input", (e) => applyTheme({ tilt: Number(e.target.value) }, true));
  document.getElementById("slider-glow")?.addEventListener("input", (e) => applyTheme({ glow: Number(e.target.value) }, true));
  document.getElementById("btn-reset-visuals")?.addEventListener("click", () => {
    applyTheme({ preset: "cyan", accent: "#38e8ff", accent2: "#a78bfa", multicolor: false, liquid: true, reactivity: 1.0, tilt: 1.0, glow: 1.0 }, true);
    showToast("3D Theme restored to defaults");
  });

  // ========================================================================
  // Boot Hydration & Live SSE Stream
  // ========================================================================
  function boot() {
    const c = state.config;
    state.speedUnit = c.speed_unit === "mbs" ? "mbs" : "mbps";
    document.getElementById("unit-label").textContent = state.speedUnit === "mbps" ? "Mbps" : "MB/s";
    state.threads = Number(c.threads ?? 0);
    document.querySelectorAll("#thread-selector .seg-btn").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.threads) === state.threads);
    });
    document.getElementById("sidebar-threads").textContent = state.threads === 0 ? "Auto Tune" : `${state.threads} Sockets`;
    document.querySelectorAll(".switch-btn[data-switch]").forEach((sw) => {
      const val = Boolean(c[sw.dataset.switch]);
      sw.classList.toggle("active", val);
      sw.setAttribute("aria-pressed", String(val));
    });
    syncCookiesUi();
    applyTheme(c.theme, false);
    window.requestAnimationFrame(syncAllIndicators);

    if (window.EventSource) {
      const es = new EventSource(`/api/stream?client=${encodeURIComponent(CLIENT_ID)}`);
      es.onmessage = (ev) => {
        try { applySnapshot(JSON.parse(ev.data)); } catch (_) {}
      };
    } else {
      window.setInterval(async () => {
        try { applySnapshot(await apiFetch(`/api/state?client=${encodeURIComponent(CLIENT_ID)}`)); } catch (_) {}
      }, 900);
    }
  }

  boot();
})();
