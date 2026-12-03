"""Les radars fixes de la page de la scène (/api/radars).

La liste du ministère de l'Intérieur (Délégation à la sécurité routière),
publiée sur data.gouv.fr sous Licence Ouverte 2.0 : environ 3 300 radars,
leur numéro, leur type, leur date de mise en service, la vitesse contrôlée
(VMA) et leurs coordonnées ; ni la route ni le sens. Mise à jour une fois l'an
(la dernière le 30 décembre 2025, 170 Ko).

Page de la scène seulement, jamais la vue en voiture : l'article R413-15 du
code de la route interdit de signaler l'emplacement des radars à qui conduit
(un « avertisseur »), quand l'État les publie lui-même sur une carte.

La liste entière est gardée dans `cache/radars/radars.json` et relue après
RELIRE_APRES_J jours ; une relecture en échec garde l'ancienne, datée. Sans
fichier et sans réponse de data.gouv.fr, `RadarsIndisponibles`.
"""

import csv
import datetime
import io
import json
import logging
import os
import tempfile
import threading
import time

import requests

log = logging.getLogger(__name__)

JEU = "https://www.data.gouv.fr/api/1/datasets/liste-des-radars-fixes-en-france/"
PAGE_JEU = "https://www.data.gouv.fr/fr/datasets/liste-des-radars-fixes-en-france/"
TIMEOUT_S = 30
# Annuelle : une relecture par mois voit la nouvelle liste sans peser sur data.gouv.fr.
RELIRE_APRES_J = 30
VERSION = 1

# La notice du jeu (jeu-de-donnees-liste-des-radars-fixes-en-france-v2.pdf).
TYPES = {
    "ETF": "radar fixe",
    "ETD": "radar fixe discriminant (véhicules légers et poids lourds)",
    "ETT": "radar tourelle (vitesse ou franchissement)",
    "ETU": "radar urbain (vitesse ou franchissement)",
    "ETVM": "radar de vitesse moyenne",
    "ETFR": "radar de feu rouge",
    "ETPN": "radar de passage à niveau",
}

# Les coordonnées n'ont pas toutes la même précision : sur les 3 206 radars
# de métropole (liste de décembre 2025 ; la moins précise de leurs deux
# coordonnées), 1 419 ont six décimales, 1 463 cinq, 73 quatre, 232 trois
# (± 56 m), 17 deux (± 560 m) et 2 une (± 5,6 km). Au-delà de
# PRECISION_MAX_M, le radar n'est pas posé : à 560 m près, il tomberait dans
# une autre rue que la sienne (19 écartés). Ceux d'entre-deux sont posés, leur
# incertitude dite.
PRECISION_MAX_M = 100
# La France métropolitaine, seule servie : la liste compte l'outre-mer.
LAT_MIN, LAT_MAX, LON_MIN, LON_MAX = 41.0, 51.2, -5.3, 9.7


class RadarsIndisponibles(Exception):
    """data.gouv.fr n'a pas rendu la liste, et aucune n'est gardée."""


def precision_m(*textes):
    """La demi-unité de la dernière décimale écrite, en mètres : « 45.361 »
    est à 56 m près. La pire des coordonnées données."""
    decimales = min(len(t.strip().split(".")[1]) if "." in t else 0 for t in textes)
    return 111320 * 0.5 * 10 ** -decimales


def lire_csv(octets):
    """Les radars d'un fichier de la liste : [{id, type, vma, depuis, lat,
    lon, precision}], métropole seulement, précision de PRECISION_MAX_M au
    plus ; et le nombre de radars écartés pour leur précision.

    Le fichier de décembre 2025 est en Latin-1 et ses en-têtes portent des
    espaces (« VMA  », «  Longitude ») : ils sont lus par leur nom nettoyé,
    l'UTF-8 essayé d'abord.
    """
    try:
        texte = octets.decode("utf-8-sig")
    except UnicodeDecodeError:
        texte = octets.decode("latin-1")
    lignes = csv.reader(io.StringIO(texte), delimiter=";")
    entete = [h.strip().lower() for h in next(lignes)]

    def colonne(*debuts):
        for i, h in enumerate(entete):
            if h.startswith(debuts):
                return i
        raise ValueError(f"colonne {debuts[0]} absente de la liste des radars : {entete}")

    i_id, i_type = colonne("num"), colonne("type")
    i_date, i_vma = colonne("date"), colonne("vma")
    i_lat, i_lon = colonne("lat"), colonne("lon")
    radars, imprecis = [], 0
    for ligne in lignes:
        if len(ligne) <= max(i_id, i_type, i_date, i_vma, i_lat, i_lon):
            continue
        try:
            lat, lon = float(ligne[i_lat]), float(ligne[i_lon])
        except ValueError:
            continue
        if not (LAT_MIN <= lat <= LAT_MAX and LON_MIN <= lon <= LON_MAX):
            continue
        precision = precision_m(ligne[i_lat], ligne[i_lon])
        if precision > PRECISION_MAX_M:
            imprecis += 1
            continue
        vma = ligne[i_vma].strip()
        try:
            depuis = datetime.datetime.strptime(ligne[i_date].strip()[:10], "%d/%m/%Y").date().isoformat()
        except ValueError:
            depuis = None
        radars.append({
            "id": ligne[i_id].strip(), "type": ligne[i_type].strip().upper(),
            "vma": int(vma) if vma.isdigit() else None, "depuis": depuis,
            "lat": round(lat, 6), "lon": round(lon, 6), "precision": round(precision, 1),
        })
    return radars, imprecis


