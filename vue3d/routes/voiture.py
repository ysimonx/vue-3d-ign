"""La vue en voiture et ce qu'elle lit le long de la route, sans scène.

    GET /voiture                   la page, qui suit la position ; `?lat=…&lon=…`
                                   pour son départ, `&simu=1` pour une conduite
                                   simulée
    GET /api/carre?i=…&j=…         un carré de 500 m de la grille Lambert-93 :
                                   bâtiments et routes BD TOPO
    GET /api/vegetation?i=…&j=…    les arbres du même carré, découpés sur le MNH
    GET /api/vitesses?i=…&j=…      les limitations de vitesse de ses tronçons :
                                   OpenStreetMap, sinon la règle générale
    GET /api/signalisation?i=…&j=… ses stops, cédez-le-passage et feux,
                                   d'OpenStreetMap, rattachés à ses tronçons
    GET /api/bornes-bloc?i=…&j=…   les bornes de recharge d'un bloc de 4 km,
                                   relues chaque semaine
    GET /api/enedis-bloc?i=…&j=…   le réseau Enedis d'un bloc de 1 km, relu
                                   chaque mois
    GET /api/lignes-bloc?i=…&j=…   les lignes à haute tension (RTE, BD TOPO)
                                   d'un bloc de 5 km, relues chaque trimestre
    GET /api/accidents-bloc?i=…&j=…  les accidents corporels des cinq dernières
                                   années (BAAC) d'un bloc de 2 km
    POST /api/signalement          le bouton ⚠ : sa capture et l'état du sol,
                                   gardés pour l'analyse
"""

import os
import secrets

import requests
from flask import Blueprint, current_app, jsonify, request, send_from_directory

from ..accidents import AccidentsIndisponibles
from ..accidents import BlocHorsEmprise as AccidentsHorsEmprise
from ..bornes import BlocHorsEmprise, verifier_bloc
from ..carres import CarreHorsEmprise, CarreIndisponible
from ..signalements import SIGNALEMENT_OCTETS_MAX, SignalementInvalide, SignalementsComplets
from .reponses import erreur, refus_intersite, servir_gzip


