import hashlib
import http.server
import os
import socketserver
import tempfile
import threading
import time
import unittest
from pathlib import Path

from edm.engine import DownloadManager, probe_url
from edm.models import AppSettings, DownloadStatus
from edm.storage import StorageManager


PAYLOAD_1MB = os.urandom(1024 * 1024)
PAYLOAD_HASH = hashlib.sha256(PAYLOAD_1MB).hexdigest()


class RangeTestHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_HEAD(self):
        if self.path == "/file.bin":
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD_1MB)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Disposition", 'attachment; filename="test_payload.bin"')
            self.end_headers()
        elif self.path == "/norange.bin":
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD_1MB)))
            self.end_headers()
        elif self.path == "/download?id=123":
            self.send_response(200)
            self.send_header("Content-Length", "16")
            self.send_header("Content-Disposition", 'attachment; filename="report.pdf"')
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
        elif self.path == "/print_admit.php":
            self.send_response(200)
            self.send_header("Content-Length", "16")
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        if self.path == "/file.bin":
            range_hdr = self.headers.get("Range")
            if range_hdr and range_hdr.startswith("bytes="):
                spec = range_hdr.replace("bytes=", "").split(",")[0]
                start_s, end_s = spec.split("-")
                start = int(start_s) if start_s else 0
                end = int(end_s) if end_s else len(PAYLOAD_1MB) - 1
                end = min(end, len(PAYLOAD_1MB) - 1)
                chunk = PAYLOAD_1MB[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(PAYLOAD_1MB)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self._write_throttled(chunk)
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(PAYLOAD_1MB)))
                self.end_headers()
                self._write_throttled(PAYLOAD_1MB)
        elif self.path == "/norange.bin":
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD_1MB)))
            self.end_headers()
            self._write_throttled(PAYLOAD_1MB)
        elif self.path in {"/download?id=123", "/print_admit.php"}:
            pdf_bytes = b"%PDF-1.4\n1 0 obj"
            self.send_response(200)
            self.send_header("Content-Length", str(len(pdf_bytes)))
            self.send_header("Content-Type", "application/pdf")
            if self.path == "/download?id=123":
                self.send_header("Content-Disposition", 'attachment; filename="report.pdf"')
            self.end_headers()
            self.wfile.write(pdf_bytes)
        else:
            self.send_response(404)
            self.end_headers()

    def _write_throttled(self, data: bytes):
        step = 32 * 1024
        for i in range(0, len(data), step):
            try:
                self.wfile.write(data[i : i + step])
                self.wfile.flush()
            except BrokenPipeError:
                break
            time.sleep(0.005)


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class TestEDM(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadedHTTPServer(("127.0.0.1", 0), RangeTestHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _wait_for_status(self, task, target_statuses, timeout=15.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if task.status in target_statuses:
                return
            time.sleep(0.05)
        self.fail(f"Timed out waiting for {target_statuses}, got {task.status} ({task.error_message})")

    def test_probe_url(self):
        _, fname, size, supports_range = probe_url(f"{self.base_url}/file.bin")
        self.assertEqual(fname, "test_payload.bin")
        self.assertEqual(size, len(PAYLOAD_1MB))
        self.assertTrue(supports_range)

    def test_multi_segment_download_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = StorageManager(Path(tmp) / "data")
            save_dir = Path(tmp) / "downloads"
            mgr = DownloadManager(storage=storage)
            mgr.update_settings(AppSettings(default_save_dir=str(save_dir), default_segments=8, organize_by_category=False))
            try:
                task = mgr.add_download(f"{self.base_url}/file.bin", num_segments=8)
                self._wait_for_status(task, {DownloadStatus.COMPLETED, DownloadStatus.ERROR})

                self.assertEqual(task.status, DownloadStatus.COMPLETED, task.error_message)
                self.assertEqual(len(task.segments), 8)
                downloaded = Path(task.filepath).read_bytes()
                self.assertEqual(hashlib.sha256(downloaded).hexdigest(), PAYLOAD_HASH)
            finally:
                mgr.shutdown()

    def test_pause_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = StorageManager(Path(tmp) / "data")
            save_dir = Path(tmp) / "downloads"
            mgr = DownloadManager(storage=storage)
            mgr.update_settings(
                AppSettings(
                    default_save_dir=str(save_dir),
                    default_segments=4,
                    speed_limit_kbps=300,
                    organize_by_category=False,
                )
            )
            try:
                task = mgr.add_download(f"{self.base_url}/file.bin", num_segments=4)
                deadline = time.time() + 10.0
                while time.time() < deadline and task.downloaded_size < 64 * 1024:
                    time.sleep(0.02)
                mgr.pause_task(task.id)
                self.assertEqual(task.status, DownloadStatus.PAUSED)
                paused_bytes = task.downloaded_size
                self.assertGreater(paused_bytes, 0)
                self.assertLess(paused_bytes, len(PAYLOAD_1MB))

                # Remove speed limit and resume to completion
                mgr.update_settings(
                    AppSettings(
                        default_save_dir=str(save_dir),
                        default_segments=4,
                        speed_limit_kbps=0,
                        organize_by_category=False,
                    )
                )
                mgr.resume_task(task.id)
                self._wait_for_status(task, {DownloadStatus.COMPLETED, DownloadStatus.ERROR})
                self.assertEqual(task.status, DownloadStatus.COMPLETED, task.error_message)
                downloaded = Path(task.filepath).read_bytes()
                self.assertEqual(hashlib.sha256(downloaded).hexdigest(), PAYLOAD_HASH)
            finally:
                mgr.shutdown()

    def test_single_stream_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = StorageManager(Path(tmp) / "data")
            save_dir = Path(tmp) / "downloads"
            mgr = DownloadManager(storage=storage)
            mgr.update_settings(AppSettings(default_save_dir=str(save_dir), default_segments=8, organize_by_category=False))
            try:
                task = mgr.add_download(f"{self.base_url}/norange.bin")
                self._wait_for_status(task, {DownloadStatus.COMPLETED, DownloadStatus.ERROR})
                self.assertEqual(task.status, DownloadStatus.COMPLETED, task.error_message)
                self.assertEqual(len(task.segments), 1)
                downloaded = Path(task.filepath).read_bytes()
                self.assertEqual(hashlib.sha256(downloaded).hexdigest(), PAYLOAD_HASH)
            finally:
                mgr.shutdown()

    def test_gui_smoke(self):
        from edm.gui import EDMApp

        with tempfile.TemporaryDirectory() as tmp:
            storage = StorageManager(Path(tmp) / "gui_data")
            app = EDMApp(storage=storage, enable_tray=False)
            app.update()
            app._quit_app()

    def test_video_site_detection(self):
        from edm.video import QUALITY_PRESETS, is_video_site_url

        self.assertTrue(is_video_site_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_video_site_url("https://youtu.be/dQw4w9WgXcQ"))
        self.assertTrue(is_video_site_url("https://www.facebook.com/watch/?v=123456"))
        self.assertTrue(is_video_site_url("https://fb.watch/abc123/"))
        self.assertTrue(is_video_site_url("https://www.instagram.com/reel/abc/"))
        self.assertTrue(is_video_site_url("https://www.tiktok.com/@user/video/123"))
        self.assertFalse(is_video_site_url("https://example.com/archive.zip"))
        self.assertIn("1080p HD", QUALITY_PRESETS)
        self.assertIn("Audio Only (MP3)", QUALITY_PRESETS)

    def test_pdf_extension_and_gdrive_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = StorageManager(Path(tmp) / "data")
            save_dir = Path(tmp) / "downloads"
            mgr = DownloadManager(storage=storage)
            mgr.update_settings(
                AppSettings(default_save_dir=str(save_dir), organize_by_category=False)
            )
            try:
                t1 = mgr.add_download(f"{self.base_url}/download?id=123")
                self._wait_for_status(t1, {DownloadStatus.COMPLETED, DownloadStatus.ERROR})
                self.assertEqual(t1.status, DownloadStatus.COMPLETED, t1.error_message)
                self.assertEqual(t1.filename, "report.pdf")

                t2 = mgr.add_download(f"{self.base_url}/print_admit.php")
                self._wait_for_status(t2, {DownloadStatus.COMPLETED, DownloadStatus.ERROR})
                self.assertEqual(t2.status, DownloadStatus.COMPLETED, t2.error_message)
                self.assertEqual(t2.filename, "print_admit.pdf")
            finally:
                mgr.shutdown()

    def test_extension_bridge(self):
        import requests as req
        from edm.bridge import ExtensionBridge

        with tempfile.TemporaryDirectory() as tmp:
            storage = StorageManager(Path(tmp) / "data")
            save_dir = Path(tmp) / "downloads"
            mgr = DownloadManager(storage=storage)
            mgr.update_settings(
                AppSettings(default_save_dir=str(save_dir), default_segments=4, organize_by_category=False)
            )
            bridge = ExtensionBridge(manager=mgr, port=49159)
            bridge.start()
            try:
                ping = req.get("http://127.0.0.1:49159/ping", timeout=3)
                self.assertEqual(ping.status_code, 200)
                self.assertEqual(ping.json()["app"], "EDM")

                resp = req.post(
                    "http://127.0.0.1:49159/download",
                    json={"url": f"{self.base_url}/file.bin", "auto_start": True},
                    timeout=3,
                )
                self.assertEqual(resp.status_code, 200)
                task_id = resp.json()["task_id"]
                task = mgr.tasks[task_id]
                self._wait_for_status(task, {DownloadStatus.COMPLETED, DownloadStatus.ERROR})
                self.assertEqual(task.status, DownloadStatus.COMPLETED, task.error_message)
                downloaded = Path(task.filepath).read_bytes()
                self.assertEqual(hashlib.sha256(downloaded).hexdigest(), PAYLOAD_HASH)
            finally:
                bridge.stop()
                mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
