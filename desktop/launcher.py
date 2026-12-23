"""Run the bundled FAS service in a Windows WebView2 window."""

import ctypes
import logging
from os import environ
from pathlib import Path
import socket
from threading import Thread
from time import monotonic, sleep

import uvicorn
import webview


APP_NAME = "Fusion Automation System"
APP_ICON = Path(__file__).resolve().parents[1] / "web" / "static" / "fas.ico"
DATA_DIR = Path(environ.get("FAS_DESKTOP_DATA_DIR") or (
    Path(environ.get("LOCALAPPDATA", Path.home())) / "FusionAutomationSystem"
))


def run():
    environ.setdefault("FAS_DEVICE_REGISTRY", str(DATA_DIR / "devices.json"))
    environ.setdefault("FAS_AI_AUDIT_FILE", str(DATA_DIR / "ai-audit.jsonl"))
    environ.setdefault("FAS_AI_ENV_FILE", str(DATA_DIR / ".env"))
    from backend.main import app

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, access_log=False, log_config=None, timeout_graceful_shutdown=2,
        ))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 10
            while not server.started:
                if not worker.is_alive() or monotonic() >= deadline:
                    raise RuntimeError("本地演示服务启动失败。")
                sleep(0.05)
            homepage = f"http://127.0.0.1:{port}/"
            logging.info("Desktop service ready at %s", homepage)
            webview.settings["ALLOW_DOWNLOADS"] = True
            webview.create_window(APP_NAME, homepage, width=1280, height=840, min_size=(760, 520))
            webview.start(gui="edgechromium", private_mode=True, icon=str(APP_ICON))
        finally:
            server.should_exit = True
            worker.join(timeout=4)


def main():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=DATA_DIR / "desktop.log", encoding="utf-8", level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s")
        run()
    except Exception:
        logging.exception("Desktop launch failed")
        ctypes.windll.user32.MessageBoxW(
            None, f"无法启动 FAS。请确认已安装 Microsoft Edge WebView2 Runtime。\n日志位于 {DATA_DIR}",
            APP_NAME, 0x10,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
