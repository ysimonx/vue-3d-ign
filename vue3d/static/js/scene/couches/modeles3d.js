// Les modèles 3D du 3D Model Repository (3dmr.eu), à la place des blocs des
// monuments : une couche à part.

import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { DRACOLoader } from 'three/addons/loaders/DRACOLoader.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { URL_MODELES } from '../socle/reseau.js';
import { requete, echapper } from '../socle/chargement.js';
import { toLocal, toLonLat } from '../socle/projection.js';
import { FONDS } from '../../commun/tuiles.js';
import { composerTuiles, fondActif, quandLeFondChange } from '../terrain/fond.js';
import { ySol } from '../terrain/etat.js';
import { scene, renderer } from '../socle/rendu.js';
import {
    monumentsActifs, poserZonesModeles, redessinerBatiments, suivreMonuments,
} from '../batiments/etat.js';
import { procheDUneZone } from '../geometrie/polygones.js';
import { ajouterCiblesSurvol, majCiblesSurvol } from '../interface/survol.js';
import { citerSource, majCredits } from '../interface/credits.js';
import { RETARD_ETAT_MONUMENTS_MS, etatCouche } from '../interface/etat-couche.js';
import { poserSurLeRelief } from '../terrain/relief.js';
import { masquerPointsSous } from './nuage.js';
import { masquerConstructions } from './constructions.js';
import { reconstruireVegetation } from '../vegetation/etat.js';

// OpenStreetMap relie un objet à un modèle par le tag `3dmr=<id>` ; le service
// dit où ils sont (/api/modeles, vue3d/modeles3d.py), la page lit le `.glb` à
// 3dmr.eu, qui l'autorise (CORS ouvert). Un modèle posé cache ce qu'il
// recouvre — bâtiments BD TOPO, parties OSM, points du nuage LiDAR —, tant que
// le bouton « Monuments OSM » est allumé ; s'il ne vient pas, les blocs restent.
//
// Une surcharge locale (vue3d/modeles3d.py, VUE3D_APERCUS) montre un `.glb`
// avant sa publication — un export de SolidCraft —, ou recale un modèle de
// 3dmr.eu : décalage [est, haut, sud] en mètres, rotation en degrés dans le sens
// des aiguilles d'une montre vu de dessus, échelle. Un aperçu n'est jamais
// gardé par le navigateur : un export refait se voit en rechargeant la page.
//
// Conventions de 3DMR (wiki OSM, « 3D Model Repository ») : 1 unité = 1 m,
// Y vers le haut ; un modèle unique a son Z vers le sud, celui de la scène, et
// se pose donc sans rotation ; un modèle générique (sans position sur 3dmr.eu :
// un banc, un lampadaire) a son Z vers sa face, que `direction` oriente.
const API_3DMR = 'https://3dmr.eu/api';
const PAGE_3DMR = 'https://3dmr.eu/model';
// Le décodeur Draco de la même version de three.js : les exports de SolidCraft
// sont compressés, ceux de 3dmr.eu ne le sont pas (aucun des 7 de France).
const DECODEUR_DRACO = 'https://cdn.jsdelivr.net/npm/three@0.160.0/examples/jsm/libs/draco/gltf/';
// Une révision de 3dmr.eu ne change plus (/api/model/<id>/<révision>) : gardée
// par le navigateur, elle n'est téléchargée qu'une fois — 10,7 Mo pour la tour
// Eiffel. Changer le nom oublie les anciennes.
const CACHE_MODELES = 'vue3d-modeles-v1';
// Les points du nuage cachés autour de l'emprise d'un modèle : la marge qui
// fait d'un bâtiment un ouvrage ajouré (vue3d/nuage.py, MARGE_AJOURE_M).
const MARGE_POINTS_M = 3;
// Licences de 3dmr.eu, par leur numéro dans /api/info.
const LICENCES = {
    0: { nom: 'CC0', lien: 'https://creativecommons.org/publicdomain/zero/1.0/deed.fr' },
    1: { nom: 'CC BY 4.0', lien: 'https://creativecommons.org/licenses/by/4.0/deed.fr' },
};

