const BRIDGE_URL = "http://127.0.0.1:49152";

const statusPill = document.getElementById("status-pill");
const activeCount = document.getElementById("active-count");
const totalCount = document.getElementById("total-count");
const totalSpeed = document.getElementById("total-speed");
const interceptToggle = document.getElementById("intercept-toggle");
const qualitySelect = document.getElementById("quality-select");
const pageVideoBtn = document.getElementById("page-video-btn");
const urlInput = document.getElementById("url-input");
const sendBtn = document.getElementById("send-btn");
const feedback = document.getElementById("feedback");

async function refreshStatus() {
  try {
    let resp = await fetch(`${BRIDGE_URL}/status`).catch(() => null);
    if (!resp || !resp.ok) {
      await new Promise((r) =>
        chrome.runtime.sendMessage({ type: "edm-ensure-running" }, () => {
          void chrome.runtime.lastError;
          r();
        })
      );
      resp = await fetch(`${BRIDGE_URL}/status`);
    }
    if (!resp.ok) throw new Error("Offline");
    const data = await resp.json();
    statusPill.textContent = "Connected";
    statusPill.className = "pill online";
    activeCount.textContent = String(data.active_count ?? 0);
    totalCount.textContent = String(data.total_count ?? 0);
    totalSpeed.textContent = data.total_speed ?? "0 B/s";
  } catch {
    statusPill.textContent = "EDM Offline";
    statusPill.className = "pill offline";
    activeCount.textContent = "-";
    totalCount.textContent = "-";
    totalSpeed.textContent = "--";
  }
}

chrome.storage.local.get({ interceptEnabled: true }, (res) => {
  interceptToggle.checked = Boolean(res.interceptEnabled);
});

interceptToggle.addEventListener("change", () => {
  chrome.storage.local.set({ interceptEnabled: interceptToggle.checked });
  feedback.textContent = interceptToggle.checked
    ? "Chrome downloads will be sent to EDM."
    : "Chrome download interception paused.";
});

pageVideoBtn.addEventListener("click", async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.url || !tab.url.startsWith("http")) {
    feedback.textContent = "Open a YouTube, Facebook, or video page first.";
    return;
  }
  try {
    const resp = await fetch(`${BRIDGE_URL}/download`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: tab.url,
        auto_start: true,
        video_format: qualitySelect.value
      })
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    feedback.textContent = `Started (${qualitySelect.value}) in EDM!`;
    refreshStatus();
  } catch {
    feedback.textContent = "Cannot reach EDM. Open EDM desktop app first.";
  }
});

sendBtn.addEventListener("click", async () => {
  const url = urlInput.value.trim();
  if (!url.startsWith("http://") && !url.startsWith("https://")) {
    feedback.textContent = "Enter a valid http:// or https:// URL.";
    return;
  }
  try {
    const resp = await fetch(`${BRIDGE_URL}/download`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        auto_start: true,
        video_format: qualitySelect.value
      })
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    urlInput.value = "";
    feedback.textContent = "Sent to EDM!";
    refreshStatus();
  } catch {
    feedback.textContent = "Cannot reach EDM. Make sure EDM desktop app is open.";
  }
});

refreshStatus();
setInterval(refreshStatus, 1500);
