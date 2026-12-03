"""Les radars fixes de la page de la scène (vue3d/radars.py, /api/radars).

Sans réseau : la liste de data.gouv.fr est remplacée par un extrait de la
forme du fichier de décembre 2025 (Latin-1, `;`, en-têtes à espaces).
"""

import gzip
import json
import time

import pytest

from vue3d import app as module_app
from vue3d.radars import ListeRadars, RadarsIndisponibles, lire_csv, precision_m

# Les lignes réelles de la liste, dont un radar de Guyane, un à 560 m près, et
# un feu rouge sans vitesse (NA).
EXTRAIT = ("Numéro de radar;Type de radar;Date de mise en service;VMA ;Latitude; Longitude\r\n"
           "12001;ETD;31/10/2011 00:00;70;+45.361;+4.2526\r\n"
           "12008;ETD;31/10/2011 00:00;80;+46.413340;+4.436502\r\n"
           "75001;ETFR;01/02/2012 00:00;NA;+48.853210;+2.369150\r\n"
           "97301;ETF;01/01/2015 00:00;90;+4.937200;-52.326000\r\n"
           "13999;ETT;15/06/2024 00:00;50;+43.53;+5.45\r\n").encode("latin-1")


def test_la_precision_est_celle_de_la_derniere_decimale_ecrite():
    assert precision_m("+45.361", "+4.2526") == pytest.approx(55.66)
    assert precision_m("+46.413340", "+4.436502") == pytest.approx(0.05566)
    assert precision_m("43.53", "5.45") == pytest.approx(556.6)


def test_le_csv_se_lit_en_latin_1_sans_l_outre_mer_ni_l_imprecis():
    radars, imprecis = lire_csv(EXTRAIT)
    assert [r["id"] for r in radars] == ["12001", "12008", "75001"]
    assert imprecis == 1                                   # celui d'Aix, à 560 m près ; la Guyane n'est pas comptée
    r = radars[0]
    assert r == {"id": "12001", "type": "ETD", "vma": 70, "depuis": "2011-10-31",
                 "lat": 45.361, "lon": 4.2526, "precision": 55.7}
    assert radars[2]["vma"] is None and radars[2]["type"] == "ETFR"
    # L'UTF-8 se lit aussi, avec son BOM.
    assert lire_csv(EXTRAIT.decode("latin-1").encode("utf-8-sig"))[0] == radars


def test_un_fichier_sans_ses_colonnes_est_refuse():
    with pytest.raises(ValueError):
        lire_csv(b"id;nom\n1;x\n")


class _Lecteur:
    def __init__(self):
        self.appels = 0
        self.panne = False

    def __call__(self):
        self.appels += 1
        if self.panne:
            raise RadarsIndisponibles("data.gouv.fr injoignable")
        radars, imprecis = lire_csv(EXTRAIT)
        return radars, imprecis, "https://static.data.gouv.fr/liste.csv", "2025-12-30"


def test_la_liste_est_gardee_puis_relue_chaque_mois(tmp_path):
    lecteur, maintenant = _Lecteur(), [1_800_000_000.0]
    liste = ListeRadars(str(tmp_path), lire=lecteur, horloge=lambda: maintenant[0])
    dedans = liste.dans(4.0, 45.0, 5.0, 47.0)
    assert [r["id"] for r in dedans["radars"]] == ["12001", "12008"]
    assert dedans["radars"][0]["libelle"].startswith("radar fixe discriminant")
    assert dedans["publie"] == "2025-12-30" and lecteur.appels == 1
    # Un autre service (un redémarrage) la relit du disque, sans data.gouv.fr.
    autre = ListeRadars(str(tmp_path), lire=lecteur, horloge=lambda: maintenant[0] + 86400)
    assert len(autre.dans(-6, 41, 10, 52)["radars"]) == 3 and lecteur.appels == 1
    # Un mois plus tard, relue ; en panne, l'ancienne reste, sans être redemandée à chaque visite.
    maintenant[0] += 31 * 86400
    lecteur.panne = True
    assert len(liste.dans(-6, 41, 10, 52)["radars"]) == 3 and lecteur.appels == 2
    liste.dans(-6, 41, 10, 52)
    assert lecteur.appels == 2


def test_sans_liste_ni_reponse_la_panne_est_dite(tmp_path):
    lecteur = _Lecteur()
    lecteur.panne = True
    with pytest.raises(RadarsIndisponibles):
        ListeRadars(str(tmp_path), lire=lecteur).dans(0, 0, 1, 1)
    assert not list(tmp_path.iterdir())


def _scene(lat, lon, avancer=None, zone=None):
    return gzip.compress(json.dumps({"batiments": {"features": []}}).encode()), b"jpeg"


def test_la_route_lit_la_liste_gardee_sans_construire_la_scene(tmp_path):
    dossier = tmp_path / "cache" / "radars"
    dossier.mkdir(parents=True)
    radars, imprecis = lire_csv(EXTRAIT)
    (dossier / "radars-v1.json").write_text(json.dumps({
        "source": "https://static.data.gouv.fr/liste.csv", "publie": "2025-12-30", "imprecis": imprecis,
        "lu_a": time.time(), "lu_le": "2026-12-03", "radars": radars}), encoding="utf-8")
    client = module_app.creer_app(str(tmp_path / "cache"), construire=_scene,
                                  lire_modeles=lambda *r: {"elements": []}).test_client()
    r = client.get("/api/radars?lat=48.8532&lon=2.3692&zone=500")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-cache"
    corps = r.get_json()
    assert [x["id"] for x in corps["radars"]] == ["75001"] and corps["publie"] == "2025-12-30"
    assert not any((tmp_path / "cache").rglob("scene.json.gz"))
    assert client.get("/api/radars?lat=10&lon=2").status_code == 422
    assert client.get("/api/radars?lat=quarante").status_code == 400
