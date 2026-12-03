// Les zones accidentogènes de la route prévue : là où les accidents
// corporels des cinq dernières années (BAAC, ONISR) se pressent sur la route.
// Aucun radar n'y entre : signaler leur emplacement à qui conduit est
// interdit (code de la route, R413-15, V) ; ces zones n'en disent rien.

import { voiture } from '../socle/etat.js';
import { CELLULE_M, grille, generationGraphe } from './graphe.js';

// Par bloc de 2 km de la grille Lambert-93 (/api/accidents-bloc,
// vue3d/accidents.py), autour de la voiture et devant elle.
const BLOC_M = 2000, AUTOUR_M = 1500, DEVANT_M = 2500, PAS_M = 500, OUBLI_M = 5000, PARALLELE = 2;
const blocs = new Map();               // "bi/bj" → { bi, bj, etat, reessai, accidents }
let enVol = 0, annees = null;

// Un accident se rattache aux tronçons du graphe à moins de ECART_MAX_M : le
// 3 décembre 2026, sur 4 500 accidents de cinq lieux, 0,5 à 3,4 m de la route
// BD TOPO en médiane, 95 % à moins de 11 m (Aix-en-Provence), 4 m (Paris 8e),
// 6 m (Lyon 3e). À un carrefour, à chacun de ses tronçons : un carrefour
// compte, comme dans la définition des « points noirs ».
const ECART_MAX_M = 15;
// Une zone : FENETRE_M de route, la longueur des « points noirs » du
// ministère chargé des Transports (850 m ou un carrefour, cinq ans, au moins
// dix accidents et dix victimes graves), avec au moins `accidents` accidents
// et `graves` victimes graves (tués, blessés hospitalisés) en cinq ans.
// Mesuré le 3 décembre 2026 sur 2021-2025 : hors agglomération, 4 et 4 font
// 524 zones sur les routes numérotées de métropole (600 km) ; dix et dix,
// 8 seulement, les points noirs ont été traités. En ville, 4 et 4 couvriraient
// 7 % des voies autour des Champs-Élysées, 6 % à Lyon 3e, 9,5 % autour du
// Prado à Marseille : 8 et 6 en couvrent 2,6, 1,5 et 7,5 %, rien à
// Aix-en-Provence ni entre Rousset et Trets. Une fenêtre est en ville quand la
// plupart de ses accidents y ont eu lieu (BAAC, `agg`).
const FENETRE_M = 850;
const SEUILS = { route: { accidents: 4, graves: 4 }, ville: { accidents: 8, graves: 6 } };
// Annoncée 10 s avant d'y entrer, et 200 m au moins ; la zone dure jusqu'à
// son dernier accident, et MARGE_M de part et d'autre.
const ANNONCE_S = 10, ANNONCE_MIN_M = 200, MARGE_M = 50;

const parArete = new Map();            // id du tronçon → [{ acc, s }]
let rattache = { generation: -1, x: 0, y: 0, blocs: 0, quand: -Infinity };
// Les accidents de la route déjà vus, à leur abscisse sur l'odomètre de la
// voiture : ceux qu'elle a passés comptent encore dans la fenêtre.
const vus = new Map();
let odo = 0, dernierePos = null, dernier = -Infinity;
let zone = null, numero = 0;

async function chargerBloc(b) {
    b.etat = 'charge';
    enVol++;
    try {
        const reponse = await fetch(`api/accidents-bloc?i=${b.bi}&j=${b.bj}`);
        if (reponse.status === 422) { b.etat = 'hors'; return; }
        if (!reponse.ok) {
            b.etat = 'erreur';
            b.reessai = performance.now() + (Number(reponse.headers.get('retry-after')) || 30) * 1000;
            return;
        }
        const donnees = await reponse.json();
        annees = donnees.annees;
        b.accidents = donnees.accidents.map(([x, y, an, agg, tues, hosp, legers]) => ({ x, y, an, agg, tues, hosp, legers }));
        b.etat = 'pret';
        rattache.blocs = -1;
    } catch (e) {
        b.etat = 'erreur';
        b.reessai = performance.now() + 30000;
    } finally {
        enVol--;
    }
}