const groupeModeles = new THREE.Group();
scene.add(groupeModeles);
const poses = [];          // { m, info, pivot, zones }
const cibles = [];
let enAttente = 0;
const echecs = [];
ajouterCiblesSurvol(() => groupeModeles.visible ? cibles : []);
// Pour les crédits : chaque modèle de 3dmr.eu affiché, une fois, avec sa
// licence ; un aperçu local n'est encore à personne.
citerSource('modeles3d', () => {
    const publies = groupeModeles.visible ? poses.filter(p => !p.info.local) : [];
    return publies.length ? [...new Map(publies.map(({ m, info }) => [m.id, {
        id: m.id, titre: info.title, auteur: info.nomAuteur, licence: licenceModele(info).nom }])).values()]
        : null;
});
poserSurLeRelief({ construire: placerModeles, placer: placerModeles });
suivreMonuments(appliquerMasques);

/**
 * La rotation autour de la verticale qui oriente un modèle dans la scène (x à
 * l'est, z au sud) : aucune pour un modèle unique ; pour un générique, son +Z
 * tourné vers `direction` (degrés depuis le nord, sens horaire) — (sin θ, 0,
 * −cos θ) dans la scène, que donne une rotation de π − θ.
 */
export function rotationModele(unique, direction) {
    if (unique || direction == null) return 0;
    return Math.PI - direction * Math.PI / 180;
}

/** Les emprises d'un modèle en mètres locaux, avec leur boîte (procheDUneZone). */
function zonesDe(m) {
    return m.emprises.map(e => {
        const anneau = e.map(([lon, lat]) => toLocal(lon, lat));
        const xs = anneau.map(p => p[0]), ys = anneau.map(p => p[1]);
        return { anneau, x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
    });
}

let chargeur = null;
function chargeurGltf() {
    if (!chargeur) chargeur = new GLTFLoader().setDRACOLoader(new DRACOLoader().setDecoderPath(DECODEUR_DRACO));
    return chargeur;
}

/** Les octets de `url`, du cache du navigateur si `garder` et qu'il l'a. */
async function octets(url, garder) {
    let cache = null;
    try {
        if (garder) cache = await caches.open(CACHE_MODELES);
    } catch (e) { /* hors contexte sûr, ou stockage refusé : on lit sans garder */ }
    const garde = cache ? await cache.match(url).catch(() => null) : null;
    if (garde) return garde.arrayBuffer();
    const r = await fetch(url);
    if (!r.ok) throw new Error(`HTTP ${r.status} : ${url}`);
    if (cache) await cache.put(url, r.clone()).catch(() => {});
    return r.arrayBuffer();
}

/** Les géométries d'un triangle sur deux sens retournées : une symétrie les inverse. */
function retournerFaces(g) {
    const n = g.index ? g.index.count : g.attributes.position.count;
    const idx = g.index ? Array.from(g.index.array) : Array.from({ length: n }, (_, i) => i);
    for (let i = 0; i + 2 < idx.length; i += 3) [idx[i + 1], idx[i + 2]] = [idx[i + 2], idx[i + 1]];
    g.setIndex(idx);
}

/**
 * Les maillages d'un modèle fondus par matériau, dans son repère : chacun est
 * un appel de dessin, deux avec l'ombre, et le château de Bonaguil (3dmr n° 16)
 * en compte 1 086, l'église de Châtel-Montagne (n° 9) 462. Ce qui ne se fond
 * pas (plusieurs matériaux, attributs différents) reste tel quel.
 */
function fondreParMateriau(racine) {
    racine.updateMatrixWorld(true);
    const groupes = new Map(), seuls = [];
    racine.traverse(o => {
        if (!o.isMesh) return;
        const g = o.geometry.clone().applyMatrix4(o.matrixWorld);
        if (o.matrixWorld.determinant() < 0) retournerFaces(g);
        if (o.isSkinnedMesh || o.isInstancedMesh || Array.isArray(o.material)
            || Object.keys(g.morphAttributes).length) {
            seuls.push(new THREE.Mesh(g, o.material));
            return;
        }
        const cle = [o.material.uuid, g.index ? 'i' : 'n',
                     ...Object.entries(g.attributes).map(([nom, a]) => `${nom}${a.itemSize}${a.normalized}`).sort()].join('|');
        if (!groupes.has(cle)) groupes.set(cle, { materiau: o.material, geos: [] });
        groupes.get(cle).geos.push(g);
    });
    const sortie = new THREE.Group();
    for (const { materiau, geos } of groupes.values()) {
        const fondue = geos.length > 1 ? mergeGeometries(geos, false) : geos[0];
        if (fondue) sortie.add(new THREE.Mesh(fondue, materiau));
        else for (const g of geos) sortie.add(new THREE.Mesh(g, materiau));
    }
    for (const m of seuls) sortie.add(m);
    sortie.traverse(o => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; } });
    return sortie;
}

