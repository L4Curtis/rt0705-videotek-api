"""Crée un compte administrateur, ou réinitialise un compte existant.

L'inscription ne crée que des comptes « utilisateur » et aucune route de
l'API ne donne le rôle « administrateur » : ce script, lancé en ligne de
commande sur la VM dans le conteneur « api », est le seul moyen de le faire.

    docker compose exec api python creer_admin.py <nom_utilisateur>

- compte inexistant : demande prénom, nom, e-mail, année de naissance et
  mot de passe, puis crée le compte avec le rôle « administrateur » ;
- compte existant : remplace son mot de passe, lui donne le rôle
  « administrateur » et le débloque (mot de passe perdu, nouvel admin).

Le mot de passe est saisi deux fois (saisie masquée) puis haché avec bcrypt.
Le script utilise la même base MongoDB (MONGO_BASE) et le même module
stockage que l'API.
"""
import getpass
import sys
from datetime import date

from pymongo.errors import DuplicateKeyError

import comptes
import stockage
from stockage import SANS_CASSE


def demander(question, verification):
    """Pose la question jusqu'à obtenir une réponse valide."""
    while True:
        reponse = input(question).strip()
        message = verification(reponse)
        if message is None:
            return reponse
        print(f"  ✗ {message}")


def obligatoire(valeur):
    return None if valeur else "valeur obligatoire"


def annee_valide(valeur):
    if not valeur.isdigit():
        return "nombre attendu (ex. : 2003)"
    return comptes.erreur_annee_naissance(int(valeur), date.today().year)


def demander_mot_de_passe():
    while True:
        mot_de_passe = getpass.getpass("Mot de passe : ")
        message = comptes.erreur_mot_de_passe(mot_de_passe)
        if message:
            print(f"  ✗ {message}")
            continue
        if getpass.getpass("Confirmez le mot de passe : ") != mot_de_passe:
            print("  ✗ Les deux saisies sont différentes, recommencez.")
            continue
        return mot_de_passe


def chercher(nom_utilisateur):
    return stockage.base().utilisateurs.find_one({"nom_utilisateur": nom_utilisateur},
                                                  collation=SANS_CASSE)


def main(arguments):
    if len(arguments) != 2:
        print(__doc__)
        return 2
    nom_utilisateur = arguments[1].strip()
    message = comptes.erreur_nom_utilisateur(nom_utilisateur)
    if message:
        print(f"✗ {message}")
        return 1

    print(f"Base MongoDB : {stockage.nom_base()}")
    existant = chercher(nom_utilisateur)
    if existant:
        print(f"Le compte « {existant['nom_utilisateur']} » existe : son mot de passe va être "
              "remplacé, il devient administrateur et il est débloqué.")
        nouveau = None
    else:
        print(f"Création du compte administrateur « {nom_utilisateur} ».")
        nouveau = {
            "prenom": demander("Prénom : ", obligatoire),
            "nom": demander("Nom : ", obligatoire),
            "email": demander("E-mail : ", comptes.erreur_email),
            "annee_naissance": int(demander("Année de naissance : ", annee_valide)),
        }
    hache = comptes.hacher(demander_mot_de_passe())

    if existant:
        stockage.base().utilisateurs.update_one(
            {"id": existant["id"]},
            {"$set": {"mot_de_passe": hache, "role": comptes.ROLE_ADMIN, "bloque": False}})
        action = "mis à jour"
    else:
        try:  # index uniques : nom d'utilisateur et e-mail (sans casse)
            stockage.inserer("utilisateurs", {
                "id": stockage.prochain_id("utilisateurs"),
                "nom_utilisateur": nom_utilisateur,
                **nouveau,
                "mot_de_passe": hache,
                "role": comptes.ROLE_ADMIN,
                "bloque": False,
                "liste_envies": [],
                "films_vus": [],
            })
        except DuplicateKeyError as exc:
            if "email" in (exc.details or {}).get("keyPattern", {}):
                raise SystemExit("✗ Cette adresse e-mail est déjà utilisée par un autre compte.")
            raise SystemExit("✗ Ce compte vient d'être créé depuis le site : relancez le script.")
        action = "créé"
    print(f"✓ Administrateur « {nom_utilisateur} » {action}.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except (KeyboardInterrupt, EOFError):
        print("\nAbandon : aucune modification.")
        sys.exit(1)
