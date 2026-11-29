"""Modèles 3D du 3D Model Repository (3dmr.eu), désignés par le tag OSM `3dmr`.

OpenStreetMap relie un objet à un maillage `.glb` hébergé par 3dmr.eu : le tag
`3dmr=<id>`. Pour un monument que le schéma `building:part` résume en blocs (la
tour Eiffel, l'Arc de Triomphe), c'est le seul moyen d'en montrer la forme. Le
tag est rare : 7 éléments en France et 75 dans le monde le 29 novembre 2026
(taginfo), dont un `3dmr=yes` sans numéro.

Ce module dit seulement où sont les modèles : l'élément OSM, son numéro 3dmr,
son emprise et son ancre. La page lit elle-même le `.glb` à 3dmr.eu, qui
l'autorise (CORS ouvert), et retombe sur les blocs s'il manque
(static/js/scene/couches/modeles3d.js).

**Lus à chaque visite, jamais gardés sur disque.** Le cache des scènes et des
monuments ne périme pas : une liste gardée avec eux ne verrait jamais un modèle
publié après la première visite d'un lieu. La base OSM locale la lit en une
milliseconde ; sans elle, Overpass, dont la réponse est gardée une heure en
mémoire seulement.

**L'ancre est le centre de l'emprise OSM**, pas le point que 3dmr.eu donne au
modèle : pour la tour Eiffel (`way/5013364`, modèle 4), ce point est à 24 m du
centre de son emprise (14,5 m à l'est, 18,8 m au sud), alors que le modèle est
centré sur son origine (boîte de −60,3 à 60,3 m). Un nœud est sa propre ancre.
"""

import logging
import re
import threading
import time

import requests
import shapely
from shapely.geometry import LineString, MultiPoint, Point, Polygon
from shapely.ops import polygonize

from .monuments import attente_overpass, interroger_overpass, touche

journal = logging.getLogger(__name__)

# Réponse d'Overpass gardée en mémoire, par emprise : une page rechargée ne le
# réinterroge pas, et un modèle tagué depuis apparaît au bout d'une heure.
MODELES_DUREE_S = 3600
# Arrondi des coordonnées : 7 décimales, un centimètre, celui d'OSM.
DECIMALES = 7
# `direction` en lettres, du nord dans le sens des aiguilles d'une montre :
# les seize points du compas d'OpenStreetMap.
POINTS_CARDINAUX = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
# Rôles des membres d'une relation qui en dessinent l'emprise : `outer` d'un
# multipolygone, `outline` d'une relation `type=building`.
ROLES_EMPRISE = ("outer", "outline")
_TYPES = {"node": 0, "way": 1, "relation": 2}


class ModelesIndisponibles(RuntimeError):
    """Overpass n'a pas répondu, ou trop de fils l'attendent : la page garde les
    blocs des monuments, rien n'est gardé."""


def requete(west, south, east, north):
    """Les nœuds, chemins et relations qui portent `3dmr`, avec leur géométrie."""
    return ("[out:json][timeout:60];\n"
            f'nwr["3dmr"]({south},{west},{north},{east});\nout geom;')


def ordre(element):
    """L'ordre d'Overpass : les nœuds, puis les chemins, puis les relations, par
    identifiant."""
    return _TYPES[element["type"]], element["id"]


def touche_element(element, rectangle):
    """Comme le filtre d'Overpass : un nœud dans le rectangle, ou une ligne qui
    le traverse."""
    if element["type"] == "node":
        return rectangle.covers(Point(element["lon"], element["lat"]))
    return touche(element, rectangle)


def id_3dmr(valeur):
    """Le numéro d'un modèle, `3dmr=4` ; None pour une valeur sans numéro
    (`3dmr=yes`, vu en France) ou qui en porte plusieurs."""
    texte = str(valeur or "").strip()
    return int(texte) if re.fullmatch(r"\d+", texte) else None


def direction_deg(valeur):
    """Le cap de `direction`, en degrés depuis le nord dans le sens des aiguilles
    d'une montre : un nombre ou un point du compas ; None sinon (une plage
    « 90-180 », un mot)."""
    texte = str(valeur or "").strip().upper()
    if texte in POINTS_CARDINAUX:
        return POINTS_CARDINAUX.index(texte) * 22.5
    try:
        cap = float(texte)
    except ValueError:
        return None
    return cap % 360 if cap == cap and abs(cap) != float("inf") else None