function majBlocs(maintenant, v) {
    const voulus = new Map();
    const vouloir = (bi, bj, d) => {
        const cle = `${bi}/${bj}`;
        if (!voulus.has(cle) || voulus.get(cle).d > d) voulus.set(cle, { bi, bj, d });
    };
    for (let bi = Math.floor((v.x - AUTOUR_M) / BLOC_M); bi <= Math.floor((v.x + AUTOUR_M) / BLOC_M); bi++) {
        for (let bj = Math.floor((v.y - AUTOUR_M) / BLOC_M); bj <= Math.floor((v.y + AUTOUR_M) / BLOC_M); bj++) {
            vouloir(bi, bj, Math.hypot((bi + 0.5) * BLOC_M - v.x, (bj + 0.5) * BLOC_M - v.y));
        }
    }
    const ch = v.chemin;
    if (ch) {
        for (let k = 0; k < ch.xs.length; k++) {
            if (ch.cum[k] - v.dChemin > DEVANT_M) break;
            vouloir(Math.floor(ch.xs[k] / BLOC_M), Math.floor(ch.ys[k] / BLOC_M), ch.cum[k] - v.dChemin);
        }
    }
    for (const { bi, bj } of [...voulus.values()].sort((a, b) => a.d - b.d)) {
        const cle = `${bi}/${bj}`;
        let b = blocs.get(cle);
        if (!b) blocs.set(cle, b = { bi, bj, etat: 'attente', reessai: 0 });
        if (enVol >= PARALLELE) break;
        if (b.etat === 'attente' || (b.etat === 'erreur' && maintenant >= b.reessai)) chargerBloc(b);
    }
    for (const [cle, b] of blocs) {
        if (b.etat === 'charge' || voulus.has(cle)) continue;
        if (Math.hypot((b.bi + 0.5) * BLOC_M - v.x, (b.bj + 0.5) * BLOC_M - v.y) > OUBLI_M) {
            blocs.delete(cle);
            rattache.blocs = -1;
        }
    }
}

/**
 * Rattache aux tronçons du graphe les accidents à moins de RAYON_M de la
 * voiture, chacun à tous ceux qui passent à moins de ECART_MAX_M ; refait
 * quand le graphe change, que des blocs arrivent ou que la voiture s'éloigne.
 * RAYON_M couvre ce que lit majZone : la fenêtre et l'annonce devant, plus
 * REFAIRE_M. Le 3 décembre 2026, rue François-Ier (Paris 8e), sur 1 800 m :
 * 9 000 rattachements en 5 à 7 ms sur un Mac M4, une fois toutes les 2 s au
 * plus ; l'ordinateur d'une Tesla est plusieurs fois plus lent.
 */
const RAYON_M = 1300, REFAIRE_M = 300, REFAIRE_MS = 2000;
function rattacher(maintenant, v) {
    const change = rattache.generation !== generationGraphe || rattache.blocs !== blocs.size
        || Math.hypot(v.x - rattache.x, v.y - rattache.y) > REFAIRE_M;
    if (!change || maintenant - rattache.quand < REFAIRE_MS) return;
    rattache = { generation: generationGraphe, x: v.x, y: v.y, blocs: blocs.size, quand: maintenant };
    const debut = performance.now();
    parArete.clear();
    for (const b of blocs.values()) {
        if (b.etat !== 'pret') continue;
        for (const acc of b.accidents) {
            if (Math.abs(acc.x - v.x) > RAYON_M || Math.abs(acc.y - v.y) > RAYON_M) continue;
            const proches = new Map();       // tronçon → { d, s }
            for (let i = Math.floor((acc.x - ECART_MAX_M) / CELLULE_M); i <= Math.floor((acc.x + ECART_MAX_M) / CELLULE_M); i++) {
                for (let j = Math.floor((acc.y - ECART_MAX_M) / CELLULE_M); j <= Math.floor((acc.y + ECART_MAX_M) / CELLULE_M); j++) {
                    for (const { a, k } of grille.get(`${i},${j}`) || []) {
                        const x0 = a.pts[2 * k], y0 = a.pts[2 * k + 1], x1 = a.pts[2 * k + 2], y1 = a.pts[2 * k + 3];
                        const lx = x1 - x0, ly = y1 - y0, l2 = lx * lx + ly * ly || 1;
                        const u = Math.min(Math.max(((acc.x - x0) * lx + (acc.y - y0) * ly) / l2, 0), 1);
                        const d = Math.hypot(acc.x - x0 - lx * u, acc.y - y0 - ly * u);
                        if (d > ECART_MAX_M) continue;
                        const deja = proches.get(a);
                        if (!deja || d < deja.d) proches.set(a, { d, s: a.cum[k] + Math.sqrt(l2) * u });
                    }
                }
            }
            for (const [a, { s }] of proches) {
                if (!parArete.has(a.id)) parArete.set(a.id, []);
                parArete.get(a.id).push({ acc, s });
            }
        }
    }
    rattache.duree = performance.now() - debut;
}

