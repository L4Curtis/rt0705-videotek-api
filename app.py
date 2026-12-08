"""API REST de la vidéothèque (tiers données).

C'est le seul composant qui accède à la base MongoDB (module stockage).
Toutes les données reçues et renvoyées sont en JSON.

Seul le serveur web a le droit d'appeler l'API : chaque requête doit porter
l'en-tête X-Cle-Serveur, une clé secrète partagée entre les deux conteneurs
(variable CLE_SERVEUR des fichiers .env). Sans elle, l'API répond 401.

L'API ne gère pas de session : pour chaque opération d'un utilisateur, le
serveur web transmet l'identifiant de l'utilisateur connecté (en-tête
X-Utilisateur-Id et, selon la route, champ utilisateur_id), et l'API vérifie
que ce compte existe et n'est pas bloqué. Les routes marquées (admin) ne sont
appelées que depuis les pages d'administration du serveur web, qui vérifie
le rôle de l'utilisateur.

Codes de retour : 200 succès, 201 objet créé, 400 données invalides,
401 identifiants ou clé incorrects, 403 compte bloqué, 404 objet inexistant,
409 conflit (doublon, support indisponible ou emprunté), 502 TMDB injoignable,
503 base de données injoignable.
"""
import hmac
import os
import re
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Flask, g, jsonify, request
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.exceptions import HTTPException

import comptes
import stockage
import tmdb
from stockage import SANS_CASSE, SANS_CASSE_NI_ACCENTS, SANS_ID

DUREE_EMPRUNT_JOURS = 14
FUSEAU = ZoneInfo("Europe/Paris")
TRIS = ("titre", "note", "date_ajout")
SANS_MOT_DE_PASSE = {"_id": False, "mot_de_passe": False}

app = Flask(__name__)
app.json.ensure_ascii = False  # accents lisibles dans les réponses
app.json.sort_keys = False     # ordre des champs de la conception conservé


