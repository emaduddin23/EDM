from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional

from edm import __app_name__, __version__
from edm.bridge import ExtensionBridge
from edm.engine import DownloadManager, probe_url
from edm.startup import is_startup_enabled, set_startup_enabled
from edm.video import QUALITY_PRESETS, is_video_site_url, probe_video
from edm.models import (
    AppSettings,
    DownloadStatus,
    DownloadTask,
    FileCategory,
    format_eta,
    format_size,
    format_speed,
)

# Color Palette (Modern Dark Slate + Electric Blue)
BG_MAIN = "#0f172a"
BG_PANEL = "#1e293b"
BG_PANEL_ALT = "#162032"
BG_HOVER = "#26354d"
BG_SELECTED = "#1d4ed8"
BORDER_COLOR = "#334155"
TEXT_PRIMARY = "#f8fafc"
TEXT_MUTED = "#94a3b8"
ACCENT_BLUE = "#3b82f6"
ACCENT_BLUE_HOVER = "#2563eb"
ACCENT_GREEN = "#10b981"
ACCENT_AMBER = "#f59e0b"
ACCENT_RED = "#ef4444"
ACCENT_PURPLE = "#8b5cf6"

URL_REGEX = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)
CLIPBOARD_EXTS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".iso", ".exe", ".msi", ".apk",
    ".mp4", ".mkv", ".avi", ".mov", ".mp3", ".flac", ".wav", ".pdf",
    ".docx", ".xlsx", ".pptx", ".dmg", ".deb", ".bin",
}


def open_path_in_os(path: str) -> None:
    if not os.path.exists(path):
        return
    if sys.platform.startswith("win"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def reveal_in_folder(filepath: str) -> None:
    if sys.platform.startswith("win") and os.path.exists(filepath):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(filepath)])
    else:
        folder = os.path.dirname(filepath)
        if os.path.exists(folder):
            open_path_in_os(folder)


def _win32_force_visible(win: tk.Wm) -> None:
    """Ensure a Tkinter window is visible and brought in front of Chrome on Windows."""
    try:
        win.deiconify()
        win.update_idletasks()
        if sys.platform.startswith("win"):
            import ctypes

            user32 = ctypes.windll.user32
            GA_ROOT = 2
            hwnd = user32.GetAncestor(win.winfo_id(), GA_ROOT) or win.winfo_id()
            SW_SHOWNORMAL = 1
            SW_RESTORE = 9
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOWNORMAL)
            user32.SetForegroundWindow(hwnd)
        win.attributes("-topmost", True)
        win.lift()
        win.focus_force()
        win.after(450, lambda: win.winfo_exists() and win.attributes("-topmost", False))
    except Exception:
        pass


