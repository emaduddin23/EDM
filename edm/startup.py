from __future__ import annotations

import shutil
import sys
from pathlib import Path

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_VALUE_NAME = "EDM"


def _build_startup_command() -> str:
    pythonw = shutil.which("pythonw.exe") or shutil.which("pythonw") or sys.executable
    script = str(Path(__file__).resolve().parent.parent / "edm.py")
    return f'"{pythonw}" "{script}" --tray'


def is_startup_enabled() -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_VALUE_NAME)
            return bool(val)
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(
                    key, APP_VALUE_NAME, 0, winreg.REG_SZ, _build_startup_command()
                )
            else:
                try:
                    winreg.DeleteValue(key, APP_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
