"""Le kit pour modéliser un monument dans SolidCraft, calé sur le LiDAR HD, et
la comparaison du modèle exporté au même LiDAR.

    python outils/kit_monument.py preparer way/226413508 /Volumes/backup4to/vue3d-modeles/kits/arc
    python outils/kit_monument.py comparer /Volumes/backup4to/vue3d-modeles/kits/arc arc.glb

**Le repère est celui de SolidCraft** : X à l'est, Y au nord, Z en haut, en
millimètres ; l'origine est l'ancre que la vue donnera au modèle (le centre de
l'emprise OSM, vue3d/modeles3d.py), à l'altitude du RGE ALTI en ce point. Un
`.glb` que SolidCraft exporte de ce repère (mètres, Y en haut : son nœud racine
tourne de −90° autour de X) arrive dans la vue à sa place, sans réglage, et
c'est aussi la convention d'un modèle unique de 3dmr.eu (Z au sud). Le nord est
le vrai nord, pas celui du Lambert-93 (0,5° d'écart à Paris) : les points sont
repassés par leurs longitude et latitude.

`preparer` écrit dans le dossier :

- `reference-lidar.glb` : la surface du LiDAR (sol, bâti, sursol pérenne),
  maillée à PAS_M, à insérer dans SolidCraft (`file.insert_mesh`) ;
- `coupes.json` et `coupes.png` : les contours du bâti par tranche de
  TRANCHE_M de hauteur, en millimètres, pour les esquisses — une arche s'y voit
  à ses piles, que la surface ne montre pas ;
- `points-lidar.ply` : tous les points, classe en couleur, pour un visualiseur ;
- `photos/` : les photos Panoramax autour du monument, sous leur licence ;
- `fiche.md` : cotes (OSM, Wikidata, LiDAR), sources des photos, champs à
  remplir sur 3dmr.eu ;
- `kit.json`, `lidar.npz` : de quoi comparer ensuite sans rien relire.

`comparer` met le modèle et le LiDAR sur la même grille (le dessus de l'un, le
plus haut point de l'autre) : écarts, ce qui manque au modèle, ce qu'il a en
trop, et `comparaison.png`. Un `.glb` compressé en Draco est refusé : l'exporter
sans compression pour le comparer.

Réseau : API d'OpenStreetMap, Géoplateforme (dalles LiDAR HD, RGE ALTI),
Wikidata, Panoramax. Les photos Google ne s'y prennent pas : la fiche donne le
lien d'une recherche, pour référence seulement.
"""

import argparse
import json
import math
import os
import struct
import sys
import urllib.parse

import numpy as np
import requests
import shapely
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import Polygon, box

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from vue3d.couches import lire_couche  # noqa: E402
from vue3d.geopf import en_parallele  # noqa: E402
from vue3d.modeles3d import ancre, element_osm, emprises  # noqa: E402
from vue3d.nuage import COUCHE_DALLES, depuis_lambert93, lire_points, vers_lambert93  # noqa: E402
from vue3d.relief import echantillonneur, fetch_relief  # noqa: E402

# Maille de la surface et des coupes : celle du MNH des toits (vue3d/mnh.py),
# 16 points par mètre carré au sol pour le LiDAR HD, quatre par maille.
PAS_M = 0.5
# Hauteur d'une tranche des coupes : un étage, assez de points dans chacune
# pour un contour plein.
TRANCHE_M = 2.0
# Autour de l'emprise : les escaliers, les grilles, les trottoirs qui calent
# un monument sur son sol.
MARGE_M = 15.0
# Classes du LiDAR HD : 1 non classé, 2 sol, 3-5 végétation, 6 bâtiment, 9 eau,
# 17 tablier de pont, 64 sursol pérenne, 66 points virtuels, 67 divers bâti.
CLASSES_SURFACE = (2, 6, 17, 64, 67)
CLASSES_BATI = (6, 17, 64, 67)
COULEURS_CLASSES = {1: (160, 160, 160), 2: (150, 110, 70), 3: (120, 200, 90), 4: (70, 170, 60),
                    5: (30, 120, 40), 6: (230, 80, 60), 9: (60, 120, 220), 17: (200, 200, 60),
                    64: (240, 160, 40), 66: (255, 0, 255), 67: (240, 120, 160)}
# Photos de Panoramax gardées, au plus, et leur distance au monument.
PHOTOS_MAX = 30
PHOTOS_MARGE_M = 40.0
# Seuils de la comparaison : un écart de plus d'un mètre se voit à l'œil dans la
# vue ; un volume de plus de 2 m de haut n'est plus un muret ni un trottoir.
ECART_M = 1.0
VOLUME_M = 2.0
M_PAR_DEGRE = 111320.0
ENTETE = {"User-Agent": "vue-3d-ign"}


# --- Repère ------------------------------------------------------------------------

