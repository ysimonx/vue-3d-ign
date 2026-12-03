// Le réseau électrique autour de la voiture et le long de la route : celui
// d'Enedis, et les lignes à haute tension de RTE.

import * as THREE from 'three';
import { dessinerReseau, dessinerTransport, viderReseau } from '../../commun/reseau-electrique.js';
import { ALTI_NIVEAU_MIN } from '../../commun/tuiles.js';
import { PARAMS } from '../socle/parametres.js';
import { versLambert93, depuisLambert93 } from '../socle/lambert93.js';
import { ancres, ancrer } from '../socle/monde.js';
import { scene } from '../socle/rendu.js';
import { voiture } from '../socle/etat.js';
import { NIVEAU_PROCHE, preparerAltitudes, altitude } from '../sol/altitudes.js';
import { pointDuChemin } from '../route/graphe.js';

// Deux familles de blocs de la grille Lambert-93, lus au serveur et gardés,
// dessinées comme sur la page de la scène (commun/reseau-electrique.js) :
//
// - l'open data d'Enedis (vue3d/enedis.py), par bloc de 1 km gardé un mois :
//   câbles aériens tendus entre leurs supports, poteaux, postes ; les câbles
//   enterrés n'y sont pas ;
// - les lignes à haute tension de la BD TOPO (vue3d/lignes.py), par bloc de
//   5 km gardé trois mois : un pylône de 35 m se voit de loin.
//
// Chacune `autour` de la voiture et `devant` elle sur la route prévue ; ce
// qui s'éloigne de plus de `oubli` est oublié. Éteint par défaut : le
// bouton, ou `enedis=1`, l'allume, et le choix est retenu d'une visite à
// l'autre.
const FAMILLES = [
    { url: 'api/enedis-bloc', version: 1, taille: 1000, autour: 600, devant: 1500, oubli: 2500, pas: 250,
      dessiner: (groupe, donnees, place) => dessinerReseau(groupe, donnees, place, ALLURE) },
    { url: 'api/lignes-bloc', version: 1, taille: 5000, autour: 3000, devant: 6000, oubli: 9000, pas: 1000,
      dessiner: (groupe, donnees, place) => dessinerTransport(groupe, donnees.lignes, place, ALLURE) },
];
const PARALLELE = 2;
// Le halo de la scène, vu de la rue, est trop large : moitié moins.
const ALLURE = { coeur: 4, halo: 5, echelleHalo: 0.5 };
// Un bloc dessiné sur un relief grossier est redessiné quand le fin arrive.
const REDESSIN_MS = 3000;
// Au-delà, le relief le plus fin n'est pas demandé pour un bloc : un niveau
// 11, quatre fois plus grossier, suffit au pied d'un pylône vu de loin, et
// les tuiles fines restent au sol de la route (ALTI_CACHE).
const PROCHE_M = 1600, NIVEAU_LOIN = NIVEAU_PROCHE - 2;
const CLE = 'vue3d-voiture-enedis';
let actif = PARAMS.has('enedis') ? PARAMS.get('enedis') !== '0' : (() => {
    try { return localStorage.getItem(CLE) === '1'; } catch (e) { return false; }
})();
const groupeReseau = new THREE.Group();
groupeReseau.visible = actif;
scene.add(groupeReseau);
for (const f of FAMILLES) {
    f.blocs = new Map();            // "bi/bj" → { bi, bj, etat, reessai, donnees, groupe, niveau, voulu, redessin }
    f.enVol = 0;
}
let dernier = -Infinity;

/** Prépare le relief du bloc au niveau voulu ; le plus grossier déjà lu sert en attendant. */
function preparerRelief(f, b) {
    const coins = [[0, 0], [1, 0], [0, 1], [1, 1]].map(([u, v]) =>
        depuisLambert93((b.bi + u) * f.taille, (b.bj + v) * f.taille));
    const lons = coins.map(p => p[0]), lats = coins.map(p => p[1]);
    preparerAltitudes(Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats), b.voulu)
        .catch(() => { /* le relief plus grossier sert */ });
}

async function chargerBloc(f, b) {
    b.etat = 'charge';
    f.enVol++;
    try {
        const reponse = await fetch(`${f.url}?i=${b.bi}&j=${b.bj}&v=${f.version}`);
        if (reponse.status === 422) { b.etat = 'hors'; return; }
        if (!reponse.ok) {
            b.etat = 'erreur';
            b.reessai = performance.now() + (Number(reponse.headers.get('retry-after')) || 30) * 1000;
            return;
        }
        b.donnees = await reponse.json();
        b.etat = 'pret';
        b.cx = (b.bi + 0.5) * f.taille; b.cy = (b.bj + 0.5) * f.taille;
        b.groupe = new THREE.Group();
        ancrer(b.groupe, b.cx, b.cy, 0);
        groupeReseau.add(b.groupe);
        preparerRelief(f, b);
        dessinerBloc(f, b);
    } catch (e) {
        b.etat = 'erreur';
        b.reessai = performance.now() + 30000;
    } finally {
        f.enVol--;
    }
}

