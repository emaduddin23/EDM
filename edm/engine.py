from __future__ import annotations

import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

import requests

from edm.models import (
    AppSettings,
    DownloadStatus,
    DownloadTask,
    FileCategory,
    SegmentInfo,
    detect_category,
    sanitize_filename,
)
from edm.storage import StorageManager

CHUNK_SIZE = 64 * 1024  # 64 KB
MIN_SEGMENT_SIZE = 64 * 1024  # Don't split files smaller than 64 KB
MAX_RETRIES = 3


class RateLimiter:
    """Thread-safe token-bucket rate limiter (0 = unlimited)."""

    def __init__(self, kbps: int = 0) -> None:
        self._lock = threading.Lock()
        self.kbps = kbps
        self._tokens = 0.0
        self._last_time = time.monotonic()

    def set_limit(self, kbps: int) -> None:
        with self._lock:
            self.kbps = max(0, int(kbps))
            self._tokens = 0.0
            self._last_time = time.monotonic()

    def consume(self, num_bytes: int, cancel_event: threading.Event) -> None:
        if self.kbps <= 0 or num_bytes <= 0:
            return
        rate_bps = self.kbps * 1024.0
        while not cancel_event.is_set():
            with self._lock:
                if self.kbps <= 0:
                    return
                rate_bps = self.kbps * 1024.0
                now = time.monotonic()
                elapsed = now - self._last_time
                self._last_time = now
                self._tokens = min(rate_bps, self._tokens + elapsed * rate_bps)
                if self._tokens >= num_bytes:
                    self._tokens -= num_bytes
                    return
                needed = (num_bytes - self._tokens) / rate_bps
            time.sleep(min(needed, 0.1))


def _parse_content_disposition(header_val: Optional[str]) -> Optional[str]:
    if not header_val:
        return None
    # RFC 5987 filename*=UTF-8''...
    match_ext = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", header_val, re.IGNORECASE)
    if match_ext:
        return sanitize_filename(unquote(match_ext.group(1)))
    match_std = re.search(r'filename\s*=\s*"([^"]+)"', header_val, re.IGNORECASE)
    if match_std:
        return sanitize_filename(match_std.group(1))
    match_unquoted = re.search(r"filename\s*=\s*([^;\s]+)", header_val, re.IGNORECASE)
    if match_unquoted:
        return sanitize_filename(match_unquoted.group(1))
    return None


_SCRIPT_EXTS = {".php", ".asp", ".aspx", ".jsp", ".cgi", ".ashx", ".do", ".action"}

_MIME_TO_EXT = {
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/x-rar-compressed": ".rar",
    "application/vnd.rar": ".rar",
    "application/x-7z-compressed": ".7z",
    "application/gzip": ".gz",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.android.package-archive": ".apk",
    "application/x-msdownload": ".exe",
    "application/x-msi": ".msi",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/mp4": ".m4a",
}


def _apply_mime_extension(filename: str, content_type: Optional[str]) -> str:
    if not content_type:
        return filename
    mime = content_type.split(";")[0].strip().lower()
    ext = _MIME_TO_EXT.get(mime)
    if not ext:
        return filename
    p = Path(filename)
    cur_ext = p.suffix.lower()
    if not cur_ext or cur_ext in _SCRIPT_EXTS:
        stem = p.stem if cur_ext in _SCRIPT_EXTS else filename
        return sanitize_filename(f"{stem}{ext}")
    return filename


def _needs_probed_name(filename: str) -> bool:
    if not filename:
        return True
    p = Path(filename)
    cur_ext = p.suffix.lower()
    stem_lower = p.stem.lower()
    return (
        stem_lower == "download"
        or stem_lower.startswith("download_")
        or not cur_ext
        or cur_ext in _SCRIPT_EXTS
    )


def _filename_from_url(url: str) -> str:
    parsed = urlparse(url)
    path = unquote(parsed.path)
    name = os.path.basename(path)
    if not name or name in {"/", "."}:
        return f"download_{int(time.time())}"
    return sanitize_filename(name)


