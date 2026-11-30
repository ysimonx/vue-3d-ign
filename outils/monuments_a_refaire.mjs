// Les monuments que la vue rend mal, d'après la vraie page : pour chaque monument
// d'une liste (outils/liste_merimee.py), la vue est ouverte sur lui, et l'on
// relève comment son bâtiment est dessiné et ce que le LiDAR HD en dit. Le
// classement dit par lesquels commencer un modèle (outils/kit_monument.py).
//
//   npm install puppeteer-core
//   node outils/monuments_a_refaire.mjs http://localhost:8080 liste.csv resultats.csv [zone]
//
// Trois mesures, parce que l'écart des toits seul ne voit pas tout : l'Arc de
// Triomphe, quinze blocs plats d'OSM, avait des toits à peu près justes et
// aucune arche.
// - le rendu : toit en pans ou surface mesurés au LiDAR, toit résumé, parties
//   OSM, BD TOPO seule, sous les arbres, points du nuage, modèle 3D ;
// - la part des points du nuage hors de la forme des toits dessinés
//   (couches/ecarts-toits.js), là où il y en a assez ;
// - le haut : le plus haut point du bâti LiDAR dans l'emprise (99e centile)
//   moins le haut du volume dessiné — une flèche, un dôme, une tour qui
//   manquent le font monter ; un volume trop haut le fait descendre.
//
// Le LiDAR vient d'en haut : une arche, un porche, une colonnade lui échappent
// sous un toit juste. L'Arc de Triomphe est d'abord un bloc plein coiffé de ses
// toits mesurés, à 0,2 m de sa vraie hauteur, puis des points quand le nuage
// arrive : ni l'un ni l'autre n'a d'arche. La dénomination Mérimée
// ajoute donc un bonus aux formes qu'une extrusion ne sait pas dessiner :
// une convention pour trier la liste, pas une mesure (FORMES).
//
// La zone (300 m par défaut) borne le nuage à une lecture. Une scène neuve
// coûte de 10 à 60 s : une centaine de monuments, une à deux heures. Le
// fichier de résultats est réécrit après chaque monument, et un monument déjà
// mesuré n'est pas refait : relancer reprend où l'on s'était arrêté.
//
// CHROME désigne l'exécutable de Chrome ou Chromium ; par défaut celui de macOS.
import puppeteer from 'puppeteer-core';
import fs from 'fs';
import { estModulePrincipal, repondreAvecCrochet } from './crochet-page.mjs';

const [base, liste, sortie, zone = '300'] = process.argv.slice(2);
if (!base || !liste || !sortie) {
  console.error('usage : node outils/monuments_a_refaire.mjs URL_DU_SERVICE liste.csv resultats.csv [zone]');
  process.exit(2);
}

// Note de chaque rendu : ce qu'il reste à gagner en modélisant le monument.
const POIDS_RENDU = {
  'modèle 3D': 0, 'LiDAR, pans': 1, 'LiDAR, surface': 1, 'LiDAR, résumé': 2,
  'parties OSM': 3, 'BD TOPO': 3, 'sous les arbres': 4, 'points LiDAR': 4, 'aucun bâtiment': 0,
};
// Bonus des dénominations Mérimée dont la forme échappe à une extrusion vue du
// ciel : arches, colonnes, flèches et clochers, dômes.
const FORMES = {
  'arc de triomphe': 2, 'porte de ville': 2, 'porte': 2, 'monument': 2, 'obélisque': 2, 'colonne': 2,
  'colonne commémorative': 2, 'tour': 2, 'beffroi': 2, 'phare': 2, 'pont': 2, 'kiosque': 1, 'fontaine': 1,
  'moulin': 1, 'église': 1, 'cathédrale': 1, 'chapelle': 1, 'basilique': 1, 'temple': 1, 'abbaye': 1,
  'château': 1, 'pavillon d\'exposition': 1,
};
const COLONNES = ['reference', 'titre', 'denomination', 'adresse', 'lat', 'lon', 'rendu', 'cleabs', 'distance_m',
  'h_dessinee_m', 'h_lidar_m', 'ecart_haut_m', 'points_toit', 'part_hors_forme', 'bonus_forme', 'note', 'vue',
  'erreur'];

