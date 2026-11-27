# HTTP Request Tester

Application locale pour voir **exactement ce qu'un serveur renvoie** à une requête HTTP, en direct
ou via des proxys HTTP/SOCKS5, avec des centaines de tâches simultanées.

- Vraies requêtes HTTP envoyées par un client réseau ([httpx](https://www.python-httpx.org/)) :
  **aucun navigateur n'est lancé et aucun JavaScript de la page n'est exécuté**.
- Moteur **asynchrone** (asyncio) : un pool de workers, une connexion par tâche simultanée,
  un limiteur de débit global. Testé jusqu'à 500 tâches simultanées (≈ 850 req/s sur la démo locale).
- Interface web locale simple (http://127.0.0.1:8000), plus un mode ligne de commande.

> ⚠️ À utiliser uniquement sur des services que vous possédez ou que vous êtes autorisé à tester.

## Fonctionnalités

| Besoin | Ce que fait l'application |
| --- | --- |
| Configurer un test | URL, `GET` ou `HEAD`, en-têtes personnalisés, suivi des redirections (activable, nombre max), délai max, vérification TLS, keep-alive |
| Choisir la connexion | Directe, ou via des proxys `http`, `https`, `socks5`, `socks5h` (DNS résolu par le proxy), avec ou sans authentification |
| Comparer des proxys | Mode **Comparer** : N requêtes via chaque proxy (+ connexion directe en référence) ; mode **Répartir** : N requêtes au total en rotation. Tableau de comparaison : codes HTTP, erreurs, latences min/moy/p50/p95/max |
| Paralléliser | Réglages séparés : nombre total de requêtes, tâches simultanées max (jusqu'à 2 000), requêtes par seconde max |
| Comprendre chaque résultat | En temps réel : proxy utilisé, code HTTP, temps de réponse, taille, URL finale. Détail d'une tâche : en-têtes de réponse et envoyés, chaîne de redirections, aperçu du corps (texte brut), temps jusqu'au premier octet |
| Requêtes sans réponse | Cause précise : erreur DNS, connexion refusée/réinitialisée, réseau injoignable, échec TLS (certificat ou négociation), délai de connexion/lecture/total dépassé, authentification proxy refusée, erreur de proxy, erreur de protocole, trop de redirections… |
| Piloter / exporter | Bouton **Arrêter** (les tâches en vol sont annulées, les suivantes ne partent pas), filtres par connexion et par statut (2xx…5xx, code exact, type d'erreur), export **CSV** ou **JSON** des résultats filtrés |
| Sécurité des identifiants | Mots de passe saisis dans un champ masqué, jamais renvoyés à l'interface (affichés `user:••••@hôte`), masqués dans les journaux et les exports ; fichiers de proxys, `.env` et journaux exclus de git |

## Installation

Prérequis : **Python 3.10 ou plus récent**.

Linux / macOS :

```bash
git clone https://github.com/AlphaB185/http-request-tester.git
```

```bash
cd http-request-tester
```

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

Windows (PowerShell) : remplacez l'activation par `.venv\Scripts\Activate.ps1` et utilisez `python` au lieu de `python3`.

## Lancement

```bash
python run.py
```

Ouvrez ensuite **http://127.0.0.1:8000** dans votre navigateur (ou lancez `python run.py --open`).
`Ctrl+C` arrête l'application.

Options utiles :

| Option | Effet |
| --- | --- |
| `--port 9000` | Port de l'interface (défaut 8000) |
| `--host 0.0.0.0` | Écouter sur le réseau (pas d'authentification : réseau de confiance uniquement) |
| `--proxies-file mes-proxys.txt` | Charger des proxys au démarrage (défaut : `proxies.txt` s'il existe) |
| `--no-demo` | Ne pas lancer l'environnement de démonstration |
| `--demo-port 8765` | Port du serveur de démo (les proxys de démo utilisent +1 et +2) |
| `--log-requests` | Journaliser chaque requête dans `logs/httptester.log` (identifiants masqués) |

Ces réglages peuvent aussi être placés dans un fichier `.env` (voir `.env.example`).

## Exemple de test sur localhost (premier lancement)

`python run.py` démarre aussi un **environnement de démonstration 100 % local** (127.0.0.1) :

| Service | Adresse |
| --- | --- |
| Serveur cible | `http://127.0.0.1:8765` — routes `/ok`, `/json`, `/random`, `/slow?ms=1500`, `/status/418`, `/redirect/3`, `/headers`, `/ip`, `/large?kb=500`, `/drop` |
| Proxy HTTP (auth) | `http://demo:demo-pass@127.0.0.1:8766` |
| Proxy SOCKS5 (auth) | `socks5://demo:demo-pass@127.0.0.1:8767` |

Les trois proxys de démo (dont un volontairement configuré avec un **mauvais mot de passe**) sont
pré-enregistrés et l'exemple est pré-rempli dans le formulaire. Pour le vérifier :

1. Ouvrez http://127.0.0.1:8000 : le formulaire contient déjà l'exemple
   (sinon cliquez **Charger l'exemple localhost**).
   - URL `http://127.0.0.1:8765/random` (statut aléatoire 200/201/404/500/503, latence variable)
   - Connexion **Via proxys**, mode **Comparer**, connexion directe ajoutée en référence
   - 200 requêtes par connexion, 50 simultanées, débit illimité
2. Cliquez **▶ Lancer le test**. Résultat attendu (≈ 2 s) :
   - *Direct*, *Démo HTTP* et *Démo SOCKS5* : 200 réponses chacun, mélange de 2xx/4xx/5xx ;
   - *Démo SOCKS5 (mauvais mot de passe)* : 200 tâches **sans réponse**, cause
     « Authentification proxy refusée ».
3. Cliquez une ligne du tableau **Tâches** pour voir les en-têtes, les redirections et le corps.
4. Essayez d'autres URL proposées dans le champ URL : `/redirect/3` (chaîne de redirections),
   `/headers` (le proxy HTTP ajoute un en-tête `Via`), `/slow?ms=1500` avec un délai max de 1 s
   (délai dépassé), `/drop` (connexion fermée sans réponse), `http://127.0.0.1:8774/` (connexion refusée).
5. Filtrez par connexion ou par statut, puis **Export CSV** / **Export JSON**.

### Même exemple en ligne de commande

Dans un second terminal (l'application ou `python -m httptester.demo` doit tourner) :

```bash
python -m httptester.cli http://127.0.0.1:8765/random -n 200 -c 50 --compare --direct --proxy http://demo:demo-pass@127.0.0.1:8766 --proxy socks5://demo:demo-pass@127.0.0.1:8767
```

Sortie attendue (les chiffres varient, `/random` étant aléatoire) :

```
GET http://127.0.0.1:8765/random — état : finished — 600 terminées en 1.5 s (400 req/s), 600 réponses, 0 sans réponse
Route                                           OK %   moy ms   p95 ms  statuts / erreurs
Direct (sans proxy)                               64      317      498  200×159 201×34 404×43 500×27 503×37
http://demo:••••@127.0.0.1:8766                   57      380      514  200×146 201×26 404×40 500×42 503×46
socks5://demo:••••@127.0.0.1:8767                 63      438      673  200×146 201×43 404×38 500×36 503×37
```

Toutes les options : `python -m httptester.cli --help` (`-X HEAD`, `-H "Nom: valeur"`, `-r` req/s,
`-t` délai, `--no-follow`, `--insecure`, `--proxies-file`, `--json fichier.json`, `--csv fichier.csv`…).

## Utiliser vos proxys

- **Interface** : section *2. Connexion* → *Via proxys* → *Ajouter un proxy* (mot de passe dans un
  champ masqué) ou *Importer une liste* (zone de texte masquée, vidée après l'import, ou import d'un fichier).
- **Fichier** : copiez `examples/proxies.example.txt` en `proxies.txt` (ignoré par git) et lancez
  `python run.py` ; les proxys sont chargés au démarrage.

Formats acceptés, une ligne par proxy (texte après un espace = libellé) :

```
socks5://utilisateur:motdepasse@hôte:1080 Mon-libellé
http://hôte:3128
hôte:port:utilisateur:motdepasse
```

Utilisez `socks5h://` pour que le proxy résolve lui-même les noms de domaine.

## Lire les résultats

- **Temps (ms)** : du début de la requête à la fin de la lecture du corps (redirections comprises).
  Le détail indique aussi le temps jusqu'à la réception des en-têtes.
- **Taille** : octets du corps décodé. La lecture s'arrête à 5 Mo ; l'aperçu affiche les
  premiers octets (4 Ko par défaut, réglable dans *Options avancées*).
- **Keep-alive** : chaque tâche simultanée garde sa propre connexion et la réutilise ;
  décochez l'option pour ouvrir une nouvelle connexion à chaque requête (mesure le coût TCP/TLS).
- **Direct** signifie vraiment direct : les variables d'environnement `HTTP(S)_PROXY` du système sont ignorées.
- Les résultats sont gardés en mémoire (20 derniers tests, menu *Tests précédents*) : exportez-les
  pour les conserver. Limites : 100 000 requêtes par test, 2 000 tâches simultanées.

## Journaux

`logs/httptester.log` (rotation à 5 Mo) contient le démarrage/la fin de chaque test et, avec
`--log-requests`, une ligne par requête. Un filtre masque tout identifiant (`user:••••@`,
en-têtes `Authorization`, mots de passe enregistrés) avant écriture. Le dossier `logs/` est ignoré par git.

## Tests automatisés

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest -q
```

Les tests démarrent l'environnement de démo sur les ports 18765-18767 et vérifient notamment :
redirections, `HEAD`, erreurs DNS/refus/TLS/délai/protocole, proxys HTTP et SOCKS5 (avec et sans
bon mot de passe), modes comparer/répartir, limite de débit, limite de concurrence,
500 tâches simultanées, arrêt en cours de test, exports sans mot de passe.

## Structure

```
run.py                    point d'entrée (interface + démo)
httptester/engine.py      moteur asynchrone (workers, limiteur de débit, statistiques)
httptester/errors.py      classification des échecs (DNS, TLS, refus, délais…)
httptester/proxies.py     analyse et stockage des proxys
httptester/redact.py      masquage des secrets (affichage, journaux, exports)
httptester/server.py      API FastAPI
httptester/exporter.py    export CSV / JSON
httptester/cli.py         mode ligne de commande
httptester/demo.py        serveur cible + proxys HTTP/SOCKS5 de démonstration
httptester/static/        interface web (HTML/CSS/JS sans dépendance)
tests/                    tests pytest
```

L'API est documentée sur http://127.0.0.1:8000/api/docs.