def blueprint(carres, vegetations, vitesses, signalisation, quota_carres, blocs_bornes, quota_blocs,
              blocs_enedis, quota_enedis, blocs_lignes, quota_lignes, signalements, quota_signalements,
              accidents):
    """Les routes de la voiture. `carres`, `vegetations`, `vitesses`,
    `signalisation` : les stocks de ses carrés (vue3d/carres.py), comptés
    ensemble par `quota_carres` ; `blocs_bornes` et `quota_blocs` : les blocs de bornes
    (vue3d/bornes.py) ; `blocs_enedis` et `quota_enedis` : ceux du réseau
    Enedis (vue3d/enedis.py) ; `blocs_lignes` et `quota_lignes` : ceux des
    lignes à haute tension (vue3d/lignes.py) ; `signalements` et `quota_signalements` : le bouton ⚠
    (vue3d/signalements.py) ; `accidents` : la liste des accidents corporels
    (vue3d/accidents.py). Un quota None ne limite rien."""
    bp = Blueprint("voiture", __name__)

    @bp.get("/voiture")
    def page():
        reponse = send_from_directory(current_app.static_folder, "voiture.html")
        reponse.headers["Cache-Control"] = "no-cache"
        return reponse

    @bp.get("/api/carre")
    def carre():
        """Un carré de la grille de la voiture (vue3d/carres.py), lu au
        besoin : bâtiments et routes BD TOPO."""
        return servir_carre(carres, "carre")

    @bp.get("/api/vegetation")
    def vegetation():
        """Les arbres d'un carré de la voiture, découpés comme ceux de la
        scène : une couche à part, plus lente que les bâtiments."""
        return servir_carre(vegetations, "vegetation")

    @bp.get("/api/vitesses")
    def limitations():
        """Les limitations de vitesse des tronçons d'un carré de la voiture :
        une couche à part, lue à Overpass par bloc de 2 km."""
        return servir_carre(vitesses, "vitesses")

    @bp.get("/api/signalisation")
    def panneaux():
        """Les stops, cédez-le-passage et feux des tronçons d'un carré de la
        voiture : une couche à part, lue à Overpass par bloc de 2 km."""
        return servir_carre(signalisation, "signalisation")

    @bp.get("/api/accidents-bloc")
    def accidents_bloc():
        """Les accidents corporels des cinq dernières années d'un bloc de 2 km
        de la grille Lambert-93 (vue3d/accidents.py) : la page y cherche les
        zones accidentogènes de sa route. Lus en mémoire : ni quota, ni
        service extérieur à l'appel."""
        try:
            bi, bj = int(request.args["i"]), int(request.args["j"])
        except (KeyError, ValueError):
            return erreur(400, "Paramètres i et j attendus : le bloc, en pas de 2 km Lambert-93.")
        try:
            charge = accidents.bloc(bi, bj)
        except AccidentsHorsEmprise as exc:
            return erreur(422, str(exc))
        except AccidentsIndisponibles as exc:
            reponse, code = erreur(503, f"Les accidents de data.gouv.fr ne sont pas encore lus ({exc}).")
            reponse.headers["Retry-After"] = "60"
            return reponse, code
        reponse = current_app.response_class(charge, mimetype="application/json")
        reponse.headers["Content-Encoding"] = "gzip"
        # Une année de plus chaque automne, sous la même adresse : un jour.
        reponse.headers["Cache-Control"] = "public, max-age=86400"
        return reponse

    def servir_carre(stock, couche):
        try:
            i, j = int(request.args["i"]), int(request.args["j"])
        except (KeyError, ValueError):
            return erreur(400, "Paramètres i et j attendus : le carré, en pas de 500 m Lambert-93.")
        try:
            if quota_carres and not stock.present(i, j):
                # Bâtiments et arbres d'un même carré comptent chacun.
                attente = quota_carres.attente(request.remote_addr, (couche, i, j))
                if attente:
                    current_app.logger.warning("Quota de %d carrés neufs par heure atteint pour %s",
                                               quota_carres.par_heure, request.remote_addr)
                    reponse, code = erreur(429, "Trop de carrés neufs pour ce visiteur.")
                    reponse.headers["Retry-After"] = str(attente)
                    return reponse, code
            chemin = stock.obtenir(i, j)
        except CarreHorsEmprise as exc:
            return erreur(422, str(exc))
        except CarreIndisponible as exc:
            current_app.logger.warning("Carré %d, %d (%s) indisponible : %s", i, j, couche, exc)
            reponse, code = erreur(503, f"Un service de l'IGN n'a pas répondu ({exc}).")
            reponse.headers["Retry-After"] = "10"
            return reponse, code
        reponse = servir_gzip(os.path.dirname(chemin), os.path.basename(chemin))
        # Jamais réécrit sous la même adresse (le dossier porte la version) :
        # gardé une semaine, sans revalidation, ce qui épargne une requête par
        # carré à chaque passage.
        reponse.headers["Cache-Control"] = "public, max-age=604800"
        return reponse

    @bp.get("/api/bornes-bloc")
    def bornes_bloc():
        """Les bornes de recharge d'un bloc de 4 km de la grille Lambert-93,
        pour la vue en voiture, qui n'a pas de scène (vue3d/bornes.py)."""
        try:
            bi, bj = int(request.args["i"]), int(request.args["j"])
        except (KeyError, ValueError):
            return erreur(400, "Paramètres i et j attendus : le bloc, en pas de 4 km Lambert-93.")
        try:
            verifier_bloc(bi, bj)
            if quota_blocs and not blocs_bornes.a_jour(bi, bj):
                attente = quota_blocs.attente(request.remote_addr, (bi, bj))
                if attente:
                    current_app.logger.warning("Quota de %d blocs de bornes par heure atteint pour %s",
                                               quota_blocs.par_heure, request.remote_addr)
                    reponse, code = erreur(429, "Trop de blocs de bornes neufs pour ce visiteur.")
                    reponse.headers["Retry-After"] = str(attente)
                    return reponse, code
            chemin = blocs_bornes.obtenir(bi, bj)
        except BlocHorsEmprise as exc:
            return erreur(422, str(exc))
        except requests.RequestException as exc:
            current_app.logger.warning("Bornes du bloc %d, %d illisibles : %s", bi, bj, exc)
            reponse, code = erreur(503, f"La base des bornes de recharge n'a pas répondu ({exc}).")
            reponse.headers["Retry-After"] = "30"
            return reponse, code
        reponse = servir_gzip(os.path.dirname(chemin), os.path.basename(chemin))
        # Relu chaque semaine sous la même adresse : un jour au navigateur.
        reponse.headers["Cache-Control"] = "public, max-age=86400"
        return reponse

    def servir_bloc(blocs, quota_blocs_neufs, km, nom, source):
        """Un bloc de `blocs` (vue3d/bornes.py, BlocsBornes), lu au besoin,
        compté par `quota_blocs_neufs` s'il est neuf ; `nom` et `source`
        pour les messages."""
        try:
            bi, bj = int(request.args["i"]), int(request.args["j"])
        except (KeyError, ValueError):
            return erreur(400, f"Paramètres i et j attendus : le bloc, en pas de {km} km Lambert-93.")
        try:
            blocs.verifier(bi, bj)
            if quota_blocs_neufs and not blocs.a_jour(bi, bj):
                attente = quota_blocs_neufs.attente(request.remote_addr, (bi, bj))
                if attente:
                    current_app.logger.warning("Quota de %d blocs %s par heure atteint pour %s",
                                               quota_blocs_neufs.par_heure, nom, request.remote_addr)
                    reponse, code = erreur(429, f"Trop de blocs {nom} neufs pour ce visiteur.")
                    reponse.headers["Retry-After"] = str(attente)
                    return reponse, code
            chemin = blocs.obtenir(bi, bj)
        except BlocHorsEmprise as exc:
            return erreur(422, str(exc))
        except requests.RequestException as exc:
            current_app.logger.warning("%s du bloc %d, %d illisible : %s", blocs.libelle, bi, bj, exc)
            reponse, code = erreur(503, f"{source} n'a pas répondu ({exc}).")
            reponse.headers["Retry-After"] = "30"
            return reponse, code
        reponse = servir_gzip(os.path.dirname(chemin), os.path.basename(chemin))
        # Relu chaque mois ou chaque trimestre sous la même adresse : un jour au navigateur.
        reponse.headers["Cache-Control"] = "public, max-age=86400"
        return reponse

    @bp.get("/api/enedis-bloc")
    def enedis_bloc():
        """Le réseau Enedis d'un bloc de 1 km de la grille Lambert-93, pour la
        vue en voiture (vue3d/enedis.py)."""
        return servir_bloc(blocs_enedis, quota_enedis, 1, "du réseau Enedis", "L'open data d'Enedis")

    @bp.get("/api/lignes-bloc")
    def lignes_bloc():
        """Les lignes à haute tension d'un bloc de 5 km de la grille
        Lambert-93, pour la vue en voiture (vue3d/lignes.py)."""
        return servir_bloc(blocs_lignes, quota_lignes, 5, "des lignes à haute tension", "La BD TOPO")

    @bp.post("/api/signalement")
    def signalement():
        """Le bouton ⚠ de la vue en voiture : une capture de l'écran et
        l'état du sol, gardés sur disque pour l'analyse
        (vue3d/signalements.py)."""
        refus = refus_intersite(json_attendu=True)
        if refus:
            return refus
        # Lu borné : un corps sans Content-Length serait lu jusqu'au bout.
        corps = request.stream.read(SIGNALEMENT_OCTETS_MAX + 1)
        if len(corps) > SIGNALEMENT_OCTETS_MAX:
            return erreur(413, f"Signalement de plus de {SIGNALEMENT_OCTETS_MAX // 1_000_000} Mo.")
        if quota_signalements and quota_signalements.attente(request.remote_addr, secrets.token_hex(8)):
            current_app.logger.warning("Quota de %d signalements par heure atteint pour %s",
                                       quota_signalements.par_heure, request.remote_addr)
            reponse, code = erreur(429, "Trop de signalements envoyés en une heure.")
            reponse.headers["Retry-After"] = "600"
            return reponse, code
        try:
            ident = signalements.enregistrer(corps, request.remote_addr,
                                             request.headers.get("User-Agent"))
        except SignalementInvalide as exc:
            return erreur(400, f"Signalement illisible : {exc}.")
        except SignalementsComplets:
            current_app.logger.warning("Signalements : %s pleins, rien d'écrit", signalements.dossier)
            return erreur(507, "Le serveur garde déjà assez de signalements à lire.")
        current_app.logger.info("Signalement %s reçu de %s", ident, request.remote_addr)
        reponse = jsonify({"id": ident})
        reponse.headers["Cache-Control"] = "no-store"
        return reponse, 201

    return bp
