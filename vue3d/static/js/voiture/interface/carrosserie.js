// La carrosserie de la maquette : un coupé galbé, sans effet de bord.
//
// L'ancienne berline était un profil de côté extrudé sur la largeur : des
// flancs plats et des arêtes droites, « vraiment moche », « Lego ». Celle-ci
// est faite de sections transversales (des superellipses, |z/w|^n + |u|^n = 1)
// dont la largeur, le haut et le bas suivent la longueur, puis lissées en un
// seul volume : capot plongeant, ailes gonflées au-dessus des roues, taille
// pincée entre elles, poupe tronquée en becquet, pavillon fuyant jusqu'au
// coffre. Repère de la maquette : x vers l'avant, y vers le haut, z sur la
// largeur, en mètres (4,58 × 1,90 × 1,25 m).

import * as THREE from 'three';

const PEINTURE = new THREE.Color(0xc81d25);
const NOIR = new THREE.Color(0x15171b);
const VITRE = new THREE.Color(0x1a2330);

// Une courbe lisse par des points clés [x, valeur] rangés par x : Hermite
// aux pentes en moyenne harmonique (Fritsch-Carlson), qui ne dépasse jamais
// les clés : une aile ne fait pas de bosse entre deux points.
function courbe(cles) {
    const n = cles.length;
    const d = [];
    for (let i = 0; i < n - 1; i++) d.push((cles[i + 1][1] - cles[i][1]) / (cles[i + 1][0] - cles[i][0]));
    const m = cles.map((_, i) => {
        if (i === 0) return d[0];
        if (i === n - 1) return d[n - 2];
        return d[i - 1] * d[i] <= 0 ? 0 : 2 / (1 / d[i - 1] + 1 / d[i]);
    });
    return x => {
        if (x <= cles[0][0]) return cles[0][1];
        if (x >= cles[n - 1][0]) return cles[n - 1][1];
        let i = 0;
        while (x > cles[i + 1][0]) i++;
        const h = cles[i + 1][0] - cles[i][0], t = (x - cles[i][0]) / h, t2 = t * t, t3 = t2 * t;
        return (2 * t3 - 3 * t2 + 1) * cles[i][1] + (t3 - 2 * t2 + t) * h * m[i]
             + (-2 * t3 + 3 * t2) * cles[i + 1][1] + (t3 - t2) * h * m[i + 1];
    };
}

