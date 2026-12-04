from __future__ import annotations

import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.parse import urlparse

from edm.models import DownloadStatus, DownloadTask, FileCategory, format_size, sanitize_filename

VIDEO_SITE_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "music.youtube.com",
    "facebook.com",
    "fb.watch",
    "m.facebook.com",
    "instagram.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "vimeo.com",
    "dailymotion.com",
    "twitch.tv",
    "reddit.com",
    "v.redd.it",
)

QUALITY_PRESETS = {
    "Best Quality (MP4)": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
    "1080p HD": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]",
    "720p HD": "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]",
    "480p SD": "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=480]+bestaudio/best[height<=480]",
    "360p": "bestvideo[height<=360][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=360]+bestaudio/best[height<=360]",
    "Audio Only (MP3)": "bestaudio/best",
}


class _DownloadCancelled(Exception):
    """Internal sentinel exception to abort yt-dlp cleanly on pause/delete."""


@dataclass
class VideoInfo:
    title: str
    url: str
    duration: Optional[int] = None
    uploader: str = ""
    ext: str = "mp4"
    filesize_approx: Optional[int] = None
    available_qualities: List[str] = field(default_factory=list)


def is_video_site_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return any(host == d or host.endswith(f".{d}") for d in VIDEO_SITE_DOMAINS)


