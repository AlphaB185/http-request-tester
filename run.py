#!/usr/bin/env python3
"""Point d'entrée : lance l'interface web locale (et l'environnement de démo).

    python run.py                 # interface sur http://127.0.0.1:8000 + démo locale
    python run.py --no-demo       # sans serveur/proxys de démonstration
    python run.py --proxies-file mes-proxys.txt
"""

from __future__ import annotations

import argparse
import atexit
import logging
import subprocess
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _load_dotenv(path: Path) -> None:
    """Chargement minimal d'un fichier .env (KEY=VALUE), sans dépendance."""
    import os

    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main() -> None:
    import os

    _load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="HTTP Request Tester — interface locale")
    parser.add_argument("--host", default=os.getenv("HRT_HOST", "127.0.0.1"), help="adresse d'écoute (défaut 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.getenv("HRT_PORT", "8000")))
    parser.add_argument("--proxies-file", default=os.getenv("HRT_PROXIES_FILE", "proxies.txt"),
                        help="fichier de proxys à charger au démarrage (ignoré s'il n'existe pas)")
    parser.add_argument("--no-demo", action="store_true", help="ne pas lancer le serveur et les proxys de démo")
    parser.add_argument("--demo-port", type=int, default=8765, help="port du serveur cible de démo (proxys : +1, +2)")
    parser.add_argument("--log-dir", default=os.getenv("HRT_LOG_DIR", "logs"))
    parser.add_argument("--log-requests", action="store_true", help="journaliser chaque requête (masqué)")
    parser.add_argument("--open", action="store_true", help="ouvrir le navigateur au démarrage")
    args = parser.parse_args()

    import uvicorn

    from httptester.logsetup import setup_logging
    from httptester.proxies import Proxy, ProxyStore
    from httptester.server import create_app

    setup_logging(args.log_dir)
    log = logging.getLogger("httptester")
    store = ProxyStore()

    proxies_file = Path(args.proxies_file)
    if proxies_file.is_file():
        result = store.load_file(proxies_file)
        log.info("%d proxy(s) chargé(s) depuis %s (%d erreur(s))",
                 len(result["added"]), proxies_file, len(result["errors"]))

    example = None
    if not args.no_demo:
        from httptester import demo

        t, hp, sp = args.demo_port, args.demo_port + 1, args.demo_port + 2
        proc = subprocess.Popen(
            [sys.executable, "-m", "httptester.demo", "--target-port", str(t),
             "--http-proxy-port", str(hp), "--socks-port", str(sp)],
            cwd=ROOT,
        )
        atexit.register(proc.terminate)
        demo_http = Proxy("http", "127.0.0.1", hp, demo.DEMO_USER, demo.DEMO_PASSWORD, "Démo HTTP")
        demo_socks = Proxy("socks5", "127.0.0.1", sp, demo.DEMO_USER, demo.DEMO_PASSWORD, "Démo SOCKS5")
        demo_bad = Proxy("socks5", "127.0.0.1", sp, "intrus", "mauvais-mdp", "Démo SOCKS5 (mauvais mot de passe)")
        for p in (demo_http, demo_socks, demo_bad):
            store.add(p)
        example = {
            "url": f"http://127.0.0.1:{t}/cookie/set",
            "url2": f"http://127.0.0.1:{t}/cookie/check",
            "success_status": "2xx",
            "success_json": '{"success": true}',
            "method": "GET",
            "headers": [["User-Agent", "http-request-tester/1.0"], ["Accept", "*/*"]],
            "follow_redirects": True,
            "total_requests": 200,
            "concurrency": 50,
            "rate_limit": 0,
            "timeout": 10,
            "connection": "proxies",
            "proxy_mode": "compare",
            "include_direct": True,
            "proxy_ids": [demo_http.id, demo_socks.id, demo_bad.id],
            "other_urls": [
                f"http://127.0.0.1:{t}/random",
                f"http://127.0.0.1:{t}/ok",
                f"http://127.0.0.1:{t}/cookie/set?redirect=/ok",
                f"http://127.0.0.1:{t}/cookie/set?secure=1",
                f"http://127.0.0.1:{t}/cookie/check",
                f"http://127.0.0.1:{t}/redirect/3",
                f"http://127.0.0.1:{t}/headers",
                f"http://127.0.0.1:{t}/slow?ms=1500",
                f"http://127.0.0.1:{t}/drop",
                f"http://127.0.0.1:{t + 9}/",
            ],
        }
        log.info("Démo : cible http://127.0.0.1:%d — proxys HTTP :%d et SOCKS5 :%d", t, hp, sp)

    app = create_app(store, example=example, log_requests=args.log_requests)
    url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}"
    log.info("Interface disponible sur %s", url)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("Écoute sur %s : l'interface n'a pas d'authentification, restez sur un réseau de confiance.", args.host)
    if args.open:
        webbrowser.open(url)
    uvicorn.run(app, host=args.host, port=args.port, log_config=None, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
