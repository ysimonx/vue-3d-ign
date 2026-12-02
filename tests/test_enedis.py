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


def test_la_lecture_suit_les_pages_de_chaque_jeu(monkeypatch):
    demandes = []

    def get(url, params=None, **_):
        demandes.append((url, params))
        if url == "SUITE":
            return _Reponse({"total": 2, "features": [_point(5.67, 43.52)]})
        if enedis.JEUX["poteaux"] in url:
            return _Reponse({"total": 2, "features": [_point(5.66, 43.52)], "next": "SUITE"})
        return _Reponse({"total": 0, "features": []})

    monkeypatch.setattr(requests, "get", get)
    brut = enedis.fetch_enedis(*BBOX)
    assert set(brut["jeux"]) == set(enedis.JEUX) and len(brut["lu_le"]) == 10
    assert len(brut["jeux"]["poteaux"]) == 2 and brut["jeux"]["postes"] == []
    url, params = demandes[0]
    assert url.endswith(f"/datasets/{enedis.JEUX['hta_aerien']}/lines")
    assert params == {"bbox": ",".join(map(str, BBOX)), "size": enedis.PAGE, "format": "geojson"}
    assert ("SUITE", None) in demandes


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
    assert len(essais) == enedis.ESSAIS
