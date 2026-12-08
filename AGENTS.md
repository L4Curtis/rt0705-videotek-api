# AGENTS.md — rt0705-videotek-api

Consignes pour toute personne ou tout agent qui fait évoluer ce repo. Lire
aussi le [README](README.md) (routes, modèle de données, diagrammes).

## Rôle du repo

Tiers **données** de l'application web 3 tiers du TP RT0705 « Gestion d'une
vidéothèque » :

```text
navigateur ──HTTP:5000──▶ rt0705-videotek-serveur (Flask + Jinja) ──HTTP/JSON──▶ rt0705-videotek-api (ce repo) ──▶ MongoDB
                                                                                          └──HTTPS──▶ TMDB
```

- Seule l'API accède à MongoDB ; le serveur web passe toujours par elle.
- Toute requête (sauf `GET /api`) doit porter l'en-tête `X-Cle-Serveur` égal à
  `CLE_SERVEUR` (`verifier_cle_serveur`, sinon 401) : seul le serveur web
  connaît cette clé. Ne jamais retirer ce contrôle ni ouvrir une autre route.
- L'API ne gère pas de session. Le serveur web transmet l'utilisateur connecté
  dans l'en-tête `X-Utilisateur-Id` (et `utilisateur_id` dans le corps ou le
  chemin selon la route) ; l'API vérifie qu'il existe (401) et n'est pas bloqué (403).
- Les routes *(admin)* ne vérifient pas le rôle : c'est le serveur web qui le
  fait avant de les appeler (choix de la conception). Le port 5001 publié sur la
  VM ne sert qu'aux tests et reste protégé par la clé.

La conception du TP (fonctionnalités, données, routes, codes de retour) est la
référence : ne pas changer un nom de route, un champ JSON ou un code de retour
sans le reporter dans **les deux repos** (ici + `rt0705-videotek-serveur/api.py`) et
dans les deux README.

## Arborescence

| Fichier | Rôle |
|---|---|
| `app.py` | Routes Flask, validation des champs, règles métier, gestion des erreurs |
| `stockage.py` | Seul accès à MongoDB : `base()`, `prochain_id()`, `inserer()`, `initialiser()` (index), `charger()`, `exporter()` |
| `comptes.py` | Règles des comptes et bcrypt, partagées avec `creer_admin.py` |
| `tmdb.py` | Client TMDB (`rechercher`, `details`), exceptions `TmdbIndisponible` / `TmdbIntrouvable` |
| `creer_admin.py` | Script CLI : créer / réinitialiser un administrateur |
| `charger_donnees.py` | Script CLI : (re)charger la préproduction dans MongoDB |
| `donnees/videotheque_test.json` | Données de préproduction (versionnées, chargées dans MongoDB) |
| `tests/test_api.py`, `tests/conftest.py` | Tests pytest |
| `tests/tests_curl.sh` | Scénario curl sur l'API lancée |
| `Dockerfile` | Image commune `videotek-flask:2.0` — **identique** à celle de rt0705-videotek-serveur |
| `docker-compose.yml` | API seule + MongoDB, port 5001 (le compose global est dans rt0705-videotek-serveur) |

## Commandes

```bash
cp .env.example .env                              # MONGO_*, CLE_SERVEUR, TMDB_CLE
docker compose up -d --build                      # MongoDB + API sur http://localhost:5001/api
docker compose exec api python charger_donnees.py # (re)charger la préproduction
docker compose exec api python -m pytest -v       # tests (base videotek_tests)
./tests/tests_curl.sh                             # scénario curl (API lancée)
docker compose exec api python creer_admin.py <nom_utilisateur>
docker compose logs -f api
```

Sans Docker : `pip install -r requirements.txt`, un MongoDB local, puis
`MONGO_HOTE=localhost MONGO_BASE=videotek_preprod CLE_SERVEUR=… flask --app app run --port 5001`.

## Conventions

- **Français partout** : noms de variables, fonctions, routes, champs JSON,
  messages d'erreur, commentaires, messages de commit.
- Champs JSON en `snake_case` sans accents (`date_retour_prevue`), dans l'ordre
  de la conception (`app.json.sort_keys = False`). Valeur facultative absente : `null`.
- Dates : chaînes `AAAA-MM-JJ`, calculées en heure de Paris (`aujourdhui()`).
- Identifiant d'un nouvel objet : `stockage.prochain_id("collection")` (compteur atomique).
- Erreurs : lever `erreur(code, "message")` ; la réponse est toujours
  `{"erreur": "message"}`. Codes : 400 invalide, 401 identifiants, **403 réservé au
  compte bloqué** (le serveur web vide alors la session), 404 inexistant,
  409 conflit, 502 TMDB, 503 MongoDB injoignable (`PyMongoError`). Ne jamais
  utiliser 403 pour un autre cas.
