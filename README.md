# HTTP Request Tester

Application locale pour voir **exactement ce qu'un serveur renvoie** à une requête HTTP, en direct
ou via des proxys HTTP/SOCKS5, avec des centaines de tâches simultanées.

- Vraies requêtes HTTP envoyées par un client réseau ([httpx](https://www.python-httpx.org/)) :
  **aucun navigateur n'est lancé et aucun JavaScript de la page n'est exécuté**.
- Moteur **asynchrone** (asyncio) : un pool de workers, une connexion par tâche simultanée,
  un limiteur de débit global. Testé jusqu'à 500 tâches simultanées (≈ 850 req/s sur la démo locale),
et 3 000 tâches en deux étapes à 300 simultanées (sessions isolées, toutes `true`).
- Interface web locale simple (http://127.0.0.1:8000), plus un mode ligne de commande.

> ⚠️ À utiliser uniquement sur des services que vous possédez ou que vous êtes autorisé à tester.

## Fonctionnalités

| Besoin | Ce que fait l'application |
| --- | --- |
| Configurer un test | URL 1 (initialisation de session) et URL 2 facultative (requête vérifiée), `GET` ou `HEAD`, en-têtes personnalisés, suivi des redirections (activable, nombre max), délai max, vérification TLS, keep-alive |
| Critère de réussite | Chaque tâche renvoie **`true`** ou **`false`** : statuts acceptés (défaut `2xx`) et, en option, une valeur JSON attendue (ex. `{"success": true}`) ; une erreur réseau donne `false` avec l'**étape en échec** |
| Session et cookies | Chaque tâche a sa propre session : les cookies reçus à l'étape 1 (redirections comprises) sont conservés et renvoyés à l'étape 2, via le même proxy, selon leur domaine, chemin et attribut `Secure` ; leurs **valeurs ne sont jamais affichées** |
| Choisir la connexion | Directe, ou via des proxys `http`, `https`, `socks5`, `socks5h` (DNS résolu par le proxy), avec ou sans authentification |
| Comparer des proxys | Mode **Comparer** : N requêtes via chaque proxy (+ connexion directe en référence) ; mode **Répartir** : N requêtes au total en rotation. Tableau de comparaison : codes HTTP, erreurs, latences min/moy/p50/p95/max |
| Paralléliser | Réglages séparés : nombre de tâches, tâches simultanées max (jusqu'à 2 000), requêtes HTTP par seconde max |
| Comprendre chaque résultat | En temps réel : proxy utilisé, code HTTP, temps de réponse, taille, URL finale. Détail d'une tâche : en-têtes de réponse et envoyés, chaîne de redirections, aperçu du corps (texte brut), temps jusqu'au premier octet |
| Requêtes sans réponse | Cause précise : erreur DNS, connexion refusée/réinitialisée, réseau injoignable, échec TLS (certificat ou négociation), délai de connexion/lecture/total dépassé, authentification proxy refusée, erreur de proxy, erreur de protocole, trop de redirections… |
| Piloter / exporter | Bouton **Arrêter** (les tâches en vol sont annulées, les suivantes ne partent pas), filtres par connexion, par résultat (`true`/`false`), par étape en échec et par statut (2xx…5xx, code exact, type d'erreur), export **CSV** ou **JSON** des résultats filtrés |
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

## Scénario en deux étapes et critère de réussite

Pour chaque tâche :

1. **URL 1 — initialisation de la session.** Le client appelle l'URL 1 avec une session neuve, propre
   à la tâche. Les cookies reçus sont conservés automatiquement, y compris ceux posés par une
   réponse de redirection intermédiaire.
2. **URL 2 — requête vérifiée.** Le client appelle l'URL 2 avec la **même session et le même proxy**.
   Il transmet lui-même les cookies applicables selon leur **domaine**, leur **chemin** et l'attribut
   **`Secure`** (un cookie `Secure` n'est envoyé qu'en HTTPS). L'étape 2 est lancée même si l'URL 1
   répond 4xx/5xx : seule une erreur réseau l'empêche.
3. **Résultat :** `true` si la réponse de l'URL 2 satisfait le critère, sinon `false`.

| Critère | Valeur | Exemples |
| --- | --- | --- |
| Statuts HTTP acceptés | Défaut `2xx` | `2xx` · `200` · `200,204` · `200-299` · `2xx,302` |
| Valeur JSON attendue | Facultative | `{"success": true}` · `{"data": {"etat": "actif"}}` |

La valeur JSON est comparée en **correspondance partielle** : chaque clé indiquée doit exister avec
exactement la même valeur (les autres clés de la réponse sont ignorées ; `true` ≠ `1`). Ainsi une
réponse `200` contenant `{"success": false}` renvoie bien **`false`**, tout comme une réponse qui
n'est pas du JSON.

Si une **erreur réseau** (DNS, refus, TLS, délai, proxy…) empêche l'une des deux requêtes d'aboutir,
la tâche renvoie `false` et indique séparément l'**étape en échec** (`failed_step` = 1 ou 2) et sa cause.
Si l'étape 1 échoue, l'étape 2 n'est pas lancée.

Sans URL 2, chaque tâche ne fait qu'une requête et le critère s'applique à sa réponse.

**Cookies et confidentialité.** L'interface, les journaux et les exports n'indiquent que les **noms**
des cookies (envoyés, reçus, cookies de la session avec domaine/chemin/Secure/HttpOnly). Les valeurs
sont masquées (`demo_session=••••`) dans les en-têtes, et retirées des aperçus de corps et des messages
d'erreur. En mode deux URL, un en-tête `Cookie` personnalisé est refusé, car il remplacerait les cookies
de la session.

**Débit.** Une tâche à deux URL envoie deux requêtes HTTP ; la limite « Req/s max » compte chaque
requête. Les tâches simultanées utilisent chacune leur propre connexion et leur propre jar de cookies.

## Exemple de test sur localhost (premier lancement)

`python run.py` démarre aussi un **environnement de démonstration 100 % local** (127.0.0.1) :

| Service | Adresse |
| --- | --- |
| Serveur cible | `http://127.0.0.1:8765` — voir la liste des routes ci-dessous |
| Proxy HTTP (auth) | `http://demo:demo-pass@127.0.0.1:8766` |
| Proxy SOCKS5 (auth) | `socks5://demo:demo-pass@127.0.0.1:8767` |

Routes du serveur cible :

| Route | Réponse |
| --- | --- |
| `/cookie/set` | Pose le cookie `demo_session` (Path=/, HttpOnly). Options : `?redirect=/ok` (cookie posé sur une redirection 302), `&path=/prive`, `&secure=1`, `&unique=1` (nom unique), `&name=…` |
| `/cookie/check` | `200` + `{"success": true}` **seulement** si le cookie `demo_session` émis par ce serveur est reçu, sinon `200` + `{"success": false}` |
| `/cookie/count` | `{"success": true}` si exactement un cookie `demo_session*` est reçu (contrôle de l'isolement des sessions) |
| `/ok`, `/json`, `/random`, `/slow?ms=1500`, `/status/418`, `/redirect/3`, `/headers`, `/ip`, `/large?kb=500`, `/drop` | Réponses de test (statut aléatoire, lenteur, redirections, écho des en-têtes, fermeture sans réponse…) |

Les trois proxys de démo (dont un volontairement configuré avec un **mauvais mot de passe**) sont
pré-enregistrés et l'exemple est pré-rempli dans le formulaire. Pour le vérifier :

1. Ouvrez http://127.0.0.1:8000 : le formulaire contient déjà l'exemple
   (sinon cliquez **Charger l'exemple localhost**).
   - URL 1 `http://127.0.0.1:8765/cookie/set` → URL 2 `http://127.0.0.1:8765/cookie/check`
   - Critère : statuts `2xx` et JSON `{"success": true}`
   - Connexion **Via proxys**, mode **Comparer**, connexion directe ajoutée en référence
   - 200 tâches par connexion, 50 simultanées, débit illimité
2. Cliquez **▶ Lancer le test**. Résultat attendu (≈ 2 s) :
   - *Direct*, *Démo HTTP* et *Démo SOCKS5* : 200 **true** chacun (le cookie de l'étape 1 est bien renvoyé) ;
   - *Démo SOCKS5 (mauvais mot de passe)* : 200 **false**, « Étape 1 : Authentification proxy refusée ».
3. Cliquez une ligne : le détail montre les deux étapes, les cookies envoyés et reçus (noms seulement),
   les en-têtes (`cookie: demo_session=••••`), les redirections et le corps de chaque étape.
4. **Contre-épreuve :** remplacez l'URL 1 par `http://127.0.0.1:8765/ok` (aucun cookie) : chaque tâche
   reçoit `200` mais renvoie **false** (« JSON non conforme : « success » = false, attendu true »).
   Essayez aussi `/cookie/set?redirect=/ok` (true : cookie posé pendant une redirection),
   `/cookie/set?secure=1` (false : cookie `Secure` non envoyé en HTTP) et une URL 1 sur un port fermé
   (false, étape 1 en échec).
5. Filtrez par connexion, par résultat ou par étape en échec, puis **Export CSV** / **Export JSON**.

### Même exemple en ligne de commande

Dans un second terminal (l'application ou `python -m httptester.demo` doit tourner) :

```bash
python -m httptester.cli http://127.0.0.1:8765/cookie/set http://127.0.0.1:8765/cookie/check --expect-json '{"success": true}' -n 200 -c 50 --compare --direct --proxy http://demo:demo-pass@127.0.0.1:8766 --proxy socks5://demo:demo-pass@127.0.0.1:8767
```

Sortie attendue (les temps varient) :

```
GET http://127.0.0.1:8765/cookie/set — état : finished — 600 terminées en 1.3 s (460 tâches/s), 600 réponses, 0 sans réponse
Critère : statut 2xx et JSON contenant {"success": true} → true 600 · false 0
Route                                         true %   moy ms   p95 ms  statuts / erreurs
Direct (sans proxy)                              100       88      124  200×200
http://demo:••••@127.0.0.1:8766                  100      150      210  200×200
socks5://demo:••••@127.0.0.1:8767                100      113      183  200×200
```

Pour une seule tâche (`-n 1`), le CLI affiche `Résultat : true — …` ou `Résultat : false — …`.
Le code de sortie vaut `0` si toutes les tâches renvoient `true`, `1` sinon (pratique dans un script) :

```bash
python -m httptester.cli http://127.0.0.1:8765/ok http://127.0.0.1:8765/cookie/check --expect-json '{"success": true}' -n 1
```

Toutes les options : `python -m httptester.cli --help` (`URL1 [URL2]`, `--expect-status 2xx`,
`--expect-json '…'`, `-X HEAD`, `-H "Nom: valeur"`, `-r` req/s, `-t` délai, `--no-follow`, `--insecure`,
`--proxies-file`, `--json fichier.json`, `--csv fichier.csv`…).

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

- **Résultat** : `true` / `false` selon le critère ; la colonne **Code(s)** affiche `étape 1 → étape 2`
  (`ERR` pour une étape sans réponse). La raison d'un `false` est affichée dans la ligne et le détail.
- **Temps (ms)** : durée totale de la tâche (toutes étapes, redirections comprises).
  Le détail indique le temps de chaque étape.
- **Taille** : octets du corps décodé. La lecture s'arrête à 5 Mo ; l'aperçu affiche les
  premiers octets (4 Ko par défaut, réglable dans *Options avancées*).
- **Keep-alive** : chaque tâche simultanée garde sa propre connexion et la réutilise ;
  décochez l'option pour ouvrir une nouvelle connexion à chaque requête (mesure le coût TCP/TLS).
- **Direct** signifie vraiment direct : les variables d'environnement `HTTP(S)_PROXY` du système sont ignorées.
- **Export CSV** : colonnes `success` (true/false), `success_reason`, `failed_step`, `url2`,
  `step1_status_code`, `step1_elapsed_ms`, `step1_error_type`, `cookies` (noms), puis les champs de la
  dernière étape. L'export JSON contient le détail complet des étapes (valeurs de cookies masquées).
- Les résultats sont gardés en mémoire (20 derniers tests, menu *Tests précédents*) : exportez-les
  pour les conserver. Limites : 100 000 tâches par test, 2 000 tâches simultanées.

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
500 tâches simultanées, arrêt en cours de test, exports sans mot de passe, et pour le scénario
en deux étapes : **l'URL 1 pose un cookie et l'URL 2 ne renvoie true que si elle le reçoit**
(`test_cookie_set_by_step1_is_required_by_step2`), cookie posé pendant une redirection, respect de
`Secure` et du chemin, une session par tâche parallèle, passage par proxy, étape en échec,
critère `2xx` par défaut, valeurs de cookies jamais exposées.

## Structure

```
run.py                    point d'entrée (interface + démo)
httptester/engine.py      moteur asynchrone (workers, limiteur de débit, statistiques)
httptester/errors.py      classification des échecs (DNS, TLS, refus, délais…)
httptester/criteria.py    critère de réussite (statuts acceptés, valeur JSON attendue)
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

## Mode navigateur (requêtes exécutées dans Chrome)

Ajouté pour un cas que `httpx` ne peut pas couvrir : un endpoint qui refuse tout
client non navigateur. Exemple mesuré sur Ticketmaster — le même proxy, la même
URL :

| Client | Réponse |
| --- | --- |
| `httpx` / `curl` (direct ou via proxy) | `403 {"response":"dynamic_block"}` |
| `fetch()` exécuté dans Chrome (même proxy, même IP) | `200` + le vrai corps (`true` / `false`) |

Ce n'est donc ni l'IP ni le proxy qui bloquent, mais la **signature TLS et
l'empreinte du client**. D'où un second transport, qui laisse le navigateur
faire la requête.

### Comment ça marche

1. `httptester.relay.AuthRelay` — petit proxy local qui ajoute
   `Proxy-Authorization` pour un proxy amont authentifié (Chrome n'accepte pas
   d'identifiants dans `--proxy-server`). `set_upstream()` permet de changer
   d'IP sans redémarrer le navigateur.
2. `httptester.browserfetch.ChromeBrowser` — lance Chrome avec un profil neuf
   (ni cache ni historique), le relais comme proxy, et expose `fetch()` qui
   exécute `fetch(url)` **dans la page** du site cible (même origine, cookies du
   navigateur) via le protocole CDP. Le résultat porte `status`, `body`,
   `elapsed` et un `verdict` booléen quand le corps est `true` / `false`.
3. `httptester.rotation.SessionRotator` — change le jeton de session du proxy
   (`…-sid-12345678-ttl-60` → nouveau `sid`) tous les N succès.
4. `examples/browser_batch.py` — teste une liste d'URL par lot, reprend après
   interruption (les codes déjà tranchés sont relus dans le CSV), écrit un CSV
   `code;verdict;navigateur;durée` et un fichier des seuls `true`.

```bash
python examples/browser_batch.py     --links liens.txt --proxy-file proxys.txt     --browsers 4 --per-ip 5 --limit 1000     --out resultats.csv --true-out true.txt -v
```

### Limites mesurées (à connaître avant de lancer 5 000 URL)

- **5 requêtes par IP** puis `403 {"response":"block"}` — le quota est par IP,
  pas par navigateur ni par profil.
- Sur un pool résidentiel public, **~85 % des IP tirées sont déjà grillées** :
  chaque rotation coûte une requête pour rien. Débit utile observé : ~0,3
  réponse valide/seconde avec 7 navigateurs.
- Après quelques centaines de requêtes, le site peut renvoyer une vraie
  **`500 ERROR`** à *toutes* les IP, y compris inédites : ce n'est plus un
  blocage, c'est le service qui tombe. Dans ce cas il faut espacer, changer de
  plage d'IP, ou attendre.
- Un navigateur tête-à-tête coûte ~0,8 Go de RAM ; sur une machine de 12 Go,
  **7 à 9 Chrome** est le plafond réaliste (au-delà : `WinError 1455`, fichier
  d'échange saturé).
- Le mode `--headless` est détecté par les WAF et renvoie la page de blocage :
  garder un Chrome fenêtré.

Tests : `python -m pytest tests/test_browser_transport.py` (aucun réseau requis).
