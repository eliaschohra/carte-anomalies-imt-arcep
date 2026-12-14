/* Interface de l'outil de détection d'anomalies.
   Pas de framework : une carte MapLibre, quelques appels à l'API, et du DOM
   écrit à la main, pour que n'importe qui dans l'équipe puisse lire et
   modifier le fichier sans outillage. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const nf = (n, d = 0) => Number(n).toLocaleString("fr-FR", { minimumFractionDigits: d, maximumFractionDigits: d });
const echapper = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const RAMPE = ["#f0c05a", "#e07a2c", "#b8202e", "#5e0b25"];
const LIBELLES = {
  transitions_brutales: "Transitions brutales", densite_frontieres: "Densité de frontières", micro_zones: "Morcellement",
  zones_isolees: "Zones isolées", bandes_fines: "Bandes fines", bords_rectilignes: "Bords rectilignes", ecart_voisinage: "Écart au voisinage",
};
// Mêmes couleurs que le surlignage des vignettes, pour qu'un type ait une seule couleur partout.
const COULEUR_TYPE = {
  "Discontinuité rectiligne": "#141414", "Zone isolée": "#c41e5a", "Bande fine": "#e8aa14", "Transition brutale": "#d6602d",
  Morcellement: "#7846a0",
};
// Couleurs des courbes de sensibilité (les types sans surlignage en ont une aussi).
const COULEUR_COURBE = { ...COULEUR_TYPE, Morcellement: "#7846a0", "Écart au voisinage": "#2f7fb8", "Atypie combinée": "#8a8a8a" };
const SURLIGNAGE = [
  [16, "#d6602d", "Transition brutale"], [2, "#c41e5a", "Zone isolée"], [1, "#e8aa14", "Bande fine"],
  [4, "#141414", "Bord rectiligne"], [8, "#7846a0", "Confetti"],
];
// Lien de chaque critère vers sa page d'explication et vers le code.
const PAGE_CRITERE = {
  transitions_brutales: "transition-brutale", micro_zones: "morcellement", zones_isolees: "zone-isolée",
  bandes_fines: "bande-fine", bords_rectilignes: "discontinuité-rectiligne", ecart_voisinage: "écart-au-voisinage", densite_frontieres: "morcellement",
};

const etat = {
  jeu: null, analyse: null, resume: null, selection: null, typeSelection: null,
  outil: "main", anomalies: [], objets: null, choisi: null, objetChoisi: null, seuil: 0.9, filtreType: "", seules: false,
  mailles: null, surligner: true, mode: "mailles", public: false,
  forme: "hexagone", seuils: {}, defauts: null, limiteKm2: null, analyseLancee: null, toutLeFichier: false,
  niveaux: 15, tuiles: null, poids: {}, poidsModeles: {}, regles: {}, masquerExpl: false, clignoter: true,
};

/* Réglages par type d'anomalie. Chaque réglage dit ce qu'on gagne et ce
   qu'on perd en le baissant ou en le montant : c'est ce qu'on a observé en
   les faisant varier sur La Réunion. */
const REGLAGES = [
  { type: "Discontinuité rectiligne", cle: "rect_longueur_m", libelle: "Longueur minimale d'une frontière droite", min: 100, max: 5000, pas: 50, unite: "m",
    bas: "On attrape des coupures plus courtes, mais un raster de 10 m produit naturellement des marches droites de 100 à 200 m : les fausses alertes montent vite.",
    haut: "On ne garde que les très longues coupures, typiques d'une limite de tuile. Par défaut 500 m : à La Réunion, la plus longue mesure 660 m. Le kilomètre demandé par l'Arcep est repris par le préréglage « Défauts de fabrication ». Sur une carte de métropole, dont le pixel d'origine fait environ 43 x 62 m, la longueur est multipliée par la taille de ce pixel (500 m deviennent environ 2 km), comme la largeur des bandes : sinon le bord plat de formes naturelles, fait de gros pixels, remonterait." },
  { type: "Zone isolée", cle: "isole_surface_min_m2", libelle: "Surface minimale d'une zone", min: 100, max: 5000, pas: 100, unite: "m²",
    bas: "Des poches de quelques pixels deviennent des zones isolées au lieu de confettis : plus de détections, plus de bruit.",
    haut: "Seules les poches nettes restent ; les petites passent dans le morcellement." },
  { type: "Zone isolée", cle: "isole_part", libelle: "Part du contour bordée par un même niveau", min: 0.5, max: 1, pas: 0.05, unite: "",
    bas: "Une zone bordée par plusieurs niveaux peut compter : plus de détections, dont des poches de dégradé.",
    haut: "À 1, la zone doit être entièrement entourée d'un seul niveau : un carré qui touche une autre poche par un coin n'est plus une zone isolée." },
  { type: "Zone isolée", cle: "isole_ecart", libelle: "Écart minimal de niveaux avec l'entourage", min: 1, max: 3, pas: 1, unite: "niveaux",
    bas: "À 1, une poche de bonne couverture dans de la très bonne compte : c'est le dégradé normal du signal, on obtient des milliers de zones.",
    haut: "À 3, il ne reste que l'absence de couverture au milieu de la très bonne, et l'inverse." },
  { type: "Bande fine", cle: "bande_longueur_m", libelle: "Longueur minimale d'une bande", min: 20, max: 1000, pas: 10, unite: "m",
    bas: "Les petites lanières de quelques dizaines de mètres remontent. Utile pour regarder de près une zone, mais dans les zones bruitées et en ville, on retrouve vite des amas de pixels partout.",
    haut: "Seules les longues lanières restent, les plus typiques d'un défaut de découpage." },
  { type: "Bande fine", cle: "bande_largeur_px", libelle: "Largeur maximale d'une bande, en pixels de la carte d'origine", min: 1, max: 5, pas: 1, unite: "pixels",
    bas: "À 1, seules les lanières d'un pixel d'origine de large comptent (10 m à La Réunion, environ 43 m en métropole) : les plus nettes, mais une bande de deux pixels passe inaperçue.",
    haut: "Des lanières plus larges sont acceptées : on attrape des défauts plus épais, mais aussi des couloirs naturels entre deux zones." },
  { type: "Bande fine", cle: "bande_part", libelle: "Part du bord occupée par un même niveau", min: 0.5, max: 1, pas: 0.05, unite: "",
    bas: "Une lanière coincée entre deux niveaux différents compte aussi : on retrouve les liserés normaux du dégradé du signal.",
    haut: "Seules les lanières plongées dans un seul niveau restent : le cas le plus suspect." },
  { type: "Transition brutale", cle: "rupture_longueur_m", libelle: "Longueur minimale d'une rupture", min: 20, max: 500, pas: 10, unite: "m",
    bas: "On attrape des contacts plus courts, jusqu'à quelques pixels qui se touchent, le plus souvent du bruit de découpage.",
    haut: "Seules les longues frontières sans palier intermédiaire restent." },
  { type: "Morcellement", cle: "morcel_min", libelle: "Confettis minimum dans une maille", min: 1, max: 30, pas: 1, unite: "",
    bas: "Une maille avec un ou deux confettis compte déjà : beaucoup de mailles de relief remontent.",
    haut: "Seules les mailles vraiment mitées restent." },
  { type: "Écart au voisinage", cle: "voisinage_z", libelle: "Écart minimal, en dispersions locales", min: 1, max: 8, pas: 0.5, unite: "",
    bas: "Des mailles qui diffèrent un peu de leur entourage remontent, y compris des ombres de relief naturelles.",
    haut: "Seules les mailles qui tranchent nettement sur un voisinage homogène restent." },
];

/* ---------------------------------------------------------------- carte -- */
/* Fonds de carte de la Géoplateforme IGN : WMTS public, aucune clé. */
const ign = (couche, format) =>
  `https://data.geopf.fr/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=${couche}&STYLE=normal&TILEMATRIXSET=PM&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}&FORMAT=${format}`;

/* Hors de son emprise (autour des îles d'outre-mer notamment), le plan de
   l'IGN est blanc : la carte montrait un rectangle de mer bleue au milieu du
   blanc. L'emprise est un rectangle en longitude et latitude, donc dans une
   tuile la partie hors emprise est faite de lignes et de colonnes entières
   de blanc pur (une route ou un bâtiment blanc ne traverse jamais toute une
   tuile). Ces lignes et colonnes prennent la couleur de la mer du plan, et
   le fond de la carte aussi : la limite ne se voit plus. */
const MER_PLAN = [170, 213, 233];
maplibregl.addProtocol("ignplan", async (params, controle) => {
  const r = await fetch(params.url.replace(/^ignplan:/, "https:"), { signal: controle.signal });
  if (!r.ok) throw new Error(`Plan IGN : ${r.status}`);
  const blob = await r.blob();
  // Au-delà du zoom 12, l'emprise n'est plus visible à l'écran et un glacier
  // blanc pourrait remplir une tuile : on n'y touche pas.
  const z = Number((params.url.match(/TILEMATRIX=(\d+)/) || [])[1]);
  if (!(z <= 12)) return { data: await blob.arrayBuffer() };
  // En Europe, le plan dessine aussi les pays voisins, en partie en blanc :
  // la correction est réservée à l'outre-mer, où le blanc est toujours la mer.
  const tx = Number((params.url.match(/TILECOL=(\d+)/) || [])[1]), ty = Number((params.url.match(/TILEROW=(\d+)/) || [])[1]);
  const lon = ((tx + 0.5) / 2 ** z) * 360 - 180;
  const lat = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (ty + 0.5)) / 2 ** z))) * 180) / Math.PI;
  if (lon > -15 && lon < 25 && lat > 33 && lat < 60) return { data: await blob.arrayBuffer() };
  try {
    const im = await createImageBitmap(blob);
    const W = im.width, H = im.height;
    const c = new OffscreenCanvas(W, H);
    const g = c.getContext("2d", { willReadFrequently: true });
    g.drawImage(im, 0, 0);
    const img = g.getImageData(0, 0, W, H);
    const d = img.data;
    const blanc = (k) => d[k] >= 245 && d[k + 1] >= 245 && d[k + 2] >= 245;
    // Une ligne (ou colonne) est hors emprise si presque tous ses pixels sont
    // blancs ; seuls les pixels blancs sont repeints.
    const lignes = [], colonnes = [];
    for (let y = 0; y < H; y++) { let n = 0; for (let x = 0; x < W; x++) n += blanc((y * W + x) * 4); if (n >= 0.9 * W) lignes.push(y); }
    for (let x = 0; x < W; x++) { let n = 0; for (let y = 0; y < H; y++) n += blanc((y * W + x) * 4); if (n >= 0.9 * H) colonnes.push(x); }
    const prL = new Set(lignes), prC = new Set(colonnes);
    // Le bord d'emprise peut aussi tomber juste après le bord de la tuile :
    // un bord de tuile très blanc compte comme une ligne hors emprise voisine.
    const partBlanche = (k0, pas, n) => { let b = 0; for (let i = 0; i < n; i++) b += blanc(k0 + i * pas); return b / n; };
    if (partBlanche(0, 4, W) > 0.25) lignes.push(-1);
    if (partBlanche((H - 1) * W * 4, 4, W) > 0.25) lignes.push(H);
    if (partBlanche(0, W * 4, H) > 0.25) colonnes.push(-1);
    if (partBlanche((W - 1) * 4, W * 4, H) > 0.25) colonnes.push(W);
    if (!lignes.length && !colonnes.length) return { data: await blob.arrayBuffer() };
    const peindre = (k) => { d[k] = MER_PLAN[0]; d[k + 1] = MER_PLAN[1]; d[k + 2] = MER_PLAN[2]; d[k + 3] = 255; };
    for (const y of prL) for (let x = 0; x < W; x++) { const k = (y * W + x) * 4; if (blanc(k)) peindre(k); }
    for (const x of prC) for (let y = 0; y < H; y++) { const k = (y * W + x) * 4; if (blanc(k)) peindre(k); }
    // Le bord de l'emprise est adouci sur un ou deux pixels presque blancs :
    // on les peint aussi, sinon un liseré clair dessine encore le rectangle.
    // Mélange de blanc et de mer : plus clair que la mer sur les trois canaux.
    const clair = (k) => d[k] > MER_PLAN[0] + 8 && d[k + 1] >= MER_PLAN[1] && d[k + 2] >= MER_PLAN[2];
    for (const y0 of lignes) for (let y = y0 - 3; y <= y0 + 3; y++) {
      if (y < 0 || y >= H || prL.has(y)) continue;
      for (let x = 0; x < W; x++) { const k = (y * W + x) * 4; if (clair(k)) peindre(k); }
    }
    for (const x0 of colonnes) for (let x = x0 - 3; x <= x0 + 3; x++) {
      if (x < 0 || x >= W || prC.has(x)) continue;
      for (let y = 0; y < H; y++) { const k = (y * W + x) * 4; if (clair(k)) peindre(k); }
    }
    g.putImageData(img, 0, 0);
    return { data: await (await c.convertToBlob({ type: "image/png" })).arrayBuffer() };
  } catch (e) {
    return { data: await blob.arrayBuffer() };
  }
});

const carte = new maplibregl.Map({
  container: "carte",
  center: [55.53, -21.13], zoom: 8.6, maxZoom: 19,
  attributionControl: { compact: true },
  style: {
    version: 8,
    sources: {
      plan: { type: "raster", tileSize: 256, maxzoom: 19, tiles: [ign("GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2", "image/png").replace(/^https:/, "ignplan:")], attribution: "© IGN Géoplateforme" },
      ortho: { type: "raster", tileSize: 256, maxzoom: 19, tiles: [ign("ORTHOIMAGERY.ORTHOPHOTOS", "image/jpeg")], attribution: "© IGN Géoplateforme" },
      // Estompage du relief calculé par l'IGN à partir du RGE ALTI, posé sur
      // le plan pâli : on lit les crêtes et les vallées sous la couverture.
      relief: { type: "raster", tileSize: 256, maxzoom: 16, tiles: [ign("ELEVATION.ELEVATIONGRIDCOVERAGE.SHADOW", "image/png").replace("STYLE=normal", "STYLE=estompage_grayscale")], attribution: "© IGN Géoplateforme" },
    },
    layers: [
      // Le plan de l'IGN s'arrête à quelques kilomètres des côtes d'outre-mer :
      // au-delà, la carte était blanche et l'emprise du plan dessinait un
      // grand rectangle bleu autour de l'île. Le fond prend la teinte de la mer
      // du plan (pâli), si bien que la limite ne se voit plus.
      { id: "fond-mer", type: "background", paint: { "background-color": "#b6d4df" } },
      { id: "fond-plan", type: "raster", source: "plan", paint: { "raster-saturation": -0.35 } },
      { id: "fond-ortho", type: "raster", source: "ortho", layout: { visibility: "none" } },
      { id: "fond-relief", type: "raster", source: "relief", layout: { visibility: "none" }, paint: { "raster-opacity": 0.85 } },
    ],
  },
});
// Boussole : un clic remet le nord en haut et la carte à plat (clic droit
// glissé ou Ctrl + glisser pour tourner ou incliner la carte).
carte.addControl(new maplibregl.NavigationControl({ showCompass: true, visualizePitch: true }), "top-right");
carte.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
carte.doubleClickZoom.disable();

const VIDE = { type: "FeatureCollection", features: [] };
let carteChargee = false;
const enAttenteCarte = [];

carte.on("load", () => {
  carte.addSource("selection", { type: "geojson", data: VIDE });
  carte.addSource("trace", { type: "geojson", data: VIDE });
  carte.addSource("mailles", { type: "geojson", data: VIDE });
  carte.addSource("objets", { type: "geojson", data: VIDE });
  // En zoomant, les aplats s'effacent pour laisser voir les pixels de 10 m :
  // à l'échelle d'une maille, c'est la couverture elle-même qu'on veut lire.
  // Mailles : remplies de la couleur de leur couverture (vue d'ensemble),
  // puis de plus en plus transparentes en zoomant pour laisser voir les
  // pixels, avec un contour fin couleur pétrole (et non un quadrillage blanc).
  carte.addLayer({ id: "mailles-fond", type: "fill", source: "mailles", paint: { "fill-color": ["get", "col"], "fill-opacity": ["interpolate", ["linear"], ["zoom"], 11, ["*", 0.9, ["get", "a"]], 13, ["*", 0.55, ["get", "a"]], 15, 0.12] } });
  carte.addLayer({ id: "mailles-trait", type: "line", source: "mailles", minzoom: 11, paint: { "line-color": "#206068", "line-opacity": ["interpolate", ["linear"], ["zoom"], 11, 0, 12, 0.35, 15, 0.6], "line-width": ["interpolate", ["linear"], ["zoom"], 11, 0.3, 15, 1] } });
  carte.addLayer({ id: "anom-fond", type: "fill", source: "mailles", filter: filtreAnomalies(), paint: { "fill-color": couleurScore(), "fill-opacity": ["interpolate", ["linear"], ["zoom"], 12, 0.86, 14, 0.12] } });
  carte.addLayer({ id: "anom-trait", type: "line", source: "mailles", filter: filtreAnomalies(), paint: { "line-color": "#5e0b25", "line-width": ["interpolate", ["linear"], ["zoom"], 8, 0.4, 13, 1.2, 15, 2.2], "line-opacity": 0.8 } });
  carte.addLayer({ id: "anom-pulse", type: "line", source: "mailles", filter: filtreAnomalies(true), paint: { "line-color": "#b8202e", "line-width": 3, "line-opacity": 0 } });
  carte.addLayer({ id: "choisi", type: "line", source: "mailles", filter: ["==", ["get", "i"], -1], paint: { "line-color": "#1f2a2c", "line-width": 3 } });
  // Objets d'anomalie de la maille choisie : halo blanc puis couleur du type.
  // Chaque objet est entouré (contour à un pixel d'origine de distance, calculé
  // par le serveur) : un trait épais sur un halo blanc, et un voile très léger
  // pour pouvoir cliquer dedans sans masquer les pixels.
  // Objets d'anomalie : leurs pixels coloriés de la couleur du type, avec un
  // fin liseré blanc ; les discontinuités rectilignes sont des lignes.
  const ligneObjet = ["in", ["geometry-type"], ["literal", ["LineString", "MultiLineString"]]];
  carte.addLayer({ id: "objets-fond", type: "fill", source: "objets", filter: ["in", ["geometry-type"], ["literal", ["Polygon", "MultiPolygon"]]], paint: { "fill-color": ["get", "couleur"], "fill-opacity": ["case", ["get", "choisi"], 0.95, 0.85] } });
  carte.addLayer({ id: "objets-halo", type: "line", source: "objets", paint: { "line-color": "#ffffff", "line-width": ["case", ligneObjet, ["case", ["get", "choisi"], 6, 4.5], ["case", ["get", "choisi"], 2.5, 1.5]], "line-opacity": 0.95 } });
  carte.addLayer({ id: "objets-trait", type: "line", source: "objets", paint: { "line-color": ["get", "couleur"], "line-width": ["case", ligneObjet, ["case", ["get", "choisi"], 3, 2.2], ["case", ["get", "choisi"], 1.2, 0.6]] } });
  carte.addLayer({ id: "selection-fond", type: "fill", source: "selection", paint: { "fill-color": "#1f2a2c", "fill-opacity": 0.05 } });
  carte.addLayer({ id: "selection-trait", type: "line", source: "selection", paint: { "line-color": "#1f2a2c", "line-width": 1.6, "line-dasharray": [3, 2] } });
  carte.addLayer({ id: "trace-trait", type: "line", source: "trace", paint: { "line-color": "#206068", "line-width": 2 } });
  carte.addLayer({ id: "trace-points", type: "circle", source: "trace", filter: ["==", ["geometry-type"], "Point"], paint: { "circle-radius": 4, "circle-color": "#fff", "circle-stroke-color": "#206068", "circle-stroke-width": 2 } });
  carteChargee = true;
  enAttenteCarte.splice(0).forEach((f) => f());
});
const quandCarte = (f) => (carteChargee ? f() : enAttenteCarte.push(f));

// Les anomalies qui ont une explication sur le terrain passent au vert.
const VERT = ["#9fd4b4", "#2e8b57"];
function couleurScore() {
  const s = etat.seuil, e = 1 - s;
  return ["case", ["!=", ["get", "x"], ""], VERT[1],
    ["interpolate", ["linear"], ["get", "p0"], s, RAMPE[0], s + e * 0.35, RAMPE[1], s + e * 0.7, RAMPE[2], 1.0001, RAMPE[3]]];
}
const hex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
function couleurJS(p) {
  const s = etat.seuil, t = Math.max(0, Math.min(1, (p - s) / (1 - s)));
  const pts = [0, 0.35, 0.7, 1];
  let k = 0;
  while (k < 2 && t > pts[k + 1]) k++;
  const u = (t - pts[k]) / (pts[k + 1] - pts[k]);
  const a = hex(RAMPE[k]), b = hex(RAMPE[k + 1]);
  return `rgb(${a.map((v, j) => Math.round(v + (b[j] - v) * u)).join(",")})`;
}

// Une maille est signalée dès que le score des détecteurs dépasse le seuil ;
// si elle est explicable, elle reste affichée, en vert.
function filtreAnomalies(seulementSuspectes) {
  const f = ["all", [">=", ["get", "p0"], etat.seuil]];
  if (etat.filtreType && etat.mode === "mailles") f.push(["==", ["get", "t"], etat.filtreType]);
  if (etat.masquerExpl || seulementSuspectes) f.push(["==", ["get", "x"], ""]);
  return f;
}

function appliquerSeuil() {
  if (!carteChargee) return;
  carte.setFilter("anom-fond", filtreAnomalies());
  carte.setFilter("anom-trait", filtreAnomalies());
  carte.setFilter("anom-pulse", filtreAnomalies(true));
  carte.setPaintProperty("anom-fond", "fill-color", couleurScore());
  $("#leg-seuil").textContent = nf(etat.seuil, 2);
}

