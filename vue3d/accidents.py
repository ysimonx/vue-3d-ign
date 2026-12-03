"""Les accidents corporels de la vue en voiture (/api/accidents-bloc), pour
annoncer les zones accidentogènes.

Les bases annuelles des accidents corporels de la circulation (fichier BAAC,
ONISR, ministère de l'Intérieur), publiées sur data.gouv.fr sous Licence
Ouverte 2.0 : chaque accident relevé par les forces de l'ordre, sa date, sa
position, s'il a eu lieu en agglomération, et la gravité de chaque usager
(fichier des usagers). Une année paraît chaque automne ; 2025 le 30 octobre
2026. Sur les cinq dernières (2021 à 2025), 260 452 accidents en métropole,
dont 2 944 à 3 267 tués par an : les chiffres de l'ONISR.

Pourquoi des accidents et pas des radars : signaler l'emplacement d'un radar à
qui conduit est interdit (code de la route, R413-15, V). Une zone tirée des
seuls accidents n'a aucun lien avec eux.

Les positions sont précises : à 1,7 m de la route BD TOPO en médiane à
Aix-en-Provence (95 % à moins de 11 m), 0,6 m dans le 8e arrondissement de
Paris (95 % à moins de 4 m), mesuré le 3 décembre 2026 sur 4 500 accidents de
cinq lieux. La page rattache chacun aux tronçons de son graphe
(static/js/voiture/route/accidents.js) et y cherche les zones.

La liste des cinq ans est gardée dans `cache/accidents/` et relue de
data.gouv.fr après RELIRE_APRES_J jours, en tâche de fond : les fichiers ne
sont téléchargés (70 Mo) que si l'année la plus récente a changé. Avant la
première lecture, `AccidentsIndisponibles` ; une relecture en échec garde la
liste d'avant.
"""

import csv
import datetime
import gzip
import io
import json
import logging
import os
import re
import tempfile
import threading
import time

import requests

from .carres import lambert93

log = logging.getLogger(__name__)

# Le jeu change de nom chaque année (« … années de 2005 à 2025 ») : il est
# désigné par son identifiant.
JEU = "https://www.data.gouv.fr/api/1/datasets/53698f4ca3a729239d2036df/"
PAGE_JEU = "https://www.data.gouv.fr/datasets/53698f4ca3a729239d2036df/"
TIMEOUT_S = 60
# Une année par an, à l'automne : une relecture par mois la voit paraître.
RELIRE_APRES_J = 30
# Cinq ans, la période de la définition des « points noirs » du ministère
# chargé des Transports (850 m, cinq ans, au moins dix accidents).
ANNEES = 5
VERSION = 1

BLOC_M = 2000
# La France métropolitaine, seule servie ; en Lambert-93, une boîte large.
LAT_MIN, LAT_MAX, LON_MIN, LON_MAX = 41.0, 51.2, -5.3, 9.7
X_MIN, X_MAX, Y_MIN, Y_MAX = 0, 1_300_000, 6_000_000, 7_200_000

# Les fichiers d'une année, par leur titre : « Caract_2025.csv »,
# « caract-2023.csv », « carcteristiques-2021.csv » ; « usagers-2023.csv ».
TITRE_CARACT = re.compile(r"^(?:caract\w*|carcteristiques)[-_](\d{4})\.csv$", re.IGNORECASE)
TITRE_USAGERS = re.compile(r"^usagers[-_](\d{4})\.csv$", re.IGNORECASE)
# Gravité d'un usager : 1 indemne, 2 tué, 3 blessé hospitalisé, 4 blessé léger.
TUE, HOSPITALISE, LEGER = "2", "3", "4"


class AccidentsIndisponibles(Exception):
    """La liste n'est pas encore lue, ou data.gouv.fr ne l'a pas rendue."""


class BlocHorsEmprise(ValueError):
    """Le bloc demandé est hors de la France métropolitaine."""


def verifier_bloc(bi, bj):
    """Lève BlocHorsEmprise si le bloc de BLOC_M n'est pas en métropole."""
    if not (X_MIN <= bi * BLOC_M < X_MAX and Y_MIN <= bj * BLOC_M < Y_MAX):
        raise BlocHorsEmprise(f"Bloc {bi}, {bj} hors de la France métropolitaine.")


def _texte(octets):
    try:
        return octets.decode("utf-8-sig")
    except UnicodeDecodeError:
        return octets.decode("latin-1")


