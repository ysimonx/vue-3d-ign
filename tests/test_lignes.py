"""Lignes à haute tension (vue3d/lignes.py) : portées gardées et hauteurs, sans réseau."""
import pytest

from vue3d.lignes import HAUTEUR_PAR_TENSION_M, lignes_pour_emprise

EMPRISE = (0.0, 0.0, 0.01, 0.01)          # ~1,1 km de côté à l'équateur


def _ligne(coords, tension="225 kV"):
    return {"type": "Feature", "properties": {"voltage": tension, "gestionnaire": "RTE"},
            "geometry": {"type": "LineString", "coordinates": [list(c) for c in coords]}}


def _pylone(lon, lat, h):
    return {"type": "Feature", "properties": {"hauteur": h},
            "geometry": {"type": "Point", "coordinates": [lon, lat]}}


def test_une_ligne_qui_ne_fait_qu_encadrer_l_emprise_est_ecartee():
    """Le WFS rend une ligne dont la boîte touche l'emprise ; elle, non."""
    en_l = _ligne([(-0.01, 0.02), (-0.01, -0.01), (0.02, -0.01)])
    assert lignes_pour_emprise(*EMPRISE, {"features": [en_l]}, None) == []


def test_la_portee_qui_sort_garde_son_support_au_dehors():
    """Le câble doit aller jusqu'au bord : le pylône extérieur est gardé, pas le suivant."""
    ligne = _ligne([(0.005, 0.005), (0.015, 0.005), (0.025, 0.005)])
    (l,) = lignes_pour_emprise(*EMPRISE, {"features": [ligne]}, None)
    assert [s[:2] for s in l["supports"]] == [[0.005, 0.005], [0.015, 0.005]]


def test_hauteur_du_pylone_sinon_mediane_de_la_tension():
    ligne = _ligne([(0.002, 0.005), (0.006, 0.005)], "400 kV")
    pylones = {"features": [_pylone(0.00201, 0.005, 61.2)]}     # à ~1 m du premier sommet
    (l,) = lignes_pour_emprise(*EMPRISE, {"features": [ligne]}, pylones)
    assert l["supports"][0][2:] == [61.2, True]
    assert l["supports"][1][2:] == [HAUTEUR_PAR_TENSION_M["400 kV"], False]


def test_deux_passages_dans_l_emprise_font_deux_suites():
    """Une ligne qui entre, sort et rentre : deux suites de portées, pas une."""
    ligne = _ligne([(0.002, 0.002), (0.002, 0.03), (0.008, 0.03), (0.008, 0.002)])
    suites = lignes_pour_emprise(*EMPRISE, {"features": [ligne]}, None)
    assert len(suites) == 2


# --- La vue en voiture ----------------------------------------------------------------------------

def _bloc_de(lon, lat):
    from vue3d import lignes
    from vue3d.carres import lambert93
    x, y = lambert93(lon, lat)
    return int(x // lignes.BLOC_M), int(y // lignes.BLOC_M)


def test_une_portee_appartient_au_bloc_de_son_premier_support():
    """Trois supports de part et d'autre d'une frontière de bloc : chaque
    portée n'est servie qu'une fois, et le support partagé n'est posé que
    par le bloc où commence la portée suivante."""
    from vue3d import lignes
    from vue3d.carres import lambert93, wgs84
    bi, bj = _bloc_de(5.45, 43.46)
    x0, y0 = bi * lignes.BLOC_M, bj * lignes.BLOC_M
    # Supports à 300 m, 300 m après la frontière est, puis 600 m après.
    sommets = [wgs84(x0 + lignes.BLOC_M - 300, y0 + 2000), wgs84(x0 + lignes.BLOC_M + 300, y0 + 2000),
               wgs84(x0 + lignes.BLOC_M + 900, y0 + 2000)]
    lus = []

    def lire(w, s, e, n):
        lus.append((w, s, e, n))
        return {"lu_le": "2026-12-03", "lignes": {"features": [_ligne(sommets, "225 kV")]},
                "pylones": {"features": [_pylone(*sommets[1], 41.0)]}}

    ouest = lignes.lignes_du_bloc(bi, bj, lire)
    est = lignes.lignes_du_bloc(bi + 1, bj, lire)
    assert ouest["taille"] == lignes.BLOC_M and ouest["lu_le"] == "2026-12-03"
    (l,) = ouest["lignes"]
    assert len(l["supports"]) == 2 and l["fin"] is False
    # Le second support, au-dehors, garde la hauteur de son pylône.
    assert l["supports"][1][2:] == [41.0, True]
    (m,) = est["lignes"]
    assert len(m["supports"]) == 2 and m["fin"] is True
    assert m["supports"][0][:2] == l["supports"][1][:2]
    assert all(lambert93(*s[:2])[0] >= x0 + lignes.BLOC_M for s in m["supports"])


def test_les_pylones_sont_lus_au_dela_du_bloc(monkeypatch):
    """Une portée qui sort du bloc a son second pylône jusqu'à PYLONES_MARGE_M plus loin."""
    from vue3d import couches, geopf, lignes
    emprises = {}
    monkeypatch.setattr(couches, "lire_couche", lambda couche, *b: emprises.setdefault(couche, b) and {"features": []})
    monkeypatch.setattr(geopf, "en_parallele", lambda *f: [g() for g in f])
    brut = lignes.fetch_lignes(5.4, 43.4, 5.5, 43.5)
    assert brut["lignes"] == {"features": []}
    w, s, e, n = emprises[lignes.COUCHE_PYLONES]
    assert emprises[lignes.COUCHE_LIGNES] == (5.4, 43.4, 5.5, 43.5)
    assert (43.4 - s) * 111320 == pytest.approx(lignes.PYLONES_MARGE_M)
    assert w < 5.4 and e > 5.5 and n > 43.5


def test_la_route_des_blocs_de_lignes(tmp_path):
    import gzip
    import json

    import requests

    from vue3d import app as module_app
    from vue3d import lignes
    bi, bj = _bloc_de(5.45, 43.46)
    lectures = []

    def lire_lignes(w, s, e, n):
        if s > 44:
            raise requests.RequestException("WFS injoignable")
        lectures.append((w, s, e, n))
        import datetime
        return {"lu_le": datetime.date.today().isoformat(), "pylones": {"features": []},
                "lignes": {"features": [_ligne([((w + e) / 2, (s + n) / 2), (e + 0.01, (s + n) / 2)])]}}

    client = module_app.creer_app(str(tmp_path), lire_lignes=lire_lignes).test_client()
    r = client.get(f"/api/lignes-bloc?i={bi}&j={bj}")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "public, max-age=86400"
    (l,) = json.loads(gzip.decompress(r.data))["lignes"]
    assert l["tension"] == "225 kV" and l["supports"][0][2:] == [HAUTEUR_PAR_TENSION_M["225 kV"], False]
    assert client.get(f"/api/lignes-bloc?i={bi}&j={bj}").status_code == 200 and len(lectures) == 1
    assert client.get("/api/lignes-bloc?i=-50&j=0").status_code == 422
    assert client.get("/api/lignes-bloc?j=1").status_code == 400
    from vue3d.carres import lambert93
    nord = int(lambert93(5.6, 44.5)[1] // lignes.BLOC_M)
    r = client.get(f"/api/lignes-bloc?i={bi}&j={nord}")
    assert r.status_code == 503 and r.headers["Retry-After"] == "30"