function visibilite(id, vis) {
  if (carte.getLayer(id)) carte.setLayoutProperty(id, "visibility", vis ? "visible" : "none");
}
function majCouches() {
  const couv = $("#c-couverture").checked, m = $("#c-mailles").checked && !etat.seules, a = $("#c-anomalies").checked, o = $("#c-objets").checked;
  for (const id of ["apercu", "couverture"]) {
    // Une seule couche de couverture : les tuiles au pixel près. L'aperçu
    // n'existe que pour la vue d'ensemble de la France (zoom < 6).
    visibilite(id, couv);
    if (carte.getLayer(id)) carte.setPaintProperty(id, "raster-opacity", etat.seules ? 0.35 : 0.8);
  }
  ["mailles-fond", "mailles-trait"].forEach((l) => visibilite(l, m));
  ["anom-fond", "anom-trait", "anom-pulse"].forEach((l) => visibilite(l, a));
  ["objets-fond", "objets-halo", "objets-trait"].forEach((l) => visibilite(l, o));
}

// Couverture de la zone analysée, servie en tuiles calculées au pixel près.
function poserTuiles(t, zoomMin) {
  etat.tuiles = t;
  if (zoomMin !== undefined) etat.tuilesZoomMin = zoomMin;
  quandCarte(() => {
    if (carte.getLayer("couverture")) carte.removeLayer("couverture");
    if (carte.getSource("couverture")) carte.removeSource("couverture");
    carte.addSource("couverture", { type: "raster", tiles: [new URL(t.url, location.origin).href.replace(/%7B/g, "{").replace(/%7D/g, "}") + (etat.niveaux !== 15 ? `?n=${etat.niveaux}` : "")], tileSize: 256, bounds: t.emprise, minzoom: etat.tuilesZoomMin ?? 0, maxzoom: 18 });
    carte.addLayer({ id: "couverture", type: "raster", source: "couverture", paint: { "raster-opacity": 0.8, "raster-resampling": "nearest", "raster-fade-duration": 0 } }, "mailles-fond");
    majCouches();
  });
}

function poserImage(id, url, coins, zoomMax) {
  // Deux images : « apercu » (toute la carte, basse résolution) reste en
  // dessous pour la vue d'ensemble, « couverture » (pleine résolution) vient
  // dessus. zoomMax : au-delà, l'aperçu s'efface et seules les tuiles au
  // pixel près restent, sinon ses gros pixels dépassent sous les vrais.
  quandCarte(() => {
    if (carte.getSource(id)) {
      carte.getSource(id).updateImage({ url, coordinates: coins });
    } else {
      carte.addSource(id, { type: "image", url, coordinates: coins });
      const avant = id === "apercu" && carte.getLayer("couverture") ? "couverture" : "mailles-fond";
      carte.addLayer({ id, type: "raster", source: id, paint: { "raster-opacity": 0.8, "raster-resampling": "nearest", "raster-fade-duration": 0 } }, avant);
    }
    carte.setLayerZoomRange(id, 0, zoomMax || 24);
    majCouches();
  });
}

$$("#fond button").forEach((b) => b.addEventListener("click", () => {
  $$("#fond button").forEach((x) => x.classList.toggle("actif", x === b));
  const f = b.dataset.fond;
  visibilite("fond-plan", f === "plan" || f === "relief");
  visibilite("fond-ortho", f === "ortho");
  visibilite("fond-relief", f === "relief");
  if (carte.getLayer("fond-plan")) carte.setPaintProperty("fond-plan", "raster-opacity", f === "relief" ? 0.45 : 1);
  if (carte.getLayer("fond-mer")) carte.setPaintProperty("fond-mer", "background-color", { plan: "#b6d4df", relief: "#d4e1e5", ortho: "#21343c" }[f] || "#f3f4f2");
  $("#bd-photo-l").hidden = f !== "ortho" || $("#bandeau-dates").hidden;
  // Le choix de la date de la photo n'a de sens qu'avec le fond Photo.
  $("#ligne-millesime").hidden = f !== "ortho" || !$("#sel-millesime").options.length;
}));
/* Fond photo à la date de la carte : le serveur choisit, dans le catalogue
   de l'IGN, le millésime de photo aérienne le plus proche de la fin du
   trimestre de la carte.

   Avant, la liste proposait « Au plus près de la carte (la plus récente) »
   et « La plus récente » : quand l'IGN n'a pas de photo datée pour la zone,
   ces deux choix affichaient exactement la même image. La liste ne montre
   donc plus que des choix distincts, chacun avec son année, et une phrase
   dit lequel correspond à la date de la carte. Le choix ne s'affiche
   qu'avec le fond Photo. */
let fondPhoto = null;
const fondActif = () => ($("#fond button.actif") || {}).dataset?.fond;
function appliquerFondPhoto() {
  const src = carte.getSource("ortho");
  const v = $("#sel-millesime").value || "recent";
  let couche = { id: "ORTHOIMAGERY.ORTHOPHOTOS", format: "image/jpeg", annee: null };
  if (v !== "recent" && fondPhoto) couche = (fondPhoto.disponibles || []).find((c) => c.id === v) || (fondPhoto.id === v ? fondPhoto : couche);
  if (src && src.setTiles) src.setTiles([ign(couche.id, couche.format)]);
  $("#bd-photo").textContent = couche.annee ? String(couche.annee) : "la plus récente";
  $("#bd-photo-l").hidden = fondActif() !== "ortho" || $("#bandeau-dates").hidden;
  const proche = fondPhoto && fondPhoto.annee;
  const autres = ((fondPhoto && fondPhoto.disponibles) || []).length > 0;
  $("#photo-note").textContent = !proche
    ? (autres
      ? `Aucune photo de l'IGN ne date de la période de la carte (${etat.periode || "?"}) : la plus récente est affichée, les années plus anciennes sont dans la liste.`
      : "L'IGN ne publie pas de photo plus ancienne pour cette zone : la photo affichée est la plus récente.")
    : couche.annee === fondPhoto.annee
      ? `${fondPhoto.annee} : photo choisie trois semestres avant la date de la carte (${etat.periode || "?"}).`
      : `Attention : la photo conseillée pour cette carte (${etat.periode || "?"}) est celle de ${fondPhoto.annee}.`;
  $("#photo-note").title = "Pourquoi trois semestres avant ? D'après l'Arcep, une carte datée de la fin d'un trimestre est simulée à partir de données recueillies environ deux semestres plus tôt. On montre donc le terrain tel qu'il était à ce moment-là (date de la carte moins 18 mois), pas à la date affichée.";
}
async function majFondPhoto(aid) {
  try { fondPhoto = await api(`/api/analyse/${aid}/fond`); } catch (e) { fondPhoto = null; }
  const vus = new Set();
  const options = [];
  if (fondPhoto && fondPhoto.annee && fondPhoto.id) {
    options.push(`<option value="${echapper(fondPhoto.id)}">${fondPhoto.annee} · date de la carte moins 3 semestres</option>`);
    vus.add(fondPhoto.id);
  }
  options.push(`<option value="recent">La plus récente de l'IGN</option>`);
  for (const c of (fondPhoto && fondPhoto.disponibles) || []) {
    if (vus.has(c.id) || !c.annee) continue;
    vus.add(c.id);
    options.push(`<option value="${echapper(c.id)}">${c.annee}</option>`);
  }
  $("#sel-millesime").innerHTML = options.join("");
  $("#sel-millesime").disabled = options.length < 2;
  $("#ligne-millesime").hidden = fondActif() !== "ortho";
  quandCarte(appliquerFondPhoto);
}

/* Pixel d'origine et grille de calcul, dans le bloc « Carte ». */
function textePixel(j) {
  const p = j.pixel_source;
  const grille = `<dt>Grille de calcul</dt><dd>${nf(j.resolution_native)} m</dd>`;
  if (!p) return grille;
  if (!p.escalier) return `<dt>Pixel d'origine</dt><dd>aucun (contours vectoriels)</dd>${grille}`;
  const g = p.grille;
  if (g && g.systeme === "geo") {
    // Métropole : une grille en degrés (environ 2 secondes d'arc), droite
    // sur la carte web, mais tournée par rapport au Lambert-93.
    const h = Math.round(g.pas_y / 3600 * 110574);
    return `<dt title="Le raster de l'opérateur est une grille en longitude et latitude : ses pixels sont des rectangles plus hauts que larges, tous identiques. La carte les dessine tels quels.">Pixel d'origine</dt><dd>${nf(g.pas_x, 2)}″ × ${nf(g.pas_y, 2)}″ de longitude et latitude, soit environ ${nf(g.cote_m || p.pas_x)} × ${nf(h)} m</dd>${grille}`;
  }
  const tourne = p.angle ? `, tourné de ${nf(p.angle, 1)}°` : "";
  const cote = Math.abs(p.pas_x - p.pas_y) < 1 ? `${nf(p.pas_x)} m` : `${nf(p.pas_x)} × ${nf(p.pas_y)} m`;
  return `<dt title="Taille du pixel du raster que l'opérateur a converti en polygones, retrouvée à partir des marches des contours">Pixel d'origine</dt><dd>${cote}${tourne}</dd>${grille}`;
}

/* Explications du volet : masquées par défaut, un bouton les rouvre. */
function majAide(visible) {
  document.body.classList.toggle("sans-aide", !visible);
  $("#btn-aide").setAttribute("aria-pressed", String(visible));
  try { localStorage.setItem("aide-visible", visible ? "1" : "0"); } catch (e) { /* stockage indisponible */ }
}
(function () {
  let v = false;
  try { v = localStorage.getItem("aide-visible") === "1"; } catch (e) { /* rien */ }
  majAide(v);
  $("#btn-aide").addEventListener("click", () => majAide(document.body.classList.contains("sans-aide")));
})();

/* Panneau des couches : repliable, l'état est retenu. */
function majCouchesReplie(replie) {
  $("#couches").classList.toggle("replie", replie);
  $("#couches-replier").setAttribute("aria-expanded", String(!replie));
  try { localStorage.setItem("couches-replie", replie ? "1" : "0"); } catch (e) { /* rien */ }
}
(function () {
  let r = false;
  try { r = localStorage.getItem("couches-replie") === "1"; } catch (e) { /* rien */ }
  majCouchesReplie(r);
  $("#couches-replier").addEventListener("click", () => majCouchesReplie(!$("#couches").classList.contains("replie")));
})();
$("#sel-millesime").addEventListener("change", appliquerFondPhoto);

// Si l'estompage IGN ne répond pas, on se rabat sur l'estompage mondial
// d'Esri, lui aussi sans clé.
let reliefSecours = false;
carte.on("error", (e) => {
  if (e.sourceId === "relief" && !reliefSecours) {
    reliefSecours = true;
    const src = carte.getSource("relief");
    if (src && src.setTiles) src.setTiles(["https://server.arcgisonline.com/ArcGIS/rest/services/Elevation/World_Hillshade/MapServer/tile/{z}/{y}/{x}"]);
  }
});
["#c-couverture", "#c-mailles", "#c-anomalies", "#c-objets"].forEach((s) => $(s).addEventListener("change", majCouches));
// Niveaux affichés séparément : chaque case allume ou éteint un niveau dans
// les tuiles de couverture.
$$("#niveaux input").forEach((c) => c.addEventListener("change", () => {
  etat.niveaux = $$("#niveaux input").reduce((m, x) => m | (x.checked ? 1 << Number(x.dataset.niveau) : 0), 0);
  if (etat.tuiles) poserTuiles(etat.tuiles);
}));

carte.on("mousemove", (e) => {
  $("#etat-carte").textContent = `${nf(e.lngLat.lat, 5)}, ${nf(e.lngLat.lng, 5)}   zoom ${nf(carte.getZoom(), 1)}`;
});

/* Clignotement des anomalies sans explication : un contour qui s'allume et
   s'éteint doucement. Désactivable dans l'onglet Score. */
(function pulser() {
  if (carteChargee && carte.getLayer("anom-pulse")) {
    const v = etat.clignoter && etat.analyse ? 0.5 + 0.5 * Math.sin(performance.now() / 260) : 0;
    carte.setPaintProperty("anom-pulse", "line-opacity", Math.max(0, v) * 0.9);
  }
  setTimeout(() => requestAnimationFrame(pulser), 70);
})();

/* ------------------------------------------------------- outils de dessin -- */
/* Rectangle et lasso se tracent en maintenant le clic ; le polygone se pose
   point par point (double-clic ou Entrée pour fermer, retour arrière pour
   enlever le dernier point, Échap pour annuler). */

let trace = null;

function setOutil(o) {
  etat.outil = o;
  $$(".outil[data-outil]").forEach((b) => b.classList.toggle("actif", b.dataset.outil === o));
  $(".carte-zone").classList.toggle("dessin", o !== "main");
  trace = null;
  majTrace();
  if (o === "rectangle" || o === "lasso") carte.dragPan.disable(); else carte.dragPan.enable();
  const consignes = {
    rectangle: "Cliquez et faites glisser pour tracer un rectangle",
    lasso: "Maintenez le clic et entourez la région",
    polygone: "Cliquez pour poser les sommets, double-clic ou Entrée pour fermer",
  };
  $("#consigne").hidden = o === "main";
  $("#consigne").textContent = consignes[o] || "";
}
$$(".outil[data-outil]").forEach((b) => b.addEventListener("click", () => setOutil(b.dataset.outil)));
$$(".outil[data-action]").forEach((b) => b.addEventListener("click", () => {
  definirSelection(null);
  if (b.dataset.action === "tout" && etat.jeu) carte.fitBounds(etat.jeu.emprise, { padding: 40 });
}));

function majTrace() {
  if (!carteChargee) return;
  const feats = [];
  if (trace && trace.points.length) {
    const pts = trace.points.map((p) => [p.lng, p.lat]);
    if (trace.curseur) pts.push([trace.curseur.lng, trace.curseur.lat]);
    if (etat.outil === "polygone") {
      feats.push({ type: "Feature", geometry: { type: "LineString", coordinates: pts.length > 2 ? [...pts, pts[0]] : pts } });
      trace.points.forEach((p) => feats.push({ type: "Feature", geometry: { type: "Point", coordinates: [p.lng, p.lat] } }));
    } else {
      feats.push({ type: "Feature", geometry: { type: "LineString", coordinates: [...pts, pts[0]] } });
    }
  }
  carte.getSource("trace").setData({ type: "FeatureCollection", features: feats });
  // Surface affichée en direct pendant le tracé.
  if (trace && trace.points.length >= 2) {
    const pts = trace.points.map((p) => [p.lng, p.lat]);
    if (trace.curseur && etat.outil === "polygone") pts.push([trace.curseur.lng, trace.curseur.lat]);
    if (pts.length >= 3) {
      const s = surfaceKm2({ coordinates: [[...pts, pts[0]]] });
      $("#consigne").textContent = `${{ rectangle: "Rectangle", lasso: "Lasso", polygone: "Polygone" }[etat.outil]} : ${formatSurface(s)}${limiteTexte(s)}`;
      $("#consigne").classList.toggle("trop", depasse(s));
    }
  } else if (etat.outil !== "main") {
    $("#consigne").classList.remove("trop");
  }
}

const formatSurface = (s) => (s < 1 ? `${nf(s * 100, 1)} ha` : `${nf(s, s < 100 ? 2 : 0)} km²`);
const depasse = (s) => etat.limiteKm2 && s > etat.limiteKm2;
const limiteTexte = (s) => (depasse(s) ? `, au-delà de la limite du serveur (${nf(etat.limiteKm2)} km²)` : "");

const coinsRectangle = (a, b) => [carte.unproject([a.x, a.y]), carte.unproject([b.x, a.y]), carte.unproject([b.x, b.y]), carte.unproject([a.x, b.y])];

carte.on("mousedown", (e) => {
  if (etat.outil === "rectangle") trace = { debut: e.point, points: coinsRectangle(e.point, e.point) };
  if (etat.outil === "lasso") trace = { points: [e.lngLat], dernier: e.point };
});
carte.on("mousemove", (e) => {
  if (!trace) return;
  if (etat.outil === "rectangle" && trace.debut) trace.points = coinsRectangle(trace.debut, e.point);
  if (etat.outil === "lasso" && trace.dernier && Math.hypot(e.point.x - trace.dernier.x, e.point.y - trace.dernier.y) > 4) {
    trace.points.push(e.lngLat);
    trace.dernier = e.point;
  }
  if (etat.outil === "polygone") trace.curseur = e.lngLat;
  majTrace();
});
carte.on("mouseup", (e) => {
  if (!trace) return;
  if (etat.outil === "rectangle") {
    const d = trace.debut;
    if (Math.abs(e.point.x - d.x) > 6 && Math.abs(e.point.y - d.y) > 6) fermer("Rectangle"); else trace = null;
  }
  if (etat.outil === "lasso") { if (trace.points.length > 4) fermer("Lasso"); else trace = null; }
  majTrace();
});
carte.on("click", (e) => {
  if (etat.outil === "polygone") {
    trace = trace || { points: [] };
    const pts = trace.points;
    if (pts.length >= 3) {
      const p0 = carte.project(pts[0]);
      if (Math.hypot(p0.x - e.point.x, p0.y - e.point.y) < 9) return fermer("Polygone");
    }
    const der = pts[pts.length - 1];
    if (!der || carte.project(der).dist(e.point) > 2) pts.push(e.lngLat);
    majTrace();
    return;
  }
  if (etat.outil !== "main" || !etat.analyse) return;
  const o = carte.queryRenderedFeatures(e.point, { layers: ["objets-fond", "objets-trait"] });
  if (o.length) return choisirObjet(o[0].properties.id);
  const f = carte.queryRenderedFeatures(e.point, { layers: ["anom-fond", "mailles-fond"] });
  if (f.length) choisir(f[0].properties.i, false);
});
carte.on("dblclick", () => {
  if (etat.outil === "polygone" && trace && trace.points.length >= 3) fermer("Polygone");
});

function fermer(type) {
  const pts = trace.points.map((p) => [p.lng, p.lat]);
  trace = null;
  majTrace();
  definirSelection({ type: "Polygon", coordinates: [[...pts, pts[0]]] }, type);
  setOutil("main");
  majReglages();
}

function surfaceKm2(geom) {
  // Aire d'un polygone sur la sphère (formule de l'excès sphérique, comme
  // dans les outils de mesure des SIG web). Rayon terrestre moyen 6371 km.
  const c = geom.coordinates[0];
  const R = 6371.0088, rad = Math.PI / 180;
  let a = 0;
  for (let i = 0; i < c.length - 1; i++) {
    const [l1, p1] = c[i], [l2, p2] = c[i + 1];
    a += (l2 - l1) * rad * (2 + Math.sin(p1 * rad) + Math.sin(p2 * rad));
  }
  return Math.abs((a * R * R) / 2);
}

function definirSelection(geom, type) {
  etat.selection = geom;
  if (carteChargee) carte.getSource("selection").setData(geom ? { type: "Feature", geometry: geom } : VIDE);
  const s = geom ? surfaceKm2(geom) : 0;
  $("#selection-texte").innerHTML = geom
    ? `${type} de <b>${formatSurface(s)}</b>${depasse(s) ? ` <span class="alerte-txt">(plus que les ${nf(etat.limiteKm2)} km² autorisés sur ce serveur)</span>` : ""}. Seule cette région sera analysée. <a href="#" id="lien-effacer">Revenir à toute la carte</a>`
    : "Toute la carte. Pour une région, dessinez un rectangle, un lasso ou un polygone avec les outils à gauche de la carte.";
  const l = $("#lien-effacer");
  if (l) l.addEventListener("click", (ev) => { ev.preventDefault(); definirSelection(null); });
}

document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, select, textarea")) return;
  if (e.key === "Escape") {
    if (trace) { trace = null; majTrace(); } else if (etat.outil !== "main") setOutil("main"); else definirSelection(null);
  }
  if (e.key === "Enter" && etat.outil === "polygone" && trace && trace.points.length >= 3) fermer("Polygone");
  if (e.key === "Backspace" && etat.outil === "polygone" && trace) { trace.points.pop(); majTrace(); }
  const touches = { h: "main", r: "rectangle", l: "lasso", p: "polygone" };
  if (touches[e.key.toLowerCase()] && !e.ctrlKey && !e.metaKey) setOutil(touches[e.key.toLowerCase()]);
  if ((e.key === "ArrowDown" || e.key === "j") && etat.anomalies.length) { e.preventDefault(); voisin(1); }
  if ((e.key === "ArrowUp" || e.key === "k") && etat.anomalies.length) { e.preventDefault(); voisin(-1); }
});

/* Survol : score et type, sans ouvrir le détail. */
const bulle = new maplibregl.Popup({ closeButton: false, closeOnClick: false, className: "survol", offset: 8 });
carte.on("mousemove", (e) => {
  if (!etat.analyse || etat.outil !== "main" || !carte.getLayer("mailles-fond")) return bulle.remove();
  const o = carte.queryRenderedFeatures(e.point, { layers: ["objets-fond", "objets-trait"] });
  if (o.length) {
    carte.getCanvas().style.cursor = "pointer";
    return bulle.setLngLat(e.lngLat).setHTML(`<b>${echapper(o[0].properties.type)}</b><br><span class="discret">cliquer pour le détail</span>`).addTo(carte);
  }
  const f = carte.queryRenderedFeatures(e.point, { layers: ["anom-fond", "mailles-fond"] });
  if (!f.length) { carte.getCanvas().style.cursor = ""; return bulle.remove(); }
  carte.getCanvas().style.cursor = "pointer";
  const p = f[0].properties;
  const t = p.p0 >= etat.seuil ? `<b>${nf(p.p, 2)}</b> ${echapper(p.t).toLowerCase()}${p.x ? `, explicable (${p.x === "bati" ? "bâti" : "relief"})` : ""}` : `score ${nf(p.p, 2)}`;
  bulle.setLngLat(e.lngLat).setHTML(`${t}<br><span class="discret">niveau moyen ${nf(p.q, 2)}</span>`).addTo(carte);
});

/* ----------------------------------------------------------------- tâches -- */

async function api(url, options) {
  const r = await fetch(url, options);
  if (!r.ok) {
    const t = await r.text();
    const m = t.match(/<p>(.*?)<\/p>/);
    // Le message du serveur arrive échappé en HTML (&#39; pour l'apostrophe).
    const txt = m ? new DOMParser().parseFromString(m[1], "text/html").documentElement.textContent : `Erreur ${r.status}`;
    const err = new Error(txt);
    err.status = r.status;
    throw err;
  }
  return r.json();
}
const post = (url, data) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });

