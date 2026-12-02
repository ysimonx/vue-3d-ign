// Le dessin du réseau de distribution d'Enedis, que la page de la scène et la
// vue en voiture partagent : lignes aériennes tendues entre leurs supports,
// câbles enterrés en rubans de lumière au ras du sol, poteaux, postes de
// transformation coiffés d'un faisceau. Le courant y court en impulsions.
//
// Chaque page dit où est un point (`place`) : `plan(lon, lat)` -> [x, y] dans
// son repère plan, en mètres (est, nord), et `sol(x, y)` -> la hauteur du sol
// en Y de la scène, ou null là où elle n'en a pas. Le dessin est en
// (x, sol + h, -y).

import * as THREE from 'three';

// Enedis ne publie que des positions (vue3d/enedis.py) : ni hauteur de
// support, ni tension exacte. Les hauteurs sont donc des conventions, et la
// page le dit, sauf là où le LiDAR HD a recalé une ligne moyenne tension
// (`recalage.hauteurs`). Moyenne tension : les rares points du LiDAR HD qui
// accrochent les câbles d'une ligne de Fruges, en plein champ, sont à 9,5 m
// du sol en médiane (7 à 12,6 m, 23 points sur 1 670 m, mesuré le 2 décembre
// 2026) : attaches à 10,5 m, flèche de 3 % de la portée (celle de
// vue3d/enedis.py). Basse tension : le laser ne voit pas les câbles
// torsadés ; attache à 7,5 m sur un poteau, l'ordre des poteaux de 8 à 9 m
// des villages, et à 5,5 m sans poteau publié à moins de 2,5 m du sommet, le
// câble posé sur façade des rues de village (Puyloubier : la plupart des
// sommets longent un mur).
export const HTA = { attache: 10.5, fleche: 0.03, poteau: 11.5, ecart: 0.7 };
export const BT = { attache: 7.5, facade: 5.5, fleche: 0.02, poteau: 8.5 };
const POTEAU_PROCHE_M = 2.5;
// Les souterrains, au ras du sol : assez haut pour ne pas se perdre dans le
// maillage du terrain, assez bas pour qu'on lise « sous la rue ».
const SOUS_SOL_Y = 0.35;
const PAS_SOUTERRAIN_M = 4;
const SEGMENTS_PORTEE = 14;
// Couleurs et allure de chaque réseau : la moyenne tension en cyan
// électrique, la basse tension en ambre ; souterrains en violet.
export const STYLES = {
    hta_aerien: { couleur: 0x38e1ff, rayon: 0.13, halo: 1.6, vitesse: 26, periode: 70, nom: 'Ligne moyenne tension (HTA) aérienne' },
    bt_aerien: { couleur: 0xffb02e, rayon: 0.1, halo: 1.2, vitesse: 14, periode: 38, nom: 'Ligne basse tension (BT) aérienne' },
    hta_souterrain: { couleur: 0xd04dff, rayon: 0.35, halo: 3.0, vitesse: 22, periode: 90, nom: 'Câble moyenne tension (HTA) souterrain' },
    bt_souterrain: { couleur: 0x7b6cff, rayon: 0.25, halo: 2.2, vitesse: 12, periode: 45, nom: 'Câble basse tension (BT) souterrain' },
};
export const COULEUR_POSTE = 0xffe066;
const FAISCEAU_HAUT_M = 70;

// Une horloge pour toutes les impulsions : chaque matériau lit la même.
const temps = { value: 0 };
export function avancerHorloge(maintenant) { temps.value = maintenant / 1000; }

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
const MATERIAUX = Object.fromEntries(Object.entries(STYLES).map(([cle, s]) =>
    [cle, { coeur: materiauCable(s, false), halo: materiauCable(s, true) }]));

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
const GEO_POTEAU = {
    false: (() => { const g = new THREE.CylinderGeometry(0.12, 0.16, BT.poteau, 8); g.translate(0, BT.poteau / 2, 0); return g; })(),
    true: (() => { const g = new THREE.CylinderGeometry(0.16, 0.24, HTA.poteau, 8); g.translate(0, HTA.poteau / 2, 0); return g; })(),
};
const GEO_TETE = {
    false: (() => { const g = new THREE.SphereGeometry(0.25, 10, 8); g.translate(0, BT.poteau, 0); return g; })(),
    true: (() => { const g = new THREE.SphereGeometry(0.35, 10, 8); g.translate(0, HTA.poteau, 0); return g; })(),
};
const GEO_CABINE = (() => { const g = new THREE.BoxGeometry(2.6, 2.6, 2.6); g.translate(0, 1.3, 0); return g; })();
const GEO_FAISCEAU = (() => {
    const g = new THREE.CylinderGeometry(0.7, 1.4, FAISCEAU_HAUT_M, 16, 1, true);
    g.translate(0, FAISCEAU_HAUT_M / 2, 0);
    return g;
})();

