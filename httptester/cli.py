"""Mode ligne de commande (sans interface) : python -m httptester.cli URL [options]."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from .engine import Route, TestConfig, TestRun
from .exporter import to_csv, to_json
from .proxies import ProxyParseError, ProxyStore, parse_proxy
from .redact import redact


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m httptester.cli", description="Test HTTP en ligne de commande")
    p.add_argument("url", help="URL 1 : initialise la session (cookies conservés)")
    p.add_argument("url2", nargs="?", help="URL 2 (facultative) : requête vérifiée, dans la même session")
    p.add_argument("-X", "--method", choices=["GET", "HEAD"], default="GET")
    p.add_argument("-H", "--header", action="append", default=[], help='"Nom: valeur" (répétable)')
    p.add_argument("-n", "--requests", type=int, default=10, help="nombre total de requêtes (par route en mode --compare)")
    p.add_argument("-c", "--concurrency", type=int, default=10, help="tâches simultanées max")
    p.add_argument("-r", "--rps", type=float, default=0, help="requêtes par seconde max (0 = illimité)")
    p.add_argument("-t", "--timeout", type=float, default=10)
    p.add_argument("--no-follow", action="store_true", help="ne pas suivre les redirections")
    p.add_argument("--insecure", action="store_true", help="ne pas vérifier les certificats TLS")
    p.add_argument("--no-keepalive", action="store_true", help="nouvelle connexion à chaque requête")
    p.add_argument("--proxy", action="append", default=[], help="URL de proxy (répétable), ex. socks5://user:pass@hôte:1080")
    p.add_argument("--proxies-file", help="fichier de proxys (une ligne par proxy)")
    p.add_argument("--direct", action="store_true", help="ajouter aussi la connexion directe quand des proxys sont fournis")
    p.add_argument("--compare", action="store_true", help="envoyer N requêtes via CHAQUE route au lieu de les répartir")
    p.add_argument("--expect-status", default="2xx",
                   help="statuts acceptés pour la dernière réponse (défaut 2xx ; ex. 200,204 ou 2xx,3xx)")
    p.add_argument("--expect-json", help='valeur JSON attendue dans la dernière réponse, ex. \'{"success": true}\'')
    p.add_argument("--json", dest="json_out", help="exporter les résultats en JSON")
    p.add_argument("--csv", dest="csv_out", help="exporter les résultats en CSV")
    return p


async def run_cli(args: argparse.Namespace) -> int:
    headers = []
    for h in args.header:
        if ":" not in h:
            print(f"En-tête invalide : {h!r}", file=sys.stderr)
            return 2
        k, v = h.split(":", 1)
        headers.append((k.strip(), v.strip()))
    store = ProxyStore()
    try:
        for line in args.proxy:
            store.add(parse_proxy(line))
    except ProxyParseError as exc:
        print(redact(str(exc)), file=sys.stderr)
        return 2
    if args.proxies_file:
        res = store.load_file(args.proxies_file)
        for err in res["errors"]:
            print(f"Ligne {err['line']} ignorée : {err['error']}", file=sys.stderr)
    routes = [Route.from_proxy(p) for p in store.list()]
    if not routes or args.direct:
        routes.insert(0, Route.direct())
    if args.expect_json and args.method == "HEAD":
        print("Un critère JSON demande un corps de réponse : utilisez GET.", file=sys.stderr)
        return 2
    if args.url2 and any(k.lower() == "cookie" for k, _ in headers):
        print("En mode deux URL, retirez l'en-tête Cookie : la session gère les cookies.", file=sys.stderr)
        return 2
    cfg = TestConfig(
        url=args.url,
        url2=args.url2,
        success_status=args.expect_status,
        success_json=args.expect_json,
        method=args.method,
        headers=headers,
        follow_redirects=not args.no_follow,
        total_requests=args.requests,
        concurrency=args.concurrency,
        rate_limit=args.rps,
        timeout=args.timeout,
        verify_tls=not args.insecure,
        keep_alive=not args.no_keepalive,
        proxy_mode="compare" if args.compare and len(routes) > 1 else "rotate",
    )
    try:
        run = TestRun(cfg, routes)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    task = run.start()
    try:
        while not task.done():
            await asyncio.sleep(0.5)
            t = run.summary(force=True)["totals"]
            print(f"\r  {t['completed']}/{t['planned']} terminées · {t['running']} en cours · "
                  f"{t['actual_rps']} tâches/s", end="", file=sys.stderr, flush=True)
    except (KeyboardInterrupt, asyncio.CancelledError):
        run.stop()
        await task
    print(file=sys.stderr)
    summary = run.summary(force=True)
    t = summary["totals"]
    print(f"\n{cfg.method} {cfg.url} — état : {run.state} — {t['completed']} terminées en {t['duration_s']} s "
          f"({t['actual_rps']} tâches/s), {t['responses']} réponses, {t['errors']} sans réponse"
          + (f", {t['cancelled']} annulées, {t['not_started']} non lancées" if run.state == "stopped" else ""))
    print(f"Critère : {run.criterion.describe()} → true {t['true']} · false {t['false']}")
    print(f"{'Route':<45} {'true %':>6} {'moy ms':>8} {'p95 ms':>8}  statuts / erreurs")
    for r in summary["routes"]:
        lat = r["latency_ms"]
        codes = " ".join(f"{k}×{v}" for k, v in r["status_codes"].items())
        errs = " ".join(f"{k}×{v['count']}" for k, v in r["error_types"].items())
        if r["failed_steps"] and run.config.url2:
            errs += " (échec " + ", ".join(f"étape {k}×{v}" for k, v in r["failed_steps"].items()) + ")"
        rate = "-" if r["success_rate"] is None else f"{r['success_rate']:.0f}"
        avg = "-" if lat["avg"] is None else f"{lat['avg']:.0f}"
        p95 = "-" if lat["p95"] is None else f"{lat['p95']:.0f}"
        print(f"{r['label'][:45]:<45} {rate:>6} {avg:>8} {p95:>8}  {codes} {errs}".rstrip())
    if len(run.tasks) == 1 and run.tasks[0]["success"] is not None:
        task = run.tasks[0]
        print(f"Résultat : {'true' if task['success'] else 'false'} — {task['success_reason']}")
    if args.json_out:
        Path(args.json_out).write_text(to_json(run, run.tasks), encoding="utf-8")
        print(f"JSON écrit : {args.json_out}")
    if args.csv_out:
        Path(args.csv_out).write_text(to_csv(run.tasks), encoding="utf-8")
        print(f"CSV écrit : {args.csv_out}")
    # Code de sortie : 0 si toutes les tâches lancées renvoient true, 1 sinon
    return 0 if t["false"] == 0 and t["true"] > 0 and run.state == "finished" else 1


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        sys.exit(asyncio.run(run_cli(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
