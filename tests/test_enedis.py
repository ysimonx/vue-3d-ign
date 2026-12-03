"""Réseau Enedis (vue3d/enedis.py) : couche de l'emprise, lecture paginée, sans réseau."""
import pytest
import requests

from vue3d import enedis

BBOX = (5.66, 43.52, 5.68, 43.53)


def _ligne(*coords, type_="LineString"):
    return {"type": "Feature", "geometry": {"type": type_, "coordinates": list(coords)}}


def _point(lon, lat):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}}


def test_la_couche_garde_les_traces_entiers_et_les_points_de_l_emprise():
    brut = {"lu_le": "2026-12-02", "jeux": {
        # Un tracé qui sort de l'emprise reste entier : coupé, le câble tomberait.
        "bt_aerien": [_ligne([5.665, 43.525], [5.665, 43.525], [5.69, 43.525])],
        "hta_souterrain": [_ligne([[5.661, 43.521], [5.662, 43.522]], [[5.663, 43.523]],
                                  type_="MultiLineString")],
        "poteaux": [_point(5.665, 43.525), _point(5.665, 43.525), _point(5.70, 43.525)],
        "postes": [_point(5.67, 43.527), {"geometry": {"type": "Point", "coordinates": ["?", 1]}}],
    }}
    c = enedis.enedis_pour_emprise(*BBOX, brut)
    assert c["lu_le"] == "2026-12-02" and c["version"] == enedis.ENEDIS_VERSION
    assert c["lignes"]["bt_aerien"] == [[[5.665, 43.525], [5.69, 43.525]]]     # sommet répété retiré
    assert c["lignes"]["hta_souterrain"] == [[[5.661, 43.521], [5.662, 43.522]]]  # un point seul n'est pas un tracé
    assert c["poteaux"] == [[5.665, 43.525]] and c["postes"] == [[5.67, 43.527]]
    assert c["nombres"] == {"hta_aerien": 0, "hta_souterrain": 1, "bt_aerien": 1, "bt_souterrain": 0,
                            "poteaux": 1, "postes": 1}
    vide = enedis.enedis_pour_emprise(*BBOX, None)
    assert vide["poteaux"] == [] and vide["lignes"]["bt_aerien"] == []


class _Reponse:
    def __init__(self, json, status=200):
        self._json, self.status_code, self.ok = json, status, status < 400

    def json(self):
        return self._json


def test_la_lecture_rend_les_six_jeux(monkeypatch):
    """Les six jeux, lus ensemble ; la suite des pages est dans
    test_un_jeu_de_plus_d_une_page_se_lit_en_entier."""
    demandes = []

    def get(url, params=None, **_):
        demandes.append((url, params))
        if enedis.JEUX["poteaux"] in url:
            return _Reponse({"total": 2, "features": [_point(5.66, 43.52), _point(5.67, 43.52)]})
        return _Reponse({"total": 0, "features": []})

    monkeypatch.setattr(requests, "get", get)
    brut = enedis.fetch_enedis(*BBOX)
    assert set(brut["jeux"]) == set(enedis.JEUX) and len(brut["lu_le"]) == 10
    assert len(brut["jeux"]["poteaux"]) == 2 and brut["jeux"]["postes"] == []
    assert len(demandes) == len(enedis.JEUX)
    (params,) = [p for u, p in demandes if u.endswith(f"/datasets/{enedis.JEUX['hta_aerien']}/lines")]
    assert params == {"bbox": ",".join(map(str, BBOX)), "size": enedis.PAGE, "format": "geojson",
                      "sort": enedis.TRI}


def test_une_lecture_incomplete_ou_en_echec_leve(monkeypatch):
    """Complète ou absente : rien n'est rendu à moitié."""
    monkeypatch.setattr(enedis.time, "sleep", lambda s: None)
    monkeypatch.setattr(requests, "get", lambda url, **_: _Reponse({"total": 5, "features": [{}]}))
    with pytest.raises(requests.RequestException, match="1 objets lus sur 5"):
        enedis.fetch_enedis(*BBOX)
    essais = []
    monkeypatch.setattr(requests, "get", lambda url, **_: essais.append(url) or _Reponse({}, 502))
    with pytest.raises(requests.RequestException, match="Enedis injoignable"):
        enedis.fetch_enedis(*BBOX)
    # Chaque jeu essaie ESSAIS fois au plus ; au premier en échec, ceux qui
    # n'ont pas commencé ne partent plus.
    import collections
    par_jeu = collections.Counter(essais)
    assert max(par_jeu.values()) == enedis.ESSAIS and set(par_jeu.values()) <= {enedis.ESSAIS}