// Un modèle lu une fois par page, même porté par plusieurs objets (un modèle
// générique) : la promesse de son gabarit, fondu, à cloner pour chaque pose.
const gabarits = new Map();
function gabarit(url, garder) {
    if (!gabarits.has(url)) {
        const p = octets(url, garder).then(b => chargeurGltf().parseAsync(b, ''))
            .then(gltf => fondreParMateriau(gltf.scene));
        p.catch(() => gabarits.delete(url));
        gabarits.set(url, p);
    }
    return gabarits.get(url);
}

const infos = new Map();
/** La fiche d'un modèle à 3dmr.eu : révision, position, licence, auteur. */
function infoModele(id) {
    if (!infos.has(id)) {
        const p = fetch(`${API_3DMR}/info/${id}`).then(r => {
            if (!r.ok) throw new Error(`HTTP ${r.status} : modèle 3dmr n° ${id}`);
            return r.json();
        });
        p.catch(() => infos.delete(id));
        infos.set(id, p);
    }
    return infos.get(id);
}

/** Le nom de l'auteur d'un modèle : son compte OpenStreetMap, par lequel on se connecte à 3dmr.eu. */
async function nommerAuteur(info) {
    if (!/^\d+$/.test(String(info.author || ''))) return;
    try {
        const r = await fetch(`https://api.openstreetmap.org/api/0.6/user/${info.author}.json`);
        if (r.ok) info.nomAuteur = (await r.json()).user.display_name;
    } catch (e) { /* le lien vers la page du modèle le nomme aussi */ }
}

export function licenceModele(info) {
    if (info.local) return { nom: 'aperçu local, pas encore publié', lien: null };
    return LICENCES[info.license] || { nom: `licence n° ${info.license}`, lien: `${PAGE_3DMR}/${info.id}` };
}

function infobulle(m, info) {
    const titre = `<b>${echapper((info.local && info.title) || m.nom || info.title || 'Monument')}</b>`;
    if (info.local) return `${titre}<br>aperçu local (${echapper(m.surcharge.url.split('/').pop())}), `
        + 'pas encore publié sur 3dmr.eu<br><i>à la place des volumes qu\'il recouvre</i>';
    return titre + `<br>modèle 3D n° ${m.id} de 3dmr.eu, ${echapper(licenceModele(info).nom)}`
        + (info.nomAuteur ? `, ${echapper(info.nomAuteur)}` : '')
        + (m.surcharge ? ', recalé ici' : '')
        + '<br><i>à la place des volumes qu\'il recouvre</i>';
}

/**
 * Chaque modèle posé, l'origine sur le relief (exagéré) à son ancre, à sa
 * taille réelle ; décalé de sa surcharge, en mètres, sa hauteur comprise.
 */
export function placerModeles() {
    for (const p of poses) {
        const [lon, lat] = p.m.ancre, [x, y] = toLocal(lon, lat);
        const [de, dh, ds] = p.m.surcharge ? p.m.surcharge.decalage : [0, 0, 0];
        p.pivot.position.set(x + de, ySol(lon, lat) + dh, -y + ds);
    }
}

/**
 * Le bouton des monuments décide : allumé, les modèles et ce qu'ils cachent ;
 * éteint, la vue d'avant. Appelée avant que les bâtiments soient reconstruits.
 */
