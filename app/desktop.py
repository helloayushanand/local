"""Karigar: the chat app in its own window instead of a browser tab.

Needs one package: uv pip install pywebview
Run: python app/desktop.py, or use the desktop icon (made by install.cmd).
On a computer that also runs the models, it starts Ollama and the gateway if they are not up.
"""
import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent.parent
DATA = ROOT / "data"
OLLAMA = ROOT / "ollama" / "ollama.exe"

# Started from the icon there is no console, so output and errors go to data/desktop.log.
# This comes before the other imports, so that a failure in one of them is recorded too.
WINDOWLESS = sys.stderr is None or Path(sys.executable).stem.lower() == "pythonw"
if WINDOWLESS:
    DATA.mkdir(exist_ok=True)
    sys.stdout = sys.stderr = open(DATA / "desktop.log", "a", encoding="utf-8", buffering=1)
    print(f"--- Karigar starting {time.ctime()}")


def report_crash(kind, error, trace):
    traceback.print_exception(kind, error, trace)
    if WINDOWLESS and sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(
            None, f"{kind.__name__}: {error}\n\nDetails are in data\\desktop.log",
            "Karigar could not start", 0x10)


sys.excepthook = report_crash

import webview  # noqa: E402

import backend  # noqa: E402
import icon  # noqa: E402
import server  # noqa: E402


def listening(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def start(command, log_name, **env):
    """Run a program in the background, without a console window, logging to data/."""
    with open(DATA / log_name, "a", encoding="utf-8") as log:
        return subprocess.Popen(command, cwd=ROOT, env={**os.environ, **env},
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def start_models():
    """Start what is not already running. Returns the gateway process if we started it."""
    if not OLLAMA.exists():
        return None  # no local models here: the app connects to someone else's gateway
    if not listening(11434):
        # Left running on exit, like the normal Ollama app.
        start([str(OLLAMA), "serve"], "ollama.log", OLLAMA_MODELS=str(ROOT / "models"))
    if listening(8001):
        return None
    gateway = start([sys.executable, "-m", "uvicorn", "gateway.main:app",
                     "--host", "127.0.0.1", "--port", "8001"], "gateway.log")
    for _ in range(60):  # the saved connection is checked next, so wait for the gateway
        if listening(8001) or gateway.poll() is not None:
            break
        time.sleep(0.5)
    return gateway


def main():
    DATA.mkdir(exist_ok=True)
    gateway = start_models()

    # If server.py is already running, only open a window onto it.
    if not listening(server.PORT):
        server.init_db()
        backend.restore()
        httpd = ThreadingHTTPServer((server.HOST, server.PORT), server.Handler)
        # The window owns the main thread, so the server runs beside it and ends with it.
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

    if not icon.ICON.exists():
        icon.write()
    if sys.platform == "win32":  # so the taskbar treats this as its own app, not as Python
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Karigar")
    webview.create_window("Karigar",f"http://{server.HOST}:{server.PORT}",
                          width=1200, height=800, min_size=(700, 500), text_select=True)
    # private_mode=False keeps the page's saved settings between launches.
    webview.start(private_mode=False, storage_path=str(DATA / "webview"), icon=str(icon.ICON))
    if gateway:
        gateway.terminate()


if __name__ == "__main__":
    main()