/* Suivi d'un calcul lancé sur le serveur. Pendant qu'il tourne, le bouton
   « Arrêter ce calcul » demande son arrêt : le serveur l'interrompt à la
   prochaine étape (quelques secondes au plus). */
let tacheCourante = null;
function suivre(tid, surProgression) {
  tacheCourante = tid;
  return new Promise((ok, ko) => {
    const fin = () => { if (tacheCourante === tid) { tacheCourante = null; $("#btn-arreter").hidden = true; } };
    const tour = async () => {
      try {
        const t = await api(`/api/tache/${tid}`);
        surProgression(t);
        if (tacheCourante === tid && !$("#bloc-progression").hidden) {
          $("#btn-arreter").hidden = false;
          $("#btn-arreter").disabled = !!t.arret;
          $("#btn-arreter").textContent = t.arret ? "Arrêt en cours…" : "Arrêter ce calcul";
        }
        if (t.etat === "fini") { fin(); return ok(t.resultat); }
        if (t.etat === "erreur") { fin(); return ko(new Error(t.message)); }
        if (t.etat === "arrete") { fin(); return ko(new Error("Calcul arrêté.")); }
        setTimeout(tour, 350);
      } catch (e) { fin(); ko(e); }
    };
    tour();
  });
}

$("#btn-arreter").addEventListener("click", async () => {
  if (!tacheCourante) return;
  $("#btn-arreter").disabled = true;
  $("#btn-arreter").textContent = "Arrêt en cours…";
  try { await post(`/api/tache/${tacheCourante}/arreter`, {}); } catch (e) { /* le suivi affichera l'état réel */ }
});

function afficherProgression(t, titre) {
  $("#bloc-progression").hidden = false;
  $("#bloc-progression h2").textContent = titre;
  $("#prog-barre").style.width = `${Math.round(t.avancement * 100)}%`;
  $("#prog-msg").textContent = t.message;
  $("#prog-temps").textContent = `${nf(t.ecoule, 0)} s`;
  $("#prog-etapes").innerHTML = (t.etapes || []).map(([m, s]) => `<li><span>${echapper(m)}</span><span>${nf(s, 1)} s</span></li>`).join("");
}

function alerte(msg) {
  const arrete = /Calcul arrêté/.test(msg);
  $("#bloc-progression").hidden = false;
  $("#bloc-progression h2").textContent = arrete ? "Calcul arrêté" : "Problème";
  $("#btn-arreter").hidden = true;
  $("#prog-msg").textContent = arrete ? "Le calcul a été arrêté. Les réglages sont gardés : vous pouvez le relancer." : msg;
  $("#prog-temps").textContent = "";
  $("#prog-barre").style.width = "0";
  $("#prog-etapes").innerHTML = "";
  montrerOnglet("analyse");
}

/* ------------------------------------------- calculs sur le serveur -- */
/* Voir ce qui tourne sur le serveur, arrêter
   un calcul trop long lancé par n'importe qui, et en dernier recours forcer
   le redémarrage de l'application. */
if ($("#bloc-serveur") && !$("#bloc-serveur").dataset.invite) {
  const srv = $("#srv-contenu");
  const ligneSrv = (titre, detail, attr) => `<div class="srv-ligne"><div><b>${echapper(titre)}</b><div class="discret">${detail}</div></div>`
    + `<button class="btn petit" ${attr}>Arrêter</button></div>`;
  const majServeur = async () => {
    let d;
    try { d = await api("/api/serveur/calculs"); } catch (e) { srv.textContent = "Serveur injoignable pour l'instant."; return; }
    const lignes = d.taches.map((t) => ligneSrv(t.nom,
      `${t.etat === "attente" ? "en attente" : `${echapper(t.message)} · ${nf(100 * t.avancement)} %`} · ${duree(t.ecoule)}${t.arret ? " · arrêt demandé" : ""}`,
      `data-srv-tache="${t.id}" ${t.arret ? "disabled" : ""}`));
    for (const n of d.nationaux) {
      lignes.push(ligneSrv(`France entière à ${nf(n.pas || 0)} m`, `${echapper(n.phase || "en cours")} · depuis ${duree(n.depuis_s || 0)}`, `data-srv-national="${n.jeu}"`));
    }
    const mem = d.memoire_o ? `<div class="discret">Mémoire utilisée par l'application : ${nf(d.memoire_o / 1e9, 1)} Go</div>` : "";
    srv.innerHTML = (lignes.length ? lignes.join("") : `<div class="discret">Aucun calcul en cours.</div>`) + mem;
    $("#srv-resume").textContent = lignes.length ? `${lignes.length} en cours` : "aucun en cours";
    $("#srv-resume").classList.toggle("alerte-txt", lignes.length > 0);
    $("#srv-tout-arreter").disabled = !d.taches.length;
    $("#srv-redemarrer").hidden = !d.redemarrable;
  };
  srv.addEventListener("click", async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    b.disabled = true;
    try {
      if (b.dataset.srvTache) await post(`/api/tache/${b.dataset.srvTache}/arreter`, {});
      else if (b.dataset.srvNational) await post("/api/national/arreter", { jeu: b.dataset.srvNational });
    } catch (e) { alerte(e.message); }
    majServeur();
  });
  $("#srv-tout-arreter").addEventListener("click", async () => {
    try { await post("/api/serveur/arreter_tout", {}); } catch (e) { alerte(e.message); }
    majServeur();
  });
  $("#srv-redemarrer").addEventListener("click", async () => {
    if (!confirm("Forcer le redémarrage de l'application ?\n\nÀ faire seulement si un calcul ne s'arrête pas avec « Arrêter ». "
      + "Le site est indisponible quelques secondes et les analyses ouvertes sont oubliées (les cartes préparées se rouvrent vite). "
      + "Un calcul de la France lancé en arrière-plan continue.")) return;
    try { await post("/api/serveur/redemarrer", {}); } catch (e) { alerte(e.message); return; }
    srv.innerHTML = `<div class="discret">Redémarrage en cours, la page va se recharger…</div>`;
    const attendre = async () => {
      try { await api("/api/fichiers"); location.reload(); } catch (e) { setTimeout(attendre, 1500); }
    };
    setTimeout(attendre, 3000);
  });
  majServeur();
  setInterval(() => { if (!document.hidden) majServeur(); }, 4000);
}

/* -------------------------------------------------------------- fichiers -- */

const dlg = $("#dlg-ouvrir");
let listeFichiers = [];

async function chargerListe() {
  const r = await api("/api/fichiers");
  etat.public = r.public;
  etat.limiteKm2 = r.public ? r.selection_max_km2 : null;
  $("#ligne-controle").hidden = r.public;
  listeFichiers = r.fichiers;
  return r;
}

async function ouvrirDialogue() {
  dlg.showModal();
  $("#envoi-etat").textContent = "";
  try {
    const r = await chargerListe();
    // Carte nationale : les tailles de mailles déjà calculées.
    const badge = (f) => !f.prepare ? "" : `<span class="badge">préparée${f.variantes && f.variantes.length
      ? ` · ${[...new Set(f.variantes.filter((v) => v.pas).map((v) => v.pas))].sort((a, b) => a - b).map((p) => `${nf(p)} m`).join(", ")}` : ""}</span>`;
    const ligne = (f) => `<li data-id="${f.id}"><span>${echapper(f.nom)}${badge(f)}</span><span class="discret">${nf(f.taille / 1048576, 1)} Mo</span></li>`;
    const prep = r.fichiers.filter((f) => f.prepare), autres = r.fichiers.filter((f) => !f.prepare);
    $("#liste-fichiers").innerHTML =
      (prep.length ? `<p class="fichiers-groupe">Cartes préparées, déjà analysées, ouverture immédiate</p><ul class="fichiers">${prep.map(ligne).join("")}</ul>` : "") +
      (autres.length ? `<p class="fichiers-groupe">Autres cartes, à analyser</p><ul class="fichiers">${autres.map(ligne).join("")}</ul>` : "") +
      (r.fichiers.length ? "" : `<p class="discret">Aucune carte disponible. Déposez un fichier .gpkg.</p>`) +
      `<p class="discret" style="font-size:12px">Taille maximale d'un dépôt : ${nf(r.depot_max_mo)} Mo.</p>`;
    $$("#liste-fichiers li[data-id]").forEach((li) => li.addEventListener("click", () => { dlg.close(); ouvrir(li.dataset.id); }));
  } catch (e) {
    $("#liste-fichiers").innerHTML = `<p>${echapper(e.message)}</p>`;
  }
}
$("#btn-ouvrir").addEventListener("click", ouvrirDialogue);
$("#btn-ouvrir-2").addEventListener("click", ouvrirDialogue);
$("#choix-fichier").addEventListener("change", (e) => { if (e.target.files[0]) envoyer(e.target.files[0]); });
$("#btn-arcep").addEventListener("click", async () => {
  const url = $("#url-arcep").value.trim();
  if (!url) return;
  try {
    const { tache } = await post("/api/arcep", { url });
    dlg.close();
    const r = await suivre(tache, (t) => afficherProgression(t, "Import depuis data.arcep.fr"));
    ouvrir(r.id);
  } catch (e) {
    alerte(`Import impossible : ${e.message}`);
  }
});

function envoyer(fichier) {
  if (!fichier.name.toLowerCase().endsWith(".gpkg")) return alerte("Il faut un fichier .gpkg (décompressez d'abord l'archive .7z de l'Arcep).");
  const xhr = new XMLHttpRequest();
  const fd = new FormData();
  fd.append("fichier", fichier);
  xhr.open("POST", "/api/depot");
  xhr.upload.onprogress = (e) => {
    const t = `Envoi de ${fichier.name} : ${Math.round((100 * e.loaded) / e.total)} %`;
    $("#envoi-etat").textContent = t;
    afficherProgression({ avancement: e.loaded / e.total, message: t, ecoule: 0, etapes: [] }, "Envoi du fichier");
  };
  xhr.onload = () => {
    if (xhr.status !== 200) {
      const m = xhr.responseText.match(/<p>(.*?)<\/p>/);
      return alerte(m ? m[1] : "L'envoi a échoué.");
    }
    if (dlg.open) dlg.close();
    ouvrir(JSON.parse(xhr.responseText).id);
  };
  xhr.send(fd);
}

const zone = $(".carte-zone");
let profondeur = 0;
zone.addEventListener("dragenter", (e) => { e.preventDefault(); profondeur++; $("#depot").hidden = false; });
zone.addEventListener("dragover", (e) => e.preventDefault());
zone.addEventListener("dragleave", () => { if (--profondeur <= 0) { profondeur = 0; $("#depot").hidden = true; } });
zone.addEventListener("drop", (e) => {
  e.preventDefault(); profondeur = 0; $("#depot").hidden = true;
  if (e.dataTransfer.files[0]) envoyer(e.dataTransfer.files[0]);
});

/* Date d'une carte, en clair : « fin T2 2026 (30/06/2026) ». Les fichiers
   de l'Arcep sont nommés 2026_T2_couv_974_ZEOP_4G_data.gpkg. */
function periode(date, nom) {
  const m = /^(\d{4})_T(\d)_/.exec(nom || "");
  const d = /^(\d{4})-(\d{2})-(\d{2})/.exec(date || "");
  const t = m ? `T${m[2]} ${m[1]}` : d ? `T${Math.ceil(Number(d[2]) / 3)} ${d[1]}` : "";
  return t ? `fin ${t}${d ? ` (${d[3]}/${d[2]}/${d[1]})` : ""}` : (date || "");
}
// Même territoire, même opérateur, même technologie, autres trimestres.
function trimestresVoisins(nom) {
  const cle = (n) => { const m = /^\d{4}_T\d_(.+)$/.exec(n || ""); return m ? m[1] : null; };
  const c = cle(nom);
  if (!c) return [];
  return listeFichiers.filter((f) => cle(f.nom) === c).sort((a, b) => b.nom.localeCompare(a.nom));
}

async function ouvrir(id, apres, variante) {
  montrerOnglet("analyse");
  $("#accueil").hidden = true;
  $("#btn-analyser").disabled = true;
  $("#chargement").hidden = false;
  try {
    const { tache } = await post("/api/ouvrir", { id, variante: variante || null });
    const j = await suivre(tache, (t) => {
      $("#chargement-msg").textContent = t.message || "Ouverture de la carte";
      if (t.ecoule > 2) afficherProgression(t, "Ouverture de la carte");
    });
    etat.jeu = j;
    reinitialiserAnalyse();
    antEffacer();
    definirSelection(null);
    etat.analyseLancee = null;
    etat.toutLeFichier = false;
    const a = j.attributs;
    const per = periode(a.date, j.nom);
    etat.periode = per;
    $("#fichier-actif").innerHTML = `<b>${echapper([a.operateur_commercial, a.techno, per].filter(Boolean).join(" · ") || j.nom)}</b>`;
    $("#fichier-actif").title = j.nom;
    const freres = trimestresVoisins(j.nom);
    $("#bloc-fichier").innerHTML = `<h2>Carte</h2><dl class="infos">
      <dt>Opérateur</dt><dd>${echapper(a.operateur_commercial || "?")}</dd>
      <dt>Technologie</dt><dd>${echapper(a.techno || "?")} ${j.binaire ? "(sans niveaux)" : ""}</dd>
      <dt>Date de la carte</dt><dd>${freres.length > 1
        ? `<span class="choix-trimestre"><select id="sel-trimestre" aria-label="Changer de trimestre">${freres.map((f) => `<option value="${f.id}" ${f.nom === j.nom ? "selected" : ""}>${echapper(periode(null, f.nom))}${f.prepare ? "" : " (à analyser)"}</option>`).join("")}</select></span>`
        : `${echapper(per || "?")}`}</dd>
    </dl>
    <details class="plus-infos"><summary>Fichier, système et grille</summary><dl class="infos">
      <dt>Fichier</dt><dd>${echapper(j.nom)}</dd>
      <dt>Système</dt><dd>${echapper(j.crs)}</dd>
      ${textePixel(j)}
    </dl></details>${j.national ? `<p class="national-info">${j.message ? echapper(j.message) : `Carte nationale : analysée une fois pour toutes, tuile par tuile, sur une grille de ${nf(j.resolution_native)} m. En vue d'ensemble, seules les mailles suspectes sont dessinées ; toutes les mailles apparaissent en zoomant.`}</p>` : ""}`;
    if ($("#sel-trimestre")) $("#sel-trimestre").addEventListener("change", (e) => ouvrir(e.target.value));
    $("#bd-carte").textContent = per || "?";
    $("#bandeau-dates").hidden = false;
    $("#bd-photo-l").hidden = true;
    etat.national = !!j.national;
    if (carteChargee && carte.getLayer("couverture")) carte.removeLayer("couverture");
    if (carteChargee && carte.getSource("couverture")) carte.removeSource("couverture");
    if (carteChargee && carte.getLayer("apercu")) carte.removeLayer("apercu");
    if (carteChargee && carte.getSource("apercu")) carte.removeSource("apercu");
    etat.tuiles = null;
    // À l'ouverture : seulement la couverture, au pixel près, en tuiles (mêmes
    // couleurs et mêmes calques par niveau qu'après l'analyse). Les mailles et
    // les anomalies n'apparaissent qu'après « Lancer l'analyse », qui ne
    // repose pas de deuxième couche de couverture par-dessus.
    etat.tuilesBase = j.tuiles || (j.prepare && j.prepare.tuiles) || null;
    if (etat.tuilesBase) poserTuiles(etat.tuilesBase, 0);
    // France : le champ des mailles reprend la taille déjà calculée, pour que
    // « Lancer l'analyse » l'ouvre sans recalcul.
    if (j.national && j.pas_prepares && j.pas_prepares.length && !j.pas_prepares.includes(Number($("#pas").value))) {
      $("#pas").value = j.pas_prepares[0]; majPas();
    }
    quandCarte(() => carte.fitBounds(j.emprise, { padding: 40, duration: apres ? 0 : 600 }));
    $("#bloc-progression").hidden = true;
    $("#btn-analyser").disabled = false;
    if (j.prepare) {
      // Une carte préparée peut avoir d'autres mailles que 500 m (la France
      // entière est conseillée à 1 000 m) : le champ reprend sa vraie taille,
      // pour que « Lancer l'analyse » retrouve le calcul déjà fait.
      const pasPrepare = j.prepare.resume && Number(j.prepare.resume.pas);
      if (pasPrepare && pasPrepare !== Number($("#pas").value)) { $("#pas").value = pasPrepare; majPas(); }
      $("#anom-info").textContent = "Lancez l'analyse pour voir les zones suspectes.";
    }
    majReglages();
    majNational();
    if (apres) apres();
  } catch (e) {
    alerte(`Ouverture impossible : ${e.message}`);
    if (!etat.jeu) $("#accueil").hidden = false;
  }
  $("#chargement").hidden = true;
}

function reinitialiserAnalyse() {
  Object.assign(etat, { analyse: null, resume: null, anomalies: [], objets: null, choisi: null, objetChoisi: null, mailles: null });
  quandCarte(() => {
    carte.getSource("mailles").setData(VIDE);
    carte.getSource("objets").setData(VIDE);
    carte.setFilter("choisi", ["==", ["get", "i"], -1]);
  });
  $("#bloc-resume").hidden = true;
  $("#btn-export").disabled = true;
  $("#compte-anomalies").textContent = "";
  $("#liste-anomalies").innerHTML = "";
  $("#anom-info").textContent = "Lancez une analyse pour voir les zones suspectes.";
  $("#detail").hidden = true;
  $("#detail-vide").hidden = false;
}

/* -------------------------------------------------------------- réglages -- */

const valeurReglage = (cle) => etat.seuils[cle] ?? (etat.defauts ? etat.defauts[cle] : null);
const formatReglage = (r, v) => (r.max <= 1 && r.min >= 0.5 && !r.unite ? `${nf(100 * v)} %` : `${nf(v, r.pas < 1 ? 1 : 0)}${r.unite ? ` ${r.unite}` : ""}`);

// Position (en %) d'une valeur sur la graduation d'un curseur de réglage.
const pos = (r, v) => (100 * (v - r.min)) / (r.max - r.min);

function renduReglages() {
  if (!etat.defauts) return;
  let typePrec = null;
  $("#reglages").innerHTML = REGLAGES.map((r) => {
    const v = valeurReglage(r.cle), d = etat.defauts[r.cle];
    const titre = r.type !== typePrec ? `<h3>${echapper(r.type)}</h3>` : "";
    typePrec = r.type;
    return `${titre}<div class="reglage" data-cle="${r.cle}">
      <label><span>${echapper(r.libelle)}</span><output>${formatReglage(r, v)}</output></label>
      <input type="range" min="${r.min}" max="${r.max}" step="${r.pas}" value="${v}" aria-label="${echapper(r.libelle)}">
      <div class="graduation"><span${pos(r, d) < 12 ? ' style="visibility:hidden"' : ""}>${formatReglage(r, r.min)}</span><span class="defaut" style="left:${pos(r, d)}%">défaut</span><span${pos(r, d) > 88 ? ' style="visibility:hidden"' : ""}>${formatReglage(r, r.max)}</span></div>
      <details><summary>Ce que change ce seuil</summary><p><b>Plus bas.</b> ${echapper(r.bas)}</p><p><b>Plus haut.</b> ${echapper(r.haut)}</p></details>
    </div>`;
  }).join("") + `<button class="btn petit" id="btn-defauts" type="button">Revenir aux réglages par défaut</button>`;
  $$("#reglages .reglage").forEach((el) => {
    const r = REGLAGES.find((x) => x.cle === el.dataset.cle);
    const input = $("input", el);
    input.addEventListener("input", () => {
      const v = Number(input.value);
      if (v === etat.defauts[r.cle]) delete etat.seuils[r.cle]; else etat.seuils[r.cle] = v;
      $("output", el).textContent = formatReglage(r, v);
      el.classList.toggle("modifie", r.cle in etat.seuils);
      majReglages();
    });
    el.classList.toggle("modifie", r.cle in etat.seuils);
  });
  $("#btn-defauts").addEventListener("click", () => {
    etat.seuils = {};
    etat.forme = "hexagone";
    $("#pas").value = 500;
    majPas();
    $("#exterieur").checked = true;
    majForme();
    renduReglages();
    majReglages();
  });
}

/* --------------------------------------------------- préréglages -- */
/* Jeux de réglages nommés, rangés sur le serveur. Tout le monde peut en
   appliquer un ; l'équipe connectée peut en créer, les ajuster (y compris
   les trois proposés), les renommer et les supprimer.
   Rien ne s'enregistre sans passer par un récapitulatif « avant → après »
   et un bouton de confirmation ; chaque enregistrement garde la version
   précédente, et le serveur refuse d'écraser une version qu'un autre membre
   de l'équipe aurait changée entre-temps. */
const presets = { liste: [], admin: false, raison: "", edition: null, base: null, corbeille: [] };

function recevoirPresets(r) {
  Object.assign(presets, { liste: r.presets || [], admin: !!r.admin, raison: r.raison || "", acces_actif: !!r.acces_actif,
    pertinence: r.pertinence || {}, corbeille: r.corbeille || [] });
  if (presets.base && !presets.liste.some((p) => p.id === presets.base)) presets.base = null;
}
async function chargerPresets() {
  try { recevoirPresets(await api("/api/presets")); } catch (e) { presets.liste = []; }
  renduPresets();
  if (etat.analyse) renduListe();
}

const memesSeuils = (a, b) => {
  const ka = Object.keys(a), kb = Object.keys(b);
  return ka.length === kb.length && ka.every((k) => Number(a[k]) === Number(b[k]));
};
// Seuils d'un préréglage sans ceux qui valent déjà la valeur par défaut.
const seuilsUtiles = (s) => Object.fromEntries(Object.entries(s || {}).filter(([k, v]) => etat.defauts && k in etat.defauts && Number(v) !== Number(etat.defauts[k])));
const poidsUtiles = (p) => Object.fromEntries(Object.entries(p || {}).filter(([, v]) => Number(v) !== 1));
const scoreDe = (p) => (p.score == null ? 0.9 : Number(p.score));
const memesReglages = (p) => memesSeuils(seuilsUtiles(p.seuils), etat.seuils) && memesSeuils(poidsUtiles(p.poids), poidsUtiles(etat.poids))
  && Math.abs(scoreDe(p) - etat.seuil) < 1e-9;

