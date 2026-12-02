const BRIDGE_URL = "http://127.0.0.1:49152";
const SKIP_PROTOCOLS = ["blob:", "data:", "chrome:", "chrome-extension:", "about:"];

async function getInterceptEnabled() {
  const res = await chrome.storage.local.get({ interceptEnabled: true });
  return Boolean(res.interceptEnabled);
}

async function isEdmRunning() {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 900);
    const resp = await fetch(`${BRIDGE_URL}/ping`, { signal: controller.signal });
    clearTimeout(timer);
    return resp.ok;
  } catch {
    return false;
  }
}

async function sendToEdm({
  url,
  filename = "",
  referrer = "",
  auto_start = true,
  choose_quality = false,
  video_format = "Best Quality (MP4)"
}) {
  const resp = await fetch(`${BRIDGE_URL}/download`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      url,
      filename,
      referrer,
      auto_start,
      choose_quality,
      video_format
    })
  });
  if (!resp.ok) {
    throw new Error(`EDM bridge returned HTTP ${resp.status}`);
  }
  return resp.json();
}

function notify(title, message) {
  try {
    chrome.notifications.create(
      {
        type: "basic",
        iconUrl: chrome.runtime.getURL("icons/icon128.png"),
        title,
        message
      },
      () => {
        void chrome.runtime.lastError;
      }
    );
  } catch {
    // Ignore notification errors
  }
}

// Create right-click context menu cleanly on install/reload
function setupContextMenu() {
  chrome.contextMenus.removeAll(() => {
    void chrome.runtime.lastError;
    chrome.contextMenus.create(
      {
        id: "edm-download-link",
        title: "Download with EDM",
        contexts: ["link", "video", "audio", "image", "page"]
      },
      () => {
        void chrome.runtime.lastError;
      }
    );
  });
}

chrome.runtime.onInstalled.addListener(setupContextMenu);
chrome.runtime.onStartup.addListener(setupContextMenu);

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "edm-download-link") return;
  const isPageClick = !info.linkUrl && !info.srcUrl;
  const targetUrl = info.linkUrl || info.srcUrl || info.pageUrl || tab?.url;
  if (!targetUrl || SKIP_PROTOCOLS.some((p) => targetUrl.startsWith(p))) {
    notify("EDM", "This link type cannot be downloaded externally.");
    return;
  }
  try {
    const running = await isEdmRunning();
    if (!running) {
      notify("EDM is not running", "Please open EDM desktop app first.");
      return;
    }
    await sendToEdm({
      url: targetUrl,
      referrer: tab?.url || "",
      auto_start: !isPageClick,
      choose_quality: isPageClick
    });
    notify("Sent to EDM", isPageClick ? "Choose video quality in EDM." : "Download started in EDM.");
  } catch (err) {
    notify("EDM Error", String(err));
  }
});

// Handle floating "Download with EDM" button & dynamic quality probe
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "edm-probe-video") {
    (async () => {
      try {
        const resp = await fetch(`${BRIDGE_URL}/probe_video`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: msg.url })
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        try { sendResponse(data); } catch {}
      } catch (err) {
        try { sendResponse({ ok: false, error: String(err) }); } catch {}
      }
    })();
    return true;
  }

  if (msg && msg.type === "edm-download-video") {
    (async () => {
      try {
        const running = await isEdmRunning();
        if (!running) {
          notify("EDM is not running", "Please open EDM desktop app first.");
          try { sendResponse({ ok: false }); } catch {}
          return;
        }
        await sendToEdm({
          url: msg.url,
          referrer: sender.tab?.url || "",
          auto_start: !msg.choose_quality,
          choose_quality: Boolean(msg.choose_quality),
          video_format: msg.video_format || "Best Quality (MP4)"
        });
        try { sendResponse({ ok: true }); } catch {}
      } catch (err) {
        try { sendResponse({ ok: false, error: String(err) }); } catch {}
      }
    })();
    return true;
  }
});

// Intercept ONLY genuinely new in-progress Chrome downloads (never historical items on browser startup)
chrome.downloads.onCreated.addListener(async (item) => {
  if (item.state !== "in_progress") return;
  if (item.startTime) {
    const ageMs = Date.now() - Date.parse(item.startTime);
    if (!Number.isFinite(ageMs) || ageMs > 15000) return;
  }

  const enabled = await getInterceptEnabled();
  if (!enabled) return;

  const url = item.finalUrl || item.url || "";
  if (!url || SKIP_PROTOCOLS.some((p) => url.startsWith(p))) return;
  if (!url.startsWith("http://") && !url.startsWith("https://")) return;

  const running = await isEdmRunning();
  if (!running) {
    return;
  }

  try {
    await chrome.downloads.cancel(item.id);
    await chrome.downloads.erase({ id: item.id });
  } catch {
    // Ignore
  }

  const filename = item.filename ? item.filename.split(/[\\/]/).pop() : "";
  try {
    await sendToEdm({
      url,
      filename,
      referrer: item.referrer || "",
      auto_start: false,
      choose_quality: true
    });
    notify("Intercepted by EDM", filename ? `Downloading ${filename} in EDM` : "Download sent to EDM.");
  } catch (err) {
    notify("EDM Error", String(err));
  }
});
