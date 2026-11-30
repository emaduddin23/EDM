"""EDM — Emad Download Manager entry point."""

import sys


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        from edm.engine import DownloadManager
        from edm.models import DownloadStatus, format_size
        import time

        if len(sys.argv) < 3:
            print("Usage: python edm.py --cli <URL> [save_dir]")
            sys.exit(1)

        url = sys.argv[2]
        save_dir = sys.argv[3] if len(sys.argv) > 3 else None
        mgr = DownloadManager()
        task = mgr.add_download(url, save_dir=save_dir)
        print(f"Downloading {task.filename} -> {task.filepath}")
        while task.status not in {DownloadStatus.COMPLETED, DownloadStatus.ERROR}:
            time.sleep(0.5)
            print(
                f"\r[{task.status.value}] {task.progress:.1f}% ({format_size(task.downloaded_size)})",
                end="",
                flush=True,
            )
        print()
        if task.status == DownloadStatus.COMPLETED:
            print(f"Completed: {task.filepath}")
        else:
            print(f"Error: {task.error_message}")
            sys.exit(1)
    else:
        from edm.gui import launch_gui

        start_in_tray = "--tray" in sys.argv[1:]
        launch_gui(start_in_tray=start_in_tray)


if __name__ == "__main__":
    main()
