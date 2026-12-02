// La maquette de la voiture, dessinée par-dessus la scène.

import * as THREE from 'three';
import { RAD } from '../socle/parametres.js';
import { ORIGINE } from '../socle/monde.js';
import { renderer, scene, camera } from '../socle/rendu.js';
import { voiture, camVue } from '../socle/etat.js';
import { uniformsBati } from '../carres/batiments.js';
import { construireCarrosserie } from './carrosserie.js';

// Un coupé galbé (interface/carrosserie), à l'échelle (4,6 × 1,9 m) tant
// que la caméra est proche, puis grossi avec son recul comme l'icône d'un
// GPS : à 600 m, une voiture réelle ne ferait que quelques pixels. Grossie
// dès le recul par défaut (recul ÷ 24, ×1,9 à 45 m), elle faisait 3,5 m de
// large et couvrait 70 % de la route Cézanne sous elle, « très grosse par
// rapport à la route ».
const maquette = new THREE.Group();
(function construireMaquette() {
    maquette.add(construireCarrosserie());
    // L'ombre : une tache douce sous la caisse, sans carte d'ombre.
    const toile = document.createElement('canvas');
    toile.width = toile.height = 64;
    const g = toile.getContext('2d'), grad = g.createRadialGradient(32, 32, 4, 32, 32, 32);
    grad.addColorStop(0, 'rgba(0,0,0,0.55)'); grad.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = grad; g.fillRect(0, 0, 64, 64);
    const ombre = new THREE.Mesh(new THREE.PlaneGeometry(5.6, 2.8),
        new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(toile), transparent: true, depthWrite: false }));
    ombre.rotation.x = -Math.PI / 2;
    ombre.position.y = 0.06;
    maquette.add(ombre);
})();
maquette.visible = false;
// Dessinée après le reste, profondeur effacée : toujours visible, comme le
// repère d'un GPS, avec ses propres lumières (une lumière n'est que dans
// une scène).
const sceneVoiture = new THREE.Scene();
export const ambianceVoiture = new THREE.HemisphereLight(0xdfe8f5, 0x5a5348, 1.5);
export const soleilVoiture = new THREE.DirectionalLight(0xfff2dd, 2.0);
// Et, de même, ce que le relief cache : le tunnel où la route prévue passe
// (interface/ruban).
export const parDessus = new THREE.Group();
sceneVoiture.add(maquette, parDessus, ambianceVoiture, soleilVoiture, soleilVoiture.target);
// Le halo de la précision du relevé, à plat, à l'échelle réelle.
const halo = new THREE.Mesh(new THREE.CircleGeometry(1, 48),
    new THREE.MeshBasicMaterial({ color: 0x3d8bff, transparent: true, opacity: 0.16, depthWrite: false }));
halo.rotation.x = -Math.PI / 2;
halo.visible = false;
scene.add(halo);

export function echelleMaquette() {
    return camVue.mode === '2d' ? Math.min(Math.max(camVue.hauteur / 40, 2), 12)
                                : Math.min(Math.max(camVue.recul / 60, 1), 7);
}
export function poserVoiture() {
    const v = voiture;
    maquette.visible = true;
    maquette.position.set(v.x - ORIGINE.x, v.alt + 0.05, ORIGINE.y - v.y);
    maquette.rotation.y = Math.PI / 2 - v.cap * RAD;
    maquette.scale.setScalar(echelleMaquette());
    uniformsBati.uVoiture.value.set(maquette.position.x, maquette.position.y + 1.5 * maquette.scale.x, maquette.position.z);
    uniformsBati.uRayon.value = camVue.mode === '3d' ? 9 + 3 * maquette.scale.x : 0;
    halo.visible = v.horsRoute || v.precision > 12;
    halo.position.set(v.fix.x - ORIGINE.x, v.alt + 0.2, ORIGINE.y - v.fix.y);
    halo.scale.setScalar(Math.max(v.precision, 3));
}

// La scène, puis la maquette par-dessus, sans le relief pour la cacher. La
// coupe de la caméra sous terre (interface/camera) ne vaut que pour la scène :
// la voûte et le ruban montent au-dessus d'elle quand le tunnel monte.
export function rendre() {
    renderer.info.reset();
    renderer.clear();
    renderer.render(scene, camera);
    if (maquette.visible) {
        renderer.clearDepth();
        const coupes = renderer.clippingPlanes;
        renderer.clippingPlanes = [];
        renderer.render(sceneVoiture, camera);
        renderer.clippingPlanes = coupes;
    }
}
