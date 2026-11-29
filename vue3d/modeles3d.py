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

**Les surcharges locales** montrent un modèle avant sa publication : un
dossier, `VUE3D_MODELES` (sur le disque externe), porte `3dmr-overrides.json`
et des `.glb`, ceux que SolidCraft exporte. Une entrée, par clé OSM, donne le
fichier à montrer et de quoi le caler ; sans fichier, elle corrige le calage
d'un modèle de 3dmr.eu. Relu à chaque demande : un export refait se voit en
rechargeant la page. Un objet pas encore tagué `3dmr` se lit à l'API
d'OpenStreetMap, le jour même de son édition.
"""

import json
import logging
import math
import os
import re
import threading
import time

import requests
import shapely
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box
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


def modele(element, numero):
    """Le modèle `numero` posé sur l'élément, pour la page ; None pour une
    relation dont aucune géométrie n'a été lue."""
    tags = element.get("tags") or {}
    polys = emprises(element)
    if element["type"] != "node" and not polys and not _lignes_emprise(element):
        return None
    lon, lat = ancre(element, polys)
    return {
        "cle": f"{element['type']}/{element['id']}",
        "id": numero,
        "nom": tags.get("name"),
        "ancre": [round(lon, DECIMALES), round(lat, DECIMALES)],
        "emprises": [[[round(x, DECIMALES), round(y, DECIMALES)] for x, y in p.exterior.coords]
                     for p in polys],
        "direction": direction_deg(tags.get("direction")),
    }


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
        numero = id_3dmr((e.get("tags") or {}).get("3dmr"))
        m = modele(e, numero) if numero is not None else None
        if m:
            modeles.append(m)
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


# Le fichier des surcharges, dans le dossier de VUE3D_MODELES.
NOM_SURCHARGES = "3dmr-overrides.json"
# Un fichier du dossier, servi à la page : un nom simple, jamais un chemin.
FICHIER_MODELE = re.compile(r"[\w.-]+\.glb")
CLE_OSM = re.compile(r"(node|way|relation)/(\d+)")
API_OSM = "https://api.openstreetmap.org/api/0.6"
API_OSM_TIMEOUT_S = 20


def _nombre_fini(valeur, defaut):
    if valeur is None:
        return defaut
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float)) or not math.isfinite(valeur):
        raise ValueError(f"nombre attendu, pas {valeur!r}")
    return float(valeur)


def surcharge(entree):
    """Une entrée de `3dmr-overrides.json`, telle que la page la lit.

    Returns:
        {libelle, url, decalage, rotation, echelle} : `url` l'adresse du
        `.glb` (None : celui de 3dmr.eu), `decalage` [est, haut, sud] en
        mètres, `rotation` en degrés dans le sens des aiguilles d'une montre vu
        de dessus, `echelle` un facteur.

    Raises:
        ValueError si l'entrée est mal formée.
    """
    if not isinstance(entree, dict):
        raise ValueError("objet attendu")
    url = entree.get("url")
    if url is not None:
        url = str(url).removeprefix("/models/")
        if FICHIER_MODELE.fullmatch(url):
            url = f"api/modeles/fichier/{url}"
        elif not re.fullmatch(r"https://\S+", url):
            raise ValueError(f"url : un fichier .glb du dossier ou une adresse https, pas {url!r}")
    decalage = entree.get("offsetMeters", [0, 0, 0])
    if not isinstance(decalage, list) or len(decalage) != 3:
        raise ValueError("offsetMeters : trois nombres, [est, haut, sud]")
    echelle = _nombre_fini(entree.get("scale"), 1.0)
    if echelle <= 0:
        raise ValueError("scale : un nombre positif")
    libelle = entree.get("label")
    return {"libelle": None if libelle is None else str(libelle), "url": url,
            "decalage": [_nombre_fini(v, 0.0) for v in decalage],
            "rotation": _nombre_fini(entree.get("rotationDeg"), 0.0), "echelle": echelle}


