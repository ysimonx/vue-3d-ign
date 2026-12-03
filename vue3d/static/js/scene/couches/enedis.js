// Le réseau de distribution d'Enedis, lu au clic : lignes aériennes tendues
// entre leurs supports, lignes souterraines en rubans de lumière au ras du sol,
// poteaux, postes de transformation coiffés d'un faisceau. Le courant y court
// en impulsions, du poste vers les rues.

import * as THREE from 'three';
import { COULEUR_POSTE, STYLES, dessinerReseau } from '../../commun/reseau-electrique.js';
import { URL_ENEDIS } from '../socle/reseau.js';
import { toLocal, toLonLat } from '../socle/projection.js';
import { terrain, reliefRegle, ySol, anneauRelief, relief, altitudeRef, exagVert } from '../terrain/etat.js';
import { scene } from '../socle/rendu.js';
import { ajouterCiblesSurvol, majCiblesSurvol } from '../interface/survol.js';
import { citerSource, majCredits } from '../interface/credits.js';
import { poserSurLeRelief } from '../terrain/relief.js';
import { dateLongue, lireALaDemande } from './foncier.js';
import { attenteNuage } from './nuage.js';

let RESEAU = null;               // { lu_le, lignes, poteaux, postes, nombres, recalage }
// Le réseau s'affiche tel qu'Enedis le publie (`recalage=0`), puis recalé sur
// le nuage quand il est lu : 'attente', 'echec', ou null (fait, ou rien à recaler).
let recalage = null;
let enedisActif = false;
const groupeEnedis = new THREE.Group();
groupeEnedis.visible = false;
scene.add(groupeEnedis);
let cibles = [];
ajouterCiblesSurvol(() => groupeEnedis.visible ? cibles : []);
citerSource('enedis', () => enedisActif);
poserSurLeRelief({ construire: () => { if (RESEAU) construireEnedis(); },
                   placer: () => { if (RESEAU && groupeEnedis.children.length) construireEnedis(); } });

// Le repère de la scène : mètres locaux, sol exagéré. Le réseau est lu sur
// deux fois le côté de la zone (vue3d/scene.py, emprise_enedis) : au-delà du
// terrain, il se pose sur l'anneau, comme les lignes à haute tension.
const PLACE = {
    plan: toLocal,
    sol: (x, y) => {
        const [lon, lat] = toLonLat(x, y);
        if (terrain && terrain.alt(lon, lat) != null) return ySol(lon, lat);
        const a = anneauRelief ? anneauRelief.alt(lon, lat) : null;
        if (a == null || Number.isNaN(a)) return null;
        return relief && terrain ? (a - altitudeRef) * exagVert : 0;
    },
};

function construireEnedis() {
    if (!RESEAU || !reliefRegle) return;
    cibles = dessinerReseau(groupeEnedis, RESEAU, PLACE);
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
        ? '<div class="note">Aucun ouvrage Enedis publié sur deux fois la zone de la vue.</div>'
        : lignes + stat('poteaux', RESEAU.poteaux.length.toLocaleString('fr-FR'))
          + stat(pastille(COULEUR_POSTE) + 'postes de transformation', RESEAU.postes.length.toLocaleString('fr-FR'));
    document.getElementById('enedis-note').innerHTML =
        `Open data d'Enedis, lu le ${dateLongue(RESEAU.lu_le)} sur deux fois le côté de la zone ; `
        + '« Reconstruire la scène » le relit. '
        + (recalage === 'attente' ? 'Les lignes moyenne tension aériennes seront recalées sur les câbles vus par '
              + 'le LiDAR HD dès le nuage lu. ' : '')
        + (recalage === 'echec' ? 'Le recalage des lignes moyenne tension aériennes sur le LiDAR HD n\'a pas pu '
              + 'se faire : elles restent où Enedis les publie. ' : '')
        + (RESEAU.recalage && RESEAU.recalage.recalees
            ? `${RESEAU.recalage.recalees} portée${RESEAU.recalage.recalees > 1 ? 's' : ''} moyenne tension sur ${RESEAU.recalage.portees} `
              + `recalée${RESEAU.recalage.recalees > 1 ? 's' : ''} sur les câbles vus par le LiDAR HD (jusqu'à `
              + `${String(RESEAU.recalage.deplacement_max_m).replace('.', ',')} m), à leur hauteur mesurée. ` : '')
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

/**
 * La couche recalée, une fois le nuage lu : le serveur la tire de la couche
 * brute et des câbles du nuage. Il relit le nuage de la zone au besoin : pas
 * pendant la lecture de la page, les deux ensemble ont valu un 429 de la
 * Géoplateforme à Fruges, zone de 1 000 m, le 3 décembre 2026. Trois minutes
 * au plus : la zone entière se lit en 30 à 70 s.
 */
async function recaler() {
    recalage = 'attente';
    resumerEnedis();
    if (attenteNuage) await Promise.race([attenteNuage, new Promise(r => setTimeout(r, 180000))]);
    try {
        const r = await fetch(URL_ENEDIS, { cache: 'no-cache' });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        RESEAU = await r.json();
        recalage = null;
        construireEnedis();
    } catch (e) {
        recalage = 'echec';
    }
    resumerEnedis();
}

document.getElementById('t-enedis').addEventListener('click', async e => {
    const bouton = e.currentTarget;
    if (!RESEAU) {
        if (bouton.dataset.lecture) return;
        bouton.dataset.lecture = '1';
        // Sans attendre le nuage : le réseau tel qu'Enedis le publie.
        const couche = await lireALaDemande('Données Enedis', 'de l\'open data d\'Enedis', `${URL_ENEDIS}&recalage=0`);
        delete bouton.dataset.lecture;
        if (!couche) return;
        RESEAU = couche;
        construireEnedis();
        resumerEnedis();
        if (RESEAU.lignes.hta_aerien && RESEAU.lignes.hta_aerien.length) recaler();
    }
    enedisActif = !enedisActif;
    bouton.classList.toggle('on', enedisActif);
    groupeEnedis.visible = enedisActif;
    document.getElementById('sec-enedis').hidden = !enedisActif;
    majCiblesSurvol();
    majCredits();
});