function presetCourant() {
  // Le préréglage choisi en dernier d'abord (deux préréglages peuvent avoir
  // les mêmes valeurs), sinon le premier qui correspond.
  const b = presets.liste.find((p) => p.id === presets.base);
  return (b && memesReglages(b) ? b : presets.liste.find(memesReglages)) || null;
}
const reglagesDOrigine = () => !Object.keys(etat.seuils).length && !Object.keys(poidsUtiles(etat.poids)).length && etat.seuil === 0.9;

// Liste lisible de ce qui change entre deux jeux de réglages.
function differences(avant, apres) {
  const lignes = [];
  const fmtS = (cle, v) => { const r = REGLAGES.find((x) => x.cle === cle); return r ? formatReglage(r, v) : nf(v, 2); };
  const sA = { ...etat.defauts, ...seuilsUtiles(avant.seuils) }, sB = { ...etat.defauts, ...seuilsUtiles(apres.seuils) };
  for (const r of REGLAGES) {
    if (Number(sA[r.cle]) !== Number(sB[r.cle])) lignes.push([`${r.type} : ${r.libelle.charAt(0).toLowerCase()}${r.libelle.slice(1)}`, fmtS(r.cle, sA[r.cle]), fmtS(r.cle, sB[r.cle])]);
  }
  const fx = (v) => (Number(v) === 0 ? "ignoré" : `× ${nf(v, 2)}`);
  for (const [k, l] of CRITERES_SCORE) {
    const a = (avant.poids || {})[k] ?? 1, b = (apres.poids || {})[k] ?? 1;
    if (Number(a) !== Number(b)) lignes.push([`Poids : ${l}`, fx(a), fx(b)]);
  }
  if (Math.abs(scoreDe(avant) - scoreDe(apres)) > 1e-9) lignes.push(["Score de signalement", nf(scoreDe(avant), 2), nf(scoreDe(apres), 2)]);
  return lignes;
}
const htmlDifferences = (l) => (l.length ? l.map(([q, a, b]) => `<li><span>${echapper(q)}</span> <s>${echapper(a)}</s> → <b>${echapper(b)}</b></li>`).join("")
  : `<li class="discret">Aucune valeur ne change.</li>`);
const reglagesActuels = () => ({ seuils: { ...etat.seuils }, poids: poidsUtiles(etat.poids), score: etat.seuil });

// Petit indicateur de pertinence d'un type d'anomalie (notre avis, de 1 à 3).
function pastillePertinence(type) {
  const p = (presets.pertinence || {})[type];
  if (!p) return "";
  return `<span class="pertinence p${p.niveau}" title="Pertinence (notre avis) : ${p.niveau} sur 3. ${echapper(p.texte)}">${"●".repeat(p.niveau)}${"○".repeat(3 - p.niveau)}</span>`;
}

const datePreset = (d) => (!d || d === "origine" ? "version d'origine" : String(d).replace(/^(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d).*/, "$3/$2/$1 à $4 h $5"));

function renduPresets() {
  if (!etat.defauts) return;
  const sel = $("#preset");
  const c = presetCourant();
  if (c) presets.base = c.id;
  const base = presets.liste.find((p) => p.id === presets.base) || null;
  const perso = !reglagesDOrigine() && !c;
  const integres = presets.liste.filter((p) => p.integre), equipe = presets.liste.filter((p) => !p.integre);
  const opt = (p) => `<option value="${echapper(p.id)}">${echapper(p.nom)}${p.modifie ? " (ajusté)" : ""}</option>`;
  sel.innerHTML = `<option value="">Par défaut</option>`
    + (integres.length ? `<optgroup label="Proposés">${integres.map(opt).join("")}</optgroup>` : "")
    + (equipe.length ? `<optgroup label="De l'équipe">${equipe.map(opt).join("")}</optgroup>` : "")
    + (perso ? `<option value="perso">${base ? `« ${echapper(base.nom)} » modifié (non enregistré)` : "Réglages personnalisés"}</option>` : "");
  sel.value = c ? c.id : perso ? "perso" : "";
  $("#preset-admin").hidden = !presets.admin;
  $("#preset-modifier").disabled = !c || !!c.integre;
  $("#preset-supprimer").disabled = !c || !!c.integre;
  $("#preset-supprimer").title = c && c.integre ? "Les préréglages proposés ne se suppriment pas (on peut toujours revenir à leur version d'origine)." : "Mettre ce préréglage à la corbeille (récupérable)";
  let info = c ? `<b>${echapper(c.nom)}.</b> ${echapper(c.description || "")}`
    : perso ? "" : "Réglages d'origine : tous les critères comptent autant, signalement à partir d'un score de 0,90.";
  if (c && c.modifie) info += ` <span class="discret">Ajusté par l'équipe le ${echapper(datePreset(c.maj))}${c.auteur ? ` (${echapper(c.auteur)})` : ""}.</span>`;
  if (!presets.admin && presets.acces_actif) info += ` <a href="/connexion?suite=/outil">Se connecter</a> pour créer ou ajuster un préréglage.`;
  $("#preset-info").innerHTML = info;
  $("#preset-info").hidden = !info;

  // Changements non enregistrés par rapport au préréglage de départ.
  const formOuvert = !$("#preset-form").hidden;
  const modifs = perso && !formOuvert;
  $("#preset-modifs").hidden = !modifs;
  if (modifs) {
    const d = differences(base || { seuils: {}, poids: {}, score: 0.9 }, reglagesActuels());
    $("#preset-modifs-titre").innerHTML = base ? `Modifié depuis <b>« ${echapper(base.nom)} »</b>, pas encore enregistré :` : "Modifié depuis les réglages d'origine, pas encore enregistré :";
    $("#preset-diff").innerHTML = htmlDifferences(d);
    $("#preset-maj").hidden = !presets.admin || !base;
    $("#preset-maj").textContent = base ? `Enregistrer dans « ${base.nom} »…` : "";
    $("#preset-copie").hidden = !presets.admin;
    $("#preset-revenir").textContent = base ? `Revenir à « ${base.nom} »` : "Revenir aux réglages d'origine";
  }
  // Versions précédentes (et original des préréglages proposés).
  const vs = base && presets.admin ? (base.versions || []).map((v) => ({ ...v, origine: v.maj === "origine" })) : [];
  const h = base && base.original && base.modifie && !vs.some((v) => v.origine) ? [{ ...base.original, maj: "origine", auteur: "", origine: true }, ...vs] : vs;
  $("#preset-histo").hidden = !h.length;
  if (h.length) {
    $("#preset-histo-titre").textContent = `Versions précédentes de « ${base.nom} » (${h.length})`;
    $("#preset-versions").innerHTML = h.map((v, i) => `<li><span>${v.origine ? "<b>Original</b> (livré avec l'outil)" : `${echapper(datePreset(v.maj))}${v.auteur ? `, ${echapper(v.auteur)}` : ""}`}</span>
      <span class="discret">${differences(v, base).length} différence(s) avec la version actuelle</span>
      <button class="btn petit" type="button" data-version="${i}">Charger</button></li>`).join("");
    $$("#preset-versions [data-version]").forEach((b) => b.addEventListener("click", () => {
      const v = h[Number(b.dataset.version)];
      appliquerValeurs(v);
      presets.base = base.id;
      renduPresets();
      $("#preset-modifs").scrollIntoView({ behavior: "smooth", block: "nearest" });
    }));
  }
  $("#preset-corbeille").hidden = !presets.admin || !presets.corbeille.length;
  $("#preset-corbeille-titre").textContent = `Préréglages supprimés (${presets.corbeille.length})`;
  $("#preset-supprimes").innerHTML = presets.corbeille.map((p) => `<li><span>${echapper(p.nom)}</span> <span class="discret">supprimé le ${echapper(datePreset(p.supprime))}</span>
    <button class="btn petit" type="button" data-recuperer="${echapper(p.id)}">Récupérer</button></li>`).join("");
  $$("#preset-supprimes [data-recuperer]").forEach((b) => b.addEventListener("click", async () => {
    try { recevoirPresets(await post(`/api/presets/${encodeURIComponent(b.dataset.recuperer)}/recuperer`, {})); renduPresets(); } catch (err) { alerte(err.message); }
  }));
}

// Met des valeurs dans les curseurs (sans rien enregistrer).
function appliquerValeurs(p) {
  const avant = signature(parametres());
  etat.seuils = p ? seuilsUtiles(p.seuils) : {};
  etat.poids = p ? { ...poidsUtiles(p.poids) } : {};
  const score = p ? scoreDe(p) : 0.9;
  etat.seuil = score;
  $("#seuil").value = score;
  $("#seuil-val").textContent = nf(score, 2);
  appliquerSeuil();
  renduReglages();
  if (typeof renduScore === "function") renduScore();
  majReglages();
  if (etat.analyse) { renduListe(); renduResume(); }
  // Mêmes seuils que l'analyse affichée : seul le score change, on le refait
  // tout de suite (quelques secondes) plutôt que de relancer l'analyse.
  if (etat.analyse && !etat.calculEnCours && signature(parametres()) === etat.analyseLancee && avant === etat.analyseLancee) rescorer();
}

function appliquerPreset(id) {
  if (id === "perso") return;
  const p = presets.liste.find((x) => x.id === id) || null;
  presets.base = p ? p.id : null;
  fermerFormPreset();
  appliquerValeurs(p);
}

function fermerFormPreset() {
  $("#preset-form").hidden = true;
  presets.edition = null;
}

/* Le formulaire sert de récapitulatif : il montre exactement ce qui va être
   enregistré (avant → après) et n'enregistre qu'avec « Confirmer ».
   mode : "nouveau" | "maj" (nouvelles valeurs dans le préréglage de départ)
          | "renommer" (nom et texte seulement). */
function ouvrirFormPreset(mode) {
  const c = presetCourant();
  const base = presets.liste.find((p) => p.id === presets.base) || null;
  const cible = mode === "maj" ? base : mode === "renommer" ? c : null;
  if (mode !== "nouveau" && !cible) return;
  presets.edition = { mode, id: cible ? cible.id : null, version: cible ? cible.maj || null : null, nom: cible ? cible.nom : "" };
  $("#preset-form-titre").innerHTML = mode === "maj" ? `Nouvelle version de <b>« ${echapper(cible.nom)} »</b>`
    : mode === "renommer" ? `Renommer <b>« ${echapper(cible.nom)} »</b>` : base ? `Nouveau préréglage, à partir de « ${echapper(base.nom)} »` : "Nouveau préréglage";
  const d = mode === "maj" ? differences(cible, reglagesActuels()) : [];
  $("#preset-form-diff").innerHTML = mode === "maj" ? htmlDifferences(d) : "";
  $("#preset-form-diff").hidden = mode !== "maj";
  $("#preset-nom").value = mode === "nouveau" ? "" : cible.nom;
  $("#preset-nom").disabled = mode === "maj" || (cible && cible.integre);
  $("#preset-desc").value = (cible || base || {}).description || "";
  try { $("#preset-auteur").value = localStorage.getItem("carto-auteur") || ""; } catch (e) { /* stockage indisponible */ }
  $("#preset-form-aide").textContent = mode === "maj"
    ? (cible.integre ? "Cette version remplacera celle que tout le monde voit. L'original livré avec l'outil reste disponible dans « Versions précédentes »."
      : "Cette version remplacera celle que tout le monde voit. La version actuelle reste disponible dans « Versions précédentes ».")
      + " Pensez à mettre à jour le texte s'il décrit des valeurs."
    : mode === "renommer" ? "Seuls le nom et le texte changent ; les valeurs restent celles enregistrées."
    : "Sont enregistrés : les seuils (curseurs ci-dessous), les poids des critères (onglet Score) et le score de signalement actuels.";
  $("#preset-enregistrer").textContent = mode === "maj" ? "Confirmer la nouvelle version" : mode === "renommer" ? "Confirmer" : "Créer le préréglage";
  $("#preset-enregistrer").disabled = mode === "maj" && !d.length && ($("#preset-desc").value === (cible.description || ""));
  $("#preset-form").hidden = false;
  $("#preset-modifs").hidden = true;
  $("#preset-ok").hidden = true;
  if (mode !== "renommer") { $("#plus-reglages").open = true; $("#regler").checked = true; $("#reglages").hidden = false; }
  (mode === "nouveau" ? $("#preset-nom") : $("#preset-desc")).focus();
}

function confirmerPreset(msg) {
  const el = $("#preset-ok");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(confirmerPreset.t);
  confirmerPreset.t = setTimeout(() => { el.hidden = true; }, 9000);
}

$("#preset").addEventListener("change", (e) => {
  // Changer de préréglage avec des changements non enregistrés : on prévient.
  const base = presets.liste.find((p) => p.id === presets.base);
  if (presets.admin && !$("#preset-modifs").hidden && base && differences(base, reglagesActuels()).length
    && !window.confirm(`Vos changements de « ${base.nom} » ne sont pas enregistrés et seront perdus. Continuer ?`)) {
    renduPresets();
    return;
  }
  appliquerPreset(e.target.value);
});
$("#preset-nouveau").addEventListener("click", () => ouvrirFormPreset("nouveau"));
$("#preset-modifier").addEventListener("click", () => ouvrirFormPreset("renommer"));
$("#preset-maj").addEventListener("click", () => ouvrirFormPreset("maj"));
$("#preset-copie").addEventListener("click", () => ouvrirFormPreset("nouveau"));
$("#preset-revenir").addEventListener("click", () => {
  const base = presets.liste.find((p) => p.id === presets.base) || null;
  appliquerValeurs(base);
});
$("#preset-annuler").addEventListener("click", () => { fermerFormPreset(); renduPresets(); });
$("#preset-desc").addEventListener("input", () => {
  const e = presets.edition;
  if (e && e.mode === "maj") {
    const cible = presets.liste.find((p) => p.id === e.id);
    $("#preset-enregistrer").disabled = !differences(cible, reglagesActuels()).length && $("#preset-desc").value === (cible.description || "");
  }
});
$("#preset-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const ed = presets.edition || { mode: "nouveau" };
  const auteur = $("#preset-auteur").value.trim();
  try { localStorage.setItem("carto-auteur", auteur); } catch (err) { /* stockage indisponible */ }
  const cible = ed.id ? presets.liste.find((p) => p.id === ed.id) : null;
  const valeurs = ed.mode === "renommer" && cible ? { seuils: cible.seuils, poids: cible.poids, score: cible.score } : reglagesActuels();
  const corps = { nom: ed.mode === "nouveau" ? $("#preset-nom").value : ed.mode === "renommer" ? $("#preset-nom").value : ed.nom,
    description: $("#preset-desc").value, auteur, version: ed.version, ...valeurs };
  const b = $("#preset-enregistrer");
  b.disabled = true;
  try {
    const r = await post(ed.mode === "nouveau" ? "/api/presets" : `/api/presets/${encodeURIComponent(ed.id)}`, corps);
    recevoirPresets(r);
    if (ed.mode === "nouveau") {
      const cree = presets.liste.find((p) => !p.integre && p.nom.toLowerCase() === corps.nom.trim().replace(/\s+/g, " ").toLowerCase());
      if (cree) presets.base = cree.id;
    }
    fermerFormPreset();
    renduPresets();
    confirmerPreset(ed.mode === "maj" ? `Enregistré : nouvelle version de « ${ed.nom} », visible par tous. L'ancienne est gardée dans « Versions précédentes ».`
      : ed.mode === "renommer" ? "Enregistré." : `Préréglage « ${corps.nom.trim()} » créé, visible par tous.`);
  } catch (err) {
    if (err.status === 409) {
      // Quelqu'un a enregistré entre-temps : on recharge la liste sans
      // toucher aux curseurs, et on rouvre le récapitulatif à jour.
      await chargerPresets();
      if (ed.mode !== "nouveau") ouvrirFormPreset(ed.mode);
    }
    alerte(err.message);
  }
  b.disabled = false;
});
$("#preset-supprimer").addEventListener("click", async () => {
  const b = $("#preset-supprimer"), c = presetCourant();
  if (!c || c.integre) return;
  if (!b.classList.contains("confirmer")) {
    b.classList.add("confirmer");
    b.textContent = `Supprimer « ${c.nom} » ?`;
    setTimeout(() => { if (b.isConnected) { b.classList.remove("confirmer"); b.textContent = b.dataset.texte; } }, 5000);
    return;
  }
  b.classList.remove("confirmer");
  b.textContent = b.dataset.texte;
  try {
    recevoirPresets(await post(`/api/presets/${encodeURIComponent(c.id)}/supprimer`, { version: c.maj || null }));
    presets.base = null;
    renduPresets();
    confirmerPreset(`« ${c.nom} » est dans « Préréglages supprimés » : il se récupère en un clic.`);
  } catch (err) {
    if (err.status === 409) await chargerPresets();
    alerte(err.message);
  }
});
// Quitter la page avec un préréglage modifié et non enregistré.
window.addEventListener("beforeunload", (e) => {
  const base = presets.liste.find((p) => p.id === presets.base);
  if (presets.admin && base && !presetCourant() && differences(base, reglagesActuels()).length) { e.preventDefault(); e.returnValue = ""; }
});

function parametres() {
  return {
    jeu: etat.jeu && etat.jeu.jeu,
    zone: etat.selection,
    pas: Number($("#pas").value) || 500,
    forme: etat.forme,
    seuils: { ...etat.seuils },
    ignorer_exterieur: $("#exterieur").checked,
  };
}
const signature = (p) => JSON.stringify(p);
const reglagesParDefaut = () => !Object.keys(etat.seuils).length && etat.forme === "hexagone" && Number($("#pas").value) === 500 && $("#exterieur").checked;

let minuterieReglagesNat = null;
function majReglages() {
  if (etat.defauts) renduPresets();
  if (etat.national && etat.jeu) { clearTimeout(minuterieReglagesNat); minuterieReglagesNat = setTimeout(majNational, 600); }
  const p = parametres();
  const change = !etat.analyseLancee || signature(p) !== etat.analyseLancee;
  const btn = $("#btn-analyser");
  btn.textContent = !etat.analyse ? "Lancer l'analyse" : change ? "Relancer l'analyse avec ces réglages" : "Analyse à jour";
  btn.disabled = !etat.jeu || etat.calculEnCours || (!!etat.analyse && !change && !$("#controle").checked);
  const n = Object.keys(etat.seuils).length;
  const prepare = etat.jeu && etat.jeu.prepare;
  $("#etat-reglages").textContent = !etat.jeu ? "" : reglagesParDefaut() && !etat.selection
    ? (prepare ? "Réglages par défaut : l'analyse déjà préparée s'affiche aussitôt, sans recalcul." : "Réglages par défaut.")
    : `${n ? `${n} seuil${n > 1 ? "s" : ""} modifié${n > 1 ? "s" : ""}. ` : ""}${change ? "Un nouveau calcul est nécessaire." : ""}`;
  const opts = [n ? `${n} seuil${n > 1 ? "s" : ""} modifié${n > 1 ? "s" : ""}` : "", $("#exterieur").checked ? "" : "mer comprise", $("#controle").checked ? "contrôle activé" : ""].filter(Boolean);
  $("#plus-reglages-etat").textContent = opts.length ? `(${opts.join(", ")})` : "";
  majEstimation(change);
}

/* ------------------------------------------------- temps estimé -- */
/* Avant de lancer l'analyse : combien de temps elle prendra avec cette
   taille de maille et cette zone. Le serveur part de deux nombres connus
   d'avance (pixels et mailles) et se recale sur les durées réelles de ses
   dernières analyses, voir estimation.py. */
function duree(s) {
  if (s < 57.5) return `${s < 20 ? Math.max(1, Math.round(s)) : Math.round(s / 5) * 5} s`;
  if (s < 3570) { const m = Math.round(s / 60); return `${m} min`; }
  // Au-delà de 2 h, au quart d'heure : la précision réelle est de ±20 %.
  const tm = s > 7200 ? Math.round(s / 900) * 15 : Math.round(s / 60), h = Math.floor(tm / 60), m = tm % 60;
  return `${h} h${m ? ` ${String(m).padStart(2, "0")}` : ""}`;
}
let minuterieEstimation = null, numeroEstimation = 0;
function majEstimation(change) {
  clearTimeout(minuterieEstimation);
  const cibles = [$("#estimation"), $("#pas-temps")];
  if (!etat.jeu || (etat.analyse && !change)) { cibles.forEach((el) => { el.hidden = true; }); return; }
  minuterieEstimation = setTimeout(async () => {
    const n = ++numeroEstimation;
    const p = parametres();
    let r;
    try {
      r = await post("/api/estimer", { ...p, controle: $("#controle").checked });
    } catch (e) { cibles.forEach((el) => { el.hidden = true; }); return; }
    if (n !== numeroEstimation) return;
    if (etat.national) majNational();
    let court, long, alerte = false;
    etat.nationalACalculer = null;
    const btn = $("#btn-analyser");
    if (r.instantane && r.national) {
      court = long = `France entière à ${nf(p.pas)} m : déjà calculée, elle s'ouvre en quelques secondes.`;
      if (!btn.disabled) btn.textContent = `Ouvrir la France à ${nf(p.pas)} m`;
    } else if (r.instantane) {
      court = long = "Temps estimé : immédiat, l'analyse de toute la carte avec ces réglages est déjà prête.";
    } else if (r.national_a_calculer) {
      // France entière à une taille pas encore calculée : le calcul tourne en
      // arrière-plan, on donne sa durée et le bouton le propose.
      const l = r.national_a_calculer, e = l.estimation;
      alerte = true;
      if (l.en_cours) {
        court = long = `La France à ${nf(l.pas)} m est en cours de calcul : l'avancement est affiché dans le bloc « France entière ».`;
      } else if (!e.faisable) {
        court = long = `France entière à ${nf(l.pas)} m : ${fmtN(l.mailles)} mailles, trop pour la mémoire du serveur (environ ${go(e.memoire_o)}). Choisissez des mailles plus grandes, ou sélectionnez une région.`;
      } else {
        etat.nationalACalculer = l.pas;
        court = `France à ${nf(l.pas)} m : pas encore calculée, environ ${duree(e.secondes)} de calcul en arrière-plan.`;
        long = `<b>France entière à ${nf(l.pas)} m : environ ${duree(e.secondes)} de calcul</b> (entre ${duree(e.bas)} et ${duree(e.haut)}), en arrière-plan sur le serveur, puis ouverture en quelques secondes. `
          + `${fmtN(l.mailles)} mailles. ${r.peut_lancer ? "Le bouton ci-dessous lance le calcul." : ""} Une région sélectionnée, elle, se calcule tout de suite.`;
        if (!btn.disabled) btn.textContent = `Calculer la France à ${nf(l.pas)} m (≈ ${duree(e.secondes)})`;
      }
    } else if (r.impossible) {
      court = long = "La France entière se calcule en hexagones, sans contrôle par défauts injectés : sélectionnez une région pour ces réglages.";
      alerte = true;
    } else {
      const res = r.degrade ? `, raster dégradé à ${nf(r.resolution)} m pour tenir en mémoire` : ` à ${nf(r.resolution)} m`;
      court = `Temps estimé avec cette taille : environ ${duree(r.secondes)} (${nf(r.n_mailles)} mailles).`;
      long = `<b>Temps estimé : environ ${duree(r.secondes)}</b> (entre ${duree(r.bas)} et ${duree(r.haut)}). `
        + `${nf(r.n_mailles)} mailles, ${nf(r.pixels / 1e6, r.pixels < 1e7 ? 1 : 0)} millions de pixels${res}.`;
      if (r.n_mailles > 150000) { long += " Beaucoup de mailles : c'est le score qui prend le plus de temps, une taille plus grande l'accélère nettement."; alerte = true; }
      if (r.secondes > 1200) alerte = true;
      long += r.mesures_serveur ? ` Estimation recalée sur les ${r.mesures_serveur} dernières analyses de ce serveur.` : "";
    }
    if (r.en_cours && !etat.calculEnCours) long += " Un autre calcul est en cours sur le serveur : le vôtre commencera après.";
    $("#pas-temps").textContent = court;
    $("#estimation").innerHTML = long;
    cibles.forEach((el) => { el.hidden = false; el.classList.toggle("alerte", alerte); });
  }, 350);
}