# --- Par bloc, pour la vue en voiture ------------------------------------------------------------

def test_un_trace_appartient_au_bloc_de_son_premier_sommet():
    from vue3d.carres import lambert93, wgs84
    x, y = lambert93(5.6164, 43.4629)
    bi, bj = int(x // enedis.BLOC_M), int(y // enedis.BLOC_M)
    dans = list(wgs84((bi + 0.5) * enedis.BLOC_M, (bj + 0.5) * enedis.BLOC_M))
    voisin = list(wgs84((bi + 1.5) * enedis.BLOC_M, (bj + 0.5) * enedis.BLOC_M))

    def lire(w, s, e, n):
        return {"lu_le": "2026-12-02", "fils": None, "jeux": {
            "bt_aerien": [_ligne(dans, voisin), _ligne(voisin, dans)],
            "bt_souterrain": [_ligne(dans, voisin)],
            "postes": [_point(*dans), _point(*voisin)]}}

    bloc = enedis.enedis_du_bloc(bi, bj, lire)
    assert bloc["bloc"] == [bi, bj] and bloc["taille"] == enedis.BLOC_M and bloc["lu_le"] == "2026-12-02"
    assert len(bloc["lignes"]["bt_aerien"]) == 1 and len(bloc["postes"]) == 1
    # Pas de câbles enterrés dans la voiture.
    assert set(bloc["lignes"]) == {"hta_aerien", "bt_aerien"}
    from vue3d.bornes import BlocHorsEmprise
    with pytest.raises(BlocHorsEmprise):
        enedis.verifier_bloc(-50, 0)


def test_la_voiture_ne_lit_pas_les_cables_enterres(monkeypatch):
    lus = []
    monkeypatch.setattr(enedis, "_jeu", lambda jeu, *bbox: lus.append(jeu) or [])
    enedis.fetch_reseau(*BBOX)
    assert sorted(lus) == sorted(enedis.JEUX[n] for n in ("hta_aerien", "bt_aerien", "poteaux", "postes"))


def test_la_route_des_blocs_enedis(tmp_path):
    import gzip
    import json
    from vue3d import app as module_app
    from vue3d.carres import lambert93
    x, y = lambert93(5.6164, 43.4629)
    bi, bj = int(x // enedis.BLOC_M), int(y // enedis.BLOC_M)
    lectures = []

    def lire_reseau(w, s, e, n):
        if s > 44:
            raise requests.RequestException("open data d'Enedis injoignable")
        lectures.append((w, s, e, n))
        import datetime
        milieu = [(w + e) / 2, (s + n) / 2]
        return {"lu_le": datetime.date.today().isoformat(), "fils": None,
                "jeux": {"postes": [_point(*milieu)]}}

    client = module_app.creer_app(str(tmp_path), lire_reseau=lire_reseau).test_client()
    r = client.get(f"/api/enedis-bloc?i={bi}&j={bj}")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "public, max-age=86400"
    assert len(json.loads(gzip.decompress(r.data))["postes"]) == 1
    assert client.get(f"/api/enedis-bloc?i={bi}&j={bj}").status_code == 200 and len(lectures) == 1
    assert client.get("/api/enedis-bloc?i=-50&j=0").status_code == 422
    assert client.get("/api/enedis-bloc?i=x").status_code == 400
    nord = int(lambert93(5.6, 44.5)[1] // enedis.BLOC_M)
    r = client.get(f"/api/enedis-bloc?i={bi}&j={nord}")
    assert r.status_code == 503 and r.headers["Retry-After"] == "30"


# --- Recalage sur le LiDAR HD ----------------------------------------------------------------------

def test_une_portee_se_recale_sur_les_points_de_son_cable():
    """Un tracé publié à 12 m du câble que voit le laser : ses supports le
    rejoignent, et la hauteur d'attache suit celle des points."""
    import numpy as np
    # Le câble réel : y = 12 m, de x = 0 à 200 m, à 9 m du sol ; un point tous les 20 m.
    fx = np.arange(10.0, 200.0, 20.0)
    fy = np.full_like(fx, 12.0)
    fh = np.full_like(fx, 9.0)
    # Deux points égarés (un arbre, un oiseau), loin de la droite.
    fx, fy, fh = np.append(fx, [50, 120]), np.append(fy, [-20, 30]), np.append(fh, [6, 15])
    xs, ys, h, k = enedis.recaler_trace([0.0, 200.0], [0.0, 0.0], fx, fy, fh)
    assert k == 1
    assert ys == pytest.approx([12.0, 12.0], abs=0.05) and xs == pytest.approx([0.0, 200.0], abs=0.05)
    assert h == [pytest.approx(9.0 + 2 / 3 * enedis.FLECHE_HTA * 200, abs=0.1)] * 2
    # Trop peu de points : rien ne bouge.
    xs, ys, h, k = enedis.recaler_trace([0.0, 200.0], [0.0, 0.0], fx[:3], fy[:3], fh[:3])
    assert (xs, ys, h, k) == ([0.0, 200.0], [0.0, 0.0], [None, None], 0)


def test_deux_portees_recalees_se_croisent_au_support():
    import numpy as np
    # Un angle : le câble va de (0, 5) à (100, 5), puis monte vers (100, 105).
    a = np.arange(5.0, 100.0, 15.0)
    fx = np.concatenate([a, np.full_like(a, 100.0)])
    fy = np.concatenate([np.full_like(a, 5.0), a + 5.0])
    fh = np.full_like(fx, 10.0)
    xs, ys, _, k = enedis.recaler_trace([0.0, 98.0, 98.0], [0.0, 0.0, 100.0], fx, fy, fh)
    assert k == 2 and (xs[1], ys[1]) == (pytest.approx(100.0, abs=0.05), pytest.approx(5.0, abs=0.05))


def test_sans_lidar_rien_n_est_recale():
    brut = {"jeux": {"hta_aerien": [_ligne([5.665, 43.525], [5.67, 43.525])]}, "fils": None}
    c = enedis.enedis_pour_emprise(*BBOX, brut)
    assert c["recalage"] is None and c["lignes"]["hta_aerien"] == [[[5.665, 43.525], [5.67, 43.525]]]


def test_les_cables_du_nuage_passent_par_sa_couche():
    """Les points de câble que garde la couche du nuage se relisent à
    l'identique, au décimètre près, pour le recalage."""
    import numpy as np
    from vue3d import nuage
    # Quatre points en l'air, et le sol de leur maille de 5 m ; un cinquième sans sol sous lui.
    x = np.array([10.0, 30.0, 50.0, 70.0, 90.0, 11.0, 31.0, 51.0, 71.0])
    y = np.array([5.0, 5.0, 5.0, 5.0, 5.0, 6.0, 6.0, 6.0, 6.0])
    z = np.array([109.0, 109.5, 110.0, 101.0, 109.0, 100.0, 100.2, 100.1, 100.0])
    classe = np.array([1, 1, 1, 1, 1, 2, 2, 2, 2], dtype=np.uint8)
    fx, fy, fh = nuage.points_de_fil(x, y, z, classe)
    # Le quatrième, à 1 m du sol, n'est pas un câble ; le cinquième n'a pas de sol.
    assert fx.tolist() == [10.0, 30.0, 50.0] and fh.tolist() == pytest.approx([9.0, 9.3, 9.9])
    couche = {"fils": {"x0": 0, "y0": 0, "n": 3, "x": nuage._b64(np.round(fx * 10).astype("<i4")),
                       "y": nuage._b64(np.round(fy * 10).astype("<i4")),
                       "h": nuage._b64(np.round(fh * 100).astype("<u2"))}}
    clair = nuage.fils_en_clair(couche)
    assert clair["x"] == [10.0, 30.0, 50.0] and clair["y"] == [5.0, 5.0, 5.0]
    assert nuage.fils_en_clair(None) is None


# --- Emprise de la couche de la scène --------------------------------------------------------------

def test_le_reseau_de_la_scene_couvre_deux_fois_le_cote_de_la_zone(tmp_path):
    import gzip
    import json

    from vue3d import app as module_app
    from vue3d.scene import emprise, emprise_enedis
    for zone in (None, 1000):
        w, s, e, n = emprise(45.0, 5.0, zone=zone)
        w2, s2, e2, n2 = emprise_enedis(45.0, 5.0, zone=zone)
        assert (e2 - w2, n2 - s2) == (pytest.approx(2 * (e - w)), pytest.approx(2 * (n - s)))
        assert (w2 + e2) / 2 == pytest.approx(5.0) and (s2 + n2) / 2 == pytest.approx(45.0)
    lues = []

    def lire_enedis(*bbox):
        lues.append(bbox)
        return {"lu_le": "2026-12-03", "jeux": {}}

    scene = {"version": 1, "bbox": [0, 0, 1, 1], "batiments": {"features": []}}
    client = module_app.creer_app(
        str(tmp_path), construire=lambda lat, lon, avancer=None, zone=None: (gzip.compress(json.dumps(scene).encode()), b""),
        lire_enedis=lire_enedis).test_client()
    assert client.get("/api/enedis?lat=45&lon=5&zone=1000").status_code == 200
    assert lues == [pytest.approx(emprise_enedis(45.0, 5.0, zone=1000))]


def test_un_jeu_de_plus_d_une_page_se_lit_en_entier(monkeypatch):
    """En GeoJSON, data-fair ne donne pas de lien `next` : la page suivante
    se demande par `after`, les clés de tri du dernier objet lu."""
    objets = [{"type": "Feature", "id": str(k), "properties": {"_i": k, "_rand": 1000 - k},
               "geometry": {"type": "Point", "coordinates": [2.29, 48.87]}} for k in range(2 * enedis.PAGE + 97)]
    demandes = []

    def lire(url, params=None):
        demandes.append(params)
        assert "next" not in params and params["sort"] == enedis.TRI
        debut = 0
        if "after" in params:
            i, r = (int(v) for v in params["after"].split(","))
            debut = next(k for k, o in enumerate(objets) if o["properties"] == {"_i": i, "_rand": r}) + 1
        return {"type": "FeatureCollection", "total": len(objets),
                "features": objets[debut:debut + params["size"]]}

    monkeypatch.setattr(enedis, "_lire", lire)
    lus = enedis._jeu("jeu", *BBOX)
    assert [o["id"] for o in lus] == [o["id"] for o in objets] and len(demandes) == 3
    # Une page qui manque : le jeu n'est pas lu en entier, rien n'est gardé.
    monkeypatch.setattr(enedis, "_lire", lambda url, params=None: {"total": 1500, "features": objets[:enedis.PAGE]}
                        if "after" not in params else {"total": 1500, "features": []})
    with pytest.raises(requests.RequestException, match="1000 objets lus sur 1500"):
        enedis._jeu("jeu", *BBOX)


def test_la_couche_brute_n_attend_pas_le_nuage(tmp_path):
    """`recalage=0` : le réseau tel qu'Enedis le publie, sans lire le nuage ;
    la couche recalée en est tirée ensuite, sans relire Enedis."""
    import gzip
    import json

    from vue3d import app as module_app
    lus = {"enedis": 0, "nuage": 0}

    def lire_enedis(w, s, e, n):
        lus["enedis"] += 1
        milieu = [(w + e) / 2, (s + n) / 2]
        return {"lu_le": "2026-12-03", "jeux": {
            "hta_aerien": [{"geometry": {"type": "LineString", "coordinates": [[w, s], milieu]}}]}}

    def lire_nuage(*bbox):
        lus["nuage"] += 1
        return None                        # hors couverture LiDAR HD

    scene = {"version": 1, "bbox": [0, 0, 1, 1], "batiments": {"features": []}}
    client = module_app.creer_app(
        str(tmp_path), construire=lambda lat, lon, avancer=None, zone=None: (gzip.compress(json.dumps(scene).encode()), b""),
        lire_enedis=lire_enedis, lire_nuage=lire_nuage).test_client()
    r = client.get("/api/enedis?lat=45&lon=5&recalage=0")
    brute = json.loads(gzip.decompress(r.data))
    assert r.status_code == 200 and brute["recalage"] is None and len(brute["lignes"]["hta_aerien"]) == 1
    assert lus == {"enedis": 1, "nuage": 0}
    recalee = json.loads(gzip.decompress(client.get("/api/enedis?lat=45&lon=5").data))
    assert lus["enedis"] == 1 and lus["nuage"] >= 1
    assert recalee == brute


def test_la_couche_recalee_est_celle_lue_avec_les_cables():
    """Recaler la couche brute rend ce que la lecture avec les câbles rendait."""
    import numpy as np
    from vue3d.nuage import vers_lambert93
    xs, ys = vers_lambert93([5.665, 5.675], [43.525, 43.525])
    fx = np.linspace(xs[0] + 10, xs[1] - 10, 12)
    fils = {"x": fx.tolist(), "y": (np.full_like(fx, float(ys[0])) + 12).tolist(), "h": [9.0] * 12}
    brut = {"lu_le": "2026-12-03", "jeux": {"hta_aerien": [
        {"geometry": {"type": "LineString", "coordinates": [[5.665, 43.525], [5.675, 43.525]]}}]}}
    avec = enedis.enedis_pour_emprise(*BBOX, brut | {"fils": fils})
    sans = enedis.enedis_pour_emprise(*BBOX, brut)
    assert avec["recalage"]["recalees"] == 1 and sans["recalage"] is None
    assert enedis.recaler_couche(sans, fils) == avec
