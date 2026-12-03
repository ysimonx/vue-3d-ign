// Les radars fixes, lus au clic.

import * as THREE from 'three';
import { URL_RADARS } from '../socle/reseau.js';
import { echapper } from '../socle/chargement.js';
import { toLocal } from '../socle/projection.js';
import { reliefRegle, ySol } from '../terrain/etat.js';
import { scene } from '../socle/rendu.js';
import { ajouterCiblesSurvol, majCiblesSurvol } from '../interface/survol.js';
import { citerSource, majCredits } from '../interface/credits.js';
import { poserSurLeRelief } from '../terrain/relief.js';
import { dateFr, dateLongue, lireALaDemande } from './foncier.js';

// La liste du ministère de l'Intérieur (vue3d/radars.py), lue au clic, comme
// les bornes : ici seulement, jamais dans la vue en voiture, où montrer un
// radar en ferait un avertisseur (R413-15 du code de la route). Un poteau au
// sol et, en haut, une pastille de taille constante à l'écran : la vitesse
// contrôlée en panneau de limitation, sinon le feu rouge ou le passage à
// niveau. La liste ne dit ni la route ni le sens. Une position donnée à
// trois décimales (± 56 m, un radar sur quatorze) a son incertitude en
// disque au sol, et le poteau au centre.
const RADAR_MAT = 5, RADAR_PASTILLE = 0.05, RADAR_DISQUE_MIN_M = 10;
const ROUGE = '#c8102e';
let LISTE = null;                 // { source, page, publie, lu_le, radars }
let radarsActif = false;
let radarsPoses = null;           // { poteaux, pastilles, disques }
const groupeRadars = new THREE.Group();
groupeRadars.visible = false;
scene.add(groupeRadars);
ajouterCiblesSurvol(() => groupeRadars.visible ? groupeRadars.children : []);
citerSource('radars', () => radarsActif);
poserSurLeRelief({ construire: construireRadars, placer: () => { if (radarsPoses) placerRadars(); } });
const MAT_POTEAU = new THREE.MeshStandardMaterial({ color: 0x6b7280, roughness: 0.5, metalness: 0.3 });
const MAT_DISQUE = new THREE.MeshBasicMaterial({ color: 0xc8102e, transparent: true, opacity: 0.18, depthWrite: false,
                                                 side: THREE.DoubleSide });

const materiaux = new Map();
/** La pastille d'un radar : sa vitesse en panneau rond, sinon le sigle de ce qu'il contrôle. */
function materiauPastille(r) {
    const cle = r.vma != null && r.type !== 'ETFR' && r.type !== 'ETPN' ? `v${r.vma}` : r.type;
    if (!materiaux.has(cle)) {
        const c = document.createElement('canvas');
        c.width = c.height = 64;
        const g = c.getContext('2d');
        g.beginPath();
        g.arc(32, 32, 27, 0, 2 * Math.PI);
        g.fillStyle = '#ffffff';
        g.fill();
        g.lineWidth = 8;
        g.strokeStyle = cle.startsWith('v') ? ROUGE : '#1f2328';
        g.stroke();
        g.fillStyle = '#111111';
        g.textAlign = 'center';
        g.textBaseline = 'middle';
        const texte = cle.startsWith('v') ? String(r.vma) : r.type === 'ETFR' ? 'FEU' : r.type === 'ETPN' ? 'PN' : '?';
        g.font = `800 ${texte.length > 2 ? 19 : 25}px system-ui, sans-serif`;
        g.fillText(texte, 32, 34);
        const texture = new THREE.CanvasTexture(c);
        texture.colorSpace = THREE.SRGBColorSpace;
        materiaux.set(cle, new THREE.SpriteMaterial({ map: texture, sizeAttenuation: false, alphaTest: 0.5 }));
    }
    return materiaux.get(cle);
}