def lire_data_gouv():
    """La liste la plus récente publiée sur data.gouv.fr : (radars, imprécis,
    url du fichier, date de publication).

    Raises:
        RadarsIndisponibles: data.gouv.fr n'a pas répondu, ou sans fichier CSV.
    """
    try:
        r = requests.get(JEU, headers={"User-Agent": "vue-3d-ign"}, timeout=TIMEOUT_S)
        r.raise_for_status()
        fichiers = [f for f in r.json().get("resources", [])
                    if (f.get("format") or "").lower() == "csv" and f.get("url")]
        if not fichiers:
            raise RadarsIndisponibles("aucun fichier CSV dans le jeu de données")
        dernier = max(fichiers, key=lambda f: f.get("last_modified") or "")
        csv_ = requests.get(dernier["url"], headers={"User-Agent": "vue-3d-ign"}, timeout=TIMEOUT_S)
        csv_.raise_for_status()
        radars, imprecis = lire_csv(csv_.content)
    except (requests.RequestException, ValueError) as exc:
        raise RadarsIndisponibles(str(exc)) from exc
    if not radars:
        raise RadarsIndisponibles("liste vide")
    return radars, imprecis, dernier["url"], (dernier.get("last_modified") or "")[:10] or None


class ListeRadars:
    """La liste nationale, gardée dans `dossier` et en mémoire. `lire` :
    () -> (radars, imprécis, url, publiée le), injectable."""

    def __init__(self, dossier, lire=lire_data_gouv, horloge=time.time):
        self.dossier = dossier
        self.fichier = os.path.join(dossier, f"radars-v{VERSION}.json")
        self.lire = lire
        self.horloge = horloge
        self._liste = None
        self._verrou = threading.Lock()

    def _garder(self, liste):
        os.makedirs(self.dossier, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dossier, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(liste, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, self.fichier)

    def liste(self):
        """{source, publie, lu_le, imprecis, radars}, relue de data.gouv.fr
        après RELIRE_APRES_J jours.

        Raises:
            RadarsIndisponibles: ni liste gardée, ni réponse.
        """
        with self._verrou:
            if self._liste is None and os.path.exists(self.fichier):
                with open(self.fichier, encoding="utf-8") as f:
                    self._liste = json.load(f)
            maintenant = self.horloge()
            if self._liste and maintenant - self._liste["lu_a"] < RELIRE_APRES_J * 86400:
                return self._liste
            try:
                radars, imprecis, url, publie = self.lire()
            except RadarsIndisponibles as exc:
                if self._liste:
                    log.warning("Liste des radars non relue (%s) : celle du %s reste", exc, self._liste["lu_le"])
                    # Pas avant un jour : chaque visite ne la redemande pas.
                    self._liste["lu_a"] = maintenant - (RELIRE_APRES_J - 1) * 86400
                    return self._liste
                raise
            self._liste = {
                "source": url, "publie": publie, "imprecis": imprecis, "lu_a": maintenant,
                "lu_le": datetime.datetime.fromtimestamp(maintenant).date().isoformat(), "radars": radars,
            }
            self._garder(self._liste)
            return self._liste

    def dans(self, west, south, east, north):
        """Les radars de l'emprise, et d'où vient la liste.

        Raises:
            RadarsIndisponibles: ni liste gardée, ni réponse.
        """
        liste = self.liste()
        radars = [dict(r, libelle=TYPES.get(r["type"], "radar")) for r in liste["radars"]
                  if west <= r["lon"] <= east and south <= r["lat"] <= north]
        return {"source": liste["source"], "page": PAGE_JEU, "publie": liste["publie"],
                "lu_le": liste["lu_le"], "radars": radars}
