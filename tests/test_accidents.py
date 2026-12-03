"""Les accidents corporels de la vue en voiture (vue3d/accidents.py,
/api/accidents-bloc).

Sans réseau : les fichiers de data.gouv.fr sont remplacés par des extraits de
leur forme réelle (`;`, guillemets, virgule décimale ; « Accident_Id » en 2022).
"""

import gzip
import json

import pytest

from vue3d import app as module_app
from vue3d.accidents import (BLOC_M, RELIRE_APRES_J, AccidentsIndisponibles, BlocHorsEmprise, ListeAccidents,
                             fichiers_du_jeu, lire_annee)
from vue3d.carres import lambert93

CARACT = ('"Num_Acc";"jour";"mois";"an";"hrmn";"lum";"dep";"com";"agg";"int";"atm";"col";"adr";"lat";"long"\n'
          '"202500000001";"5";"05";"2025";"15:35";"1";"13";"13001";"1";"1";"1";"7";"N/A";"43,52630000";"5,44740000"\n'
          '"202500000002";"3";"05";"2025";"17:15";"1";"13";"13001";"2";"1";"1";"1";"Cours Mirabeau";"43,52640000";"5,44750000"\n'
          '"202500000003";"3";"05";"2025";"17:15";"1";"971";"97101";"2";"1";"1";"1";"";"16,2650000";"-61,5510000"\n'
          '\n')
USAGERS = ('"Num_Acc";"id_usager";"id_vehicule";"num_veh";"place";"catu";"grav";"sexe";"an_nais"\n'
           '"202500000001";"1";"1";"A01";"1";"1";"2";"1";"2004"\n'
           '"202500000001";"2";"1";"A01";"2";"2";"3";"1";"2006"\n'
           '"202500000001";"3";"2";"B01";"1";"1";"1";"1";"1980"\n'
           '"202500000002";"4";"3";"A01";"1";"1";"4";"2";"1990"\n')


def test_une_annee_se_lit_avec_ses_victimes_sans_l_outre_mer():
    accidents = lire_annee(CARACT.encode(), USAGERS.encode())
    x, y = lambert93(5.4474, 43.5263)
    assert accidents == [[round(x), round(y), 2025, 0, 1, 1, 0],       # hors agglomération : un tué, un hospitalisé
                         [accidents[1][0], accidents[1][1], 2025, 1, 0, 0, 1]]   # en ville, un blessé léger


def test_2022_nomme_sa_cle_accident_id():
    caract = CARACT.replace('"Num_Acc"', '"Accident_Id"', 1)
    assert lire_annee(caract.encode(), USAGERS.encode()) == lire_annee(CARACT.encode(), USAGERS.encode())


def test_un_fichier_sans_ses_colonnes_est_refuse():
    with pytest.raises(ValueError):
        lire_annee(b'"Num_Acc";"an"\n"1";"2025"\n', USAGERS.encode())
    with pytest.raises(ValueError):
        lire_annee(CARACT.encode(), b'"Num_Acc";"place"\n"1";"1"\n')


def _ressource(titre, url, quand="2025-10-21"):
    return {"title": titre, "url": url, "last_modified": quand}


def test_les_cinq_dernieres_annees_completes_sont_retenues():
    meta = {"resources": [
        _ressource("carcteristiques-2021.csv", "c21"), _ressource("usagers-2021.csv", "u21"),
        _ressource("carcteristiques-2022.csv", "c22"), _ressource("usagers-2022.csv", "u22"),
        _ressource("caract-2023.csv", "c23"), _ressource("usagers-2023.csv", "u23"),
        _ressource("Caract_2024.csv", "c24"), _ressource("Usagers_2024.csv", "u24"),
        _ressource("Caract_2025.csv", "c25"), _ressource("Usagers_2025.csv", "u25"),
        _ressource("caracteristiques-2020.csv", "c20"), _ressource("usagers-2020.csv", "u20"),
        # Republié : le plus récent compte.
        _ressource("usagers-2022.csv", "u22-bis", "2026-03-26"),
        # 2026, sans ses usagers : pas encore complète.
        _ressource("Caract_2026.csv", "c26"),
        _ressource("vehicules-2025.csv", "v25"), _ressource("description.pdf", "pdf"),
    ]}
    assert fichiers_du_jeu(meta) == [(2021, "c21", "u21"), (2022, "c22", "u22-bis"), (2023, "c23", "u23"),
                                     (2024, "c24", "u24"), (2025, "c25", "u25")]
    with pytest.raises(AccidentsIndisponibles):
        fichiers_du_jeu({"resources": meta["resources"][:4]})


class _Lecteur:
    def __init__(self):
        self.appels = []
        self.panne = False
        self.fichiers = [(an, f"c{an}", f"u{an}") for an in range(2021, 2026)]

    def __call__(self, deja):
        self.appels.append(deja)
        if self.panne:
            raise AccidentsIndisponibles("data.gouv.fr injoignable")
        if deja == [list(f) for f in self.fichiers]:
            return self.fichiers, None
        return self.fichiers, lire_annee(CARACT.encode(), USAGERS.encode())