/** Les portions de route où une fenêtre de FENETRE_M passe le seuil : [{ debut, fin }] sur l'odomètre, réunies. */
export function zonesDe(points) {
    const segments = [];
    let i = 0;
    for (let j = 0; j < points.length; j++) {
        while (points[j].pos - points[i].pos > FENETRE_M) i++;
        let graves = 0, ville = 0;
        for (let k = i; k <= j; k++) { graves += points[k].acc.tues + points[k].acc.hosp; ville += points[k].acc.agg; }
        const n = j - i + 1, seuil = 2 * ville > n ? SEUILS.ville : SEUILS.route;
        if (n < seuil.accidents || graves < seuil.graves) continue;
        const dernier = segments[segments.length - 1];
        if (dernier && points[i].pos <= dernier.fin) dernier.fin = Math.max(dernier.fin, points[j].pos);
        else segments.push({ debut: points[i].pos, fin: points[j].pos });
    }
    return segments;
}

function majZone(v) {
    const ch = v.chemin;
    if (dernierePos) {
        const d = Math.hypot(v.x - dernierePos.x, v.y - dernierePos.y);
        // Un saut (la position recalée de loin) : ce qui était derrière n'y est plus.
        if (d > 300) vus.clear(); else odo += d;
    }
    dernierePos = { x: v.x, y: v.y };
    if (!ch || v.horsRoute) { zone = null; return; }
    // Ce qui était devant se relit sur la route prévue, qui a pu changer ;
    // ce qui est passé reste tant qu'il tient dans la fenêtre.
    for (const [acc, pos] of vus) if (pos > odo || pos < odo - FENETRE_M) vus.delete(acc);
    const portee = FENETRE_M + Math.max(ANNONCE_MIN_M, v.v * ANNONCE_S);
    for (const p of ch.parcours) {
        if (p.debut - v.dChemin > portee) break;
        for (const { acc, s } of parArete.get(p.a.id) || []) {
            const d = p.debut + (p.sens > 0 ? s : p.a.L - s) - v.dChemin;
            if (d > portee || d < -FENETRE_M) continue;
            // Derrière la voiture sur son tronçon : au départ, il n'est pas encore vu.
            if (d < 0 && vus.has(acc)) continue;
            const pos = odo + d;
            if (!vus.has(acc) || vus.get(acc) > pos) vus.set(acc, pos);
        }
    }
    const points = [...vus].map(([acc, pos]) => ({ acc, pos })).sort((a, b) => a.pos - b.pos);
    const annonce = Math.max(ANNONCE_MIN_M, v.v * ANNONCE_S);
    const avant = zone;
    zone = null;
    for (const z of zonesDe(points)) {
        if (z.fin + MARGE_M < odo) continue;
        const d = z.debut - MARGE_M - odo;
        if (d > annonce) break;
        // Ce qu'on en dit : les accidents des FENETRE_M de route autour de la
        // voiture, ou des premiers de la zone qui vient ; le plus qu'on en a
        // compté depuis qu'elle est annoncée. Ce qui est devant suit la route
        // prévue, qui change d'un carrefour à l'autre : le compte du moment
        // sautait de 77 à 40 puis à 61 en six secondes sur les Champs-Élysées.
        const centre = d > 0 ? z.debut + FENETRE_M / 2 : odo;
        const ici = points.filter(p => Math.abs(p.pos - centre) <= FENETRE_M / 2 && p.pos >= z.debut - MARGE_M
                                       && p.pos <= z.fin + MARGE_M).map(p => p.acc);
        // Une zone garde son numéro tant qu'on y roule ou qu'on l'approche ;
        // une autre, devant, après elle, en prend un nouveau.
        const nouvelle = !avant || (avant.dedans && d > 0);
        if (nouvelle) numero++;
        zone = { numero, d: Math.max(d, 0), dedans: d <= 0, annees, longueur: FENETRE_M,
                 accidents: ici.length,
                 tues: ici.reduce((t, a) => t + a.tues, 0),
                 hospitalises: ici.reduce((t, a) => t + a.hosp, 0) };
        if (!nouvelle && avant.accidents > zone.accidents) {
            zone = { ...zone, accidents: avant.accidents, tues: avant.tues, hospitalises: avant.hospitalises };
        }
        break;
    }
}

/**
 * La zone accidentogène où roule la voiture, ou la prochaine sur la route
 * prévue : { numero, d (m, 0 dedans), dedans, annees: [première, dernière],
 * et sur les `longueur` m de route qui en comptent le plus depuis son
 * annonce : accidents, tues, hospitalises } ; null sans zone proche.
 */
export function zoneAccidents() {
    return zone;
}

export function majAccidents(maintenant) {
    if (maintenant - dernier < 250) return;
    dernier = maintenant;
    const v = voiture;
    if (!v.vue) return;
    majBlocs(maintenant, v);
    rattacher(maintenant, v);
    majZone(v);
}

export const etatAccidents = { blocs, parArete, vus, get zone() { return zone; }, get odo() { return odo; },
                               get dureeRattachement() { return rattache.duree; } };