// Ce que la page sait du bâtiment visé, une fois tout chargé.
const CROCHET = `import { CIBLE, groupeBatiments, TOITS, masqueParModele } from './batiments/etat.js';
import { batimentsRemplaces } from './batiments/monuments.js';
import { ajouresNuage, pointsNuage, NUAGE } from './couches/nuage.js';
import { ecartsParToit, bilanEcarts } from './couches/ecarts-toits.js';
import { ySol } from './terrain/etat.js';
import { pointDansAnneau } from './geometrie/polygones.js';
import * as THREE from 'three';
window.__monument = {
  nuage: () => NUAGE, bilan: () => bilanEcarts,
  mesurer() {
    if (!CIBLE || !CIBLE.p) return { rendu: 'aucun bâtiment' };
    const p = CIBLE.p, cle = p.cleabs, anneau = CIBLE.anneau;
    const siens = groupeBatiments.children.filter(o => o.userData.anneau
      && ((o.userData.p && o.userData.p.cleabs === cle) || (o.userData.monument && o.userData.monument.bat === cle)));
    const ud = (siens.find(o => o.name === 'toit') || siens[0] || {}).userData || {};
    const remplaces = batimentsRemplaces();
    const rendu = masqueParModele(anneau) ? 'modèle 3D'
      : ajouresNuage.has(cle) ? 'points LiDAR'
      : siens.some(o => o.userData.monument) || (remplaces && remplaces.has(cle)) ? 'parties OSM'
      : ud.inconnue ? 'sous les arbres'
      : ud.surface ? (ud.lidar && ud.lidar.pans ? 'LiDAR, pans' : 'LiDAR, surface')
      : ud.lidar ? 'LiDAR, résumé' : 'BD TOPO';
    // Le haut dessiné, au-dessus du sol de la vue à l'endroit du bâtiment.
    const [lon0, lat0] = anneau.reduce((s, [x, y]) => [s[0] + x / anneau.length, s[1] + y / anneau.length], [0, 0]);
    const boite = new THREE.Box3();
    for (const o of siens) if (o.material && o.material.visible !== false) boite.expandByObject(o);
    const hDessinee = boite.isEmpty() ? null : boite.max.y - ySol(lon0, lat0);
    // Le haut du bâti LiDAR dans l'emprise.
    let hLidar = null;
    if (pointsNuage) {
      const hs = [];
      for (let i = 0; i < pointsNuage.lon.length; i++) {
        if (pointDansAnneau(pointsNuage.lon[i], pointsNuage.lat[i], anneau)) hs.push(pointsNuage.h[i]);
      }
      if (hs.length >= 20) { hs.sort((a, b) => a - b); hLidar = hs[Math.floor(0.99 * (hs.length - 1))]; }
    }
    // Les toits du bâtiment contre le nuage, pondérés par leurs points.
    let n = 0, hors = 0;
    const vus = new Set();
    for (const o of siens) {
      const e = ecartsParToit.get(o.userData.anneau);
      if (!e || o.name !== 'toit' || !e.n || vus.has(o.userData.anneau)) continue;
      vus.add(o.userData.anneau);
      n += e.n; hors += e.part * e.n;
    }
    return { rendu, cleabs: cle, distance: CIBLE.distance, hDessinee, hLidar,
             points: n, part: n ? hors / n : null };
  },
};`;

function lireCsv(chemin) {
  // \r\n : le module csv de Python écrit ainsi ses fins de ligne.
  const [entete, ...lignes] = fs.readFileSync(chemin, 'utf8').trim().split(/\r?\n/);
  const noms = entete.split(',');
  const champs = l => {
    const sortie = [];
    let courant = '', guillemets = false;
    for (let i = 0; i < l.length; i++) {
      const c = l[i];
      if (guillemets) {
        if (c === '"' && l[i + 1] === '"') { courant += '"'; i++; } else if (c === '"') guillemets = false; else courant += c;
      } else if (c === '"') guillemets = true;
      else if (c === ',') { sortie.push(courant); courant = ''; } else courant += c;
    }
    sortie.push(courant);
    return sortie;
  };
  return lignes.map(l => Object.fromEntries(champs(l).map((v, i) => [noms[i], v])));
}

const cellule = v => {
  const t = v == null ? '' : typeof v === 'number' ? (Number.isInteger(v) ? String(v) : v.toFixed(2)) : String(v);
  return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
};

function ecrire(resultats) {
  const tries = [...resultats.values()].sort((a, b) => (b.note ?? -1) - (a.note ?? -1));
  fs.writeFileSync(sortie, [COLONNES.join(','), ...tries.map(r => COLONNES.map(c => cellule(r[c])).join(','))].join('\n') + '\n');
}

/** Le bonus d'une dénomination Mérimée (« église;chapelle ») : le plus fort. */
function bonusForme(denomination) {
  return Math.max(0, ...String(denomination || '').split(';').map(d => FORMES[d.trim()] || 0));
}

