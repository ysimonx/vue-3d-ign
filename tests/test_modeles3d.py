"""Les modèles 3D du tag OSM `3dmr` (vue3d/modeles3d.py) et leur route : sans
réseau, les réponses d'Overpass sont écrites ici."""
import gzip
import json

import pytest
import requests

from vue3d import app as module_app
from vue3d import monuments
from vue3d.modeles3d import (LecteurOverpass, ModelesIndisponibles, direction_deg, id_3dmr,
                             modeles_pour_emprise)


def _carre(lon, lat, d=0.0005):
    return [(lon - d, lat - d), (lon + d, lat - d), (lon + d, lat + d), (lon - d, lat + d), (lon - d, lat - d)]


def _geometrie(points):
    return [{"lat": lat, "lon": lon} for lon, lat in points]


def _way(ident, points, tags):
    return {"type": "way", "id": ident, "tags": tags, "geometry": _geometrie(points)}


def test_seul_un_numero_designe_un_modele():
    assert id_3dmr("4") == 4 and id_3dmr(" 17 ") == 17
    # `3dmr=yes` est en France ; un point-virgule mettrait deux modèles au même endroit.
    for valeur in ("yes", "4;5", "", None, "-3", "4.0"):
        assert id_3dmr(valeur) is None


def test_la_direction_se_lit_en_degres_ou_au_compas():
    assert direction_deg("SE") == 135 and direction_deg("nnw") == 337.5 and direction_deg("N") == 0
    assert direction_deg("90") == 90 and direction_deg("-90") == 270 and direction_deg("450") == 90
    for valeur in ("90-180", "nan", "inf", "vers la mer", None):
        assert direction_deg(valeur) is None


def test_un_chemin_ferme_s_ancre_au_centre_de_son_emprise():
    tour = _way(5013364, _carre(2.2945, 48.8583), {"3dmr": "4", "name": "Tour Eiffel"})
    [m] = modeles_pour_emprise({"elements": [tour]})
    assert m["cle"] == "way/5013364" and m["id"] == 4 and m["nom"] == "Tour Eiffel"
    assert m["ancre"] == pytest.approx([2.2945, 48.8583], abs=1e-7)
    assert m["emprises"] and len(m["emprises"][0]) == 5 and m["direction"] is None


def test_un_noeud_est_sa_propre_ancre_et_n_a_pas_d_emprise():
    banc = {"type": "node", "id": 7, "lat": 48.1, "lon": 2.1, "tags": {"3dmr": "1", "direction": "W"}}
    [m] = modeles_pour_emprise({"elements": [banc]})
    assert m["ancre"] == [2.1, 48.1] and m["emprises"] == [] and m["direction"] == 270


def test_une_relation_rassemble_ses_membres_exterieurs_decoupes():
    """Deux chemins qui forment un anneau ; le membre intérieur ne compte pas."""
    a, b = (2.0, 47.0), (2.001, 47.001)
    moitie_1 = [a, (2.001, 47.0), b]
    moitie_2 = [b, (2.0, 47.001), a]
    relation = {"type": "relation", "id": 3, "tags": {"3dmr": "9", "type": "multipolygon"},
                "members": [{"role": "outer", "geometry": _geometrie(moitie_1)},
                            {"role": "outer", "geometry": _geometrie(moitie_2)},
                            {"role": "inner", "geometry": _geometrie(_carre(2.0005, 47.0005, 0.0001))}]}
    [m] = modeles_pour_emprise({"elements": [relation]})
    assert len(m["emprises"]) == 1 and m["ancre"] == pytest.approx([2.0005, 47.0005], abs=1e-7)


def test_une_ligne_ouverte_s_ancre_sans_emprise_et_sans_numero_rien():
    mur = _way(1, [(2.0, 47.0), (2.002, 47.0)], {"3dmr": "16"})
    sans_numero = _way(2, _carre(2.0, 47.0), {"3dmr": "yes"})
    [m] = modeles_pour_emprise({"elements": [mur, sans_numero]})
    assert m["cle"] == "way/1" and m["emprises"] == [] and m["ancre"] == pytest.approx([2.001, 47.0])


def test_overpass_est_lu_une_fois_par_heure_et_par_emprise():
    lues, instant = [], [0.0]

    def lire(*rectangle):
        lues.append(rectangle)
        return {"elements": []}

    lecteur = LecteurOverpass(lire=lire, horloge=lambda: instant[0])
    for _ in range(3):
        lecteur(2.0, 47.0, 2.01, 47.01)
    lecteur(3.0, 47.0, 3.01, 47.01)
    instant[0] = 3601
    lecteur(2.0, 47.0, 2.01, 47.01)
    assert len(lues) == 3


def test_un_overpass_absent_ou_trop_attendu_ne_garde_rien():
    def panne(*rectangle):
        raise requests.RequestException("504")

    lecteur = LecteurOverpass(lire=panne)
    with pytest.raises(ModelesIndisponibles):
        lecteur(2.0, 47.0, 2.01, 47.01)
    places = [monuments.attente_overpass(RuntimeError) for _ in range(monuments.OVERPASS_ATTENTES)]
    for place in places:
        place.__enter__()
    try:
        with pytest.raises(ModelesIndisponibles):
            LecteurOverpass(lire=lambda *r: {"elements": []})(2.0, 47.0, 2.01, 47.01)
    finally:
        for place in places:
            place.__exit__(None, None, None)