// Un volume par sections : `section(x)` rend les points [y, z] d'un anneau,
// tous les anneaux du même nombre de points, parcourus du flanc droit (+z)
// vers le haut. Les deux bouts sont fermés en éventail sur leur centre.
function lofter(xs, section, couleur) {
    const pos = [], col = [], idx = [];
    let n = 0;
    for (const x of xs) {
        const anneau = section(x);
        n = anneau.length;
        for (const [y, z] of anneau) {
            pos.push(x, y, z);
            const c = couleur(x, y, z);
            col.push(c.r, c.g, c.b);
        }
    }
    for (let i = 0; i < xs.length - 1; i++) {
        for (let j = 0; j < n; j++) {
            const a = i * n + j, b = i * n + (j + 1) % n, c = a + n, e = b + n;
            idx.push(a, c, b, b, c, e);
        }
    }
    for (const [i, sens] of [[0, 1], [xs.length - 1, -1]]) {
        let y = 0, z = 0;
        for (let j = 0; j < n; j++) { y += pos[(i * n + j) * 3 + 1]; z += pos[(i * n + j) * 3 + 2]; }
        const centre = pos.length / 3;
        pos.push(xs[i], y / n, z / n);
        const c = couleur(xs[i], y / n, z / n);
        col.push(c.r, c.g, c.b);
        for (let j = 0; j < n; j++) {
            const a = i * n + j, b = i * n + (j + 1) % n;
            if (sens > 0) idx.push(centre, a, b); else idx.push(centre, b, a);
        }
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    geo.setIndex(idx);
    geo.computeVertexNormals();
    return geo;
}

const pas = (debut, fin, n) => Array.from({ length: n + 1 }, (_, i) => debut + (fin - debut) * i / n);
const puissance = (v, e) => Math.sign(v) * Math.abs(v) ** e;

// Les roues : rayon 0,33 m, empattement 2,70 m, voie 1,66 m.
const R_ROUE = 0.33, ESSIEUX = [1.38, -1.32], DEMI_VOIE = 0.83, LARGEUR_PNEU = 0.24;
const R_PASSAGE = 0.385;

// La caisse, de la poupe (x = −2,29) au nez (x = 2,29).
const LARGEUR = courbe([[-2.29, 0.55], [-2.24, 0.80], [-2.10, 0.90], [-1.32, 0.95], [-0.50, 0.905],
                        [0.50, 0.90], [1.38, 0.94], [1.90, 0.90], [2.15, 0.80], [2.26, 0.62], [2.29, 0.45]]);
const HAUT = courbe([[-2.29, 0.55], [-2.24, 0.80], [-2.12, 0.90], [-1.80, 0.90], [-1.20, 0.87],
                     [-0.30, 0.85], [0.80, 0.82], [1.40, 0.79], [1.90, 0.72], [2.15, 0.63],
                     [2.26, 0.52], [2.29, 0.42]]);
const BAS = courbe([[-2.29, 0.40], [-2.22, 0.30], [-2.00, 0.21], [1.95, 0.20], [2.20, 0.25], [2.29, 0.36]]);
// Les ailes, plus hautes que le capot sur les côtés seulement.
const AILES = courbe([[-2.20, 0.01], [-1.32, 0.06], [-0.60, 0.015], [0.60, 0.015], [1.38, 0.07], [2.10, 0.02]]);

function basCaisse(x) {
    let y = BAS(x);
    for (const e of ESSIEUX) {
        const dx = x - e;
        if (Math.abs(dx) < R_PASSAGE) y = Math.max(y, R_ROUE + Math.sqrt(R_PASSAGE ** 2 - dx * dx));
    }
    return Math.min(y, HAUT(x) - 0.07);
}
// Haut arrondi (exposant 4 : une épaule, pas un galet), bas presque plat (8).
const N_HAUT = 4, N_BAS = 8, POINTS = 48;
function sectionCaisse(x) {
    const w = LARGEUR(x), yb = basCaisse(x), yt = HAUT(x), aile = AILES(x);
    const yc = (yb + yt) / 2, h = (yt - yb) / 2;
    const anneau = [];
    for (let j = 0; j < POINTS; j++) {
        const t = 2 * Math.PI * j / POINTS, c = Math.cos(t), s = Math.sin(t);
        const n = s >= 0 ? N_HAUT : N_BAS;
        const z = w * puissance(c, 2 / n);
        let y = yc + h * puissance(s, 2 / n);
        if (s > 0) y += aile * (Math.abs(z) / w) ** 4;
        anneau.push([y, z]);
    }
    return anneau;
}
// La demi-largeur de la caisse à la hauteur y, sans les ailes.
function largeurCaisse(x, y) {
    const yb = basCaisse(x), yt = HAUT(x), u = Math.min(Math.abs((y - (yb + yt) / 2) / ((yt - yb) / 2)), 1);
    return LARGEUR(x) * (1 - u ** N_HAUT) ** (1 / N_HAUT);
}
function couleurCaisse(x, y) {
    if (y < 0.28) return NOIR;                        // bas de caisse
    if (x > 2.12 && y < 0.45) return NOIR;            // prise d'air
    if (x < -2.17 && y < 0.42) return NOIR;           // diffuseur
    return PEINTURE;
}

// La verrière : du pied du pare-brise (x = 0,95) à la fin du pavillon fuyant
// sur le coffre (x = −1,95), assise 5 cm sous le haut de la caisse.
const AVANT_VERRIERE = 0.95, ARRIERE_VERRIERE = -1.95;
const assise = x => HAUT(x) - 0.05;
const TOIT = courbe([[ARRIERE_VERRIERE, assise(ARRIERE_VERRIERE)], [-1.50, 1.00], [-0.90, 1.18], [-0.40, 1.25],
                     [0.05, 1.25], [0.50, 1.04], [AVANT_VERRIERE, assise(AVANT_VERRIERE)]]);
const RENTREE = 0.74;                                 // le haut des vitres, rentré vers le pavillon
function sectionVerriere(x) {
    const yb = assise(x), yt = Math.max(TOIT(x), yb + 0.002);
    const wb = 0.96 * largeurCaisse(x, yb), yc = (yb + yt) / 2, h = (yt - yb) / 2;
    const anneau = [];
    for (let j = 0; j < POINTS; j++) {
        const t = 2 * Math.PI * j / POINTS, c = Math.cos(t), s = Math.sin(t);
        const y = yc + h * puissance(s, 2 / 3);
        const montee = (y - yb) / (yt - yb || 1);
        anneau.push([y, wb * (1 - (1 - RENTREE) * montee) * puissance(c, 2 / 3)]);
    }
    return anneau;
}
// Le pavillon couleur de caisse : vue d'en haut, une voiture et non une
// vitre d'un seul tenant.
function couleurVerriere(x, y) {
    return x > -0.85 && x < 0.08 && y > TOIT(x) - 0.035 ? PEINTURE : VITRE;
}

const MAT_CAISSE = new THREE.MeshPhongMaterial({ vertexColors: true, shininess: 70, specular: 0x777777 });
const MAT_VERRIERE = new THREE.MeshPhongMaterial({ vertexColors: true, shininess: 110, specular: 0x9aa8b8 });
const MAT_PNEU = new THREE.MeshLambertMaterial({ color: 0x141518 });
const MAT_JANTE = new THREE.MeshPhongMaterial({ color: 0xb8bfc7, shininess: 80, specular: 0x888888 });
const MAT_MOYEU = new THREE.MeshLambertMaterial({ color: 0x2a2d33 });
const MAT_PHARES = new THREE.MeshBasicMaterial({ color: 0xf4fbff });
const MAT_FEUX = new THREE.MeshBasicMaterial({ color: 0xff2a2a });

function roue() {
    const r = new THREE.Group();
    const pneu = new THREE.CylinderGeometry(R_ROUE, R_ROUE, LARGEUR_PNEU, 28);
    pneu.rotateX(Math.PI / 2);
    r.add(new THREE.Mesh(pneu, MAT_PNEU));
    // Une jante à cinq branches, sur les deux faces (la roue sert des deux côtés).
    const fond = new THREE.CylinderGeometry(0.235, 0.235, LARGEUR_PNEU + 0.004, 28);
    fond.rotateX(Math.PI / 2);
    r.add(new THREE.Mesh(fond, MAT_MOYEU));
    const cercle = new THREE.TorusGeometry(0.215, 0.022, 6, 28);
    for (const z of [1, -1]) {
        const c = new THREE.Mesh(cercle, MAT_JANTE);
        c.position.z = z * (LARGEUR_PNEU / 2 + 0.004);
        r.add(c);
        for (let k = 0; k < 5; k++) {
            const branche = new THREE.Mesh(new THREE.BoxGeometry(0.2, 0.045, 0.02), MAT_JANTE);
            const a = k * 2 * Math.PI / 5;
            branche.position.set(0.1 * Math.cos(a), 0.1 * Math.sin(a), z * (LARGEUR_PNEU / 2 + 0.006));
            branche.rotation.z = a;
            r.add(branche);
        }
    }
    return r;
}

export function construireCarrosserie() {
    const groupe = new THREE.Group();
    groupe.add(new THREE.Mesh(lofter(pas(-2.29, 2.29, 184), sectionCaisse, couleurCaisse), MAT_CAISSE));
    groupe.add(new THREE.Mesh(lofter(pas(ARRIERE_VERRIERE, AVANT_VERRIERE, 100), sectionVerriere, couleurVerriere),
                              MAT_VERRIERE));
    // Le dessous, noir : ce qu'on voit au fond des passages de roue.
    const dessous = new THREE.Mesh(new THREE.BoxGeometry(3.9, 0.42, 1.6), MAT_PNEU);
    dessous.position.y = 0.4;
    groupe.add(dessous);
    for (const x of ESSIEUX) for (const z of [DEMI_VOIE, -DEMI_VOIE]) {
        const r = roue();
        r.position.set(x, R_ROUE, z);
        groupe.add(r);
    }
    // Phares en lames fines, fuyant vers les ailes ; feux en un bandeau
    // sur toute la poupe. Des boîtes enfoncées dans la caisse, d'un à trois
    // centimètres seulement dépassés : la surface avant passe à y = 0,58 par
    // x = 2,206 en z = 0,45 et x = 2,154 en z = 0,72 (pente 0,22) ; l'arrière,
    // à y = 0,79, par x = −2,244 au milieu et −2,224 en z = 0,65. Posés à
    // l'œil, ils sortaient du nez comme des crocs.
    for (const z of [1, -1]) {
        const phare = new THREE.Mesh(new THREE.BoxGeometry(0.06, 0.045, 0.36), MAT_PHARES);
        phare.position.set(2.17, 0.58, z * 0.59);
        phare.rotation.y = -z * 0.22;
        groupe.add(phare);
    }
    const feux = new THREE.Mesh(new THREE.BoxGeometry(0.06, 0.05, 1.30), MAT_FEUX);
    feux.position.set(-2.225, 0.79, 0);
    groupe.add(feux);
    return groupe;
}
