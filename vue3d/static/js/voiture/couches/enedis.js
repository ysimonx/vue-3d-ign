// Le réseau électrique d'Enedis autour de la voiture et le long de la route.

import * as THREE from 'three';
import { dessinerReseau, viderReseau } from '../../commun/reseau-electrique.js';
import { ALTI_NIVEAU_MIN } from '../../commun/tuiles.js';
import { PARAMS } from '../socle/parametres.js';
import { versLambert93, depuisLambert93 } from '../socle/lambert93.js';
import { ancres, ancrer } from '../socle/monde.js';
import { scene } from '../socle/rendu.js';
import { voiture } from '../socle/etat.js';
import { NIVEAU_PROCHE, preparerAltitudes, altitude } from '../sol/altitudes.js';
import { pointDuChemin } from '../route/graphe.js';

// L'open data d'Enedis (vue3d/enedis.py), par bloc de 1 km lu au serveur et
// gardé un mois, dessiné comme sur la page de la scène (commun/
// reseau-electrique.js) : câbles aériens tendus entre leurs supports,
// poteaux, postes ; les câbles enterrés n'y sont pas. ENEDIS_AUTOUR_M autour de la
// voiture et ENEDIS_DEVANT_M devant elle sur la route prévue, des tubes à
// quatre et cinq faces, et ce qui s'éloigne de plus de ENEDIS_OUBLI_M est
// oublié. Éteint par défaut : le bouton, ou `enedis=1`, l'allume, et le choix
// est retenu d'une visite à l'autre.
const ENEDIS_BLOC_M = 1000, ENEDIS_VERSION = 1;
const ENEDIS_AUTOUR_M = 600, ENEDIS_DEVANT_M = 1500, ENEDIS_OUBLI_M = 2500, ENEDIS_PARALLELE = 2;
// Le halo de la scène, vu de la rue, est trop large : moitié moins.
const ENEDIS_ALLURE = { coeur: 4, halo: 5, echelleHalo: 0.5 };
// Un bloc dessiné sur un relief grossier est redessiné quand le fin arrive.
const REDESSIN_MS = 3000;
const ENEDIS_CLE = 'vue3d-voiture-enedis';
let enedisActif = PARAMS.has('enedis') ? PARAMS.get('enedis') !== '0' : (() => {
    try { return localStorage.getItem(ENEDIS_CLE) === '1'; } catch (e) { return false; }
})();
const blocs = new Map();            // "bi/bj" → { bi, bj, etat, reessai, donnees, groupe, niveau, redessin }
const groupeEnedis = new THREE.Group();
groupeEnedis.visible = enedisActif;
scene.add(groupeEnedis);
let enVol = 0, dernier = -Infinity;

async function chargerBloc(b) {
    b.etat = 'charge';
    enVol++;
    try {
        const reponse = await fetch(`api/enedis-bloc?i=${b.bi}&j=${b.bj}&v=${ENEDIS_VERSION}`);
        if (reponse.status === 422) { b.etat = 'hors'; return; }
        if (!reponse.ok) {
            b.etat = 'erreur';
            b.reessai = performance.now() + (Number(reponse.headers.get('retry-after')) || 30) * 1000;
            return;
        }
        b.donnees = await reponse.json();
        b.etat = 'pret';
        b.cx = (b.bi + 0.5) * ENEDIS_BLOC_M; b.cy = (b.bj + 0.5) * ENEDIS_BLOC_M;
        b.groupe = new THREE.Group();
        ancrer(b.groupe, b.cx, b.cy, 0);
        groupeEnedis.add(b.groupe);
        const coins = [[0, 0], [1, 0], [0, 1], [1, 1]].map(([u, v]) =>
            depuisLambert93((b.bi + u) * ENEDIS_BLOC_M, (b.bj + v) * ENEDIS_BLOC_M));
        const lons = coins.map(p => p[0]), lats = coins.map(p => p[1]);
        preparerAltitudes(Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats), NIVEAU_PROCHE)
            .catch(() => { /* le relief plus grossier sert */ });
        dessinerBloc(b);
    } catch (e) {
        b.etat = 'erreur';
        b.reessai = performance.now() + 30000;
    } finally {
        enVol--;
    }
}