class _Horloge:
    def __init__(self):
        self.t = 1_800_000_000

    def __call__(self):
        return self.t


def _bloc_aix():
    x, y = lambert93(5.4474, 43.5263)
    return int(x // BLOC_M), int(y // BLOC_M)


def test_la_liste_est_gardee_et_relue_chaque_mois_sans_tout_retelecharger(tmp_path):
    lecteur, horloge = _Lecteur(), _Horloge()
    liste = ListeAccidents(str(tmp_path), lire=lecteur, horloge=horloge, en_fond=False)
    bloc = json.loads(gzip.decompress(liste.bloc(*_bloc_aix())))
    assert bloc["annees"] == [2021, 2025] and len(bloc["accidents"]) == 2
    assert lecteur.appels == [None]
    # Un bloc sans accident répond vide.
    assert json.loads(gzip.decompress(liste.bloc(400, 3200)))["accidents"] == []
    liste.bloc(*_bloc_aix())
    assert len(lecteur.appels) == 1
    # Gardée sur disque : une autre instance ne relit pas data.gouv.fr.
    autre = ListeAccidents(str(tmp_path), lire=lecteur, horloge=horloge, en_fond=False)
    assert autre.bloc(*_bloc_aix()) == liste.bloc(*_bloc_aix())
    assert len(lecteur.appels) == 1
    # Un mois après : les mêmes fichiers, rien n'est retéléchargé.
    horloge.t += RELIRE_APRES_J * 86400
    liste.bloc(*_bloc_aix())
    assert lecteur.appels[-1] == [list(f) for f in lecteur.fichiers]
    liste.bloc(*_bloc_aix())
    assert len(lecteur.appels) == 2
    # Une année de plus : relue entière.
    horloge.t += RELIRE_APRES_J * 86400
    lecteur.fichiers = [(an, f"c{an}", f"u{an}") for an in range(2022, 2027)]
    assert json.loads(gzip.decompress(liste.bloc(*_bloc_aix())))["annees"] == [2022, 2026]


def test_une_relecture_en_echec_garde_la_liste_d_avant(tmp_path):
    lecteur, horloge = _Lecteur(), _Horloge()
    liste = ListeAccidents(str(tmp_path), lire=lecteur, horloge=horloge, en_fond=False)
    avant = liste.bloc(*_bloc_aix())
    lecteur.panne = True
    horloge.t += RELIRE_APRES_J * 86400
    assert liste.bloc(*_bloc_aix()) == avant
    # Pas avant un jour.
    liste.bloc(*_bloc_aix())
    assert len(lecteur.appels) == 2


def test_sans_liste_ni_reponse_les_accidents_sont_indisponibles(tmp_path):
    lecteur = _Lecteur()
    lecteur.panne = True
    liste = ListeAccidents(str(tmp_path), lire=lecteur, en_fond=False)
    with pytest.raises(AccidentsIndisponibles):
        liste.bloc(*_bloc_aix())
    with pytest.raises(BlocHorsEmprise):
        liste.bloc(-5, 3000)


def test_en_fond_la_premiere_demande_n_attend_pas(tmp_path):
    import threading
    feu = threading.Event()

    def lent(deja):
        feu.wait(5)
        return _Lecteur()(deja)

    liste = ListeAccidents(str(tmp_path), lire=lent)
    with pytest.raises(AccidentsIndisponibles):
        liste.bloc(*_bloc_aix())
    feu.set()
    liste._lecture.join(5)
    assert json.loads(gzip.decompress(liste.bloc(*_bloc_aix())))["accidents"]


def test_la_route_sert_le_bloc_gzippe(tmp_path):
    lecteur = _Lecteur()
    application = module_app.creer_app(
        str(tmp_path), lire_accidents=ListeAccidents(str(tmp_path / "accidents"), lire=lecteur, en_fond=False))
    client = application.test_client()
    bi, bj = _bloc_aix()
    r = client.get(f"/api/accidents-bloc?i={bi}&j={bj}")
    assert r.status_code == 200 and r.headers["Content-Encoding"] == "gzip"
    assert r.headers["Cache-Control"] == "public, max-age=86400"
    assert len(json.loads(gzip.decompress(r.data))["accidents"]) == 2
    assert client.get("/api/accidents-bloc?i=-5&j=3000").status_code == 422
    assert client.get("/api/accidents-bloc?i=x").status_code == 400


def test_la_route_dit_d_attendre_pendant_la_premiere_lecture(tmp_path):
    lecteur = _Lecteur()
    lecteur.panne = True
    application = module_app.creer_app(
        str(tmp_path), lire_accidents=ListeAccidents(str(tmp_path / "accidents"), lire=lecteur, en_fond=False))
    r = application.test_client().get("/api/accidents-bloc?i=444&j=3146")
    assert r.status_code == 503 and r.headers["Retry-After"] == "60"
