# EDM — Emad Download Manager

A fast, IDM-inspired Windows desktop download manager with multi-segment parallel downloading, YouTube/Facebook/Instagram/TikTok video support, Windows System Tray & auto-startup integration, and a Manifest V3 Chrome Extension.

## Features
- **Multi-Segment Parallel Engine:** Splits HTTP(S) downloads into up to 16 parallel connections (`Range` requests) with automatic single-stream fallback.
- **Pause & Resume:** Byte-accurate resume persisted in SQLite (`data/edm.db`).
- **Video & Streaming Support:** Download 4K/2K/1080p/720p MP4 videos or MP3 audio from YouTube, Facebook, Instagram, TikTok, and more via `yt-dlp` + `ffmpeg` (with automatic H.264 compatibility conversion for AV1/VP9 streams).
- **IDM-Style UI:** Dark desktop app, *Download File Info* modal, live *Download Progress* window, *Download complete* modal, and category auto-sorting.
- **Windows System Tray & Auto-Startup:** Minimizes to tray and starts silently with Windows (`--tray`).
- **Chrome Extension (`chrome_extension/`):** Auto-intercepts browser downloads, adds a right-click *"Download with EDM"* menu, and injects a dynamic quality selector button on YouTube/Facebook videos.

## Quick Start
1. Install Python dependencies (and ensure `ffmpeg` is on `PATH`):
   ```powershell
   pip install -r requirements.txt
   ```
2. Run EDM:
   ```powershell
   python edm.py
   ```
   Or double-click `Launch_EDM.bat`.
3. *(Optional)* Install Desktop, Start Menu, and Windows Startup shortcuts:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_edm.ps1
   ```
4. **Load Chrome Extension:**
   - Open `chrome://extensions` in Chrome
   - Enable **Developer mode**
   - Click **Load unpacked** and select the `chrome_extension/` folder.

## Running Tests
```powershell
python -m unittest discover -s tests -v
```
