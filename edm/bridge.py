from __future__ import annotations

import http.server
import json
import socketserver
import threading
from typing import Callable, Optional

from edm import __app_name__, __version__
from edm.engine import DownloadManager
from edm.models import DownloadStatus, format_speed

BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 49152


class _ThreadedBridgeServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class ExtensionBridge:
    """Lightweight localhost HTTP bridge for the EDM Chrome extension."""

    def __init__(
        self,
        manager: DownloadManager,
        on_incoming_url: Optional[Callable[[str, Optional[str], Optional[dict], bool], None]] = None,
        on_shutdown_request: Optional[Callable[[], None]] = None,
        host: str = BRIDGE_HOST,
        port: int = BRIDGE_PORT,
    ) -> None:
        self.manager = manager
        self.on_incoming_url = on_incoming_url
        self.on_shutdown_request = on_shutdown_request
        self.host = host
        self.port = port
        self._server: Optional[_ThreadedBridgeServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._server is not None:
            return
        bridge = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _send_json(self, code: int, payload: dict) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                self._send_json(200, {"ok": True})

            def do_GET(self):
                if self.path == "/ping":
                    self._send_json(
                        200,
                        {"app": __app_name__, "version": __version__, "status": "ok"},
                    )
                elif self.path == "/status":
                    tasks = bridge.manager.get_all_tasks()
                    active = [t for t in tasks if t.status == DownloadStatus.DOWNLOADING]
                    total_speed = sum(t.speed for t in active)
                    self._send_json(
                        200,
                        {
                            "app": __app_name__,
                            "active_count": len(active),
                            "total_count": len(tasks),
                            "total_speed": format_speed(total_speed),
                        },
                    )
                else:
                    self._send_json(404, {"error": "Not found"})

            def do_POST(self):
                if self.path == "/shutdown":
                    self._send_json(200, {"ok": True, "shutting_down": True})
                    threading.Thread(target=bridge.stop, daemon=True).start()
                    if bridge.on_shutdown_request:
                        bridge.on_shutdown_request()
                    return

                if self.path == "/probe_video":
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length) if length > 0 else b"{}"
                        data = json.loads(raw.decode("utf-8"))
                        url = (data.get("url") or "").strip()
                        if not url.startswith(("http://", "https://")):
                            self._send_json(400, {"error": "Invalid URL"})
                            return
                        from edm.video import probe_video

                        print(f"[Bridge] Probing video: {url}", flush=True)
                        vinfo = probe_video(url)
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "title": vinfo.title,
                                "duration": vinfo.duration,
                                "qualities": vinfo.available_qualities,
                            },
                        )
                    except Exception as exc:
                        print(f"[Bridge] Probe error for {url}: {exc}", flush=True)
                        self._send_json(200, {"ok": False, "error": str(exc)})
                    return

                if self.path != "/download":
                    self._send_json(404, {"error": "Not found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    data = json.loads(raw.decode("utf-8"))
                except Exception as exc:
                    self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                    return

                url = (data.get("url") or "").strip()
                if not url.startswith(("http://", "https://")):
                    self._send_json(400, {"error": "Invalid URL"})
                    return

                filename = data.get("filename") or None
                referrer = data.get("referrer") or None
                auto_start = bool(data.get("auto_start", True))
                choose_quality = bool(data.get("choose_quality", False))
                video_format = data.get("video_format") or "Best Quality (MP4)"
                headers = {}
                if referrer:
                    headers["Referer"] = referrer

                if bridge.on_incoming_url:
                    print(
                        f"[Bridge] Incoming download: url={url} quality={video_format} dialog={choose_quality}",
                        flush=True,
                    )
                    bridge.on_incoming_url(
                        url, filename, headers, auto_start, choose_quality, video_format
                    )
                    self._send_json(200, {"ok": True, "queued": True})
                else:
                    task = bridge.manager.add_download(
                        url=url,
                        filename=filename,
                        headers=headers,
                        start_immediately=auto_start,
                        video_format=video_format,
                    )
                    self._send_json(200, {"ok": True, "task_id": task.id})

        try:
            self._server = _ThreadedBridgeServer((self.host, self.port), Handler)
        except OSError:
            # Ask any stale EDM instance holding the port to shut down, then retry once
            try:
                import time
                import urllib.request

                req = urllib.request.Request(
                    f"http://{self.host}:{self.port}/shutdown",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=1.5).read()
                time.sleep(0.6)
                self._server = _ThreadedBridgeServer((self.host, self.port), Handler)
            except Exception:
                self._server = None

        if self._server is not None:
            self._thread = threading.Thread(
                target=self._server.serve_forever, daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
            self._thread = None