def clean_video_url(url: str) -> str:
    """Strip playlist/mix/tracking params from YouTube and Facebook URLs for reliable probing."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if "youtube.com" in host and parsed.path == "/watch":
            from urllib.parse import parse_qs, urlencode

            qs = parse_qs(parsed.query)
            if "v" in qs:
                return f"https://{host}/watch?{urlencode({'v': qs['v'][0]})}"
        if "facebook.com" in host:
            m = re.match(r"^/reel/(\d+)", parsed.path)
            if m:
                return f"https://www.facebook.com/reel/{m.group(1)}"
    except Exception:
        pass
    return url


def _facebook_fallback_urls(url: str) -> List[str]:
    """Generate alternate Facebook watch/mobile URLs if primary reel URL fails to parse."""
    urls = [clean_video_url(url)]
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if "facebook.com" in host:
            m = re.search(r"/(?:reel|videos)/(\d+)", parsed.path)
            if m:
                vid = m.group(1)
                for candidate in (
                    f"https://m.facebook.com/watch/?v={vid}",
                    f"https://www.facebook.com/watch/?v={vid}",
                ):
                    if candidate not in urls:
                        urls.append(candidate)
    except Exception:
        pass
    return urls


def probe_video(url: str) -> VideoInfo:
    import yt_dlp

    candidates = _facebook_fallback_urls(url)
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "extractor_retries": 3,
        "retries": 5,
        "http_headers": {"Accept-Language": "en-US,en;q=0.9"},
    }
    info = None
    last_exc: Optional[Exception] = None
    for candidate_url in candidates:
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(candidate_url, download=False)
                url = candidate_url
                break
        except Exception as exc:
            last_exc = exc
    if info is None:
        assert last_exc is not None
        raise last_exc

    title = sanitize_filename(info.get("title") or "video")
    formats = info.get("formats") or []

    best_audio_size = 0
    # Track best (size, fps) per distinct video height
    height_info: Dict[int, tuple[int, int]] = {}
    fallback_labels: List[str] = []
    for f in formats:
        acodec = f.get("acodec")
        vcodec = f.get("vcodec")
        sz = int(f.get("filesize") or f.get("filesize_approx") or 0)
        if vcodec == "none" and acodec and acodec != "none":
            best_audio_size = max(best_audio_size, sz)
        else:
            h = f.get("height")
            fps = int(f.get("fps") or 0)
            if isinstance(h, int) and h > 0:
                prev_sz, prev_fps = height_info.get(h, (0, 0))
                height_info[h] = (max(prev_sz, sz), max(prev_fps, fps))
            else:
                fid = str(f.get("format_id") or "").lower()
                fnote = str(f.get("format_note") or "").lower()
                if "hd" in fid or "hd" in fnote:
                    height_info.setdefault(720, (sz, fps))
                elif "sd" in fid or "sd" in fnote:
                    height_info.setdefault(360, (sz, fps))
                elif f.get("url") and not fallback_labels:
                    fallback_labels.append("Standard MP4")

    qualities: List[str] = ["Best Quality (MP4)"]
    for h in sorted(height_info.keys(), reverse=True):
        sz, fps = height_info[h]
        tag = ""
        if h >= 2160:
            tag = " 4K"
        elif h >= 1440:
            tag = " 2K"
        elif h >= 720:
            tag = " HD"
        fps_str = f" {fps}fps" if fps >= 48 else ""
        label = f"{h}p{fps_str}{tag} MP4"
        if sz > 0:
            est = sz + best_audio_size
            qualities.append(f"{label} (~{format_size(est)})")
        else:
            qualities.append(label)

    if best_audio_size > 0:
        qualities.append(f"Audio Only (MP3) (~{format_size(best_audio_size)})")
    else:
        qualities.append("Audio Only (MP3)")

    return VideoInfo(
        title=title,
        url=info.get("webpage_url") or url,
        duration=int(info["duration"]) if info.get("duration") is not None else None,
        uploader=info.get("uploader") or "",
        ext=info.get("ext") or "mp4",
        filesize_approx=info.get("filesize") or info.get("filesize_approx"),
        available_qualities=qualities,
    )


def _ensure_compatible_codec(path: str, task: DownloadTask, on_progress: Callable[[], None]) -> str:
    """Re-encode AV1/VP9 video (<=1080p) to H.264 so it plays in every Windows player."""
    import json
    import shutil
    import subprocess

    ffprobe = shutil.which("ffprobe")
    ffmpeg = shutil.which("ffmpeg")
    if not ffprobe or not ffmpeg or not path.lower().endswith((".mp4", ".mkv", ".webm")):
        return path
    flags = subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0
    try:
        probe = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,height", "-of", "json", path],
            capture_output=True, text=True, timeout=30, creationflags=flags,
        )
        streams = json.loads(probe.stdout or "{}").get("streams") or []
        if not streams:
            return path
        codec = (streams[0].get("codec_name") or "").lower()
        height = int(streams[0].get("height") or 0)
    except Exception:
        return path

    if codec not in {"av1", "vp9", "vp8"} or height > 1080:
        return path

    task.status = DownloadStatus.MERGING
    task.error_message = ""
    on_progress()
    out_path = str(Path(path).with_suffix("")) + ".h264.mp4"
    result = subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", path,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out_path],
        capture_output=True, text=True, creationflags=flags,
    )
    if result.returncode != 0 or not os.path.exists(out_path):
        if os.path.exists(out_path):
            os.remove(out_path)
        return path  # keep original if conversion fails

    final_path = str(Path(path).with_suffix(".mp4"))
    os.remove(path)
    os.replace(out_path, final_path)
    return final_path


def download_video_task(
    task: DownloadTask,
    cancel_event: threading.Event,
    speed_limit_kbps: int,
    on_progress: Callable[[], None],
    save_callback: Callable[[DownloadTask], None],
) -> str:
    """Download a video/audio stream via yt-dlp with pause/resume & progress."""
    import yt_dlp

    Path(task.save_dir).mkdir(parents=True, exist_ok=True)
    quality_label = task.video_format or "Best Quality (MP4)"
    base_quality = quality_label.split(" (~")[0].strip()
    is_audio = "Audio Only" in base_quality
    if is_audio:
        fmt_selector = "bestaudio/best"
    else:
        m_height = re.search(r"(\d+)p", base_quality)
        h_filter = f"[height<={int(m_height.group(1))}]" if m_height else ""
        # Prefer H.264 (avc1) + AAC so the file plays in every Windows player;
        # fall back to any codec (VP9/AV1) only when H.264 isn't offered.
        fmt_selector = (
            f"bestvideo{h_filter}[vcodec^=avc1]+bestaudio[ext=m4a]/"
            f"bestvideo{h_filter}[vcodec^=avc1]+bestaudio/"
            f"best{h_filter}[vcodec^=avc1]/"
            f"bestvideo{h_filter}[ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo{h_filter}+bestaudio/best{h_filter}/best"
        )

    base_stem = Path(task.filename).stem if task.filename else ""
    generic = (
        not base_stem
        or base_stem.startswith("download_")
        or base_stem.lower() in {"watch", "video", "reel", "reels", "index"}
        or base_stem.isdigit()
    )
    if generic:
        base_stem = "%(title).80s"
    else:
        base_stem = base_stem[:80].rstrip(". ").replace("%", "%%")
    outtmpl = os.path.join(task.save_dir, f"{base_stem}.%(ext)s")

    final_filepath: Optional[str] = None
    last_save = time.monotonic()
    completed_bytes = 0  # bytes of already-finished streams (video before audio)

    def progress_hook(d: dict) -> None:
        nonlocal final_filepath, last_save, completed_bytes
        if cancel_event.is_set():
            raise _DownloadCancelled()

        status = d.get("status")
        if status == "downloading":
            downloaded = int(d.get("downloaded_bytes") or 0)
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            speed = d.get("speed") or 0.0
            eta = d.get("eta")

            task.status = DownloadStatus.DOWNLOADING
            task.downloaded_size = completed_bytes + downloaded
            if total:
                task.total_size = completed_bytes + int(total)
            task.speed = float(speed)
            task.eta = float(eta) if eta is not None else None

            fname = d.get("filename")
            if fname:
                # Strip .part or .fXXX temp suffix for display
                clean = re.sub(r"\.f\d+(?=\.[^.]+$)", "", fname)
                clean = re.sub(r"\.part$", "", clean)
                task.filename = os.path.basename(clean)

            now = time.monotonic()
            if now - last_save >= 1.5:
                save_callback(task)
                last_save = now
            on_progress()
        elif status == "finished":
            completed_bytes += int(d.get("downloaded_bytes") or d.get("total_bytes") or 0)
            final_filepath = d.get("filename") or final_filepath
            task.status = DownloadStatus.MERGING
            task.speed = 0.0
            on_progress()

    ydl_opts = {
        "format": fmt_selector,
        "outtmpl": outtmpl,
        "noplaylist": True,
        "continuedl": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 5,
        "fragment_retries": 5,
        "extractor_retries": 3,
        "http_headers": {"Accept-Language": "en-US,en;q=0.9"},
        "progress_hooks": [progress_hook],
        "merge_output_format": None if is_audio else "mp4",
    }
    if speed_limit_kbps > 0:
        ydl_opts["ratelimit"] = speed_limit_kbps * 1024
    if is_audio:
        ydl_opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]

    candidates = _facebook_fallback_urls(task.url)
    last_exc: Optional[Exception] = None
    for candidate_url in candidates:
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(candidate_url, download=True)
                if info:
                    prepared = ydl.prepare_filename(info)
                    if is_audio:
                        mp3_path = str(Path(prepared).with_suffix(".mp3"))
                        if os.path.exists(mp3_path):
                            final_filepath = mp3_path
                    else:
                        mp4_path = str(Path(prepared).with_suffix(".mp4"))
                        if os.path.exists(mp4_path):
                            final_filepath = mp4_path
                        elif os.path.exists(prepared):
                            final_filepath = prepared
                last_exc = None
                break
        except _DownloadCancelled:
            raise
        except Exception as exc:
            if cancel_event.is_set() or isinstance(exc.__cause__, _DownloadCancelled):
                raise _DownloadCancelled() from exc
            last_exc = exc
    if last_exc is not None:
        raise last_exc

    if not final_filepath or not os.path.exists(final_filepath):
        # Fallback: look for the file matching task.filename in save_dir
        candidate = os.path.join(task.save_dir, task.filename)
        if os.path.exists(candidate):
            final_filepath = candidate
        else:
            raise RuntimeError("Video download finished, but output file was not found.")

    if not is_audio:
        final_filepath = _ensure_compatible_codec(final_filepath, task, on_progress)
    return final_filepath