/* -------------------------------------------------------- France entière -- */
/* Une carte nationale se calcule tuile par tuile, en arrière-plan sur le
   serveur, une fois par taille de mailles. Ce bloc montre, pour chaque
   taille, si elle est prête (ouverture en quelques secondes) ou combien de
   temps prendrait son calcul, d'après la vitesse mesurée du serveur
   (estimation.py, estimer_national), et permet de le lancer. */
let minuterieNational = null, numeroNational = 0;
const fmtN = (n) => (n >= 1e6 ? `${nf(n / 1e6, n < 1e7 ? 1 : 0)} million${n >= 2e6 ? "s" : ""} de` : nf(n >= 1e4 ? Math.round(n / 1000) * 1000 : n));
const go = (o) => `${nf(o / 1e9, o < 1e10 ? 1 : 0)} Go`;
function dateCourte(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/.exec(s || "");
  return m ? `le ${Number(m[3])}/${m[2]} à ${m[4]} h ${m[5]}` : "";
}
const ETAPES_NATIONALES = {
  debut: "Démarrage", lancement: "Démarrage", decoupage: "Étape 1 sur 4 : découpage du fichier en tuiles",
  raster: "Étape 2 sur 4 : rastérisation à 10 m", tuiles: "Étape 3 sur 4 : critères, tuile par tuile",
  assemblage: "Étape 4 sur 4 : score de toutes les mailles", enregistrement: "Enregistrement de l'analyse",
};
const texteSeuils = (s) => { const n = Object.keys(s || {}).length; return n ? ` avec ${n} seuil${n > 1 ? "s" : ""} modifié${n > 1 ? "s" : ""}` : ""; };

async function majNational() {
  clearTimeout(minuterieNational);
  const bloc = $("#bloc-national");
  if (!etat.jeu || !etat.national) { bloc.hidden = true; etat.nationalPanneau = null; return null; }
  bloc.hidden = false;
  const n = ++numeroNational;
  let p;
  try {
    p = await post("/api/national", { jeu: etat.jeu.jeu, seuils: etat.seuils, pas: Number($("#pas").value) || null });
  } catch (e) {
    $("#nat-contenu").innerHTML = `<p class="alerte-txt">${echapper(e.message)}</p>`;
    return null;
  }
  if (n !== numeroNational) return null;
  etat.nationalPanneau = p;
  renduNational(p);
  // Pendant un calcul, l'avancement se rafraîchit toutes les 5 s.
  minuterieNational = setTimeout(majNational, p.calcul && p.calcul.actif ? 5000 : 60000);
  return p;
}

// Les réglages avec lesquels la France sera calculée : ceux du volet
// (préréglage ou curseurs, taille des mailles). Les changer suffit pour
// calculer une autre France : chaque jeu de seuils a ses propres tailles.
function blocReglagesNational(p) {
  const c = presetCourant();
  const n = Object.keys(etat.seuils).length;
  const nom = c ? `préréglage « ${echapper(c.nom)} »` : n ? `${n} seuil${n > 1 ? "s" : ""} modifié${n > 1 ? "s" : ""} à la main` : "réglages d'origine";
  return `<div class="nat-reglages"><b>Calcul avec :</b> ${nom}, mailles de ${nf(Number($("#pas").value) || 500)} m.
    <a href="#" data-nat-regler>Changer</a><small>Choisissez un préréglage ou réglez les seuils et la taille des mailles plus bas dans ce volet : la liste ci-dessous se met à jour, et « Calculer » lance la France avec ces réglages. Les poids et le score de signalement s'appliquent à l'ouverture, sans recalcul.</small></div>`;
}

