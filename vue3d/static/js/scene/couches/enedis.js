// Le réseau de distribution d'Enedis, lu au clic : lignes aériennes tendues
// entre leurs supports, lignes souterraines en rubans de lumière au ras du sol,
// poteaux, postes de transformation coiffés d'un faisceau. Le courant y court
// en impulsions, du poste vers les rues.

import * as THREE from 'three';
import { URL_ENEDIS } from '../socle/reseau.js';
import { toLocal, toLonLat } from '../socle/projection.js';
import { terrain, reliefRegle, ySol } from '../terrain/etat.js';
import { scene } from '../socle/rendu.js';
import { ajouterCiblesSurvol, majCiblesSurvol } from '../interface/survol.js';
import { citerSource, majCredits } from '../interface/credits.js';
import { poserSurLeRelief } from '../terrain/relief.js';
import { dateLongue, lireALaDemande } from './foncier.js';

// Enedis ne publie que des positions (vue3d/enedis.py) : ni hauteur de
// support, ni tension exacte. Les hauteurs sont donc des conventions, et la
// page le dit. Moyenne tension : les rares points du LiDAR HD qui accrochent
// les câbles d'une ligne de Fruges, en plein champ, sont à 9,5 m du sol en
// médiane (7 à 12,6 m, 23 points sur 1 670 m, mesuré le 2 décembre 2026) :
// attaches à 10,5 m, flèche de 3 % de la portée. Basse tension : le laser
// ne voit pas les câbles torsadés ; attache à 7,5 m sur un poteau, l'ordre
// des poteaux de 8 à 9 m des villages, et à 5,5 m sans poteau publié à moins
// de 2,5 m du sommet, le câble posé sur façade des rues de village
// (Puyloubier : la plupart des sommets longent un mur).
const HTA = { attache: 10.5, fleche: 0.03, poteau: 11.5, ecart: 0.7 };
const BT = { attache: 7.5, facade: 5.5, fleche: 0.02, poteau: 8.5 };
const POTEAU_PROCHE_M = 2.5;
// Les souterrains, au ras du sol : assez haut pour ne pas se perdre dans le
// maillage du terrain, assez bas pour qu'on lise « sous la rue ».
const SOUS_SOL_Y = 0.35;
const PAS_SOUTERRAIN_M = 4;
const SEGMENTS_PORTEE = 14;
// Couleurs et allure de chaque réseau : la moyenne tension en cyan
// électrique, la basse tension en ambre ; souterrains plus sombres.
const STYLES = {
    hta_aerien: { couleur: 0x38e1ff, rayon: 0.13, halo: 1.6, vitesse: 26, periode: 70, nom: 'Ligne moyenne tension (HTA) aérienne' },
    bt_aerien: { couleur: 0xffb02e, rayon: 0.1, halo: 1.2, vitesse: 14, periode: 38, nom: 'Ligne basse tension (BT) aérienne' },
    hta_souterrain: { couleur: 0xd04dff, rayon: 0.35, halo: 3.0, vitesse: 22, periode: 90, nom: 'Câble moyenne tension (HTA) souterrain' },
    bt_souterrain: { couleur: 0x7b6cff, rayon: 0.25, halo: 2.2, vitesse: 12, periode: 45, nom: 'Câble basse tension (BT) souterrain' },
};
const COULEUR_POSTE = 0xffe066;
const FAISCEAU_HAUT_M = 70;

let RESEAU = null;               // { lu_le, lignes, poteaux, postes, nombres }
let enedisActif = false;
const groupeEnedis = new THREE.Group();
groupeEnedis.visible = false;
scene.add(groupeEnedis);
const cibles = [];
ajouterCiblesSurvol(() => groupeEnedis.visible ? cibles : []);
citerSource('enedis', () => enedisActif);
poserSurLeRelief({ construire: () => { if (RESEAU) construireEnedis(); },
                   placer: () => { if (RESEAU && groupeEnedis.children.length) construireEnedis(); } });

// Une horloge pour toutes les impulsions : chaque matériau lit la même.
const temps = { value: 0 };