def _lignes(octets, *colonnes):
    """Les lignes d'un fichier de la base, en dictionnaires aux en-têtes
    nettoyés ; la clé de l'accident sous « Num_Acc », que 2022 nomme
    « Accident_Id » dans ses caractéristiques. Les lignes incomplètes (une
    ligne vide en fin de fichier) sont sautées.

    Raises:
        ValueError: une des `colonnes` manque à l'en-tête.
    """
    lecteur = csv.reader(io.StringIO(_texte(octets)), delimiter=";")
    entete = ["Num_Acc" if h.strip() == "Accident_Id" else h.strip() for h in next(lecteur, [])]
    manque = [c for c in ("Num_Acc", *colonnes) if c not in entete]
    if manque:
        raise ValueError(f"colonnes {manque} absentes : {entete}")
    for ligne in lecteur:
        if len(ligne) == len(entete):
            yield dict(zip(entete, (v.strip() for v in ligne)))


def lire_annee(caract, usagers):
    """Les accidents d'une année, de ses deux fichiers : [[x, y, an, agg,
    tués, hospitalisés, blessés légers]], x et y en mètres Lambert-93, agg 1
    en agglomération ; métropole seulement.

    Raises:
        ValueError: un fichier sans les colonnes attendues.
    """
    victimes = {}
    for u in _lignes(usagers, "grav"):
        grav = u["grav"]
        v = victimes.setdefault(u["Num_Acc"], [0, 0, 0])
        if grav == TUE:
            v[0] += 1
        elif grav == HOSPITALISE:
            v[1] += 1
        elif grav == LEGER:
            v[2] += 1
    accidents = []
    for c in _lignes(caract, "an", "agg", "lat", "long"):
        try:
            lat, lon = float(c["lat"].replace(",", ".")), float(c["long"].replace(",", "."))
            an = int(c["an"])
        except ValueError:
            continue
        if not (LAT_MIN <= lat <= LAT_MAX and LON_MIN <= lon <= LON_MAX):
            continue
        x, y = lambert93(lon, lat)
        tues, hosp, legers = victimes.get(c["Num_Acc"], (0, 0, 0))
        accidents.append([round(x), round(y), an, 1 if c.get("agg") == "2" else 0, tues, hosp, legers])
    return accidents


def fichiers_du_jeu(meta):
    """Les ANNEES dernières années complètes du jeu : [(an, url caract, url
    usagers)], de la plus ancienne à la plus récente.

    Raises:
        AccidentsIndisponibles: moins de ANNEES années complètes.
    """
    par_an = {}
    for r in meta.get("resources", []):
        titre, url = (r.get("title") or "").strip(), r.get("url")
        for motif, cle in ((TITRE_CARACT, "caract"), (TITRE_USAGERS, "usagers")):
            m = motif.match(titre)
            if m and url:
                deja = par_an.setdefault(int(m.group(1)), {}).get(cle)
                # Un fichier republié : le plus récent.
                if not deja or (r.get("last_modified") or "") > deja[1]:
                    par_an[int(m.group(1))][cle] = (url, r.get("last_modified") or "")
    completes = sorted(an for an, f in par_an.items() if "caract" in f and "usagers" in f)
    if len(completes) < ANNEES:
        raise AccidentsIndisponibles(f"{len(completes)} années complètes seulement dans le jeu")
    return [(an, par_an[an]["caract"][0], par_an[an]["usagers"][0]) for an in completes[-ANNEES:]]


def _get(url):
    r = requests.get(url, headers={"User-Agent": "vue-3d-ign"}, timeout=TIMEOUT_S)
    r.raise_for_status()
    return r


def lire_data_gouv(deja=None):
    """Les fichiers des cinq dernières années, et leurs accidents s'ils ne
    sont pas ceux de `deja` (la liste des fichiers déjà lus) : (fichiers,
    accidents ou None).

    Raises:
        AccidentsIndisponibles: data.gouv.fr n'a pas répondu, ou des fichiers illisibles.
    """
    try:
        fichiers = fichiers_du_jeu(_get(JEU).json())
        if deja is not None and [list(f) for f in fichiers] == deja:
            return fichiers, None
        accidents = []
        for _an, caract, usagers in fichiers:
            accidents += lire_annee(_get(caract).content, _get(usagers).content)
    except (requests.RequestException, ValueError) as exc:
        raise AccidentsIndisponibles(str(exc)) from exc
    if not accidents:
        raise AccidentsIndisponibles("aucun accident lu")
    return fichiers, accidents