def _scene(lat, lon, avancer=None, zone=None):
    return gzip.compress(json.dumps({"batiments": {"features": []}}).encode()), b"jpeg"


def _client(tmp_path, lire_modeles):
    return module_app.creer_app(str(tmp_path / "cache"), construire=_scene,
                                lire_modeles=lire_modeles).test_client()


def test_la_route_lit_l_emprise_de_la_scene_sans_la_construire(tmp_path):
    lues = []
    tour = _way(5013364, _carre(2.2945, 48.8583), {"3dmr": "4"})
    client = _client(tmp_path, lambda *r: lues.append(r) or {"elements": [tour]})
    r = client.get("/api/modeles?lat=48.85831&lon=2.29452&zone=500")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    assert [m["cle"] for m in r.get_json()["modeles"]] == ["way/5013364"]
    # Le point arrondi de la scène, et sa zone.
    w, s, e, n = lues[0]
    assert (w + e) / 2 == pytest.approx(2.2945) and (n - s) * 111320 == pytest.approx(500)
    assert not (tmp_path / "cache").exists() or not any((tmp_path / "cache").rglob("scene.json.gz"))


def test_la_route_dit_ses_refus(tmp_path):
    def panne(*rectangle):
        raise ModelesIndisponibles("Overpass injoignable")

    client = _client(tmp_path, panne)
    assert client.get("/api/modeles?lat=48.8&lon=2.3").status_code == 503
    assert client.get("/api/modeles?lat=10&lon=2").status_code == 422
    assert client.get("/api/modeles?lat=quarante").status_code == 400


# --- Surcharges locales -------------------------------------------------------------

from vue3d.modeles3d import Surcharges, surcharge  # noqa: E402


def _surcharges(tmp_path, contenu, lire_element=None):
    dossier = tmp_path / "modeles"
    dossier.mkdir(exist_ok=True)
    if contenu is not None:
        (dossier / "3dmr-overrides.json").write_text(
            contenu if isinstance(contenu, str) else json.dumps(contenu), encoding="utf-8")
    return Surcharges(str(dossier), lire_element=lire_element or (lambda cle: None))


def test_une_surcharge_se_lit_au_format_du_cahier_des_charges():
    s = surcharge({"label": "Tour Eiffel (SolidCraft)", "url": "/models/tour-eiffel.glb",
                   "offsetMeters": [1, 0, -2.5], "rotationDeg": 44, "scale": 1.0})
    assert s == {"libelle": "Tour Eiffel (SolidCraft)", "url": "api/modeles/fichier/tour-eiffel.glb",
                 "decalage": [1.0, 0.0, -2.5], "rotation": 44.0, "echelle": 1.0}
    assert surcharge({"rotationDeg": 3})["url"] is None
    assert surcharge({"url": "https://exemple.org/arc.glb"})["url"] == "https://exemple.org/arc.glb"
    for mauvaise in ({"url": "../secret.glb"}, {"url": "arc.obj"}, {"url": "http://exemple.org/a.glb"},
                     {"scale": 0}, {"scale": "grand"}, {"offsetMeters": [1, 2]}, {"rotationDeg": float("nan")},
                     "arc.glb"):
        with pytest.raises(ValueError):
            surcharge(mauvaise)


def test_un_fichier_absent_vide_ou_mal_forme_ne_surcharge_rien(tmp_path, caplog):
    tour = {"cle": "way/5013364", "id": 4}
    for contenu in (None, "", "  \n", "{pas du json", "[1, 2]"):
        assert _surcharges(tmp_path, contenu).appliquer([dict(tour)], 2.0, 48.0, 3.0, 49.0) == [tour]
    assert "illisible" in caplog.text
    assert Surcharges(str(tmp_path / "demonte")).appliquer([], 2.0, 48.0, 3.0, 49.0) == []
    assert "absent" in caplog.text


def test_une_erreur_n_est_dite_qu_une_fois(tmp_path, caplog):
    s = _surcharges(tmp_path, {"way/1": {"scale": -1}, "arc": {}})
    for _ in range(3):
        s.entrees()
    assert caplog.text.count("ignorée") == 2


def test_une_surcharge_recale_ou_remplace_un_modele_de_3dmr(tmp_path):
    s = _surcharges(tmp_path, {"way/5013364": {"rotationDeg": 44}, "way/9": {"url": "arc.glb"}})
    tour = {"cle": "way/5013364", "id": 4}
    [m] = s.appliquer([tour], 2.0, 48.0, 3.0, 49.0)
    assert m["surcharge"]["rotation"] == 44 and m["surcharge"]["url"] is None