/** Matériau d'un câble : sa couleur, plus vive au passage de l'impulsion. */
function materiauCable(style, halo) {
    return new THREE.ShaderMaterial({
        uniforms: {
            uTemps: temps, uCouleur: { value: new THREE.Color(style.couleur) },
            uVitesse: { value: style.vitesse }, uPeriode: { value: style.periode },
        },
        vertexShader: `
            attribute float abscisse;
            varying float vS;
            varying vec3 vNormale, vVue;
            void main() {
                vS = abscisse;
                vec4 p = modelViewMatrix * vec4(position, 1.0);
                vNormale = normalize(normalMatrix * normal);
                vVue = normalize(-p.xyz);
                gl_Position = projectionMatrix * p;
            }`,
        fragmentShader: `
            uniform float uTemps, uVitesse, uPeriode;
            uniform vec3 uCouleur;
            varying float vS;
            varying vec3 vNormale, vVue;
            void main() {
                // Une impulsion par période : une tête vive, une traîne qui s'éteint.
                float p = fract((vS - uTemps * uVitesse) / uPeriode);
                float impulsion = pow(1.0 - p, 10.0) + 0.25 * pow(1.0 - p, 3.0);
                ${halo
                    ? `float bord = abs(dot(vNormale, vVue));
                       float a = (0.10 + 0.6 * impulsion) * pow(bord, 1.6);
                       gl_FragColor = vec4(uCouleur * (0.6 + 1.6 * impulsion), a);`
                    : `gl_FragColor = vec4(uCouleur * (0.55 + 2.2 * impulsion), 1.0);`}
                #include <colorspace_fragment>
            }`,
        transparent: halo, depthWrite: !halo,
        blending: halo ? THREE.AdditiveBlending : THREE.NormalBlending,
    });
}

/**
 * Un tube le long de chaque polyligne (tableaux de THREE.Vector3), en un seul
 * maillage, avec l'abscisse curviligne de chaque sommet pour les impulsions.
 */