/** Le bloc sur le relief le plus fin déjà lu ; son niveau le plus grossier est retenu. */
function dessinerBloc(f, b) {
    let niveau = NIVEAU_PROCHE;
    const place = {
        plan: (lon, lat) => {
            const [x, y] = versLambert93(lon, lat);
            return [x - b.cx, y - b.cy];
        },
        sol: (x, y) => {
            const [lon, lat] = depuisLambert93(x + b.cx, y + b.cy);
            for (let n = NIVEAU_PROCHE; n >= ALTI_NIVEAU_MIN; n--) {
                const a = altitude(lon, lat, n);
                if (Number.isFinite(a)) { niveau = Math.min(niveau, n); return a; }
            }
            niveau = -1;
            return null;
        },
    };
    f.dessiner(b.groupe, b.donnees, place);
    b.niveau = niveau;
    b.redessin = performance.now() + REDESSIN_MS;
}

const distanceBloc = (f, b, x, y) => Math.hypot(Math.max(b.bi * f.taille - x, 0, x - (b.bi + 1) * f.taille),
                                                Math.max(b.bj * f.taille - y, 0, y - (b.bj + 1) * f.taille));

function majFamille(f, maintenant, x, y) {
    const voulus = new Map();
    const vouloir = (bi, bj, d) => {
        const cle = `${bi}/${bj}`;
        if (!voulus.has(cle) || voulus.get(cle).d > d) voulus.set(cle, { bi, bj, d });
    };
    const M = f.taille, R = f.autour;
    for (let bi = Math.floor((x - R) / M); bi <= Math.floor((x + R) / M); bi++) {
        for (let bj = Math.floor((y - R) / M); bj <= Math.floor((y + R) / M); bj++) {
            const d = distanceBloc(f, { bi, bj }, x, y);
            if (d <= R) vouloir(bi, bj, d);
        }
    }
    const v = voiture, ch = v.chemin;
    if (ch && v.vue) {
        for (let d = v.dChemin; d <= Math.min(ch.longueur, v.dChemin + f.devant); d += f.pas) {
            const p = pointDuChemin(ch, d);
            vouloir(Math.floor(p.x / M), Math.floor(p.y / M), d - v.dChemin);
        }
    }
    for (const { bi, bj, d } of [...voulus.values()].sort((a, b) => a.d - b.d)) {
        const cle = `${bi}/${bj}`;
        let b = f.blocs.get(cle);
        if (!b) f.blocs.set(cle, b = { bi, bj, etat: 'attente', reessai: 0, voulu: d <= PROCHE_M ? NIVEAU_PROCHE : NIVEAU_LOIN });
        if (f.enVol >= PARALLELE) break;
        if (b.etat === 'attente' || (b.etat === 'erreur' && maintenant >= b.reessai)) chargerBloc(f, b);
    }
    for (const [cle, b] of f.blocs) {
        if (b.etat === 'charge') continue;
        const d = distanceBloc(f, b, x, y);
        if (d > f.oubli && !voulus.has(cle)) {
            if (b.groupe) {
                viderReseau(b.groupe);
                groupeReseau.remove(b.groupe);
                ancres.delete(b.groupe);
            }
            f.blocs.delete(cle);
        } else if (b.groupe) {
            // Le relief voulu monte quand la voiture approche.
            const voulu = d <= PROCHE_M ? NIVEAU_PROCHE : NIVEAU_LOIN;
            if (voulu > b.voulu) { b.voulu = voulu; preparerRelief(f, b); }
            if (b.niveau < b.voulu && maintenant >= b.redessin) dessinerBloc(f, b);
        }
    }
}

export function majReseau(maintenant) {
    if (!actif || maintenant - dernier < 1000) return;
    dernier = maintenant;
    // Le bouton des bornes récrit les crédits : la mention revient ici.
    if (!elCredits.textContent.includes(CREDIT)) majBouton();
    const v = voiture;
    if (!v.vue && (!v.attendu || v.attendu.provisoire)) return;
    const x = v.vue ? v.x : v.attendu.x, y = v.vue ? v.y : v.attendu.y;
    for (const f of FAMILLES) majFamille(f, maintenant, x, y);
}

const bouton = document.getElementById('b-enedis');
const elCredits = document.getElementById('credits');
const CREDIT = ' · réseau électrique : open data Enedis, BD TOPO (RTE)';
function majBouton() {
    bouton.classList.toggle('on', actif);
    elCredits.textContent = elCredits.textContent.replace(CREDIT, '') + (actif ? CREDIT : '');
}
bouton.addEventListener('click', () => {
    actif = !actif;
    try { localStorage.setItem(CLE, actif ? '1' : '0'); } catch (e) { /* stockage refusé : le choix vit le temps de la page */ }
    groupeReseau.visible = actif;
    dernier = -Infinity;
    majBouton();
});
majBouton();