function renduNational(p) {
  const aff = etat.resume && etat.resume.national ? (etat.resume.national.variante || "_") : null;
  const prets = p.lignes.filter((l) => l.prete);
  const faisables = p.lignes.filter((l) => !l.prete && l.estimation.faisable);
  const maxS = Math.max(1, ...faisables.map((l) => l.estimation.haut));
  let html;
  const la = aff && p.lignes.find((l) => l.id === aff);
  if (la) {
    html = `<p class="nat-resume">Affichée : <b>mailles de ${nf(la.pas)} m</b>, ${fmtN(la.mailles)} mailles${la.duree_calcul_s ? `, calculée en ${duree(la.duree_calcul_s)}` : ""}${la.ouverture_s ? `, ouverte en ${duree(la.ouverture_s)}` : ""}. `
      + `${prets.length > 1 ? "Les autres tailles prêtes s'ouvrent en quelques secondes. " : ""}Une nouvelle taille se calcule en arrière-plan : la carte affichée reste utilisable pendant ce temps.</p>`;
  } else if (prets.length) {
    html = `<p class="nat-resume">${prets.length > 1 ? `${prets.length} tailles déjà calculées` : "Une taille déjà calculée"}${texteSeuils(p.seuils)} : elle${prets.length > 1 ? "s s'ouvrent" : " s'ouvre"} en quelques secondes. Les autres se calculent en arrière-plan.</p>`;
  } else {
    html = `<p class="nat-resume">Aucune taille de mailles encore calculée${texteSeuils(p.seuils)}. Le calcul tourne en arrière-plan sur le serveur ; la France s'ouvre ensuite en quelques secondes. En attendant, une région se calcule tout de suite (outils à gauche de la carte).</p>`;
  }
  $("#nat-sous-titre").innerHTML = sousTitreNational(p, prets, aff);
  html = blocReglagesNational(p) + html;
  if (p.calcul) html += blocCalculNational(p.calcul, p, aff);
  html += `<div class="nat-liste">${p.lignes.map((l) => ligneNationale(l, p, aff, maxS)).join("")}</div>`;
  if (!p.peut_lancer && p.raison) html += `<p class="aide garder">${echapper(p.raison)}</p>`;
  html += notesNational(p);
  $("#nat-contenu").innerHTML = html;
  // « Ouvrir » une taille déjà calculée : on règle la taille des mailles et
  // on lance l'analyse (instantanée, rien n'est recalculé).
  $$("#nat-contenu [data-nat-ouvrir]").forEach((b) => b.addEventListener("click", () => {
    const f = listeFichiers.find((x) => x.id === etat.jeu.jeu);
    const v = f && (f.variantes || []).find((x) => x.id === b.dataset.natOuvrir);
    if (v) { $("#pas").value = v.pas; majPas(); }
    definirSelection(null);
    lancerAnalyse();
  }));
  $$("#nat-contenu [data-nat-calculer]").forEach((b) => b.addEventListener("click", () => confirmerCalculNational(b, Number(b.dataset.natCalculer))));
  $$("#nat-contenu [data-nat-regler]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); $("#presets").scrollIntoView({ behavior: "smooth", block: "center" }); $("#preset").focus(); }));
  const arr = $("#nat-contenu [data-nat-arreter]");
  if (arr) arr.addEventListener("click", () => arreterNational(arr));
}

// Ligne sous le bouton « Charger la France entière » : ce qui est prêt,
// ou le calcul en cours, pour savoir avant même de dérouler.
function sousTitreNational(p, prets, aff) {
  if (p.calcul && p.calcul.actif) {
    const f = p.calcul.phase === "tuiles" && p.calcul.total ? ` ${Math.round((100 * p.calcul.fait) / p.calcul.total)} %` : "";
    return `<span class="nat-pulse"></span>Calcul en cours (mailles de ${nf(p.calcul.pas)} m)${f}`;
  }
  const la = aff && p.lignes.find((l) => l.id === aff);
  if (la) return `Affichée : mailles de ${nf(la.pas)} m · changer de taille`;
  if (prets.length) return `${prets.map((l) => `${nf(l.pas)} m`).join(", ")} ${prets.length > 1 ? "prêtes" : "prête"} · s'ouvre en quelques secondes`;
  return "Aucune taille calculée · voir les durées";
}

function ligneNationale(l, p, aff, maxS) {
  const e = l.estimation;
  const classes = ["nat-ligne"];
  let texte, action = "";
  if (l.prete) {
    classes.push("prete");
    if (l.id === aff) classes.push("affichee");
    texte = `<b>Prête</b> · s'ouvre en ${duree(l.ouverture_s || e.ouverture_s)}<small>calculée ${dateCourte(l.calcule_le)}${l.duree_calcul_s ? ` en ${duree(l.duree_calcul_s)}` : ""}</small>`;
    action = l.id === aff ? `<span class="nat-etiquette">Affichée</span>` : `<button class="btn petit" type="button" data-nat-ouvrir="${echapper(l.id)}">Ouvrir</button>`;
    if (l.ancienne) {
      // Calculée avant que les bandes fines se mesurent en pixels de la carte
      // d'origine : elle n'en contient presque pas. On propose de la refaire.
      classes.push("ancienne");
      const occupe = p.calcul && p.calcul.actif;
      const pourquoi = !p.peut_lancer ? p.raison : occupe ? "Un calcul de la France est déjà en cours : attendez sa fin." : "";
      texte += `<small class="nat-ancienne">Calculée avant la correction des bandes fines : à recalculer (≈ ${duree(e.secondes)}). En attendant, elle reste ouvrable.</small>`;
      action += ` <button class="btn petit" type="button" data-nat-calculer="${l.pas}" data-texte="Recalculer" ${pourquoi ? `disabled title="${echapper(pourquoi)}"` : ""}>Recalculer</button>`;
    }
  } else if (l.en_cours) {
    classes.push("en-cours");
    const c = p.calcul;
    const f = c && c.phase === "tuiles" && c.total ? c.fait / c.total : 0;
    texte = `<b>Calcul en cours</b>${c && c.reste_s ? `, reste environ ${duree(c.reste_s)}` : ""}<div class="nat-barre"><b style="width:${Math.round(100 * f)}%"></b></div><small>avancement détaillé ci-dessus</small>`;
  } else if (!e.faisable) {
    classes.push("impossible");
    texte = `Trop de mailles pour la mémoire du serveur<small>il faudrait environ ${go(e.memoire_o)}${p.memoire_dispo_o ? `, ${go(p.memoire_dispo_o)} disponibles` : ""}</small>`;
  } else {
    const occupe = p.calcul && p.calcul.actif;
    texte = `<b>≈ ${duree(e.secondes)}</b> de calcul${l.tuiles_faites ? `, reprise (${nf(l.tuiles_faites)} tuiles déjà faites)` : ""}`
      + `<div class="nat-barre" title="entre ${duree(e.bas)} et ${duree(e.haut)}"><i style="width:${Math.max(3, (100 * e.haut) / maxS)}%"></i><b style="width:${Math.max(2, (100 * e.secondes) / maxS)}%"></b></div>`
      + `<small>entre ${duree(e.bas)} et ${duree(e.haut)} · ${go(e.memoire_o)} de mémoire · ouverture ensuite en ${duree(e.ouverture_s)}</small>`;
    const pourquoi = !p.peut_lancer ? p.raison : occupe ? "Un calcul de la France est déjà en cours : attendez sa fin." : "";
    action = `<button class="btn petit" type="button" data-nat-calculer="${l.pas}" data-texte="Calculer" ${pourquoi ? `disabled title="${echapper(pourquoi)}"` : ""}>Calculer</button>`;
  }
  return `<div class="${classes.join(" ")}"><div class="nat-pas">${nf(l.pas)} m<small>${fmtN(l.mailles)} mailles</small></div><div class="nat-duree">${texte}</div><div class="nat-action">${action}</div></div>`;
}

function blocCalculNational(c, p, aff) {
  const pas = `${nf(c.pas)} m${texteSeuils(c.seuils)}`;
  const ligne = p.lignes.find((l) => l.cle === c.variante);
  const etape = ETAPES_NATIONALES[c.phase] || c.message || c.phase;
  if (c.actif) {
    const f = c.total ? c.fait / c.total : 0;
    return `<div class="nat-calcul"><b>Calcul en cours : France à ${pas}</b>`
      + `<div class="prog"><div class="prog-barre" style="width:${Math.round(100 * f)}%"></div></div>`
      + `${echapper(etape)}${c.total ? ` · ${nf(c.fait)} sur ${nf(c.total)}` : ""}${c.reste_s ? ` · reste environ ${duree(c.reste_s)}` : ""} · lancé il y a ${duree(c.depuis_s)}`
      + `<div class="ligne-boutons"><button class="btn petit" type="button" data-nat-arreter ${p.peut_lancer ? "" : "disabled"}>Arrêter</button></div>`
      + `<p class="aide garder">Vous pouvez fermer la page : le calcul continue sur le serveur. Arrêté ou interrompu, il reprend plus tard où il en était.</p></div>`;
  }
  if (["interrompu", "arrete", "erreur"].includes(c.phase)) {
    if (ligne && ligne.prete) return "";
    const quoi = c.phase === "erreur" ? `a échoué : ${echapper(c.message || "")}` : c.phase === "arrete" ? "a été arrêté" : "s'est interrompu (redémarrage du serveur, ou mémoire insuffisante)";
    const ou = c.total ? ` Il en était à : ${echapper((ETAPES_NATIONALES[c.etape] || "").replace(/^Étape \d sur 4 : /, ""))}, ${nf(c.fait)} sur ${nf(c.total)}.` : "";
    const reprise = ligne && !ligne.prete && ligne.estimation.faisable && p.peut_lancer
      ? `<div class="ligne-boutons"><button class="btn petit" type="button" data-nat-calculer="${ligne.pas}" data-texte="Reprendre où il en était">Reprendre où il en était (≈ ${duree(ligne.estimation.secondes)})</button></div>` : "";
    return `<div class="nat-calcul probleme"><b>Le calcul de la France à ${pas} ${quoi}.</b>${ou}${reprise}</div>`;
  }
  if (c.phase === "fini" && c.depuis_s < 2 * 86400 && ligne && ligne.prete && ligne.id !== aff) {
    return `<div class="nat-calcul fini"><b>La France à ${pas} est prête.</b> Elle s'ouvre en quelques secondes.`
      + `<div class="ligne-boutons"><button class="btn petit" type="button" data-nat-ouvrir="${echapper(ligne.id)}">Ouvrir la France à ${nf(c.pas)} m</button></div></div>`;
  }
  return "";
}

function notesNational(p) {
  const cal = p.calibrage || {};
  const calTxt = cal.source === "mesure" ? `Durées recalées sur ce serveur : ${nf(cal.par_tuile_s, 1)} s par tuile, mesurées sur ${nf(cal.tuiles)} tuiles.`
    : cal.source === "dates" ? `Durées recalées sur le dernier calcul de ce serveur : ${nf(cal.par_tuile_s, 1)} s par tuile en moyenne, sur ${nf(cal.tuiles)} tuiles.`
    : "Aucune France encore calculée sur ce serveur : durées estimées d'après une machine de référence, à un facteur 2 près. Elles se recalent toutes seules dès le premier calcul.";
  const ns = Object.keys(p.seuils || {}).length;
  return `<details class="nat-notes"><summary>D'où viennent ces durées</summary><ul>
    <li>La carte est découpée en ${nf(p.decoupage.n_tuiles)} tuiles de 25 km${p.decoupage.approx ? " environ" : ""}, lues à 10 m. Presque tout le temps passe à parcourir ces pixels, et c'est le même travail quelle que soit la taille des mailles : les durées sont donc proches d'une taille à l'autre.</li>
    <li>La taille des mailles change surtout leur nombre (${nf(p.surface_km2)} km² couverts${p.surface_connue ? "" : " environ"}), donc la mémoire nécessaire et le score final. Des mailles trop petites ne tiennent pas en mémoire.</li>
    <li>${p.decoupage.decoupe ? "Le découpage du fichier et la rastérisation sont déjà faits : ils servent à toutes les tailles." : "Le premier calcul découpe aussi le fichier et le rastérise (compté dans la durée) ; les suivants n'ont plus à le faire."}</li>
    <li>${calTxt}</li>
    <li>Sans recalcul : les poids du score (onglet Score) et le seuil de suspicion. ${ns ? `Vos ${ns} seuils par type modifiés comptent : avec eux, chaque taille est une France à part.` : "Changer les seuils par type demande un nouveau calcul de la France."}</li>
    <li>Un redémarrage du serveur interrompt le calcul ; le relancer reprend où il en était.</li>
  </ul></details>`;
}

async function confirmerCalculNational(b, pas) {
  const p = etat.nationalPanneau;
  const l = p && p.lignes.find((x) => x.pas === pas);
  if (!b.classList.contains("confirmer")) {
    b.classList.add("confirmer");
    b.textContent = `Confirmer : ≈ ${l ? duree(l.estimation.secondes) : "?"} de calcul`;
    setTimeout(() => { if (b.isConnected && !b.disabled) { b.classList.remove("confirmer"); b.textContent = b.dataset.texte || "Calculer"; } }, 6000);
    return;
  }
  b.disabled = true;
  b.textContent = "Lancement…";
  try {
    const r = await post("/api/national/lancer", { jeu: etat.jeu.jeu, pas, seuils: etat.seuils });
    etat.nationalPanneau = r;
    renduNational(r);
    clearTimeout(minuterieNational);
    minuterieNational = setTimeout(majNational, 3000);
    majReglages();
  } catch (e) {
    $("#nat-contenu").insertAdjacentHTML("afterbegin", `<p class="alerte-txt">${echapper(e.message)}</p>`);
    b.disabled = false;
    b.classList.remove("confirmer");
    b.textContent = b.dataset.texte || "Calculer";
  }
}

async function arreterNational(b) {
  if (!b.classList.contains("confirmer")) {
    b.classList.add("confirmer");
    b.textContent = "Confirmer l'arrêt";
    setTimeout(() => { if (b.isConnected) { b.classList.remove("confirmer"); b.textContent = "Arrêter"; } }, 6000);
    return;
  }
  b.disabled = true;
  try {
    const r = await post("/api/national/arreter", { jeu: etat.jeu.jeu, seuils: etat.seuils });
    renduNational(r);
    setTimeout(majNational, 3000);
  } catch (e) {
    $("#nat-contenu").insertAdjacentHTML("afterbegin", `<p class="alerte-txt">${echapper(e.message)}</p>`);
  }
}

function majForme() {
  $$("#forme button").forEach((b) => b.classList.toggle("actif", b.dataset.forme === etat.forme));
  $("#forme-aide").textContent = etat.forme === "carre"
    ? "Quatre voisines par les côtés et quatre par les coins, à des distances différentes : plus simple à lire, un peu moins juste pour l'écart au voisinage."
    : "Six voisines à égale distance : c'est la forme retenue par défaut.";
}
$$("#forme button").forEach((b) => b.addEventListener("click", () => { etat.forme = b.dataset.forme; majForme(); majPas(); majReglages(); }));
$("#regler").addEventListener("change", (e) => { $("#reglages").hidden = !e.target.checked; });
["#exterieur", "#controle", "#pas"].forEach((sel) => $(sel).addEventListener("change", majReglages));
$("#pas").addEventListener("input", () => { majPas(); majReglages(); });
$("#pas-defaut").addEventListener("click", () => { $("#pas").value = 500; majPas(); majReglages(); });

/* Ce que mesure la taille des mailles, en clair : la largeur d'un hexagone
   d'un côté plat à l'autre (c'est aussi la distance entre deux centres
   voisins). D'une pointe à l'autre, il est 15 % plus large. */
function majPas() {
  const p = Number($("#pas").value) || 500;
  const hexa = etat.forme !== "carre";
  const ha = (hexa ? (p * p * Math.sqrt(3)) / 2 : p * p) / 10000;
  $("#pas-defaut").hidden = p === 500;
  $(".schema-maille").hidden = !hexa;
  $("#pas-aide").textContent = hexa
    ? `${nf(p)} m d'un côté plat à l'autre (trait plein), ${nf((2 * p) / Math.sqrt(3))} m d'une pointe à l'autre (pointillé), ${nf(ha, ha < 10 ? 1 : 0)} ha par maille. Même taille partout, de la commune à la France entière.`
    : `Carrés de ${nf(p)} m de côté, ${nf(ha, ha < 10 ? 1 : 0)} ha par maille. Même taille partout.`;
}

/* ----------------------------------------------------------------- score -- */
/* L'heuristique complète : poids de chaque critère, poids de chaque
   détecteur, et règles d'explication par le terrain. Un changement ne
   refait pas les critères, seulement le score (quelques secondes). */

const CRITERES_SCORE = [
  ["bords_rectilignes", "Bords rectilignes"], ["zones_isolees", "Zones isolées"], ["bandes_fines", "Bandes fines"],
  ["transitions_brutales", "Transitions brutales"], ["micro_zones", "Morcellement"], ["ecart_voisinage", "Écart au voisinage"],
  ["densite_frontieres", "Densité de frontières (contexte)"],
];
const REGLES_UI = [
  { cle: "bati_part_min", libelle: "Part de bâti à partir de laquelle une maille est « bâtie »", min: 0.01, max: 0.4, pas: 0.01, fmt: (v) => `${nf(100 * v)} %` },
  { cle: "denivele_min_m", libelle: "Dénivelé à partir duquel le relief est « marqué »", min: 20, max: 800, pas: 10, fmt: (v) => `${nf(v)} m` },
  { cle: "attenuation", libelle: "Baisse du score d'une anomalie explicable", min: 0, max: 1, pas: 0.05, fmt: (v) => `${nf(100 * v)} %` },
];

function curseur(id, libelle, min, max, pas, v, fmt, defaut) {
  return `<div class="reglage ${v !== defaut ? "modifie" : ""}" data-id="${id}">
    <label><span>${echapper(libelle)}</span><output>${fmt(v)}</output></label>
    <input type="range" min="${min}" max="${max}" step="${pas}" value="${v}" aria-label="${echapper(libelle)}"></div>`;
}

function renduScore() {
  if (!etat.defauts) return;
  const fx = (v) => (v === 0 ? "ignoré" : `× ${nf(v, 2)}`);
  $("#poids-criteres").innerHTML = CRITERES_SCORE.map(([k, l]) => curseur(`p:${k}`, l, 0, 3, 0.25, etat.poids[k] ?? 1, fx, 1)).join("");
  $("#poids-modeles").innerHTML = etat.defauts.modeles.map((m) => curseur(`m:${m}`, m, 0, 1, 0.05, etat.poidsModeles[m] ?? 1, (v) => (v === 0 ? "ignoré" : nf(v, 2)), 1)).join("");
  const R = { ...etat.defauts.regles, ...etat.regles };
  $("#regles").innerHTML = `
    <label class="coche"><input type="checkbox" data-regle="bati" ${R.bati ? "checked" : ""}> Tenir compte du bâti</label>
    <label class="coche"><input type="checkbox" data-regle="relief" ${R.relief ? "checked" : ""}> Tenir compte du relief</label>
    ${REGLES_UI.map((r) => curseur(`r:${r.cle}`, r.libelle, r.min, r.max, r.pas, R[r.cle], r.fmt, etat.defauts.regles[r.cle])).join("")}`;
  $$("#poids-criteres .reglage, #poids-modeles .reglage, #regles .reglage").forEach((el) => {
    const [genre, cle] = el.dataset.id.split(/:(.*)/s);
    const input = $("input", el);
    input.addEventListener("input", () => {
      const v = Number(input.value);
      const cible = genre === "p" ? etat.poids : genre === "m" ? etat.poidsModeles : etat.regles;
      const def = genre === "r" ? etat.defauts.regles[cle] : 1;
      if (v === def) delete cible[cle]; else cible[cle] = v;
      const r = REGLES_UI.find((x) => x.cle === cle);
      $("output", el).textContent = genre === "r" ? r.fmt(v) : genre === "p" ? fx(v) : (v === 0 ? "ignoré" : nf(v, 2));
      el.classList.toggle("modifie", v !== def);
      majScore();
      if (genre === "p") renduPresets();
    });
  });
  $$("#regles input[data-regle]").forEach((c) => c.addEventListener("change", () => {
    const def = etat.defauts.regles[c.dataset.regle];
    const v = c.checked ? 1 : 0;
    if (v === def) delete etat.regles[c.dataset.regle]; else etat.regles[c.dataset.regle] = v;
    majScore();
  }));
  majScore();
}

function majScore() {
  const r = etat.resume;
  const attendu = JSON.stringify([etat.poids, etat.poidsModeles, etat.regles]);
  const actuel = r ? JSON.stringify([
    Object.fromEntries(Object.entries(r.poids || {}).filter(([, v]) => v !== 1)),
    Object.fromEntries(Object.entries(r.poids_modeles || {}).filter(([, v]) => v !== 1)),
    Object.fromEntries(Object.entries(r.regles || {}).filter(([k, v]) => etat.defauts && v !== etat.defauts.regles[k])),
  ]) : null;
  $("#btn-rescorer").disabled = !etat.analyse || etat.calculEnCours || attendu === actuel;
  $("#btn-rescorer").textContent = attendu === actuel ? "Score à jour" : "Recalculer le score";
  // Contexte du terrain
  const ctx = r && r.contexte;
  $("#btn-contexte").hidden = !!ctx || !etat.analyse;
  $("#ctx-etat").innerHTML = ctx
    ? `Contexte chargé : ${[ctx.bati, ctx.relief].filter(Boolean).map(echapper).join(" ; ")}.${ctx.erreurs && ctx.erreurs.length ? ` <span class="alerte-txt">${echapper(ctx.erreurs.join(" ; "))}</span>` : ""}`
    : "Le bâti (BD TOPO) et le relief (RGE ALTI) de l'IGN s'affichent dans le détail de chaque maille, à titre d'information. Ils sont téléchargés une fois par zone, puis gardés sur le serveur.";
  renduParts();
  renduSensibilite();
}

/* Courbe de sensibilité : nombre de mailles signalées selon le score de
   signalement, en tout et par type (calculée par le serveur à chaque score,
   voir Analyse.sensibilite). Échelle logarithmique : on lit aussi bien
   2 000 mailles à 0,50 que 5 à 0,99. */
function renduSensibilite() {
  const r = etat.resume, el = $("#sensibilite");
  if (!el) return;
  const S = r && r.sensibilite;
  if (!S) { el.innerHTML = `<p class="vide">${r ? "Relancez l'analyse pour obtenir la courbe." : "Lancez une analyse."}</p>`; return; }
  const W = 372, H = 190, g = 34, d = 8, h = 10, b = 26;
  const xs = (s) => g + ((s - 0.5) / 0.49) * (W - g - d);
  const max = Math.max(1, ...S.total);
  const ly = (n) => Math.log10(1 + n), ymax = ly(max);
  const ys = (n) => H - b - (ly(n) / ymax) * (H - b - h);
  const types = Object.entries(S.par_type).sort((a, c) => c[1][40] - a[1][40] || c[1][0] - a[1][0]);
  const ligne = (v) => v.map((n, k) => `${k ? "L" : "M"}${xs(S.seuils[k]).toFixed(1)},${ys(n).toFixed(1)}`).join("");
  const graduY = [0, 1, 10, 100, 1000, 10000, 100000, 1e6].filter((v) => v <= max * 1.01);
  const ix = Math.round((etat.seuil - 0.5) * 100);
  el.innerHTML = `<svg class="sensi" viewBox="0 0 ${W} ${H}" role="img" aria-label="Nombre de mailles signalées selon le score">
      ${graduY.map((v) => `<line x1="${g}" x2="${W - d}" y1="${ys(v)}" y2="${ys(v)}" class="grille"/><text x="${g - 4}" y="${ys(v) + 3}" text-anchor="end">${v >= 1000 ? `${nf(v / 1000)} k` : v}</text>`).join("")}
      ${[0.5, 0.6, 0.7, 0.8, 0.9, 0.99].map((s) => `<text x="${xs(s)}" y="${H - b + 13}" text-anchor="${s > 0.95 ? "end" : s < 0.55 ? "start" : "middle"}">${nf(s, 2)}</text>`).join("")}
      <text x="${W - d}" y="${H - 2}" text-anchor="end" class="titre-axe">score de signalement</text>
      ${types.map(([t, v]) => `<path d="${ligne(v)}" stroke="${COULEUR_COURBE[t] || "#999"}" class="courbe"/>`).join("")}
      <path d="${ligne(S.total)}" class="courbe total"/>
      <line class="curseur-seuil" x1="${xs(etat.seuil)}" x2="${xs(etat.seuil)}" y1="${h}" y2="${H - b}"/>
      <line class="survol" x1="0" x2="0" y1="${h}" y2="${H - b}" visibility="hidden"/>
      <rect class="zone-clic" x="${g}" y="${h}" width="${W - g - d}" height="${H - b - h}"/>
    </svg>
    <p class="sensi-lecture" id="sensi-lecture"></p>
    <div class="legende-courbes"><span><i class="total"></i>Toutes</span>${types.map(([t]) => `<span><i style="background:${COULEUR_COURBE[t] || "#999"}"></i>${echapper(t)}</span>`).join("")}</div>
    <table class="tab sensi-tab"><tr><th>Mailles signalées</th>${[0.8, 0.85, 0.9, 0.95].map((s) => `<th class="n">≥ ${nf(s, 2)}</th>`).join("")}</tr>
      ${[["Toutes", S.total], ...types].map(([t, v]) => `<tr><td>${echapper(t)}</td>${[30, 35, 40, 45].map((k) => `<td class="n">${nf(v[k])}</td>`).join("")}</tr>`).join("")}</table>`;
  const lecture = (k) => {
    const s = S.seuils[k];
    $("#sensi-lecture").innerHTML = `Score ≥ <b>${nf(s, 2)}</b> : <b>${nf(S.total[k])}</b> maille${S.total[k] > 1 ? "s" : ""}`
      + (types.length ? ` · ${types.filter(([, v]) => v[k]).map(([t, v]) => `${echapper(t)} ${nf(v[k])}`).join(" · ")}` : "");
  };
  lecture(Math.max(0, Math.min(S.seuils.length - 1, ix)));
  const svg = $("svg.sensi", el), zone = $(".zone-clic", el), survol = $(".survol", el);
  const indice = (ev) => {
    const pt = svg.getBoundingClientRect();
    const x = ((ev.clientX - pt.left) / pt.width) * W;
    return Math.max(0, Math.min(S.seuils.length - 1, Math.round(((x - g) / (W - g - d)) * 49)));
  };
  zone.addEventListener("mousemove", (ev) => {
    const k = indice(ev);
    survol.setAttribute("x1", xs(S.seuils[k])); survol.setAttribute("x2", xs(S.seuils[k])); survol.setAttribute("visibility", "visible");
    lecture(k);
  });
  zone.addEventListener("mouseleave", () => { survol.setAttribute("visibility", "hidden"); lecture(Math.round((etat.seuil - 0.5) * 100)); });
  zone.addEventListener("click", (ev) => {
    const s = S.seuils[indice(ev)];
    const curseur = $("#seuil");
    curseur.value = s;
    curseur.dispatchEvent(new Event("input"));
  });
}

function renduParts() {
  const r = etat.resume;
  if (!r || !r.parts) return;
  const P = r.parts;
  const lignes = Object.entries(P.par_type).sort((a, b) => b[1].n - a[1].n)
    .map(([t, v]) => `<tr><td>${echapper(t)}</td><td class="n">${nf(v.n)}</td><td class="n">${nf(100 * v.part, 2)} %</td></tr>`).join("");
  $("#parts").innerHTML = `
    <div class="chiffres">
      <div><b>${nf(100 * P.part_signalee, 1)} %</b><span>de la zone signalée</span></div>
      <div class="rouge"><b>${nf(P.signalees)}</b><span>mailles signalées</span></div>
    </div>
    <table class="tab"><tr><th>Type</th><th class="n">Mailles</th><th class="n">Part de la zone</th></tr>${lignes}</table>
    <p class="aide">Parts calculées sur les ${nf(P.comparees)} mailles comparées, au seuil de ${nf(etat.seuil, 2)} choisi dans l'onglet Analyse.</p>`;
}

$("#btn-rescorer").addEventListener("click", () => rescorer());
async function rescorer() {
  if (!etat.analyse) return;
  etat.calculEnCours = true;
  majScore();
  try {
    const { tache } = await post(`/api/analyse/${etat.analyse}/rescorer`, { poids: etat.poids, poids_modeles: etat.poidsModeles, regles: etat.regles });
    const r = await suivre(tache, (t) => afficherProgression(t, "Nouveau score"));
    const garde = etat.analyseLancee, tout = etat.toutLeFichier;
    reinitialiserAnalyse();
    etat.analyseLancee = garde;
    etat.toutLeFichier = tout;
    await chargerAnalyse(r);
  } catch (e) { alerte(`Le recalcul a échoué : ${e.message}`); }
  etat.calculEnCours = false;
  majScore();
}
$("#btn-poids-defaut").addEventListener("click", () => { etat.poids = {}; etat.poidsModeles = {}; etat.regles = {}; renduScore(); });
$("#btn-contexte").addEventListener("click", async () => {
  if (!etat.analyse) return;
  $("#btn-contexte").disabled = true;
  try {
    const aid = etat.analyse;
    const { tache } = await post(`/api/analyse/${aid}/contexte`, {});
    const res = await suivre(tache, (t) => { $("#ctx-etat").textContent = `${t.message} (${nf(100 * t.avancement)} %)`; });
    const r = { analyse: aid, resume: res.resume, tuiles: etat.tuiles };
    await chargerAnalyse(r);
  } catch (e) {
    $("#ctx-etat").innerHTML = `<span class="alerte-txt">Contexte indisponible : ${echapper(e.message)}</span>`;
  }
  $("#btn-contexte").disabled = false;
});
$("#masquer-expl").addEventListener("change", (e) => { etat.masquerExpl = e.target.checked; appliquerSeuil(); renduListe(); renduResume(); });
$("#clignoter").addEventListener("change", (e) => { etat.clignoter = e.target.checked; });

/* Rapport PDF : produit par le serveur, téléchargé à la fin. */
$$(".export-rapport").forEach((lien) => lien.addEventListener("click", async (ev) => {
  ev.preventDefault();
  if (!etat.analyse) return;
  try {
    const { tache } = await post(`/api/analyse/${etat.analyse}/rapport`, { n: Number(lien.dataset.n), explicables: !etat.masquerExpl, format: lien.dataset.format });
    montrerOnglet("analyse");
    const r = await suivre(tache, (t) => afficherProgression(t, "Rapport d'anomalies"));
    $("#bloc-progression").hidden = true;
    const a = document.createElement("a");
    a.href = r.url;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch (e) { alerte(`Le rapport n'a pas pu être produit : ${e.message}`); }
}));

/* --------------------------------------------------------------- analyse -- */

$("#seuil").addEventListener("input", (e) => {
  etat.seuil = Number(e.target.value);
  $("#seuil-val").textContent = nf(etat.seuil, 2);
  appliquerSeuil();
  renduPresets();
  renduSensibilite();
  if (etat.analyse) { renduListe(); renduResume(); }
});

$("#btn-analyser").addEventListener("click", () => lancerAnalyse());

async function lancerAnalyse() {
  if (!etat.jeu) return;
  const p = parametres();
  // France entière à une taille pas encore calculée : on ne lance pas une
  // analyse ordinaire, on renvoie vers la ligne du bloc « France entière »,
  // qui demande confirmation avant un calcul de plusieurs heures.
  if (etat.national && !p.zone && etat.nationalACalculer === p.pas) {
    const trouver = () => $(`#nat-contenu [data-nat-calculer="${p.pas}"]`);
    if (!trouver()) await majNational();
    const b = trouver();
    $("#bloc-national").open = true;
    $("#bloc-national").scrollIntoView({ behavior: "smooth", block: "start" });
    if (b && !b.disabled) confirmerCalculNational(b, p.pas);
    return;
  }
  etat.calculEnCours = true;
  majReglages();
  try {
    const { tache } = await post("/api/analyser", { ...p, controle: $("#controle").checked, seuil: etat.seuil, sans_limite: $("#sans-limite").checked });
    const r = await suivre(tache, (t) => afficherProgression(t, "Calcul en cours"));
    // L'analyse précédente reste affichée pendant le calcul ; on ne la
    // remplace qu'une fois la nouvelle prête.
    reinitialiserAnalyse();
    etat.analyseLancee = signature(p);
    etat.toutLeFichier = !p.zone;
    await chargerAnalyse(r);
  } catch (e) {
    alerte(`L'analyse a échoué : ${e.message}`);
  }
  etat.calculEnCours = false;
  majReglages();
  // Préréglage avec des poids : le score se refait aussitôt (quelques secondes).
  if (etat.analyse && Object.keys(poidsUtiles(etat.poids)).length) await rescorer();
}

async function chargerAnalyse(r) {
  $("#prog-msg").textContent = "Chargement des mailles";
  etat.analyse = r.analyse;
  etat.resume = r.resume;
  const [mailles, anomalies] = await Promise.all([
    api(`/api/analyse/${r.analyse}/mailles.geojson`),
    api(`/api/analyse/${r.analyse}/anomalies?seuil=0.5`),
  ]);
  etat.national = !!(r.resume && r.resume.national);
  etat.maillesBase = mailles;
  etat.mailles = mailles;
  etat.anomalies = anomalies;
  quandCarte(() => carte.getSource("mailles").setData(mailles));
  // La couverture de la carte préparée est déjà affichée au pixel près sur
  // toute la carte : on ne pose pas une deuxième couche identique par-dessus.
  if (etat.tuilesBase) majCouches();
  else if (r.tuiles) poserTuiles(r.tuiles, 0);
  else poserImage("couverture", r.image.url, r.image.coins);
  appliquerSeuil();
  $("#bloc-progression").hidden = true;
  $("#btn-export").disabled = false;
  majFondPhoto(r.analyse);
  if (etat.national) quandCarte(maillesVisibles);
  $("#export-xlsx").href = `/api/analyse/${r.analyse}/export.xlsx`;
  $("#export-gpkg").href = `/api/analyse/${r.analyse}/export.gpkg`;
  $("#export-csv").href = `/api/analyse/${r.analyse}/export.csv`;
  if (etat.mode === "objets") etat.objets = await api(`/api/analyse/${r.analyse}/objets`);
  remplirTypes();
  renduResume();
  renduListe();
  majReglages();
  majScore();
  chargerAvis();
  if (etat.national) majNational();
}

/* Carte nationale : deux millions de mailles ne s'envoient pas d'un coup.
   La vue d'ensemble montre les mailles suspectes de toute la France ; en
   zoomant, on ajoute toutes les mailles de la vue. */
let minuterieVue = null;
function maillesVisibles() {
  if (!etat.national || !etat.analyse) return;
  clearTimeout(minuterieVue);
  minuterieVue = setTimeout(async () => {
    const base = etat.maillesBase;
    if (carte.getZoom() < 10.5) {
      if (etat.mailles !== base) { etat.mailles = base; carte.getSource("mailles").setData(base); }
      return;
    }
    const b = carte.getBounds();
    const aid = etat.analyse;
    try {
      const vue = await api(`/api/analyse/${aid}/mailles.geojson?bbox=${[b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map((v) => v.toFixed(5)).join(",")}`);
      if (aid !== etat.analyse || !vue.features.length) return;
      const vus = new Set(vue.features.map((f) => f.properties.i));
      const tout = { type: "FeatureCollection", features: vue.features.concat(base.features.filter((f) => !vus.has(f.properties.i))) };
      etat.mailles = tout;
      carte.getSource("mailles").setData(tout);
    } catch (e) { /* vue suivante */ }
  }, 250);
}
carte.on("moveend", maillesVisibles);

const nAnomalies = () => (etat.mailles ? etat.mailles.features.filter((f) => f.properties.p0 >= etat.seuil && !(etat.masquerExpl && f.properties.x)).length : 0);

function renduResume() {
  const r = etat.resume;
  if (!r) return;
  const n = nAnomalies();
  const h = r.repartition_scores, max = Math.max(...h.slice(1), 1);
  const ctrl = r.controle && r.controle.length
    ? `<h2 style="margin-top:14px">Contrôle par défauts injectés</h2>
       <p class="discret">Défauts fabriqués dans des mailles saines, puis calcul relancé. Ne mesure que ce qu'on a fabriqué.</p>
       <table class="tab"><tr><th>Défaut</th><th class="n">Signalés</th><th class="n">Bon type</th><th class="n">Rang médian</th></tr>
       ${r.controle.map((c) => `<tr><td>${echapper(c.defaut)}</td><td class="n">${c.detectes}/${c.n}</td><td class="n">${c.bien_types}/${c.n}</td><td class="n">${nf(c.rang_median_pct, 1)} %</td></tr>`).join("")}</table>`
    : "";
  const objets = Object.entries(r.objets || {}).map(([t, v]) => `<dt>${echapper(t)}</dt><dd>${nf(v)}</dd>`).join("");
  $("#bloc-resume").hidden = false;
  $("#bloc-resume").innerHTML = `<h2>Résultat</h2>
    <div class="chiffres">
      <div><b>${nf(r.n_mailles)}</b><span>mailles de ${nf(r.pas)} m</span></div>
      <div><b>${nf(r.n_comparees)}</b><span>comparées</span></div>
      <div class="rouge"><b>${nf(n)}</b><span>score ≥ ${nf(etat.seuil, 2)}</span></div>
    </div>
    <div class="histo">${h.map((v, i) => `<i class="${i / 20 >= etat.seuil - 0.001 ? "haut" : ""}" style="height:${Math.min(100, (100 * v) / max)}%" title="${nf(i / 20, 2)} à ${nf((i + 1) / 20, 2)} : ${nf(v)} mailles"></i>`).join("")}</div>
    <div class="histo-ech"><span>score 0</span><span>répartition des scores</span><span>1</span></div>
    ${objets ? `<h2 style="margin-top:14px">Objets d'anomalie <a class="lien-code" href="/anomalies" target="_blank">définitions</a></h2><dl class="infos">${objets}</dl>` : ""}
    <dl class="infos" style="margin-top:10px">
      <dt>Résolution d'analyse</dt><dd>${nf(r.resolution)} m${r.resolution > r.resolution_native ? ` (dégradée, origine ${nf(r.resolution_native)} m)` : ""}</dd>
      <dt>Raster</dt><dd>${nf(r.raster[0])} × ${nf(r.raster[1])} pixels</dd>
      <dt>Surface d'une maille</dt><dd>${nf(r.aire_maille_km2, 3)} km²</dd>
      <dt>Durée du calcul</dt><dd>${nf(Object.values(r.durees).reduce((a, b) => a + b, 0), 1)} s</dd>
    </dl>
    ${r.resolution > r.resolution_native ? `<p class="aide">Zone étendue : la résolution a été dégradée. Pour un diagnostic fin, sélectionnez une région plus petite.</p>` : ""}
    ${ctrl}`;
  $("#compte-anomalies").textContent = n ? nf(n) : "";
}

/* ------------------------------------------------------------- anomalies -- */

function remplirTypes() {
  const types = etat.mode === "objets" ? Object.keys(COULEUR_TYPE) : Object.keys(etat.resume.types);
  const actuel = etat.filtreType;
  $("#filtre-type").innerHTML = `<option value="">Tous les types</option>` + types.map((t) => `<option ${t === actuel ? "selected" : ""}>${echapper(t)}</option>`).join("");
  if (!types.includes(actuel)) etat.filtreType = "";
}
$("#filtre-type").addEventListener("change", (e) => { etat.filtreType = e.target.value; appliquerSeuil(); renduListe(); });
$("#seules").addEventListener("change", (e) => { etat.seules = e.target.checked; majCouches(); });
$$("#mode-liste button").forEach((b) => b.addEventListener("click", async () => {
  $$("#mode-liste button").forEach((x) => x.classList.toggle("actif", x === b));
  etat.mode = b.dataset.mode;
  if (etat.mode === "objets" && !etat.objets && etat.analyse) etat.objets = await api(`/api/analyse/${etat.analyse}/objets`);
  remplirTypes();
  appliquerSeuil();
  renduListe();
}));

const listeFiltree = () => etat.anomalies.filter((a) => a.p0 >= etat.seuil && (!etat.filtreType || a.t === etat.filtreType) && !(etat.masquerExpl && a.x));

// Rareté affichée en comptes réels : « 3 sur 983 542 » plutôt qu'un pourcentage.
const rarete = (o) => (o.rare_total ? `<span title="${nf(o.rare_n)} objets de ce genre sur ${nf(o.rare_total)} dans la zone sont au moins aussi marqués">${nf(o.rare_n)} sur ${nf(o.rare_total)}</span>` : "");

// La liste est coupée à MAX_LISTE lignes pour rester fluide ; on le dit.
const MAX_LISTE = 600;
const reste = (n) => (n > MAX_LISTE ? `<li class="reste discret">${nf(n - MAX_LISTE)} lignes de plus, non affichées. Filtrez par type ou montez le seuil.</li>` : "");

function renduListe() {
  if (!etat.analyse) return;
  if (etat.mode === "objets") {
    const l = (etat.objets || []).filter((o) => !etat.filtreType || o.type === etat.filtreType);
    $("#anom-info").textContent = l.length ? `${nf(l.length)} objets d'anomalie, du plus rare au moins rare.` : "Aucun objet de ce type dans la zone.";
    $("#liste-anomalies").innerHTML = l.slice(0, MAX_LISTE).map((o) => `
      <li data-o="${o.id}" class="${o.id === etat.objetChoisi ? "choisi" : ""}">
        <span class="hex" style="background:${COULEUR_TYPE[o.type]}"></span>
        <span class="type">${echapper(o.type)}${o.forme === "trou" || o.forme === "îlot" ? ` <span class="discret">(${o.forme})</span>` : ""} ${pastillePertinence(o.type)}</span>
        <span class="score">${rarete(o)}</span>
        <span class="crit">${echapper(resumeObjet(o))}</span>
      </li>`).join("") + reste(l.length);
    $$("#liste-anomalies li[data-o]").forEach((li) => li.addEventListener("click", () => choisirObjet(Number(li.dataset.o), true)));
    return;
  }
  const l = listeFiltree();
  $("#anom-info").textContent = l.length
    ? `${nf(l.length)} mailles avec un score d'au moins ${nf(etat.seuil, 2)}, de la plus suspecte à la moins suspecte.`
    : "Aucune maille au-dessus du seuil. Baissez le seuil dans l'onglet Analyse.";
  $("#liste-anomalies").innerHTML = l.slice(0, MAX_LISTE).map((a) => `
    <li data-i="${a.i}" class="${a.i === etat.choisi ? "choisi" : ""} ${a.x ? "explicable" : ""}">
      <span class="hex" style="background:${a.x ? VERT[1] : couleurJS(a.p0)}"></span>
      <span class="type">${echapper(a.t)} ${pastillePertinence(a.t)} ${marqueAvis(a.i)}</span>
      <span class="score">${nf(a.p, 2)}</span>
      <span class="crit">${a.top.slice(0, 2).map(([k, pct]) => `${LIBELLES[k]} (top ${nf(Math.max(0.1, 100 * (1 - pct)), 1)} %)`).join(", ")}</span>
    </li>`).join("") + reste(l.length);
  $$("#liste-anomalies li[data-i]").forEach((li) => li.addEventListener("click", () => choisir(Number(li.dataset.i), true)));
}

function resumeObjet(o) {
  if (o.type === "Discontinuité rectiligne") return `${nf(o.longueur_m)} m en ligne droite, ${o.orientation}`;
  if (o.type === "Zone isolée") return `${nf(o.surface_m2)} m²`;
  if (o.type === "Bande fine") return `${nf(o.longueur_m)} m de long, ${nf(o.largeur_m)} m de large`;
  if (o.type === "Morcellement") return `${nf(o.confettis)} confettis, ${nf(o.surface_m2)} m² en tout`;
  return `environ ${nf(o.longueur_m || o.pixels * 5)} m de frontière sans palier`;
}

function voisin(sens) {
  const l = listeFiltree();
  if (!l.length) return;
  const k = l.findIndex((a) => a.i === etat.choisi);
  const n = k < 0 ? 0 : Math.max(0, Math.min(l.length - 1, k + sens));
  choisir(l[n].i, true);
}

/* ---------------------------------------------------------------- détail -- */

let detailCourant = null;

async function choisir(i, voler, objet) {
  etat.choisi = i;
  quandCarte(() => carte.setFilter("choisi", ["==", ["get", "i"], i]));
  $$("#liste-anomalies li[data-i]").forEach((li) => li.classList.toggle("choisi", Number(li.dataset.i) === i));
  montrerOnglet("detail");
  try {
    const d = await api(`/api/analyse/${etat.analyse}/maille/${i}`);
    if (etat.choisi !== i) return;
    detailCourant = d;
    etat.objetChoisi = objet ?? null;
    renduDetail(d);
    afficherObjets(d.objets);
    if (voler) carte.flyTo({ center: d.centre, zoom: Math.max(carte.getZoom(), 14), duration: 700 });
  } catch (e) {
    $("#detail").innerHTML = `<p class="bloc">${echapper(e.message)}</p>`;
  }
}

async function choisirObjet(id, voler) {
  const o = await api(`/api/analyse/${etat.analyse}/objet/${id}`);
  etat.objetChoisi = id;
  if (etat.choisi !== o.maille || !detailCourant) await choisir(o.maille, false, id);
  else { afficherObjets(detailCourant.objets); $$(".objets li").forEach((li) => li.classList.toggle("choisi", Number(li.dataset.o) === id)); montrerOnglet("detail"); }
  $$("#liste-anomalies li[data-o]").forEach((li) => li.classList.toggle("choisi", Number(li.dataset.o) === id));
  if (voler !== false) carte.flyTo({ center: o.centre, zoom: Math.max(carte.getZoom(), 15.5), duration: 700 });
}

function afficherObjets(objets) {
  quandCarte(() => carte.getSource("objets").setData({
    type: "FeatureCollection",
    features: (objets || []).map((o) => ({ type: "Feature", geometry: o.geometrie, properties: { id: o.id, type: o.type, couleur: COULEUR_TYPE[o.type], choisi: o.id === etat.objetChoisi } })),
  }));
}

function orthoIGN(e) {
  // Photo aérienne IGN sur la même emprise que la vignette (WMS raster, sans clé).
  const m = (lon, lat) => [lon * 20037508.34 / 180, Math.log(Math.tan((90 + lat) * Math.PI / 360)) * 6378137];
  const [x0, y0] = m(e[0], e[1]), [x1, y1] = m(e[2], e[3]);
  return `https://data.geopf.fr/wms-r/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS=ORTHOIMAGERY.ORTHOPHOTOS&STYLES=&CRS=EPSG:3857&BBOX=${x0},${y0},${x1},${y1}&WIDTH=480&HEIGHT=480&FORMAT=image/jpeg`;
}

// Présence de l'objet dans les autres cartes (autres opérateurs, autres
// trimestres), quand elles ont été comparées lors du précalcul.
function provenance(o) {
  const refs = o.references || [];
  if (!refs.length) return "";
  const moi = (etat.jeu.attributs || {}).operateur_commercial;
  const autresOp = refs.filter((r) => r.operateur !== moi), memeOp = refs.filter((r) => r.operateur === moi);
  const morceaux = [];
  if (autresOp.length) {
    const chez = autresOp.filter((r) => r.present).map((r) => r.operateur);
    morceaux.push(chez.length ? `aussi chez ${chez.join(", ")} : plutôt le terrain` : `absent chez ${autresOp.map((r) => r.operateur).join(", ")} : propre à cet opérateur`);
  }
  if (memeOp.length) {
    const avant = memeOp.filter((r) => r.present).map((r) => r.date.slice(0, 7));
    morceaux.push(avant.length ? `déjà présent en ${avant.join(", ")}` : `absent des trimestres précédents`);
  }
  return `<span class="provenance">${echapper(morceaux.join(" ; "))}</span>`;
}

function renduDetail(d) {
  $("#detail-vide").hidden = true;
  const el = $("#detail");
  el.hidden = false;
  const l = listeFiltree();
  const k = l.findIndex((a) => a.i === d.i);
  const fr = d.fractions;
  const bits = etat.surligner ? d.surligner : 0;
  const legende = SURLIGNAGE.filter(([b]) => d.surligner & b).map(([, c, t]) => `<span><i style="background:${c}"></i>${t}</span>`).join("");
  const objets = (d.objets || []).map((o) => `
    <li data-o="${o.id}" class="${o.id === etat.objetChoisi ? "choisi" : ""}">
      <span class="pastille" style="background:${COULEUR_TYPE[o.type]}"></span>
      <div class="o-tete">${echapper(o.type)}${o.forme === "trou" || o.forme === "îlot" ? ` (${o.forme})` : ""}<span>${rarete(o)}</span></div>
      <p>${echapper(o.texte)}</p>${provenance(o) ? `<p>${provenance(o)}</p>` : ""}
    </li>`).join("");
  const crits = d.criteres.map((c) => `
    <div class="critere ${c.part < 0.05 && !c.contexte ? "faible" : ""}">
      <div class="crit-tete"><b>${echapper(c.libelle)} <a class="lien-code" href="/anomalies#${PAGE_CRITERE[c.nom] || ""}" target="_blank">définition</a></b><span>${c.contexte ? "contexte" : `${nf(100 * c.part)} % du score, top ${nf(Math.max(0.1, 100 * (1 - c.percentile)), 1)} %`}</span></div>
      ${c.contexte ? "" : `<div class="crit-part"><i style="width:${Math.round(100 * c.part)}%"></i></div>`}
      <p class="${c.contexte ? "ctx" : ""}">${echapper(c.texte)}</p>
    </div>`).join("");
  el.innerHTML = `
    <div class="det-tete">
      <h2>Maille ${nf(d.i)}</h2>
      <div class="det-score"><b style="color:${d.cause ? VERT[1] : d.p0 >= etat.seuil ? couleurJS(d.p0) : "var(--encre)"}">${nf(d.p, 2)}</b><span>${d.cause ? `score baissé (détecteurs : ${nf(d.p0, 2)})` : "probabilité estimée"} <a class="lien-code" href="/detecteurs#du-score-à-la-probabilité-estimée" target="_blank">?</a></span></div>
      <div class="sous">${d.compare ? `${echapper(d.type)}, rang ${nf(d.rang)} sur ${nf(etat.resume.n_comparees)}` : "Maille non comparée (pas de couverture autour)"}</div>
    </div>
    <div class="nav-det">
      <button class="btn" id="d-prec" ${k <= 0 ? "disabled" : ""}>Précédente</button>
      <button class="btn" id="d-suiv" ${k < 0 || k >= l.length - 1 ? "disabled" : ""}>Suivante</button>
      <button class="btn" id="d-centrer">Centrer</button>
      <span class="rang">${k >= 0 ? `${k + 1} / ${l.length}` : ""}</span>
    </div>
    ${blocAvis(d)}
    ${d.type_texte ? `<div class="bloc"><p>${echapper(d.type_texte)}</p>${(presets.pertinence || {})[d.type] ? `<p class="aide garder">${pastillePertinence(d.type)} Pertinence (notre avis) : ${echapper(presets.pertinence[d.type].texte)}</p>` : ""}</div>` : ""}
    ${d.explication ? `<div class="bloc expl"><p>${echapper(d.explication)}</p></div>` : ""}
    ${d.contexte ? `<div class="bloc"><h2>Terrain <a class="lien-code" href="/anomalies#explicables" target="_blank">sources</a></h2><dl class="infos">
      <dt>Surface bâtie</dt><dd>${nf(100 * d.contexte.part_bati, 1)} %</dd>
      <dt>Bâtiments (BD TOPO)</dt><dd>${nf(d.contexte.n_batiments)}</dd>
      ${d.contexte.denivele !== null ? `<dt>Altitude (RGE ALTI)</dt><dd>${nf(d.contexte.alt_min)} à ${nf(d.contexte.alt_max)} m</dd><dt>Dénivelé dans la maille</dt><dd>${nf(d.contexte.denivele)} m</dd>` : ""}
    </dl></div>` : ""}
    ${objets ? `<div class="bloc" style="padding-bottom:6px"><h2>Ce qui a été trouvé <a class="lien-code" href="/code#objets" target="_blank">voir le code</a></h2><p class="discret">Objets d'anomalie de cette maille, du plus rare au moins rare. Cliquez pour les situer.</p></div><ul class="objets">${objets}</ul>` : ""}
    <div class="vign">
      <div class="paire">
        <figure><img alt="Couverture déclarée, pixels de la maille" src="/api/analyse/${etat.analyse}/maille/${d.i}.png?bits=${bits}"><figcaption>Couverture déclarée, pixels de ${nf(etat.resume.resolution)} m</figcaption></figure>
        <figure><img class="photo" alt="Photo aérienne IGN du même lieu" src="${orthoIGN(d.emprise_vignette)}" loading="lazy" data-essais="0" onerror="if (+this.dataset.essais < 4) { this.dataset.essais = +this.dataset.essais + 1; const s = this.src; setTimeout(() => { this.src = s + '&r=' + this.dataset.essais; }, 1200); }"><figcaption>Photo aérienne IGN, même emprise</figcaption></figure>
      </div>
      <div class="vign-ctrl"><span class="discret">Contour de la maille en noir</span>
        <label class="coche"><input type="checkbox" id="d-surl" ${etat.surligner ? "checked" : ""}> Surligner</label></div>
      ${legende ? `<div class="vign-leg">${legende}</div>` : ""}
    </div>
    <div class="bloc">
      <h2>Avis des trois détecteurs <a class="lien-code" href="/detecteurs" target="_blank">explication</a></h2>
      <div class="modeles">${Object.entries(d.p_modeles).map(([m, v]) => `<span>${m}</span><span class="jauge"><i style="width:${Math.round(100 * v)}%"></i></span><span style="text-align:right">${nf(v, 2)}</span>`).join("")}</div>
      <p class="aide">${d.consensus} détecteur${d.consensus > 1 ? "s" : ""} sur 3 au-dessus de 0,5. Le score est la moyenne des trois. <a class="lien-code" href="/code#score" target="_blank">voir le code</a></p>
    </div>
    <div class="bloc">
      <h2>Composition</h2>
      <div class="compo"><i style="width:${100 * fr.rien}%;background:#d6d0c4"></i><i style="width:${100 * fr.CL}%;background:#bed9d3"></i><i style="width:${100 * fr.BC}%;background:#68a09c"></i><i style="width:${100 * fr.TBC}%;background:#206068"></i></div>
      <div class="compo-leg"><span>aucune ${nf(100 * fr.rien)} %</span><span>limitée ${nf(100 * fr.CL)} %</span><span>bonne ${nf(100 * fr.BC)} %</span><span>très bonne ${nf(100 * fr.TBC)} %</span></div>
    </div>
    <div class="bloc" style="padding-bottom:6px"><h2>Justification <a class="lien-code" href="/code#critères" target="_blank">voir le code</a></h2><p class="discret">Critères classés par poids dans le score ECOD.</p></div>
    ${crits}`;
  $("#d-prec").addEventListener("click", () => voisin(-1));
  $("#d-suiv").addEventListener("click", () => voisin(1));
  $("#d-centrer").addEventListener("click", () => carte.flyTo({ center: d.centre, zoom: Math.max(carte.getZoom(), 14) }));
  $("#d-surl").addEventListener("change", (e) => { etat.surligner = e.target.checked; renduDetail(d); });
  $$(".objets li").forEach((li) => li.addEventListener("click", () => choisirObjet(Number(li.dataset.o), true)));
  brancherAvis(d);
}

/* ------------------------------------------------- avis des experts -- */
/* « Vraie anomalie », « fausse alerte », « je ne sais pas » sur chaque
   maille : gardé sur le serveur avec tous les critères de la maille, pour
   entraîner plus tard un modèle (export : /api/avis.csv). */
const AVIS = { vraie: ["Vraie anomalie", "✓"], fausse: ["Fausse alerte", "✗"], incertain: ["Je ne sais pas", "?"] };

async function chargerAvis() {
  if (!etat.analyse) return;
  try { etat.avis = await api(`/api/analyse/${etat.analyse}/avis`); } catch (e) { etat.avis = {}; }
  renduListe();
}
const marqueAvis = (i) => {
  const v = (etat.avis || {})[String(i)];
  return v ? `<span class="marque-avis ${v.verdict}" title="Avis donné : ${AVIS[v.verdict][0]}${v.commentaire ? ` (${echapper(v.commentaire)})` : ""}">${AVIS[v.verdict][1]}</span>` : "";
};

function blocAvis(d) {
  if (!d.compare) return "";
  const v = (etat.avis || {})[String(d.i)];
  return `<div class="bloc bloc-avis">
    <h2>Votre avis sur cette anomalie</h2>
    <div class="avis-boutons">${Object.entries(AVIS).map(([k, [lib, ic]]) => `<button class="btn petit avis-${k}${v && v.verdict === k ? " actif" : ""}" type="button" data-avis="${k}">${ic} ${lib}</button>`).join("")}</div>
    <input class="avis-comm" id="avis-comm" type="text" maxlength="500" placeholder="Pourquoi ? (facultatif : relief, limite de tuile, antenne…)" value="${v ? echapper(v.commentaire || "") : ""}">
    <p class="aide garder" id="avis-etat">${v ? `Avis enregistré le ${echapper(v.date || "")}. Cliquez un autre bouton pour le changer.` : "Votre réponse est gardée avec les critères de la maille, pour entraîner plus tard un modèle qui apprend à reconnaître les vraies anomalies."}</p>
  </div>`;
}

function brancherAvis(d) {
  $$(".bloc-avis [data-avis]").forEach((b) => b.addEventListener("click", async () => {
    const verdict = b.dataset.avis;
    try {
      const c = presetCourant();
      await post(`/api/analyse/${etat.analyse}/avis`, { maille: d.i, verdict, commentaire: $("#avis-comm").value, preset: c ? c.nom : "" });
      etat.avis = etat.avis || {};
      etat.avis[String(d.i)] = { verdict, commentaire: $("#avis-comm").value, date: new Date().toLocaleString("fr-FR") };
      $$(".bloc-avis [data-avis]").forEach((x) => x.classList.toggle("actif", x === b));
      $("#avis-etat").textContent = `Avis enregistré : ${AVIS[verdict][0]}. Merci !`;
      renduListe();
      chargerTousAvis();
    } catch (e) { alerte(e.message); }
  }));
}

/* ------------------------------------------------- onglet « Avis » -- */
/* Tous les avis en cours, toutes cartes : de quoi suivre la relecture et
   préparer l'entraînement d'un modèle supervisé (verdict = la cible). */
const tousAvis = { liste: [], comptes: {}, par_type: {}, par_carte: {}, peut_retirer: false, raison: "" };

async function chargerTousAvis() {
  try {
    Object.assign(tousAvis, await api("/api/avis"));
  } catch (e) {
    $("#avis-resume").innerHTML = `<p class="discret">Avis indisponibles : ${echapper(e.message)}</p>`;
    return;
  }
  tousAvis.liste = tousAvis.avis || [];
  renduTousAvis();
}

function optionsAvis(sel, valeurs, etiquette) {
  const garde = sel.value;
  sel.innerHTML = `<option value="">${etiquette}</option>` + valeurs.map(([v, l]) => `<option value="${echapper(v)}">${echapper(l)}</option>`).join("");
  sel.value = valeurs.some(([v]) => v === garde) ? garde : "";
}

function renduTousAvis() {
  const L = tousAvis.liste, c = tousAvis.comptes || {};
  const n = L.length;
  $("#compte-avis").textContent = n ? String(n) : "";
  // Si un mot de passe d'équipe est réglé, un visiteur peut donner un avis
  // mais pas lire ceux des autres. Sans mot de passe, tout est ouvert.
  const ferme = !!tousAvis.verrouille;
  $(".avis-actions").hidden = ferme;
  $(".filtres-avis").hidden = ferme;
  if (ferme) {
    $("#avis-resume").innerHTML = `<p class="discret">${echapper(tousAvis.raison || "Réservé à l'équipe.")}${tousAvis.acces_actif ? ` <a href="/connexion?suite=/outil">Se connecter</a>` : ""}</p>
      <p class="aide garder">Vous pouvez quand même donner votre avis sur une anomalie, dans son détail : il est enregistré pour l'équipe.</p>`;
    $("#avis-info").textContent = "";
    $("#liste-avis").innerHTML = "";
    return;
  }
  const vraies = c.vraie || 0, fausses = c.fausse || 0, incertains = c.incertain || 0;
  const types = Object.entries(tousAvis.par_type || {}).sort((a, b) => (b[1].vraie + b[1].fausse + b[1].incertain) - (a[1].vraie + a[1].fausse + a[1].incertain));
  const pct = (v, f) => (v + f ? `${nf((100 * v) / (v + f))} %` : "–");
  const MIN = 50;
  const pret = vraies >= MIN && fausses >= MIN;
  $("#avis-resume").innerHTML = n ? `
    <div class="avis-totaux">
      <span class="avis-pastille avis-vraie">✓ ${nf(vraies)} vraie${vraies > 1 ? "s" : ""}</span>
      <span class="avis-pastille avis-fausse">✗ ${nf(fausses)} fausse${fausses > 1 ? "s" : ""} alerte${fausses > 1 ? "s" : ""}</span>
      <span class="avis-pastille avis-incertain">? ${nf(incertains)} incertain${incertains > 1 ? "s" : ""}</span>
    </div>
    <table class="tab avis-tab"><tr><th>Type</th><th class="n">Vraies</th><th class="n">Fausses</th><th class="n" title="Je ne sais pas">Incertains</th><th class="n" title="Part de vraies anomalies parmi les avis tranchés (vraies + fausses)">Justes</th></tr>
      ${types.map(([t, v]) => `<tr><td>${echapper(t)}</td><td class="n">${nf(v.vraie)}</td><td class="n">${nf(v.fausse)}</td><td class="n">${nf(v.incertain)}</td><td class="n">${pct(v.vraie, v.fausse)}</td></tr>`).join("")}
      <tr class="total"><td>Tous</td><td class="n">${nf(vraies)}</td><td class="n">${nf(fausses)}</td><td class="n">${nf(incertains)}</td><td class="n">${pct(vraies, fausses)}</td></tr></table>
    <p class="aide garder">${pret ? "Assez d'avis pour un premier modèle supervisé ; plus il y a de cartes différentes, mieux il généralisera."
      : `Pour un premier modèle supervisé, visez au moins ${MIN} vraies anomalies et ${MIN} fausses alertes, sur plusieurs cartes et opérateurs : il en manque ${nf(Math.max(0, MIN - vraies))} et ${nf(Math.max(0, MIN - fausses))}. Les « je ne sais pas » ne servent pas à l'entraînement.`}</p>`
    : `<p class="discret">Aucun avis pour l'instant. Ouvrez une anomalie (onglet Détail) et cliquez « Vraie anomalie » ou « Fausse alerte ».</p>`;
  optionsAvis($("#avis-f-verdict"), Object.entries(AVIS).map(([k, [l]]) => [k, l]), "Tous les verdicts");
  optionsAvis($("#avis-f-type"), types.map(([t]) => [t, t]), "Tous les types");
  optionsAvis($("#avis-f-carte"), Object.entries(tousAvis.par_carte || {}).map(([f, v]) => [f, v.titre || f]), "Toutes les cartes");
  const fv = $("#avis-f-verdict").value, ft = $("#avis-f-type").value, fc = $("#avis-f-carte").value;
  const vus = L.filter((a) => (!fv || a.verdict === fv) && (!ft || (a.type || "Sans type") === ft) && (!fc || a.fichier === fc));
  $("#avis-info").textContent = n ? `${nf(vus.length)} avis affiché${vus.length > 1 ? "s" : ""} sur ${nf(n)}, du plus récent au plus ancien.` : "";
  const ici = etat.jeu ? etat.jeu.nom : null;
  $("#liste-avis").innerHTML = vus.slice(0, 500).map((a, k) => {
    const [lib, ic] = AVIS[a.verdict] || [a.verdict, ""];
    const memeCarte = a.fichier === ici;
    const lien = `/outil?carte=${encodeURIComponent(a.fichier)}&lon=${a.lon}&lat=${a.lat}`;
    return `<li class="avis-ligne" data-k="${k}">
      <span class="avis-pastille avis-${echapper(a.verdict)}" title="${echapper(lib)}">${ic}</span>
      <div class="avis-corps">
        <div><b>${echapper(a.type || "Sans type")}</b> ${pastillePertinence(a.type)} <span class="discret">· maille ${nf(a.maille)} · score ${a.score == null ? "–" : nf(a.score, 2)}</span></div>
        <div class="discret avis-carte">${echapper(a.titre || a.fichier)} · mailles de ${nf(a.pas)} m${a.preset ? ` · ${echapper(a.preset)}` : ""}</div>
        ${a.commentaire ? `<div class="avis-comm-txt">« ${echapper(a.commentaire)} »</div>` : ""}
        <div class="discret avis-date">${echapper(lib)} · ${echapper(a.date || "")}</div>
      </div>
      <div class="avis-btns">
        ${memeCarte ? `<button class="btn petit" type="button" data-voir="${k}">Voir</button>` : `<a class="btn petit" href="${lien}" target="_blank" rel="noopener" title="Ouvre cette carte à cet endroit dans un nouvel onglet">Ouvrir</a>`}
        ${tousAvis.peut_retirer ? `<button class="btn petit" type="button" data-retirer="${k}" data-texte="Retirer">Retirer</button>` : ""}
      </div>
    </li>`;
  }).join("") + (vus.length > 500 ? `<li class="reste">Et ${nf(vus.length - 500)} autres : filtrez, ou téléchargez le CSV.</li>` : "");
  $$("#liste-avis [data-voir]").forEach((b) => b.addEventListener("click", () => {
    const a = vus[Number(b.dataset.voir)];
    if (!etat.analyse) { alerte("Lancez d'abord l'analyse de cette carte."); return; }
    if (etat.resume && Number(etat.resume.pas) !== Number(a.pas)) {
      alerte(`Cet avis a été donné sur des mailles de ${nf(a.pas)} m ; l'analyse ouverte n'a pas la même taille. On va au même endroit.`);
    }
    allerAuPoint(a.lon, a.lat);
  }));
  $$("#liste-avis [data-retirer]").forEach((b) => b.addEventListener("click", async () => {
    if (!b.classList.contains("confirmer")) {
      b.classList.add("confirmer");
      b.textContent = "Confirmer ?";
      setTimeout(() => { if (b.isConnected) { b.classList.remove("confirmer"); b.textContent = b.dataset.texte; } }, 4000);
      return;
    }
    const a = vus[Number(b.dataset.retirer)];
    b.disabled = true;
    try {
      Object.assign(tousAvis, await post("/api/avis/retirer", { fichier: a.fichier, pas: a.pas, lon: a.lon, lat: a.lat }));
      tousAvis.liste = tousAvis.avis || [];
      renduTousAvis();
      if (a.fichier === ici) chargerAvis();
    } catch (e) { b.disabled = false; alerte(e.message); }
  }));
}
["#avis-f-verdict", "#avis-f-type", "#avis-f-carte"].forEach((s) => $(s).addEventListener("change", renduTousAvis));
$("#avis-actualiser").addEventListener("click", chargerTousAvis);