def element_osm(cle):
    """L'élément `cle` (« way/123 ») lu à l'API d'OpenStreetMap, de la forme
    d'Overpass `out geom`.

    Raises:
        requests.RequestException, ValueError si l'API ne le rend pas.
    """
    genre, ident = CLE_OSM.fullmatch(cle).groups()
    adresse = f"{API_OSM}/{genre}/{ident}{'' if genre == 'node' else '/full'}.json"
    reponse = requests.get(adresse, headers={"User-Agent": "vue-3d-ign"}, timeout=API_OSM_TIMEOUT_S)
    reponse.raise_for_status()
    objets = reponse.json()["elements"]
    noeuds = {o["id"]: {"lat": o["lat"], "lon": o["lon"]} for o in objets if o["type"] == "node"}
    chemins = {o["id"]: [noeuds[n] for n in o["nodes"] if n in noeuds] for o in objets if o["type"] == "way"}
    objet = next(o for o in objets if o["type"] == genre and o["id"] == int(ident))
    element = {"type": genre, "id": objet["id"], "tags": objet.get("tags") or {}}
    if genre == "node":
        element.update(lat=objet["lat"], lon=objet["lon"])
    elif genre == "way":
        element["geometry"] = chemins[objet["id"]]
    else:
        element["members"] = [{"role": m["role"], "geometry": chemins[m["ref"]]}
                              for m in objet["members"] if m["type"] == "way" and m["ref"] in chemins]
    return element


class Surcharges:
    """Les surcharges locales du dossier `dossier` (vue3d/modeles3d.py, en
    tête). `lire_element` : cle -> élément de la forme d'Overpass, pour un
    objet que la liste des modèles ne porte pas ; injectable pour les tests,
    gardé MODELES_DUREE_S en mémoire.

    Rien ne fait échouer la liste des modèles : un fichier absent, vide ou mal
    formé, un objet que l'API ne rend pas, sont tus ou dits au journal, une
    fois par version du fichier.
    """

    def __init__(self, dossier, lire_element=element_osm, duree_s=MODELES_DUREE_S,
                 horloge=time.monotonic):
        self.dossier = dossier
        self.lire_element = lire_element
        self.duree_s = duree_s
        self.horloge = horloge
        self._elements = {}
        self._signales = set()
        self._verrou = threading.Lock()

    def entrees(self):
        """{cle OSM: surcharge} du fichier, relu à chaque appel ; {} sans lui."""
        chemin = os.path.join(self.dossier, NOM_SURCHARGES)
        try:
            etat = os.stat(chemin)
            with open(chemin, encoding="utf-8") as f:
                texte = f.read()
        except FileNotFoundError:
            if not os.path.isdir(self.dossier):
                self._signaler("dossier", "Surcharges des modèles : dossier %s absent (disque démonté ?)",
                               self.dossier)
            return {}
        version = (etat.st_mtime_ns, etat.st_size)
        if not texte.strip():
            return {}
        try:
            brut = json.loads(texte)
            if not isinstance(brut, dict):
                raise ValueError("un objet {clé OSM : surcharge} attendu")
        except ValueError as exc:
            self._signaler(version, "Surcharges des modèles : %s illisible (%s)", chemin, exc)
            return {}
        entrees = {}
        for cle, entree in brut.items():
            try:
                if not CLE_OSM.fullmatch(cle):
                    raise ValueError("clé « node/… », « way/… » ou « relation/… » attendue")
                entrees[cle] = surcharge(entree)
            except ValueError as exc:
                self._signaler((version, cle), "Surcharge %s ignorée : %s", cle, exc)
        return entrees

    def _signaler(self, cle, message, *args):
        """Dit `message` au journal une seule fois par `cle` : chaque demande
        relit le fichier, une erreur n'est dite qu'à sa première lecture."""
        with self._verrou:
            if cle in self._signales:
                return
            self._signales.add(cle)
        journal.warning(message, *args)

    def _element(self, cle):
        maintenant = self.horloge()
        with self._verrou:
            garde = self._elements.get(cle)
        if garde and maintenant - garde[0] < self.duree_s:
            return garde[1]
        try:
            element = self.lire_element(cle)
        except (requests.RequestException, ValueError, KeyError, StopIteration) as exc:
            journal.warning("Surcharge %s : objet illisible à l'API d'OpenStreetMap (%s)", cle, exc)
            return None
        with self._verrou:
            self._elements[cle] = (maintenant, element)
        return element

    def appliquer(self, modeles, west, south, east, north):
        """Les modèles de l'emprise avec leurs surcharges : posée sur un modèle
        de 3dmr.eu, une surcharge le recale (ou le remplace, avec `url`) ; sur
        un autre objet de l'emprise, elle y pose son fichier."""
        entrees = self.entrees()
        if not entrees:
            return modeles
        par_cle = {m["cle"]: m for m in modeles}
        rectangle = box(west, south, east, north)
        for cle, s in entrees.items():
            if cle in par_cle:
                par_cle[cle]["surcharge"] = s
                continue
            if not s["url"]:
                continue                  # rien à montrer : pas de modèle à recaler
            element = self._element(cle)
            if not element or not touche_element(element, rectangle):
                continue
            m = modele(element, None)
            if m:
                m["surcharge"] = s
                modeles.append(m)
        return modeles
