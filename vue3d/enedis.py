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

**Recalage sur le LiDAR HD.** Les lignes moyenne tension aériennes sont
recalées sur les câbles que voit le laser (recaler_trace). Le nuage n'est pas
relu pour elles : la couche du nuage de la scène, que la page lit de toute
façon, en garde les points qui peuvent être des câbles (vue3d/nuage.py,
`fils`), et Cache.obtenir_enedis les joint à la réponse d'Enedis. Relire le
nuage au clic coûtait une minute et 46 Mo par dalle à Fruges, et la
Géoplateforme a répondu 429 au deuxième essai (2 décembre 2026). Sur chaque
portée, la droite que dessinent ces points, si elle en porte assez, déplace
les supports ; leur hauteur suit celle des câbles. Sans LiDAR HD, rien n'est
recalé : un fait, pas un incident.

**Daté.** Comme les bornes, la couche porte la date de sa lecture (`lu_le`),
que la page affiche ; « Reconstruire la scène » la relit. Elle est écrite
entière ou pas du tout : une page en échec, ou des pages qui ne comptent pas
autant d'objets que l'API en annonce, lèvent, et rien n'est écrit.
"""

import concurrent.futures
import datetime
import logging
import math
import time

import numpy as np
import requests

from .nuage import depuis_lambert93, vers_lambert93

journal = logging.getLogger(__name__)

# Format de la couche ; l'incrémenter ne refait qu'elle.
# 2 : les lignes moyenne tension aériennes recalées sur le LiDAR HD.
# 3 : lue sur deux fois le côté de la zone (scene.emprise_enedis).
ENEDIS_VERSION = 3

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
# Tri des pages, celui que data-fair applique sans qu'on le demande : son
# `after` en reprend les clés.
TRI = "_i,_rand"
ESSAIS = 3
ATTENTE_S = 3
TIMEOUT_S = 60
# Sept décimales : le centimètre, bien en deçà de ce que vaut le tracé.
DECIMALES = 7

# Recalage des lignes moyenne tension aériennes sur les câbles du LiDAR HD
# (vue3d/nuage.py, points_de_fil). À Fruges, en plein champ, un point tous
# les 20 à 25 m, à 3 à 30 m du tracé publié : un support ne bouge pas de plus
# de DEPLACEMENT_MAX_M, et une portée ne prend que les points de son couloir.
COULOIR_M = 35
# Une portée n'est recalée que si FIL_POINTS_MIN points au moins tombent à
# FIL_TOLERANCE_M d'une même droite, étalés sur FIL_ETENDUE de sa longueur, et
# que cette droite ne tourne pas de plus de FIL_ANGLE_MAX_DEG par rapport au
# tracé : en deçà, deux ou trois oiseaux ou un bout de grue feraient une ligne.
FIL_POINTS_MIN = 4
FIL_TOLERANCE_M = 1.0
FIL_ETENDUE = 0.4
FIL_ANGLE_MAX_DEG = 25
# Un support ne bouge pas de plus que le couloir lu.
DEPLACEMENT_MAX_M = COULOIR_M
# Flèche conventionnelle des portées (celle de la page, couches/enedis.js) :
# la moyenne d'une parabole est aux deux tiers de sa flèche sous les
# attaches, que la hauteur médiane des points d'un câble sous-estime d'autant.
FLECHE_HTA = 0.03
HAUTEUR_ATTACHE_BORNES_M = (6.0, 25.0)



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
    """Toutes les entités GeoJSON d'un jeu dans l'emprise, page après page.

    En GeoJSON, data-fair donne le total mais pas de lien `next` (son format
    JSON l'a) : la page suivante se demande avec `after`, les clés de tri du
    dernier objet lu. Avant, seule la première page était lue, et une emprise
    de plus de PAGE tronçons échouait : 1 000 lus sur 1 097 annoncés en ville,
    le 3 décembre 2026 ; 6 367 sur 6 367 autour de l'Étoile ainsi.
    """
    parametres = {"bbox": f"{west},{south},{east},{north}", "size": PAGE, "format": "geojson",
                  "sort": TRI}
    page = _lire(API.format(jeu=jeu), parametres)
    total = page.get("total")
    entites = list(page.get("features") or [])
    dernieres = entites
    while len(dernieres) == PAGE and (total is None or len(entites) < total):
        cles = dernieres[-1].get("properties") or {}
        page = _lire(API.format(jeu=jeu), parametres | {"after": ",".join(str(cles.get(c)) for c in TRI.split(","))})
        dernieres = page.get("features") or []
        entites += dernieres
    if total is not None and len(entites) != total:
        raise requests.RequestException(f"{len(entites)} objets lus sur {total} annoncés ({jeu})")
    return entites


def _jeux(noms, west, south, east, north):
    """Les jeux `noms` dans l'emprise, lus ensemble : leurs pages se suivent
    (`after`), mais rien n'oblige les jeux à s'attendre. Autour de l'Étoile,
    sur 2 km de côté, 14,1 s l'un après l'autre, dont 8,9 s pour les
    10 173 tronçons basse tension souterrains (3 décembre 2026).

    Raises:
        requests.RequestException si un jeu n'a pas pu être lu en entier.
    """
    with concurrent.futures.ThreadPoolExecutor(len(noms)) as bassin:
        lus = bassin.map(lambda nom: _jeu(JEUX[nom], west, south, east, north), noms)
        return dict(zip(noms, lus))


def fetch_enedis(west, south, east, north):
    """Les six jeux d'Enedis dans l'emprise.

    Returns:
        {"jeux": {nom: [entité GeoJSON]}, "lu_le": date ISO, "fils": None} ;
        Cache.obtenir_enedis y met les câbles du nuage (`fils`).

    Raises:
        requests.RequestException si un jeu n'a pas pu être lu en entier.
    """
    return {"jeux": _jeux(tuple(JEUX), west, south, east, north),
            "lu_le": datetime.date.today().isoformat(), "fils": None}


def a_des_lignes_aeriennes_hta(couche, west, south, east, north):
    """Vrai si une portée HTA aérienne de la couche a un bout dans l'emprise :
    le recalage a alors besoin des câbles du nuage."""
    return any(_dans(p, west, south, east, north) for t in couche["lignes"]["hta_aerien"] for p in t)


def _droite_du_fil(xa, ya, xb, yb, fx, fy, fh):
    """La droite des câbles d'une portée : (point, direction unitaire,
    hauteur médiane) ou None si les points n'en dessinent pas une."""
    longueur = math.hypot(xb - xa, yb - ya)
    if longueur < 10:
        return None
    ux, uy = (xb - xa) / longueur, (yb - ya) / longueur
    t = (fx - xa) * ux + (fy - ya) * uy
    n = -(fx - xa) * uy + (fy - ya) * ux
    dans = (t > 0) & (t < longueur) & (np.abs(n) < COULOIR_M)
    px, py, ph, pt = fx[dans], fy[dans], fh[dans], t[dans]
    if len(px) < FIL_POINTS_MIN:
        return None
    # Toutes les paires de points (peu nombreux : un tous les 20 m) ; la
    # droite qui en garde le plus, à FIL_TOLERANCE_M près.
    meilleur = None
    cos_max = math.cos(math.radians(FIL_ANGLE_MAX_DEG))
    for a in range(len(px)):
        for b in range(a + 1, len(px)):
            dx, dy = px[b] - px[a], py[b] - py[a]
            d = math.hypot(dx, dy)
            if d < 5 or abs(dx * ux + dy * uy) / d < cos_max:
                continue
            dist = np.abs(-(px - px[a]) * dy / d + (py - py[a]) * dx / d)
            garde = dist < FIL_TOLERANCE_M
            if meilleur is None or garde.sum() > meilleur.sum():
                meilleur = garde
    if meilleur is None or meilleur.sum() < FIL_POINTS_MIN:
        return None
    if np.ptp(pt[meilleur]) < FIL_ETENDUE * longueur:
        return None
    # Ajustée sur les points gardés (axe principal).
    gx, gy = px[meilleur], py[meilleur]
    cx, cy = gx.mean(), gy.mean()
    _, _, v = np.linalg.svd(np.column_stack([gx - cx, gy - cy]), full_matrices=False)
    dx, dy = v[0]
    if dx * ux + dy * uy < 0:
        dx, dy = -dx, -dy
    return (cx, cy), (dx, dy), float(np.median(ph[meilleur]))


