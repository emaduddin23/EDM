(() => {
  function isContextValid() {
    try {
      return Boolean(typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id);
    } catch {
      return false;
    }
  }

  if (window.__edmVideoBtnActive && isContextValid()) return;
  window.__edmVideoBtnActive = true;

  const WRAP_ID = "edm-idm-wrapper";
  const BTN_ID = "edm-idm-btn";
  const MENU_ID = "edm-idm-menu";

  // Remove any orphaned button left over before an extension reload
  const stale = document.getElementById(WRAP_ID);
  if (stale) stale.remove();

  let cachedUrl = "";
  let cachedQualities = null;
  let targetVideoEl = null;
  let pollTimer = null;

  function teardownIfInvalid() {
    if (isContextValid()) return false;
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    const wrap = document.getElementById(WRAP_ID);
    if (wrap) wrap.remove();
    window.__edmVideoBtnActive = false;
    return true;
  }

  function isDirectVideoPageUrl(href) {
    const host = window.location.hostname.toLowerCase();
    if (!host.includes("facebook.com")) {
      return true;
    }
    return (
      /[?&]v=\d+/.test(href) ||
      /\/videos\/(\d+|[^/?]+\/\d+)/i.test(href) ||
      /\/reel(s)?\/[A-Za-z0-9_-]+/i.test(href) ||
      /\/share\/[vr]\/[A-Za-z0-9_-]+/i.test(href) ||
      /story_fbid=/i.test(href) ||
      /\/posts\/[A-Za-z0-9_-]+/i.test(href)
    );
  }

  function pickBestVideoElement() {
    const videos = Array.from(document.querySelectorAll("video"));
    if (
      targetVideoEl &&
      document.contains(targetVideoEl) &&
      targetVideoEl.offsetWidth >= 120 &&
      targetVideoEl.offsetHeight >= 80
    ) {
      const r = targetVideoEl.getBoundingClientRect();
      if (r.bottom > 40 && r.top < window.innerHeight - 40) {
        return targetVideoEl;
      }
    }

    let best = null;
    let bestScore = -1;
    const vh = window.innerHeight || 800;

    for (const v of videos) {
      const rect = v.getBoundingClientRect();
      if (rect.width < 120 || rect.height < 80) continue;
      const visH = Math.max(0, Math.min(rect.bottom, vh) - Math.max(rect.top, 0));
      if (visH < 40) continue;
      const playingBonus = !v.paused ? 500000 : 0;
      const score = visH * rect.width + playingBonus;
      if (score > bestScore) {
        bestScore = score;
        best = v;
      }
    }
    targetVideoEl = best;
    return best;
  }

  document.addEventListener(
    "mouseover",
    (e) => {
      if (teardownIfInvalid()) return;
      const v = e.target && e.target.closest ? e.target.closest("video") : null;
      if (v && v.offsetWidth >= 120 && targetVideoEl !== v) {
        targetVideoEl = v;
        positionWrapper();
      }
    },
    true
  );

  document.addEventListener(
    "play",
    (e) => {
      if (teardownIfInvalid()) return;
      if (e.target && e.target.tagName === "VIDEO") {
        targetVideoEl = e.target;
        positionWrapper();
      }
    },
    true
  );

  function extractVideoUrlFromElement(videoEl) {
    const href = window.location.href;
    if (isDirectVideoPageUrl(href)) {
      return href;
    }
    if (!videoEl) return href;

    // 1. Check React Fiber / Props on videoEl for Facebook videoID or permalink
    try {
      const fiberKey = Object.keys(videoEl).find(
        (k) => k.startsWith("__reactFiber$") || k.startsWith("__reactProps$")
      );
      if (fiberKey) {
        let fiber = videoEl[fiberKey];
        for (let step = 0; step < 30 && fiber; step++) {
          const props = fiber.memoizedProps || fiber.pendingProps || fiber;
          if (props && typeof props === "object") {
            const vid = props.videoID || props.videoId || props.targetID;
            if (vid && /^\d{6,}$/.test(String(vid))) {
              return `https://www.facebook.com/watch/?v=${vid}`;
            }
            if (props.video && typeof props.video === "object" && props.video.id) {
              return `https://www.facebook.com/watch/?v=${props.video.id}`;
            }
            if (typeof props.permalink_url === "string" && props.permalink_url.includes("facebook.com")) {
              return props.permalink_url;
            }
          }
          fiber = fiber.return;
        }
      }
    } catch {
      // Ignore React fiber inspection errors
    }

    // 2. Walk DOM ancestors for anchor links or data-video-id
    let node = videoEl.parentElement;
    for (let depth = 0; depth < 25 && node && node !== document.body; depth++) {
      if (node.dataset && node.dataset.videoId && /^\d{6,}$/.test(node.dataset.videoId)) {
        return `https://www.facebook.com/watch/?v=${node.dataset.videoId}`;
      }
      const anchors = node.querySelectorAll("a[href]");
      let fallbackPostUrl = null;

      for (const a of anchors) {
        const h = a.href || "";
        if (!h.startsWith("http")) continue;
        if (
          /[?&]v=\d+/.test(h) ||
          /\/videos\/\d+/i.test(h) ||
          /\/reel(s)?\/[A-Za-z0-9_-]+/i.test(h) ||
          /\/share\/[vr]\/[A-Za-z0-9_-]+/i.test(h) ||
          /fb\.watch\//i.test(h)
        ) {
          return h.split("&__cft__")[0];
        }
        if (
          !fallbackPostUrl &&
          (/\/posts\/[A-Za-z0-9_-]+/i.test(h) || /story_fbid=/i.test(h) || /permalink\.php/i.test(h))
        ) {
          fallbackPostUrl = h.split("&__cft__")[0];
        }
      }
      if (fallbackPostUrl) return fallbackPostUrl;
      if (node.getAttribute && node.getAttribute("role") === "article") break;
      node = node.parentElement;
    }

    // 3. Direct non-blob video src fallback
    const src = videoEl.currentSrc || videoEl.src || "";
    if (src.startsWith("http://") || src.startsWith("https://")) {
      return src;
    }
    return href;
  }

  function fetchDynamicQualities(url) {
    const fallback = [
      "Best Quality (MP4)",
      "1080p HD MP4",
      "720p HD MP4",
      "480p MP4",
      "360p MP4",
      "Audio Only (MP3)"
    ];
    return new Promise((resolve) => {
      if (teardownIfInvalid()) {
        resolve(fallback);
        return;
      }
      if (cachedUrl === url && Array.isArray(cachedQualities)) {
        resolve(cachedQualities);
        return;
      }
      let settled = false;
      const timer = setTimeout(() => {
        if (!settled) {
          settled = true;
          resolve(fallback);
        }
      }, 10000);

      try {
        chrome.runtime.sendMessage(
          { type: "edm-probe-video", url },
          (resp) => {
            void chrome.runtime?.lastError;
            if (settled) return;
            settled = true;
            clearTimeout(timer);
            if (resp && resp.ok && Array.isArray(resp.qualities) && resp.qualities.length > 0) {
              cachedUrl = url;
              cachedQualities = resp.qualities;
              resolve(resp.qualities);
            } else {
              resolve(fallback);
            }
          }
        );
      } catch {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          resolve(fallback);
        }
      }
    });
  }

  function openInEdm(url, quality) {
    if (teardownIfInvalid()) return;
    const btn = document.getElementById(BTN_ID);
    const prev = btn ? btn.textContent : "";
    if (btn) btn.textContent = "Opening EDM...";
    try {
      chrome.runtime.sendMessage(
        {
          type: "edm-download-video",
          url,
          video_format: quality,
          choose_quality: true
        },
        (resp) => {
          void chrome.runtime?.lastError;
          if (btn && document.getElementById(BTN_ID)) {
            btn.textContent = resp && resp.ok ? "✓ Opened in EDM!" : "⚠ Open EDM First";
            setTimeout(() => {
              if (document.getElementById(BTN_ID)) btn.textContent = prev;
            }, 2000);
          }
        }
      );
    } catch {
      if (btn && document.getElementById(BTN_ID)) btn.textContent = prev;
    }
  }

  function closeMenu() {
    const menu = document.getElementById(MENU_ID);
    if (menu) menu.style.display = "none";
  }

  function renderMenuItems(menu, videoUrl, items) {
    menu.innerHTML = "";
    items.forEach((q) => {
      const row = document.createElement("div");
      row.textContent = q;
      Object.assign(row.style, {
        padding: "8px 12px",
        fontSize: "12px",
        fontWeight: "600",
        color: "#f8fafc",
        cursor: "pointer",
        borderBottom: "1px solid rgba(51, 65, 85, 0.55)",
        whiteSpace: "nowrap",
        transition: "background 0.12s ease"
      });
      row.addEventListener("mouseenter", () => {
        row.style.background = "#2563eb";
      });
      row.addEventListener("mouseleave", () => {
        row.style.background = "transparent";
      });
      row.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        closeMenu();
        openInEdm(videoUrl, q);
      });
      menu.appendChild(row);
    });
  }

  function positionWrapper() {
    if (teardownIfInvalid()) return;
    const wrap = document.getElementById(WRAP_ID);
    if (!wrap) return;
    const v = pickBestVideoElement();
    if (!v) {
      wrap.style.display = "none";
      return;
    }
    wrap.style.display = "flex";
    const rect = v.getBoundingClientRect();
    const top = Math.max(58, Math.min(window.innerHeight - 60, rect.top + 10));
    const right = Math.max(12, window.innerWidth - rect.right + 10);
    wrap.style.top = `${Math.round(top)}px`;
    wrap.style.right = `${Math.round(right)}px`;
  }

  function ensureButton() {
    if (teardownIfInvalid()) return;
    let wrap = document.getElementById(WRAP_ID);
    const v = pickBestVideoElement();
    if (!v) {
      if (wrap) wrap.style.display = "none";
      return;
    }

    if (!wrap) {
      wrap = document.createElement("div");
      wrap.id = WRAP_ID;
      Object.assign(wrap.style, {
        position: "fixed",
        top: "68px",
        right: "20px",
        zIndex: "2147483647",
        fontFamily: "'Segoe UI', system-ui, sans-serif",
        display: "flex",
        flexDirection: "column",
        alignItems: "flex-end"
      });

      const btn = document.createElement("button");
      btn.id = BTN_ID;
      btn.textContent = "⬇ Download this video (EDM) ▾";
      Object.assign(btn.style, {
        background: "linear-gradient(135deg, #2563eb, #1d4ed8)",
        color: "#ffffff",
        border: "1px solid rgba(255, 255, 255, 0.3)",
        borderRadius: "8px",
        padding: "6px 12px",
        fontSize: "12px",
        fontWeight: "700",
        cursor: "pointer",
        boxShadow: "0 6px 20px rgba(0, 0, 0, 0.45)",
        opacity: "0.95"
      });

      const menu = document.createElement("div");
      menu.id = MENU_ID;
      Object.assign(menu.style, {
        display: "none",
        marginTop: "5px",
        minWidth: "235px",
        maxHeight: "340px",
        overflowY: "auto",
        background: "#0f172a",
        border: "1px solid #3b82f6",
        borderRadius: "8px",
        boxShadow: "0 12px 30px rgba(0, 0, 0, 0.6)"
      });

      btn.addEventListener("click", async (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (teardownIfInvalid()) return;
        if (menu.style.display === "block") {
          menu.style.display = "none";
          return;
        }
        menu.style.display = "block";
        const activeVid = pickBestVideoElement();
        const videoUrl = extractVideoUrlFromElement(activeVid);
        if (cachedUrl !== videoUrl || !cachedQualities) {
          menu.innerHTML =
            "<div style='padding:10px 12px;font-size:12px;color:#94a3b8;'>Loading available qualities...</div>";
        }
        const qualities = await fetchDynamicQualities(videoUrl);
        if (menu.style.display === "block") {
          renderMenuItems(menu, videoUrl, qualities);
        }
      });

      document.addEventListener("click", (e) => {
        if (!wrap.contains(e.target)) {
          closeMenu();
        }
      });

      wrap.appendChild(btn);
      wrap.appendChild(menu);
      document.documentElement.appendChild(wrap);
    }
    positionWrapper();
  }

  ensureButton();
  window.addEventListener("scroll", positionWrapper, { passive: true });
  window.addEventListener("resize", positionWrapper, { passive: true });
  window.addEventListener("yt-navigate-finish", () => {
    if (teardownIfInvalid()) return;
    cachedUrl = "";
    cachedQualities = null;
    closeMenu();
    setTimeout(ensureButton, 350);
  });
  window.addEventListener("popstate", () => {
    if (teardownIfInvalid()) return;
    cachedUrl = "";
    cachedQualities = null;
    closeMenu();
    setTimeout(ensureButton, 350);
  });
  pollTimer = setInterval(ensureButton, 1200);
})();