class AddUrlDialog(tk.Toplevel):
    """IDM 6.41-style 'Download File Info' modal with live URL probing."""

    IDM_BG = "#242424"
    IDM_INPUT = "#1b1b1b"
    IDM_BORDER = "#4a4a4a"
    IDM_BTN = "#333333"
    IDM_BTN_HOVER = "#424242"
    IDM_TEXT = "#e8e8e8"
    IDM_MUTED = "#b0b0b0"

    def __init__(
        self,
        parent: tk.Tk,
        manager: DownloadManager,
        initial_url: str = "",
        initial_quality: str = "Best Quality (MP4)",
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.title("Download File Info")
        self.configure(bg=self.IDM_BG)
        self.resizable(False, False)
        if parent.winfo_viewable():
            self.transient(parent)

        ico_path = Path(__file__).resolve().parent.parent / "edm.ico"
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass

        self._probed_size: Optional[int] = None
        self._probed_range: bool = False
        self._is_video: bool = is_video_site_url(initial_url)

        init_cat = FileCategory.VIDEO if self._is_video else FileCategory.OTHER
        init_dir = manager.resolve_save_dir(None, init_cat)

        self.url_var = tk.StringVar(value=initial_url)
        self.category_var = tk.StringVar(value=init_cat.value)
        self.save_as_var = tk.StringVar(value=os.path.join(init_dir, ""))
        self.cat_dir_var = tk.StringVar(value=init_dir)
        self.remember_var = tk.BooleanVar(value=True)
        self.remember_label_var = tk.StringVar(
            value=f'Remember this path for "{init_cat.value}" category'
        )
        self.desc_var = tk.StringVar(value="")
        self.size_var = tk.StringVar(value="--")
        self.quality_var = tk.StringVar(value=initial_quality or "Best Quality (MP4)")

        self._build_ui()
        self._center(parent)
        _win32_force_visible(self)

        if initial_url:
            self.after(80, self._probe_async)

    def _center(self, parent: tk.Tk) -> None:
        self.update_idletasks()
        w, h = 610, 320
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _make_entry(self, parent: tk.Widget, var: tk.StringVar, **pack_kw) -> tk.Entry:
        e = tk.Entry(
            parent,
            textvariable=var,
            bg=self.IDM_INPUT,
            fg=self.IDM_TEXT,
            insertbackground=self.IDM_TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=self.IDM_BORDER,
            highlightcolor=ACCENT_BLUE,
            font=("Segoe UI", 9),
        )
        e.pack(**pack_kw)
        return e

    def _make_btn(self, parent: tk.Widget, text: str, cmd, width: Optional[int] = None) -> tk.Button:
        kw = {"width": width} if width else {}
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=self.IDM_BTN,
            fg=self.IDM_TEXT,
            activebackground=self.IDM_BTN_HOVER,
            activeforeground="white",
            relief="flat",
            highlightthickness=1,
            highlightbackground=self.IDM_BORDER,
            font=("Segoe UI", 9),
            cursor="hand2",
            **kw,
        )

    def _build_ui(self) -> None:
        outer = tk.Frame(self, bg=self.IDM_BG, padx=14, pady=12)
        outer.pack(fill="both", expand=True)

        top_area = tk.Frame(outer, bg=self.IDM_BG)
        top_area.pack(fill="both", expand=True)

        # Left form column
        form = tk.Frame(top_area, bg=self.IDM_BG)
        form.pack(side="left", fill="both", expand=True)

        # Row 1: URL
        r_url = tk.Frame(form, bg=self.IDM_BG)
        r_url.pack(fill="x", pady=4)
        tk.Label(r_url, text="URL", width=10, anchor="e", fg=self.IDM_TEXT, bg=self.IDM_BG, font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        url_entry = self._make_entry(r_url, self.url_var, side="left", fill="x", expand=True, ipady=3)
        url_entry.bind("<FocusOut>", lambda _e: self._probe_async() if self.url_var.get().strip() else None)
        url_entry.focus_set()

        # Row 2: Category (+ Quality if video)
        r_cat = tk.Frame(form, bg=self.IDM_BG)
        r_cat.pack(fill="x", pady=4)
        tk.Label(r_cat, text="Category", width=10, anchor="e", fg=self.IDM_TEXT, bg=self.IDM_BG, font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        cats = [
            FileCategory.COMPRESSED.value,
            FileCategory.DOCUMENTS.value,
            FileCategory.MUSIC.value,
            FileCategory.PROGRAMS.value,
            FileCategory.VIDEO.value,
            FileCategory.OTHER.value,
        ]
        self.cat_combo = ttk.Combobox(
            r_cat,
            textvariable=self.category_var,
            values=cats,
            state="readonly",
            width=16,
            font=("Segoe UI", 9),
        )
        self.cat_combo.pack(side="left")
        self.cat_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_category_change())

        self._make_btn(r_cat, "+", self._probe_async, width=3).pack(side="left", padx=(6, 8), ipady=1)

        self.qual_menu = ttk.Combobox(
            r_cat,
            textvariable=self.quality_var,
            values=list(QUALITY_PRESETS.keys()),
            state="readonly",
            width=22,
            font=("Segoe UI", 9),
        )
        if self._is_video:
            self.qual_menu.pack(side="left", fill="x", expand=True)

        # Row 3: Save As
        r_save = tk.Frame(form, bg=self.IDM_BG)
        r_save.pack(fill="x", pady=4)
        tk.Label(r_save, text="Save As", width=10, anchor="e", fg=self.IDM_TEXT, bg=self.IDM_BG, font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        self._make_entry(r_save, self.save_as_var, side="left", fill="x", expand=True, ipady=3, padx=(0, 6))
        self._make_btn(r_save, "...", self._browse_save_as, width=4).pack(side="right", ipady=1)

        # Row 4: Remember path group box (exact IDM style)
        r_rem_wrap = tk.Frame(form, bg=self.IDM_BG)
        r_rem_wrap.pack(fill="x", pady=(6, 4))
        tk.Label(r_rem_wrap, text="", width=10, bg=self.IDM_BG).pack(side="left", padx=(0, 8))

        rem_box = tk.Frame(
            r_rem_wrap,
            bg=self.IDM_BG,
            highlightthickness=1,
            highlightbackground=self.IDM_BORDER,
            padx=8,
            pady=6,
        )
        rem_box.pack(side="left", fill="x", expand=True)

        tk.Checkbutton(
            rem_box,
            textvariable=self.remember_label_var,
            variable=self.remember_var,
            bg=self.IDM_BG,
            fg=self.IDM_TEXT,
            selectcolor=self.IDM_INPUT,
            activebackground=self.IDM_BG,
            activeforeground=self.IDM_TEXT,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(0, 4))

        self._make_entry(rem_box, self.cat_dir_var, fill="x", ipady=3)

        # Row 5: Description
        r_desc = tk.Frame(form, bg=self.IDM_BG)
        r_desc.pack(fill="x", pady=4)
        tk.Label(r_desc, text="Description", width=10, anchor="e", fg=self.IDM_TEXT, bg=self.IDM_BG, font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        self._make_entry(r_desc, self.desc_var, side="left", fill="x", expand=True, ipady=3)

        # Right column: File icon + Size
        right_col = tk.Frame(top_area, bg=self.IDM_BG, width=108)
        right_col.pack(side="right", fill="y", padx=(14, 2), pady=(14, 0))
        right_col.pack_propagate(False)

        self.icon_canvas = tk.Canvas(right_col, width=56, height=56, bg=self.IDM_BG, highlightthickness=0)
        self.icon_canvas.pack(pady=(6, 8))
        self._draw_file_icon()

        tk.Label(
            right_col,
            textvariable=self.size_var,
            fg=self.IDM_TEXT,
            bg=self.IDM_BG,
            font=("Segoe UI", 9, "bold"),
        ).pack()

        # Bottom 3 centered buttons (Download Later | Start Download | Cancel)
        btn_row = tk.Frame(outer, bg=self.IDM_BG)
        btn_row.pack(fill="x", pady=(12, 2))
        btn_inner = tk.Frame(btn_row, bg=self.IDM_BG)
        btn_inner.pack(anchor="center")

        self._make_btn(btn_inner, "Download Later", lambda: self._submit(start_now=False), width=16).pack(side="left", padx=6, ipady=3)
        self._make_btn(btn_inner, "Start Download", lambda: self._submit(start_now=True), width=16).pack(side="left", padx=6, ipady=3)
        self._make_btn(btn_inner, "Cancel", self.destroy, width=14).pack(side="left", padx=6, ipady=3)

    def _draw_file_icon(self) -> None:
        c = self.icon_canvas
        c.delete("all")
        # Crisp document/download badge icon
        c.create_rectangle(10, 6, 46, 50, fill="#2d3748", outline="#60a5fa", width=2)
        c.create_polygon(34, 6, 46, 18, 34, 18, fill="#60a5fa", outline="")
        c.create_oval(18, 22, 38, 42, fill="#3b82f6", outline="")
        c.create_polygon(28, 37, 22, 29, 26, 29, 26, 24, 30, 24, 30, 29, 34, 29, fill="white", outline="")

    def _on_category_change(self) -> None:
        cat_name = self.category_var.get()
        self.remember_label_var.set(f'Remember this path for "{cat_name}" category')
        try:
            cat = FileCategory(cat_name)
        except ValueError:
            cat = FileCategory.OTHER
        new_dir = self.manager.resolve_save_dir(None, cat)
        self.cat_dir_var.set(new_dir)
        fname = os.path.basename(self.save_as_var.get().strip())
        if fname:
            self.save_as_var.set(os.path.join(new_dir, fname))

    def _browse_save_as(self) -> None:
        current = self.save_as_var.get().strip()
        init_dir = os.path.dirname(current) or self.cat_dir_var.get()
        init_file = os.path.basename(current)
        chosen = filedialog.asksaveasfilename(
            parent=self,
            initialdir=init_dir,
            initialfile=init_file,
        )
        if chosen:
            self.save_as_var.set(chosen)
            self.cat_dir_var.set(os.path.dirname(chosen))

    def _probe_async(self) -> None:
        url = self.url_var.get().strip()
        if not URL_REGEX.match(url):
            self.desc_var.set("Enter a valid http:// or https:// URL")
            return
        self._is_video = is_video_site_url(url)
        if self._is_video and not self.qual_menu.winfo_ismapped():
            self.qual_menu.pack(side="left", fill="x", expand=True)
        self.size_var.set("Probing...")
        self.desc_var.set("Fetching file info...")

        def worker() -> None:
            try:
                if self._is_video:
                    vinfo = probe_video(url)
                    def apply_video() -> None:
                        if not self.winfo_exists():
                            return
                        self.url_var.set(vinfo.url)
                        cat_dir = self.cat_dir_var.get().strip() or self.manager.resolve_save_dir(None, FileCategory.VIDEO)
                        self.save_as_var.set(os.path.join(cat_dir, f"{vinfo.title}.mp4"))
                        if vinfo.available_qualities:
                            self.qual_menu["values"] = vinfo.available_qualities
                            if self.quality_var.get() not in vinfo.available_qualities:
                                self.quality_var.set(vinfo.available_qualities[0])
                        self._probed_size = vinfo.filesize_approx
                        self.size_var.set(format_size(vinfo.filesize_approx) if vinfo.filesize_approx else "Stream")
                        if vinfo.duration:
                            total_s = int(vinfo.duration)
                            dur = f"{total_s // 60}m {total_s % 60:02d}s"
                        else:
                            dur = "--"
                        self.desc_var.set(f"{vinfo.title} ({dur})")
                    self.after(0, apply_video)
                else:
                    final_url, fname, size, supports_range = probe_url(
                        url, user_agent=self.manager.settings.user_agent
                    )
                    def apply() -> None:
                        if not self.winfo_exists():
                            return
                        self.url_var.set(final_url)
                        from edm.models import detect_category
                        cat = detect_category(fname)
                        self.category_var.set(cat.value)
                        self.remember_label_var.set(f'Remember this path for "{cat.value}" category')
                        cat_dir = self.manager.resolve_save_dir(None, cat)
                        self.cat_dir_var.set(cat_dir)
                        self.save_as_var.set(os.path.join(cat_dir, fname))
                        self._probed_size = size
                        self._probed_range = supports_range
                        self.size_var.set(format_size(size))
                        self.desc_var.set(
                            "Resume: Yes (Multi-segment)" if supports_range else "Resume: No (Single stream)"
                        )
                    self.after(0, apply)
            except Exception as exc:
                self.after(0, lambda: self.winfo_exists() and self.desc_var.set(f"Probe failed: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _submit(self, start_now: bool) -> None:
        url = self.url_var.get().strip()
        if not URL_REGEX.match(url):
            messagebox.showwarning("Invalid URL", "Please enter a valid http:// or https:// URL.", parent=self)
            return

        save_as = self.save_as_var.get().strip()
        if save_as and not save_as.endswith(("\\", "/")):
            save_dir = os.path.dirname(save_as) or self.cat_dir_var.get().strip()
            fname = os.path.basename(save_as)
        else:
            save_dir = self.cat_dir_var.get().strip() or self.manager.settings.default_save_dir
            fname = None

        task = self.manager.add_download(
            url=url,
            filename=fname,
            save_dir=save_dir or None,
            num_segments=self.manager.settings.default_segments,
            total_size=self._probed_size,
            supports_range=self._probed_range if self._probed_size is not None else None,
            start_immediately=start_now,
            is_video=self._is_video or is_video_site_url(url),
            video_format=self.quality_var.get(),
        )
        parent_win = self.master
        self.withdraw()
        if start_now:
            DownloadProgressDialog(parent_win, self.manager, task.id)
        self.after(50, lambda: self.winfo_exists() and self.destroy())


class DownloadProgressDialog(tk.Toplevel):
    """Classic IDM-style live Download Progress popup window."""

    def __init__(self, parent: tk.Tk, manager: DownloadManager, task_id: str) -> None:
        super().__init__(parent)
        self.manager = manager
        self.task_id = task_id
        self.title("EDM — Downloading...")
        self.configure(bg=BG_MAIN)
        self.resizable(False, False)

        ico_path = Path(__file__).resolve().parent.parent / "edm.ico"
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass

        self.file_var = tk.StringVar(value="Connecting...")
        self.url_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="Connecting...")
        self.size_var = tk.StringVar(value="--")
        self.dl_var = tk.StringVar(value="0 B")
        self.rate_var = tk.StringVar(value="--")
        self.eta_var = tk.StringVar(value="--")
        self.saved_var = tk.StringVar(value="")
        self.pct_var = tk.StringVar(value="0.0%")

        self._build_ui()
        self._fit_geometry()
        _win32_force_visible(self)
        try:
            self.attributes("-topmost", True)
            self.after(600, lambda: self.attributes("-topmost", False) if self.winfo_exists() else None)
        except Exception:
            pass
        self._tick()

    def _fit_geometry(self) -> None:
        self.update_idletasks()
        w = 580
        h = max(410, self.winfo_reqheight() + 18)
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build_ui(self) -> None:
        c = tk.Frame(self, bg=BG_MAIN)
        c.pack(fill="both", expand=True, padx=20, pady=16)

        # Top Hero Header Card with left accent bar
        self.hero_card = tk.Frame(c, bg=BG_PANEL_ALT, highlightbackground=BORDER_COLOR, highlightthickness=1)
        self.hero_card.pack(fill="x", pady=(0, 12))

        self.accent_bar = tk.Frame(self.hero_card, bg=ACCENT_BLUE, width=4)
        self.accent_bar.pack(side="left", fill="y")

        hero_inner = tk.Frame(self.hero_card, bg=BG_PANEL_ALT, padx=14, pady=12)
        hero_inner.pack(side="left", fill="both", expand=True)

        top_row = tk.Frame(hero_inner, bg=BG_PANEL_ALT)
        top_row.pack(fill="x")

        self.icon_badge = tk.Label(
            top_row, text="⬇", bg=ACCENT_BLUE, fg="white",
            font=("Segoe UI", 12, "bold"), width=3, height=1, pady=4
        )
        self.icon_badge.pack(side="left", padx=(0, 12))

        title_col = tk.Frame(top_row, bg=BG_PANEL_ALT)
        title_col.pack(side="left", fill="x", expand=True)

        self.header_lbl = tk.Label(
            title_col, textvariable=self.file_var, fg=TEXT_PRIMARY, bg=BG_PANEL_ALT,
            font=("Segoe UI", 11, "bold"), anchor="w", justify="left", wraplength=460
        )
        self.header_lbl.pack(fill="x")
        tk.Label(
            title_col, textvariable=self.url_var, fg=TEXT_MUTED, bg=BG_PANEL_ALT,
            font=("Segoe UI", 8), anchor="w"
        ).pack(fill="x", pady=(2, 0))

        # Status Pill Row
        status_row = tk.Frame(c, bg=BG_MAIN)
        status_row.pack(fill="x", pady=(0, 10))
        tk.Label(status_row, text="Status:", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self.status_val_lbl = tk.Label(
            status_row, textvariable=self.status_var, fg=ACCENT_BLUE, bg=BG_MAIN,
            font=("Segoe UI", 9, "bold"), anchor="w", justify="left", wraplength=490
        )
        self.status_val_lbl.pack(side="left", fill="x", expand=True)

        # 4-Card Metric Grid (Size, Downloaded, Speed, Time Left)
        self.metrics_frame = tk.Frame(c, bg=BG_MAIN)
        self.metrics_frame.pack(fill="x", pady=(0, 12))
        for col in range(4):
            self.metrics_frame.grid_columnconfigure(col, weight=1, uniform="metric")

        def _metric_card(parent: tk.Frame, col_idx: int, label: str, var: tk.StringVar, val_color: str) -> tk.Frame:
            card = tk.Frame(parent, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=10, pady=8)
            pad_r = 0 if col_idx == 3 else 8
            card.grid(row=0, column=col_idx, sticky="nsew", padx=(0, pad_r))
            tk.Label(card, text=label, fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 8), anchor="w").pack(fill="x")
            tk.Label(card, textvariable=var, fg=val_color, bg=BG_PANEL, font=("Segoe UI", 10, "bold"), anchor="w").pack(fill="x", pady=(2, 0))
            return card

        _metric_card(self.metrics_frame, 0, "File Size", self.size_var, TEXT_PRIMARY)
        _metric_card(self.metrics_frame, 1, "Downloaded", self.dl_var, TEXT_PRIMARY)
        self.rate_card = _metric_card(self.metrics_frame, 2, "Speed", self.rate_var, ACCENT_GREEN)
        self.eta_card = _metric_card(self.metrics_frame, 3, "Time Left", self.eta_var, ACCENT_AMBER)

        # Saved-as card (shown when completed)
        self.saved_card = tk.Frame(c, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=12, pady=8)
        tk.Label(self.saved_card, text="Saved to", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 8), anchor="w").pack(fill="x")
        tk.Label(
            self.saved_card, textvariable=self.saved_var, fg=TEXT_PRIMARY, bg=BG_PANEL,
            font=("Segoe UI", 8, "bold"), anchor="w", justify="left", wraplength=510
        ).pack(fill="x", pady=(2, 0))

        # Progress bar + Percentage
        prog_hdr = tk.Frame(c, bg=BG_MAIN)
        prog_hdr.pack(fill="x", pady=(2, 4))
        tk.Label(prog_hdr, text="Progress", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 9, "bold")).pack(side="left")
        self.pct_lbl = tk.Label(prog_hdr, textvariable=self.pct_var, fg=ACCENT_BLUE, bg=BG_MAIN, font=("Segoe UI", 10, "bold"))
        self.pct_lbl.pack(side="right")

        self.canvas = tk.Canvas(c, bg=BG_PANEL, height=20, highlightthickness=1, highlightbackground=BORDER_COLOR)
        self.canvas.pack(fill="x")

        # Divider + Action Buttons
        tk.Frame(c, bg=BORDER_COLOR, height=1).pack(fill="x", pady=(14, 12))

        self.btn_frame = tk.Frame(c, bg=BG_MAIN)
        self.btn_frame.pack(fill="x")

        self.pause_btn = tk.Button(
            self.btn_frame, text="⏸ Pause", command=self._toggle_pause,
            bg=BG_PANEL, fg=TEXT_PRIMARY, activebackground=BG_HOVER, activeforeground=TEXT_PRIMARY,
            relief="flat", font=("Segoe UI", 9, "bold"), padx=16, pady=7, cursor="hand2"
        )
        self.pause_btn.pack(side="left")

        self.open_btn = tk.Button(
            self.btn_frame, text="▶ Open File", command=self._open_file,
            bg=ACCENT_GREEN, fg="white", activebackground="#059669", activeforeground="white",
            relief="flat", font=("Segoe UI", 9, "bold"), padx=18, pady=7, cursor="hand2"
        )
        self.folder_btn = tk.Button(
            self.btn_frame, text="📁 Open Folder", command=self._open_folder,
            bg=BG_PANEL, fg=TEXT_PRIMARY, activebackground=BG_HOVER, activeforeground=TEXT_PRIMARY,
            relief="flat", font=("Segoe UI", 9, "bold"), padx=14, pady=7, cursor="hand2"
        )

        self.close_btn = tk.Button(
            self.btn_frame, text="Hide", command=self.destroy,
            bg=BG_PANEL, fg=TEXT_MUTED, activebackground=BG_HOVER, activeforeground=TEXT_PRIMARY,
            relief="flat", font=("Segoe UI", 9, "bold"), padx=16, pady=7, cursor="hand2"
        )
        self.close_btn.pack(side="right")

    def _toggle_pause(self) -> None:
        task = self.manager.tasks.get(self.task_id)
        if not task:
            return
        if task.status in {DownloadStatus.DOWNLOADING, DownloadStatus.PROBING, DownloadStatus.QUEUED}:
            self.manager.pause_task(self.task_id)
        elif task.status in {DownloadStatus.PAUSED, DownloadStatus.ERROR}:
            self.manager.resume_task(self.task_id)

    def _open_file(self) -> None:
        task = self.manager.tasks.get(self.task_id)
        if task and os.path.exists(task.filepath):
            open_path_in_os(task.filepath)

    def _open_folder(self) -> None:
        task = self.manager.tasks.get(self.task_id)
        if task:
            reveal_in_folder(task.filepath)

    def _tick(self) -> None:
        if not self.winfo_exists():
            return
        task = self.manager.tasks.get(self.task_id)
        if not task:
            self.destroy()
            return

        short_name = task.filename if len(task.filename) <= 58 else task.filename[:55] + "..."
        self.file_var.set(short_name)
        short_url = task.url if len(task.url) <= 72 else task.url[:69] + "..."
        self.url_var.set(short_url)
        self.status_var.set(
            f"Error: {task.error_message}" if task.status == DownloadStatus.ERROR else task.status.value
        )
        self.size_var.set(format_size(task.total_size))
        self.dl_var.set(format_size(task.downloaded_size))
        self.rate_var.set(format_speed(task.speed) if task.status == DownloadStatus.DOWNLOADING else "--")
        self.eta_var.set(format_eta(task.eta) if task.status == DownloadStatus.DOWNLOADING else "--")
        self.pct_var.set(f"{task.progress:.1f}%")
        self.title(f"{task.progress:.0f}% — {short_name} (EDM)")

        # Draw progress / segments
        self.canvas.delete("all")
        w = max(100, self.canvas.winfo_width())
        h = max(18, self.canvas.winfo_height())
        if task.segments and len(task.segments) > 1:
            n = len(task.segments)
            gap = 2
            seg_w = (w - gap * (n + 1)) / n
            for i, seg in enumerate(task.segments):
                x0 = gap + i * (seg_w + gap)
                pct = 1.0 if (seg.done or task.status == DownloadStatus.COMPLETED) else (seg.progress / 100.0)
                if pct > 0:
                    col = ACCENT_GREEN if task.status == DownloadStatus.COMPLETED else ACCENT_BLUE
                    self.canvas.create_rectangle(x0, 2, x0 + max(1, seg_w * pct), h - 2, fill=col, outline="")
        else:
            pct = task.progress / 100.0
            col = ACCENT_GREEN if task.status == DownloadStatus.COMPLETED else (
                ACCENT_AMBER if task.status == DownloadStatus.PAUSED else ACCENT_BLUE
            )
            if pct > 0:
                self.canvas.create_rectangle(2, 2, max(4, int((w - 4) * pct)), h - 2, fill=col, outline="")

        if task.status == DownloadStatus.COMPLETED:
            if self.manager.settings.show_complete_dialog:
                parent_win = self.master
                self.withdraw()
                DownloadCompleteDialog(parent_win, self.manager, task)
                self.after(50, lambda: self.winfo_exists() and self.destroy())
                return
            self.title(f"Download complete — {short_name}")
            self.file_var.set(f"Download complete — {short_name}")
            self.header_lbl.configure(fg=ACCENT_GREEN)
            self.accent_bar.configure(bg=ACCENT_GREEN)
            self.icon_badge.configure(text="✓", bg=ACCENT_GREEN)
            self.pct_lbl.configure(fg=ACCENT_GREEN)
            self.status_var.set("Download completed successfully")
            self.status_val_lbl.configure(fg=ACCENT_GREEN)
            self.rate_card.grid_remove()
            self.eta_card.grid_remove()
            self.saved_var.set(task.filepath)
            if not self.saved_card.winfo_ismapped():
                self.saved_card.pack(fill="x", pady=(0, 10), after=self.metrics_frame)
            self.pause_btn.pack_forget()
            self.close_btn.configure(text="Close", fg=TEXT_PRIMARY)
            if not self.open_btn.winfo_ismapped():
                self.open_btn.pack(side="left", padx=(0, 8))
                self.folder_btn.pack(side="left")
            self._fit_geometry()
            return
        elif task.status == DownloadStatus.ERROR:
            self.accent_bar.configure(bg=ACCENT_RED)
            self.icon_badge.configure(text="!", bg=ACCENT_RED)
            self.status_val_lbl.configure(fg=ACCENT_RED)
            self.pause_btn.configure(text="▶ Resume")
        elif task.status == DownloadStatus.PAUSED:
            self.accent_bar.configure(bg=ACCENT_AMBER)
            self.icon_badge.configure(text="⏸", bg=ACCENT_AMBER)
            self.status_val_lbl.configure(fg=ACCENT_AMBER)
            self.pause_btn.configure(text="▶ Resume")
        else:
            self.accent_bar.configure(bg=ACCENT_BLUE)
            self.icon_badge.configure(text="⬇", bg=ACCENT_BLUE)
            self.status_val_lbl.configure(fg=ACCENT_BLUE)
            self.pause_btn.configure(text="⏸ Pause")

        self.after(200, self._tick)


class DownloadCompleteDialog(tk.Toplevel):
    """IDM 6.41-style 'Download complete' modal."""

    IDM_BG = "#242424"
    IDM_INPUT = "#1b1b1b"
    IDM_BORDER = "#4a4a4a"
    IDM_BTN = "#333333"
    IDM_BTN_HOVER = "#424242"
    IDM_TEXT = "#e8e8e8"

    def __init__(self, parent: tk.Tk, manager: DownloadManager, task: DownloadTask) -> None:
        super().__init__(parent)
        self.manager = manager
        self.task = task
        self.title("Download complete")
        self.configure(bg=self.IDM_BG)
        self.resizable(False, False)
        if parent.winfo_viewable():
            self.transient(parent)

        ico_path = Path(__file__).resolve().parent.parent / "edm.ico"
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass

        self.dont_show_var = tk.BooleanVar(value=not manager.settings.show_complete_dialog)
        self._build_ui()
        self.update_idletasks()
        w, h = 500, 265
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
        _win32_force_visible(self)

    def _make_readonly_entry(self, parent: tk.Widget, value: str) -> tk.Entry:
        e = tk.Entry(
            parent,
            bg=self.IDM_INPUT,
            fg=self.IDM_TEXT,
            readonlybackground=self.IDM_INPUT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=self.IDM_BORDER,
            font=("Segoe UI", 9),
        )
        e.insert(0, value)
        e.configure(state="readonly")
        e.pack(fill="x", ipady=3, pady=(2, 8))
        return e

    def _make_btn(self, parent: tk.Widget, text: str, cmd, width: int = 12) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            width=width,
            bg=self.IDM_BTN,
            fg=self.IDM_TEXT,
            activebackground=self.IDM_BTN_HOVER,
            activeforeground="white",
            relief="flat",
            highlightthickness=1,
            highlightbackground=self.IDM_BORDER,
            font=("Segoe UI", 9),
            cursor="hand2",
        )

    def _build_ui(self) -> None:
        outer = tk.Frame(self, bg=self.IDM_BG, padx=16, pady=14)
        outer.pack(fill="both", expand=True)

        # Header with folder+file icon & downloaded size
        hdr = tk.Frame(outer, bg=self.IDM_BG)
        hdr.pack(fill="x", pady=(0, 10))

        icon_c = tk.Canvas(hdr, width=42, height=38, bg=self.IDM_BG, highlightthickness=0)
        icon_c.pack(side="left", padx=(0, 10))
        icon_c.create_polygon(4, 10, 16, 10, 20, 14, 38, 14, 38, 34, 4, 34, fill="#eab308", outline="#ca8a04")
        icon_c.create_rectangle(14, 4, 30, 22, fill="#93c5fd", outline="#3b82f6")
        icon_c.create_polygon(22, 18, 17, 12, 20, 12, 20, 7, 24, 7, 24, 12, 27, 12, fill="#1e3a8a", outline="")

        hdr_txt = tk.Frame(hdr, bg=self.IDM_BG)
        hdr_txt.pack(side="left", fill="x", expand=True)
        tk.Label(hdr_txt, text="Download complete", fg=self.IDM_TEXT, bg=self.IDM_BG, font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x")
        total_b = self.task.downloaded_size or self.task.total_size or 0
        tk.Label(
            hdr_txt,
            text=f"Downloaded {format_size(total_b)} ({total_b} Bytes)",
            fg=self.IDM_TEXT,
            bg=self.IDM_BG,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x")

        # Address
        tk.Label(outer, text="Address", fg=self.IDM_TEXT, bg=self.IDM_BG, font=("Segoe UI", 9), anchor="w").pack(fill="x")
        self._make_readonly_entry(outer, self.task.url)

        # The file saved as
        tk.Label(outer, text="The file saved as", fg=self.IDM_TEXT, bg=self.IDM_BG, font=("Segoe UI", 9), anchor="w").pack(fill="x")
        self._make_readonly_entry(outer, self.task.filepath)

        # 4 Buttons: Open | Open with... | Open folder | Close
        btns = tk.Frame(outer, bg=self.IDM_BG)
        btns.pack(fill="x", pady=(4, 10))
        self._make_btn(btns, "Open", self._open_file, width=12).pack(side="left", padx=(0, 8), ipady=2)
        self._make_btn(btns, "Open with...", self._open_with, width=13).pack(side="left", padx=(0, 8), ipady=2)
        self._make_btn(btns, "Open folder", self._open_folder, width=13).pack(side="left", padx=(0, 8), ipady=2)
        self._make_btn(btns, "Close", self._close, width=12).pack(side="right", ipady=2)

        # Don't show this dialog again
        tk.Checkbutton(
            outer,
            text="Don't show this dialog again",
            variable=self.dont_show_var,
            bg=self.IDM_BG,
            fg=self.IDM_TEXT,
            selectcolor=self.IDM_INPUT,
            activebackground=self.IDM_BG,
            activeforeground=self.IDM_TEXT,
            font=("Segoe UI", 9),
        ).pack(anchor="w")

    def _open_file(self) -> None:
        if os.path.exists(self.task.filepath):
            open_path_in_os(self.task.filepath)
        self._close()

    def _open_with(self) -> None:
        if sys.platform.startswith("win") and os.path.exists(self.task.filepath):
            subprocess.Popen(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", os.path.normpath(self.task.filepath)])
        self._close()

    def _open_folder(self) -> None:
        reveal_in_folder(self.task.filepath)
        self._close()

    def _close(self) -> None:
        if self.dont_show_var.get():
            self.manager.settings.show_complete_dialog = False
            self.manager.update_settings(self.manager.settings)
        self.destroy()


class SettingsDialog(tk.Toplevel):
    """Application settings modal."""

    def __init__(self, parent: tk.Tk, manager: DownloadManager) -> None:
        super().__init__(parent)
        self.manager = manager
        self.title("EDM — Settings")
        self.configure(bg=BG_MAIN)
        self.resizable(False, False)
        if parent.winfo_viewable():
            self.transient(parent)

        s = manager.settings
        self.dir_var = tk.StringVar(value=s.default_save_dir)
        self.seg_var = tk.IntVar(value=s.default_segments)
        self.conc_var = tk.IntVar(value=s.max_concurrent_downloads)
        self.limit_var = tk.IntVar(value=s.speed_limit_kbps)
        self.clip_var = tk.BooleanVar(value=s.clipboard_monitor)
        self.org_var = tk.BooleanVar(value=s.organize_by_category)
        self.tray_var = tk.BooleanVar(value=s.minimize_to_tray)
        self.startup_var = tk.BooleanVar(value=is_startup_enabled() or s.start_with_windows)

        self._build_ui()
        self.update_idletasks()
        w, h = 500, 420
        px = parent.winfo_x() + (parent.winfo_width() - w) // 2
        py = parent.winfo_y() + (parent.winfo_height() - h) // 2
        self.geometry(f"{w}x{h}+{max(0, px)}+{max(0, py)}")

    def _build_ui(self) -> None:
        c = tk.Frame(self, bg=BG_MAIN)
        c.pack(fill="both", expand=True, padx=20, pady=16)

        tk.Label(c, text="EDM Settings", font=("Segoe UI", 14, "bold"), fg=TEXT_PRIMARY, bg=BG_MAIN).pack(anchor="w", pady=(0, 12))

        # Default Dir
        r1 = tk.Frame(c, bg=BG_MAIN)
        r1.pack(fill="x", pady=6)
        tk.Label(r1, text="Default Folder", width=18, anchor="w", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 10)).pack(side="left")
        tk.Entry(r1, textvariable=self.dir_var, bg=BG_PANEL, fg=TEXT_PRIMARY, relief="flat", font=("Segoe UI", 10)).pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 6))
        tk.Button(r1, text="Browse", command=self._browse, bg=BG_PANEL, fg=TEXT_PRIMARY, relief="flat", padx=8, pady=4, cursor="hand2").pack(side="right")

        # Numeric Rows
        for label, var, lo, hi, hint in [
            ("Default Segments", self.seg_var, 1, 16, "(1–16 connections)"),
            ("Max Concurrent", self.conc_var, 1, 8, "(Simultaneous downloads)"),
            ("Speed Limit (KB/s)", self.limit_var, 0, 1000000, "(0 = Unlimited)"),
        ]:
            row = tk.Frame(c, bg=BG_MAIN)
            row.pack(fill="x", pady=6)
            tk.Label(row, text=label, width=18, anchor="w", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 10)).pack(side="left")
            tk.Spinbox(row, from_=lo, to=hi, textvariable=var, width=8, bg=BG_PANEL, fg=TEXT_PRIMARY, buttonbackground=BG_PANEL, relief="flat", font=("Segoe UI", 10)).pack(side="left", ipady=3)
            tk.Label(row, text=f"  {hint}", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 9)).pack(side="left")

        # Checkboxes
        for text, var in [
            ("Organize downloads into category subfolders", self.org_var),
            ("Monitor clipboard for downloadable URLs", self.clip_var),
            ("Minimize to Windows System Tray on close", self.tray_var),
            ("Start EDM automatically with Windows (in tray)", self.startup_var),
        ]:
            tk.Checkbutton(
                c,
                text=text,
                variable=var,
                bg=BG_MAIN,
                fg=TEXT_PRIMARY,
                selectcolor=BG_PANEL,
                activebackground=BG_MAIN,
                activeforeground=TEXT_PRIMARY,
                font=("Segoe UI", 10),
            ).pack(anchor="w", pady=4)

        btns = tk.Frame(c, bg=BG_MAIN)
        btns.pack(fill="x", pady=(18, 0))
        tk.Button(btns, text="Cancel", command=self.destroy, bg=BG_PANEL, fg=TEXT_MUTED, relief="flat", padx=14, pady=6, cursor="hand2").pack(side="right", padx=(8, 0))
        tk.Button(btns, text="Save Settings", command=self._save, bg=ACCENT_BLUE, fg="white", relief="flat", font=("Segoe UI", 10, "bold"), padx=16, pady=6, cursor="hand2").pack(side="right")

    def _browse(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.dir_var.get())
        if chosen:
            self.dir_var.set(chosen)

    def _save(self) -> None:
        new_settings = AppSettings(
            default_save_dir=self.dir_var.get().strip() or self.manager.settings.default_save_dir,
            default_segments=max(1, min(16, self.seg_var.get())),
            max_concurrent_downloads=max(1, min(8, self.conc_var.get())),
            speed_limit_kbps=max(0, self.limit_var.get()),
            clipboard_monitor=self.clip_var.get(),
            organize_by_category=self.org_var.get(),
            minimize_to_tray=self.tray_var.get(),
            start_with_windows=self.startup_var.get(),
            user_agent=self.manager.settings.user_agent,
        )
        self.manager.update_settings(new_settings)
        set_startup_enabled(new_settings.start_with_windows)
        self.destroy()


