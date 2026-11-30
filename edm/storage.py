from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Iterator, List, Optional

from edm.models import (
    AppSettings,
    DownloadStatus,
    DownloadTask,
    FileCategory,
    SegmentInfo,
)


def get_app_data_dir() -> Path:
    # Store data in project-local 'data' folder for portability, or LOCALAPPDATA if needed
    local_dir = Path(__file__).resolve().parent.parent / "data"
    try:
        local_dir.mkdir(parents=True, exist_ok=True)
        return local_dir
    except OSError:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        app_dir = base / "EDM"
        app_dir.mkdir(parents=True, exist_ok=True)
        return app_dir


class StorageManager:
    """Thread-safe SQLite storage for download tasks and JSON storage for settings."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else get_app_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "edm.db"
        self.settings_path = self.data_dir / "settings.json"
        self.temp_dir = self.data_dir / "temp"
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS downloads (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    save_dir TEXT NOT NULL,
                    total_size INTEGER,
                    downloaded_size INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    category TEXT NOT NULL,
                    supports_range INTEGER NOT NULL DEFAULT 0,
                    num_segments INTEGER NOT NULL DEFAULT 8,
                    segments_json TEXT NOT NULL DEFAULT '[]',
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    completed_at REAL,
                    headers_json TEXT NOT NULL DEFAULT '{}',
                    is_video INTEGER NOT NULL DEFAULT 0,
                    video_format TEXT NOT NULL DEFAULT 'Best Quality (MP4)'
                )
                """
            )
            # Safe migration for existing databases
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(downloads)").fetchall()
            }
            if "is_video" not in cols:
                conn.execute(
                    "ALTER TABLE downloads ADD COLUMN is_video INTEGER NOT NULL DEFAULT 0"
                )
            if "video_format" not in cols:
                conn.execute(
                    "ALTER TABLE downloads ADD COLUMN video_format TEXT NOT NULL DEFAULT 'Best Quality (MP4)'"
                )
            conn.commit()

    def save_task(self, task: DownloadTask) -> None:
        segments_json = json.dumps([asdict(s) for s in task.segments])
        headers_json = json.dumps(task.headers or {})
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO downloads (
                    id, url, filename, save_dir, total_size, downloaded_size,
                    status, category, supports_range, num_segments, segments_json,
                    error_message, created_at, completed_at, headers_json,
                    is_video, video_format
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    url=excluded.url,
                    filename=excluded.filename,
                    save_dir=excluded.save_dir,
                    total_size=excluded.total_size,
                    downloaded_size=excluded.downloaded_size,
                    status=excluded.status,
                    category=excluded.category,
                    supports_range=excluded.supports_range,
                    num_segments=excluded.num_segments,
                    segments_json=excluded.segments_json,
                    error_message=excluded.error_message,
                    completed_at=excluded.completed_at,
                    headers_json=excluded.headers_json,
                    is_video=excluded.is_video,
                    video_format=excluded.video_format
                """,
                (
                    task.id,
                    task.url,
                    task.filename,
                    task.save_dir,
                    task.total_size,
                    task.downloaded_size,
                    task.status.value,
                    task.category.value,
                    1 if task.supports_range else 0,
                    task.num_segments,
                    segments_json,
                    task.error_message,
                    task.created_at,
                    task.completed_at,
                    headers_json,
                    1 if task.is_video else 0,
                    task.video_format,
                ),
            )
            conn.commit()

    def load_tasks(self) -> List[DownloadTask]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM downloads ORDER BY created_at DESC"
            ).fetchall()

        tasks: List[DownloadTask] = []
        for row in rows:
            raw_segments = json.loads(row["segments_json"] or "[]")
            segments = [SegmentInfo(**s) for s in raw_segments]
            status = DownloadStatus(row["status"])
            # Any in-flight status from a previous crash/close becomes Paused
            if status in {
                DownloadStatus.DOWNLOADING,
                DownloadStatus.PROBING,
                DownloadStatus.MERGING,
                DownloadStatus.QUEUED,
            }:
                status = DownloadStatus.PAUSED
            tasks.append(
                DownloadTask(
                    id=row["id"],
                    url=row["url"],
                    filename=row["filename"],
                    save_dir=row["save_dir"],
                    total_size=row["total_size"],
                    downloaded_size=row["downloaded_size"],
                    status=status,
                    category=FileCategory(row["category"]),
                    supports_range=bool(row["supports_range"]),
                    num_segments=row["num_segments"],
                    segments=segments,
                    error_message=row["error_message"] or "",
                    created_at=row["created_at"],
                    completed_at=row["completed_at"],
                    headers=json.loads(row["headers_json"] or "{}"),
                    is_video=bool(row["is_video"]) if "is_video" in row.keys() else False,
                    video_format=row["video_format"] if "video_format" in row.keys() else "Best Quality (MP4)",
                )
            )
        return tasks

    def delete_task(self, task_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM downloads WHERE id = ?", (task_id,))
            conn.commit()

    def load_settings(self) -> AppSettings:
        if not self.settings_path.exists():
            settings = AppSettings()
            self.save_settings(settings)
            return settings
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return AppSettings(**{
                k: v for k, v in data.items() if k in AppSettings.__dataclass_fields__
            })
        except Exception:
            return AppSettings()

    def save_settings(self, settings: AppSettings) -> None:
        self.settings_path.write_text(
            json.dumps(asdict(settings), indent=2), encoding="utf-8"
        )
