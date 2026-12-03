"""Lignes électriques à haute tension de la BD TOPO, avec leurs supports.

La BD TOPO ne décrit que le réseau de transport (RTE, 63 à 400 kV) : les
lignes de distribution d'Enedis, sur poteaux devant les maisons, n'y sont pas.

Deux couches, qui ne se recouvrent qu'en partie :

- `ligne_electrique` : l'axe de chaque ligne. Ses sommets sont les supports —
  l'écart entre sommets est celui des pylônes, 249 m en médiane en 63 kV,
  335 m en 225 kV, 494 m en 400 kV (mesuré sur 1 538 portées autour de
  Versailles, du Pont du Gard et de Carcassonne) ;
- `pylone` : des points avec une hauteur, mais pour une part seulement des
  supports (13 pylônes pour 269 sommets autour de Carcassonne).

Chaque sommet reçoit donc la hauteur du pylône BD TOPO posé dessus, et à
défaut la hauteur médiane des pylônes de sa tension.

Le WFS rend une ligne dès que sa boîte englobante touche l'emprise : autour de
Gordes, une ligne de 400 kV dont aucun point ne passe à moins de 22 km. Seules
les portées qui traversent vraiment l'emprise sont gardées, avec leurs deux
supports, même celui qui tombe au-dehors : le câble doit aller jusqu'au bord.
"""

import math

from shapely.geometry import LineString, box

COUCHE_LIGNES = "BDTOPO_V3:ligne_electrique"
COUCHE_PYLONES = "BDTOPO_V3:pylone"

# Hauteur médiane des pylônes BD TOPO rattachés à une ligne de cette tension
# (à moins de 10 m d'un de ses sommets), sur les trois mêmes zones :
#
#   tension   pylônes   p25    médiane   p75
#   63 kV       323     15,9    23,0     26,8 m
#   225 kV       89     29,7    35,2     47,5 m
#   400 kV      112     45,0    50,5     52,1 m
HAUTEUR_PAR_TENSION_M = {"63 kV": 23.0, "90 kV": 23.0, "150 kV": 35.2,
                         "225 kV": 35.2, "400 kV": 50.5}
# Tension inconnue : la plus basse, celle des lignes les plus nombreuses.
HAUTEUR_PAR_DEFAUT_M = 23.0
# Un pylône BD TOPO est rattaché au sommet de ligne le plus proche en deçà.
PYLONE_RAYON_M = 10.0


def _metres(lat0):
    kx = 111320 * math.cos(math.radians(lat0))
    return lambda a, b: math.hypot((a[0] - b[0]) * kx, (a[1] - b[1]) * 111320)


def lignes_pour_emprise(west, south, east, north, lignes, pylones):
    """Lignes à haute tension qui traversent l'emprise, supports compris.

    Args:
        lignes, pylones: GeoJSON des couches ligne_electrique et pylone, lues
            sur une emprise au moins aussi grande.

    Returns:
        liste de {tension, gestionnaire, supports: [[lon, lat, hauteur_m,
        mesuree], ...]} — une entrée par suite continue de portées qui
        touchent l'emprise ; `mesuree` dit si la hauteur vient d'un pylône BD
        TOPO ou de la médiane de la tension.
    """
    emprise = box(west, south, east, north)
    hauteur = _hauteurs(pylones, (south + north) / 2)
    out = _suites(lignes, lambda a, b: LineString([a, b]).intersects(emprise))
    return [{"tension": tension, "gestionnaire": props.get("gestionnaire"),
             "supports": [[round(s[0], 7), round(s[1], 7), *hauteur(s, tension)] for s in suite]}
            for tension, props, suite, _ in out]


def _hauteurs(pylones, lat0):
    """(sommet, tension) -> (hauteur, mesuree) : le pylône BD TOPO le plus
    proche à moins de PYLONE_RAYON_M, sinon la médiane de la tension."""
    distance = _metres(lat0)
    pts_pylones = [((p.get("geometry") or {}).get("coordinates"), (p.get("properties") or {}).get("hauteur"))
                   for p in (pylones or {}).get("features", [])]
    pts_pylones = [(c[:2], h) for c, h in pts_pylones if c and h]

    def hauteur(sommet, tension):
        proches = [(distance(sommet, c), h) for c, h in pts_pylones]
        proches = [x for x in proches if x[0] <= PYLONE_RAYON_M]
        if proches:
            return min(proches)[1], True
        return HAUTEUR_PAR_TENSION_M.get(tension, HAUTEUR_PAR_DEFAUT_M), False
    return hauteur