def _projeter(p, droite):
    (cx, cy), (dx, dy), _ = droite
    t = (p[0] - cx) * dx + (p[1] - cy) * dy
    return cx + t * dx, cy + t * dy


def _croiser(d1, d2):
    """Intersection de deux droites, ou None si elles sont presque parallèles."""
    (x1, y1), (a1, b1), _ = d1
    (x2, y2), (a2, b2), _ = d2
    det = a1 * b2 - b1 * a2
    if abs(det) < math.sin(math.radians(5)):
        return None
    t = ((x2 - x1) * b2 - (y2 - y1) * a2) / det
    return x1 + t * a1, y1 + t * b1


def recaler_trace(xs, ys, fx, fy, fh):
    """Supports d'un tracé (Lambert-93) recalés sur les câbles du LiDAR.

    Returns:
        (xs, ys, hauteurs, portées recalées) : hauteurs d'attache estimées
        par support, None là où aucune portée voisine n'est recalée.
    """
    n = len(xs)
    droites = [_droite_du_fil(xs[i], ys[i], xs[i + 1], ys[i + 1], fx, fy, fh) for i in range(n - 1)]
    nx, ny, hauteurs = list(xs), list(ys), [None] * n
    for k in range(n):
        voisines = [(droites[i], math.hypot(xs[i + 1] - xs[i], ys[i + 1] - ys[i]))
                    for i in (k - 1, k) if 0 <= i < n - 1 and droites[i]]
        if not voisines:
            continue
        p = (xs[k], ys[k])
        if len(voisines) == 2:
            q = _croiser(voisines[0][0], voisines[1][0])
            if q is None:
                q1, q2 = _projeter(p, voisines[0][0]), _projeter(p, voisines[1][0])
                q = ((q1[0] + q2[0]) / 2, (q1[1] + q2[1]) / 2)
        else:
            q = _projeter(p, voisines[0][0])
        if math.hypot(q[0] - p[0], q[1] - p[1]) <= DEPLACEMENT_MAX_M:
            nx[k], ny[k] = q
        h = np.mean([d[2] + 2 / 3 * FLECHE_HTA * longueur for d, longueur in voisines])
        hauteurs[k] = round(float(np.clip(h, *HAUTEUR_ATTACHE_BORNES_M)), 1)
    return nx, ny, hauteurs, sum(1 for d in droites if d)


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
    lignes["hta_aerien"], recalage = _recaler(lignes["hta_aerien"], (brut or {}).get("fils"))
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
            "poteaux": points["poteaux"], "postes": points["postes"], "nombres": nombres,
            "recalage": recalage}