class Repere:
    """Mètres locaux (est, nord) autour de l'ancre, comme `toLocal` dans la vue."""

    def __init__(self, lon0, lat0):
        self.lon0, self.lat0 = lon0, lat0
        self.kx = M_PAR_DEGRE * math.cos(math.radians(lat0))

    def local(self, lon, lat):
        return (np.asarray(lon) - self.lon0) * self.kx, (np.asarray(lat) - self.lat0) * M_PAR_DEGRE

    def degres(self, est, nord):
        return self.lon0 + np.asarray(est) / self.kx, self.lat0 + np.asarray(nord) / M_PAR_DEGRE


def rectangle_min(poly):
    """(long côté, petit côté, azimut du long côté en degrés depuis le nord)."""
    with np.errstate(divide="ignore", invalid="ignore"):
        r = list(poly.minimum_rotated_rectangle.exterior.coords)
    a = (r[1][0] - r[0][0], r[1][1] - r[0][1])
    b = (r[2][0] - r[1][0], r[2][1] - r[1][1])
    grand, petit = (a, b) if math.hypot(*a) >= math.hypot(*b) else (b, a)
    azimut = math.degrees(math.atan2(grand[0], grand[1])) % 180
    return math.hypot(*grand), math.hypot(*petit), azimut


# --- glb -------------------------------------------------------------------------

# Le nœud racine d'un export de SolidCraft : millimètres en mètres, Z en haut
# tourné en Y en haut (−90° autour de X) ; le même ici, pour qu'un fichier du
# kit relu par SolidCraft revienne dans son repère.
RACINE_SOLIDCRAFT = {"rotation": [-math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)], "scale": [0.001] * 3}


def ecrire_glb(chemin, sommets_mm, triangles, nom="reference-lidar"):
    """Un maillage (sommets X est, Y nord, Z haut, en mm ; triangles d'indices)
    en glb, sous le nœud racine de SolidCraft."""
    sommets = np.ascontiguousarray(sommets_mm, dtype="<f4")
    indices = np.ascontiguousarray(triangles, dtype="<u4").ravel()
    pos, idx = sommets.tobytes(), indices.tobytes()
    binaire = idx + pos
    gltf = {
        "asset": {"version": "2.0", "generator": "vue-3d-ign, outils/kit_monument.py"},
        "scene": 0, "scenes": [{"name": nom, "nodes": [0]}],
        "nodes": [{"name": nom, "children": [1], **RACINE_SOLIDCRAFT}, {"name": nom, "mesh": 0}],
        "meshes": [{"name": nom, "primitives": [{"attributes": {"POSITION": 1}, "indices": 0, "material": 0}]}],
        "materials": [{"name": "LiDAR", "doubleSided": True,
                       "pbrMetallicRoughness": {"baseColorFactor": [0.75, 0.72, 0.68, 1], "metallicFactor": 0,
                                                "roughnessFactor": 0.9}}],
        "buffers": [{"byteLength": len(binaire)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(idx), "target": 34963},
                        {"buffer": 0, "byteOffset": len(idx), "byteLength": len(pos), "target": 34962}],
        "accessors": [{"bufferView": 0, "componentType": 5125, "count": int(indices.size), "type": "SCALAR"},
                      {"bufferView": 1, "componentType": 5126, "count": int(len(sommets)), "type": "VEC3",
                       "min": sommets.min(axis=0).tolist(), "max": sommets.max(axis=0).tolist()}],
    }
    texte = json.dumps(gltf, separators=(",", ":")).encode()
    texte += b" " * (-len(texte) % 4)
    binaire += b"\0" * (-len(binaire) % 4)
    with open(chemin, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(texte) + 8 + len(binaire)))
        f.write(struct.pack("<I4s", len(texte), b"JSON") + texte)
        f.write(struct.pack("<I4s", len(binaire), b"BIN\0") + binaire)


def _matrice(noeud):
    if "matrix" in noeud:
        return np.array(noeud["matrix"], dtype=float).reshape(4, 4).T
    x, y, z, w = noeud.get("rotation", [0, 0, 0, 1])
    r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m = np.eye(4)
    m[:3, :3] = r * np.array(noeud.get("scale", [1, 1, 1]))
    m[:3, 3] = noeud.get("translation", [0, 0, 0])
    return m


