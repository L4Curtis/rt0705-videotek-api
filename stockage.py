"""Accès à la base MongoDB de la vidéothèque.

C'est le seul module qui se connecte à MongoDB : l'API, creer_admin.py et
charger_donnees.py passent tous par lui.

MongoDB range des documents JSON (stockés en BSON, du JSON binaire) dans des
collections : une collection par type d'objet de la conception
(utilisateurs, films, categories, supports, emprunts, avis). Chaque document
garde son identifiant entier « id » (celui des routes de l'API) ; l'_id
interne de MongoDB n'est jamais renvoyé.

La cohérence ne repose plus sur un verrou mais sur la base elle-même :
- des index uniques (id, nom d'utilisateur, e-mail, nom de catégorie,
  tmdb_id, un avis par utilisateur et par film) refusent les doublons, même
  quand deux requêtes arrivent en même temps ;
- les opérations sensibles sont atomiques (un emprunt ne réserve le support
  que s'il est encore disponible, en une seule opération) ;
- les identifiants viennent d'un compteur incrémenté atomiquement.

Configuration (variables d'environnement) : MONGO_HOTE, MONGO_PORT,
MONGO_UTILISATEUR, MONGO_MOT_DE_PASSE et MONGO_BASE, ce qui permet de passer
de la base de préproduction à la base de production sans modifier le code.
"""
import json
import os
import threading

from pymongo import ASCENDING, MongoClient, ReturnDocument
from pymongo.collation import Collation

COLLECTIONS = ("utilisateurs", "films", "categories", "supports", "emprunts", "avis")
BASE_PAR_DEFAUT = "videotek"

# Comparaisons « à la française » : sans tenir compte de la casse (strength 2),
# ou ni de la casse ni des accents (strength 1 : « Comédie » = « comedie »).
SANS_CASSE = Collation(locale="fr", strength=2)
SANS_CASSE_NI_ACCENTS = Collation(locale="fr", strength=1)

SANS_ID = {"_id": False}  # projection : ne jamais renvoyer l'_id de MongoDB

_client = None
_bases_pretes = set()
_verrou = threading.Lock()


def nom_base():
    """Base utilisée (variable d'environnement MONGO_BASE)."""
    return os.environ.get("MONGO_BASE") or BASE_PAR_DEFAUT


def client():
    """Connexion unique à MongoDB, partagée par toutes les requêtes (thread-safe)."""
    global _client
    with _verrou:
        if _client is None:
            _client = MongoClient(
                host=os.environ.get("MONGO_HOTE", "mongo"),
                port=int(os.environ.get("MONGO_PORT", "27017")),
                username=os.environ.get("MONGO_UTILISATEUR") or None,
                password=os.environ.get("MONGO_MOT_DE_PASSE") or None,
                serverSelectionTimeoutMS=5000,  # base arrêtée : erreur après 5 s
            )
        return _client


def base():
    """Base de la vidéothèque ; les index sont créés à la première utilisation."""
    bdd = client()[nom_base()]
    if bdd.name not in _bases_pretes:
        initialiser(bdd)
    return bdd


def initialiser(bdd):
    """Crée les index (sans effet s'ils existent) et recale les compteurs."""
    for nom in COLLECTIONS:
        bdd[nom].create_index("id", unique=True)
    bdd.utilisateurs.create_index("nom_utilisateur", unique=True, collation=SANS_CASSE)
    bdd.utilisateurs.create_index("email", unique=True, collation=SANS_CASSE)
    bdd.categories.create_index("nom", unique=True, collation=SANS_CASSE_NI_ACCENTS)
    # tmdb_id unique seulement pour les films importés (null pour un ajout manuel)
    bdd.films.create_index("tmdb_id", unique=True, partialFilterExpression={"tmdb_id": {"$gt": 0}})
    bdd.films.create_index("titre", collation=SANS_CASSE_NI_ACCENTS)
    bdd.supports.create_index("film_id")
    bdd.emprunts.create_index([("utilisateur_id", ASCENDING), ("date_retour_effective", ASCENDING)])
    bdd.emprunts.create_index("support_id")
    bdd.avis.create_index([("utilisateur_id", ASCENDING), ("film_id", ASCENDING)], unique=True)
    for nom in COLLECTIONS:  # le compteur ne repart jamais en dessous du plus grand id
        plus_grand = bdd[nom].find_one({}, {"id": True}, sort=[("id", -1)])
        bdd.compteurs.update_one({"_id": nom}, {"$max": {"valeur": plus_grand["id"] if plus_grand else 0}},
                                 upsert=True)
    _bases_pretes.add(bdd.name)


def prochain_id(collection):
    """Identifiant d'un nouvel objet : compteur incrémenté de façon atomique,
    donc jamais deux fois le même, même avec des requêtes simultanées."""
    compteur = base().compteurs.find_one_and_update(
        {"_id": collection}, {"$inc": {"valeur": 1}},
        upsert=True, return_document=ReturnDocument.AFTER)
    return compteur["valeur"]


def inserer(collection, document):
    """Insère une copie du document (insert_one ajoute un _id à ce qu'il reçoit)."""
    base()[collection].insert_one(dict(document))
    return document


def charger(chemin):
    """Remplace tout le contenu de la base par celui d'un fichier JSON
    {"utilisateurs": [...], "films": [...], ...} (données de préproduction)."""
    with open(chemin, encoding="utf-8") as fichier:
        donnees = json.load(fichier)
    bdd = client()[nom_base()]
    for nom in (*COLLECTIONS, "compteurs"):
        # vider sans supprimer la collection : ses index restent, MongoDB n'a
        # pas à recréer leurs fichiers à chaque chargement
        bdd[nom].delete_many({})
    _bases_pretes.discard(bdd.name)
    for nom in COLLECTIONS:
        if donnees.get(nom):
            bdd[nom].insert_many([dict(document) for document in donnees[nom]])
    initialiser(bdd)
    return {nom: len(donnees.get(nom, [])) for nom in COLLECTIONS}


def exporter():
    """Tout le contenu de la base, collection par collection (tests, sauvegarde)."""
    bdd = base()
    return {nom: list(bdd[nom].find({}, SANS_ID).sort("id")) for nom in COLLECTIONS}