def recaler_couche(couche, fils):
    """La couche `couche` d'enedis_pour_emprise, lue sans câbles, recalée sur
    `fils` : la même que si elle avait été lue avec eux.

    Les lignes moyenne tension aériennes n'attendent pas le nuage : la page
    montre la couche brute (Cache.obtenir_enedis_brut), puis celle-ci."""
    lignes = dict(couche["lignes"])
    lignes["hta_aerien"], recalage = _recaler(lignes["hta_aerien"], fils)
    return couche | {"lignes": lignes, "recalage": recalage}


def _recaler(traces, fils):
    """Les tracés HTA aériens recalés sur les câbles du LiDAR, et le bilan.

    Returns:
        (tracés, recalage) ; recalage : None sans LiDAR HD, sinon
        {"portees", "recalees", "deplacement_max_m", "hauteurs"} — une liste
        de hauteurs d'attache par tracé, None où rien n'est mesuré.
    """
    if fils is None:
        return traces, None
    fx, fy, fh = (np.asarray(fils[k], dtype=float) for k in ("x", "y", "h"))
    nouveaux, hauteurs, portees, recalees, deplacement = [], [], 0, 0, 0.0
    for trace in traces:
        xs, ys = vers_lambert93([p[0] for p in trace], [p[1] for p in trace])
        nx, ny, h, k = recaler_trace([float(v) for v in xs], [float(v) for v in ys], fx, fy, fh)
        portees += len(trace) - 1
        recalees += k
        deplacement = max(deplacement, max(math.hypot(a - b, c - d) for a, b, c, d in zip(nx, xs, ny, ys)))
        lon, lat = depuis_lambert93(nx, ny)
        nouveaux.append([[round(float(a), DECIMALES), round(float(b), DECIMALES)] for a, b in zip(lon, lat)])
        hauteurs.append(h)
    journal.info("Réseau Enedis : %d portée(s) HTA aériennes sur %d recalées sur le LiDAR HD, "
                 "jusqu'à %.1f m", recalees, portees, deplacement)
    return nouveaux, {"portees": portees, "recalees": recalees,
                      "deplacement_max_m": round(deplacement, 1), "hauteurs": hauteurs}