def probe_url(
    url: str,
    user_agent: str = "EDM/1.0",
    extra_headers: Optional[dict] = None,
    timeout: int = 15,
) -> Tuple[str, str, Optional[int], bool]:
    """
    Probe a URL for final URL, filename, total size in bytes, and range support.
    Returns (final_url, filename, total_size, supports_range).
    """
    headers = {"User-Agent": user_agent}
    if extra_headers:
        headers.update(extra_headers)

    final_url = url
    filename: Optional[str] = None
    content_type: Optional[str] = None
    total_size: Optional[int] = None
    supports_range = False

    session = requests.Session()
    try:
        resp = session.head(url, headers=headers, allow_redirects=True, timeout=timeout)
        final_url = resp.url or url
        if resp.status_code < 400:
            filename = _parse_content_disposition(resp.headers.get("Content-Disposition"))
            content_type = resp.headers.get("Content-Type")
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit():
                total_size = int(cl)
            ar = resp.headers.get("Accept-Ranges", "").lower()
            if "bytes" in ar:
                supports_range = True
    except requests.RequestException:
        pass

    # Fallback / verification using Range: bytes=0-0 if needed
    if total_size is None or not supports_range or not filename:
        try:
            range_headers = dict(headers)
            range_headers["Range"] = "bytes=0-0"
            with session.get(
                url,
                headers=range_headers,
                allow_redirects=True,
                stream=True,
                timeout=timeout,
            ) as resp:
                final_url = resp.url or final_url
                if not filename:
                    filename = _parse_content_disposition(
                        resp.headers.get("Content-Disposition")
                    )
                if not content_type:
                    content_type = resp.headers.get("Content-Type")
                if resp.status_code == 206:
                    supports_range = True
                    cr = resp.headers.get("Content-Range", "")
                    m = re.search(r"/(\d+)$", cr)
                    if m:
                        total_size = int(m.group(1))
                elif resp.status_code == 200 and total_size is None:
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        total_size = int(cl)
        except requests.RequestException:
            pass
    session.close()

    if not filename:
        filename = _filename_from_url(final_url)
    filename = _apply_mime_extension(filename, content_type)

    return final_url, filename, total_size, supports_range


