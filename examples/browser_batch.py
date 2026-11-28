#!/usr/bin/env python3
"""Test par lot d'une liste d'URL via Chrome + proxy à rotation de session.

Cas d'usage réel : un endpoint qui répond ``{"response":"dynamic_block"}`` à
tout client non navigateur (WAF Akamai). Le même endpoint, appelé par
``fetch()`` depuis Chrome avec une IP résidentielle fraîche, renvoie le vrai
résultat — ici un booléen littéral ``true`` / ``false``.

    python examples/browser_batch.py \
        --links liens.txt \
        --proxy-file proxys.txt \
        --browsers 4 --per-ip 5 \
        --limit 1000 \
        --out resultats.csv --true-out true.txt

``proxys.txt`` : une ligne ``hôte:port:utilisateur:mot_de_passe`` (le gabarit de
session est déduit de l'identifiant réel, ``sid-<n>`` → ``sid-{sid}``).
Les codes déjà testés sont relus dans ``--out`` : le script reprend où il s'est
arrêté.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from httptester.browserfetch import ChromeBrowser  # noqa: E402
from httptester.relay import Upstream  # noqa: E402
from httptester.rotation import SessionRotator  # noqa: E402

log = logging.getLogger("browser_batch")

CODE_RE = re.compile(r"code=([A-Za-z0-9]+)")


def load_codes(path: Path, limit: int | None) -> tuple[list[str], dict[str, str]]:
    links = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    pairs = []
    for link in links:
        match = CODE_RE.search(link)
        key = match.group(1) if match else link
        pairs.append((key, link))
    if limit:
        pairs = pairs[:limit]
    return [k for k, _ in pairs], dict(pairs)


def load_done(path: Path) -> dict[str, str]:
    done: dict[str, str] = {}
    if not path.is_file():
        return done
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.reader(handle, delimiter=";"):
            if len(row) >= 2 and row[1] in ("TRUE", "FALSE"):
                done[row[0]] = row[1]
    return done


def read_proxy_list(path: Path) -> list[Upstream]:
    """Toutes les lignes du fichier, dans l'ordre (sessions distinctes)."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            try:
                out.append(Upstream.from_line(line))
            except ValueError:
                continue
    if not out:
        raise SystemExit("aucun proxy exploitable dans le fichier")
    return out


def read_proxy_file(path: Path) -> tuple[Upstream, SessionRotator]:
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        upstream = Upstream.from_line(line)
        return upstream, SessionRotator.from_reference(upstream.username)
    raise SystemExit("aucun proxy exploitable dans le fichier")


async def worker(
    browser: ChromeBrowser,
    upstream: Upstream,
    rotator: SessionRotator,
    queue: asyncio.Queue,
    links: dict[str, str],
    out_path: Path,
    true_path: Path,
    stats: dict[str, int],
    limit_per_ip: int,
    next_upstream,
) -> None:
    out = out_path.open("a", encoding="utf-8", newline="")
    writer = csv.writer(out, delimiter=";", lineterminator="\n")
    true_file = true_path.open("a", encoding="utf-8")

    while True:
        try:
            code = queue.get_nowait()
        except asyncio.QueueEmpty:
            break

        for attempt in range(8):
            await browser.rotate_session(next_upstream())
            # nouvelle IP : pas de rechargement (12 s perdues) — le fetch part
            # directement par le nouveau tunnel ; on ne recharge qu'au demarrage
            await asyncio.sleep(random.uniform(0.8, 1.6))
            result = await browser.fetch(links[code], timeout=9.0)
            verdict = result.verdict
            if verdict is None:
                stats["blocked"] += 1
                continue
            rotator.consume()
            label = "TRUE" if verdict else "FALSE"
            stats[label] += 1
            writer.writerow([code, label, browser.name, f"{result.elapsed:.3f}"])
            out.flush()
            if verdict:
                true_file.write(code + "\n")
                true_file.flush()
            break
        else:
            stats["unresolved"] += 1
            writer.writerow([code, "BLOCK", browser.name, ""])
            out.flush()

        await asyncio.sleep(0.8)

    out.close()
    true_file.close()


async def run(args: argparse.Namespace) -> None:
    src = Path(args.links)
    out_path = Path(args.out)
    true_path = Path(args.true_out)

    codes, links = load_codes(src, args.limit)
    done = load_done(out_path)
    todo = [c for c in codes if c not in done]
    log.info("%s codes, %s déjà faits, %s à tester", len(codes), len(done), len(todo))
    if not todo:
        return

    proxies = read_proxy_list(Path(args.proxy_file))
    base, rotator = read_proxy_file(Path(args.proxy_file))
    rotator.quota = args.per_ip
    cursor = {"i": 0}

    def next_upstream() -> Upstream:
        """Session suivante : ligne du fichier si dispo, sinon sid aleatoire."""
        if len(proxies) > 1:
            cursor["i"] += 1
            return proxies[cursor["i"] % len(proxies)]
        return Upstream(base.host, base.port, rotator.next_username(force=True), base.password)

    log.info("%s sessions disponibles dans le fichier", len(proxies))

    queue: asyncio.Queue = asyncio.Queue()
    for code in todo:
        queue.put_nowait(code)

    stats = {"TRUE": 0, "FALSE": 0, "blocked": 0, "unresolved": 0}
    browsers = []
    for index in range(args.browsers):
        browser = ChromeBrowser(
            name=f"chrome{index + 1}",
            upstream=Upstream(base.host, base.port, rotator.next_username(), base.password),
            profile_dir=Path(args.profile_root) / f"profile{index + 1}",
            start_url=args.start_url,
            cdp_port=args.cdp_base + index,
            headless=args.headless,
        )
        try:
            await browser.start()
        except Exception as exc:  # port CDP pris par un Chrome residuel
            log.warning("%s: demarrage KO (%s), nouvel essai sur le port %s", browser.name, exc, browser.cdp_port + 50)
            browser.cdp_port += 50
            try:
                await browser.start()
            except Exception as exc2:
                log.error("%s abandonne: %s", browser.name, exc2)
                continue
        browsers.append(browser)
        log.info("%s prêt (CDP %s)", browser.name, browser.cdp_port)

    try:
        await asyncio.gather(*[
            worker(b, base, rotator, queue, links, out_path, true_path, stats, args.per_ip, next_upstream)
            for b in browsers
        ])
    finally:
        for browser in browsers:
            await browser.stop()

    log.info("terminé : %s", stats)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--links", required=True, help="fichier d'URL, une par ligne")
    parser.add_argument("--proxy-file", required=True, help="hôte:port:utilisateur:mot_de_passe")
    parser.add_argument("--browsers", type=int, default=4)
    parser.add_argument("--per-ip", type=int, default=5, help="requêtes avant changement d'IP")
    parser.add_argument("--limit", type=int, default=0, help="ne tester que les N premiers codes")
    parser.add_argument("--start-url", default="https://www.ticketmaster.fr/")
    parser.add_argument("--cdp-base", type=int, default=9300)
    parser.add_argument("--profile-root", default=".browser-profiles")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--out", default="resultats.csv")
    parser.add_argument("--true-out", default="true.txt")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    args.limit = args.limit or None

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