# --- Pour la vue en voiture : par bloc de la grille Lambert-93 -----------------------------------
# La voiture n'a pas de scène : elle lit le réseau par bloc de BLOC_M, deux
# carrés de côté, autour d'elle et le long de la route prévue, sans le
# recalage, faute de nuage. Les câbles enterrés n'y sont pas (choix de
# Yannick, le 2 décembre 2026 : sans usage au volant) : ils font l'essentiel
# du réseau en ville (1 506 tronçons basse tension au Quartier latin, sur un
# kilomètre carré). Un kilomètre au Quartier latin compte 1 506 tronçons
# souterrains de basse tension : le bloc reste de quelques centaines de Ko.
BLOC_M = 1000
BLOC_VERSION = 1
# Enedis met ses jeux à jour quelques fois par an (le 3 juillet 2026 pour les
# lignes, le 7 pour les poteaux) : un bloc se relit après un mois.
BLOC_JOURS = 30
# Blocs neufs par heure et par adresse IP : à 130 km/h, la voiture en
# traverse un toutes les 30 s, avec ses voisins de part et d'autre.
BLOCS_PAR_HEURE = 600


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


JEUX_VOITURE = ("hta_aerien", "bt_aerien", "poteaux", "postes")


def fetch_reseau(west, south, east, north):
    """Les jeux d'Enedis de la voiture dans l'emprise : tout sauf les câbles enterrés."""
    return {"jeux": _jeux(JEUX_VOITURE, west, south, east, north),
            "lu_le": datetime.date.today().isoformat(), "fils": None}


def enedis_du_bloc(bi, bj, lire=fetch_reseau):
    """Le réseau du bloc (bi, bj) de BLOC_M, Lambert-93. Un tracé appartient
    au bloc de son premier sommet, un poteau ou un poste à celui de sa
    position : l'emprise lue en degrés déborde le bloc, et rien n'est
    dessiné deux fois.

    Raises:
        requests.RequestException si un jeu n'a pas pu être lu en entier.
    """
    from .carres import lambert93, wgs84
    x0, y0 = bi * BLOC_M, bj * BLOC_M
    coins = [wgs84(x, y) for x in (x0, x0 + BLOC_M) for y in (y0, y0 + BLOC_M)]
    w, s = min(c[0] for c in coins), min(c[1] for c in coins)
    e, n = max(c[0] for c in coins), max(c[1] for c in coins)
    couche = enedis_pour_emprise(w, s, e, n, lire(w, s, e, n))

    def dedans(p):
        x, y = lambert93(p[0], p[1])
        return x0 <= x < x0 + BLOC_M and y0 <= y < y0 + BLOC_M

    return {"version": BLOC_VERSION, "bloc": [bi, bj], "taille": BLOC_M, "lu_le": couche["lu_le"],
            "lignes": {nom: [t for t in couche["lignes"][nom] if dedans(t[0])] for nom in JEUX_VOITURE
                       if nom in LIGNES},
            "poteaux": [p for p in couche["poteaux"] if dedans(p)],
            "postes": [p for p in couche["postes"] if dedans(p)]}
