"""Chrome Native Messaging host for EDM (like IDMMsgHost.exe).

Allows the Chrome extension to automatically launch EDM on the user's real
interactive Windows desktop whenever EDM is not already running!
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BRIDGE_URL = "http://127.0.0.1:49152"


def _read_native_message() -> dict:
    raw_len = sys.stdin.buffer.read(4)
    if len(raw_len) < 4:
        return {}
    msg_len = struct.unpack("<I", raw_len)[0]
    data = sys.stdin.buffer.read(msg_len)
    return json.loads(data.decode("utf-8"))


def _send_native_message(payload: dict) -> None:
    encoded = json.dumps(payload).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(encoded)))
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def _is_bridge_alive() -> bool:
    try:
        with urllib.request.urlopen(f"{BRIDGE_URL}/ping", timeout=0.8) as resp:
            return resp.status == 200
    except Exception:
        return False


def _launch_edm_tray() -> None:
    app_dir = Path(__file__).resolve().parent.parent
    edm_script = str(app_dir / "edm.py")
    pythonw = shutil.which("pythonw.exe") or shutil.which("pythonw")
    if not pythonw:
        py_dir = Path(sys.executable).parent
        cand = py_dir / "pythonw.exe"
        pythonw = str(cand) if cand.exists() else sys.executable

    creationflags = 0
    if sys.platform.startswith("win"):
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_BREAKAWAY_FROM_JOB = 0x01000000
        creationflags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
        try:
            subprocess.Popen(
                [pythonw, edm_script, "--tray"],
                cwd=str(app_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=creationflags,
            )
            return
        except OSError:
            # Fallback without CREATE_BREAKAWAY_FROM_JOB if job doesn't permit breakaway
            creationflags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    subprocess.Popen(
        [pythonw, edm_script, "--tray"],
        cwd=str(app_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )


def ensure_edm_running(timeout: float = 6.0) -> bool:
    if _is_bridge_alive():
        return True
    _launch_edm_tray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.25)
        if _is_bridge_alive():
            return True
    return False


def main() -> None:
    try:
        msg = _read_native_message()
        ready = ensure_edm_running(timeout=6.0)
        if not ready:
            _send_native_message({"ok": False, "error": "EDM failed to start within timeout"})
            return

        action = msg.get("action", "ensure")
        if action == "ensure":
            _send_native_message({"ok": True, "status": "running"})
            return

        endpoint = "/probe_video" if action == "probe_video" else "/download"
        body = json.dumps(msg.get("payload") or {}).encode("utf-8")
        req = urllib.request.Request(
            f"{BRIDGE_URL}{endpoint}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        _send_native_message(result)
    except Exception as exc:
        _send_native_message({"ok": False, "error": str(exc)})


if __name__ == "__main__":
    main()
