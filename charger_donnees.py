"""Charge (ou recharge) les données de préproduction dans MongoDB.

    docker compose exec api python charger_donnees.py [fichier.json]

Le fichier par défaut est donnees/videotheque_test.json (comptes de test,
films, supports, emprunts et avis). Le contenu de la base MONGO_BASE est
entièrement remplacé : c'est aussi la commande pour remettre la
préproduction à zéro après une démonstration.

Par sécurité, le script refuse d'écraser une base dont le nom ne se termine
pas par « _preprod » ou « _tests » (la base de production « videotek »).
"""
import sys
from pathlib import Path

import stockage

FICHIER_PAR_DEFAUT = Path(__file__).resolve().parent / "donnees" / "videotheque_test.json"


def main(arguments):
    chemin = Path(arguments[1]) if len(arguments) > 1 else FICHIER_PAR_DEFAUT
    base = stockage.nom_base()
    if not base.endswith(("_preprod", "_tests")):
        print(f"✗ Base « {base} » : seule une base de préproduction (_preprod) ou de "
              "tests (_tests) peut être remplacée par ce script.")
        return 1
    comptes = stockage.charger(chemin)
    detail = ", ".join(f"{nombre} {nom}" for nom, nombre in comptes.items())
    print(f"✓ Base « {base} » chargée depuis {chemin.name} : {detail}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