class DownloadManager:
    """Coordinates multi-segment downloads, pause/resume, queue, and persistence."""

    def __init__(
        self,
        storage: Optional[StorageManager] = None,
        on_update: Optional[Callable[[], None]] = None,
    ) -> None:
        self.storage = storage or StorageManager()
        self.settings: AppSettings = self.storage.load_settings()
        self.on_update = on_update

        self._lock = threading.RLock()
        self.tasks: Dict[str, DownloadTask] = {}
        self._cancel_events: Dict[str, threading.Event] = {}
        self._active_threads: Dict[str, threading.Thread] = {}
        self.rate_limiter = RateLimiter(self.settings.speed_limit_kbps)

        for task in self.storage.load_tasks():
            self.tasks[task.id] = task

    def _notify(self) -> None:
        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

    def update_settings(self, new_settings: AppSettings) -> None:
        with self._lock:
            self.settings = new_settings
            self.storage.save_settings(new_settings)
            self.rate_limiter.set_limit(new_settings.speed_limit_kbps)
        self._schedule_queue()

    def get_all_tasks(self) -> List[DownloadTask]:
        with self._lock:
            return sorted(self.tasks.values(), key=lambda t: t.created_at, reverse=True)

    def resolve_save_dir(self, base_dir: Optional[str], category: FileCategory) -> str:
        root = Path(base_dir or self.settings.default_save_dir)
        if self.settings.organize_by_category and not base_dir:
            root = root / category.value
        root.mkdir(parents=True, exist_ok=True)
        return str(root)

    def add_download(
        self,
        url: str,
        filename: Optional[str] = None,
        save_dir: Optional[str] = None,
        num_segments: Optional[int] = None,
        total_size: Optional[int] = None,
        supports_range: Optional[bool] = None,
        start_immediately: bool = True,
        headers: Optional[dict] = None,
        is_video: Optional[bool] = None,
        video_format: str = "Best Quality (MP4)",
    ) -> DownloadTask:
        from edm.video import is_video_site_url

        url = url.strip()
        video_mode = is_video_site_url(url) if is_video is None else bool(is_video)

        if not filename:
            filename = _filename_from_url(url)
        else:
            filename = sanitize_filename(filename)

        if video_mode:
            category = FileCategory.MUSIC if "Audio Only" in video_format else FileCategory.VIDEO
        else:
            category = detect_category(filename)
        resolved_dir = self.resolve_save_dir(save_dir, category)

        task = DownloadTask(
            url=url,
            filename=filename,
            save_dir=resolved_dir,
            total_size=total_size,
            status=DownloadStatus.QUEUED if start_immediately else DownloadStatus.PAUSED,
            category=category,
            supports_range=bool(supports_range) if supports_range is not None else False,
            num_segments=max(1, min(16, num_segments or self.settings.default_segments)),
            headers=headers or {},
            is_video=video_mode,
            video_format=video_format,
        )

        with self._lock:
            self.tasks[task.id] = task
            self.storage.save_task(task)

        self._notify()
        if start_immediately:
            self._schedule_queue()
        return task

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
            threads = list(self._active_threads.values())
        for t in threads:
            t.join(timeout=timeout)

    def _active_count(self) -> int:
        return sum(
            1
            for t in self.tasks.values()
            if t.status
            in {DownloadStatus.PROBING, DownloadStatus.DOWNLOADING, DownloadStatus.MERGING}
        )

    def _schedule_queue(self) -> None:
        with self._lock:
            max_conc = max(1, self.settings.max_concurrent_downloads)
            queued = sorted(
                (t for t in self.tasks.values() if t.status == DownloadStatus.QUEUED),
                key=lambda t: t.created_at,
            )
            for task in queued:
                if self._active_count() >= max_conc:
                    break
                self._launch_worker(task)

    def _launch_worker(self, task: DownloadTask) -> None:
        cancel_event = threading.Event()
        self._cancel_events[task.id] = cancel_event
        task.status = DownloadStatus.PROBING
        task.error_message = ""
        self.storage.save_task(task)
        t = threading.Thread(
            target=self._run_download, args=(task.id, cancel_event), daemon=True
        )
        self._active_threads[task.id] = t
        t.start()
        self._notify()

    def pause_task(self, task_id: str) -> None:
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return
            if task.status in {
                DownloadStatus.PROBING,
                DownloadStatus.DOWNLOADING,
                DownloadStatus.QUEUED,
            }:
                ev = self._cancel_events.get(task_id)
                if ev:
                    ev.set()
                task.status = DownloadStatus.PAUSED
                task.speed = 0.0
                task.eta = None
                self.storage.save_task(task)
        self._notify()
        self._schedule_queue()

    def resume_task(self, task_id: str) -> None:
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return
            if task.status in {DownloadStatus.PAUSED, DownloadStatus.ERROR}:
                task.status = DownloadStatus.QUEUED
                task.error_message = ""
                self.storage.save_task(task)
        self._notify()
        self._schedule_queue()

    def pause_all(self) -> None:
        with self._lock:
            ids = list(self.tasks.keys())
        for tid in ids:
            self.pause_task(tid)

    def start_all(self) -> None:
        with self._lock:
            for task in self.tasks.values():
                if task.status in {DownloadStatus.PAUSED, DownloadStatus.ERROR}:
                    task.status = DownloadStatus.QUEUED
                    task.error_message = ""
                    self.storage.save_task(task)
        self._notify()
        self._schedule_queue()

    def delete_task(self, task_id: str, delete_file: bool = False) -> None:
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return
            ev = self._cancel_events.get(task_id)
            if ev:
                ev.set()
            self.tasks.pop(task_id, None)
            self.storage.delete_task(task_id)

        temp_dir = self.storage.temp_dir / task_id
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)

        if delete_file and os.path.exists(task.filepath):
            try:
                os.remove(task.filepath)
            except OSError:
                pass
        self._notify()
        self._schedule_queue()

    def clear_completed(self) -> None:
        with self._lock:
            completed_ids = [
                tid
                for tid, t in self.tasks.items()
                if t.status == DownloadStatus.COMPLETED
            ]
        for tid in completed_ids:
            self.delete_task(tid, delete_file=False)

    def _task_temp_dir(self, task_id: str) -> Path:
        p = self.storage.temp_dir / task_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _build_segments(self, task: DownloadTask) -> List[SegmentInfo]:
        if (
            not task.supports_range
            or not task.total_size
            or task.total_size < MIN_SEGMENT_SIZE
            or task.num_segments <= 1
        ):
            end = (task.total_size - 1) if task.total_size else -1
            return [SegmentInfo(index=0, start_byte=0, end_byte=end)]

        n = min(task.num_segments, max(1, task.total_size // MIN_SEGMENT_SIZE))
        part_size = task.total_size // n
        segments: List[SegmentInfo] = []
        for i in range(n):
            start = i * part_size
            end = (task.total_size - 1) if i == n - 1 else (start + part_size - 1)
            segments.append(SegmentInfo(index=i, start_byte=start, end_byte=end))
        return segments

    def _unique_filepath(self, save_dir: str, filename: str) -> str:
        Path(save_dir).mkdir(parents=True, exist_ok=True)
        candidate = Path(save_dir) / filename
        if not candidate.exists():
            return str(candidate)
        stem = candidate.stem
        suffix = candidate.suffix
        counter = 1
        while True:
            alt = Path(save_dir) / f"{stem} ({counter}){suffix}"
            if not alt.exists():
                return str(alt)
            counter += 1

    def _run_download(self, task_id: str, cancel_event: threading.Event) -> None:
        task = self.tasks.get(task_id)
        if not task:
            return

        if task.is_video:
            self._run_video_download(task, cancel_event)
            return

        try:
            # Probe if we haven't created segments yet
            if not task.segments:
                final_url, probed_name, total_size, supports_range = probe_url(
                    task.url,
                    user_agent=self.settings.user_agent,
                    extra_headers=task.headers,
                )
                if cancel_event.is_set():
                    return
                with self._lock:
                    task.url = final_url
                    if _needs_probed_name(task.filename):
                        old_cat = task.category
                        task.filename = probed_name
                        task.category = detect_category(task.filename)
                        if (
                            self.settings.organize_by_category
                            and task.category != old_cat
                            and task.save_dir == self.resolve_save_dir(None, old_cat)
                        ):
                            task.save_dir = self.resolve_save_dir(None, task.category)
                    task.total_size = total_size
                    task.supports_range = supports_range
                    task.segments = self._build_segments(task)
                    self.storage.save_task(task)
            else:
                # Sync existing segment sizes from disk before resuming
                temp_dir = self._task_temp_dir(task.id)
                for seg in task.segments:
                    part_path = temp_dir / f"seg_{seg.index}.part"
                    if part_path.exists():
                        actual = part_path.stat().st_size
                        if seg.total_bytes > 0 and actual >= seg.total_bytes:
                            seg.downloaded = seg.total_bytes
                            seg.done = True
                        else:
                            seg.downloaded = actual
                            seg.done = False
                    else:
                        seg.downloaded = 0
                        seg.done = False

            if cancel_event.is_set():
                return

            with self._lock:
                task.status = DownloadStatus.DOWNLOADING
                task.downloaded_size = sum(s.downloaded for s in task.segments)
                self.storage.save_task(task)
            self._notify()

            temp_dir = self._task_temp_dir(task.id)
            speed_lock = threading.Lock()
            bytes_since_tick = 0
            last_tick = time.monotonic()
            stop_monitor = threading.Event()

            def add_bytes(n: int) -> None:
                nonlocal bytes_since_tick
                with speed_lock:
                    bytes_since_tick += n

            def monitor_loop() -> None:
                nonlocal bytes_since_tick, last_tick
                ema_speed = 0.0
                last_save = time.monotonic()
                while not stop_monitor.is_set() and not cancel_event.is_set():
                    time.sleep(0.25)
                    now = time.monotonic()
                    dt = max(0.05, now - last_tick)
                    with speed_lock:
                        delta = bytes_since_tick
                        bytes_since_tick = 0
                    last_tick = now
                    inst_speed = delta / dt
                    ema_speed = inst_speed if ema_speed == 0 else (0.4 * inst_speed + 0.6 * ema_speed)

                    with self._lock:
                        task.downloaded_size = sum(s.downloaded for s in task.segments)
                        task.speed = ema_speed
                        if task.total_size and ema_speed > 0:
                            remaining = max(0, task.total_size - task.downloaded_size)
                            task.eta = remaining / ema_speed
                        else:
                            task.eta = None
                        if now - last_save >= 1.5:
                            self.storage.save_task(task)
                            last_save = now
                    self._notify()

            monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
            monitor_thread.start()

            pending_segments = [s for s in task.segments if not s.done]
            errors: List[str] = []

            if pending_segments:
                with ThreadPoolExecutor(max_workers=len(pending_segments)) as pool:
                    futures = {
                        pool.submit(
                            self._download_segment,
                            task,
                            seg,
                            temp_dir,
                            cancel_event,
                            add_bytes,
                        ): seg
                        for seg in pending_segments
                    }
                    for fut in as_completed(futures):
                        try:
                            fut.result()
                        except Exception as exc:
                            errors.append(str(exc))
                            cancel_event.set()

            stop_monitor.set()
            monitor_thread.join(timeout=1.0)

            if cancel_event.is_set():
                with self._lock:
                    task.downloaded_size = sum(s.downloaded for s in task.segments)
                    task.speed = 0.0
                    task.eta = None
                    if errors and task.status != DownloadStatus.PAUSED:
                        task.status = DownloadStatus.ERROR
                        task.error_message = errors[0]
                    self.storage.save_task(task)
                self._notify()
                return

            if errors:
                raise RuntimeError(errors[0])

            # Merge segments into final file
            with self._lock:
                task.status = DownloadStatus.MERGING
                task.speed = 0.0
                task.eta = 0.0
                self.storage.save_task(task)
            self._notify()

            final_path = self._unique_filepath(task.save_dir, task.filename)
            with open(final_path, "wb") as out_f:
                for seg in sorted(task.segments, key=lambda s: s.index):
                    part_path = temp_dir / f"seg_{seg.index}.part"
                    with open(part_path, "rb") as in_f:
                        shutil.copyfileobj(in_f, out_f, length=1024 * 1024)

            shutil.rmtree(temp_dir, ignore_errors=True)

            # Magic-byte safety net for PDFs saved without .pdf extension
            try:
                p_final = Path(final_path)
                if p_final.suffix.lower() != ".pdf" and (
                    not p_final.suffix or p_final.suffix.lower() in _SCRIPT_EXTS
                ):
                    with open(final_path, "rb") as chk:
                        magic = chk.read(5)
                    if magic == b"%PDF-":
                        stem = p_final.stem if p_final.suffix.lower() in _SCRIPT_EXTS else p_final.name
                        pdf_path = self._unique_filepath(task.save_dir, f"{stem}.pdf")
                        os.replace(final_path, pdf_path)
                        final_path = pdf_path
            except OSError:
                pass

            actual_size = os.path.getsize(final_path)
            with self._lock:
                task.filename = os.path.basename(final_path)
                task.total_size = actual_size
                task.downloaded_size = actual_size
                task.status = DownloadStatus.COMPLETED
                task.completed_at = time.time()
                task.speed = 0.0
                task.eta = 0.0
                self.storage.save_task(task)
            self._notify()

        except Exception as exc:
            if not cancel_event.is_set():
                with self._lock:
                    task.status = DownloadStatus.ERROR
                    task.error_message = str(exc)
                    task.speed = 0.0
                    task.eta = None
                    self.storage.save_task(task)
                self._notify()
        finally:
            self._active_threads.pop(task_id, None)
            self._cancel_events.pop(task_id, None)
            self._schedule_queue()

    def _run_video_download(
        self, task: DownloadTask, cancel_event: threading.Event
    ) -> None:
        from edm.video import _DownloadCancelled, download_video_task

        try:
            final_path = download_video_task(
                task=task,
                cancel_event=cancel_event,
                speed_limit_kbps=self.settings.speed_limit_kbps,
                on_progress=self._notify,
                save_callback=self.storage.save_task,
            )
            actual_size = os.path.getsize(final_path)
            with self._lock:
                task.filename = os.path.basename(final_path)
                task.total_size = actual_size
                task.downloaded_size = actual_size
                task.status = DownloadStatus.COMPLETED
                task.completed_at = time.time()
                task.speed = 0.0
                task.eta = 0.0
                self.storage.save_task(task)
            self._notify()
        except _DownloadCancelled:
            with self._lock:
                task.speed = 0.0
                task.eta = None
                if task.status != DownloadStatus.PAUSED:
                    task.status = DownloadStatus.PAUSED
                self.storage.save_task(task)
            self._notify()
        except Exception as exc:
            if not cancel_event.is_set():
                with self._lock:
                    task.status = DownloadStatus.ERROR
                    task.error_message = str(exc)
                    task.speed = 0.0
                    task.eta = None
                    self.storage.save_task(task)
                self._notify()
        finally:
            self._active_threads.pop(task.id, None)
            self._cancel_events.pop(task.id, None)
            self._schedule_queue()

    def _download_segment(
        self,
        task: DownloadTask,
        seg: SegmentInfo,
        temp_dir: Path,
        cancel_event: threading.Event,
        add_bytes: Callable[[int], None],
    ) -> None:
        part_path = temp_dir / f"seg_{seg.index}.part"
        attempt = 0

        while not cancel_event.is_set():
            try:
                existing = part_path.stat().st_size if part_path.exists() else 0
                seg.downloaded = existing

                if seg.end_byte >= 0 and existing >= seg.total_bytes:
                    seg.done = True
                    return

                headers = {"User-Agent": self.settings.user_agent}
                if task.headers:
                    headers.update(task.headers)

                req_start = seg.start_byte + existing
                use_range = task.supports_range and seg.end_byte >= 0
                if use_range:
                    headers["Range"] = f"bytes={req_start}-{seg.end_byte}"

                mode = "ab" if (use_range and existing > 0) else "wb"
                if mode == "wb" and existing > 0 and not use_range:
                    seg.downloaded = 0

                with requests.get(
                    task.url,
                    headers=headers,
                    stream=True,
                    timeout=20,
                    allow_redirects=True,
                ) as resp:
                    if resp.status_code >= 400:
                        raise RuntimeError(f"HTTP {resp.status_code} {resp.reason}")

                    # If server ignored Range and sent 200 OK, reset file to 0
                    if use_range and resp.status_code == 200 and existing > 0:
                        mode = "wb"
                        seg.downloaded = 0

                    with open(part_path, mode) as f:
                        for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                            if cancel_event.is_set():
                                return
                            if not chunk:
                                continue
                            self.rate_limiter.consume(len(chunk), cancel_event)
                            if cancel_event.is_set():
                                return
                            f.write(chunk)
                            seg.downloaded += len(chunk)
                            add_bytes(len(chunk))

                seg.done = True
                return
            except Exception as exc:
                attempt += 1
                if cancel_event.is_set() or attempt > MAX_RETRIES:
                    raise RuntimeError(f"Segment {seg.index} failed: {exc}") from exc
                time.sleep(min(2 ** attempt, 5))