# =============================================================================
# Erreurs : toujours une réponse JSON {"erreur": "message"}
# =============================================================================
class ErreurApi(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def erreur(code, message):
    raise ErreurApi(code, message)


@app.errorhandler(ErreurApi)
def _erreur_api(exc):
    return jsonify(erreur=exc.message), exc.code


MESSAGES_HTTP = {
    400: "Requête invalide",
    404: "Ressource inexistante",
    405: "Méthode non autorisée sur cette ressource",
}


@app.errorhandler(HTTPException)
def _erreur_http(exc):
    return jsonify(erreur=MESSAGES_HTTP.get(exc.code, exc.name)), exc.code


@app.errorhandler(PyMongoError)
def _erreur_base(exc):
    app.logger.error("MongoDB : %s", exc)
    return jsonify(erreur="Base de données injoignable"), 503


@app.errorhandler(Exception)
def _erreur_interne(exc):
    app.logger.exception("Erreur interne")
    return jsonify(erreur="Erreur interne de l'API"), 500


# =============================================================================
# Outils
# =============================================================================
def aujourdhui():
    return datetime.now(FUSEAU).date()


def bdd():
    return stockage.base()


def normaliser(texte):
    """Minuscules sans accents : « Amélie » → « amelie » (recherche)."""
    decompose = unicodedata.normalize("NFKD", texte or "")
    return "".join(c for c in decompose if not unicodedata.combining(c)).casefold().strip()


VARIANTES = {"a": "aàâäáãå", "c": "cç", "e": "eéèêë", "i": "iîïíì", "n": "nñ",
             "o": "oôöóòõ", "u": "uùûüú", "y": "yÿý"}


def motif_sans_accents(texte):
    """Expression régulière qui trouve le texte (déjà normalisé) avec ou sans
    accents : « amelie » → [aà…A…]m[eé…]l[iî…][eé…]."""
    return "".join(f"[{VARIANTES[c]}{VARIANTES[c].upper()}]" if c in VARIANTES else re.escape(c)
                   for c in texte)


def trouver(collection, identifiant, projection=SANS_ID):
    return bdd()[collection].find_one({"id": identifiant}, projection)


def corps_json():
    corps = request.get_json(silent=True)
    if not isinstance(corps, dict):
        erreur(400, "Corps de requête JSON (objet) attendu")
    return corps


def chaine(corps, champ, obligatoire=True, longueur_max=200):
    valeur = corps.get(champ)
    if valeur is None or (isinstance(valeur, str) and not valeur.strip()):
        if obligatoire:
            erreur(400, f"Champ « {champ} » obligatoire")
        return None
    if not isinstance(valeur, str):
        erreur(400, f"Champ « {champ} » : chaîne de caractères attendue")
    valeur = valeur.strip()
    if len(valeur) > longueur_max:
        erreur(400, f"Champ « {champ} » : {longueur_max} caractères maximum")
    return valeur


def entier(valeur, champ, minimum=None, maximum=None):
    if isinstance(valeur, bool) or not isinstance(valeur, int):
        erreur(400, f"Champ « {champ} » : entier attendu")
    if (minimum is not None and valeur < minimum) or (maximum is not None and valeur > maximum):
        bornes = f"entre {minimum} et {maximum}" if maximum is not None else f"≥ {minimum}"
        erreur(400, f"Champ « {champ} » : valeur {bornes} attendue")
    return valeur


def parametre_entier(nom):
    """Paramètre d'URL facultatif converti en entier (None s'il est absent)."""
    valeur = request.args.get(nom, "").strip()
    if not valeur:
        return None
    if not valeur.isdigit():
        erreur(400, f"Paramètre « {nom} » : entier attendu")
    return int(valeur)


def verifier_utilisateur(utilisateur_id, code_si_absent=404):
    """Le compte doit exister (404, ou 401 pour l'appelant) et ne pas être bloqué (403)."""
    utilisateur = trouver("utilisateurs", utilisateur_id, SANS_MOT_DE_PASSE)
    if utilisateur is None:
        erreur(code_si_absent, "Utilisateur inexistant")
    if utilisateur["bloque"]:
        erreur(403, "Compte bloqué par un administrateur")
    return utilisateur


def support_emprunte(support_id):
    return bdd().emprunts.count_documents(
        {"support_id": support_id, "date_retour_effective": None}, limit=1) > 0


def statistiques_avis(film_ids=None):
    """{film_id: (note moyenne arrondie à 0,1, nombre d'avis)}, calculé par
    MongoDB (pipeline d'agrégation : regroupement des avis par film)."""
    etapes = [{"$match": {"film_id": {"$in": film_ids}}}] if film_ids is not None else []
    etapes.append({"$group": {"_id": "$film_id", "moyenne": {"$avg": "$note"}, "nombre": {"$sum": 1}}})
    return {r["_id"]: (round(r["moyenne"], 1), r["nombre"]) for r in bdd().avis.aggregate(etapes)}


def avec_note(film, statistiques):
    moyenne, nombre = statistiques.get(film["id"], (None, 0))
    return {**film, "note_moyenne": moyenne, "nb_avis": nombre}


def emprunts_detailles(filtre):
    """Emprunts + champs utiles à l'affichage (film, format, emprunteur),
    joints par MongoDB ($lookup). En cours d'abord, puis les plus récents."""
    etapes = [
        {"$match": filtre},
        {"$lookup": {"from": "supports", "localField": "support_id", "foreignField": "id",
                     "as": "support"}},
        {"$unwind": {"path": "$support", "preserveNullAndEmptyArrays": True}},
        {"$lookup": {"from": "films", "localField": "support.film_id", "foreignField": "id",
                     "as": "film"}},
        {"$lookup": {"from": "utilisateurs", "localField": "utilisateur_id", "foreignField": "id",
                     "as": "emprunteur"}},
        {"$addFields": {"clos": {"$ne": [{"$ifNull": ["$date_retour_effective", None]}, None]}}},
        {"$sort": {"clos": 1, "date_emprunt": -1, "id": 1}},
        {"$project": {
            "_id": 0, "id": 1, "utilisateur_id": 1, "support_id": 1, "date_emprunt": 1,
            "date_retour_prevue": 1, "date_retour_effective": 1,
            "film_id": {"$ifNull": [{"$first": "$film.id"}, None]},
            "titre": {"$ifNull": [{"$first": "$film.titre"}, None]},
            "format": {"$ifNull": ["$support.format", None]},
            "nom_utilisateur": {"$ifNull": [{"$first": "$emprunteur.nom_utilisateur"}, None]},
        }},
    ]
    return list(bdd().emprunts.aggregate(etapes))


# =============================================================================
# Vérification de l'appelant : le serveur web (clé) puis l'utilisateur
# =============================================================================
@app.before_request
def verifier_cle_serveur():
    """Seul le serveur web connaît la clé : sans elle, personne ne peut appeler
    l'API directement (le port 5001 est publié pour les tests).
    GET /api reste libre : description de l'API et test de santé du conteneur."""
    if request.path == "/api":
        return
    attendue = os.environ.get("CLE_SERVEUR", "")
    recue = request.headers.get("X-Cle-Serveur", "")
    # compare_digest : temps de comparaison constant (pas d'indice sur la clé)
    if not attendue or not hmac.compare_digest(recue.encode(), attendue.encode()):
        erreur(401, "Clé du serveur web absente ou incorrecte")


@app.before_request
def verifier_appelant():
    """Si l'en-tête X-Utilisateur-Id est présent (utilisateur connecté sur le
    site), le compte doit exister (401) et ne pas être bloqué (403)."""
    g.appelant = None
    valeur = request.headers.get("X-Utilisateur-Id")
    if valeur is None:
        return
    if not valeur.strip().isdigit():
        erreur(400, "En-tête X-Utilisateur-Id invalide")
    g.appelant = verifier_utilisateur(int(valeur), code_si_absent=401)


@app.get("/api")
def index():
    """Description de l'API (sert aussi au test de santé du conteneur)."""
    routes = sorted(
        ((regle.rule, methode) for regle in app.url_map.iter_rules()
         if regle.rule.startswith("/api") for methode in regle.methods - {"HEAD", "OPTIONS"}),
    )
    return jsonify(service="API REST de la vidéothèque",
                   routes=[f"{methode} {regle}" for regle, methode in routes]), 200


# =============================================================================
# Utilisateurs et connexion
# =============================================================================
@app.post("/api/utilisateurs")
def inscription():
    corps = corps_json()
    nom_utilisateur = chaine(corps, "nom_utilisateur", longueur_max=30)
    prenom = chaine(corps, "prenom", longueur_max=50)
    nom = chaine(corps, "nom", longueur_max=50)
    email = chaine(corps, "email", longueur_max=120)
    mot_de_passe = corps.get("mot_de_passe")
    annee_naissance = corps.get("annee_naissance")
    for message in (comptes.erreur_nom_utilisateur(nom_utilisateur),
                    comptes.erreur_email(email),
                    comptes.erreur_annee_naissance(annee_naissance, aujourdhui().year),
                    comptes.erreur_mot_de_passe(mot_de_passe)):
        if message:
            erreur(400, message)

    utilisateur = {
        "id": stockage.prochain_id("utilisateurs"),
        "nom_utilisateur": nom_utilisateur,
        "prenom": prenom,
        "nom": nom,
        "email": email,
        "annee_naissance": annee_naissance,
        "mot_de_passe": comptes.hacher(mot_de_passe),
        "role": comptes.ROLE_UTILISATEUR,
        "bloque": False,
        "liste_envies": [],
        "films_vus": [],
    }
    try:  # les index uniques (sans casse) refusent les doublons
        stockage.inserer("utilisateurs", utilisateur)
    except DuplicateKeyError as exc:
        if "email" in (exc.details or {}).get("keyPattern", {}):
            erreur(409, "Cette adresse e-mail est déjà utilisée")
        erreur(409, "Ce nom d'utilisateur est déjà utilisé")
    del utilisateur["mot_de_passe"]
    return jsonify(utilisateur), 201


@app.post("/api/connexion")
def connexion():
    corps = corps_json()
    nom_utilisateur = corps.get("nom_utilisateur")
    mot_de_passe = corps.get("mot_de_passe")
    if not isinstance(nom_utilisateur, str) or not nom_utilisateur.strip() \
            or not isinstance(mot_de_passe, str) or not mot_de_passe:
        erreur(400, "Nom d'utilisateur et mot de passe obligatoires")
    utilisateur = bdd().utilisateurs.find_one({"nom_utilisateur": nom_utilisateur.strip()},
                                              SANS_ID, collation=SANS_CASSE)
    if utilisateur is None:
        comptes.verifier_factice(mot_de_passe)  # même durée de réponse : pas d'indice
        erreur(401, "Nom d'utilisateur ou mot de passe incorrect")
    if not comptes.verifier(mot_de_passe, utilisateur["mot_de_passe"]):
        erreur(401, "Nom d'utilisateur ou mot de passe incorrect")
    if utilisateur["bloque"]:
        erreur(403, "Compte bloqué par un administrateur")
    return jsonify(id=utilisateur["id"], nom_utilisateur=utilisateur["nom_utilisateur"],
                   role=utilisateur["role"]), 200


@app.get("/api/utilisateurs")
def lister_utilisateurs():
    """(admin) Liste des utilisateurs, sans les mots de passe."""
    return jsonify(list(bdd().utilisateurs.find({}, SANS_MOT_DE_PASSE).sort("id"))), 200


@app.get("/api/utilisateurs/<int:utilisateur_id>")
def consulter_utilisateur(utilisateur_id):
    utilisateur = trouver("utilisateurs", utilisateur_id, SANS_MOT_DE_PASSE)
    if utilisateur is None:
        erreur(404, "Utilisateur inexistant")
    return jsonify(utilisateur), 200


@app.put("/api/utilisateurs/<int:utilisateur_id>/bloque")
def bloquer_utilisateur(utilisateur_id):
    """(admin) Bloque ou débloque un compte : {"bloque": true | false}."""
    bloque = corps_json().get("bloque")
    if not isinstance(bloque, bool):
        erreur(400, "Champ « bloque » : true ou false attendu")
    utilisateur = bdd().utilisateurs.find_one_and_update(
        {"id": utilisateur_id}, {"$set": {"bloque": bloque}},
        projection=SANS_MOT_DE_PASSE, return_document=ReturnDocument.AFTER)
    if utilisateur is None:
        erreur(404, "Utilisateur inexistant")
    return jsonify(utilisateur), 200


def modifier_liste(utilisateur_id, film_id, champ):
    """POST : ajoute le film à la liste ($addToSet, sans doublon) ; DELETE : le retire ($pull)."""
    verifier_utilisateur(utilisateur_id)
    if request.method == "POST":
        if trouver("films", film_id) is None:
            erreur(404, "Film inexistant")
        operation = {"$addToSet": {champ: film_id}}
    else:
        operation = {"$pull": {champ: film_id}}
    utilisateur = bdd().utilisateurs.find_one_and_update(
        {"id": utilisateur_id}, operation,
        projection={"_id": False, champ: True}, return_document=ReturnDocument.AFTER)
    return jsonify({champ: utilisateur[champ]}), 200


@app.route("/api/utilisateurs/<int:utilisateur_id>/envies/<int:film_id>",
           methods=["POST", "DELETE"])
def modifier_envies(utilisateur_id, film_id):
    return modifier_liste(utilisateur_id, film_id, "liste_envies")


@app.route("/api/utilisateurs/<int:utilisateur_id>/vus/<int:film_id>",
           methods=["POST", "DELETE"])
def modifier_vus(utilisateur_id, film_id):
    return modifier_liste(utilisateur_id, film_id, "films_vus")


# =============================================================================
# Films
# =============================================================================
@app.get("/api/films")
def lister_films():
    """Recherche (q : titre ou acteur), filtres (annee, categorie) et tri
    (titre, note, date_ajout). Chaque film est renvoyé avec sa note moyenne."""
    q = normaliser(request.args.get("q", ""))
    annee = parametre_entier("annee")
    categorie = parametre_entier("categorie")
    tri = request.args.get("tri", "").strip() or "titre"
    if tri not in TRIS:
        erreur(400, f"Paramètre « tri » : {', '.join(TRIS)}")

    filtre = {}  # la recherche et les filtres sont faits par MongoDB
    if q:
        motif = {"$regex": motif_sans_accents(q), "$options": "i"}
        filtre["$or"] = [{"titre": motif}, {"acteurs": motif}]
    if annee is not None:
        filtre["annee"] = annee
    if categorie is not None:
        filtre["categories"] = categorie  # le tableau des catégories contient cet id
    ordre = [("date_ajout", -1), ("titre", 1)] if tri == "date_ajout" else [("titre", 1)]
    films = list(bdd().films.find(filtre, SANS_ID).collation(SANS_CASSE_NI_ACCENTS).sort(ordre))

    statistiques = statistiques_avis([f["id"] for f in films])
    films = [avec_note(film, statistiques) for film in films]
    if tri == "note":  # meilleures notes d'abord, films sans avis à la fin (tri stable)
        films.sort(key=lambda f: (f["note_moyenne"] is None, -(f["note_moyenne"] or 0)))
    return jsonify(films), 200


@app.get("/api/films/<int:film_id>")
def fiche_film(film_id):
    """Fiche : film, note moyenne, supports et avis (avec le nom de leur auteur)."""
    film = trouver("films", film_id)
    if film is None:
        erreur(404, "Film inexistant")
    supports = list(bdd().supports.find({"film_id": film_id}, SANS_ID).sort("id"))
    avis = list(bdd().avis.aggregate([
        {"$match": {"film_id": film_id}},
        {"$sort": {"date": -1, "id": 1}},
        {"$lookup": {"from": "utilisateurs", "localField": "utilisateur_id", "foreignField": "id",
                     "as": "auteur"}},
        {"$project": {"_id": 0, "id": 1, "utilisateur_id": 1, "film_id": 1, "note": 1,
                      "commentaire": 1, "date": 1,
                      "nom_utilisateur": {"$ifNull": [{"$first": "$auteur.nom_utilisateur"}, None]}}},
    ]))
    return jsonify({**avec_note(film, statistiques_avis([film_id])),
                    "supports": supports, "avis": avis}), 200


def champs_film(corps, partiel=False):
    """Valide les champs modifiables d'un film (tous si partiel est faux)."""
    champs = {}
    if not partiel or "titre" in corps:
        champs["titre"] = chaine(corps, "titre")
    if not partiel or "annee" in corps:
        champs["annee"] = entier(corps.get("annee"), "annee", 1888, aujourdhui().year + 5)
    if not partiel or "categories" in corps:
        categories = corps.get("categories") or []
        if not isinstance(categories, list) or any(
                isinstance(c, bool) or not isinstance(c, int) for c in categories):
            erreur(400, "Champ « categories » : liste d'identifiants attendue")
        existantes = {c["id"] for c in bdd().categories.find({"id": {"$in": categories}}, {"id": True})}
        inconnues = [c for c in categories if c not in existantes]
        if inconnues:
            erreur(400, f"Catégorie(s) inexistante(s) : {inconnues}")
        champs["categories"] = list(dict.fromkeys(categories))  # sans doublon
    if not partiel or "acteurs" in corps:
        acteurs = corps.get("acteurs") or []
        if not isinstance(acteurs, list) or any(not isinstance(a, str) for a in acteurs):
            erreur(400, "Champ « acteurs » : liste de chaînes attendue")
        champs["acteurs"] = [a.strip() for a in acteurs if a.strip()]
    if not partiel or "description" in corps:
        champs["description"] = chaine(corps, "description", obligatoire=False,
                                       longueur_max=5000) or ""
    if not partiel or "affiche" in corps:
        affiche = chaine(corps, "affiche", obligatoire=False, longueur_max=500)
        if affiche and not affiche.startswith(("http://", "https://")):
            erreur(400, "Champ « affiche » : URL http(s) attendue")
        champs["affiche"] = affiche
    return champs


@app.post("/api/films")
def ajouter_film():
    """(admin) Ajout manuel d'un film (sans TMDB)."""
    champs = champs_film(corps_json())
    film = {
        "id": stockage.prochain_id("films"),
        "titre": champs["titre"],
        "categories": champs["categories"],
        "annee": champs["annee"],
        "acteurs": champs["acteurs"],
        "description": champs["description"],
        "affiche": champs["affiche"],
        "tmdb_id": None,
        "date_ajout": aujourdhui().isoformat(),
    }
    return jsonify(stockage.inserer("films", film)), 201


@app.put("/api/films/<int:film_id>")
def modifier_film(film_id):
    """(admin) Modifie les champs envoyés (titre, annee, categories, acteurs,
    description, affiche)."""
    corps = corps_json()
    if trouver("films", film_id) is None:
        erreur(404, "Film inexistant")
    champs = champs_film(corps, partiel=True)
    if not champs:
        erreur(400, "Aucun champ à modifier")
    film = bdd().films.find_one_and_update({"id": film_id}, {"$set": champs},
                                           projection=SANS_ID, return_document=ReturnDocument.AFTER)
    return jsonify(film), 200


@app.delete("/api/films/<int:film_id>")
def supprimer_film(film_id):
    """(admin) Supprime le film, ses supports, ses avis et ses emprunts terminés ;
    refusé (409) si l'un de ses supports est emprunté."""
    film = trouver("films", film_id)
    if film is None:
        erreur(404, "Film inexistant")
    supports = [s["id"] for s in bdd().supports.find({"film_id": film_id}, {"id": True})]
    if bdd().emprunts.count_documents({"support_id": {"$in": supports},
                                       "date_retour_effective": None}, limit=1):
        erreur(409, "Un support de ce film est emprunté : suppression impossible")
    bdd().films.delete_one({"id": film_id})
    bdd().supports.delete_many({"film_id": film_id})
    bdd().avis.delete_many({"film_id": film_id})
    bdd().emprunts.delete_many({"support_id": {"$in": supports}})
    bdd().utilisateurs.update_many({}, {"$pull": {"liste_envies": film_id, "films_vus": film_id}})
    return jsonify(message=f"Film « {film['titre']} » supprimé"), 200


# =============================================================================
# Catégories (genres)
# =============================================================================
@app.get("/api/categories")
def lister_categories():
    categories = bdd().categories.find({}, SANS_ID).collation(SANS_CASSE_NI_ACCENTS).sort("nom")
    return jsonify(list(categories)), 200


def categorie_existe_deja(nom):
    erreur(409, f"La catégorie « {nom} » existe déjà")


@app.post("/api/categories")
def ajouter_categorie():
    """(admin) Crée une catégorie : {"nom": "..."}. Le nom est unique, sans tenir
    compte de la casse ni des accents (index unique de MongoDB)."""
    nom = chaine(corps_json(), "nom", longueur_max=50)
    categorie = {"id": stockage.prochain_id("categories"), "nom": nom}
    try:
        stockage.inserer("categories", categorie)
    except DuplicateKeyError:
        categorie_existe_deja(nom)
    return jsonify(categorie), 201


@app.put("/api/categories/<int:categorie_id>")
def renommer_categorie(categorie_id):
    """(admin) Renomme une catégorie."""
    nom = chaine(corps_json(), "nom", longueur_max=50)
    try:
        categorie = bdd().categories.find_one_and_update(
            {"id": categorie_id}, {"$set": {"nom": nom}},
            projection=SANS_ID, return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        categorie_existe_deja(nom)
    if categorie is None:
        erreur(404, "Catégorie inexistante")
    return jsonify(categorie), 200


@app.delete("/api/categories/<int:categorie_id>")
def supprimer_categorie(categorie_id):
    """(admin) Supprime une catégorie et la retire des films."""
    categorie = bdd().categories.find_one_and_delete({"id": categorie_id}, projection=SANS_ID)
    if categorie is None:
        erreur(404, "Catégorie inexistante")
    bdd().films.update_many({"categories": categorie_id}, {"$pull": {"categories": categorie_id}})
    return jsonify(message=f"Catégorie « {categorie['nom']} » supprimée"), 200


# =============================================================================
# Supports (exemplaires physiques ou versions numériques)
# =============================================================================
def type_support(valeur):
    if isinstance(valeur, str):
        if normaliser(valeur) == "physique":
            return "physique"
        if normaliser(valeur) == "numerique":
            return "numérique"
    erreur(400, "Champ « type » : « physique » ou « numérique » attendu")


@app.post("/api/films/<int:film_id>/supports")
def ajouter_support(film_id):
    """(admin) Ajoute un support au film : {type, format, lien}."""
    corps = corps_json()
    type_ = type_support(corps.get("type"))
    format_ = chaine(corps, "format", longueur_max=30)
    lien = chaine(corps, "lien", longueur_max=500) if type_ == "numérique" else None
    if trouver("films", film_id) is None:
        erreur(404, "Film inexistant")
    support = {
        "id": stockage.prochain_id("supports"),
        "film_id": film_id,
        "type": type_,
        "format": format_,
        "disponible": True,
        "lien": lien,
    }
    return jsonify(stockage.inserer("supports", support)), 201


@app.put("/api/supports/<int:support_id>")
def modifier_support(support_id):
    """(admin) Modifie type, format, lien ou disponibilité d'un support.

    Un support emprunté ne peut pas changer de type ni être rendu disponible
    (c'est le retour de l'emprunt qui le fait) ; un support numérique reste
    toujours disponible.
    """
    corps = corps_json()
    if not {"type", "format", "lien", "disponible"} & corps.keys():
        erreur(400, "Aucun champ à modifier")
    support = trouver("supports", support_id)
    if support is None:
        erreur(404, "Support inexistant")
    emprunte = support_emprunte(support_id)
    nouveau_type = type_support(corps["type"]) if "type" in corps else support["type"]
    if nouveau_type != support["type"] and emprunte:
        erreur(409, "Support emprunté : son type ne peut pas changer")
    if "format" in corps:
        support["format"] = chaine(corps, "format", longueur_max=30)

    if nouveau_type == "numérique":
        lien = chaine(corps, "lien", longueur_max=500) if "lien" in corps else support["lien"]
        if not lien:
            erreur(400, "Champ « lien » obligatoire pour un support numérique")
        if corps.get("disponible") is False:
            erreur(400, "Un support numérique reste toujours disponible")
        support.update(type=nouveau_type, lien=lien, disponible=True)
    else:
        if support["type"] != "physique":  # numérique → physique
            support["disponible"] = True
        support.update(type=nouveau_type, lien=None)
        if "disponible" in corps:
            disponible = corps["disponible"]
            if not isinstance(disponible, bool):
                erreur(400, "Champ « disponible » : true ou false attendu")
            if disponible and emprunte:
                erreur(409, "Support emprunté : il redeviendra disponible à son retour")
            support["disponible"] = disponible and not emprunte
    bdd().supports.update_one({"id": support_id}, {"$set": {
        cle: support[cle] for cle in ("type", "format", "disponible", "lien")}})
    return jsonify(support), 200


@app.delete("/api/supports/<int:support_id>")
def supprimer_support(support_id):
    """(admin) Supprime un support et ses emprunts terminés ; refusé s'il est emprunté."""
    if trouver("supports", support_id) is None:
        erreur(404, "Support inexistant")
    if support_emprunte(support_id):
        erreur(409, "Support emprunté : suppression impossible")
    bdd().supports.delete_one({"id": support_id})
    bdd().emprunts.delete_many({"support_id": support_id})
    return jsonify(message="Support supprimé"), 200


# =============================================================================
# Emprunts
# =============================================================================
@app.get("/api/emprunts")
def lister_emprunts():
    """Emprunts d'un utilisateur (?utilisateur_id=…), ou tous les emprunts
    sans paramètre (admin). En cours d'abord, puis les plus récents."""
    utilisateur_id = parametre_entier("utilisateur_id")
    filtre = {}
    if utilisateur_id is not None:
        if trouver("utilisateurs", utilisateur_id) is None:
            erreur(404, "Utilisateur inexistant")
        filtre["utilisateur_id"] = utilisateur_id
    return jsonify(emprunts_detailles(filtre)), 200


@app.post("/api/emprunts")
def emprunter():
    """Emprunt d'un support physique disponible : {utilisateur_id, support_id}."""
    corps = corps_json()
    utilisateur_id = entier(corps.get("utilisateur_id"), "utilisateur_id", 1)
    support_id = entier(corps.get("support_id"), "support_id", 1)
    verifier_utilisateur(utilisateur_id)

    # Opération atomique : le support n'est réservé que s'il est encore physique
    # et disponible. Si deux personnes empruntent en même temps, une seule gagne.
    support = bdd().supports.find_one_and_update(
        {"id": support_id, "type": "physique", "disponible": True},
        {"$set": {"disponible": False}}, projection=SANS_ID)
    if support is None:
        existant = trouver("supports", support_id)
        if existant is None:
            erreur(404, "Support inexistant")
        if existant["type"] != "physique":
            erreur(409, "Seul un support physique peut être emprunté")
        erreur(409, "Ce support n'est pas disponible")

    debut = aujourdhui()
    emprunt = {
        "id": stockage.prochain_id("emprunts"),
        "utilisateur_id": utilisateur_id,
        "support_id": support_id,
        "date_emprunt": debut.isoformat(),
        "date_retour_prevue": (debut + timedelta(days=DUREE_EMPRUNT_JOURS)).isoformat(),
        "date_retour_effective": None,
    }
    try:
        stockage.inserer("emprunts", emprunt)
    except PyMongoError:  # l'emprunt n'est pas enregistré : on libère le support
        bdd().supports.update_one({"id": support_id}, {"$set": {"disponible": True}})
        raise
    return jsonify(emprunts_detailles({"id": emprunt["id"]})[0]), 201


@app.put("/api/emprunts/<int:emprunt_id>/retour")
def rendre(emprunt_id):
    """Retour d'un emprunt : {utilisateur_id} (doit être l'emprunteur)."""
    utilisateur_id = entier(corps_json().get("utilisateur_id"), "utilisateur_id", 1)
    verifier_utilisateur(utilisateur_id)
    # atomique : un emprunt ne peut être clos qu'une fois
    emprunt = bdd().emprunts.find_one_and_update(
        {"id": emprunt_id, "utilisateur_id": utilisateur_id, "date_retour_effective": None},
        {"$set": {"date_retour_effective": aujourdhui().isoformat()}}, projection=SANS_ID)
    if emprunt is None:
        if bdd().emprunts.count_documents({"id": emprunt_id, "utilisateur_id": utilisateur_id}) == 0:
            erreur(404, "Emprunt inexistant pour cet utilisateur")
        erreur(409, "Cet emprunt est déjà clos")
    bdd().supports.update_one({"id": emprunt["support_id"]}, {"$set": {"disponible": True}})
    return jsonify(emprunts_detailles({"id": emprunt_id})[0]), 200


# =============================================================================
# Avis
# =============================================================================
@app.post("/api/films/<int:film_id>/avis")
def donner_avis(film_id):
    """Note (1 à 5) et commentaire facultatif : crée l'avis, ou remplace celui
    que l'utilisateur a déjà donné sur ce film (un seul avis par film : index unique)."""
    corps = corps_json()
    utilisateur_id = entier(corps.get("utilisateur_id"), "utilisateur_id", 1)
    note = entier(corps.get("note"), "note", 1, 5)
    commentaire = chaine(corps, "commentaire", obligatoire=False, longueur_max=2000)
    verifier_utilisateur(utilisateur_id)
    if trouver("films", film_id) is None:
        erreur(404, "Film inexistant")

    contenu = {"note": note, "commentaire": commentaire, "date": aujourdhui().isoformat()}
    cle = {"utilisateur_id": utilisateur_id, "film_id": film_id}
    existant = bdd().avis.find_one_and_update(cle, {"$set": contenu}, projection={"id": True})
    if existant is None:
        try:
            avis_id = stockage.inserer("avis", {"id": stockage.prochain_id("avis"), **cle, **contenu})["id"]
        except DuplicateKeyError:  # avis créé au même instant par une autre requête
            existant = bdd().avis.find_one_and_update(cle, {"$set": contenu}, projection={"id": True})
            avis_id = existant["id"]
    else:
        avis_id = existant["id"]
    return jsonify({"id": avis_id, **cle, **contenu}), 201


# =============================================================================
# Import TMDB
# =============================================================================
@app.get("/api/tmdb")
def rechercher_tmdb():
    """(admin) Recherche par titre sur TMDB. Chaque résultat indique film_id si
    le film est déjà dans la vidéothèque."""
    titre = request.args.get("titre", "").strip()
    if not titre:
        erreur(400, "Paramètre « titre » obligatoire")
    try:
        resultats = tmdb.rechercher(titre)
    except (tmdb.TmdbIndisponible, tmdb.TmdbIntrouvable) as exc:
        erreur(502, f"TMDB indisponible : {exc}")
    importes = {f["tmdb_id"]: f["id"] for f in bdd().films.find(
        {"tmdb_id": {"$in": [r["tmdb_id"] for r in resultats]}}, {"id": True, "tmdb_id": True})}
    for resultat in resultats:
        resultat["film_id"] = importes.get(resultat["tmdb_id"])
    return jsonify(resultats), 200


def categorie_par_nom(nom):
    """Catégorie de même nom (sans casse ni accents), créée si elle n'existe pas."""
    categorie = bdd().categories.find_one({"nom": nom}, SANS_ID, collation=SANS_CASSE_NI_ACCENTS)
    if categorie is None:
        try:
            categorie = stockage.inserer("categories", {"id": stockage.prochain_id("categories"),
                                                        "nom": nom})
        except DuplicateKeyError:  # créée au même instant par un autre import
            categorie = bdd().categories.find_one({"nom": nom}, SANS_ID,
                                                  collation=SANS_CASSE_NI_ACCENTS)
    return categorie


@app.post("/api/tmdb/import")
def importer_tmdb():
    """(admin) Importe un film depuis TMDB : {tmdb_id}. Crée les catégories
    manquantes puis le film ; 409 si le film est déjà importé."""
    tmdb_id = entier(corps_json().get("tmdb_id"), "tmdb_id", 1)
    if bdd().films.count_documents({"tmdb_id": tmdb_id}, limit=1):
        erreur(409, "Ce film a déjà été importé")
    try:
        meta = tmdb.details(tmdb_id)
    except tmdb.TmdbIntrouvable:
        erreur(404, "Film introuvable sur TMDB")
    except tmdb.TmdbIndisponible as exc:
        erreur(502, f"TMDB indisponible : {exc}")

    film = {
        "id": stockage.prochain_id("films"),
        "titre": meta["titre"],
        "categories": [categorie_par_nom(nom)["id"] for nom in meta["genres"]],
        "annee": meta["annee"],
        "acteurs": meta["acteurs"],
        "description": meta["description"],
        "affiche": meta["affiche"],
        "tmdb_id": tmdb_id,
        "date_ajout": aujourdhui().isoformat(),
    }
    try:  # index unique sur tmdb_id : deux imports simultanés → un seul film
        stockage.inserer("films", film)
    except DuplicateKeyError:
        erreur(409, "Ce film a déjà été importé")
    return jsonify(film), 201