/** Le bloc sur le relief le plus fin déjà lu ; son niveau le plus grossier est retenu. */
function dessinerBloc(b) {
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
    dessinerReseau(b.groupe, b.donnees, place, ENEDIS_ALLURE);
    b.niveau = niveau;
    b.redessin = performance.now() + REDESSIN_MS;
}

const distanceBloc = (b, x, y) => Math.hypot(Math.max(b.bi * ENEDIS_BLOC_M - x, 0, x - (b.bi + 1) * ENEDIS_BLOC_M),
                                             Math.max(b.bj * ENEDIS_BLOC_M - y, 0, y - (b.bj + 1) * ENEDIS_BLOC_M));

export function majEnedis(maintenant) {
    if (!enedisActif || maintenant - dernier < 1000) return;
    dernier = maintenant;
    // Le bouton des bornes récrit les crédits : la mention revient ici.
    if (!elCredits.textContent.includes(CREDIT)) majBouton();
    const v = voiture;
    if (!v.vue && (!v.attendu || v.attendu.provisoire)) return;
    const x = v.vue ? v.x : v.attendu.x, y = v.vue ? v.y : v.attendu.y;
    const voulus = new Map();
    const vouloir = (bi, bj, d) => {
        const cle = `${bi}/${bj}`;
        if (!voulus.has(cle) || voulus.get(cle).d > d) voulus.set(cle, { bi, bj, d });
    };
    const M = ENEDIS_BLOC_M, R = ENEDIS_AUTOUR_M;
    for (let bi = Math.floor((x - R) / M); bi <= Math.floor((x + R) / M); bi++) {
        for (let bj = Math.floor((y - R) / M); bj <= Math.floor((y + R) / M); bj++) {
            const d = distanceBloc({ bi, bj }, x, y);
            if (d <= R) vouloir(bi, bj, d);
        }
    }
    const ch = v.chemin;
    if (ch && v.vue) {
        for (let d = v.dChemin; d <= Math.min(ch.longueur, v.dChemin + ENEDIS_DEVANT_M); d += 250) {
            const p = pointDuChemin(ch, d);
            vouloir(Math.floor(p.x / M), Math.floor(p.y / M), d - v.dChemin);
        }
    }
    for (const { bi, bj } of [...voulus.values()].sort((a, b) => a.d - b.d)) {
        const cle = `${bi}/${bj}`;
        let b = blocs.get(cle);
        if (!b) blocs.set(cle, b = { bi, bj, etat: 'attente', reessai: 0 });
        if (enVol >= ENEDIS_PARALLELE) break;
        if (b.etat === 'attente' || (b.etat === 'erreur' && maintenant >= b.reessai)) chargerBloc(b);
    }
    for (const [cle, b] of blocs) {
        if (b.etat === 'charge') continue;
        if (distanceBloc(b, x, y) > ENEDIS_OUBLI_M && !voulus.has(cle)) {
            if (b.groupe) {
                viderReseau(b.groupe);
                groupeEnedis.remove(b.groupe);
                ancres.delete(b.groupe);
            }
            blocs.delete(cle);
        } else if (b.groupe && b.niveau < NIVEAU_PROCHE && maintenant >= b.redessin) {
            dessinerBloc(b);
        }
    }
}

const bouton = document.getElementById('b-enedis');
const elCredits = document.getElementById('credits');
const CREDIT = ' · réseau électrique : open data Enedis';
function majBouton() {
    bouton.classList.toggle('on', enedisActif);
    elCredits.textContent = elCredits.textContent.replace(CREDIT, '') + (enedisActif ? CREDIT : '');
}
bouton.addEventListener('click', () => {
    enedisActif = !enedisActif;
    try { localStorage.setItem(ENEDIS_CLE, enedisActif ? '1' : '0'); } catch (e) { /* stockage refusé : le choix vit le temps de la page */ }
    groupeEnedis.visible = enedisActif;
    dernier = -Infinity;
    majBouton();
});
majBouton();