function construireRadars() {
    if (!LISTE || !reliefRegle || radarsPoses || !LISTE.radars.length) return;
    const liste = LISTE.radars;
    const fut = new THREE.CylinderGeometry(0.08, 0.08, RADAR_MAT, 8);
    fut.translate(0, RADAR_MAT / 2, 0);
    const poteaux = new THREE.InstancedMesh(fut, MAT_POTEAU, liste.length);
    poteaux.castShadow = true;
    poteaux.userData = { radars: liste };
    groupeRadars.add(poteaux);
    const pastilles = liste.map(r => {
        const p = new THREE.Sprite(materiauPastille(r));
        p.center.set(0.5, 0);
        p.scale.set(RADAR_PASTILLE, RADAR_PASTILLE, 1);
        p.userData = { radar: r };
        groupeRadars.add(p);
        return p;
    });
    const disques = liste.map(r => {
        if (r.precision < RADAR_DISQUE_MIN_M) return null;
        const d = new THREE.Mesh(new THREE.CircleGeometry(r.precision, 48), MAT_DISQUE);
        d.rotation.x = -Math.PI / 2;
        d.userData = { radar: r };
        groupeRadars.add(d);
        return d;
    });
    radarsPoses = { poteaux, pastilles, disques, liste };
    placerRadars();
    majCiblesSurvol();
}

/** Au sol de chaque radar, selon le relief et son exagération. */
function placerRadars() {
    const { poteaux, pastilles, disques, liste } = radarsPoses;
    const matrice = new THREE.Matrix4();
    liste.forEach((r, i) => {
        const [x, y] = toLocal(r.lon, r.lat);
        const sol = ySol(r.lon, r.lat);
        poteaux.setMatrixAt(i, matrice.makeTranslation(x, sol - 0.1, -y));
        pastilles[i].position.set(x, sol + RADAR_MAT, -y);
        // Un peu au-dessus du sol : un disque de 56 m traverse une pente.
        if (disques[i]) disques[i].position.set(x, sol + 0.5, -y);
    });
    poteaux.instanceMatrix.needsUpdate = true;
    poteaux.computeBoundingSphere();
}

/** L'infobulle d'un radar : ce qu'il contrôle, depuis quand, à quelle précision. */
export function infobulleRadar(r) {
    const titre = r.libelle.charAt(0).toUpperCase() + r.libelle.slice(1);
    return `<b>${echapper(titre)}</b>`
        + (r.vma != null ? `<br>vitesse contrôlée : ${r.vma} km/h` : '')
        + (r.depuis ? `<br>en service depuis le ${dateFr(r.depuis)}` : '')
        + `<br>n° ${echapper(r.id)}`
        + (r.precision >= RADAR_DISQUE_MIN_M ? `<br><i>position publiée à ${Math.round(r.precision)} m près (le disque)</i>` : '')
        + '<br><i>la liste ne dit ni la route ni le sens contrôlé</i>';
}

function resumerRadars() {
    const radars = LISTE.radars;
    const parType = new Map();
    for (const r of radars) parType.set(r.libelle, (parType.get(r.libelle) || 0) + 1);
    const stat = (libelle, valeur) => `<div class="stat"><span>${libelle}</span><b>${valeur}</b></div>`;
    document.getElementById('radars-resume').innerHTML = radars.length
        ? [...parType].sort((a, b) => b[1] - a[1]).map(([t, n]) => stat(echapper(t), n)).join('')
        : '<div class="note">Aucun radar fixe dans l\'emprise.</div>';
    document.getElementById('radars-note').innerHTML =
        `Liste des radars fixes du ministère de l'Intérieur (sécurité routière), publiée le ${dateLongue(LISTE.publie)}, `
        + `mise à jour une fois l'an ; lue par le service le ${dateLongue(LISTE.lu_le)}. Ni la route ni le sens ; `
        + 'radars mobiles et voitures radars absents. Montrés ici seulement : dans la vue en voiture, ce serait un '
        + 'avertisseur de radars, interdit. '
        + `<a href="${echapper(LISTE.page)}" target="_blank" rel="noopener">data.gouv.fr</a>, Licence Ouverte 2.0.`;
}

document.getElementById('t-radars').addEventListener('click', async e => {
    const bouton = e.currentTarget;
    if (!LISTE) {
        if (bouton.dataset.lecture) return;
        bouton.dataset.lecture = '1';
        const couche = await lireALaDemande('Radars fixes', 'de data.gouv.fr', URL_RADARS);
        delete bouton.dataset.lecture;
        if (!couche) return;
        LISTE = couche;
        construireRadars();
        resumerRadars();
    }
    radarsActif = !radarsActif;
    bouton.classList.toggle('on', radarsActif);
    groupeRadars.visible = radarsActif;
    document.getElementById('sec-radars').hidden = !radarsActif;
    majCiblesSurvol();
    majCredits();
});
