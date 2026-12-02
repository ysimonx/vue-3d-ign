"""Réseau de distribution d'électricité d'Enedis autour du point.

Une couche à part, comme les bornes de recharge (vue3d/bornes.py) : **jamais
lue d'office**, la page ne la demande qu'au clic sur son bouton.

**La source.** L'open data d'Enedis (opendata.enedis.fr, plateforme
data-fair), sans clé : six jeux nationaux, lus par emprise (`bbox`) et page à
page. Les lignes sous Licence Ouverte 2.0 ; les poteaux sous ODbL. Mesuré le
2 décembre 2026 : autour de Puyloubier (1 km × 1 km), 84 tronçons basse
tension aériens, 235 souterrains, 21 tronçons moyenne tension souterrains,
117 poteaux et 8 postes, lus en 3 s ; 1 506 tronçons basse tension
souterrains sur le même carré au Quartier latin, en 0,2 s de comptage.

**Ce qu'Enedis publie, et ce qu'il tait.** Des positions seulement : ni
tension exacte, ni hauteur de support, ni section de câble. Les lignes sont
« restituées sous la forme d'un découpage en segments », chaque segment allant
d'un support au suivant. Enedis prévient que ses tracés sont indicatifs : à
Fruges, le laser LiDAR HD accroche les câbles d'une ligne moyenne tension en
plein champ à 3 à 30 m du tracé publié ; dans les rues de Puyloubier, le tracé
colle aux façades à un ou deux mètres près. Le laser ne voit ni les câbles
torsadés de la basse tension ni les poteaux, classés en bâtiment ou en
végétation (outils de mesure du 2 décembre, dans le carnet du projet).

**Daté.** Comme les bornes, la couche porte la date de sa lecture (`lu_le`),
que la page affiche ; « Reconstruire la scène » la relit. Elle est écrite
entière ou pas du tout : une page en échec, ou des pages qui ne comptent pas
autant d'objets que l'API en annonce, lèvent, et rien n'est écrit.
"""

import datetime
import logging
import time

import requests

journal = logging.getLogger(__name__)

# Format de la couche ; l'incrémenter ne refait qu'elle.
ENEDIS_VERSION = 1

API = "https://opendata.enedis.fr/data-fair/api/v1/datasets/{jeu}/lines"
# Les six jeux, par leur identifiant data-fair (le titre et le lien de leur
# page : opendata.enedis.fr/datasets/<slug>).
JEUX = {
    "hta_aerien": "7p9-paqaf6cckipnjiubcncw",     # Lignes électriques aériennes moyenne tension (HTA)
    "hta_souterrain": "dld8womlmzxpcox425-7yhma",  # Lignes électriques souterraines moyenne tension (HTA)
    "bt_aerien": "hxx7-ja0txok7ipb5tgsz4kv",       # Lignes électriques aériennes Basse Tension (BT)
    "bt_souterrain": "t8t1f6gz4u4jupflxkob-yj2",   # Lignes électriques souterraines Basse Tension (BT)
    "poteaux": "2vyjth8a7xr8m7ejxjjw-g5s",         # Position géographique des poteaux électriques HTA et BT
    "postes": "mz4i8bhjlm0k18i0af3aovtf",          # Postes électriques (postes HTA/BT)
}
LIGNES = ("hta_aerien", "hta_souterrain", "bt_aerien", "bt_souterrain")
POINTS = ("poteaux", "postes")
# 2 000 passe (essayé le 2 décembre 2026) ; 1 000 laisse de la marge, et le
# Quartier latin (1 506 tronçons souterrains au km²) tient en deux pages.
PAGE = 1000
ESSAIS = 3
ATTENTE_S = 3
TIMEOUT_S = 60
# Sept décimales : le centimètre, bien en deçà de ce que vaut le tracé.
DECIMALES = 7