function tubes(polylignes, rayon, cotes = 6) {
    const pos = [], nor = [], abs = [], idx = [];
    const t = new THREE.Vector3(), n = new THREE.Vector3(), b = new THREE.Vector3(), haut = new THREE.Vector3(0, 1, 0);
    for (const pts of polylignes) {
        let s = 0;
        const base = pos.length / 3;
        pts.forEach((p, i) => {
            if (i) s += p.distanceTo(pts[i - 1]);
            t.subVectors(pts[Math.min(i + 1, pts.length - 1)], pts[Math.max(i - 1, 0)]).normalize();
            n.crossVectors(t, Math.abs(t.y) > 0.95 ? new THREE.Vector3(1, 0, 0) : haut).normalize();
            b.crossVectors(t, n);
            for (let k = 0; k < cotes; k++) {
                const a = 2 * Math.PI * k / cotes, c = Math.cos(a), si = Math.sin(a);
                const nx = n.x * c + b.x * si, ny = n.y * c + b.y * si, nz = n.z * c + b.z * si;
                pos.push(p.x + rayon * nx, p.y + rayon * ny, p.z + rayon * nz);
                nor.push(nx, ny, nz);
                abs.push(s);
            }
        });
        for (let i = 0; i < pts.length - 1; i++) {
            for (let k = 0; k < cotes; k++) {
                const a = base + i * cotes + k, bb = base + i * cotes + (k + 1) % cotes;
                idx.push(a, a + cotes, bb, bb, a + cotes, bb + cotes);
            }
        }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    g.setAttribute('normal', new THREE.Float32BufferAttribute(nor, 3));
    g.setAttribute('abscisse', new THREE.Float32BufferAttribute(abs, 1));
    g.setIndex(idx);
    g.computeBoundingSphere();
    return g;
}

const dansLeTerrain = (lon, lat) => terrain && terrain.alt(lon, lat) != null;
const versScene = (x, y, h, lon, lat) => new THREE.Vector3(x, ySol(lon, lat) + h, -y);

/** Index des poteaux par maille de 5 m, pour trouver celui d'un sommet. */
function indexPoteaux(poteaux) {
    const grille = new Map();
    poteaux.forEach(([lon, lat], i) => {
        const [x, y] = toLocal(lon, lat);
        const cle = `${Math.floor(x / 5)},${Math.floor(y / 5)}`;
        if (!grille.has(cle)) grille.set(cle, []);
        grille.get(cle).push({ x, y, i });
    });
    return (x, y) => {
        let meilleur = null;
        for (let di = -1; di <= 1; di++) for (let dj = -1; dj <= 1; dj++) {
            for (const p of grille.get(`${Math.floor(x / 5) + di},${Math.floor(y / 5) + dj}`) || []) {
                const d = Math.hypot(p.x - x, p.y - y);
                if (d <= POTEAU_PROCHE_M && (!meilleur || d < meilleur.d)) meilleur = { ...p, d };
            }
        }
        return meilleur;
    };
}

/** Les câbles d'une ligne aérienne, portée par portée, et les poteaux qu'elle porte. */
function cablesAeriens(traces, hta, poteauDe, porteurs) {
    const cables = [];
    for (const trace of traces) {
        const sommets = trace.map(([lon, lat]) => {
            const [x, y] = toLocal(lon, lat);
            const poteau = poteauDe(x, y);
            if (poteau) porteurs.set(poteau.i, Math.max(porteurs.get(poteau.i) || 0, hta ? 2 : 1));
            const h = hta ? HTA.attache : (poteau ? BT.attache : BT.facade);
            return { x, y, h, lon, lat, dedans: dansLeTerrain(lon, lat) };
        });
        // Les phases de la moyenne tension s'écartent sur la traverse.
        const phases = hta ? [-HTA.ecart, 0, HTA.ecart] : [0];
        for (let i = 0; i < sommets.length - 1; i++) {
            const A = sommets[i], B = sommets[i + 1];
            if (!A.dedans || !B.dedans) continue;
            const portee = Math.hypot(B.x - A.x, B.y - A.y);
            if (portee < 0.5) continue;
            const ux = (B.y - A.y) / portee, uy = -(B.x - A.x) / portee;   // perpendiculaire
            const fleche = Math.min((hta ? HTA.fleche : BT.fleche) * portee, Math.min(A.h, B.h) - 3);
            const ya = ySol(A.lon, A.lat) + A.h, yb = ySol(B.lon, B.lat) + B.h;
            for (const e of phases) {
                const pts = [];
                for (let k = 0; k <= SEGMENTS_PORTEE; k++) {
                    const t = k / SEGMENTS_PORTEE;
                    pts.push(new THREE.Vector3(A.x + (B.x - A.x) * t + e * ux,
                                               ya + (yb - ya) * t - 4 * fleche * t * (1 - t),
                                               -(A.y + (B.y - A.y) * t + e * uy)));
                }
                cables.push(pts);
            }
        }
    }
    return cables;
}

/** Un câble souterrain, échantillonné tous les PAS_SOUTERRAIN_M au ras du sol. */
function cablesSouterrains(traces) {
    const cables = [];
    for (const trace of traces) {
        let courant = [];
        const fermer = () => { if (courant.length >= 2) cables.push(courant); courant = []; };
        for (let i = 0; i < trace.length - 1; i++) {
            const [xa, ya] = toLocal(...trace[i]), [xb, yb] = toLocal(...trace[i + 1]);
            const n = Math.max(1, Math.ceil(Math.hypot(xb - xa, yb - ya) / PAS_SOUTERRAIN_M));
            for (let k = i ? 1 : 0; k <= n; k++) {
                const x = xa + (xb - xa) * k / n, y = ya + (yb - ya) * k / n;
                const [lon, lat] = toLonLat(x, y);
                if (!dansLeTerrain(lon, lat)) { fermer(); continue; }
                courant.push(versScene(x, y, SOUS_SOL_Y, lon, lat));
            }
        }
        fermer();
    }
    return cables;
}

function viderGroupe() {
    for (const o of [...groupeEnedis.children]) {
        groupeEnedis.remove(o);
        o.geometry?.dispose();
    }
    cibles.length = 0;
}

const MAT_POTEAU = new THREE.MeshStandardMaterial({ color: 0x5b4a3a, roughness: 0.85 });
const MAT_POTEAU_HTA = new THREE.MeshStandardMaterial({ color: 0x8a8f96, roughness: 0.6, metalness: 0.3 });
const MAT_TETE = new THREE.MeshBasicMaterial({ color: 0xfff3c4 });
const MAT_POSTE = new THREE.MeshStandardMaterial({ color: 0xe8e1cf, roughness: 0.7, emissive: 0x3a2f00 });
const MAT_FAISCEAU = new THREE.ShaderMaterial({
    uniforms: { uTemps: temps, uCouleur: { value: new THREE.Color(COULEUR_POSTE) } },
    vertexShader: `
        varying float vH;
        void main() { vH = uv.y; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `
        uniform float uTemps; uniform vec3 uCouleur; varying float vH;
        void main() {
            // Un faisceau qui pâlit en montant, parcouru d'anneaux qui s'élèvent.
            float anneaux = pow(0.5 + 0.5 * sin(vH * 40.0 - uTemps * 6.0), 8.0);
            float a = (1.0 - vH) * (1.0 - vH) * (0.08 + 0.3 * anneaux);
            gl_FragColor = vec4(uCouleur * (0.7 + anneaux), a);
            #include <colorspace_fragment>
        }`,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide,
});

function construireEnedis() {
    if (!RESEAU || !reliefRegle) return;
    viderGroupe();
    const poteauDe = indexPoteaux(RESEAU.poteaux);
    const porteurs = new Map();      // indice du poteau → 2 s'il porte de la HTA, 1 sinon
    for (const [cle, style] of Object.entries(STYLES)) {
        const traces = RESEAU.lignes[cle] || [];
        if (!traces.length) continue;
        const souterrain = cle.endsWith('souterrain');
        const cables = souterrain ? cablesSouterrains(traces) : cablesAeriens(traces, cle.startsWith('hta'), poteauDe, porteurs);
        if (!cables.length) continue;
        const coeur = new THREE.Mesh(tubes(cables, style.rayon), materiauCable(style, false));
        const halo = new THREE.Mesh(tubes(cables, style.halo, 8), materiauCable(style, true));
        halo.renderOrder = 2;
        coeur.userData.infobulle = `<b>${style.nom}</b><br>Réseau Enedis, tracé indicatif`
            + (souterrain ? '<br><i>enterré : dessiné au ras du sol</i>' : '<br><i>hauteur conventionnelle : Enedis ne la publie pas</i>');
        groupeEnedis.add(coeur, halo);
        cibles.push(coeur);
    }
    // Les poteaux : ceux que portent une ligne prennent sa hauteur ; les autres,
    // celle de la basse tension.
    const poteaux = RESEAU.poteaux.map(([lon, lat], i) => ({ lon, lat, hta: porteurs.get(i) === 2 }))
        .filter(p => dansLeTerrain(p.lon, p.lat));
    for (const hta of [false, true]) {
        const liste = poteaux.filter(p => p.hta === hta);
        if (!liste.length) continue;
        const h = hta ? HTA.poteau : BT.poteau;
        const fut = new THREE.CylinderGeometry(hta ? 0.16 : 0.12, hta ? 0.24 : 0.16, h, 8);
        fut.translate(0, h / 2, 0);
        const tete = new THREE.SphereGeometry(hta ? 0.35 : 0.25, 10, 8);
        tete.translate(0, h, 0);
        const futs = new THREE.InstancedMesh(fut, hta ? MAT_POTEAU_HTA : MAT_POTEAU, liste.length);
        const tetes = new THREE.InstancedMesh(tete, MAT_TETE, liste.length);
        const m = new THREE.Matrix4();
        liste.forEach((p, i) => {
            const [x, y] = toLocal(p.lon, p.lat);
            m.makeTranslation(x, ySol(p.lon, p.lat) - 0.3, -y);
            futs.setMatrixAt(i, m);
            tetes.setMatrixAt(i, m);
        });
        futs.castShadow = true;
        futs.userData.infobulle = `<b>Poteau ${hta ? 'moyenne tension (HTA)' : 'basse tension (BT)'}</b><br>Réseau Enedis`
            + '<br><i>position publiée par Enedis ; hauteur conventionnelle</i>';
        groupeEnedis.add(futs, tetes);
        cibles.push(futs);
    }
    // Les postes HTA/BT : une cabine, et un faisceau qui se voit de loin.
    const postes = RESEAU.postes.filter(([lon, lat]) => dansLeTerrain(lon, lat));
    if (postes.length) {
        const cabine = new THREE.BoxGeometry(2.6, 2.6, 2.6);
        cabine.translate(0, 1.3, 0);
        const faisceau = new THREE.CylinderGeometry(0.7, 1.4, FAISCEAU_HAUT_M, 16, 1, true);
        faisceau.translate(0, FAISCEAU_HAUT_M / 2, 0);
        const cabines = new THREE.InstancedMesh(cabine, MAT_POSTE, postes.length);
        const faisceaux = new THREE.InstancedMesh(faisceau, MAT_FAISCEAU, postes.length);
        const m = new THREE.Matrix4();
        postes.forEach(([lon, lat], i) => {
            const [x, y] = toLocal(lon, lat);
            m.makeTranslation(x, ySol(lon, lat) - 0.2, -y);
            cabines.setMatrixAt(i, m);
            faisceaux.setMatrixAt(i, m);
        });
        cabines.castShadow = true;
        faisceaux.renderOrder = 3;
        cabines.userData.infobulle = '<b>Poste de transformation HTA/BT</b><br>Réseau Enedis'
            + '<br><i>abaisse la moyenne tension (20 000 V) en basse tension (400 V)</i>';
        groupeEnedis.add(cabines, faisceaux);
        cibles.push(cabines);
    }
    // L'horloge des impulsions avance à chaque image rendue.
    const premier = groupeEnedis.children[0];
    if (premier) premier.onBeforeRender = () => { temps.value = performance.now() / 1000; };
    majCiblesSurvol();
}

const km = m => (m / 1000).toLocaleString('fr-FR', { maximumFractionDigits: 1 });
/** Longueur d'un ensemble de tracés, en mètres. */
function longueur(traces) {
    let l = 0;
    for (const t of traces || []) {
        for (let i = 0; i < t.length - 1; i++) {
            const [xa, ya] = toLocal(...t[i]), [xb, yb] = toLocal(...t[i + 1]);
            l += Math.hypot(xb - xa, yb - ya);
        }
    }
    return l;
}

function resumerEnedis() {
    const pastille = c => `<i class="pastille-borne" style="background:#${c.toString(16).padStart(6, '0')}"></i>`;
    const stat = (libelle, valeur) => `<div class="stat"><span>${libelle}</span><b>${valeur}</b></div>`;
    const lignes = Object.entries(STYLES).map(([cle, s]) => {
        const l = longueur(RESEAU.lignes[cle]);
        return l ? stat(pastille(s.couleur) + s.nom.replace(/^Ligne |^Câble /, ''), `${km(l)} km`) : '';
    }).join('');
    const vide = !lignes && !RESEAU.poteaux.length && !RESEAU.postes.length;
    document.getElementById('enedis-resume').innerHTML = vide
        ? '<div class="note">Aucun ouvrage Enedis publié dans l\'emprise.</div>'
        : lignes + stat('poteaux', RESEAU.poteaux.length.toLocaleString('fr-FR'))
          + stat(pastille(COULEUR_POSTE) + 'postes de transformation', RESEAU.postes.length.toLocaleString('fr-FR'));
    document.getElementById('enedis-note').innerHTML =
        `Open data d'Enedis, lu le ${dateLongue(RESEAU.lu_le)} ; « Reconstruire la scène » le relit. `
        + 'Tracés indicatifs selon Enedis, sans hauteur ni tension exacte : supports et câbles sont dessinés à des '
        + 'hauteurs conventionnelles, les câbles enterrés au ras du sol. Ne remplace pas une déclaration DT-DICT. '
        + '<a href="https://opendata.enedis.fr/" target="_blank" rel="noopener">opendata.enedis.fr</a>, '
        + 'Licence Ouverte 2.0 ; poteaux sous ODbL.';
}

// La lumière du réseau se lit mieux la nuit : le bouton règle l'heure par
// son curseur, comme la main de l'utilisateur, sans toucher au soleil.
document.getElementById('enedis-nuit').addEventListener('click', () => {
    const heure = document.getElementById('heure');
    heure.value = '21';
    heure.dispatchEvent(new Event('input'));
});

document.getElementById('t-enedis').addEventListener('click', async e => {
    const bouton = e.currentTarget;
    if (!RESEAU) {
        if (bouton.dataset.lecture) return;
        bouton.dataset.lecture = '1';
        const couche = await lireALaDemande('Données Enedis', 'de l\'open data d\'Enedis', URL_ENEDIS);
        delete bouton.dataset.lecture;
        if (!couche) return;
        RESEAU = couche;
        construireEnedis();
        resumerEnedis();
    }
    enedisActif = !enedisActif;
    bouton.classList.toggle('on', enedisActif);
    groupeEnedis.visible = enedisActif;
    document.getElementById('sec-enedis').hidden = !enedisActif;
    majCiblesSurvol();
    majCredits();
});
