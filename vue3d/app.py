"""Serveur de la vue 3D : l'application Flask et l'état du service.

Les routes sont rangées par page, chacune dans son blueprint :

    vue3d/routes/scene.py     /, /api/scene et les couches d'un point (ortho,
                              monuments, éoliennes, ouvrages, nuage, détections,
                              panneaux, DPE, DVF, bornes, Enedis), /api/avancement, /api/reconstruire,
                              /api/avis
    vue3d/routes/voiture.py   /voiture, ses carrés (/api/carre, /api/vegetation,
                              /api/vitesses, /api/signalisation), /api/bornes-bloc,
                              /api/signalement
    vue3d/routes/service.py   ce que les deux pages partagent : /api/tuile,
                              /api/sante

La première demande d'un point construit sa scène : une vingtaine à une
trentaine de secondes, que la page annonce. Les suivantes la lisent sur disque.
Avec `VUE3D_QUOTA`, une même adresse IP n'en fait construire qu'autant par
heure (429 au-delà), et pas plus de CARRES_PAR_HEURE carrés neufs ; derrière
un proxy, `VUE3D_PROXY` dit combien croire de `X-Forwarded-For`.
"""

import contextlib
import functools
import logging
import math
import os
import threading
import time

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from .bornes import BLOCS_PAR_HEURE, BlocsBornes, fetch_bornes
from .enedis import BLOC_JOURS as ENEDIS_BLOC_JOURS
from .enedis import BLOC_VERSION as ENEDIS_BLOC_VERSION
from .enedis import BLOCS_PAR_HEURE as ENEDIS_BLOCS_PAR_HEURE
from .enedis import enedis_du_bloc, fetch_enedis, fetch_reseau
from .enedis import verifier_bloc as verifier_bloc_enedis
from .carres import (CARRES_PAR_HEURE, VEGETATION_VERSION, CarreIndisponible, Carres, fetch_carre,
                     fetch_vegetation)
from .dpe import fetch_dpe
from .dvf import fetch_dvf
from .eoliennes import BlocsEoliennes
from .accidents import ListeAccidents
from .lignes import BLOC_JOURS as LIGNES_BLOC_JOURS
from .lignes import BLOC_VERSION as LIGNES_BLOC_VERSION
from .lignes import BLOCS_PAR_HEURE as LIGNES_BLOCS_PAR_HEURE
from .lignes import fetch_lignes, lignes_du_bloc
from .lignes import verifier_bloc as verifier_bloc_lignes
from .modeles3d import LecteurOverpass as LecteurModeles
from .modeles3d import Surcharges
from .monuments import BlocsMonuments, attente_overpass
from .nuage import fetch_nuage
from .osm_local import lecteur as lecteur_osm
from .ouvrages import fetch_ouvrages
from .panneaux import lecteur as lecteur_panneaux
from .roofer import lecteur as lecteur_roofer
from .routes import scene as routes_scene
from .routes import service as routes_service
from .routes import voiture as routes_voiture
from .scene import Cache
from .scene import construire as construire_scene
from .avis import AVIS_PAR_HEURE, Avis
from .signalements import SIGNALEMENTS_PAR_HEURE, Signalements
from .signalisation import SIGNALISATION_VERSION, BlocsSignaux, fetch_signalisation
from .signalisation import rectangle_bloc as rectangle_signaux
from .solaire import fetch_solaire
from .toits import autoriser_bassin
from .tuiles import TUILES_RELECTURES_PAR_HEURE, TUILES_RESERVEES_PAR_HEURE, Stock, fetch_tuile
from .vehicules import fetch_mer
from .vehicules import lecteur as lecteur_vehicules
from .vitesses import VITESSES_VERSION, BlocsOsm, fetch_vitesses
from .vitesses import rectangle_bloc as rectangle_voies