class ListeAccidents:
    """Les accidents des cinq dernières années, gardés dans `dossier` et en
    mémoire par bloc de BLOC_M, déjà écrits en JSON gzippé. `lire` :
    (fichiers déjà lus ou None) -> (fichiers, accidents ou None), injectable ;
    `en_fond` : False pour lire dans le fil de l'appel (essais)."""

    def __init__(self, dossier, lire=lire_data_gouv, horloge=time.time, en_fond=True):
        self.dossier = dossier
        self.fichier = os.path.join(dossier, f"accidents-v{VERSION}.json.gz")
        self.lire = lire
        self.horloge = horloge
        self.en_fond = en_fond
        self._etat = None              # {fichiers, annees, lu_a, lu_le, blocs}
        self._charge = False
        self._lecture = None           # le fil de la relecture en cours
        self._erreur = None
        self._verrou = threading.Lock()

    def _indexer(self, liste):
        blocs = {}
        for a in liste["accidents"]:
            blocs.setdefault((a[0] // BLOC_M, a[1] // BLOC_M), []).append(a)
        annees = [f[0] for f in liste["fichiers"]]
        entete = {"version": VERSION, "taille": BLOC_M, "annees": [annees[0], annees[-1]],
                  "source": PAGE_JEU, "lu_le": liste["lu_le"]}
        return {"fichiers": liste["fichiers"], "annees": annees, "lu_a": liste["lu_a"],
                "lu_le": liste["lu_le"], "entete": entete, "nombre": len(liste["accidents"]),
                "blocs": {cle: gzip.compress(json.dumps(entete | {"bloc": list(cle), "accidents": l},
                                                        separators=(",", ":")).encode(), mtime=0)
                          for cle, l in blocs.items()}}

    def _garder(self, liste):
        os.makedirs(self.dossier, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dossier, suffix=".tmp")
        with os.fdopen(fd, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as gz:
            gz.write(json.dumps(liste, separators=(",", ":")).encode())
        os.replace(tmp, self.fichier)

    def _relire(self):
        deja = self._etat["fichiers"] if self._etat else None
        try:
            fichiers, accidents = self.lire(deja)
        except AccidentsIndisponibles as exc:
            self._erreur = str(exc)
            log.warning("Accidents non relus de data.gouv.fr (%s)%s", exc,
                        f" : ceux du {self._etat['lu_le']} restent" if self._etat else "")
            with self._verrou:
                if self._etat:
                    # Pas avant un jour : chaque visite ne la redemande pas.
                    self._etat["lu_a"] = self.horloge() - (RELIRE_APRES_J - 1) * 86400
            return
        maintenant = self.horloge()
        lu_le = datetime.datetime.fromtimestamp(maintenant).date().isoformat()
        if accidents is None:
            # Les mêmes fichiers : rien à télécharger, la date de lecture avance.
            with self._verrou:
                self._etat["lu_a"] = maintenant
            with gzip.open(self.fichier, "rt", encoding="utf-8") as f:
                garde = json.load(f)
            garde["lu_a"] = maintenant
            self._garder(garde)
            return
        liste = {"fichiers": [list(f) for f in fichiers], "lu_a": maintenant, "lu_le": lu_le,
                 "accidents": accidents}
        self._garder(liste)
        etat = self._indexer(liste)
        with self._verrou:
            self._etat, self._erreur = etat, None
        log.info("Accidents %d-%d lus de data.gouv.fr : %d", fichiers[0][0], fichiers[-1][0], len(accidents))

    def _lancer(self):
        """Lance la relecture si aucune n'est en cours ; à appeler sous le verrou."""
        if self._lecture and self._lecture.is_alive():
            return
        if not self.en_fond:
            self._verrou.release()
            try:
                self._relire()
            finally:
                self._verrou.acquire()
            return
        self._lecture = threading.Thread(target=self._relire, name="accidents", daemon=True)
        self._lecture.start()

    def etat(self):
        """L'état en mémoire, relu au besoin.

        Raises:
            AccidentsIndisponibles: aucune liste lue encore.
        """
        with self._verrou:
            if not self._charge:
                self._charge = True
                if os.path.exists(self.fichier):
                    try:
                        with gzip.open(self.fichier, "rt", encoding="utf-8") as f:
                            self._etat = self._indexer(json.load(f))
                    except (OSError, ValueError, KeyError) as exc:
                        log.warning("Accidents gardés illisibles (%s) : relus", exc)
            if not self._etat or self.horloge() - self._etat["lu_a"] >= RELIRE_APRES_J * 86400:
                self._lancer()
            if not self._etat:
                raise AccidentsIndisponibles(self._erreur or "accidents en cours de lecture sur data.gouv.fr")
            return self._etat

    def bloc(self, bi, bj):
        """Le JSON gzippé du bloc (bi, bj) de BLOC_M.

        Raises:
            BlocHorsEmprise: hors de la métropole.
            AccidentsIndisponibles: aucune liste lue encore.
        """
        verifier_bloc(bi, bj)
        etat = self.etat()
        octets = etat["blocs"].get((bi, bj))
        if octets is None:
            octets = gzip.compress(json.dumps(etat["entete"] | {"bloc": [bi, bj], "accidents": []},
                                              separators=(",", ":")).encode(), mtime=0)
        return octets