function appliquerMasques() {
    groupeModeles.visible = monumentsActifs;
    const zones = monumentsActifs ? poses.flatMap(p => p.zones) : [];
    poserZonesModeles(zones);
    masquerConstructions();
    // Les houppiers et les masses sous l'emprise (vegetationDessinee).
    reconstruireVegetation();
    masquerPointsSous(zones.length ? (lon, lat) => procheDUneZone(toLocal(lon, lat), zones, MARGE_POINTS_M)
                                   : null);
    // L'ombre est figée pendant le mouvement (interface/boucle).
    renderer.shadowMap.needsUpdate = true;
    majCiblesSurvol();
    majCredits();
}

// La photo aérienne plaquée vue du ciel sur ce qui regarde le ciel, comme sur
// les toits (terrain/fond.js, appliquerTextureToits) : le tablier du viaduc de
// Millau était gris, sa photo peinte sur le sol 270 m plus bas. L'orthophoto
// de l'IGN y montre le tablier à moins de 2 m de celui du modèle (relevé au
// LiDAR HD), au centre comme au-dessus du Tarn ; la terrasse de l'Arc de
// Triomphe de même. Une mosaïque propre à chaque modèle, et non le fond de la
// scène : le viaduc (2,5 km) en déborde.
//
// Seulement sur un matériau sans image : un modèle qui a ses textures (la tour
// Eiffel, 3dmr n° 4) les garde. Une texture générique de pierre ou d'ardoise
// (ambientCG, marquée dans les extras du matériau glTF : nos modèles depuis la
// révision texturée) ne dit rien du lieu : la photo passe par-dessus, la normale
// et la rugosité de la texture restent. Et seulement sur ce qui est presque plat :
// pleine jusqu'à 37° de pente, nulle au-delà de 60°. Sur les toits coniques de
// Chambord (3dmr n° 101), la photo prise jusqu'à 70° y traînait le blanc des
// façades voisines.
const ORTHO_ZOOM_MAX = 18;
const ORTHO_COTE_MAX = 4096;   // pixels de la mosaïque, de côté : zoom 17 pour le viaduc
const uniformesOrtho = [];   // { actif } de chaque matériau, suivi du fond
quandLeFondChange(() => { for (const u of uniformesOrtho) u.actif.value = fondActif === 'ortho' ? 1 : 0; });

// GLTFLoader range les extras d'un matériau dans son userData.
const textureGenerique = mm => mm.userData?.texture?.source === 'ambientCG';

function plaquerOrtho(texture, b, materiau) {
    const u = {
        orthoMap: { value: texture },
        orthoMin: { value: new THREE.Vector2(b.minX, b.minZ) },
        orthoTaille: { value: new THREE.Vector2(b.maxX - b.minX, b.maxZ - b.minZ) },
        actif: { value: fondActif === 'ortho' ? 1 : 0 },
    };
    uniformesOrtho.push(u);
    materiau.onBeforeCompile = s => {
        Object.assign(s.uniforms, u);
        s.vertexShader = s.vertexShader
            .replace('#include <common>', '#include <common>\nvarying vec3 vMondeOrtho;\nvarying float vHautOrtho;')
            .replace('#include <project_vertex>', `#include <project_vertex>
                vMondeOrtho = (modelMatrix * vec4(transformed, 1.0)).xyz;
                vHautOrtho = normalize(mat3(modelMatrix) * objectNormal).y;`);
        s.fragmentShader = s.fragmentShader
            .replace('#include <common>', `#include <common>
                varying vec3 vMondeOrtho; varying float vHautOrtho;
                uniform sampler2D orthoMap; uniform vec2 orthoMin, orthoTaille; uniform float actif;`)
            .replace('#include <map_fragment>', `#include <map_fragment>
                {
                    vec2 uvO = (vMondeOrtho.xz - orthoMin) / orthoTaille;
                    vec4 photo = texture2D(orthoMap, vec2(uvO.x, 1.0 - uvO.y));
                    float w = actif * photo.a * smoothstep(0.5, 0.8, vHautOrtho);
                    diffuseColor.rgb = mix(diffuseColor.rgb, photo.rgb, w);
                }`);
    };
    materiau.customProgramCacheKey = () => 'ortho3dmr';
    materiau.needsUpdate = true;
}

