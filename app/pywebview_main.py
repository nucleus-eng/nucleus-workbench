"""Nucleus Bench Design-screen prototype: a pywebview window over app/server.py.

Chunk 2 (PHASE2-SCOPE.md): the FastAPI app in server.py now owns reading and
writing the container and running check-platemap.py. This launcher starts
that server in a background thread and points a pywebview window at it.

Run with:
    source .venv-app/bin/activate
    python3 app/pywebview_main.py
"""
import asyncio
import socket
import sys
import threading
from pathlib import Path

import uvicorn
import webview

from server import app as fastapi_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _serve(port: int) -> uvicorn.Server:
    # `Server.run()` installs signal handlers and expects the main thread;
    # `Server.serve()` is the plain coroutine, safe to drive from a thread
    # via its own event loop instead.
    config = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    thread.start()
    return server


class Api:
    """Exposed to the page as `window.pywebview.api`, for the one thing a
    plain web page cannot do itself: a browser's own file input never
    reveals a selected file's real path, only its bytes, so it cannot back a
    `measurements/*.ref` path pin. A native dialog can. Only runs inside this
    pywebview window; the page falls back to a plain path field when it is
    not available, such as when viewed in an ordinary browser tab.
    """

    def pick_measurement_file(self) -> str | None:
        result = webview.windows[0].create_file_dialog(webview.FileDialog.OPEN)
        return result[0] if result else None


ICON_PATH = Path(__file__).resolve().parent.parent / "packaging" / "icon" / "nucleus-bench-1024.png"


def _set_dock_icon() -> None:
    """A launch from source runs inside the Python interpreter, so macOS shows
    Python's own icon in the Dock. A packaged app gets its icon from its bundle
    instead, so this only runs from source. It also names the app in the menu bar."""
    if sys.platform != "darwin" or getattr(sys, "frozen", False) or not ICON_PATH.is_file():
        return
    try:
        from AppKit import NSApplication, NSBundle, NSImage

        # The menu bar names the app after the running program, "python".
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "Nucleus Bench"
        image = NSImage.alloc().initWithContentsOfFile_(str(ICON_PATH))
        if image is not None:
            NSApplication.sharedApplication().setApplicationIconImage_(image)
    except Exception:
        pass  # a missing icon must never stop the app from starting


def main() -> None:
    port = _free_port()
    _serve(port)
    webview.create_window(
        "Nucleus Bench — Design (prototype)",
        f"http://127.0.0.1:{port}/app/web/index.html",
        width=1360,
        height=900,
        min_size=(960, 640),
        js_api=Api(),
        # pywebview disables text selection by default. Without this, nothing
        # in the window can be selected or copied, chat replies included.
        text_select=True,
    )
    webview.start(_set_dock_icon)


if __name__ == "__main__":
    main()
