"""Le kit de modélisation d'un monument (outils/kit_monument.py), sans réseau : le
repère de SolidCraft aller et retour, le dessus d'un modèle, la surface maillée."""
import importlib.util
import json
import math
import os
import struct

import numpy as np
import pytest


def _kit():
    chemin = os.path.join(os.path.dirname(__file__), "..", "outils", "kit_monument.py")
    spec = importlib.util.spec_from_file_location("kit_monument", chemin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


kit = _kit()


def test_un_point_de_solidcraft_arrive_dans_la_scene_a_sa_place(tmp_path):
    """X est, Y nord, Z haut en mm, sous le nœud racine de SolidCraft : relu, x à
    l'est, y en haut, z au sud, en mètres."""
    chemin = str(tmp_path / "essai.glb")
    kit.ecrire_glb(chemin, np.array([[1000, 2000, 3000], [0, 0, 0], [1000, 0, 0]]), np.array([[0, 1, 2]]))
    [triangle] = kit.lire_glb(chemin)
    assert triangle[0] == pytest.approx([1, 3, -2])


def test_les_transformations_des_noeuds_comptent(tmp_path):
    """Le nœud « 3DMR transform » de la tour Eiffel la tourne de −45° : lu sans
    lui, un modèle paraît mal orienté."""
    chemin = str(tmp_path / "tourne.glb")
    kit.ecrire_glb(chemin, np.array([[1000, 0, 0], [0, 0, 0], [0, 1000, 0]]), np.array([[0, 1, 2]]))
    with open(chemin, "rb") as f:
        donnees = bytearray(f.read())
    longueur = struct.unpack_from("<I", donnees, 12)[0]
    gltf = json.loads(donnees[20:20 + longueur])
    s = math.sin(math.radians(-45) / 2)
    gltf["nodes"][0] = {"name": "3DMR transform", "children": [1], "rotation": [0, s, 0, math.cos(math.radians(-45) / 2)]}
    gltf["nodes"][1]["matrix"] = [0.001, 0, 0, 0, 0, 0, -0.001, 0, 0, 0.001, 0, 0, 5, 0, 0, 1]
    texte = json.dumps(gltf).encode()
    texte += b" " * (-len(texte) % 4)
    reste = donnees[20 + longueur:]
    sortie = struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(texte) + len(reste)) + struct.pack("<I4s", len(texte), b"JSON")
    with open(chemin, "wb") as f:
        f.write(sortie + texte + reste)
    [triangle] = kit.lire_glb(chemin)
    # (1, 0, 0) m à l'est, décalé de 5 m à l'est, puis tourné de −45° autour de Y.
    c = math.cos(math.radians(45))
    assert triangle[0] == pytest.approx([6 * c, 0, 6 * c])


def test_un_glb_en_draco_est_refuse(tmp_path):
    chemin = str(tmp_path / "draco.glb")
    texte = json.dumps({"asset": {"version": "2.0"}, "extensionsUsed": ["KHR_draco_mesh_compression"],
                        "scenes": [{"nodes": []}]}).encode()
    texte += b" " * (-len(texte) % 4)
    with open(chemin, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, 20 + len(texte)) + struct.pack("<I4s", len(texte), b"JSON") + texte)
    with pytest.raises(ValueError, match="Draco"):
        kit.lire_glb(chemin)


def test_le_dessus_d_un_modele_est_sa_plus_haute_face():
    grille = kit.Grille(0, 0, 4, 2, pas=0.5)
    # Un toit plat à 5 m sur [0, 2] × [0, 2], un autre à 8 m au-dessus de sa
    # moitié est, et une face verticale qui ne compte pas.
    plat = [[(0, 0, 5), (2, 0, 5), (2, 2, 5)], [(0, 0, 5), (2, 2, 5), (0, 2, 5)]]
    haut = [[(1, 0, 8), (2, 0, 8), (2, 2, 8)], [(1, 0, 8), (2, 2, 8), (1, 2, 8)]]
    mur = [[(3, 0, 0), (3, 2, 0), (3, 2, 9)]]
    h = kit.dessus(np.array(plat + haut + mur, dtype=float), grille)
    assert np.all(h[:, :2] == 5) and np.all(h[:, 2:4] == 8) and np.all(np.isnan(h[:, 4:]))


def test_la_surface_maillee_repasse_par_les_hauteurs_du_lidar():
    grille = kit.Grille(0, 0, 5, 4, pas=0.5)
    aleas = np.random.default_rng(1)
    hauteurs = aleas.uniform(0, 30, (grille.ny, grille.nx))
    hauteurs[3, 4] = np.nan
    sommets, triangles = kit.surface_maillee(grille, hauteurs)
    # Tournés vers le haut, vus de dessus dans le sens trigonométrique.
    a, b, c = (sommets[triangles[:, k], :2] for k in range(3))
    u, v = b - a, c - a
    assert np.all(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0] > 0)
    relu = kit.dessus(sommets[triangles], grille)
    connu = ~np.isnan(relu)
    assert connu.sum() > 0.8 * hauteurs.size and np.allclose(relu[connu], hauteurs[connu])


def test_le_plus_haut_point_de_chaque_maille():
    grille = kit.Grille(0, 0, 2, 2, pas=1)
    h = grille.plus_haut([0.2, 0.7, 1.5, 9], [0.2, 0.4, 1.5, 9], [3, 7, 2, 100])
    assert h[0, 0] == 7 and h[1, 1] == 2 and np.isnan(h[0, 1]) and np.isnan(h[1, 0])


def test_l_azimut_du_grand_cote():
    from shapely.affinity import rotate
    from shapely.geometry import box
    # Un rectangle de 45 × 22 m, son grand côté tourné de 25° à l'est du nord.
    rectangle = rotate(box(-11, -22.5, 11, 22.5), -25, origin=(0, 0))
    grand, petit, azimut = kit.rectangle_min(rectangle)
    assert grand == pytest.approx(45) and petit == pytest.approx(22) and azimut == pytest.approx(25)


def test_les_photos_retenues_regardent_le_monument():
    """Prises de sa terrasse et tournées vers l'avenue, elles ne le montrent pas."""
    repere = kit.Repere(2.2950373, 48.8737774)

    def photo(ident, est, nord, azimut=None, champ=95):
        lon, lat = repere.degres(est, nord)
        return {"id": ident, "geometry": {"coordinates": [float(lon), float(lat)]},
                "properties": {"view:azimuth": azimut, "pers:interior_orientation": {"field_of_view": champ}}}

    trouvees = [photo("vise", 0, 60, azimut=185), photo("tourne-le-dos", 0, 60, azimut=0),
                photo("sur-la-terrasse", 3, 5, azimut=180), photo("trop-loin", 0, 400, azimut=180),
                photo("de-l-est", 80, 0, azimut=265), photo("panorama", -70, -30, champ=360),
                photo("panorama-loin", -150, 0, champ=360)]
    retenues = {f["id"]: infos for f, infos in kit.choisir_photos(trouvees, repere)}
    assert set(retenues) == {"vise", "de-l-est", "panorama"}
    assert retenues["vise"]["visee"] == pytest.approx(180) and retenues["vise"]["ecart"] == pytest.approx(5)
    assert retenues["panorama"]["panorama"] and not retenues["vise"]["panorama"]
