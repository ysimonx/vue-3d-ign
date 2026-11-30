"""La liste Mérimée d'une commune (outils/liste_merimee.py), sur un extrait écrit
ici : pas de téléchargement."""
import csv
import importlib.util
import os
import sys


def _outil():
    chemin = os.path.join(os.path.dirname(__file__), "..", "outils", "liste_merimee.py")
    spec = importlib.util.spec_from_file_location("liste_merimee", chemin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _notice(ref, titre, denomination, commune, dep, position):
    return {"Reference": ref, "Titre_editorial_de_la_notice": titre, "Denomination_de_l_edifice": denomination,
            "Commune_forme_index": commune, "Departement_format_numerique": dep,
            "Adresse_forme_editoriale": "place Charles-de-Gaulle",
            "Typologie_de_la_protection": "classé MH;inscrit MH", "Format_abrege_du_siecle_de_construction": "19e s.",
            "coordonnees_au_format_WGS84": position}


def test_la_liste_d_une_commune(tmp_path, monkeypatch):
    outil = _outil()
    notices = [_notice("PA00088804", "Arc de Triomphe de l'Etoile", "arc de triomphe", "Paris 8e Arrondissement", "75",
                       "48.873780394850904,2.29504124772799"),
               _notice("PA1", "Immeuble", "immeuble", "Paris 8e Arrondissement", "75", "48.87,2.31"),
               _notice("PA2", "Sans position", "église", "Paris 8e Arrondissement", "75", ""),
               _notice("PA3", "Ailleurs", "église", "Gordes", "84", "43.91,5.20")]
    with open(tmp_path / "merimee.csv", "w", encoding="utf-8", newline="") as f:
        ecrivain = csv.DictWriter(f, fieldnames=notices[0].keys(), delimiter="|")
        ecrivain.writeheader()
        ecrivain.writerows(notices)
    monkeypatch.setattr(sys, "argv", ["liste_merimee.py", str(tmp_path), "--commune", "Paris 8e Arrondissement",
                                      "--sauf", "immeuble"])
    outil.main()
    with open(tmp_path / "paris-8e-arrondissement.csv", encoding="utf-8") as f:
        lignes = list(csv.DictReader(f))
    assert [l["reference"] for l in lignes] == ["PA00088804"]
    assert lignes[0]["adresse"] == "place Charles-de-Gaulle" and lignes[0]["protection"] == "classé MH" and lignes[0]["lat"] == "48.8737804" and lignes[0]["lon"] == "2.2950412"