/** La note : le rendu, ce que le LiDAR dit qu'il manque, la forme du type d'édifice. */
function noter(m, bonus) {
  if (m.rendu === 'aucun bâtiment' || m.rendu === 'modèle 3D') return 0;
  const haut = m.hLidar != null && m.hDessinee != null ? Math.min(Math.abs(m.hLidar - m.hDessinee) / 5, 3) : 0;
  const forme = m.part != null && m.points >= 20 ? 3 * m.part : 0;
  return POIDS_RENDU[m.rendu] + haut + forme + bonus;
}

const monuments = lireCsv(liste);
const resultats = new Map();
if (fs.existsSync(sortie)) for (const r of lireCsv(sortie)) if (!r.erreur) resultats.set(r.reference, { ...r, note: Number(r.note) });

const navigateur = await puppeteer.launch({
  executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  headless: 'new',
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
});
const attendre = ms => new Promise(r => setTimeout(r, ms));

for (const [k, m] of monuments.entries()) {
  if (resultats.has(m.reference)) continue;
  if (!Number.isFinite(Number(m.lat)) || !Number.isFinite(Number(m.lon)) || !m.lat || !m.lon) {
    resultats.set(m.reference, { ...m, erreur: 'position illisible' });
    continue;
  }
  const vue = `${base}/?lat=${m.lat}&lon=${m.lon}&zone=${zone}`;
  const ligne = { ...m, vue };
  const debut = Date.now();
  const page = await navigateur.newPage();
  await page.setViewport({ width: 900, height: 600 });
  await page.setRequestInterception(true);
  page.on('request', r => estModulePrincipal(r) ? repondreAvecCrochet(r, CROCHET) : r.continue());
  // Les couches à part, à leur réponse : avant sa demande, un nuage pas encore
  // lu ressemble à un lieu sans LiDAR. Un 503 est redemandé par la page.
  const recues = new Map();
  page.on('response', async r => {
    const chemin = new URL(r.url()).pathname;
    if (!['/api/nuage', '/api/monuments', '/api/modeles'].includes(chemin) || r.status() !== 200) return;
    let nul = false;
    try { nul = (await r.text()).trim() === 'null'; } catch (e) { /* corps déjà relâché */ }
    recues.set(chemin, { nul });
  });
  const reponse = async (chemin, limiteMs) => {
    for (const fin = Date.now() + limiteMs; Date.now() < fin; await attendre(500)) {
      if (recues.has(chemin)) return recues.get(chemin);
    }
    return null;
  };
  try {
    await page.goto(vue, { waitUntil: 'domcontentloaded', timeout: 60000 });
    await page.waitForFunction(() => document.getElementById('attente').hidden, { timeout: 10 * 60 * 1000 });
    const manquent = [];
    for (const chemin of ['/api/monuments', '/api/modeles', '/api/nuage']) {
      if (!await reponse(chemin, 5 * 60 * 1000)) manquent.push(chemin);
    }
    const nuage = recues.get('/api/nuage');
    if (nuage && !nuage.nul) {
      await page.waitForFunction(() => !!window.__monument.bilan(), { timeout: 2 * 60 * 1000, polling: 500 })
        .catch(() => manquent.push('vérification des toits'));
    }
    if (manquent.length) ligne.erreur = `sans réponse : ${manquent.join(', ')}`;
    // Les modèles 3D et les monuments reconstruisent les bâtiments à leur arrivée.
    await attendre(2000);
    const r = await page.evaluate(() => window.__monument.mesurer());
    Object.assign(ligne, {
      rendu: r.rendu, cleabs: r.cleabs, distance_m: r.distance, h_dessinee_m: r.hDessinee, h_lidar_m: r.hLidar,
      ecart_haut_m: r.hLidar != null && r.hDessinee != null ? r.hLidar - r.hDessinee : null,
      points_toit: r.points, part_hors_forme: r.part, bonus_forme: bonusForme(m.denomination),
    });
    ligne.note = noter(r, ligne.bonus_forme);
  } catch (e) {
    ligne.erreur = String(e.message || e).slice(0, 120);
  }
  await page.close();
  resultats.set(m.reference, ligne);
  ecrire(resultats);
  console.log(`${k + 1}/${monuments.length} ${m.reference} ${m.titre.slice(0, 40).padEnd(40)} `
              + `${(ligne.rendu || '').padEnd(15)} note ${ligne.note != null ? ligne.note.toFixed(1) : '—'} `
              + `(${Math.round((Date.now() - debut) / 1000)} s)${ligne.erreur ? ' ' + ligne.erreur : ''}`);
}
await navigateur.close();
ecrire(resultats);
console.log(`Classement dans ${sortie}`);