/* --------------------------------------------------------------- onglets -- */

function montrerOnglet(nom) {
  if (document.body.classList.contains("volet-replie") && nom !== "analyse") replier(false);
  $$(".onglet").forEach((o) => o.classList.toggle("actif", o.dataset.onglet === nom));
  $$(".page-volet").forEach((p) => { p.hidden = p.dataset.page !== nom; });
  if (nom === "avis") chargerTousAvis();
}
$$(".onglet").forEach((o) => o.addEventListener("click", () => montrerOnglet(o.dataset.onglet)));

/* Volet repliable : la carte prend toute la largeur. */
function replier(oui) {
  document.body.classList.toggle("volet-replie", oui);
  $("#replier").title = oui ? "Déplier le volet" : "Replier le volet";
  $("#replier").setAttribute("aria-label", $("#replier").title);
  const t0 = performance.now();
  const suivreTaille = () => { carte.resize(); if (performance.now() - t0 < 320) requestAnimationFrame(suivreTaille); };
  requestAnimationFrame(suivreTaille);
}
$("#replier").addEventListener("click", () => replier(!document.body.classList.contains("volet-replie")));

/* Accès direct à une maille par son numéro, celui qu'affichent le détail,
   les rapports PDF et l'export Excel. */
$("#aller-maille").addEventListener("submit", (e) => {
  e.preventDefault();
  const n = Number($("#num-maille").value);
  if (!etat.analyse || !Number.isInteger(n) || n < 0) return;
  choisir(n, true);
});