def _lignes_emprise(element):
    """Les lignes [(lon, lat), …] qui dessinent l'emprise d'un chemin ou d'une
    relation."""
    if element["type"] == "way":
        geometries = [element.get("geometry")]
    else:
        geometries = [m.get("geometry") for m in element.get("members", [])
                      if m.get("role") in ROLES_EMPRISE]
    return [[(p["lon"], p["lat"]) for p in g] for g in geometries if g and len(g) >= 2]


def emprises(element):
    """Les polygones de l'emprise : un chemin fermé, ou les anneaux que forment
    les membres extérieurs d'une relation, même découpés en plusieurs chemins.
    [] pour un nœud ou une ligne ouverte."""
    if element["type"] == "node":
        return []
    lignes = _lignes_emprise(element)
    if element["type"] == "way":
        ligne = lignes[0] if lignes else []
        if len(ligne) < 4 or ligne[0] != ligne[-1]:
            return []
        polys = [Polygon(ligne).buffer(0)]
    else:
        polys = list(polygonize([LineString(ligne) for ligne in lignes]))
    return [p for p in polys if not p.is_empty and p.area > 0 and p.geom_type == "Polygon"]


def ancre(element, polys):
    """(lon, lat) où se pose l'origine du modèle : le centre de l'emprise, le
    nœud lui-même, ou le centre des points d'une ligne."""
    if element["type"] == "node":
        return element["lon"], element["lat"]
    if polys:
        centre = shapely.union_all(polys).centroid
    else:
        centre = MultiPoint([p for ligne in _lignes_emprise(element) for p in ligne]).centroid
    return centre.x, centre.y


def modeles_pour_emprise(brut):
    """Les modèles d'une réponse de la forme d'Overpass, prêts pour la page.

    Returns:
        [{cle, id, nom, ancre, emprises, direction}] dans l'ordre d'Overpass :
        `cle` « way/5013364 », `id` le numéro du modèle, `ancre` [lon, lat],
        `emprises` les anneaux extérieurs [[lon, lat], …] ([] pour un nœud),
        `direction` en degrés ou None. Les valeurs sans numéro sont écartées.
    """
    modeles = []
    for e in brut.get("elements", []):
        tags = e.get("tags") or {}
        numero = id_3dmr(tags.get("3dmr"))
        if numero is None:
            continue
        polys = emprises(e)
        if e["type"] != "node" and not polys and not _lignes_emprise(e):
            continue                 # une relation sans géométrie lue
        lon, lat = ancre(e, polys)
        modeles.append({
            "cle": f"{e['type']}/{e['id']}",
            "id": numero,
            "nom": tags.get("name"),
            "ancre": [round(lon, DECIMALES), round(lat, DECIMALES)],
            "emprises": [[[round(x, DECIMALES), round(y, DECIMALES)] for x, y in p.exterior.coords]
                         for p in polys],
            "direction": direction_deg(tags.get("direction")),
        })
    return modeles


def aucun_modele(west, south, east, north):
    """La lecture d'une base OSM d'avant les modèles : aucun, sans Overpass."""
    return {"elements": []}


class LecteurOverpass:
    """Les éléments `3dmr` d'une emprise, lus à Overpass, à la place de la base
    locale ; chaque réponse est gardée MODELES_DUREE_S en mémoire. `lire` :
    (west, south, east, north) -> réponse d'Overpass, injectable pour les tests.

    Raises:
        ModelesIndisponibles si Overpass n'a pas répondu, ou si toutes ses
        places sont prises (monuments.attente_overpass).
    """

    def __init__(self, lire=None, duree_s=MODELES_DUREE_S, horloge=time.monotonic):
        self.lire = lire or (lambda *rectangle: interroger_overpass(requete(*rectangle)))
        self.duree_s = duree_s
        self.horloge = horloge
        self._gardees = {}
        self._verrou = threading.Lock()

    def __call__(self, west, south, east, north):
        cle = (west, south, east, north)
        with self._verrou:
            gardee = self._gardees.get(cle)
        if gardee and self.horloge() - gardee[0] < self.duree_s:
            return gardee[1]
        with attente_overpass(ModelesIndisponibles):
            try:
                brut = self.lire(*cle)
            except requests.RequestException as exc:
                raise ModelesIndisponibles(str(exc)) from exc
        maintenant = self.horloge()
        with self._verrou:
            self._gardees = {c: g for c, g in self._gardees.items() if maintenant - g[0] < self.duree_s}
            self._gardees[cle] = (maintenant, brut)
        return brut