/**
 * Un tube le long de chaque polyligne (tableaux de THREE.Vector3), en un seul
 * maillage, avec l'abscisse curviligne de chaque sommet pour les impulsions.
 */
function tubes(polylignes, rayon, cotes = 6) {
    const pos = [], nor = [], abs = [], idx = [];
    const t = new THREE.Vector3(), n = new THREE.Vector3(), b = new THREE.Vector3();
    const haut = new THREE.Vector3(0, 1, 0), est = new THREE.Vector3(1, 0, 0);
    for (const pts of polylignes) {
        let s = 0;
        const base = pos.length / 3;
        pts.forEach((p, i) => {
            if (i) s += p.distanceTo(pts[i - 1]);
            t.subVectors(pts[Math.min(i + 1, pts.length - 1)], pts[Math.max(i - 1, 0)]).normalize();
            n.crossVectors(t, Math.abs(t.y) > 0.95 ? est : haut).normalize();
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

/** Index des poteaux par maille de 5 m, pour trouver celui d'un sommet. */
function indexPoteaux(poteaux) {
    const grille = new Map();
    poteaux.forEach((p, i) => {
        const cle = `${Math.floor(p.x / 5)},${Math.floor(p.y / 5)}`;
        if (!grille.has(cle)) grille.set(cle, []);
        grille.get(cle).push({ x: p.x, y: p.y, i });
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

/** Les câbles des lignes aériennes, portée par portée ; note les poteaux qu'elles portent. */
function cablesAeriens(traces, hta, place, poteauDe, porteurs, hauteurs) {
    const cables = [];
    traces.forEach((trace, n) => {
        const sommets = trace.map(([lon, lat], k) => {
            const [x, y] = place.plan(lon, lat);
            const poteau = poteauDe(x, y);
            if (poteau) porteurs.set(poteau.i, Math.max(porteurs.get(poteau.i) || 0, hta ? 2 : 1));
            const mesuree = hauteurs && hauteurs[n] && hauteurs[n][k];
            const h = mesuree || (hta ? HTA.attache : (poteau ? BT.attache : BT.facade));
            return { x, y, h, sol: place.sol(x, y) };
        });
        // Les phases de la moyenne tension s'écartent sur la traverse.
        const phases = hta ? [-HTA.ecart, 0, HTA.ecart] : [0];
        for (let i = 0; i < sommets.length - 1; i++) {
            const A = sommets[i], B = sommets[i + 1];
            if (A.sol == null || B.sol == null) continue;
            const portee = Math.hypot(B.x - A.x, B.y - A.y);
            if (portee < 0.5) continue;
            const ux = (B.y - A.y) / portee, uy = -(B.x - A.x) / portee;   // perpendiculaire
            const fleche = Math.min((hta ? HTA.fleche : BT.fleche) * portee, Math.min(A.h, B.h) - 3);
            const ya = A.sol + A.h, yb = B.sol + B.h;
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
    });
    return cables;
}

/** Les câbles enterrés, échantillonnés tous les PAS_SOUTERRAIN_M au ras du sol. */
function cablesSouterrains(traces, place) {
    const cables = [];
    for (const trace of traces) {
        let courant = [];
        const fermer = () => { if (courant.length >= 2) cables.push(courant); courant = []; };
        const plan = trace.map(([lon, lat]) => place.plan(lon, lat));
        for (let i = 0; i < plan.length - 1; i++) {
            const [xa, ya] = plan[i], [xb, yb] = plan[i + 1];
            const n = Math.max(1, Math.ceil(Math.hypot(xb - xa, yb - ya) / PAS_SOUTERRAIN_M));
            for (let k = i ? 1 : 0; k <= n; k++) {
                const x = xa + (xb - xa) * k / n, y = ya + (yb - ya) * k / n;
                const sol = place.sol(x, y);
                if (sol == null) { fermer(); continue; }
                courant.push(new THREE.Vector3(x, sol + SOUS_SOL_Y, -y));
            }
        }
        fermer();
    }
    return cables;
}

/** Vide un groupe dessiné par dessinerReseau, géométries des câbles comprises. */
export function viderReseau(groupe) {
    for (const o of [...groupe.children]) {
        groupe.remove(o);
        if (o.userData.aJeter) o.geometry.dispose();
        if (o.isInstancedMesh) o.dispose();
    }
}

/**
 * Le réseau `reseau` ({ lignes, poteaux, postes, recalage? }) dessiné dans
 * `groupe`, vidé d'abord. Rend les maillages qui portent une infobulle
 * (`userData.infobulle`). `allure` : faces des tubes, cœur et halo, et
 * échelle du halo ; la voiture, vue de la rue, met moins des deux.
 */
export function dessinerReseau(groupe, reseau, place, allure = { coeur: 6, halo: 8, echelleHalo: 1 }) {
    viderReseau(groupe);
    const cibles = [];
    const poteaux = reseau.poteaux.map(([lon, lat]) => {
        const [x, y] = place.plan(lon, lat);
        return { x, y };
    });
    const poteauDe = indexPoteaux(poteaux);
    const porteurs = new Map();      // indice du poteau → 2 s'il porte de la HTA, 1 sinon
    const recalage = reseau.recalage;
    for (const [cle, style] of Object.entries(STYLES)) {
        const traces = reseau.lignes[cle] || [];
        if (!traces.length) continue;
        const souterrain = cle.endsWith('souterrain');
        const cables = souterrain ? cablesSouterrains(traces, place)
            : cablesAeriens(traces, cle.startsWith('hta'), place, poteauDe, porteurs,
                            cle === 'hta_aerien' && recalage ? recalage.hauteurs : null);
        if (!cables.length) continue;
        const coeur = new THREE.Mesh(tubes(cables, style.rayon, allure.coeur), MATERIAUX[cle].coeur);
        const halo = new THREE.Mesh(tubes(cables, style.halo * allure.echelleHalo, allure.halo), MATERIAUX[cle].halo);
        coeur.userData.aJeter = halo.userData.aJeter = true;
        halo.renderOrder = 2;
        const recale = cle === 'hta_aerien' && recalage && recalage.recalees
            ? `<br><i>${recalage.recalees} portée${recalage.recalees > 1 ? 's' : ''} sur ${recalage.portees} recalée`
              + `${recalage.recalees > 1 ? 's' : ''} sur les câbles vus par le LiDAR HD</i>` : '';
        coeur.userData.infobulle = `<b>${style.nom}</b><br>Réseau Enedis, tracé indicatif`
            + (souterrain ? '<br><i>enterré : dessiné au ras du sol</i>'
                : recale || '<br><i>hauteur conventionnelle : Enedis ne la publie pas</i>');
        groupe.add(coeur, halo);
        cibles.push(coeur);
    }
    // Les poteaux : ceux qui portent une ligne HTA prennent sa hauteur ; les
    // autres, celle de la basse tension.
    const m = new THREE.Matrix4();
    for (const hta of [false, true]) {
        const liste = poteaux.map((p, i) => ({ ...p, hta: porteurs.get(i) === 2 }))
            .filter(p => p.hta === hta && (p.sol = place.sol(p.x, p.y)) != null);
        if (!liste.length) continue;
        const futs = new THREE.InstancedMesh(GEO_POTEAU[hta], hta ? MAT_POTEAU_HTA : MAT_POTEAU, liste.length);
        const tetes = new THREE.InstancedMesh(GEO_TETE[hta], MAT_TETE, liste.length);
        liste.forEach((p, i) => {
            m.makeTranslation(p.x, p.sol - 0.3, -p.y);
            futs.setMatrixAt(i, m);
            tetes.setMatrixAt(i, m);
        });
        futs.computeBoundingSphere();
        tetes.computeBoundingSphere();
        futs.castShadow = true;
        futs.userData.infobulle = `<b>Poteau ${hta ? 'moyenne tension (HTA)' : 'basse tension (BT)'}</b><br>Réseau Enedis`
            + '<br><i>position publiée par Enedis ; hauteur conventionnelle</i>';
        groupe.add(futs, tetes);
        cibles.push(futs);
    }
    // Les postes HTA/BT : une cabine, et un faisceau qui se voit de loin.
    const postes = reseau.postes.map(([lon, lat]) => {
        const [x, y] = place.plan(lon, lat);
        return { x, y, sol: place.sol(x, y) };
    }).filter(p => p.sol != null);
    if (postes.length) {
        const cabines = new THREE.InstancedMesh(GEO_CABINE, MAT_POSTE, postes.length);
        const faisceaux = new THREE.InstancedMesh(GEO_FAISCEAU, MAT_FAISCEAU, postes.length);
        postes.forEach((p, i) => {
            m.makeTranslation(p.x, p.sol - 0.2, -p.y);
            cabines.setMatrixAt(i, m);
            faisceaux.setMatrixAt(i, m);
        });
        cabines.computeBoundingSphere();
        faisceaux.computeBoundingSphere();
        cabines.castShadow = true;
        faisceaux.renderOrder = 3;
        cabines.userData.infobulle = '<b>Poste de transformation HTA/BT</b><br>Réseau Enedis'
            + '<br><i>abaisse la moyenne tension (20 000 V) en basse tension (400 V)</i>';
        groupe.add(cabines, faisceaux);
        cibles.push(cabines);
    }
    // L'horloge des impulsions avance à chaque image où l'un d'eux est rendu.
    for (const o of groupe.children) o.onBeforeRender = () => avancerHorloge(performance.now());
    return cibles;
}
