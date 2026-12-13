"""Lanceur de bureau d'ECUTech (application Windows « un clic »).

Démarre le serveur local d'ECUTech et ouvre l'interface dans le navigateur par
défaut. Fermer la fenêtre de la console arrête le serveur.

Utilisé comme point d'entrée du binaire PyInstaller (voir ecutech.spec).
"""
from __future__ import annotations

import socket
import threading
import time
import webbrowser

import uvicorn

from ecutech import PRODUCT_NAME, __version__
from ecutech.web.server import app

HOST = "127.0.0.1"


def _free_port(preferred: int = 8750) -> int:
    for port in (preferred, 8751, 8752, 8760, 8780, 8800):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((HOST, port)) != 0:
                return port
    # dernier recours : port libre attribué par l'OS
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def _open_browser(url: str) -> None:
    # Laisse le serveur démarrer avant d'ouvrir le navigateur.
    for _ in range(40):
        time.sleep(0.25)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((HOST, _PORT)) == 0:
                break
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass


def main() -> None:
    global _PORT
    _PORT = _free_port()
    url = f"http://{HOST}:{_PORT}"
    banner = (
        f"\n  {PRODUCT_NAME}  v{__version__}\n"
        f"  Interface : {url}\n"
        f"  (Gardez cette fenetre ouverte. Fermez-la pour quitter ECUTech.)\n"
    )
    print(banner, flush=True)
    threading.Thread(target=_open_browser, args=(url,), daemon=True).start()
    try:
        uvicorn.run(app, host=HOST, port=_PORT, log_level="warning")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