_TYPES = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
_TAILLES = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def lire_glb(chemin):
    """Les triangles d'un glb (n, 3, 3), dans le repère de la scène : mètres, x à
    l'est, y en haut, z au sud, transformations des nœuds comprises — sans
    elles, le modèle de la tour Eiffel paraît tourné de 45°.

    Raises:
        ValueError pour un fichier compressé en Draco, ou qui n'est pas un glb.
    """
    with open(chemin, "rb") as f:
        donnees = f.read()
    magie, _, _ = struct.unpack_from("<4sII", donnees, 0)
    if magie != b"glTF":
        raise ValueError(f"{chemin} n'est pas un glb")
    longueur, _ = struct.unpack_from("<I4s", donnees, 12)
    gltf = json.loads(donnees[20:20 + longueur])
    debut = 20 + longueur
    binaire = donnees[debut + 8:debut + 8 + struct.unpack_from("<I", donnees, debut)[0]] if debut < len(donnees) else b""
    if "KHR_draco_mesh_compression" in gltf.get("extensionsUsed", []):
        raise ValueError("glb compressé en Draco : l'exporter sans compression pour le comparer")

    def accesseur(i):
        a = gltf["accessors"][i]
        if "sparse" in a or "bufferView" not in a:
            raise ValueError("accesseur creux ou sans données : non lu")
        v = gltf["bufferViews"][a["bufferView"]]
        n, type_ = _TAILLES[a["type"]], np.dtype(_TYPES[a["componentType"]])
        pas = v.get("byteStride") or n * type_.itemsize
        depart = v.get("byteOffset", 0) + a.get("byteOffset", 0)
        brut = np.frombuffer(binaire, dtype=np.uint8, count=pas * (a["count"] - 1) + n * type_.itemsize,
                             offset=depart)
        lignes = np.lib.stride_tricks.as_strided(brut, shape=(a["count"], n * type_.itemsize),
                                                 strides=(pas, 1))
        return np.ascontiguousarray(lignes).view(type_).reshape(a["count"], n)

    triangles = []

    def parcourir(i, parent):
        noeud = gltf["nodes"][i]
        m = parent @ _matrice(noeud)
        if "mesh" in noeud:
            for prim in gltf["meshes"][noeud["mesh"]]["primitives"]:
                if prim.get("mode", 4) != 4:
                    continue
                pos = accesseur(prim["attributes"]["POSITION"]).astype(float)
                # einsum plutôt que @ : le BLAS d'Accelerate (macOS) sème des
                # avertissements « invalid value » sur un calcul juste.
                pos = np.einsum("ij,kj->ik", pos, m[:3, :3]) + m[:3, 3]
                idx = (accesseur(prim["indices"]).ravel() if "indices" in prim
                       else np.arange(len(pos)))
                triangles.append(pos[idx[:len(idx) // 3 * 3].reshape(-1, 3)])
        for enfant in noeud.get("children", []):
            parcourir(enfant, m)

    scene = gltf["scenes"][gltf.get("scene", 0)]
    for i in scene["nodes"]:
        parcourir(i, np.eye(4))
    return np.concatenate(triangles) if triangles else np.zeros((0, 3, 3))


# --- Grilles -----------------------------------------------------------------------

class Grille:
    """Mailles de `pas` mètres sur [x0, x1] × [y0, y1], en mètres locaux ; ligne 0
    au sud."""

    def __init__(self, x0, y0, x1, y1, pas=PAS_M):
        self.x0, self.y0, self.pas = x0, y0, pas
        self.nx, self.ny = int(math.ceil((x1 - x0) / pas)), int(math.ceil((y1 - y0) / pas))

    def cellules(self, x, y):
        i = np.floor((np.asarray(x) - self.x0) / self.pas).astype(int)
        j = np.floor((np.asarray(y) - self.y0) / self.pas).astype(int)
        dedans = (i >= 0) & (i < self.nx) & (j >= 0) & (j < self.ny)
        return i, j, dedans

    def plus_haut(self, x, y, h):
        """Le plus haut des `h` de chaque maille ; NaN sans point."""
        i, j, dedans = self.cellules(x, y)
        grille = np.full((self.ny, self.nx), -np.inf)
        np.maximum.at(grille, (j[dedans], i[dedans]), np.asarray(h)[dedans])
        grille[np.isinf(grille)] = np.nan
        return grille

    def centres(self):
        return (self.x0 + (np.arange(self.nx) + 0.5) * self.pas,
                self.y0 + (np.arange(self.ny) + 0.5) * self.pas)


def dessus(triangles, grille):
    """Le dessus d'un modèle sur la grille : la plus haute de ses faces au centre
    de chaque maille, NaN hors de lui. `triangles` : (n, 3, 3) en (est, nord,
    haut)."""
    haut = np.full((grille.ny, grille.nx), np.nan)
    cx, cy = grille.centres()
    for t in triangles:
        (ax, ay, az), (bx, by, bz), (qx, qy, qz) = t
        det = (by - qy) * (ax - qx) + (qx - bx) * (ay - qy)
        if abs(det) < 1e-12:
            continue                     # une face verticale : ses bords sont ceux des autres
        i0 = max(int(math.floor((min(ax, bx, qx) - grille.x0) / grille.pas)), 0)
        i1 = min(int(math.floor((max(ax, bx, qx) - grille.x0) / grille.pas)), grille.nx - 1)
        j0 = max(int(math.floor((min(ay, by, qy) - grille.y0) / grille.pas)), 0)
        j1 = min(int(math.floor((max(ay, by, qy) - grille.y0) / grille.pas)), grille.ny - 1)
        if i0 > i1 or j0 > j1:
            continue
        px, py = np.meshgrid(cx[i0:i1 + 1], cy[j0:j1 + 1])
        l1 = ((by - qy) * (px - qx) + (qx - bx) * (py - qy)) / det
        l2 = ((qy - ay) * (px - qx) + (ax - qx) * (py - qy)) / det
        l3 = 1 - l1 - l2
        dedans = (l1 >= -1e-9) & (l2 >= -1e-9) & (l3 >= -1e-9)
        if not dedans.any():
            continue
        z = np.where(dedans, l1 * az + l2 * bz + l3 * qz, np.nan)
        bloc = haut[j0:j1 + 1, i0:i1 + 1]
        haut[j0:j1 + 1, i0:i1 + 1] = np.fmax(bloc, z)
    return haut


def surface_maillee(grille, hauteurs):
    """Sommets (est, nord, haut) au centre des mailles connues, deux triangles par
    carré de quatre mailles connues, tournés vers le haut."""
    cx, cy = grille.centres()
    connu = ~np.isnan(hauteurs)
    numero = np.full(hauteurs.shape, -1, dtype=np.int64)
    numero[connu] = np.arange(connu.sum())
    jj, ii = np.nonzero(connu)
    sommets = np.column_stack([cx[ii], cy[jj], hauteurs[jj, ii]])
    a, b = numero[:-1, :-1], numero[:-1, 1:]
    c, d = numero[1:, :-1], numero[1:, 1:]
    plein = (a >= 0) & (b >= 0) & (c >= 0) & (d >= 0)
    # Sud-ouest, sud-est, nord-est puis sud-ouest, nord-est, nord-ouest : le sens
    # trigonométrique vu de dessus.
    triangles = np.concatenate([np.column_stack([a[plein], b[plein], d[plein]]),
                                np.column_stack([a[plein], d[plein], c[plein]])])
    return sommets, triangles


def contours(grille, occupees, tolerance=PAS_M / 2):
    """Les polygones que forment les mailles occupées, simplifiés."""
    jj, ii = np.nonzero(occupees)
    if not len(ii):
        return []
    carres = [box(grille.x0 + i * grille.pas, grille.y0 + j * grille.pas,
                  grille.x0 + (i + 1) * grille.pas, grille.y0 + (j + 1) * grille.pas) for i, j in zip(ii, jj)]
    union = shapely.union_all(carres).simplify(tolerance)
    return [p for p in getattr(union, "geoms", [union]) if p.geom_type == "Polygon" and p.area >= grille.pas ** 2]


# --- Sources -----------------------------------------------------------------------

def points_lidar(west, south, east, north):
    """Tous les points des dalles LiDAR HD de l'emprise : (x, y, z, classe), en
    Lambert-93 et NGF-IGN69."""
    xs, ys = vers_lambert93([west, east, east, west], [south, south, north, north])
    x0, x1, y0, y1 = float(min(xs)), float(max(xs)), float(min(ys)), float(max(ys))
    dalles = sorted({f["properties"]["url_npl"] for f in lire_couche(COUCHE_DALLES, west, south, east, north)["features"]
                     if (f.get("properties") or {}).get("url_npl")})
    if not dalles:
        raise SystemExit("Aucune dalle LiDAR HD ici : le kit ne se fait pas sans elles.")
    lus = en_parallele(*(lambda u=u: lire_points(u, x0, y0, x1, y1) for u in dalles))
    return tuple(np.concatenate(c) for c in zip(*(pts for pts, _ in lus)))


def wikidata(qid):
    """Ce que Wikidata dit du monument : catégorie Commons, Mérimée, cotes."""
    try:
        r = requests.get(f"https://www.wikidata.org/wiki/Special:EntityData/{qid}.json", headers=ENTETE, timeout=20)
        r.raise_for_status()
        revendications = r.json()["entities"][qid]["claims"]
    except (requests.RequestException, KeyError, ValueError):
        return {}

    def valeur(p):
        for c in revendications.get(p, []):
            v = c["mainsnak"].get("datavalue", {}).get("value")
            if v is not None:
                return float(v["amount"]) if isinstance(v, dict) and "amount" in v else v
        return None
    return {"commons": valeur("P373"), "merimee": valeur("P380"), "hauteur": valeur("P2048"),
            "largeur": valeur("P2049"), "longueur": valeur("P2043")}


def photos_panoramax(west, south, east, north, dossier):
    """Les photos Panoramax de l'emprise, téléchargées en taille moyenne avec ce
    qu'il faut pour les citer ; [] si le service ne répond pas."""
    try:
        r = requests.get("https://api.panoramax.xyz/api/search", headers=ENTETE, timeout=30,
                         params={"bbox": f"{west},{south},{east},{north}", "limit": PHOTOS_MAX})
        r.raise_for_status()
        trouvees = r.json().get("features", [])
    except (requests.RequestException, ValueError):
        return []
    os.makedirs(dossier, exist_ok=True)
    gardees = []
    for f in trouvees:
        p, lien = f.get("properties") or {}, (f.get("assets") or {}).get("sd", {}).get("href")
        if not lien:
            continue
        nom = f"{f['id']}.jpg"
        try:
            image = requests.get(lien, headers=ENTETE, timeout=60)
            image.raise_for_status()
        except requests.RequestException:
            continue
        with open(os.path.join(dossier, nom), "wb") as sortie:
            sortie.write(image.content)
        lon, lat = f["geometry"]["coordinates"][:2]
        gardees.append({"fichier": nom, "lon": lon, "lat": lat, "azimut": p.get("view:azimuth"),
                        "date": (p.get("datetime") or "")[:10], "licence": p.get("license"),
                        "auteur": ", ".join(a.get("name", "") for a in p.get("providers", []) if a.get("name")),
                        "page": f"https://api.panoramax.xyz/#focus=pic&pic={f['id']}"})
    return gardees


# --- Préparer ----------------------------------------------------------------------

def ecrire_ply(chemin, est, nord, haut, classe):
    """Les points en ply binaire, en millimètres, colorés par classe."""
    couleurs = np.array([COULEURS_CLASSES.get(int(c), (255, 255, 255)) for c in range(256)], dtype=np.uint8)
    sommets = np.zeros(len(est), dtype=[("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("red", "u1"),
                                        ("green", "u1"), ("blue", "u1"), ("classe", "u1")])
    sommets["x"], sommets["y"], sommets["z"] = est * 1000, nord * 1000, haut * 1000
    rgb = couleurs[classe]
    sommets["red"], sommets["green"], sommets["blue"], sommets["classe"] = rgb[:, 0], rgb[:, 1], rgb[:, 2], classe
    entete = ("ply\nformat binary_little_endian 1.0\ncomment vue-3d-ign : LiDAR HD, repere SolidCraft (X est, Y nord, Z haut), mm\n"
              f"element vertex {len(est)}\nproperty float x\nproperty float y\nproperty float z\n"
              "property uchar red\nproperty uchar green\nproperty uchar blue\nproperty uchar classe\nend_header\n")
    with open(chemin, "wb") as f:
        f.write(entete.encode("ascii"))
        f.write(sommets.tobytes())


# Une police du système qui a les accents : celles que livre Pillow n'en ont
# pas (« à » sortait en carré).
POLICES = ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
           "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


def police(taille=13):
    for chemin in POLICES:
        try:
            return ImageFont.truetype(chemin, taille)
        except OSError:
            continue
    return ImageFont.load_default()


def dessiner_coupes(chemin, grille, coupes, empreintes):
    """Les tranches côte à côte, nord en haut, emprise OSM en rouge."""
    echelle = max(1, int(round(240 / max(grille.nx, grille.ny))))
    largeur, hauteur = grille.nx * echelle, grille.ny * echelle
    colonnes = min(4, max(1, len(coupes)))
    lignes = math.ceil(len(coupes) / colonnes)
    image = Image.new("RGB", (colonnes * (largeur + 10) + 10, lignes * (hauteur + 30) + 10), "white")
    dessin = ImageDraw.Draw(image)

    def pixel(x, y, ox, oy):
        return ox + (x - grille.x0) / grille.pas * echelle, oy + hauteur - (y - grille.y0) / grille.pas * echelle

    for k, (h0, polys) in enumerate(coupes):
        ox, oy = 10 + (k % colonnes) * (largeur + 10), 10 + (k // colonnes) * (hauteur + 30)
        dessin.rectangle([ox, oy, ox + largeur, oy + hauteur], outline=(200, 200, 200))
        for p in polys:
            dessin.polygon([pixel(x, y, ox, oy) for x, y in p.exterior.coords], fill=(60, 60, 60))
            for trou in p.interiors:
                dessin.polygon([pixel(x, y, ox, oy) for x, y in trou.coords], fill="white")
        for e in empreintes:
            dessin.line([pixel(x, y, ox, oy) for x, y in e.exterior.coords], fill=(220, 40, 40), width=1)
        dessin.text((ox, oy + hauteur + 4), f"{h0:.0f} à {h0 + TRANCHE_M:.0f} m", fill="black", font=police())
    image.save(chemin)


def preparer(cle, dossier, marge=MARGE_M):
    os.makedirs(dossier, exist_ok=True)
    element = element_osm(cle)
    tags = element.get("tags") or {}
    polys = emprises(element)
    lon0, lat0 = ancre(element, polys)
    repere = Repere(lon0, lat0)
    if polys:
        west, south, east, north = shapely.union_all(polys).bounds
    else:
        west, south, east, north = lon0, lat0, lon0, lat0
    dlon, dlat = marge / repere.kx, marge / M_PAR_DEGRE
    west, south, east, north = west - dlon, south - dlat, east + dlon, north + dlat
    print(f"{cle} « {tags.get('name', '')} » : ancre {lat0:.7f}, {lon0:.7f}", flush=True)

    # Le sol de l'ancre, comme la vue le lit : le RGE ALTI, à un mètre.
    cote = max((east - west) * repere.kx, (north - south) * M_PAR_DEGRE)
    relief = fetch_relief(west, south, east, north, taille=min(1024, int(cote) + 2))
    sol0 = echantillonneur(relief)(lon0, lat0)
    if sol0 is None:
        raise SystemExit("Pas de RGE ALTI à l'ancre : le kit ne se cale pas sans lui.")

    x, y, z, classe = points_lidar(west, south, east, north)
    lon, lat = depuis_lambert93(x, y)
    est, nord = repere.local(lon, lat)
    haut = z - sol0
    print(f"  {len(x)} points LiDAR HD, sol de l'ancre à {sol0:.2f} m (RGE ALTI)", flush=True)

    x0, y0 = repere.local(west, south)
    x1, y1 = repere.local(east, north)
    grille = Grille(float(x0), float(y0), float(x1), float(y1))
    surface = np.isin(classe, CLASSES_SURFACE)
    mns = grille.plus_haut(est[surface], nord[surface], haut[surface])
    sommets, triangles = surface_maillee(grille, mns)
    ecrire_glb(os.path.join(dossier, "reference-lidar.glb"), sommets * 1000, triangles)
    ecrire_ply(os.path.join(dossier, "points-lidar.ply"), est, nord, haut, classe)

    bati = np.isin(classe, CLASSES_BATI)
    h_max = float(np.percentile(haut[bati], 99.9)) if bati.any() else 0.0
    coupes = []
    for k in range(int(math.ceil(max(h_max, TRANCHE_M) / TRANCHE_M))):
        h0 = k * TRANCHE_M
        dans = bati & (haut >= h0) & (haut < h0 + TRANCHE_M)
        occupees = ~np.isnan(grille.plus_haut(est[dans], nord[dans], haut[dans]))
        coupes.append((h0, contours(grille, occupees)))
    empreintes = [Polygon(np.column_stack(repere.local(*np.array(p.exterior.coords).T))) for p in polys]
    with open(os.path.join(dossier, "coupes.json"), "w", encoding="utf-8") as f:
        json.dump({"repere": "SolidCraft : X est, Y nord, Z haut, mm ; origine à l'ancre, au sol",
                   "tranche_mm": TRANCHE_M * 1000,
                   "coupes": [{"de_mm": h0 * 1000, "a_mm": (h0 + TRANCHE_M) * 1000,
                               "contours": [[[round(px * 1000), round(py * 1000)] for px, py in p.exterior.coords]
                                            for p in polys_]}
                              for h0, polys_ in coupes],
                   "emprise_osm": [[[round(px * 1000), round(py * 1000)] for px, py in e.exterior.coords]
                                   for e in empreintes]}, f)
    dessiner_coupes(os.path.join(dossier, "coupes.png"), grille, coupes, empreintes)

    np.savez_compressed(os.path.join(dossier, "lidar.npz"), est=est.astype("f4"), nord=nord.astype("f4"),
                        haut=haut.astype("f4"), classe=classe)
    kit = {"cle": cle, "nom": tags.get("name"), "ancre": [lon0, lat0], "sol_m": sol0,
           "grille": [grille.x0, grille.y0, float(x1), float(y1), grille.pas],
           "emprise_osm": [list(map(list, e.exterior.coords)) for e in empreintes]}
    with open(os.path.join(dossier, "kit.json"), "w", encoding="utf-8") as f:
        json.dump(kit, f, ensure_ascii=False, indent=1)

    wd = wikidata(tags["wikidata"]) if tags.get("wikidata") else {}
    # Les photos un peu plus loin que la marge : celles prises du trottoir d'en face.
    plus_lon, plus_lat = (PHOTOS_MARGE_M - marge) / repere.kx, (PHOTOS_MARGE_M - marge) / M_PAR_DEGRE
    photos = photos_panoramax(west - plus_lon, south - plus_lat, east + plus_lon, north + plus_lat,
                              os.path.join(dossier, "photos"))
    if photos:
        with open(os.path.join(dossier, "photos", "photos.json"), "w", encoding="utf-8") as f:
            json.dump(photos, f, ensure_ascii=False, indent=1)
    ecrire_fiche(os.path.join(dossier, "fiche.md"), cle, tags, (lon0, lat0), sol0, empreintes, haut, classe,
                 est, nord, wd, photos, coupes)
    print(f"  kit écrit dans {dossier} : surface de {len(triangles)} triangles, {len(coupes)} coupes, "
          f"{len(photos)} photos", flush=True)


def ecrire_fiche(chemin, cle, tags, ancre_, sol0, empreintes, haut, classe, est, nord, wd, photos, coupes):
    lon0, lat0 = ancre_
    nom = tags.get("name") or cle
    dans = np.zeros(len(est), dtype=bool)
    if empreintes:
        union = shapely.union_all(empreintes)
        dans = shapely.contains_xy(union, est, nord)
    bati = np.isin(classe, CLASSES_BATI) & dans
    sol_pres = (classe == 2) & (np.hypot(est, nord) < 15)
    lignes = [f"# {nom}", "", f"Objet OSM : [{cle}](https://www.openstreetmap.org/{cle})"]
    if tags.get("wikidata"):
        lignes.append(f" · Wikidata : [{tags['wikidata']}](https://www.wikidata.org/wiki/{tags['wikidata']})")
    if wd.get("merimee") or tags.get("ref:mhs"):
        ref = wd.get("merimee") or tags.get("ref:mhs")
        lignes.append(f" · Mérimée : [{ref}](https://www.pop.culture.gouv.fr/notice/merimee/{ref})")
    lignes += ["", "## Repère", "",
               "SolidCraft : X à l'est, Y au nord (vrai nord), Z en haut, en millimètres. "
               f"Origine : l'ancre que la vue donnera au modèle, {lat0:.7f}, {lon0:.7f}, "
               f"au sol du RGE ALTI ({sol0:.2f} m NGF-IGN69).",
               "Un export glb de SolidCraft dans ce repère arrive dans la vue à sa place, sans réglage.", "",
               "## Cotes", "", "| Mesure | Valeur | Source |", "|---|---|---|"]
    for e in empreintes:
        grand, petit, azimut = rectangle_min(e)
        lignes.append(f"| Emprise (rectangle minimal) | {grand:.2f} × {petit:.2f} m, grand côté à "
                      f"{azimut:.1f}° du nord | OSM |")
    if tags.get("height"):
        lignes.append(f"| Hauteur | {tags['height']} m | OSM |")
    for cle_wd, libelle in (("hauteur", "Hauteur"), ("longueur", "Longueur"), ("largeur", "Largeur")):
        if wd.get(cle_wd):
            lignes.append(f"| {libelle} | {wd[cle_wd]:.2f} m | Wikidata |")
    if bati.any():
        lignes.append(f"| Hauteur du bâti sous l'emprise | {np.percentile(haut[bati], 99.5):.2f} m "
                      f"(99,5 % des points), {haut[bati].max():.2f} m au plus haut | LiDAR HD, {bati.sum()} points |")
    if sol_pres.any():
        lignes.append(f"| Sol LiDAR à moins de 15 m de l'ancre | {np.median(haut[sol_pres]):+.2f} m du RGE ALTI | "
                      "LiDAR HD |")
    lignes += ["", "## Fichiers", "",
               "- `reference-lidar.glb` : la surface du LiDAR (sol et bâti) maillée à 0,5 m ; "
               "`file.insert_mesh` dans SolidCraft.",
               "- `coupes.json`, `coupes.png` : le bâti par tranche de 2 m, contours en mm. "
               "Tranches : " + ", ".join(f"{h0:.0f} m ({len(p)})" for h0, p in coupes) + ".",
               "- `points-lidar.ply` : tous les points, classe en couleur.",
               "- Comparer un export : `python outils/kit_monument.py comparer <ce dossier> <modèle.glb>`.", "",
               "## Photos", ""]
    commons = wd.get("commons") or (tags.get("wikimedia_commons") or "").removeprefix("Category:")
    if commons:
        lignes.append(f"- Wikimedia Commons : [{commons}](https://commons.wikimedia.org/wiki/Category:"
                      f"{urllib.parse.quote(commons.replace(' ', '_'))}), licences libres, à citer.")
    lignes.append(f"- Panoramax : {len(photos)} photo(s) dans `photos/`, licence et auteur dans `photos/photos.json`.")
    recherche = urllib.parse.quote(f"{nom} {tags.get('addr:city', '')}".strip())
    lignes += [f"- Google Images : [recherche](https://www.google.com/search?tbm=isch&q={recherche}), "
               "**pour référence seulement** : 3dmr.eu publie sous CC0 ou CC BY 4.0, pas de texture tirée "
               "d'une photo protégée.", "",
               "## Sur 3dmr.eu", "",
               f"- Titre : {nom}",
               f"- Position (modèle unique) : {lat0:.7f}, {lon0:.7f} — l'ancre de ce kit.",
               "- Licence : CC0 ou CC BY 4.0.",
               f"- Puis, dans OSM : `3dmr=<numéro>` sur [{cle}](https://www.openstreetmap.org/{cle}).", ""]
    with open(chemin, "w", encoding="utf-8") as f:
        f.write("\n".join(lignes))


# --- Comparer ----------------------------------------------------------------------

def comparer(dossier, modele):
    with open(os.path.join(dossier, "kit.json"), encoding="utf-8") as f:
        kit = json.load(f)
    lidar = np.load(os.path.join(dossier, "lidar.npz"))
    grille = Grille(*kit["grille"])
    triangles = lire_glb(modele)
    # Scène (est, haut, sud) vers (est, nord, haut).
    triangles = np.stack([triangles[..., 0], -triangles[..., 2], triangles[..., 1]], axis=-1)
    du_modele = dessus(triangles, grille)
    surface = np.isin(lidar["classe"], CLASSES_SURFACE)
    du_lidar = grille.plus_haut(lidar["est"][surface], lidar["nord"][surface], lidar["haut"][surface])
    les_deux = ~np.isnan(du_modele) & ~np.isnan(du_lidar)
    ecart = du_modele - du_lidar
    manque = np.isnan(du_modele) & (du_lidar > VOLUME_M)
    trop = (du_modele > VOLUME_M) & (du_lidar < VOLUME_M / 2)
    maille = grille.pas ** 2
    bilan = {
        "modele": os.path.basename(modele), "triangles": int(len(triangles)),
        "boite_m": {"est": [float(triangles[..., 0].min()), float(triangles[..., 0].max())],
                    "nord": [float(triangles[..., 1].min()), float(triangles[..., 1].max())],
                    "haut": [float(triangles[..., 2].min()), float(triangles[..., 2].max())]},
        "mailles_comparees": int(les_deux.sum()),
        "ecart_median_m": float(np.median(ecart[les_deux])) if les_deux.any() else None,
        "ecart_p10_p90_m": [float(v) for v in np.percentile(ecart[les_deux], [10, 90])] if les_deux.any() else None,
        "part_a_plus_d_1_m": float(np.mean(np.abs(ecart[les_deux]) > ECART_M)) if les_deux.any() else None,
        "manque_au_modele_m2": float(manque.sum() * maille),
        "en_trop_m2": float(trop.sum() * maille),
    }
    with open(os.path.join(dossier, "comparaison.json"), "w", encoding="utf-8") as f:
        json.dump(bilan, f, ensure_ascii=False, indent=1)
    dessiner_comparaison(os.path.join(dossier, "comparaison.png"), grille, ecart, les_deux, manque, trop,
                         [Polygon(e) for e in kit["emprise_osm"]])
    print(json.dumps(bilan, ensure_ascii=False, indent=1))
    return bilan


def dessiner_comparaison(chemin, grille, ecart, les_deux, manque, trop, empreintes):
    """Rouge : le modèle au-dessus du LiDAR ; bleu : en dessous ; noir : ce qui
    manque au modèle ; jaune : ce qu'il a en trop. Nord en haut."""
    echelle = max(1, int(round(600 / max(grille.nx, grille.ny))))
    rgb = np.full((grille.ny, grille.nx, 3), 245, dtype=np.uint8)
    t = np.clip(np.nan_to_num(ecart) / 3.0, -1, 1)
    rouge = les_deux & (t > 0)
    bleu = les_deux & (t <= 0)
    rgb[rouge] = np.column_stack([np.full(rouge.sum(), 255), 255 - 200 * t[rouge], 255 - 200 * t[rouge]])
    rgb[bleu] = np.column_stack([255 + 200 * t[bleu], 255 + 200 * t[bleu], np.full(bleu.sum(), 255)])
    rgb[manque] = (20, 20, 20)
    rgb[trop] = (240, 200, 0)
    image = Image.fromarray(rgb[::-1]).resize((grille.nx * echelle, grille.ny * echelle), Image.NEAREST)
    dessin = ImageDraw.Draw(image)
    for e in empreintes:
        dessin.line([((x - grille.x0) / grille.pas * echelle, (grille.ny - (y - grille.y0) / grille.pas) * echelle)
                     for x, y in e.exterior.coords], fill=(0, 150, 0), width=2)
    dessin.text((6, 6), "rouge : modèle trop haut, bleu : trop bas (3 m = plein)\n"
                "noir : manque au modèle ; jaune : en trop", fill="black", font=police())
    image.save(chemin)


def main():
    analyse = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sous = analyse.add_subparsers(dest="commande", required=True)
    p = sous.add_parser("preparer", help="le kit d'un objet OSM")
    p.add_argument("cle", help="way/226413508, relation/…, node/…")
    p.add_argument("dossier")
    p.add_argument("--marge", type=float, default=MARGE_M, help="mètres autour de l'emprise")
    c = sous.add_parser("comparer", help="un .glb exporté contre le LiDAR du kit")
    c.add_argument("dossier")
    c.add_argument("modele")
    args = analyse.parse_args()
    if args.commande == "preparer":
        preparer(args.cle, args.dossier, args.marge)
    else:
        comparer(args.dossier, args.modele)


if __name__ == "__main__":
    main()