logging.basicConfig(level=os.environ.get("VUE3D_LOG", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s : %(message)s")

ICI = os.path.dirname(os.path.abspath(__file__))


def entier_env(nom):
    """La variable `nom`, entier positif ou nul ; 0 si elle est absente."""
    valeur = os.environ.get(nom, "").strip()
    try:
        n = int(valeur or 0)
    except ValueError:
        n = -1
    if n < 0:
        raise ValueError(f"{nom}={valeur!r} : attendu un entier positif ou nul.")
    return n


class Quota:
    """Scènes neuves construites pour une même adresse IP, sur une heure
    glissante. Une scène neuve coûte une trentaine de requêtes à la
    Géoplateforme (Cache.RECONSTRUIRE_APRES_S), qui limite l'adresse du
    serveur, pas celle du visiteur : sans quota, un seul visiteur qui
    enchaîne les lieux ferait attendre tous les autres. Une scène en cache ne
    coûte rien et n'est jamais comptée. Tenu en mémoire : un redémarrage du
    service le remet à zéro.

    Il compte des scènes, pas des requêtes : une page qui ouvre un lieu neuf
    demande en même temps la scène, l'orthophoto et les couches du même
    point, toutes avant que la scène n'existe."""

    FENETRE_S = 3600

    def __init__(self, par_heure, horloge=time.monotonic):
        self.par_heure = par_heure
        self.horloge = horloge
        self._scenes = {}           # adresse -> {clé de scène: instant où elle a été comptée}
        self._verrou = threading.Lock()
        self._balayage = horloge()

    def attente(self, adresse, cle, compter=True):
        """0 si la scène `cle` peut être construite pour `adresse` — elle est
        alors comptée, sauf `compter=False` ; sinon, les secondes avant
        qu'une place se libère."""
        maintenant = self.horloge()
        limite = maintenant - self.FENETRE_S
        with self._verrou:
            if self._balayage <= limite:
                # Une adresse muette depuis une heure ne garde rien en mémoire.
                for a in [a for a, s in self._scenes.items()
                          if not s or max(s.values()) <= limite]:
                    del self._scenes[a]
                self._balayage = maintenant
            scenes = self._scenes.setdefault(adresse, {})
            for c in [c for c, t in scenes.items() if t <= limite]:
                del scenes[c]
            if cle in scenes:
                return 0
            if len(scenes) >= self.par_heure:
                return math.ceil(min(scenes.values()) - limite)
            if compter:
                scenes[cle] = maintenant
            return 0


def creer_app(dossier_cache=None, construire=construire_scene, lire_monuments=None,
              lire_ouvrages=fetch_ouvrages, lire_vehicules=None, lire_panneaux=None,
              lire_nuage=fetch_nuage, lire_dpe=fetch_dpe, lire_dvf=fetch_dvf, lire_mer=fetch_mer,
              lire_tuile=fetch_tuile, quota=None, proxy=None, relectures=None, reserves=None,
              dossier_tuiles=None,
              lire_bornes=fetch_bornes, lire_carre=fetch_carre, quota_carres=None,
              lire_vegetation=fetch_vegetation, lire_vitesses=None, lire_signalisation=None,
              lire_solaire=fetch_solaire, osm=None, lire_eoliennes=None, lire_roofer=None,
              lire_modeles=None, dossier_modeles=None, lire_enedis=fetch_enedis,
              lire_reseau=fetch_reseau, lire_lignes=fetch_lignes, lire_accidents=None):
    """`construire`, `lire_monuments`, `lire_eoliennes`, `lire_ouvrages`, `lire_vehicules`,
    `lire_panneaux`, `lire_nuage`, `lire_dpe`, `lire_dvf`, `lire_mer`,
    `lire_bornes`, `lire_enedis`, `lire_reseau`, `lire_lignes` et `lire_solaire` sont injectables
    pour les tests, qui n'appellent ni l'IGN, ni Overpass, ni l'ADEME, ni
    data.gouv, ni PVGIS, et ne chargent aucun réseau ni registre. `lire_vehicules` :
    de `vehicules.lecteur()` ; None, le service n'a ni véhicules, ni piscines,
    ni navires.
    `lire_panneaux` : de `panneaux.lecteur()` ; None, pas de panneaux.
    `lire_accidents` : une liste des accidents (accidents.ListeAccidents) ;
    None, celle du dossier du cache, lue de data.gouv.fr à la première demande.
    `lire_roofer` : de `roofer.lecteur()` ; None, pas de toits de roofer.
    `osm` : de `osm_local.lecteur()`, à la place d'Overpass ; None, Overpass.
    `lire_eoliennes` : (emprise) -> réponse Overpass des éoliennes ; None : de
    la base `osm` si elle les a, sinon d'Overpass, par bloc gardé dans le cache.
    `lire_modeles` : (emprise) -> réponse Overpass des éléments `3dmr` ; None :
    de la base `osm`, aucun si elle ne les a pas, sinon d'Overpass, gardés une
    heure en mémoire (vue3d/modeles3d.py).
    `dossier_modeles` : le dossier des surcharges locales des modèles 3D
    (`3dmr-overrides.json` et ses `.glb`) ; None : de VUE3D_APERCUS, sinon
    aucune.
    `lire_tuile` : (couche, z, x, y) -> octets d'une tuile WMTS de l'IGN.
    `quota` : scènes neuves par heure et par adresse IP, 0 sans limite ;
    `proxy` : proxys devant le service, dont on croit `X-Forwarded-For`.
    None : de VUE3D_QUOTA et VUE3D_PROXY, 0 en leur absence.
    `relectures` : tuiles relues par heure et par adresse IP, 0 sans limite ;
    None : TUILES_RELECTURES_PAR_HEURE si le service a un quota de scènes.
    `reserves` : de même, les tuiles mises en réserve ;
    TUILES_RESERVEES_PAR_HEURE.
    `dossier_tuiles` : le stock des tuiles, ailleurs que dans le cache (un
    disque externe) ; il doit exister, le service ne le crée pas. None : de
    VUE3D_TUILES, sinon `tuiles` dans le dossier du cache.
    `lire_carre`, `lire_vegetation`, `lire_vitesses`, `lire_signalisation` :
    (i, j) -> dict d'un carré de la voiture, bâtiments et routes, arbres
    (vue3d/carres.py), limitations de vitesse (vue3d/vitesses.py) ou stops,
    cédez-le-passage et feux (vue3d/signalisation.py) ; None pour ces deux
    derniers : lus à Overpass, par bloc gardé dans le cache ;
    `quota_carres` : carrés neufs par heure et par adresse IP, 0 sans limite ;
    None : CARRES_PAR_HEURE si le service a un quota de scènes."""
    app = Flask(__name__, static_folder=os.path.join(ICI, "static"), static_url_path="/static")
    # Pas de redirection de « //api » vers « /api » : werkzeug la bâtissait sur
    # l'en-tête Host, en http (audit du 19 novembre 2026). Avant les routes :
    # une règle lit ce réglage quand elle est ajoutée.
    app.url_map.merge_slashes = False
    proxy = entier_env("VUE3D_PROXY") if proxy is None else proxy
    if proxy:
        # Sans cela, derrière Caddy, tous les visiteurs auraient l'adresse
        # 127.0.0.1, et un seul quota. Jamais sans proxy : un visiteur
        # changerait d'adresse à chaque requête en écrivant l'en-tête.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy)
    quota = entier_env("VUE3D_QUOTA") if quota is None else quota
    quota = Quota(quota) if quota else None
    if quota:
        app.logger.info("Quota : %d scènes neuves par heure et par adresse IP, %s",
                        quota.par_heure, f"lue dans X-Forwarded-For ({proxy} proxy)"
                        if proxy else "celle de la connexion (aucun proxy déclaré)")
    # Absolu : send_from_directory résout un chemin relatif depuis le dossier
    # de l'application, pas depuis le répertoire courant — avec
    # VUE3D_CACHE=./cache, l'orthophoto répondait 404.
    dossier = os.path.abspath(dossier_cache or os.environ.get("VUE3D_CACHE", "/tmp/vue3d-cache"))
    if lire_monuments is None:
        lire_monuments = osm.monuments if osm else BlocsMonuments(dossier)
    if lire_eoliennes is None:
        # Une base d'avant les éoliennes reste bonne pour le reste : elles se
        # lisent alors à Overpass, jusqu'à la base suivante.
        lire_eoliennes = osm.eoliennes if osm and osm.a_les_eoliennes else BlocsEoliennes(dossier)
    if lire_modeles is None:
        # Une base d'avant les modèles n'en montre aucun jusqu'à la suivante,
        # sans redémarrage (BaseOsm.modeles) : les demander à Overpass à chaque
        # visite referait de lui la source la plus lente de la prod.
        lire_modeles = osm.modeles if osm else LecteurModeles()
    cache = Cache(dossier, lire_monuments=lire_monuments, lire_eoliennes=lire_eoliennes,
                  lire_ouvrages=lire_ouvrages, lire_vehicules=lire_vehicules, lire_panneaux=lire_panneaux,
                  lire_nuage=lire_nuage, lire_dpe=lire_dpe, lire_dvf=lire_dvf,
                  lire_mer=lire_mer, lire_bornes=lire_bornes, lire_solaire=lire_solaire,
                  lire_roofer=lire_roofer, lire_enedis=lire_enedis)
    # Hors du dossier des versions de scène : une tuile ne dépend pas de
    # SCENE_VERSION. Sur un disque externe, le dossier n'est jamais créé ici
    # (tuiles.Stock, `creer`).
    dossier_tuiles = dossier_tuiles or os.environ.get("VUE3D_TUILES")
    if dossier_tuiles:
        stock = Stock(os.path.abspath(dossier_tuiles), lire=lire_tuile, creer=False)
        if not stock.disponible():
            app.logger.warning("Stock des tuiles %s absent : les tuiles ne sont pas gardées "
                               "tant qu'il manque", stock.dossier)
    else:
        stock = Stock(os.path.join(cache.dossier, "tuiles"), lire=lire_tuile)
    if relectures is None:
        relectures = TUILES_RELECTURES_PAR_HEURE if quota else 0
    quota_tuiles = Quota(relectures) if relectures else None
    if reserves is None:
        reserves = TUILES_RESERVEES_PAR_HEURE if quota else 0
    quota_reserve = Quota(reserves) if reserves else None
    # Pour les essais, qui attendent la réserve (Stock.attendre_reserve).
    app.extensions["vue3d_tuiles"] = stock
    carres = Carres(cache.dossier, lire=lire_carre)
    vegetations = Carres(cache.dossier, lire=lire_vegetation, couche="vegetation-",
                         version=VEGETATION_VERSION)
    # Sans Overpass, rien à attendre : une lecture de la base prend une
    # milliseconde, et neuf carrés demandés d'un coup n'ont plus à se refuser.
    attente = contextlib.nullcontext if osm else functools.partial(attente_overpass, CarreIndisponible)
    if lire_vitesses is None:
        blocs = BlocsOsm(cache.dossier, lire=osm and (lambda bi, bj: osm.voies(*rectangle_voies(bi, bj))))

        def lire_vitesses(i, j):
            return fetch_vitesses(i, j, blocs)
    vitesses = Carres(cache.dossier, lire=lire_vitesses, couche="vitesses-", version=VITESSES_VERSION,
                      attente=attente)
    if lire_signalisation is None:
        blocs_signaux = BlocsSignaux(cache.dossier,
                                     lire=osm and (lambda bi, bj: osm.signaux(*rectangle_signaux(bi, bj))))

        def lire_signalisation(i, j):
            return fetch_signalisation(i, j, blocs_signaux)
    signalisation = Carres(cache.dossier, lire=lire_signalisation, couche="signalisation-",
                           version=SIGNALISATION_VERSION, attente=attente)
    if quota_carres is None:
        quota_carres = CARRES_PAR_HEURE if quota else 0
    quota_carres = Quota(quota_carres) if quota_carres else None
    blocs_bornes = BlocsBornes(cache.dossier, lire=lire_bornes)
    quota_blocs = Quota(BLOCS_PAR_HEURE) if quota else None
    blocs_enedis = BlocsBornes(cache.dossier, lire=lire_reseau, sous_dossier=f"enedis-v{ENEDIS_BLOC_VERSION}",
                               du_bloc=enedis_du_bloc, verifier=verifier_bloc_enedis,
                               jours=ENEDIS_BLOC_JOURS, libelle="Réseau Enedis")
    quota_enedis = Quota(ENEDIS_BLOCS_PAR_HEURE) if quota else None
    blocs_lignes = BlocsBornes(cache.dossier, lire=lire_lignes, sous_dossier=f"lignes-v{LIGNES_BLOC_VERSION}",
                               du_bloc=lignes_du_bloc, verifier=verifier_bloc_lignes,
                               jours=LIGNES_BLOC_JOURS, libelle="Lignes à haute tension")
    quota_lignes = Quota(LIGNES_BLOCS_PAR_HEURE) if quota else None
    signalements = Signalements(os.path.join(cache.dossier, "signalements"))
    accidents = lire_accidents or ListeAccidents(os.path.join(cache.dossier, "accidents"))
    quota_signalements = Quota(SIGNALEMENTS_PAR_HEURE) if quota else None
    avis = Avis(os.path.join(cache.dossier, "avis"))
    quota_avis = Quota(AVIS_PAR_HEURE) if quota else None

    # Les aperçus des modèles avant publication, d'un disque externe que le
    # service ne crée jamais : absent, il n'y en a aucun. Pas VUE3D_MODELES :
    # c'est le dossier des réseaux des véhicules (vue3d/vehicules.py), et la
    # prod l'a ; le 30 novembre 2026, les deux se confondaient.
    dossier_modeles = dossier_modeles or os.environ.get("VUE3D_APERCUS")
    surcharges = Surcharges(os.path.abspath(dossier_modeles)) if dossier_modeles else None
    if surcharges:
        app.logger.info("Modèles 3D : surcharges locales de %s", surcharges.dossier)
        if not os.path.isdir(surcharges.dossier):
            app.logger.warning("Dossier des surcharges %s absent : aucune tant qu'il manque",
                               surcharges.dossier)
    app.register_blueprint(routes_scene.blueprint(cache, construire, quota, avis, quota_avis, lire_modeles,
                                                  surcharges))
    app.register_blueprint(routes_voiture.blueprint(
        carres, vegetations, vitesses, signalisation, quota_carres, blocs_bornes, quota_blocs,
        blocs_enedis, quota_enedis, blocs_lignes, quota_lignes,
        signalements, quota_signalements, accidents))
    app.register_blueprint(routes_service.blueprint(cache, stock, quota_tuiles, quota_reserve))
    return app


# Les toitures se calculent sur un bassin de processus (vue3d/toits.py), que
# le service autorise : gunicorn et flask gardent leur script principal, que
# chaque processus du bassin réexécute. Il naît dès maintenant, dans un fil à
# part, et non à la première scène, qui le trouve prêt. Sauf dans le
# processus qui surveille les fichiers sous `flask run --debug` : le
# rechargeur de werkzeug y importe aussi ce module, sans jamais y servir de
# scène, et un second bassin y naissait (22 processus au lieu de 11,
# constaté le 2 octobre 2026). Le processus qui sert porte WERKZEUG_RUN_MAIN.
autoriser_bassin(chauffer=not (os.environ.get("FLASK_DEBUG") == "1"
                               and "WERKZEUG_RUN_MAIN" not in os.environ))

# Le détecteur de VUE3D_VEHICULES, le registre de VUE3D_PANNEAUX et la base de VUE3D_OSM sont
# chargés ici, une fois : demandés sans leur réseau ou leur base, ils
# arrêtent le démarrage, avec la commande qui les produit. Sur deux lignes :
# une trace d'erreur sur la ligne commune laissait croire que les panneaux
# étaient en cause quand c'était le réseau des véhicules qui manquait.
lire_vehicules = lecteur_vehicules()
if lire_vehicules:
    # Une inférence à vide, à côté du démarrage : /api/sante en dit le
    # résultat (vehicules.Lecteur.essayer).
    threading.Thread(target=lire_vehicules.essayer, name="essai-detecteurs", daemon=True).start()
lire_panneaux = lecteur_panneaux()
osm = lecteur_osm()
# roofer, de VUE3D_ROOFER : rien n'est lancé avant la première demande.
lire_roofer = lecteur_roofer()
app = creer_app(lire_vehicules=lire_vehicules, lire_panneaux=lire_panneaux, osm=osm,
                lire_roofer=lire_roofer)