def test_un_objet_pas_encore_tague_se_lit_a_l_api_d_openstreetmap(tmp_path):
    """Seulement dans l'emprise, seulement avec un fichier à montrer."""
    lus = []
    arc = _way(226413508, _carre(2.29505, 48.87378, 0.0002), {"name": "Arc de Triomphe"})
    ailleurs = _way(1, _carre(5.0, 45.0), {})

    def lire(cle):
        lus.append(cle)
        return {"way/226413508": arc, "way/1": ailleurs}.get(cle)

    s = _surcharges(tmp_path, {"way/226413508": {"url": "arc.glb", "label": "Arc (SolidCraft)"},
                               "way/1": {"url": "loin.glb"}, "way/2": {"rotationDeg": 10},
                               "way/3": {"url": "absent.glb"}}, lire)
    for _ in range(2):
        modeles = s.appliquer([], 2.293, 48.872, 2.297, 48.875)
    [m] = modeles
    assert m["cle"] == "way/226413508" and m["id"] is None and m["nom"] == "Arc de Triomphe"
    assert m["surcharge"]["url"] == "api/modeles/fichier/arc.glb" and m["ancre"] == pytest.approx([2.29505, 48.87378])
    # Lu une fois par heure ; jamais pour une surcharge sans fichier.
    assert sorted(lus) == ["way/1", "way/226413508", "way/3"]


def test_la_route_sert_les_fichiers_du_dossier_et_rien_d_autre(tmp_path):
    dossier = tmp_path / "modeles"
    dossier.mkdir()
    (dossier / "arc.glb").write_bytes(b"glTF" + bytes(16))
    (dossier / "notes.txt").write_text("privé")
    (tmp_path / "secret.glb").write_bytes(b"secret")
    client = module_app.creer_app(str(tmp_path / "cache"), construire=_scene,
                                  lire_modeles=lambda *r: {"elements": []},
                                  dossier_modeles=str(dossier)).test_client()
    r = client.get("/api/modeles/fichier/arc.glb")
    assert r.status_code == 200 and r.data.startswith(b"glTF") and r.mimetype == "model/gltf-binary"
    assert r.headers["Cache-Control"] == "no-cache" and r.headers.get("ETag")
    assert client.get("/api/modeles/fichier/arc.glb", headers={"If-None-Match": r.headers["ETag"]}).status_code == 304
    for interdit in ("notes.txt", "..%2Fsecret.glb", "%2E%2E/secret.glb", "absent.glb"):
        assert client.get(f"/api/modeles/fichier/{interdit}").status_code == 404, interdit
    sans = module_app.creer_app(str(tmp_path / "cache"), construire=_scene,
                                lire_modeles=lambda *r: {"elements": []}).test_client()
    assert sans.get("/api/modeles/fichier/arc.glb").status_code == 404


def test_la_route_porte_les_surcharges(tmp_path):
    dossier = tmp_path / "modeles"
    dossier.mkdir()
    (dossier / "3dmr-overrides.json").write_text(json.dumps({"way/5013364": {"url": "tour.glb", "scale": 1.02}}))
    tour = _way(5013364, _carre(2.2945, 48.8583), {"3dmr": "4"})
    client = module_app.creer_app(str(tmp_path / "cache"), construire=_scene,
                                  lire_modeles=lambda *r: {"elements": [tour]},
                                  dossier_modeles=str(dossier)).test_client()
    [m] = client.get("/api/modeles?lat=48.8583&lon=2.2945").get_json()["modeles"]
    assert m["id"] == 4 and m["surcharge"]["url"] == "api/modeles/fichier/tour.glb" and m["surcharge"]["echelle"] == 1.02


def test_le_dossier_des_reseaux_des_vehicules_n_est_pas_celui_des_apercus(tmp_path, monkeypatch):
    """VUE3D_MODELES est le dossier des réseaux de détection (vue3d/vehicules.py),
    réglé en prod : il ne doit pas donner d'aperçus ; VUE3D_APERCUS, si."""
    dossier = tmp_path / "dossier"
    dossier.mkdir()
    (dossier / "3dmr-overrides.json").write_text(json.dumps({"way/5013364": {"url": "tour.glb"}}))
    (dossier / "tour.glb").write_bytes(b"glTF" + bytes(16))
    tour = _way(5013364, _carre(2.2945, 48.8583), {"3dmr": "4"})

    def client():
        return module_app.creer_app(str(tmp_path / "cache"), construire=_scene,
                                    lire_modeles=lambda *r: {"elements": [tour]}).test_client()

    monkeypatch.setenv("VUE3D_MODELES", str(dossier))
    monkeypatch.delenv("VUE3D_APERCUS", raising=False)
    c = client()
    assert "surcharge" not in c.get("/api/modeles?lat=48.8583&lon=2.2945").get_json()["modeles"][0]
    assert c.get("/api/modeles/fichier/tour.glb").status_code == 404
    monkeypatch.setenv("VUE3D_APERCUS", str(dossier))
    c = client()
    assert c.get("/api/modeles?lat=48.8583&lon=2.2945").get_json()["modeles"][0]["surcharge"]["url"]
    assert c.get("/api/modeles/fichier/tour.glb").status_code == 200
