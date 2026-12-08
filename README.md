# rt0705-videotek-api — tiers données de la vidéothèque

[![Tests](https://github.com/L4Curtis/rt0705-videotek-api/actions/workflows/tests.yml/badge.svg)](https://github.com/L4Curtis/rt0705-videotek-api/actions/workflows/tests.yml)

API REST Flask du TP **RT0705 « Gestion d'une vidéothèque »**. C'est le
**tiers d'accès aux données** d'une application web 3 tiers : elle seule accède
à la base **MongoDB**, applique les règles métier et interroge TMDB pour
importer des films. Le tiers présentation (site web) est dans le repo
[rt0705-videotek-serveur](https://github.com/L4Curtis/rt0705-videotek-serveur).

- Python 3.12 + Flask, échanges en JSON, données dans **MongoDB** (documents
  JSON stockés en BSON) avec la bibliothèque pymongo
- Mots de passe hachés avec **bcrypt** ; seul le serveur web peut appeler l'API
  (clé partagée dans l'en-tête `X-Cle-Serveur`)
- Exécutée dans un conteneur Docker (image commune `videotek-flask:2.0`), à côté
  d'un conteneur `mongo`

## Architecture

```mermaid
flowchart LR
    nav["Navigateur<br/>(tiers client)"] -->|"HTTP :5000<br/>pages HTML"| srv
    subgraph vm["VM RemoteLabz (hôte Docker)"]
        subgraph net["réseau videotheque_net"]
            srv["Conteneur serveur<br/>Flask + Jinja<br/>(tiers présentation)"]
            api["Conteneur api<br/>API REST Flask<br/>(tiers données)"]
            mongo[("Conteneur mongo<br/>MongoDB 8<br/>volume videotek_mongo")]
            me["Conteneur mongo-express<br/>(administration)"]
        end
    end
    srv -->|"HTTP REST + JSON<br/>api:5000/api<br/>X-Cle-Serveur"| api
    api -->|"pymongo<br/>mongo:27017"| mongo
    me -.->|"127.0.0.1:8081"| mongo
    api -->|"HTTPS :443<br/>clé d'API"| tmdb["API TMDB<br/>(service externe)"]
    tests["curl · Postman · pytest"] -.->|"HTTP :5001 + clé<br/>tests uniquement"| api
```

Le navigateur ne parle qu'au serveur web ; seul le conteneur `api` accède à
MongoDB et à TMDB. MongoDB ne publie aucun port, mongo-express n'écoute que sur
`127.0.0.1:8081` de la VM, et le port 5001 de l'API n'est publié que pour les
tests : l'API y refuse (401) toute requête qui ne porte pas la clé du serveur web.

## Modèle de données

Les données sont dans la base MongoDB `videotek` (production) ou
`videotek_preprod` (préproduction) : une **collection** par type d'objet, et
chaque objet est un **document** JSON (stocké en BSON par MongoDB). Les
documents sont liés par leurs identifiants entiers (`film_id`, `support_id`…) ;
l'`_id` interne de MongoDB n'est jamais renvoyé par l'API. Les dates sont des
chaînes `AAAA-MM-JJ`. Un nouvel objet reçoit l'identifiant suivant d'un
compteur (collection `compteurs`, incrément atomique).

```mermaid
erDiagram
    UTILISATEUR ||--o{ EMPRUNT : emprunte
    UTILISATEUR ||--o{ AVIS : publie
    UTILISATEUR }o--o{ FILM : "liste_envies / films_vus"
    FILM ||--o{ SUPPORT : "a pour supports"
    FILM ||--o{ AVIS : "reçoit"
    FILM }o--o{ CATEGORIE : "classé dans"
    SUPPORT ||--o{ EMPRUNT : "fait l'objet de"

    UTILISATEUR {
        int id PK
        string nom_utilisateur "unique"
        string prenom
        string nom
        string email "unique"
        int annee_naissance
        string mot_de_passe "haché bcrypt"
        string role "administrateur | utilisateur"
        bool bloque
        int_list liste_envies "ids de films"
        int_list films_vus "ids de films"
    }
    FILM {
        int id PK
        string titre
        int_list categories "ids de catégories"
        int annee
        string_list acteurs
        string description
        string affiche "URL ou null"
        int tmdb_id "ou null (ajout manuel)"
        date date_ajout
    }
    CATEGORIE {
        int id PK
        string nom "unique"
    }
    SUPPORT {
        int id PK
        int film_id FK
        string type "physique | numérique"
        string format "DVD, Blu-ray, MP4..."
        bool disponible "faux pendant un emprunt"
        string lien "numérique : URL, sinon null"
    }
    EMPRUNT {
        int id PK
        int utilisateur_id FK
        int support_id FK
        date date_emprunt
        date date_retour_prevue "emprunt + 14 jours"
        date date_retour_effective "null tant qu'en cours"
    }
    AVIS {
        int id PK
        int utilisateur_id FK
        int film_id FK
        int note "1 à 5"
        string commentaire "ou null"
        date date
    }
```

```text
base videotek (ou videotek_preprod)
├── utilisateurs   index uniques : id, nom_utilisateur, email (casse ignorée)
├── films          index : id (unique), tmdb_id (unique si importé), titre
├── categories     index unique : nom (casse et accents ignorés)
├── supports       index : film_id
├── emprunts       index : (utilisateur_id, date_retour_effective), support_id
├── avis           index unique : (utilisateur_id, film_id) → un avis par film
└── compteurs      { "_id": "films", "valeur": 12 } … dernier identifiant attribué
```

Exemple de document de la collection `films` :

```json
{
  "id": 1, "titre": "Inception", "categories": [1, 10, 2], "annee": 2010,
  "acteurs": ["Leonardo DiCaprio", "Joseph Gordon-Levitt", "Elliot Page", "Tom Hardy",
              "Marion Cotillard"],
  "description": "Un spécialiste du vol de secrets dans les rêves se voit confier…",
  "affiche": "https://image.tmdb.org/t/p/w500/aej3LRUga5rhgkmRP6XMFw3ejbl.jpg",
  "tmdb_id": 27205,
  "date_ajout": "2026-09-02"
}
```

## Routes de l'API

Base : `http://api:5000/api` dans le réseau Docker, `http://<VM>:5001/api`
depuis la VM. L'API ne gère pas de session : le serveur web transmet
l'identifiant de l'utilisateur connecté dans l'en-tête `X-Utilisateur-Id` (et,
selon la route, dans le champ `utilisateur_id`) ; l'API vérifie que ce compte
existe (401) et n'est pas bloqué (403). Les routes *(admin)* ne sont appelées
que depuis les pages d'administration, dont le serveur web vérifie le rôle.

**Clé du serveur web** : toute requête (sauf `GET /api`, le test de santé) doit
porter l'en-tête `X-Cle-Serveur` avec la clé partagée `CLE_SERVEUR`, comparée à
temps constant (`hmac.compare_digest`) ; sinon **401**. Seul le serveur web la
connaît : un appel direct sur le port 5001 ne peut donc pas se faire passer pour
un utilisateur en inventant un `X-Utilisateur-Id`.

```mermaid
flowchart LR
    root["/api"] --> cx["/connexion"]
    root --> u["/utilisateurs/#lt;id#gt;"]
    u --> ub["/bloque"]
    u --> ue["/envies/#lt;film_id#gt;"]
    u --> uv["/vus/#lt;film_id#gt;"]
    root --> f["/films/#lt;id#gt;"]
    f --> fs["/supports"]
    f --> fa["/avis"]
    root --> c["/categories/#lt;id#gt;"]
    root --> s["/supports/#lt;id#gt;"]
    root --> e["/emprunts/#lt;id#gt;"]
    e --> er["/retour"]
    root --> t["/tmdb"]
    t --> ti["/import"]
```

| Requête | Corps JSON | Opération et réponse |
|---|---|---|
| `GET /api` | — | Description de l'API et liste des routes (sert au test de santé) |
| `POST /api/utilisateurs` | nom_utilisateur, prenom, nom, email, annee_naissance, mot_de_passe | Inscription : vérifie les champs et l'unicité, hache le mot de passe ; **201** + utilisateur, 400, **409** doublon |
| `POST /api/connexion` | nom_utilisateur, mot_de_passe | **200** + id, nom_utilisateur, role ; **401** identifiants incorrects, **403** compte bloqué |
| `GET /api/utilisateurs` | — | *(admin)* Liste des comptes, sans les mots de passe |
| `GET /api/utilisateurs/<id>` | — | Compte avec sa liste d'envies et ses films vus ; 404 |
| `PUT /api/utilisateurs/<id>/bloque` | bloque (true/false) | *(admin)* Bloque ou débloque ; 200, 400, 404 |
| `POST`, `DELETE /api/utilisateurs/<id>/envies/<film_id>` | — | Ajoute / retire de la liste d'envies ; 200 + liste |
| `POST`, `DELETE /api/utilisateurs/<id>/vus/<film_id>` | — | Ajoute / retire des films vus ; 200 + liste |
| `GET /api/films?q=…&annee=…&categorie=…&tri=…` | — | Recherche (titre ou acteur, sans tenir compte des accents ni de la casse), filtres, tri `titre`, `note` ou `date_ajout` ; 200 + films avec `note_moyenne` et `nb_avis` |
| `GET /api/films/<id>` | — | Fiche : film, note moyenne, `supports` et `avis` (avec le nom de l'auteur) ; 404 |
| `POST /api/films` | titre, annee, categories, acteurs, description, affiche | *(admin)* Ajout manuel avec la date d'ajout ; 201 + film |
| `PUT /api/films/<id>` | champs à modifier | *(admin)* 200 + film, 400, 404 |
| `DELETE /api/films/<id>` | — | *(admin)* **409** si un support est emprunté ; sinon supprime le film, ses supports, ses avis, ses emprunts terminés et le retire des listes ; 200 |
| `GET /api/categories` | — | Liste triée par nom |
| `POST /api/categories` | nom | *(admin)* 201, **409** si le nom existe (casse et accents ignorés) |
| `PUT /api/categories/<id>` | nom | *(admin)* Renomme ; 200, 404, 409 |
| `DELETE /api/categories/<id>` | — | *(admin)* Supprime et retire des films ; 200, 404 |
| `POST /api/films/<id>/supports` | type, format, lien | *(admin)* Ajoute un support (`disponible: true`, lien obligatoire si numérique) ; 201 |
| `PUT /api/supports/<id>` | type, format, lien, disponible | *(admin)* 200 ; **409** si on change le type ou rend disponible un support emprunté |
| `DELETE /api/supports/<id>` | — | *(admin)* **409** si emprunté ; sinon 200 |
| `GET /api/emprunts?utilisateur_id=…` | — | Emprunts de l'utilisateur (tous sans paramètre, pour l'admin), en cours d'abord, avec `film_id`, `titre`, `format`, `nom_utilisateur` |
| `POST /api/emprunts` | utilisateur_id, support_id | Support physique et disponible : crée l'emprunt (retour prévu à **+14 jours**) et rend le support indisponible ; 201, **409** |
| `PUT /api/emprunts/<id>/retour` | utilisateur_id | L'emprunt doit appartenir à l'utilisateur (404) et être en cours (409) ; enregistre la date de retour, rend le support disponible ; 200 |
| `POST /api/films/<id>/avis` | utilisateur_id, note, commentaire | Note de 1 à 5 ; crée l'avis ou remplace celui de l'utilisateur ; 201 |
| `GET /api/tmdb?titre=…` | — | *(admin)* Recherche TMDB ; 200 + `tmdb_id`, `titre`, `annee`, `affiche`, `film_id` (si déjà importé) ; **502** TMDB injoignable |
| `POST /api/tmdb/import` | tmdb_id | *(admin)* Détails + acteurs depuis TMDB, crée les catégories manquantes puis le film ; 201, 404, **409** déjà importé, 502 |

**Codes de retour** : 200 succès · 201 créé · 400 données invalides · 401
identifiants incorrects ou clé du serveur absente · 403 compte bloqué (réservé à
ce cas) · 404 objet inexistant · 409 conflit · 502 TMDB injoignable · 503 base
MongoDB injoignable. Toute erreur est renvoyée sous
la forme `{"erreur": "message"}`.

## Scénarios d'échange

### Connexion

```mermaid
sequenceDiagram
    actor U as Utilisateur
    participant S as serveur (Flask)
    participant A as api (Flask)
    participant M as MongoDB
    U->>S: POST /connexion (nom_utilisateur, mot_de_passe)
    S->>A: POST /api/connexion {nom_utilisateur, mot_de_passe}
    A->>M: find_one utilisateurs {nom_utilisateur} (casse ignorée)
    A->>A: bcrypt.checkpw(mot de passe, haché)
    alt identifiants incorrects
        A-->>S: 401 {"erreur": ...}
        S-->>U: page de connexion + message
    else compte bloqué
        A-->>S: 403 {"erreur": ...}
        S-->>U: page de connexion + message
    else succès
        A-->>S: 200 {id, nom_utilisateur, role}
        S->>S: session = {utilisateur_id, nom_utilisateur, role}
        S-->>U: 302 vers le catalogue + cookie de session signé
    end
```

### Emprunt d'un film physique

```mermaid
sequenceDiagram
    actor U as Utilisateur
    participant S as serveur
    participant A as api
    participant M as MongoDB
    U->>S: POST /emprunter/4 (cookie de session)
    S->>A: POST /api/emprunts {utilisateur_id, support_id: 4}<br/>X-Cle-Serveur, X-Utilisateur-Id
    A->>A: clé correcte ? compte existant et non bloqué ?
    A->>M: find_one_and_update supports<br/>{id: 4, type: physique, disponible: true}<br/>→ {$set: {disponible: false}}
    alt aucun document (numérique, indisponible ou déjà emprunté)
        A-->>S: 409 {"erreur": ...}
    else support réservé en une seule opération atomique
        A->>M: insert_one emprunts (retour prévu J+14)
        A-->>S: 201 {emprunt, film_id, titre}
    end
    S-->>U: 302 vers la fiche + message (date de retour prévue ou refus)
```

### Import d'un film depuis TMDB

```mermaid
sequenceDiagram
    actor Ad as Administrateur
    participant S as serveur
    participant A as api
    participant T as TMDB
    participant M as MongoDB
    Ad->>S: GET /admin/import?titre=dune
    S->>A: GET /api/tmdb?titre=dune
    A->>T: GET /3/search/movie (clé d'API, fr-FR)
    T-->>A: résultats
    A-->>S: 200 [{tmdb_id, titre, annee, affiche, film_id}]
    S-->>Ad: résultats + boutons Importer
    Ad->>S: POST /admin/import (tmdb_id)
    S->>A: POST /api/tmdb/import {tmdb_id}
    A->>T: GET /3/movie/{id}?append_to_response=credits
    T-->>A: détails, genres, acteurs
    A->>M: insert_one catégories manquantes + film<br/>(index unique tmdb_id : pas de doublon)
    A-->>S: 201 film
    S-->>Ad: 302 vers la fiche du film créé
    Note over A,T: TMDB injoignable ou clé absente : 502,<br/>la page propose l'ajout manuel
```

## Base MongoDB et concurrence

Le module [`stockage.py`](stockage.py) est le seul à se connecter à MongoDB
(un client pymongo, partagé par toutes les requêtes). La cohérence repose sur
la base elle-même, sans verrou dans le code :

- **index uniques** : un doublon (nom d'utilisateur, e-mail, catégorie, film
  TMDB, second avis d'un utilisateur sur un film) est refusé par MongoDB
  (`DuplicateKeyError`, traduit en **409**), même si deux requêtes arrivent en
  même temps ;
- **opérations atomiques** : l'emprunt réserve le support avec un seul
  `find_one_and_update` qui ne réussit que si le support est encore disponible.
  Sur dix demandes simultanées pour le même DVD, une seule passe (test
  `test_emprunts_simultanes_un_seul_gagnant`). Le retour fonctionne de même sur
  `date_retour_effective: null` ;
- **identifiants** : `prochain_id()` incrémente un compteur avec `$inc`, jamais
  deux fois le même ;
- **requêtes** : recherche et tris avec une collation française (casse et
  accents ignorés), pipelines d'agrégation pour la note moyenne (`$group`) et
  pour le détail des emprunts (`$lookup` vers supports, films et utilisateurs) ;
- **base arrêtée** : après 5 s, réponse **503** `{"erreur": "Base de données injoignable"}`.

Les index sont créés au premier accès à la base. La connexion est configurée
par `MONGO_HOTE`, `MONGO_UTILISATEUR`, `MONGO_MOT_DE_PASSE` et `MONGO_BASE`.

## Démarrage

Prérequis sur la VM : `docker`, `docker compose`, `git`.

**API seule** (développement et tests de l'API sur le port 5001, avec sa
propre base MongoDB) :

```bash
git clone https://github.com/L4Curtis/rt0705-videotek-api.git
cd rt0705-videotek-api
cp .env.example .env          # puis renseigner les secrets et TMDB_CLE
docker compose up -d --build
docker compose exec api python charger_donnees.py   # données de préproduction
curl http://localhost:5001/api
```

**Application complète** (MongoDB + API + site web + mongo-express) : depuis
le repo [rt0705-videotek-serveur](https://github.com/L4Curtis/rt0705-videotek-serveur),
cloné à côté de celui-ci, qui contient le `docker-compose.yml` global. Les deux
fichiers compose publient le port 5001 : n'en lancer qu'un à la fois.

| Variable (`.env`) | Rôle |
|---|---|
| `MONGO_BASE` | Base utilisée : `videotek_preprod` (préproduction) ou `videotek` (production) |
| `MONGO_UTILISATEUR`, `MONGO_MOT_DE_PASSE` | Compte administrateur de MongoDB, créé au premier démarrage du conteneur `mongo` (avec le compose global : lus dans le `.env` du serveur web) |
| `CLE_SERVEUR` | Clé partagée avec le serveur web (avec le compose global : `.env` du serveur web) |
| `TMDB_CLE` | Clé d'API TMDB v3 ou jeton d'accès en lecture v4 (<https://www.themoviedb.org/settings/api>) |

## Préproduction et production

- **Préproduction** : `MONGO_BASE=videotek_preprod`, remplie par
  [`charger_donnees.py`](charger_donnees.py) avec le fichier versionné
  `donnees/videotheque_test.json` : 4 comptes, 12 films, 11 catégories,
  19 supports, 4 emprunts (dont un en retard) et 9 avis. La même commande remet
  la préproduction dans son état d'origine après une démonstration ; le script
  refuse de remplacer une base dont le nom ne finit pas par `_preprod` ou `_tests`.

  ```bash
  docker compose exec api python charger_donnees.py
  ```

  | Compte de test | Mot de passe | Rôle |
  |---|---|---|
  | `admin` | `admin-2026` | administrateur |
  | `alice` | `alice-2026` | utilisateur |
  | `bob` | `bob-2026` | utilisateur |
  | `chloe` | `chloe-2026` | utilisateur bloqué |

- **Production** : `MONGO_BASE=videotek`. La base est vide (MongoDB la crée à
  la première écriture, l'API y crée les index), puis on crée le premier
  administrateur :

```bash
docker compose exec api python creer_admin.py <nom_utilisateur>
```

[`creer_admin.py`](creer_admin.py) demande deux fois le mot de passe (saisie
masquée) et le hache avec bcrypt. Si le compte n'existe pas, il le crée avec le
rôle administrateur (prénom, nom, e-mail, année de naissance demandés) ; s'il
existe, il remplace son mot de passe, le passe administrateur et le débloque
(mot de passe perdu, nouvel administrateur). C'est le seul moyen d'obtenir ce
rôle : aucune route de l'API ne le donne.

## Tests

**Intégration continue** : à chaque push, GitHub Actions
([`.github/workflows/tests.yml`](.github/workflows/tests.yml)) construit l'image
commune et lance les tests pytest dedans, avec un conteneur `mongo:8.0` comme
base. Le repo du serveur web teste en plus l'application complète (compose,
scénario curl, parcours de bout en bout).

```bash
# tests unitaires (base videotek_tests rechargée avant chaque test et
# supprimée à la fin, TMDB simulé)
docker compose exec api python -m pytest -v

# scénario curl sur l'API lancée (codes de retour de chaque route) ; la clé
# est lue dans CLE_SERVEUR, sinon dans le .env du serveur web ou de ce repo
./tests/tests_curl.sh
API_URL=http://10.11.16.145:5001/api ./tests/tests_curl.sh
```

- [`tests/test_api.py`](tests/test_api.py) : 43 tests pytest sur une vraie base
  MongoDB (toutes les routes, codes d'erreur, règles métier, clé du serveur,
  index uniques, identifiants et emprunts simultanés, base injoignable, import
  TMDB simulé).
- [`tests/tests_curl.sh`](tests/tests_curl.sh) : scénario de bout en bout en
  curl (clé du serveur → inscription → catalogue → supports → emprunt → retour → avis → blocage
  → TMDB → nettoyage), avec le code attendu de chaque appel.

## Structure du repo

```text
rt0705-videotek-api/
├── app.py               routes de l'API REST, clé du serveur, validation, règles métier
├── stockage.py          connexion MongoDB, index, compteurs d'identifiants
├── comptes.py           règles des comptes, hachage bcrypt (API + script)
├── tmdb.py              client de l'API TMDB (recherche, détails + acteurs)
├── creer_admin.py       création / réinitialisation d'un administrateur
├── charger_donnees.py   chargement des données de préproduction dans MongoDB
├── donnees/
│   └── videotheque_test.json   données de préproduction (versionnées)
├── tests/
│   ├── conftest.py      fixtures pytest (base videotek_tests)
│   ├── test_api.py      tests unitaires
│   └── tests_curl.sh    scénario curl
├── Dockerfile           image commune videotek-flask:2.0 (identique dans les 2 repos)
├── docker-compose.yml   API seule + MongoDB (port 5001)
├── .env.example         variables d'environnement
├── requirements.txt
├── .github/workflows/tests.yml   intégration continue (GitHub Actions)
└── AGENTS.md            consignes pour faire évoluer le projet
```