def _lire(url, params=None):
    """Une réponse JSON de l'open data d'Enedis, réessayée."""
    dernier = None
    for essai in range(ESSAIS):
        try:
            reponse = requests.get(url, params=params, headers={"User-Agent": "vue-3d-ign"},
                                   timeout=TIMEOUT_S)
            if not reponse.ok:
                raise requests.RequestException(f"HTTP {reponse.status_code} sur {url[:120]}")
            return reponse.json()
        except (requests.RequestException, ValueError) as exc:
            dernier = exc
            if essai + 1 < ESSAIS:
                time.sleep(ATTENTE_S)
    raise requests.RequestException(f"open data d'Enedis injoignable : {dernier}")


def _jeu(jeu, west, south, east, north):
    """Toutes les entités GeoJSON d'un jeu dans l'emprise, page après page."""
    page = _lire(API.format(jeu=jeu), {"bbox": f"{west},{south},{east},{north}",
                                       "size": PAGE, "format": "geojson"})
    total = page.get("total")
    entites = list(page.get("features") or [])
    while page.get("next") and page.get("features"):
        page = _lire(page["next"])
        entites += page.get("features") or []
    if total is not None and len(entites) != total:
        raise requests.RequestException(f"{len(entites)} objets lus sur {total} annoncés ({jeu})")
    return entites


def fetch_enedis(west, south, east, north):
    """Les six jeux d'Enedis dans l'emprise.

    Returns:
        {"jeux": {nom: [entité GeoJSON]}, "lu_le": date ISO}.

    Raises:
        requests.RequestException si un jeu n'a pas pu être lu en entier.
    """
    lu_le = datetime.date.today().isoformat()
    return {"jeux": {nom: _jeu(jeu, west, south, east, north) for nom, jeu in JEUX.items()},
            "lu_le": lu_le}


def _point(c):
    try:
        lon, lat = float(c[0]), float(c[1])
    except (TypeError, ValueError, IndexError):
        return None
    return [round(lon, DECIMALES), round(lat, DECIMALES)]


def _traces(geometrie):
    """Les suites de points d'une géométrie linéaire, sans les sommets répétés."""
    geometrie = geometrie or {}
    if geometrie.get("type") == "LineString":
        brutes = [geometrie.get("coordinates") or []]
    elif geometrie.get("type") == "MultiLineString":
        brutes = geometrie.get("coordinates") or []
    else:
        return []
    traces = []
    for brute in brutes:
        trace = []
        for c in brute:
            p = _point(c)
            if p and (not trace or p != trace[-1]):
                trace.append(p)
        if len(trace) >= 2:
            traces.append(trace)
    return traces


def _dans(p, west, south, east, north):
    return west <= p[0] <= east and south <= p[1] <= north


def enedis_pour_emprise(west, south, east, north, brut):
    """La couche du réseau Enedis de l'emprise.

    Les lignes gardent leur tracé entier, même s'il sort de l'emprise : un
    câble coupé au bord tomberait au sol. Les poteaux et les postes hors de
    l'emprise (`bbox` de l'API prend ce qui la touche) ne sont pas gardés.

    Returns:
        dict(version, lu_le, lignes, poteaux, postes, nombres) ; `lignes` :
        {nom du jeu : [[[lon, lat], …], …]}, `poteaux` et `postes` :
        [[lon, lat], …], `nombres` : objets gardés par jeu.
    """
    jeux = (brut or {}).get("jeux") or {}
    lignes = {nom: [t for e in jeux.get(nom) or [] for t in _traces(e.get("geometry"))] for nom in LIGNES}
    points = {}
    for nom in POINTS:
        vus, liste = set(), []
        for e in jeux.get(nom) or []:
            g = e.get("geometry") or {}
            p = _point(g.get("coordinates")) if g.get("type") == "Point" else None
            if p and _dans(p, west, south, east, north) and tuple(p) not in vus:
                vus.add(tuple(p))
                liste.append(p)
        points[nom] = liste
    nombres = {nom: len(lignes[nom]) for nom in LIGNES} | {nom: len(points[nom]) for nom in POINTS}
    journal.info("Réseau Enedis : %s", ", ".join(f"{n} {nom}" for nom, n in nombres.items()))
    return {"version": ENEDIS_VERSION, "lu_le": (brut or {}).get("lu_le"), "lignes": lignes,
            "poteaux": points["poteaux"], "postes": points["postes"], "nombres": nombres}
