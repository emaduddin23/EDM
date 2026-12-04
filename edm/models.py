from __future__ import annotations

import os
import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List, Optional


class DownloadStatus(str, Enum):
    QUEUED = "Queued"
    PROBING = "Connecting"
    DOWNLOADING = "Downloading"
    PAUSED = "Paused"
    MERGING = "Merging"
    COMPLETED = "Completed"
    ERROR = "Error"


class FileCategory(str, Enum):
    ALL = "All Downloads"
    COMPRESSED = "Compressed"
    DOCUMENTS = "Documents"
    MUSIC = "Music"
    PROGRAMS = "Programs"
    VIDEO = "Video"
    OTHER = "Other"


CATEGORY_EXTENSIONS = {
    FileCategory.COMPRESSED: {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"},
    FileCategory.DOCUMENTS: {
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".txt", ".csv", ".md", ".rtf", ".epub",
    },
    FileCategory.MUSIC: {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus"},
    FileCategory.PROGRAMS: {".exe", ".msi", ".bat", ".cmd", ".ps1", ".apk", ".dmg", ".deb", ".appimage"},
    FileCategory.VIDEO: {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".ts"},
}


def detect_category(filename: str) -> FileCategory:
    ext = Path(filename).suffix.lower()
    for category, extensions in CATEGORY_EXTENSIONS.items():
        if ext in extensions:
            return category
    return FileCategory.OTHER


def sanitize_filename(name: str, max_len: int = 100) -> str:
    name = name.strip().strip('"').strip("'")
    name = os.path.basename(name)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    p = Path(name)
    stem = p.stem.rstrip(". ")
    ext = p.suffix
    if len(stem) > max_len:
        stem = stem[:max_len].rstrip(". ")
    cleaned = f"{stem}{ext}".strip()
    return cleaned or f"download_{int(time.time())}"


def format_size(num_bytes: Optional[int]) -> str:
    if num_bytes is None or num_bytes < 0:
        return "Unknown"
    if num_bytes == 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(num_bytes)
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{num_bytes} B"


def format_speed(bytes_per_sec: float) -> str:
    if bytes_per_sec <= 0:
        return "0 B/s"
    return f"{format_size(int(bytes_per_sec))}/s"


def format_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return "--"
    sec = int(seconds)
    if sec < 60:
        return f"{sec}s"
    minutes, sec = divmod(sec, 60)
    if minutes < 60:
        return f"{minutes}m {sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


@dataclass
class SegmentInfo:
    index: int
    start_byte: int
    end_byte: int  # inclusive; -1 if unknown total size
    downloaded: int = 0
    done: bool = False

    @property
    def total_bytes(self) -> int:
        if self.end_byte < self.start_byte:
            return 0
        return self.end_byte - self.start_byte + 1

    @property
    def progress(self) -> float:
        total = self.total_bytes
        if total <= 0:
            return 100.0 if self.done else 0.0
        return min(100.0, (self.downloaded / total) * 100.0)


@dataclass
class DownloadTask:
    url: str
    filename: str
    save_dir: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    total_size: Optional[int] = None
    downloaded_size: int = 0
    status: DownloadStatus = DownloadStatus.QUEUED
    category: FileCategory = FileCategory.OTHER
    supports_range: bool = False
    num_segments: int = 8
    segments: List[SegmentInfo] = field(default_factory=list)
    speed: float = 0.0
    eta: Optional[float] = None
    error_message: str = ""
    created_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None
    headers: dict = field(default_factory=dict)
    is_video: bool = False
    video_format: str = "Best Quality (MP4)"

    @property
    def filepath(self) -> str:
        return os.path.join(self.save_dir, self.filename)

    @property
    def progress(self) -> float:
        if self.status == DownloadStatus.COMPLETED:
            return 100.0
        if self.total_size and self.total_size > 0:
            return min(100.0, (self.downloaded_size / self.total_size) * 100.0)
        return 0.0


@dataclass
class AppSettings:
    default_save_dir: str = field(
        default_factory=lambda: str(Path.home() / "Downloads" / "EDM")
    )
    default_segments: int = 8
    max_concurrent_downloads: int = 3
    speed_limit_kbps: int = 0  # 0 = unlimited
    clipboard_monitor: bool = False
    organize_by_category: bool = True
    minimize_to_tray: bool = True
    start_with_windows: bool = True
    show_complete_dialog: bool = True
    user_agent: str = "EDM/1.0 (Emad Download Manager)"
