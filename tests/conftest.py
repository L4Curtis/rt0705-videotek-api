"""Fixtures : chaque test repart d'une base MongoDB de tests rechargée avec
le fichier de préproduction (donnees/videotheque_test.json).

Les tests ont besoin d'un MongoDB joignable (MONGO_HOTE, identifiants) :
on les lance dans le conteneur « api », à côté du conteneur « mongo ».
"""
import os
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
FICHIER_TEST = RACINE / "donnees" / "videotheque_test.json"
CLE = "cle-serveur-de-test"

# Avant l'import de l'application : jamais la vraie base, jamais la vraie clé TMDB
os.environ["MONGO_BASE"] = "videotek_tests"
os.environ["CLE_SERVEUR"] = CLE
os.environ.pop("TMDB_CLE", None)

import app as module_app  # noqa: E402
import stockage  # noqa: E402


@pytest.fixture
def base(monkeypatch):
    monkeypatch.delenv("TMDB_CLE", raising=False)
    stockage.charger(FICHIER_TEST)
    return stockage.base()


@pytest.fixture
def client(base):
    """Client de test qui se présente comme le serveur web (en-tête X-Cle-Serveur)."""
    module_app.app.config.update(TESTING=True)
    client = module_app.app.test_client()
    client.environ_base["HTTP_X_CLE_SERVEUR"] = CLE
    return client


@pytest.fixture
def donnees(base):
    """Relit la base pour vérifier ce qui a vraiment été enregistré."""
    return stockage.exporter


def pytest_sessionfinish(session, exitstatus):
    stockage.client().drop_database("videotek_tests")
