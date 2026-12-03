// Les adresses du service pour ce point, et le chargement d'une image.

import { REQUETE } from './point.js';

// La scène du point et ses couches à part (vue3d/app.py), chacune demandée par
// sa couche ; certaines d'avance, dès la scène reçue (demanderSuite).
export const URL_VUE3D = `api/scene?${REQUETE}`;
export const URL_VUE3D_ORTHO = `api/ortho?${REQUETE}`;
export const URL_MONUMENTS = `api/monuments?${REQUETE}`;
export const URL_MODELES = `api/modeles?${REQUETE}`;
export const URL_EOLIENNES = `api/eoliennes?${REQUETE}`;
export const URL_OUVRAGES = `api/ouvrages?${REQUETE}`;
export const URL_NUAGE = `api/nuage?${REQUETE}`;
export const URL_PISCINES = `api/piscines?${REQUETE}`;
export const urlVehicules = detecteur => `api/vehicules?${REQUETE}&detecteur=${detecteur}`;
export const URL_NAVIRES = `api/navires?${REQUETE}`;
export const URL_PANNEAUX = `api/panneaux?${REQUETE}`;
export const URL_ROOFER = `api/roofer?${REQUETE}`;
export const URL_DPE = `api/dpe?${REQUETE}`;
export const URL_DVF = `api/dvf?${REQUETE}`;
export const URL_BORNES = `api/bornes?${REQUETE}`;
export const URL_ENEDIS = `api/enedis?${REQUETE}`;
export const URL_RADARS = `api/radars?${REQUETE}`;
export const URL_SOLAIRE = `api/solaire?${REQUETE}`;

/**
 * `anonyme` gouverne crossOrigin : nécessaire pour les tuiles d'un autre
 * domaine, dont on lit le canvas, mais à éviter pour nos propres URL, qui
 * portent le cookie de session. Avec `delaiMs`, une image qui n'est pas
 * arrivée à temps est abandonnée, et la promesse rejetée.
 */
export function chargerImage(url, anonyme = true, delaiMs = 0) {
    return new Promise((ok, ko) => {
        const img = new Image();
        let minuterie = 0;
        const fin = () => { clearTimeout(minuterie); img.onload = img.onerror = null; };
        if (anonyme) img.crossOrigin = 'anonymous';
        img.onload = () => { fin(); ok(img); };
        img.onerror = e => { fin(); ko(e); };
        if (delaiMs) {
            minuterie = setTimeout(() => {
                fin();
                img.src = '';            // la requête est abandonnée
                ko(new Error(`image non arrivée en ${delaiMs} ms : ${url}`));
            }, delaiMs);
        }
        img.src = url;
    });
}
