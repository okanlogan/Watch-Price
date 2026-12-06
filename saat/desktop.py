"""Masaüstü uygulaması: yerel sunucuyu arka planda açar, arayüzü kendi penceresinde gösterir."""
import ctypes
import logging
import socket
import sys
import threading
import time

import uvicorn

from . import config
from .web.app import app

APP_TITLE = "Saat Karşılaştırma"
_MUTEX_NAME = "SaatKarsilastirmaUygulamasi"
_ERROR_ALREADY_EXISTS = 183
_SERVER_START_TIMEOUT_SECONDS = 30.0
log = logging.getLogger("saatapp")


def _message_box(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, APP_TITLE, 0x40)


def _already_running() -> bool:
    """Tanıtıcı süreç boyunca açık kalır. İki kopya aynı arşivi işaretlemesin."""
    ctypes.windll.kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    return ctypes.windll.kernel32.GetLastError() == _ERROR_ALREADY_EXISTS


def start_server() -> tuple[uvicorn.Server, threading.Thread, str]:
    """Boş bir yerel porta bağlanır. Başka bir uygulama sabit portu tutuyor olabilir."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((config.HOST, 0))
    port = sock.getsockname()[1]
    # Paketli uygulamada stdout yoktur; uvicorn'un kendi günlük ayarı orada hata verir.
    server = uvicorn.Server(uvicorn.Config(app, log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + _SERVER_START_TIMEOUT_SECONDS
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("Yerel sunucu başlatılamadı")
        time.sleep(0.05)
    return server, thread, f"http://{config.HOST}:{port}"


def stop_server(server: uvicorn.Server, thread: threading.Thread) -> None:
    server.should_exit = True
    thread.join(timeout=8)


def main() -> int:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=config.DATA_DIR / "uygulama.log", level=logging.WARNING,
                        encoding="utf-8", format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if _already_running():
        _message_box("Saat Karşılaştırma zaten açık.")
        return 0
    try:
        server, thread, url = start_server()
    except Exception:
        log.exception("Sunucu başlatılamadı")
        _message_box(f"Uygulama başlatılamadı. Ayrıntılar: {config.DATA_DIR / 'uygulama.log'}")
        return 1
    try:
        import webview  # noqa: PLC0415 - pencere kütüphanesi yalnız pencere açılırken gerekir (sunucu testleri onsuz çalışır)

        webview.create_window(APP_TITLE, url, width=1180, height=820, min_size=(420, 600))
        webview.start(gui="edgechromium", private_mode=False,
                      storage_path=str(config.DATA_DIR / "webview"))
    except Exception:
        log.exception("Pencere açılamadı")
        # Yedek yol: arayüz varsayılan tarayıcıda açılır; sunucu bu mesaj kutusu kapanana dek çalışır.
        import webbrowser  # noqa: PLC0415

        if webbrowser.open(url):
            _message_box("Uygulama penceresi açılamadı (Microsoft Edge WebView2 gerekli), arayüz tarayıcıda "
                         "açıldı.\n\nİşin bitince Tamam'a bas: uygulama kapanır.\n\n"
                         f"Ayrıntılar: {config.DATA_DIR / 'uygulama.log'}")
            return 0
        _message_box("Pencere açılamadı. Bilgisayarda Microsoft Edge WebView2 kurulu olmalı.\n\n"
                     f"Ayrıntılar: {config.DATA_DIR / 'uygulama.log'}")
        return 1
    finally:
        stop_server(server, thread)
    return 0


if __name__ == "__main__":
    sys.exit(main())