$("#btn-export").addEventListener("click", (e) => { e.stopPropagation(); $(".menu-liste").hidden = !$(".menu-liste").hidden; });
document.addEventListener("click", () => { $(".menu-liste").hidden = true; });

/* ------------------------------------------------------ lien direct -- */
/* /outil?carte=<nom du fichier>&maille=<n> ouvre directement une maille,
   ce qui permet aux pages d'explication de renvoyer vers un exemple réel.
   /outil?carte=<nom>&lon=<..>&lat=<..> (liens de l'export Excel) ouvre la
   maille qui contient ce point : un numéro de maille ne vaut que pour une
   analyse, une position vaut pour toutes. */
let repereLien = null;
async function allerAuPoint(lon, lat) {
  if (etat.analyse) {
    try {
      const { i } = await api(`/api/analyse/${etat.analyse}/maille_en?lon=${lon}&lat=${lat}`);
      if (Number.isInteger(i)) { choisir(i, true); return; }
    } catch (e) { /* on se contente de centrer la carte */ }
  }
  // Carte pas encore analysée, ou point hors des mailles : on centre la
  // carte sur le point et on y pose un repère.
  quandCarte(() => {
    carte.jumpTo({ center: [lon, lat], zoom: 15 });
    if (repereLien) repereLien.remove();
    repereLien = new maplibregl.Marker({ color: "#E07A2C" }).setLngLat([lon, lat]).addTo(carte);
  });
  $("#anom-info").textContent = "Le repère orange marque l'endroit du lien. Lancez l'analyse, ou sélectionnez une région autour, pour y voir les mailles.";
}

/* --------------------------------------------- antennes des opérateurs -- */
/* Sites mobiles déclarés à l'Arcep (data.arcep.fr/mobile/sites/), dessinés en
   triangles violets par-dessus la couverture. On montre d'office ceux de
   l'opérateur de la carte, en 4G ; les autres opérateurs se cochent. */
const ant = { donnees: null, techno: "4g", ops: new Set(), imports: [] };
const VIOLET = "#7b2cbf";

function antTrimestres() {
  const sel = $("#ant-trim");
  const garde = sel.value;
  const d = new Date();
  let a = d.getFullYear(), t = Math.floor(d.getMonth() / 3) + 1;
  const l = [];
  while (a > 2022 || (a === 2022 && t >= 3)) { l.push(`${a}_T${t}`); t -= 1; if (!t) { t = 4; a -= 1; } }
  const de = etat.jeu && /^(\d{4})-(\d{2})/.exec((etat.jeu.attributs || {}).date || "");
  const dn = etat.jeu && /(20\d\d)_T([1-4])/.exec(etat.jeu.nom || "");
  const carteT = de ? `${de[1]}_T${Math.ceil(Number(de[2]) / 3)}` : dn ? `${dn[1]}_T${dn[2]}` : null;
  sel.innerHTML = `<optgroup label="Sites déclarés à l'Arcep">${l.map((x) => `<option value="${x}">Arcep, ${x.replace("_", " ")}${x === carteT ? " (date de la carte)" : ""}</option>`).join("")}</optgroup>`
    + (ant.imports.length ? `<optgroup label="Calques importés">${ant.imports.map((i) => `<option value="import:${i.id}">${echapper(i.nom)} (${nf(i.n)})</option>`).join("")}</optgroup>` : "");
  // Le trimestre de la carte, sinon le dernier publié (un trimestre de retard).
  sel.value = garde && [...sel.options].some((o) => o.value === garde) ? garde : carteT && l.includes(carteT) ? carteT : l[Math.min(1, l.length - 1)];
}

async function antChargerImports() {
  try { ant.imports = (await api("/api/sites/imports")).imports || []; } catch (e) { ant.imports = []; }
  antRenduImports();
  antTrimestres();
}

function antRenduImports() {
  $("#ant-imports").innerHTML = ant.imports.map((i) => `<div class="ant-import-ligne"><span><b>${echapper(i.nom)}</b> · ${nf(i.n)} antennes</span>
    <button class="btn petit" type="button" data-ant-suppr="${i.id}" data-texte="Supprimer">Supprimer</button></div>`).join("");
  $$("[data-ant-suppr]").forEach((b) => b.addEventListener("click", async () => {
    if (!b.classList.contains("confirmer")) { b.classList.add("confirmer"); b.textContent = "Confirmer ?"; return; }
    try { ant.imports = (await post(`/api/sites/imports/${b.dataset.antSuppr}/supprimer`, {})).imports || []; antRenduImports(); antTrimestres(); }
    catch (e) { alerte(e.message); }
  }));
}

function antEffacer() {
  ant.donnees = null;
  ant.ops = new Set();
  quandCarte(() => { if (carte.getSource("antennes")) carte.getSource("antennes").setData(VIDE); });
  $("#ant-reglages").hidden = true;
  $("#ant-etat").textContent = "";
  antTrimestres();
}

function antImage() {
  if (carte.hasImage("triangle-antenne")) return;
  const n = 32, c = document.createElement("canvas");
  c.width = c.height = n;
  const x = c.getContext("2d");
  x.beginPath(); x.moveTo(n / 2, 3); x.lineTo(n - 3, n - 4); x.lineTo(3, n - 4); x.closePath();
  x.fillStyle = VIOLET; x.fill();
  x.lineWidth = 2.5; x.strokeStyle = "#ffffff"; x.stroke();
  carte.addImage("triangle-antenne", x.getImageData(0, 0, n, n), { pixelRatio: 2 });
}

function antCouche() {
  antImage();
  if (!carte.getSource("antennes")) {
    carte.addSource("antennes", { type: "geojson", data: VIDE });
    carte.addLayer({ id: "antennes", type: "symbol", source: "antennes", layout: {
      "icon-image": "triangle-antenne", "icon-allow-overlap": true, "icon-ignore-placement": true,
      "icon-size": ["interpolate", ["linear"], ["zoom"], 6, 0.45, 10, 0.75, 14, 1.1] } });
    carte.on("click", "antennes", (e) => {
      const p = e.features[0].properties;
      const t = [p.g4 && "4G", p.g5 && "5G", p.g35 && "dont 3,5 GHz"].filter(Boolean).join(", ") || "2G/3G seulement";
      new maplibregl.Popup({ offset: 10 }).setLngLat(e.features[0].geometry.coordinates)
        .setHTML(`<b>${echapper(p.op)}</b><br>${echapper(t)}`).addTo(carte);
    });
    carte.on("mouseenter", "antennes", () => { carte.getCanvas().style.cursor = "pointer"; });
    carte.on("mouseleave", "antennes", () => { carte.getCanvas().style.cursor = ""; });
  }
}

function antFiltre() {
  const f = ["all", ["in", ["get", "op"], ["literal", [...ant.ops]]]];
  if (ant.techno === "4g") f.push(["==", ["get", "g4"], true]);
  if (ant.techno === "5g") f.push(["==", ["get", "g5"], true]);
  if (ant.techno === "5g_3500") f.push(["==", ["get", "g35"], true]);
  if (carte.getLayer("antennes")) carte.setFilter("antennes", f);
}

function antRendu() {
  const d = ant.donnees;
  const champ = { "4g": "4g", "5g": "5g", "5g_3500": "5g_3500", tous: "sites" }[ant.techno];
  const total = d.comptes.filter((c) => ant.ops.has(c.operateur)).reduce((s, c) => s + c[champ], 0);
  $("#ant-ops").innerHTML = d.comptes.map((c) => `<label class="ant-op${d.de_la_carte.includes(c.operateur) ? " de-la-carte" : ""}">
      <input type="checkbox" value="${echapper(c.operateur)}" ${ant.ops.has(c.operateur) ? "checked" : ""}>
      <span>${echapper(c.operateur)}</span><b>${nf(c[champ])}</b></label>`).join("")
    || `<p class="aide garder">Aucun site dans cette zone pour ce trimestre.</p>`;
  $$("#ant-ops input").forEach((i) => i.addEventListener("change", () => {
    if (i.checked) ant.ops.add(i.value); else ant.ops.delete(i.value);
    antRendu();
  }));
  const rempl = ant.remplace && d.trimestre === ant.remplace.reel ? ` La liste ${ant.remplace.demande.replace("_", " ")} n'est pas encore publiée par l'Arcep : c'est la plus récente disponible.` : "";
  $("#ant-etat").textContent = `${nf(total)} site${total > 1 ? "s" : ""} affiché${total > 1 ? "s" : ""} sur ${nf(d.n)} dans la zone de la carte (${d.trimestre ? d.trimestre.replace("_", " ") : "calque importé"}).${rempl}`;
  quandCarte(antFiltre);
}

async function antCharger() {
  if (!etat.jeu) { $("#ant-etat").textContent = "Ouvrez d'abord une carte."; return; }
  const b = $("#ant-charger");
  b.disabled = true;
  const v = $("#ant-trim").value;
  const corps = {
    trimestre: v.startsWith("import:") ? "" : v, source: v.startsWith("import:") ? v : "", zone: /^97/.test((etat.jeu.attributs || {}).dept || "") ? "Outremer" : "Metropole",
    emprise: etat.jeu.emprise, dept: (etat.jeu.attributs || {}).dept, fichier: etat.jeu.nom, operateur: (etat.jeu.attributs || {}).operateur_commercial,
  };
  try {
    let r = await post("/api/sites", corps);
    if (r.tache) {
      $("#ant-etat").textContent = "Téléchargement de la liste des antennes depuis data.arcep.fr…";
      const fin = await suivre(r.tache, (t) => { $("#ant-etat").textContent = t.message || "Téléchargement…"; });
      const reel = fin && fin.trimestre;
      if (reel && reel !== corps.trimestre) {
        // Trimestre pas encore publié : le serveur a pris le plus récent avant.
        ant.remplace = { demande: corps.trimestre, reel };
        corps.trimestre = reel;
        antTrimestres();
        $("#ant-trim").value = reel;
      }
      r = await post("/api/sites", corps);
    }
    ant.donnees = r;
    ant.ops = new Set(r.de_la_carte.length ? r.de_la_carte : r.comptes.map((c) => c.operateur));
    const noms = r.operateurs;
    const geo = { type: "FeatureCollection", features: r.points.map(([lon, lat, op, dr]) => ({
      type: "Feature", geometry: { type: "Point", coordinates: [lon, lat] },
      properties: { op: noms[op], g4: (dr & 1) > 0, g5: (dr & 2) > 0, g35: (dr & 4) > 0 } })) };
    quandCarte(() => { antCouche(); carte.getSource("antennes").setData(geo); });
    $("#ant-reglages").hidden = false;
    antRendu();
  } catch (e) {
    $("#ant-etat").textContent = e.message;
  }
  b.disabled = false;
}

$("#ant-charger").addEventListener("click", antCharger);
$("#ant-importer").addEventListener("click", async () => {
  const f = $("#ant-fichier").files[0];
  if (!f) { $("#ant-etat").textContent = "Choisissez d'abord un fichier."; return; }
  const fd = new FormData();
  fd.append("fichier", f);
  $("#ant-etat").textContent = `Lecture de ${f.name}…`;
  try {
    const rep = await fetch("/api/sites/importer", { method: "POST", body: fd });
    const t = await rep.text();
    if (!rep.ok) { const m = t.match(/<p>(.*?)<\/p>/); throw new Error(m ? new DOMParser().parseFromString(m[1], "text/html").documentElement.textContent : `Erreur ${rep.status}`); }
    const r = JSON.parse(t);
    ant.imports = r.imports || [];
    antRenduImports();
    antTrimestres();
    $("#ant-trim").value = `import:${r.import.id}`;
    $("#ant-etat").textContent = `${r.import.nom} : ${nf(r.import.n)} antennes lues.`;
    if (etat.jeu) antCharger();
  } catch (e) { $("#ant-etat").textContent = e.message; }
});
antChargerImports();
$$("#ant-techno button").forEach((b) => b.addEventListener("click", () => {
  $$("#ant-techno button").forEach((x) => x.classList.toggle("actif", x === b));
  ant.techno = b.dataset.techno;
  if (ant.donnees) antRendu();
}));
antTrimestres();

(async function () {
  const q = new URLSearchParams(location.search);
  majForme();
  majPas();
  try {
    const [d] = await Promise.all([api("/api/defauts"), chargerListe()]);
    etat.defauts = { ...d.seuils, regles: d.regles, modeles: d.modeles };
    chargerPresets();
    chargerTousAvis();
    renduReglages();
    renduScore();
  } catch (e) { $("#accueil").hidden = false; return; }
  // Au premier passage, on ouvre directement la carte de référence (ou la
  // première carte préparée) au lieu d'afficher une fenêtre de choix.
  const nom = q.get("carte");
  // La France entière n'est jamais ouverte d'office : elle pèse plusieurs
  // Go en mémoire, on l'ouvre seulement quand on la choisit.
  const locales = listeFichiers.filter((x) => !x.national);
  const f = (nom && listeFichiers.find((x) => x.nom === nom))
    || locales.find((x) => x.prepare && /ZEOP_4G/.test(x.nom))
    || locales.find((x) => x.prepare) || locales[0];
  if (!f) { $("#accueil").hidden = false; return; }
  const maille = q.get("maille");
  const lon = Number(q.get("lon")), lat = Number(q.get("lat"));
  const point = q.get("lon") !== null && q.get("lat") !== null && Number.isFinite(lon) && Number.isFinite(lat);
  // Lien vers une maille ou un point (export Excel) : on lance l'analyse de
  // la carte (instantanée si elle est préparée), puis on va à l'endroit.
  const prepare = !!f.prepare && !f.national;
  ouvrir(f.id, point ? async () => { if (prepare) await lancerAnalyse(); allerAuPoint(lon, lat); }
    : maille !== null ? async () => { await lancerAnalyse(); choisir(Number(maille), true); } : null);
})();