async function habillerDeLaPhoto(pivot, objet) {
    pivot.updateMatrixWorld(true);
    const boite = new THREE.Box3().setFromObject(objet);
    const [o, s] = toLonLat(boite.min.x - 5, -boite.max.z - 5);
    const [e, n] = toLonLat(boite.max.x + 5, -boite.min.z + 5);
    // Le zoom le plus fin dont la mosaïque tient dans ORTHO_COTE_MAX pixels.
    const cote = Math.max(boite.max.x - boite.min.x, boite.max.z - boite.min.z) + 10;
    let zoom = ORTHO_ZOOM_MAX;
    while (zoom > 14 && cote / (40075016 * Math.cos(n * Math.PI / 180) / 2 ** zoom / 256) > ORTHO_COTE_MAX - 512) zoom--;
    const { texture, bornes } = await composerTuiles(FONDS.ortho, zoom, { o, s, e, n });
    objet.traverse(x => {
        if (!x.isMesh) return;
        x.material = Array.isArray(x.material) ? x.material.map(mm => mm.clone()) : x.material.clone();
        for (const mm of [x.material].flat()) if (!mm.map || textureGenerique(mm)) plaquerOrtho(texture, bornes, mm);
    });
    renderer.shadowMap.needsUpdate = true;
}

function poser(m, info, modele) {
    const objet = modele.clone(true);
    const pivot = new THREE.Group();
    pivot.add(objet);
    // Un aperçu local suit la convention d'un modèle unique : Z au sud.
    pivot.rotation.y = rotationModele(info.local || info.lat != null, m.direction)
        - (m.surcharge ? m.surcharge.rotation * Math.PI / 180 : 0);
    if (m.surcharge) objet.scale.setScalar(m.surcharge.echelle);
    const html = infobulle(m, info);
    objet.traverse(o => { if (o.isMesh) { o.userData.infobulle = html; cibles.push(o); } });
    groupeModeles.add(pivot);
    poses.push({ m, info, pivot, zones: zonesDe(m) });
    placerModeles();
    habillerDeLaPhoto(pivot, objet).catch(() => {});
    appliquerMasques();
    redessinerBatiments();
    // Un modèle sans partie OSM autour n'aurait pas de bouton pour l'éteindre.
    document.getElementById('t-monuments').hidden = false;
}

function majEtat() {
    const texte = enAttente ? `Modèle 3D : chargement de ${enAttente} modèle(s) de 3dmr.eu…`
        : echecs.length ? `Modèle 3D indisponible (${echecs.join(', ')}) : le monument reste en blocs.`
        : null;
    etatCouche('etat-modeles', texte, enAttente > 0);
}

async function chargerModele(m) {
    const retard = setTimeout(majEtat, RETARD_ETAT_MONUMENTS_MS);
    enAttente++;
    try {
        const s = m.surcharge;
        if (s && s.url) {
            // Un aperçu local : ni fiche à 3dmr.eu, ni cache du navigateur.
            poser(m, { title: s.libelle, local: true }, await gabarit(s.url, false));
            return;
        }
        const info = await infoModele(m.id);
        const [modele] = await Promise.all([
            gabarit(`${API_3DMR}/model/${m.id}/${info.revision}`, true),
            info.license !== 0 && !('nomAuteur' in info) ? nommerAuteur(info) : null]);
        poser(m, info, modele);
    } catch (e) {
        // Réseau, 404, fichier illisible : rien n'a été masqué, les blocs restent.
        echecs.push(`« ${(m.surcharge && m.surcharge.libelle) || m.nom || `n° ${m.id}`} »`);
    } finally {
        clearTimeout(retard);
        enAttente--;
        majEtat();
    }
}

/** Les modèles de l'emprise, chacun pour soi : un modèle en panne n'en retient aucun autre. */
export async function chargerModeles() {
    let liste;
    try {
        const r = await requete(URL_MODELES);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        liste = (await r.json()).modeles || [];
    } catch (e) {
        // OpenStreetMap n'a pas répondu : les monuments restent en blocs, sans
        // rien dire de plus — presque partout, il n'y a aucun modèle.
        return;
    }
    await Promise.all(liste.map(chargerModele));
}

/** Les modèles posés et visibles, pour les exports : { m, info, pivot }. */
export function modelesAffiches() {
    return groupeModeles.visible ? poses : [];
}