class EDMApp(tk.Tk):
    """Main EDM (Emad Download Manager) Desktop Window."""

    def __init__(
        self,
        storage=None,
        start_in_tray: bool = False,
        enable_tray: bool = True,
    ) -> None:
        super().__init__()
        self.title(f"{__app_name__} — Emad Download Manager v{__version__}")
        self.geometry("1120x680")
        self.minsize(900, 560)
        self.configure(bg=BG_MAIN)
        ico_path = Path(__file__).resolve().parent.parent / "edm.ico"
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass

        self._ui_dirty = threading.Event()
        self._incoming_queue: queue.Queue = queue.Queue()
        self.manager = DownloadManager(storage=storage, on_update=lambda: self._ui_dirty.set())
        self.bridge = ExtensionBridge(
            manager=self.manager,
            on_incoming_url=self._handle_extension_download,
            on_shutdown_request=lambda: self._incoming_queue.put(("__SHUTDOWN__",)),
        )
        self.bridge.start()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.active_filter: str = FileCategory.ALL.value
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_table())
        self.selected_task_id: Optional[str] = None
        self._last_clipboard: str = ""

        self._configure_styles()
        self._build_layout()
        self._build_context_menu()
        self._refresh_table()

        self.after(200, self._ui_tick)
        self.after(1200, self._clipboard_tick)

        self._tray_icon = None
        if enable_tray:
            self._start_tray_icon()
        if not start_in_tray:
            self.after(150, lambda: _win32_force_visible(self))
        else:
            self.withdraw()

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "EDM.Treeview",
            background=BG_PANEL_ALT,
            foreground=TEXT_PRIMARY,
            fieldbackground=BG_PANEL_ALT,
            borderwidth=0,
            rowheight=34,
            font=("Segoe UI", 10),
        )
        style.configure(
            "EDM.Treeview.Heading",
            background=BG_PANEL,
            foreground=TEXT_MUTED,
            borderwidth=0,
            font=("Segoe UI", 9, "bold"),
            padding=(8, 8),
        )
        style.map(
            "EDM.Treeview",
            background=[("selected", BG_SELECTED)],
            foreground=[("selected", "white")],
        )
        style.map("EDM.Treeview.Heading", background=[("active", BG_HOVER)])

    def _build_layout(self) -> None:
        # 1. Top Toolbar
        toolbar = tk.Frame(self, bg=BG_PANEL, height=58, padx=14, pady=10)
        toolbar.pack(fill="x", side="top")

        brand = tk.Frame(toolbar, bg=BG_PANEL)
        brand.pack(side="left", padx=(0, 18))
        tk.Label(
            brand,
            text="EDM",
            font=("Segoe UI", 16, "bold"),
            fg=ACCENT_BLUE,
            bg=BG_PANEL,
        ).pack(side="left")
        tk.Label(
            brand,
            text=" Download Manager",
            font=("Segoe UI", 11),
            fg=TEXT_MUTED,
            bg=BG_PANEL,
        ).pack(side="left", pady=(3, 0))

        self._tb_btn(toolbar, "+ Add URL", self._open_add_dialog, bg=ACCENT_BLUE, fg="white", bold=True)
        self._tb_btn(toolbar, "▶ Resume", self._resume_selected)
        self._tb_btn(toolbar, "⏸ Pause", self._pause_selected)
        self._tb_btn(toolbar, "▶▶ Start All", self.manager.start_all)
        self._tb_btn(toolbar, "⏸⏸ Pause All", self.manager.pause_all)
        self._tb_btn(toolbar, "🗑 Delete", self._delete_selected, fg=ACCENT_RED)
        self._tb_btn(toolbar, "✓ Clear Done", self.manager.clear_completed)
        self._tb_btn(toolbar, "⚙ Settings", lambda: SettingsDialog(self, self.manager))

        # Search box on right of toolbar
        search_frame = tk.Frame(toolbar, bg=BG_MAIN, padx=8, pady=4)
        search_frame.pack(side="right")
        tk.Label(search_frame, text="🔍", bg=BG_MAIN, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(side="left")
        tk.Entry(
            search_frame,
            textvariable=self.search_var,
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            width=20,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(4, 0))

        # 2. Bottom Status Bar
        status_bar = tk.Frame(self, bg=BG_PANEL, height=28, padx=14, pady=4)
        status_bar.pack(fill="x", side="bottom")
        self.status_left_var = tk.StringVar(value="Ready")
        self.status_right_var = tk.StringVar(value="Total Speed: 0 B/s")
        tk.Label(status_bar, textvariable=self.status_left_var, fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 9)).pack(side="left")
        tk.Label(status_bar, textvariable=self.status_right_var, fg=ACCENT_BLUE, bg=BG_PANEL, font=("Segoe UI", 9, "bold")).pack(side="right")

        # 3. Main Body (Sidebar + Table/Inspector)
        body = tk.Frame(self, bg=BG_MAIN)
        body.pack(fill="both", expand=True, padx=10, pady=10)

        # Sidebar
        sidebar = tk.Frame(body, bg=BG_PANEL, width=200, padx=8, pady=10)
        sidebar.pack(fill="y", side="left", padx=(0, 10))
        sidebar.pack_propagate(False)

        tk.Label(sidebar, text="CATEGORIES", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=8, pady=(2, 6))
        self.sidebar_buttons: Dict[str, tk.Button] = {}

        filter_items = [
            FileCategory.ALL.value,
            FileCategory.COMPRESSED.value,
            FileCategory.DOCUMENTS.value,
            FileCategory.MUSIC.value,
            FileCategory.PROGRAMS.value,
            FileCategory.VIDEO.value,
            FileCategory.OTHER.value,
        ]
        for item in filter_items:
            btn = tk.Button(
                sidebar,
                text=item,
                anchor="w",
                command=lambda k=item: self._set_filter(k),
                bg=BG_PANEL,
                fg=TEXT_PRIMARY,
                activebackground=BG_HOVER,
                activeforeground="white",
                relief="flat",
                font=("Segoe UI", 10),
                padx=10,
                pady=6,
                cursor="hand2",
            )
            btn.pack(fill="x", pady=1)
            self.sidebar_buttons[item] = btn

        tk.Label(sidebar, text="STATUS", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=8, pady=(16, 6))
        for item in ["Active", "Paused", "Completed"]:
            btn = tk.Button(
                sidebar,
                text=item,
                anchor="w",
                command=lambda k=item: self._set_filter(k),
                bg=BG_PANEL,
                fg=TEXT_PRIMARY,
                activebackground=BG_HOVER,
                activeforeground="white",
                relief="flat",
                font=("Segoe UI", 10),
                padx=10,
                pady=6,
                cursor="hand2",
            )
            btn.pack(fill="x", pady=1)
            self.sidebar_buttons[item] = btn

        # Right Area: Treeview + Segment Inspector
        right_area = tk.Frame(body, bg=BG_MAIN)
        right_area.pack(fill="both", expand=True, side="left")

        table_frame = tk.Frame(right_area, bg=BG_PANEL_ALT)
        table_frame.pack(fill="both", expand=True)

        cols = ("filename", "size", "progress", "status", "speed", "eta", "category")
        self.tree = ttk.Treeview(
            table_frame, columns=cols, show="headings", style="EDM.Treeview", selectmode="browse"
        )
        headings = {
            "filename": ("File Name", 280, "w"),
            "size": ("Size", 95, "e"),
            "progress": ("Progress", 110, "center"),
            "status": ("Status", 105, "center"),
            "speed": ("Speed", 100, "e"),
            "eta": ("Time Left", 85, "e"),
            "category": ("Category", 95, "center"),
        }
        for col, (title, width, anchor) in headings.items():
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor=anchor, minwidth=60)

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Button-3>", self._on_right_click)

        # Bottom Inspector Panel (IDM-style Segmented Progress)
        inspector = tk.Frame(right_area, bg=BG_PANEL, height=130, padx=14, pady=10)
        inspector.pack(fill="x", pady=(10, 0))
        inspector.pack_propagate(False)

        self.insp_title_var = tk.StringVar(value="Select a download to inspect segments & details")
        self.insp_meta_var = tk.StringVar(value="")
        tk.Label(inspector, textvariable=self.insp_title_var, fg=TEXT_PRIMARY, bg=BG_PANEL, font=("Segoe UI", 10, "bold"), anchor="w").pack(fill="x")
        tk.Label(inspector, textvariable=self.insp_meta_var, fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 9), anchor="w").pack(fill="x", pady=(2, 8))

        self.seg_canvas = tk.Canvas(inspector, bg=BG_MAIN, height=44, highlightthickness=1, highlightbackground=BORDER_COLOR)
        self.seg_canvas.pack(fill="x")
        self.seg_canvas.bind("<Configure>", lambda _e: self._draw_segments())

        self._highlight_sidebar()

    def _tb_btn(
        self,
        parent: tk.Frame,
        text: str,
        cmd,
        bg: str = BG_MAIN,
        fg: str = TEXT_PRIMARY,
        bold: bool = False,
    ) -> tk.Button:
        font = ("Segoe UI", 9, "bold" if bold else "normal")
        btn = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=ACCENT_BLUE_HOVER if bg == ACCENT_BLUE else BG_HOVER,
            activeforeground="white",
            relief="flat",
            font=font,
            padx=11,
            pady=5,
            cursor="hand2",
        )
        btn.pack(side="left", padx=3)
        return btn

    def _build_context_menu(self) -> None:
        self.ctx_menu = tk.Menu(self, tearoff=0, bg=BG_PANEL, fg=TEXT_PRIMARY, activebackground=ACCENT_BLUE, activeforeground="white")
        self.ctx_menu.add_command(label="▶ Resume / Start", command=self._resume_selected)
        self.ctx_menu.add_command(label="⏸ Pause", command=self._pause_selected)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="📄 Open File", command=self._open_selected_file)
        self.ctx_menu.add_command(label="📁 Open Containing Folder", command=self._open_selected_folder)
        self.ctx_menu.add_command(label="🔗 Copy URL", command=self._copy_selected_url)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="🗑 Remove from List", command=lambda: self._delete_selected(delete_file=False))
        self.ctx_menu.add_command(label="❌ Delete Task & File", command=lambda: self._delete_selected(delete_file=True))

    def _set_filter(self, key: str) -> None:
        self.active_filter = key
        self._highlight_sidebar()
        self._refresh_table()

    def _highlight_sidebar(self) -> None:
        for key, btn in self.sidebar_buttons.items():
            if key == self.active_filter:
                btn.configure(bg=ACCENT_BLUE, fg="white", font=("Segoe UI", 10, "bold"))
            else:
                btn.configure(bg=BG_PANEL, fg=TEXT_PRIMARY, font=("Segoe UI", 10))

    def _filtered_tasks(self) -> List[DownloadTask]:
        tasks = self.manager.get_all_tasks()
        q = self.search_var.get().strip().lower()
        result: List[DownloadTask] = []
        for t in tasks:
            if q and q not in t.filename.lower() and q not in t.url.lower():
                continue
            if self.active_filter == FileCategory.ALL.value:
                result.append(t)
            elif self.active_filter == "Active":
                if t.status in {DownloadStatus.DOWNLOADING, DownloadStatus.PROBING, DownloadStatus.QUEUED, DownloadStatus.MERGING}:
                    result.append(t)
            elif self.active_filter == "Paused":
                if t.status in {DownloadStatus.PAUSED, DownloadStatus.ERROR}:
                    result.append(t)
            elif self.active_filter == "Completed":
                if t.status == DownloadStatus.COMPLETED:
                    result.append(t)
            elif t.category.value == self.active_filter:
                result.append(t)
        return result

    def _refresh_table(self) -> None:
        tasks = self._filtered_tasks()
        existing_iids = set(self.tree.get_children())
        new_iids = {t.id for t in tasks}

        for old_id in existing_iids - new_iids:
            self.tree.delete(old_id)

        for idx, t in enumerate(tasks):
            size_str = (
                f"{format_size(t.downloaded_size)} / {format_size(t.total_size)}"
                if t.total_size and t.status != DownloadStatus.COMPLETED
                else format_size(t.total_size or t.downloaded_size)
            )
            prog_str = f"{t.progress:.1f}%"
            speed_str = format_speed(t.speed) if t.status == DownloadStatus.DOWNLOADING else "--"
            eta_str = format_eta(t.eta) if t.status == DownloadStatus.DOWNLOADING else "--"
            status_str = f"Error" if t.status == DownloadStatus.ERROR else t.status.value
            values = (t.filename, size_str, prog_str, status_str, speed_str, eta_str, t.category.value)

            if t.id in existing_iids:
                self.tree.item(t.id, values=values)
                self.tree.move(t.id, "", idx)
            else:
                self.tree.insert("", idx, iid=t.id, values=values)

        # Update sidebar counts
        all_tasks = self.manager.get_all_tasks()
        counts: Dict[str, int] = {k: 0 for k in self.sidebar_buttons}
        counts[FileCategory.ALL.value] = len(all_tasks)
        for t in all_tasks:
            counts[t.category.value] = counts.get(t.category.value, 0) + 1
            if t.status in {DownloadStatus.DOWNLOADING, DownloadStatus.PROBING, DownloadStatus.QUEUED, DownloadStatus.MERGING}:
                counts["Active"] += 1
            elif t.status in {DownloadStatus.PAUSED, DownloadStatus.ERROR}:
                counts["Paused"] += 1
            elif t.status == DownloadStatus.COMPLETED:
                counts["Completed"] += 1

        for key, btn in self.sidebar_buttons.items():
            cnt = counts.get(key, 0)
            btn.configure(text=f"{key} ({cnt})" if cnt else key)

        # Update status bar
        active_tasks = [t for t in all_tasks if t.status == DownloadStatus.DOWNLOADING]
        total_speed = sum(t.speed for t in active_tasks)
        limit = self.manager.settings.speed_limit_kbps
        limit_txt = f"  |  Limit: {limit} KB/s" if limit > 0 else ""
        clip_txt = "  |  Clipboard Watch: ON" if self.manager.settings.clipboard_monitor else ""
        self.status_left_var.set(f"Total: {len(all_tasks)}  |  Active: {len(active_tasks)}{limit_txt}{clip_txt}")
        self.status_right_var.set(f"↓ {format_speed(total_speed)}")

        self._update_inspector()

    def _update_inspector(self) -> None:
        task = self.manager.tasks.get(self.selected_task_id) if self.selected_task_id else None
        if not task:
            self.insp_title_var.set("Select a download to inspect segments & details")
            self.insp_meta_var.set("")
            self.seg_canvas.delete("all")
            return

        mode_txt = f"Multi-Segment ({len(task.segments)}x)" if task.supports_range and len(task.segments) > 1 else "Single Stream"
        err_txt = f"  |  Error: {task.error_message}" if task.error_message else ""
        self.insp_title_var.set(f"{task.filename}  —  {task.status.value} ({task.progress:.1f}%)")
        self.insp_meta_var.set(f"URL: {task.url}   |   Mode: {mode_txt}   |   Save: {task.filepath}{err_txt}")
        self._draw_segments()

    def _draw_segments(self) -> None:
        self.seg_canvas.delete("all")
        task = self.manager.tasks.get(self.selected_task_id) if self.selected_task_id else None
        if not task:
            return

        w = max(100, self.seg_canvas.winfo_width())
        h = max(30, self.seg_canvas.winfo_height())

        if not task.segments:
            pct = task.progress / 100.0
            fill_color = ACCENT_GREEN if task.status == DownloadStatus.COMPLETED else ACCENT_BLUE
            self.seg_canvas.create_rectangle(2, 2, max(2, int((w - 4) * pct)), h - 2, fill=fill_color, outline="")
            return

        n = len(task.segments)
        gap = 3
        seg_w = (w - gap * (n + 1)) / n
        for i, seg in enumerate(task.segments):
            x0 = gap + i * (seg_w + gap)
            x1 = x0 + seg_w
            self.seg_canvas.create_rectangle(x0, 4, x1, h - 4, fill=BG_PANEL_ALT, outline=BORDER_COLOR)
            pct = 1.0 if (seg.done or task.status == DownloadStatus.COMPLETED) else (seg.progress / 100.0)
            if pct > 0:
                color = ACCENT_GREEN if (seg.done or task.status == DownloadStatus.COMPLETED) else (
                    ACCENT_AMBER if task.status == DownloadStatus.PAUSED else ACCENT_BLUE
                )
                self.seg_canvas.create_rectangle(x0 + 1, 5, x0 + 1 + max(1, (seg_w - 2) * pct), h - 5, fill=color, outline="")

    def _ui_tick(self) -> None:
        while not self._incoming_queue.empty():
            try:
                item = self._incoming_queue.get_nowait()
                if len(item) == 1 and item[0] == "__SHUTDOWN__":
                    self._quit_app()
                    return
                self._process_extension_download(*item)
            except queue.Empty:
                break
        if self._ui_dirty.is_set():
            self._ui_dirty.clear()
            self._refresh_table()
        self.after(200, self._ui_tick)

    def _clipboard_tick(self) -> None:
        if self.manager.settings.clipboard_monitor:
            try:
                clip = self.clipboard_get().strip()
                if clip != self._last_clipboard:
                    self._last_clipboard = clip
                    if URL_REGEX.match(clip):
                        path_lower = clip.split("?")[0].lower()
                        if is_video_site_url(clip) or any(path_lower.endswith(ext) for ext in CLIPBOARD_EXTS):
                            AddUrlDialog(self, self.manager, initial_url=clip)
            except Exception:
                pass
        self.after(1200, self._clipboard_tick)

    def _on_select(self, _event=None) -> None:
        sel = self.tree.selection()
        self.selected_task_id = sel[0] if sel else None
        self._update_inspector()

    def _on_double_click(self, _event=None) -> None:
        self._open_selected_file()

    def _on_right_click(self, event) -> None:
        row_id = self.tree.identify_row(event.y)
        if row_id:
            self.tree.selection_set(row_id)
            self.selected_task_id = row_id
            self._update_inspector()
            self.ctx_menu.tk_popup(event.x_root, event.y_root)

    def _open_add_dialog(self) -> None:
        initial = ""
        try:
            clip = self.clipboard_get().strip()
            if URL_REGEX.match(clip):
                initial = clip
        except Exception:
            pass
        AddUrlDialog(self, self.manager, initial_url=initial)

    def _resume_selected(self) -> None:
        if self.selected_task_id:
            self.manager.resume_task(self.selected_task_id)

    def _pause_selected(self) -> None:
        if self.selected_task_id:
            self.manager.pause_task(self.selected_task_id)

    def _delete_selected(self, delete_file: bool = False) -> None:
        if not self.selected_task_id:
            return
        task = self.manager.tasks.get(self.selected_task_id)
        if not task:
            return
        if delete_file:
            ok = messagebox.askyesno(
                "Confirm Delete",
                f"Delete '{task.filename}' from disk as well?",
                parent=self,
            )
            if not ok:
                return
        self.manager.delete_task(self.selected_task_id, delete_file=delete_file)
        self.selected_task_id = None
        self._refresh_table()

    def _open_selected_file(self) -> None:
        if not self.selected_task_id:
            return
        task = self.manager.tasks.get(self.selected_task_id)
        if task and task.status == DownloadStatus.COMPLETED and os.path.exists(task.filepath):
            open_path_in_os(task.filepath)

    def _open_selected_folder(self) -> None:
        if not self.selected_task_id:
            return
        task = self.manager.tasks.get(self.selected_task_id)
        if task:
            reveal_in_folder(task.filepath)

    def _copy_selected_url(self) -> None:
        if not self.selected_task_id:
            return
        task = self.manager.tasks.get(self.selected_task_id)
        if task:
            self.clipboard_clear()
            self.clipboard_append(task.url)

    def _handle_extension_download(
        self,
        url: str,
        filename: Optional[str],
        headers: Optional[dict],
        auto_start: bool,
        choose_quality: bool = False,
        video_format: str = "Best Quality (MP4)",
    ) -> None:
        # Thread-safe: enqueue for the main Tk thread's _ui_tick to process
        self._incoming_queue.put(
            (url, filename, headers, auto_start, choose_quality, video_format)
        )

    def _process_extension_download(
        self,
        url: str,
        filename: Optional[str],
        headers: Optional[dict],
        auto_start: bool,
        choose_quality: bool = False,
        video_format: str = "Best Quality (MP4)",
    ) -> None:
        if choose_quality:
            AddUrlDialog(
                self,
                self.manager,
                initial_url=url,
                initial_quality=video_format,
            )
            return

        task = self.manager.add_download(
            url=url,
            filename=filename,
            headers=headers,
            start_immediately=auto_start,
            video_format=video_format,
        )
        self.selected_task_id = task.id
        self._refresh_table()
        if self.tree.exists(task.id):
            self.tree.selection_set(task.id)
            self.tree.see(task.id)
        if auto_start:
            DownloadProgressDialog(self, self.manager, task.id)
        else:
            AddUrlDialog(self, self.manager, initial_url=url, initial_quality=video_format)

    def _bring_to_front(self) -> None:
        _win32_force_visible(self)

    def _start_tray_icon(self) -> None:
        try:
            import pystray
            from PIL import Image

            icon_path = Path(__file__).resolve().parent.parent / "chrome_extension" / "icons" / "icon128.png"
            if icon_path.exists():
                image = Image.open(icon_path)
            else:
                image = Image.new("RGB", (64, 64), (59, 130, 246))

            menu = pystray.Menu(
                pystray.MenuItem("Open EDM", lambda _icon, _item: self.after(0, self._bring_to_front), default=True),
                pystray.MenuItem("+ Add New Download", lambda _icon, _item: self.after(0, self._tray_add_url)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Start All", lambda _icon, _item: self.manager.start_all()),
                pystray.MenuItem("Pause All", lambda _icon, _item: self.manager.pause_all()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit EDM", lambda _icon, _item: self.after(0, self._quit_app)),
            )
            self._tray_icon = pystray.Icon("EDM", image, "EDM — Emad Download Manager", menu)
            threading.Thread(target=self._tray_icon.run, daemon=True).start()
        except Exception:
            self._tray_icon = None

    def _tray_add_url(self) -> None:
        self._bring_to_front()
        self._open_add_dialog()

    def _on_close(self) -> None:
        if self._tray_icon is not None and self.manager.settings.minimize_to_tray:
            self.withdraw()
            return
        self._quit_app()

    def _quit_app(self) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None
        self.bridge.stop()
        self.manager.shutdown(timeout=1.5)
        self.destroy()


def launch_gui(start_in_tray: bool = False) -> None:
    app = EDMApp(start_in_tray=start_in_tray)
    app.mainloop()