def _suites(lignes, garder):
    """Les portées (a, b) que `garder` retient, en suites continues :
    [(tension, propriétés, sommets, fin)], `fin` vrai si la suite s'arrête
    au bout de la ligne."""
    out = []
    for f in (lignes or {}).get("features", []):
        geom = f.get("geometry") or {}
        props = f.get("properties") or {}
        if geom.get("type") == "LineString":
            troncons = [geom["coordinates"]]
        elif geom.get("type") == "MultiLineString":
            troncons = geom["coordinates"]
        else:
            continue
        tension = props.get("voltage")
        for coords in troncons:
            sommets = [c[:2] for c in coords]
            # Portées qui touchent l'emprise, regroupées en suites continues.
            suite = []
            for a, b in zip(sommets, sommets[1:]):
                if garder(a, b):
                    if not suite or suite[-1] != a:
                        if suite:
                            out.append((tension, props, suite, False))
                        suite = [a]
                    suite.append(b)
            if suite:
                out.append((tension, props, suite, suite[-1] is sommets[-1]))
    return out


# --- La vue en voiture ----------------------------------------------------------------------------
#
# La voiture n'a pas de scène : elle lit les lignes par bloc de BLOC_M de la
# grille Lambert-93, gardé sur disque. Un pylône de 35 m se voit de loin, et
# les portées font des centaines de mètres : des blocs de 5 km, quand ceux
# d'Enedis en font 1.
BLOC_M = 5000
BLOC_VERSION = 1
# La BD TOPO est mise à jour chaque trimestre : un bloc se relit après trois mois.
BLOC_JOURS = 90
# Blocs neufs par heure et par adresse IP : à 130 km/h, la voiture en
# traverse un toutes les 2 min 20 s, avec ses voisins jusqu'à 3 km.
BLOCS_PAR_HEURE = 150
# Une portée appartient au bloc de son premier support ; le second peut être
# au-dehors, et sa hauteur vient d'un pylône lu jusque-là. Portées BD TOPO
# mesurées le 3 décembre 2026 : médiane 363 m et 1 138 m au plus autour de
# Gardanne (460 portées), 404 et 1 027 m à Fos (372), 324 et 2 266 m en
# Maurienne (262 ; 1 889 m au 99e centile), où les lignes sautent la vallée.
PYLONES_MARGE_M = 2500


def verifier_bloc(bi, bj):
    """
    Raises:
        BlocHorsEmprise si aucun carré du bloc (bi, bj) n'est servi.
    """
    from .bornes import BlocHorsEmprise
    from .carres import CARRE_M, CARRES_I, CARRES_J
    n = BLOC_M // CARRE_M
    i0, j0 = bi * n, bj * n
    if not (i0 + n > CARRES_I[0] and i0 < CARRES_I[1] and j0 + n > CARRES_J[0] and j0 < CARRES_J[1]):
        raise BlocHorsEmprise(f"Le bloc {bi}, {bj} est hors de France métropolitaine, seule servie.")


def fetch_lignes(west, south, east, north):
    """Les lignes BD TOPO qui touchent l'emprise, et les pylônes jusqu'à
    PYLONES_MARGE_M au-delà.

    Raises:
        requests.RequestException si une couche n'a pas pu être lue en entier.
    """
    import datetime
    from .couches import lire_couche
    from .geopf import en_parallele
    dlat = PYLONES_MARGE_M / 111320
    dlon = dlat / math.cos(math.radians((south + north) / 2))
    lignes, pylones = en_parallele(
        lambda: lire_couche(COUCHE_LIGNES, west, south, east, north),
        lambda: lire_couche(COUCHE_PYLONES, west - dlon, south - dlat, east + dlon, north + dlat))
    return {"lignes": lignes, "pylones": pylones, "lu_le": datetime.date.today().isoformat()}


def lignes_du_bloc(bi, bj, lire=fetch_lignes):
    """Les lignes du bloc (bi, bj) de BLOC_M, Lambert-93 : chaque portée dont
    le premier support y tombe, en suites continues. Le dernier support d'une
    suite n'est dessiné (`fin`) qu'au bout de la ligne : sinon, c'est le
    premier de la suite d'un bloc voisin, et il n'est pas posé deux fois.

    Raises:
        requests.RequestException si une couche n'a pas pu être lue en entier.
    """
    from .carres import lambert93, wgs84
    x0, y0 = bi * BLOC_M, bj * BLOC_M
    coins = [wgs84(x, y) for x in (x0, x0 + BLOC_M) for y in (y0, y0 + BLOC_M)]
    w, s = min(c[0] for c in coins), min(c[1] for c in coins)
    e, n = max(c[0] for c in coins), max(c[1] for c in coins)
    brut = lire(w, s, e, n)

    def dedans(a, b):
        x, y = lambert93(a[0], a[1])
        return x0 <= x < x0 + BLOC_M and y0 <= y < y0 + BLOC_M

    hauteur = _hauteurs(brut["pylones"], (s + n) / 2)
    return {"version": BLOC_VERSION, "bloc": [bi, bj], "taille": BLOC_M, "lu_le": brut["lu_le"],
            "lignes": [{"tension": tension, "gestionnaire": props.get("gestionnaire"), "fin": fin,
                        "supports": [[round(p[0], 7), round(p[1], 7), *hauteur(p, tension)] for p in suite]}
                       for tension, props, suite, fin in _suites(brut["lignes"], dedans)]}