- Valeur de `type` d'un support : `"physique"` ou `"numérique"` (avec accent ;
  `"numerique"` est accepté en entrée).

## Règles de la base (à respecter)

1. Toujours passer par `bdd()` / `stockage` : aucun autre module ne crée de
   `MongoClient`, aucun chemin ni identifiant de base en dur (`MONGO_*`).
2. Ne jamais renvoyer l'`_id` de MongoDB ni le haché du mot de passe :
   projections `SANS_ID` et `SANS_MOT_DE_PASSE`.
3. L'unicité est garantie par les **index uniques** de `stockage.initialiser()` ;
   traduire `DuplicateKeyError` en 409. Toute nouvelle règle d'unicité = un index.
4. Une modification qui dépend de l'état actuel (réserver un support, rendre un
   emprunt) se fait en **une seule opération atomique** (`find_one_and_update`
   avec la condition dans le filtre), jamais « lire puis écrire ».
5. Comparaisons de texte : collations `SANS_CASSE` / `SANS_CASSE_NI_ACCENTS`,
   pas de `.lower()` sur les données lues.
6. Les appels réseau (TMDB) et le hachage bcrypt se font avant l'écriture ;
   l'index unique protège contre le doublon arrivé entre-temps.

## Règles métier

- Inscription : rôle `utilisateur`, non bloqué ; nom d'utilisateur et e-mail
  uniques (sans tenir compte de la casse) ; mot de passe ≥ 8 caractères et ≤ 72
  octets (limite bcrypt). Le haché n'est **jamais** renvoyé par l'API.
- Aucune route ne donne le rôle administrateur : seulement `creer_admin.py`.
- Emprunt : support **physique** et **disponible**, retour prévu à +14 jours
  (`DUREE_EMPRUNT_JOURS`), le support passe indisponible ; retour par
  l'emprunteur uniquement, une seule fois.
- Un seul avis par utilisateur et par film (le second remplace le premier) ;
  note entière de 1 à 5 ; note moyenne arrondie à 0,1.
- Suppression d'un film refusée (409) si l'un de ses supports est emprunté ;
  sinon cascade : supports, avis, emprunts terminés, listes des utilisateurs.
- Suppression d'un support refusée s'il est emprunté ; un support emprunté ne
  change pas de type et ne peut pas être rendu disponible à la main.
- Catégories uniques sans tenir compte de la casse ni des accents ; une
  catégorie supprimée est retirée des films ; l'import TMDB réutilise une
  catégorie existante de même nom ou la crée.
- Recherche `q` : sous-chaîne du titre ou d'un acteur, sans accents ni casse.
  Tri `titre` (défaut), `note` (meilleures d'abord, sans avis à la fin) ou
  `date_ajout` (récents d'abord).

## Tests

- Toute nouvelle route ou règle s'accompagne de tests dans `tests/test_api.py`.
- Les tests travaillent sur la base **`videotek_tests`**, rechargée avant chaque
  test (fixture `base`) et supprimée à la fin : jamais sur la préproduction ni
  la production. Ils demandent un MongoDB joignable (dans le conteneur `api`).
- Le client de test envoie la clé (`CLE` de `conftest.py`) ; un test qui vérifie
  le refus crée un client sans elle.
- Ne jamais appeler le vrai TMDB dans les tests : simuler `tmdb.requests.get`
  (voir `faux_tmdb`).
- Si une modification change les données de test, mettre à jour les attentes
  des tests et le tableau du README.
- `tests/tests_curl.sh` doit rester vert sur la préproduction.

## Ce qu'il ne faut pas faire

- Committer `.env`, une clé (TMDB, `CLE_SERVEUR`, mot de passe MongoDB) ou un
  export de données réelles.
- Publier le port de MongoDB (27017) ou celui de mongo-express hors de `127.0.0.1`.
- Ajouter une dépendance sans la mettre dans le `Dockerfile` **des deux repos**
  (image commune) et dans `requirements.txt`.
- Copier le code dans l'image : il est monté en volume (`.:/app`).
- Activer le mode debug de Flask (débogueur interactif exposé sur le réseau du lab).

## Git

- Branche `main`, commits courts et thématiques, message en français à
  l'impératif (« Ajoute la route de retour d'un emprunt »).
- Pas de ligne `Co-Authored-By` ni de mention d'outil ou d'assistant dans les
  commits : l'auteur est le titulaire du repo.

## Vérifications avant de terminer

- [ ] `python -m pytest` vert (dans le conteneur ou en local)
- [ ] `./tests/tests_curl.sh` vert sur l'API lancée en préproduction
- [ ] README à jour (tableau des routes, diagrammes Mermaid) si le contrat change
- [ ] `rt0705-videotek-serveur/api.py` et ses tests adaptés si une route change
- [ ] `git status` propre : ni `.env`, ni secret, ni données réelles
