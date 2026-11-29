// Les bâtiments, état partagé : matériaux, groupe et maillages, toitures et
// monuments reçus, choix d'affichage, bâtiment visé.

import * as THREE from 'three';
import { scene } from '../socle/rendu.js';
import { toLocal } from '../socle/projection.js';
import { partProche } from '../geometrie/polygones.js';

export const MAT_CIBLE = new THREE.MeshStandardMaterial({ color: 0xc9a88a, roughness: 0.8, flatShading: true });
export const MAT_CONTOUR_CIBLE = new THREE.LineBasicMaterial({ color: 0xff8a00 });
export const MAT_VOISIN   = new THREE.MeshStandardMaterial({ color: 0x9aa3ad, roughness: 0.85, flatShading: true });
export const MAT_TOIT_VOISIN = new THREE.MeshStandardMaterial({ color: 0x6f7883, roughness: 0.9, flatShading: true });
// Surface mesurée : ombrage lissé par les normales pliées (geometriesSurface),
// que flatShading ignorerait.
export const MAT_TOIT_SURFACE = new THREE.MeshStandardMaterial({ color: 0x6f7883, roughness: 0.9 });
// Hauteur inconnue (bâtiment sous les arbres) : volume pâle et translucide,
// pour dire « on sait qu'il y a un bâtiment, pas sa hauteur ».
export const MAT_INCONNU = new THREE.MeshStandardMaterial({ color: 0xb8c0c8, roughness: 0.9, flatShading: true,
                                                            transparent: true, opacity: 0.55 });
// Dessus plat : juste au-dessus de la face haute des murs, qu'il recouvre, et
// tiré vers la caméra pour ne pas scintiller avec elle au loin.
export const DESSUS_DECALAGE = 0.05;
export const DECALAGE_DESSUS = { polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1 };
export const MAT_DESSUS = new THREE.MeshStandardMaterial({ color: 0x6f7883, roughness: 0.9, ...DECALAGE_DESSUS });

export const groupeBatiments = new THREE.Group();
scene.add(groupeBatiments);
export const meshes = [];
// Suivis à part : ce sont les seules faces sur lesquelles on plaque la photo
// aérienne, une projection nadir n'ayant pas de sens sur une façade verticale.
export const meshesToits = [];

// Toitures LiDAR par cleabs : {gouttiere, faitage, denivele, axe_deg, ...}.
// Rempli avant construire() — le rendu s'en sert en priorité sur la BD TOPO.
export let TOITS = {};
export let TOITS_SOURCE = null;
// Ce qui dit qu'un toit est sous les arbres : 'lidar_hd' (la carte des classes
// du nuage, scène v16, vue3d/classes.py) ou 'orthophoto' (son vert, avant).
export let TOITS_COUVERT = null;
// Grille MNH dont les surfaces de toit sont des fenêtres : { bbox, width, height }.
export let TOITS_GRILLE = null;
// Monuments OSM : { parties, remplaces } ou null (vue3d/monuments.py). Dessinés
// d'office quand la scène en a — c'est la seule source qui sache la forme d'un
// monument sans LiDAR — et débrayables par le bouton, qui n'apparaît qu'alors.
export let MONUMENTS = null;
export let monumentsActifs = true;
// Les choix d'affichage, à leurs boutons (interface/boutons). Les toits
// mesurés sont allumés au départ depuis les toits en pans : ils sont aussi
// nets que le toit résumé et plus justes, là où il s'écarte du LiDAR. Il ne
// touche que ces toits-là ; seule la surface de repli, sur un toit qui n'est
// pas fait de plans, garde le grain du LiDAR.
export let toitsEnPente = true;
export let toitsMesures = true;
// Le bâtiment du point (batiments/cible) : { anneau, p, distance } ; distance
// 0 : le point est dedans.
export let CIBLE = null;

/** Les toitures de la scène : { toits, source, grille }. */
export function poserToits(toits) {
    TOITS = toits.toits; TOITS_SOURCE = toits.source; TOITS_GRILLE = toits.grille || null;
    TOITS_COUVERT = toits.couvert || (toits.ortho ? 'orthophoto' : null);
}
export function poserMonuments(m) { MONUMENTS = m; }
// Ce qui suit le bouton des monuments sans être reconstruit avec les
// bâtiments : les modèles 3D (couches/modeles3d), qui s'y inscrivent.
const suivisMonuments = [];
export function suivreMonuments(fn) { suivisMonuments.push(fn); }
export function basculerMonuments() {
    monumentsActifs = !monumentsActifs;
    for (const fn of suivisMonuments) fn();
}

// Les emprises des modèles 3D posés (couches/modeles3d), en mètres locaux :
// { anneau, x0, y0, x1, y1 }. Ce qu'elles couvrent n'est pas dessiné tant que
// les monuments le sont : bâtiments BD TOPO, mesurés au LiDAR ou non, et
// parties OSM. La règle des parties qui remplacent un bâtiment
// (vue3d/monuments.py, mesurée sur l'abbaye du Mont-Saint-Michel) : les deux
// tiers de l'emprise à moins de 5 m de celle du modèle.
export const MODELE_MARGE_M = 5;
export const MODELE_PART = 2 / 3;
export let ZONES_MODELES = [];
export function poserZonesModeles(zones) { ZONES_MODELES = zones; }
/** Un anneau [[lon, lat], …] est-il couvert par un modèle 3D affiché ? */
export function masqueParModele(anneau) {
    if (!monumentsActifs || !ZONES_MODELES.length || !anneau || anneau.length < 4) return false;
    return partProche(anneau.map(([lon, lat]) => toLocal(lon, lat)), ZONES_MODELES, MODELE_MARGE_M)
        >= MODELE_PART;
}
export function basculerToitsEnPente() { toitsEnPente = !toitsEnPente; }
export function basculerToitsMesures() { toitsMesures = !toitsMesures; }
export function poserCible(c) { CIBLE = c; }

// La construction des bâtiments vient après les couches qu'elle consulte
// (batiments/construction) : celles qui changent ce qu'elle dessine la
// redemandent par ici.
let redessin = () => {};
export function poserRedessinDesBatiments(fn) { redessin = fn; }
/** Les bâtiments reconstruits, et la fiche du bâtiment visé avec eux. */
export function redessinerBatiments() { redessin(); }
