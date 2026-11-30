"""La liste des monuments historiques d'une commune ou d'un département, tirée
de la base Mérimée du ministère de la Culture (Licence Ouverte 2.0), pour
outils/monuments_a_refaire.mjs.

    python outils/liste_merimee.py /Volumes/backup4to/vue3d-modeles/merimee --commune "Paris 8e Arrondissement"
    python outils/liste_merimee.py /Volumes/backup4to/vue3d-modeles/merimee --departement 13 --sauf immeuble,maison

Le fichier national (100 Mo, 46 785 notices le 30 novembre 2026) est téléchargé
dans le dossier s'il n'y est pas, puis relu. Ses coordonnées tombent sur
l'édifice : 0,5 m du centre de l'emprise OSM de l'Arc de Triomphe, 0,6 m de
celui de la tour Eiffel. Les notices sans coordonnées sont écartées et comptées.

Écrit `<dossier>/<commune ou département>.csv` : référence, titre, dénomination,
adresse, commune, protection, siècle, lat, lon.
"""

import argparse
import csv
import os
import re
import sys
import unicodedata

import requests

URL = "https://ministere-culture.s3.sbg.io.cloud.ovh.net/POP/merimee.csv"
NOM = "merimee.csv"
COLONNES = ("reference", "titre", "denomination", "adresse", "commune", "protection", "siecle", "lat", "lon")


def telecharger(dossier):
    chemin = os.path.join(dossier, NOM)
    if not os.path.exists(chemin):
        os.makedirs(dossier, exist_ok=True)
        print(f"Téléchargement de {URL}…", flush=True)
        with requests.get(URL, headers={"User-Agent": "vue-3d-ign"}, stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(chemin + ".part", "wb") as f:
                for bloc in r.iter_content(1 << 20):
                    f.write(bloc)
        os.replace(chemin + ".part", chemin)
    return chemin


def notices(chemin):
    csv.field_size_limit(sys.maxsize)
    with open(chemin, encoding="utf-8", newline="") as f:
        yield from csv.DictReader(f, delimiter="|")


def nom_de_fichier(texte):
    simple = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", simple).strip("-")


def main():
    analyse = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    analyse.add_argument("dossier", help="où garder merimee.csv et écrire la liste")
    quoi = analyse.add_mutually_exclusive_group(required=True)
    quoi.add_argument("--commune", help="« Paris 8e Arrondissement », « Gordes »… (Commune_forme_index)")
    quoi.add_argument("--departement", help="« 75 », « 13 », « 2A »…")
    analyse.add_argument("--sauf", default="", help="dénominations écartées, séparées par des virgules")
    args = analyse.parse_args()

    sauf = {d.strip() for d in args.sauf.split(",") if d.strip()}
    gardees, sans_position = [], 0
    for n in notices(telecharger(args.dossier)):
        if args.commune and n["Commune_forme_index"] != args.commune:
            continue
        if args.departement and n["Departement_format_numerique"] != args.departement:
            continue
        denominations = {d.strip() for d in n["Denomination_de_l_edifice"].split(";")}
        if sauf and denominations <= sauf:
            continue
        position = n["coordonnees_au_format_WGS84"]
        if not position:
            sans_position += 1
            continue
        lat, lon = (float(v) for v in position.split(","))
        gardees.append({"reference": n["Reference"], "titre": n["Titre_editorial_de_la_notice"],
                        "denomination": n["Denomination_de_l_edifice"], "adresse": n["Adresse_forme_editoriale"],
                        "commune": n["Commune_forme_index"],
                        "protection": n["Typologie_de_la_protection"].split(";")[0],
                        "siecle": n["Format_abrege_du_siecle_de_construction"],
                        "lat": f"{lat:.7f}", "lon": f"{lon:.7f}"})
    sortie = os.path.join(args.dossier, f"{nom_de_fichier(args.commune or 'departement-' + args.departement)}.csv")
    with open(sortie, "w", encoding="utf-8", newline="") as f:
        ecrivain = csv.DictWriter(f, fieldnames=COLONNES)
        ecrivain.writeheader()
        ecrivain.writerows(gardees)
    print(f"{len(gardees)} monuments dans {sortie} ({sans_position} sans coordonnées, écartés)")


if __name__ == "__main__":
    main()
