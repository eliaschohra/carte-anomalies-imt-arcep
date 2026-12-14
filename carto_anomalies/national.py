"""Analyse d'une carte nationale (la France entière), tuile par tuile.

Pourquoi un calcul à part : à 10 m, la France métropolitaine représente plus
de 5 milliards de pixels. Le calcul habituel tient tout le raster en mémoire
(La Réunion : 37 millions de pixels), ce qui est impossible ici ; l'ancienne
solution dégradait la résolution et agrandissait les mailles jusqu'à
plusieurs kilomètres, ce qui noyait les anomalies.

On garde donc exactement le même calcul, à 10 m et avec des mailles de
500 m, mais par morceaux :

1. découpage : le fichier est lu ligne par ligne, chaque polygone est rangé
   dans les tuiles qu'il touche (tuiles de 25 km, plus une marge de 3 km pour
   que chaque maille voie ses voisines) ;
2. rastérisation de chaque tuile à la résolution d'origine, et d'un aperçu
   national à 100 m ;
3. extérieur national : sur l'aperçu, l'absence de couverture reliée au bord
   de la carte (la mer, l'étranger) ; une tuile ne voit pas la côte, c'est
   l'aperçu qui le lui dit ;
4. critères et objets d'anomalie de chaque tuile, sur un maillage commun à
   toute la France (même origine), en gardant les mailles dont le centre est
   dans la tuile ;
5. assemblage : les mailles de toutes les tuiles sont réunies et notées
   ensemble par les trois détecteurs, comme pour une petite carte.

Chaque étape écrit ses résultats sur le disque : si le calcul est interrompu,
on le relance avec la même commande et il reprend où il en était.

    python -m carto_anomalies.national donnees/2026_T2_couv_metropole_OF_4G_data.gpkg

Le résultat est rangé avec les autres analyses préparées : l'outil l'ouvre
comme une petite carte.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import pickle
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyogrio
import shapely
from scipy import ndimage

from .descripteurs import ResultatDescripteurs, calculer_descripteurs
from .lecture import NIVEAUX, JeuCouverture, cote_source_m, estimer_grille_source, estimer_pixel_source, infos_fichier, resolution_calcul
from .maillage import PAS_DEFAUT, Maillage
from .objets import Objets
from .pipeline import Analyse, Parametres
from .rasterisation import EXTERIEUR, Grille, nettoyer_crenelage, rasteriser_niveaux
from .scoring import scorer

TUILE_M = 25_000.0
MARGE_M = 3_000.0
RES_APERCU = 100.0
TAILLE_NATIONALE_MO = 300  # au-delà, une carte se traite par tuiles
VERSION_DECOUPAGE = 2  # 2 : pixel d'origine estimé quelle que soit son orientation


def dossier_travail(gpkg: Path, racine: Path | None = None) -> Path:
    racine = racine or gpkg.parent / "national"
    return racine / gpkg.stem


# --------------------------------------------------------------------------
# Variantes : une France par taille de mailles (et par jeu de seuils)
# --------------------------------------------------------------------------
# Le découpage, les rasters et l'aperçu ne dépendent pas des mailles : ils
# sont faits une fois. Les critères de chaque taille vont dans leur propre
# dossier (variantes/p1000/...), si bien qu'une France à 500 m se calcule
# pendant que celle à 1 000 m reste consultable, et qu'on passe ensuite de
# l'une à l'autre sans rien recalculer.


def seuils_propres(seuils: dict | None) -> dict:
    from .descripteurs import SEUILS_DEFAUT

    return {k: float(v) for k, v in (seuils or {}).items() if k in SEUILS_DEFAUT and float(v) != float(SEUILS_DEFAUT[k])}


# Version des critères. Passée à 2 le 15 novembre 2026 : la largeur d'une
# bande fine se compte désormais en pixels de la carte d'origine (environ
# 43 x 62 m en métropole) et non plus en pixels de calcul de 10 m, ce qui
# empêchait toute bande d'exister en métropole. Une France calculée avant
# reste ouvrable, mais l'outil propose de la recalculer.
# Passée à 3 le 30 novembre 2026 : frontières droites légèrement inclinées
# recollées (la grille d'origine de la métropole est tournée en Lambert-93) et
# seuil par défaut des frontières droites ramené de 1 km à 500 m.
VERSION_CRITERES = 3

# Seuils par défaut en vigueur pour chaque version des critères : une France
# calculée avant garde le sens de ses réglages (voir app.variante_pour).
_DEFAUTS_V2 = {
    "rect_longueur_m": 1000.0, "isole_surface_min_m2": 400.0, "isole_ecart": 2, "bande_longueur_m": 150.0, "bande_largeur_px": 2,
    "bande_part": 0.7, "isole_part": 0.8, "rupture_longueur_m": 100.0, "morcel_min": 4, "voisinage_z": 3.0,
}
DEFAUTS_PAR_VERSION = {0: _DEFAUTS_V2, 1: _DEFAUTS_V2, 2: _DEFAUTS_V2}


def version_de_cle(cle: str | None) -> int:
    """Version des critères d'une variante d'après sa clé (0 : sans suffixe)."""
    import re

    m = re.search(r"-b(\d+)$", cle or "")
    return int(m[1]) if m else 0


def cle_variante(pas: float, seuils: dict | None = None, ancienne: bool = False) -> str:
    cle = f"p{float(pas):g}"
    s = seuils_propres(seuils)
    if s:
        cle += "-s" + hashlib.sha1(json.dumps(s, sort_keys=True).encode()).hexdigest()[:6]
    if not ancienne:
        cle += f"-b{VERSION_CRITERES}"
    return cle


def dossier_variante(travail: Path, cle: str | None) -> Path:
    """Dossier des critères d'une variante ; None : calcul d'avant les
    variantes, rangé directement dans le dossier de travail."""
    return Path(travail) if cle is None else Path(travail) / "variantes" / cle


def dossiers_variante(travail: Path, cle: str | None) -> tuple[Path, Path]:
    """(tuiles, rasters avec drapeaux) d'une variante."""
    d = dossier_variante(travail, cle)
    return d / "tuiles", d / "rasters"


class Suivi:
    """Avancement et durées du calcul, écrits sur le disque : le site les lit
    pour afficher la barre d'avancement et pour recaler ses estimations sur
    la vitesse réelle du serveur (durees.json)."""

    def __init__(self, travail: Path, cle: str, pas: float, seuils: dict | None):
        self.f_etat = Path(travail) / "calcul_en_cours.json"
        self.f_durees = Path(travail) / "durees.json"
        try:
            self.durees = json.loads(self.f_durees.read_text())
        except (OSError, ValueError):
            self.durees = {}
        self.cle = cle
        self.etat = {"pid": os.getpid(), "variante": cle, "pas": float(pas), "seuils": seuils_propres(seuils), "debut": time.time(),
                     "phase": "debut", "fait": 0, "total": 0, "reste_s": None, "message": "Démarrage"}
        self._ecrit = 0.0
        self.maj(force=True)

    def maj(self, phase=None, fait=None, total=None, reste_s=None, message=None, force=False, **autres):
        for k, v in (("phase", phase), ("fait", fait), ("total", total), ("reste_s", reste_s), ("message", message)):
            if v is not None:
                self.etat[k] = v
        self.etat.update(autres)
        if force or time.time() - self._ecrit > 3:
            self.ecrire()

    def ecrire(self):
        self.etat["maj"] = time.time()
        self._ecrit = time.time()
        for f, contenu in ((self.f_etat, self.etat), (self.f_durees, self.durees)):
            try:
                tmp = f.with_suffix(".tmp")
                tmp.write_text(json.dumps(contenu, ensure_ascii=False, indent=1))
                tmp.replace(f)
            except OSError:
                pass

    def ajouter(self, cle: str, secondes: float, variante: bool = False):
        """Cumule la durée d'une tuile : la moyenne reste juste même si le
        calcul est interrompu puis repris."""
        d = self.durees.setdefault("variantes", {}).setdefault(self.cle, {}) if variante else self.durees
        c = d.setdefault(cle, {"s": 0.0, "n": 0})
        c["s"] = round(c["s"] + secondes, 2)
        c["n"] += 1

    def noter(self, cle: str, valeur, variante: bool = False):
        d = self.durees.setdefault("variantes", {}).setdefault(self.cle, {}) if variante else self.durees
        d[cle] = valeur


class _SansSuivi:
    def maj(self, *a, **k):
        pass

    ajouter = noter = ecrire = maj


# --------------------------------------------------------------------------
# Géométrie des tuiles
# --------------------------------------------------------------------------


@dataclass
class Decoupage:
    """Grille des tuiles, alignée sur la grille raster de toute la carte."""

    x0: float  # coin haut gauche de la grille raster nationale
    y1: float
    res: float
    tuile: float
    marge: float
    ni: int  # colonnes de tuiles (ouest -> est)
    nj: int  # lignes de tuiles (nord -> sud)

    @classmethod
    def pour(cls, emprise, res, tuile=TUILE_M, marge=MARGE_M) -> "Decoupage":
        g = Grille.depuis_emprise(emprise, res)
        tuile = round(tuile / res) * res
        marge = round(marge / res) * res
        x1, y0 = g.x0 + g.W * res, g.y1 - g.H * res
        return cls(g.x0, g.y1, res, tuile, marge, max(1, math.ceil((x1 - g.x0) / tuile)), max(1, math.ceil((g.y1 - y0) / tuile)))

    @property
    def grille(self) -> Grille:
        """Grille raster (virtuelle) de toute la carte."""
        return Grille(self.x0, self.y1, self.res, int(round(self.nj * self.tuile / self.res)), int(round(self.ni * self.tuile / self.res)))

    def coeur(self, i, j):
        """(minx, miny, maxx, maxy) de la tuile, sans marge."""
        return (self.x0 + i * self.tuile, self.y1 - (j + 1) * self.tuile, self.x0 + (i + 1) * self.tuile, self.y1 - j * self.tuile)

    def fenetre(self, i, j):
        x0, y0, x1, y1 = self.coeur(i, j)
        m = self.marge
        return (x0 - m, y0 - m, x1 + m, y1 + m)

    def tuiles_touchees(self, bounds):
        """Tuiles dont la fenêtre (avec marge) touche chaque boîte."""
        b = np.atleast_2d(bounds)
        i0 = np.floor((b[:, 0] - self.marge - self.x0) / self.tuile).astype(int)
        i1 = np.floor((b[:, 2] + self.marge - self.x0) / self.tuile).astype(int)
        j0 = np.floor((self.y1 - b[:, 3] - self.marge) / self.tuile).astype(int)
        j1 = np.floor((self.y1 - b[:, 1] + self.marge) / self.tuile).astype(int)
        return np.clip(i0, 0, self.ni - 1), np.clip(i1, 0, self.ni - 1), np.clip(j0, 0, self.nj - 1), np.clip(j1, 0, self.nj - 1)

    def origine_maillage(self):
        """Origine commune à tous les maillages de tuile."""
        return (self.x0, self.y1 - self.nj * self.tuile)


def _ecrire(chemin: Path, objet):
    tmp = chemin.with_suffix(chemin.suffix + ".tmp")
    with gzip.open(tmp, "wb", compresslevel=3) as f:
        pickle.dump(objet, f, protocol=pickle.HIGHEST_PROTOCOL)
    tmp.replace(chemin)


class _Lecteur(pickle.Unpickler):
    """Accepte les fichiers écrits quand ce module tournait sous le nom
    __main__ (lancement par « python -m » avant la correction)."""

    def find_class(self, module, name):
        if module == "__main__" and name in globals():
            return globals()[name]
        return super().find_class(module, name)


def _lire(chemin: Path):
    with gzip.open(chemin, "rb") as f:
        return _Lecteur(f).load()


# --------------------------------------------------------------------------
# 1. Découpage
# --------------------------------------------------------------------------


def decouper(gpkg: Path, travail: Path, tuile=TUILE_M, marge=MARGE_M, journal=print, suivi=None) -> dict:
    """Range chaque polygone dans les tuiles qu'il touche. Lit le fichier
    une ligne à la fois : la mémoire nécessaire est celle de la plus grosse
    ligne, pas celle du fichier."""
    suivi = suivi or _SansSuivi()
    t_debut = time.time()
    meta_f = travail / "meta.json"
    if meta_f.exists():
        meta = json.loads(meta_f.read_text())
        if meta.get("decoupe_finie") and meta.get("version") == VERSION_DECOUPAGE:
            return meta
        if meta.get("version") != VERSION_DECOUPAGE:
            # Calcul fait par une version qui se trompait sur le pixel
            # d'origine (3 à 8 m en métropole au lieu de ~42 x 61 m) : ses
            # rasters et ses tuiles sont à une autre résolution, on les jette.
            journal("Ancien calcul à une autre résolution : on repart de zéro.")
            for sous in ("rasters", "tuiles"):
                for f in (travail / sous).glob("*") if (travail / sous).exists() else []:
                    f.unlink()
            (travail / "apercu.npy").unlink(missing_ok=True)
    seaux = travail / "seaux"
    seaux.mkdir(parents=True, exist_ok=True)
    for f in seaux.glob("*.pkl"):
        f.unlink()  # découpage interrompu : on repart de zéro, c'est l'étape rapide
    info = infos_fichier(gpkg)
    if info["crs"] is None or info["crs"].is_geographic:
        raise ValueError("Le calcul national demande un fichier en coordonnées métriques (Lambert-93 pour la métropole).")

    # Le pixel d'origine se lit sur la première ligne.
    premiere = pyogrio.read_dataframe(gpkg, max_features=1)
    parts0 = shapely.get_parts(np.asarray(premiere.geometry.values))
    pixel = estimer_pixel_source(parts0[shapely.get_type_id(parts0) == 3])
    if pixel and pixel.get("escalier"):
        pixel["grille"] = estimer_grille_source(parts0[shapely.get_type_id(parts0) == 3], info["crs"])
    res = resolution_calcul(pixel)
    d = Decoupage.pour(info["emprise"], res, tuile, marge)
    if pixel and pixel.get("escalier"):
        journal(f"Pixel d'origine : {pixel['pas_x']:g} x {pixel['pas_y']:g} m, tourné de {pixel['angle']:g}° ; calcul à {res:g} m")
    journal(f"Découpage : {info['lignes']} lignes, {d.ni} x {d.nj} tuiles de {d.tuile / 1000:g} km")
    binaire = True
    for k in range(info["lignes"]):
        t = time.time()
        df = pyogrio.read_dataframe(gpkg, skip_features=k, max_features=1)
        if "niveau" in df.columns:
            code = NIVEAUX.get(str(df["niveau"].iloc[0] or "").upper())
        else:
            code = None
        if code is None:
            code = 3  # fichier sans niveaux (5G) : tout ce qui est couvert compte comme couvert
        else:
            binaire = False
        parts = shapely.get_parts(np.asarray(df.geometry.values))
        del df
        parts = parts[shapely.get_type_id(parts) == 3]
        if not len(parts):
            continue
        b = shapely.bounds(parts)
        i0, i1, j0, j1 = d.tuiles_touchees(b)
        paquets: dict[tuple, list] = {}
        simples = (i0 == i1) & (j0 == j1)
        for p in np.flatnonzero(simples):
            paquets.setdefault((int(i0[p]), int(j0[p])), []).append(parts[p])
        # Un polygone qui touche plusieurs tuiles est découpé à la fenêtre de
        # chacune (avec deux pixels de rab) : un grand aplat de très bonne
        # couverture n'est pas recopié en entier dans cent tuiles.
        for p in np.flatnonzero(~simples):
            for i in range(i0[p], i1[p] + 1):
                for j in range(j0[p], j1[p] + 1):
                    fx0, fy0, fx1, fy1 = d.fenetre(i, j)
                    if b[p, 0] >= fx0 and b[p, 2] <= fx1 and b[p, 1] >= fy0 and b[p, 3] <= fy1:
                        morceau = [parts[p]]
                    else:
                        c = shapely.clip_by_rect(parts[p], fx0 - 2 * res, fy0 - 2 * res, fx1 + 2 * res, fy1 + 2 * res)
                        if c.is_empty:
                            continue
                        morceau = [g for g in shapely.get_parts(c) if shapely.get_type_id(g) == 3]
                    if morceau:
                        paquets.setdefault((i, j), []).extend(morceau)
        for (i, j), geoms in paquets.items():
            with open(seaux / f"{i}_{j}.pkl", "ab") as f:
                pickle.dump((code, shapely.to_wkb(np.asarray(geoms, dtype=object))), f, protocol=pickle.HIGHEST_PROTOCOL)
        journal(f"  ligne {k + 1}/{info['lignes']} : {len(parts)} polygones, {len(paquets)} tuiles, {time.time() - t:.0f} s")
        ecoule = time.time() - t_debut
        suivi.maj("decoupage", k + 1, info["lignes"], ecoule / (k + 1) * (info["lignes"] - k - 1), f"Découpage du fichier, ligne {k + 1} sur {info['lignes']}")
    suivi.noter("decoupage_s", round(time.time() - t_debut, 1))
    suivi.noter("taille_mo", round(gpkg.stat().st_size / 1e6, 1))
    meta = {
        "fichier": gpkg.name,
        "taille": gpkg.stat().st_size,
        "crs": info["crs"].to_wkt(),
        "emprise": info["emprise"],
        "attributs": info["attributs"],
        "binaire": binaire,
        "res": res,
        "pixel_source": pixel,
        "version": VERSION_DECOUPAGE,
        "decoupage": d.__dict__,
        "decoupe_finie": True,
    }
    meta_f.write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    return meta


def lire_seau(travail: Path, i: int, j: int):
    """Polygones et niveaux d'une tuile."""
    f = travail / "seaux" / f"{i}_{j}.pkl"
    if not f.exists():
        return np.empty(0, dtype=object), np.empty(0, dtype=np.uint8)
    geoms, niveaux = [], []
    with open(f, "rb") as h:
        while True:
            try:
                code, wkb = pickle.load(h)
            except EOFError:
                break
            g = shapely.from_wkb(wkb)
            geoms.append(g)
            niveaux.append(np.full(len(g), code, dtype=np.uint8))
    if not geoms:
        return np.empty(0, dtype=object), np.empty(0, dtype=np.uint8)
    return np.concatenate(geoms), np.concatenate(niveaux)


_grilles_en_cours: dict = {}
_verrou_grilles = threading.Lock()


def _calculer_grille_globale(travail: Path, crs) -> dict | None:
    """Grille du pixel d'origine pour toute la carte nationale, retrouvée sur
    quelques tuiles réparties sur le territoire : plus les points sont
    éloignés, plus le pas est exact (un dix-millième d'erreur décalerait la
    grille de plusieurs pixels d'un bout à l'autre de la France)."""
    liste = tuiles_non_vides(travail)
    if not liste:
        return None
    # Tuiles moyennes plutôt que les plus lourdes : on n'a besoin que de
    # quelques centaines de morceaux par tuile.
    choix = [liste[k] for k in np.linspace(0, len(liste) - 1, min(10, len(liste))).astype(int)]
    morceaux = []
    for i, j in choix:
        try:
            parts, _ = lire_seau(travail, i, j)
        except Exception:
            continue
        if len(parts):
            morceaux.append(parts[np.linspace(0, len(parts) - 1, min(400, len(parts))).astype(int)])
        time.sleep(0.05)  # laisse respirer le site pendant ce calcul de fond
    if not morceaux:
        return None
    from .lecture import grille_affichage

    g = estimer_grille_source(np.concatenate(morceaux), crs, n_max=4000)
    return grille_affichage({"grille": g}, 10.0) if g else None


def grille_source_nationale(travail: Path, crs) -> dict | None:
    """Grille d'affichage d'une carte nationale, ou None tant qu'elle n'est
    pas connue. Ne bloque jamais une requête : le premier appel lance le
    calcul en arrière-plan (quelques secondes, une fois pour toutes,
    gardé dans grille_source.json) et la carte s'affiche sans calage d'ici
    là."""
    travail = Path(travail)
    f = travail / "grille_source.json"
    try:
        return json.loads(f.read_text()).get("grille")
    except (OSError, ValueError, AttributeError):
        pass
    with _verrou_grilles:
        if str(travail) in _grilles_en_cours:
            return None
        _grilles_en_cours[str(travail)] = True

    def calcul():
        try:
            g = _calculer_grille_globale(travail, crs)
            f.write_text(json.dumps({"grille": g}))
        except Exception as e:  # jamais bloquant : on dessine sans calage
            print(f"Grille du pixel d'origine introuvable pour {travail.name} : {e}", flush=True)
            try:
                f.write_text(json.dumps({"grille": None, "erreur": str(e)}))
            except OSError:
                pass

    threading.Thread(target=calcul, daemon=True, name="grille-source").start()
    return None


def jeu_region(gpkg: Path, travail: Path, bbox) -> JeuCouverture:
    """Polygones d'une région d'une carte nationale déjà découpée, sans
    relire le fichier. Chaque tuile ne fournit que son cœur (découpé au
    pixel près) : les marges se recouvrent d'une tuile à l'autre, et un même
    polygone compté deux fois s'annulerait à la rastérisation."""
    from pyproj import CRS

    meta = json.loads((travail / "meta.json").read_text())
    d = Decoupage(**meta["decoupage"])
    i0, i1, j0, j1 = d.tuiles_touchees([bbox])
    geoms, nivs = [], []
    for i in range(int(i0[0]), int(i1[0]) + 1):
        for j in range(int(j0[0]), int(j1[0]) + 1):
            x0, y0, x1, y1 = d.coeur(i, j)
            if x1 < bbox[0] or x0 > bbox[2] or y1 < bbox[1] or y0 > bbox[3]:
                continue
            parts, niv = lire_seau(travail, i, j)
            if not len(parts):
                continue
            c = shapely.clip_by_rect(parts, x0, y0, x1, y1)
            sous, idx = shapely.get_parts(c, return_index=True)
            garder = shapely.get_type_id(sous) == 3
            geoms.append(sous[garder])
            nivs.append(niv[idx[garder]])
    parts = np.concatenate(geoms) if geoms else np.empty(0, dtype=object)
    niveau = np.concatenate(nivs) if nivs else np.empty(0, dtype=np.uint8)
    pixel = dict(meta.get("pixel_source") or {}) or None
    if pixel and pixel.get("escalier"):
        try:
            pixel["grille"] = json.loads((Path(travail) / "grille_source.json").read_text()).get("grille")
        except (OSError, ValueError, AttributeError):
            pixel["grille"] = estimer_grille_source(parts, CRS.from_wkt(meta["crs"]))
    return JeuCouverture(Path(gpkg), CRS.from_wkt(meta["crs"]), parts, niveau, meta["binaire"], meta["res"], meta["attributs"], shapely.STRtree(parts), pixel)


def tuiles_non_vides(travail: Path):
    out = []
    for f in (travail / "seaux").glob("*.pkl"):
        i, j = map(int, f.stem.split("_"))
        out.append((i, j))
    return sorted(out, key=lambda t: (t[1], t[0]))


class CouvertureNationale:
    """Couverture de la France seule, sans analyse : servie en tuiles web
    depuis les rasters du découpage (aperçu à 100 m de loin, pixels de 10 m
    en zoomant). Légère : rien n'est chargé tant qu'on ne regarde pas."""

    def __init__(self, travail: Path, crs):
        self.travail = Path(travail)
        self.crs = crs
        meta = json.loads((self.travail / "meta.json").read_text())
        self.d = Decoupage(**meta["decoupage"])
        self.ga = _grille_apercu(self.d)
        ap = np.load(self.travail / "apercu.npy")
        self.ext = exterieur_national(ap)
        self.apercu = ap.copy()
        self.apercu[self.ext] = EXTERIEUR
        self._cache = {}
        self._verrou = threading.Lock()
        self._fils = threading.local()
        pixel = meta.get("pixel_source") or {}
        self.par_tuile = bool(pixel.get("escalier")) and (pixel.get("angle", 0.0) != 0.0 or (pixel.get("grille") or {}).get("systeme") == "geo")
        self._grilles = None

    def _source(self):
        if not self.par_tuile:
            return None
        if self._grilles is None:
            g = grille_source_nationale(self.travail, self.crs)
            if g is None:
                return None  # en cours de calcul : on réessaiera au prochain affichage
            self._grilles = g
        return self._grilles

    @staticmethod
    def disponible(travail: Path) -> bool:
        t = Path(travail)
        return (t / "meta.json").exists() and (t / "apercu.npy").exists() and (t / "rasters").is_dir()

    def emprise(self):
        return self.d.grille.emprise

    def _raster(self, cle: str):
        with self._verrou:
            if cle in self._cache:
                self._cache[cle] = self._cache.pop(cle)
                return self._cache[cle]
        f = self.travail / "rasters" / f"{cle}.npz"
        if not f.exists():
            return None
        i, j = map(int, cle.split("_"))
        g = Grille.depuis_emprise(self.d.fenetre(i, j), self.d.res)
        L = appliquer_exterieur(np.load(f)["L"], g, self.ext, self.ga)
        m = int(round(self.d.marge / self.d.res))
        c = int(round(self.d.tuile / self.d.res))
        Lc = np.full_like(L, 255)
        Lc[m : m + c, m : m + c] = L[m : m + c, m : m + c]
        with self._verrou:
            self._cache[cle] = (Lc, g)
            while len(self._cache) > 12:
                self._cache.pop(next(iter(self._cache)))
        return Lc, g

    def tuile(self, z: int, x: int, y: int, masque: int = 15) -> bytes | None:
        import io

        from PIL import Image
        from pyproj import Transformer

        from .rendu import tuile

        if getattr(self._fils, "merc", None) is None:
            self._fils.merc = Transformer.from_crs(3857, self.crs, always_xy=True)
        merc = self._fils.merc
        if z < 11:
            return tuile(self.apercu, self.ga, merc, z, x, y, masque=masque)
        n = 2.0**z
        R = 6378137.0 * math.pi
        mx = np.array([x, x + 1, x, x + 1]) / n * 2 * R - R
        my = R - np.array([y, y, y + 1, y + 1]) / n * 2 * R
        px, py = merc.transform(mx, my)
        i0, i1, j0, j1 = self.d.tuiles_touchees([[min(px), min(py), max(px), max(py)]])
        image = None
        for i in range(int(i0[0]), int(i1[0]) + 1):
            for j in range(int(j0[0]), int(j1[0]) + 1):
                r = self._raster(f"{i}_{j}")
                if r is None:
                    continue
                png = tuile(r[0], r[1], merc, z, x, y, masque=masque, source=self._source())
                if png is None:
                    continue
                im = Image.open(io.BytesIO(png)).convert("RGBA")
                image = im if image is None else Image.alpha_composite(image, im)
        if image is None:
            return None
        buf = io.BytesIO()
        image.save(buf, "PNG", optimize=False)
        return buf.getvalue()


# --------------------------------------------------------------------------
# 2. Rastérisation et aperçu national
# --------------------------------------------------------------------------


def _grille_apercu(d: Decoupage) -> Grille:
    g = d.grille
    f = int(round(RES_APERCU / d.res))
    return Grille(d.x0, d.y1, d.res * f, math.ceil(g.H / f), math.ceil(g.W / f))


def rasteriser_tuiles(travail: Path, meta: dict, journal=print, suivi=None):
    suivi = suivi or _SansSuivi()
    t_debut, n_faites = time.time(), 0
    d = Decoupage(**meta["decoupage"])
    rasters = travail / "rasters"
    rasters.mkdir(exist_ok=True)
    ga = _grille_apercu(d)
    f = int(round(ga.res / d.res))
    apercu_f = travail / "apercu.npy"
    apercu = np.load(apercu_f) if apercu_f.exists() else np.zeros((ga.H, ga.W), dtype=np.uint8)
    faites = travail / "rasters" / "faites.txt"
    deja = set(faites.read_text().split()) if faites.exists() else set()
    liste = tuiles_non_vides(travail)
    for n, (i, j) in enumerate(liste):
        cle = f"{i}_{j}"
        if cle in deja:
            continue
        t = time.time()
        parts, niveaux = lire_seau(travail, i, j)
        g = Grille.depuis_emprise(d.fenetre(i, j), d.res)
        L = nettoyer_crenelage(rasteriser_niveaux(parts, niveaux, g), d.res, meta.get("pixel_source"))
        np.savez_compressed(rasters / f"{cle}.npz", L=L)
        # Aperçu : la valeur du pixel central de chaque bloc de 100 m, sur
        # le cœur de la tuile seulement.
        m = int(round(d.marge / d.res))
        c = int(round(d.tuile / d.res))
        coeur = L[m : m + c, m : m + c]
        bloc = coeur[f // 2 :: f, f // 2 :: f]
        r0, c0 = j * (c // f), i * (c // f)
        apercu[r0 : r0 + bloc.shape[0], c0 : c0 + bloc.shape[1]] = bloc[: ga.H - r0, : ga.W - c0]
        deja.add(cle)
        if n % 10 == 0 or n == len(liste) - 1:
            np.save(apercu_f, apercu)
            faites.write_text("\n".join(sorted(deja)))
        journal(f"  raster {n + 1}/{len(liste)} ({cle}) : {len(parts)} polygones, {time.time() - t:.1f} s")
        suivi.ajouter("raster", time.time() - t)
        n_faites += 1
        reste = (time.time() - t_debut) / n_faites * (len(liste) - n - 1)
        suivi.maj("raster", n + 1, len(liste), reste, f"Rastérisation à {d.res:g} m, tuile {n + 1} sur {len(liste)}")
    np.save(apercu_f, apercu)
    faites.write_text("\n".join(sorted(deja)))
    return apercu, ga


# --------------------------------------------------------------------------
# 3. Extérieur national
# --------------------------------------------------------------------------


def exterieur_national(apercu: np.ndarray) -> np.ndarray:
    """Cases de 100 m sans couverture reliées au bord de la carte."""
    vide = apercu == 0
    lab, n = ndimage.label(vide)
    bord = np.zeros(n + 1, dtype=bool)
    for tranche in (lab[0], lab[-1], lab[:, 0], lab[:, -1]):
        bord[np.unique(tranche)] = True
    bord[0] = False
    return bord[lab]


def appliquer_exterieur(L: np.ndarray, g: Grille, ext: np.ndarray, ga: Grille) -> np.ndarray:
    """Passe en EXTERIEUR les zones sans couverture de la tuile qui touchent
    l'extérieur national. On part de l'aperçu (qui voit toute la carte) et on
    précise au pixel près : toute la zone vide connexe est extérieure."""
    cols = np.floor((g.x0 + (np.arange(g.W) + 0.5) * g.res - ga.x0) / ga.res).astype(int)
    rows = np.floor((ga.y1 - (g.y1 - (np.arange(g.H) + 0.5) * g.res)) / ga.res).astype(int)
    dedans_c = (cols >= 0) & (cols < ga.W)
    dedans_r = (rows >= 0) & (rows < ga.H)
    graines = np.ones((g.H, g.W), dtype=bool)  # hors de la carte : extérieur
    sous = ext[np.clip(rows, 0, ga.H - 1)][:, np.clip(cols, 0, ga.W - 1)]
    graines[np.ix_(dedans_r, dedans_c)] = sous[np.ix_(dedans_r, dedans_c)]
    vide = L == 0
    graines &= vide
    if not graines.any():
        return L
    lab, n = ndimage.label(vide)
    touche = np.zeros(n + 1, dtype=bool)
    touche[np.unique(lab[graines])] = True
    touche[0] = False
    L = L.copy()
    L[touche[lab]] = EXTERIEUR
    return L


# --------------------------------------------------------------------------
# 4. Critères par tuile
# --------------------------------------------------------------------------


def calculer_tuiles(travail: Path, meta: dict, pas=PAS_DEFAUT, journal=print, seuils=None, suivi=None):
    suivi = suivi or _SansSuivi()
    seuils = seuils_propres(seuils)
    d = Decoupage(**meta["decoupage"])
    ga = _grille_apercu(d)
    apercu = np.load(travail / "apercu.npy")
    ext = exterieur_national(apercu)
    cle_v = cle_variante(pas, seuils)
    sortie, rasters_v = dossiers_variante(travail, cle_v)
    sortie.mkdir(parents=True, exist_ok=True)
    rasters_v.mkdir(parents=True, exist_ok=True)
    (sortie.parent / "parametres.json").write_text(json.dumps({"pas": float(pas), "seuils": seuils}))
    origine = d.origine_maillage()
    liste = tuiles_non_vides(travail)
    t_tot, n_calc = time.time(), 0
    for n, (i, j) in enumerate(liste):
        cle = f"{i}_{j}"
        cible = sortie / f"{cle}.pkl.gz"
        if cible.exists():
            continue
        t = time.time()
        L = np.load(travail / "rasters" / f"{cle}.npz")["L"]
        g = Grille.depuis_emprise(d.fenetre(i, j), d.res)
        L = appliquer_exterieur(L, g, ext, ga)
        if not (L <= 3).any() or not ((L >= 1) & (L <= 3)).any():
            _ecrire(cible, None)  # tuile sans couverture (mer, étranger)
            suivi.ajouter("tuiles", time.time() - t, variante=True)
            continue
        m = Maillage.couvrant(g.emprise, pas, origine)
        R = calculer_descripteurs(L, g, m, meta["binaire"], seuils=seuils, cote_source=cote_source_m(meta.get("pixel_source")))
        O = Objets(L, R, g, m, meta["binaire"])
        # On garde les mailles dont le centre est dans le cœur de la tuile :
        # chaque maille de la carte appartient ainsi à une seule tuile, et
        # elle a été calculée avec ses voisines (la marge).
        cx, cy = m.centres(R.ids)
        x0, y0, x1, y1 = d.coeur(i, j)
        garder = (cx >= x0) & (cx < x1) & (cy >= y0) & (cy < y1)
        idx = np.flatnonzero(garder)
        nouvel = np.full(len(R.ids), -1)
        nouvel[idx] = np.arange(len(idx))
        q, r = m.qr(R.ids[idx])
        objets = []
        for o in O.table:
            k = nouvel[o["maille"]]
            if k >= 0:
                o = dict(o)
                o["maille"] = int(k)
                objets.append(o)
        res_tuile = {
            "q": q.astype(np.int32),
            "r": r.astype(np.int32),
            "n_px": R.n_px[idx],
            "fractions": R.fractions[idx].astype(np.float32),
            "qualite": R.qualite[idx],
            "X": {k: v[idx] for k, v in R.X.items()},
            "detail": {k: v[idx] for k, v in R.detail.items()},
            "a_scorer": R.a_scorer[idx],
            "seuils": R.seuils,
            "objets": objets,
            "n_zones": R.n_zones,
            "grille": g,
            "maillage": m,
        }
        np.savez_compressed(rasters_v / f"{cle}.npz", L=L, D=R.drapeaux)
        _ecrire(cible, res_tuile)
        suivi.ajouter("tuiles", time.time() - t, variante=True)
        n_calc += 1
        reste = (time.time() - t_tot) / n_calc * (len(liste) - n - 1)
        journal(f"  tuile {n + 1}/{len(liste)} ({cle}) : {len(idx)} mailles, {len(objets)} objets, {time.time() - t:.0f} s, reste environ {reste / 60:.0f} min")
        suivi.maj("tuiles", n + 1, len(liste), reste, f"Critères des mailles de {float(pas):g} m, tuile {n + 1} sur {len(liste)}")


# --------------------------------------------------------------------------
# 5. Assemblage
# --------------------------------------------------------------------------


@dataclass
class ObjetsNationaux:
    """Objets d'anomalie de toute la carte. La géométrie d'un objet se
    recalcule à la demande dans la tuile qui l'a produit."""

    table: list
    par_maille: dict
    analyse: "AnalyseNationale" = None

    def geometrie(self, oid: int):
        o = self.table[oid]
        t = self.analyse.tuile_donnees(o["tuile"])
        return Objets.geometrie(t["objets_vue"], o["id_local"])

    def resume(self) -> dict:
        types = {}
        for o in self.table:
            types[o["type"]] = types.get(o["type"], 0) + 1
        return types


class _VueObjets:
    """Juste ce qu'il faut à Objets.geometrie : la table, le raster, les
    drapeaux et la grille d'une tuile."""

    def __init__(self, table, L, D, grille):
        self.table = {o["id"]: o for o in table}  # indexée par le numéro local de l'objet
        self.L = L
        self.grille = grille
        self.R = type("R", (), {"drapeaux": D})()


class _VueLocale:
    """Une maille vue dans sa tuile, avec les attributs qu'attendent les
    fonctions de rendu (rapport PDF)."""

    def __init__(self, t, ids_local):
        self.grille = t["grille"]
        self.L = t["L"]
        self.maillage = t["maillage"]
        self.R = type("R", (), {"drapeaux": t["D"], "ids": ids_local})()


@dataclass
class AnalyseNationale(Analyse):
    """Analyse d'une carte nationale : mêmes sorties qu'une analyse
    ordinaire, mais les pixels restent sur le disque, tuile par tuile."""

    travail: Path = None
    decoupage: dict = field(default_factory=dict)
    tuile_de: np.ndarray = None  # (i, j) de la tuile de chaque maille
    apercu: np.ndarray = None
    grille_apercu: Grille = None
    variante: str = None  # None : analyse d'avant les variantes (dossier tuiles/ à la racine)

    national = True

    def _dossiers(self) -> tuple[Path, Path]:
        return dossiers_variante(Path(self.travail), getattr(self, "variante", None))

    # -- données d'une tuile, gardées en mémoire quelques minutes -----------
    def tuile_donnees(self, cle: str) -> dict:
        cache = self.__dict__.setdefault("_cache_tuiles", {})
        verrou = self.__dict__.setdefault("_verrou_tuiles", threading.Lock())
        with verrou:
            if cle in cache:
                cache[cle] = cache.pop(cle)
                return cache[cle]
        d_tuiles, d_rasters = self._dossiers()
        t = _lire(d_tuiles / f"{cle}.pkl.gz")
        if t is None:
            return None
        z = np.load(d_rasters / f"{cle}.npz")
        t["L"], t["D"] = z["L"], z["D"]
        t["objets_vue"] = _VueObjets(t["objets"], t["L"], t["D"], t["grille"])
        # Pour les tuiles web : le cœur seulement, les marges se recouvrent
        # d'une tuile à l'autre et seraient dessinées deux fois.
        d = Decoupage(**self.decoupage)
        m = int(round(d.marge / d.res))
        c = int(round(d.tuile / d.res))
        Lc = np.full_like(t["L"], 255)
        Lc[m : m + c, m : m + c] = t["L"][m : m + c, m : m + c]
        t["L_coeur"] = Lc
        with verrou:
            cache[cle] = t
            while len(cache) > 12:
                cache.pop(next(iter(cache)))
        return t

    def _source(self):
        p = getattr(self.jeu, "pixel_source", None) or {}
        if not p.get("escalier") or (p.get("angle", 0.0) == 0.0 and (p.get("grille") or {}).get("systeme") != "geo"):
            return None
        if self.__dict__.get("_grilles_source") is None:
            self.__dict__["_grilles_source"] = grille_source_nationale(Path(self.travail), self.jeu.crs)
        return self.__dict__["_grilles_source"]

    def _cle_tuile(self, i: int) -> str:
        a, b = self.tuile_de[i]
        return f"{int(a)}_{int(b)}"

    def vue_locale(self, i: int):
        """(vue, indice) : la maille i dans le raster de sa tuile."""
        t = self.tuile_donnees(self._cle_tuile(i))
        cx, cy = self.maillage.centres(self.R.ids[[i]])
        local = t["maillage"].indice(cx, cy)
        return _VueLocale(t, local), 0

    def __getstate__(self):
        etat = super().__getstate__()
        etat.pop("_cache_tuiles", None)
        etat.pop("_verrou_tuiles", None)
        etat.pop("_grilles_source", None)
        return etat

    # -- rendus --------------------------------------------------------------
    def vignette(self, i: int, surligner: int | None = None) -> bytes:
        from .rendu import vignette

        if surligner is None:
            surligner = self.detail(i)["surligner"]
        t = self.tuile_donnees(self._cle_tuile(i))
        cx, cy = self.maillage.centres(self.R.ids[[i]])
        local = int(t["maillage"].indice(cx, cy)[0])
        return vignette(t["L"], t["D"], t["grille"], t["maillage"], local, surligner=surligner)

    def image(self):
        from .rendu import image_mercator

        return image_mercator(self.apercu, self.grille_apercu, self.jeu.crs, cote_max=4096)

    def tuile(self, z: int, x: int, y: int, masque: int = 15) -> bytes | None:
        """Tuile web : l'aperçu à 100 m quand on voit de loin, les pixels de
        10 m des tuiles de calcul quand on zoome."""
        import io

        from PIL import Image

        from .rendu import tuile

        f = self._local()
        if getattr(f, "merc", None) is None:
            from pyproj import Transformer

            f.merc = Transformer.from_crs(3857, self.jeu.crs, always_xy=True)
        if z < 11:
            return tuile(self.apercu, self.grille_apercu, f.merc, z, x, y, masque=masque)
        # Emprise de la tuile web dans le système de la carte.
        n = 2.0**z
        R = 6378137.0 * math.pi
        mx = np.array([x, x + 1, x, x + 1]) / n * 2 * R - R
        my = R - np.array([y, y, y + 1, y + 1]) / n * 2 * R
        px, py = f.merc.transform(mx, my)
        d = Decoupage(**self.decoupage)
        i0, i1, j0, j1 = d.tuiles_touchees([[min(px), min(py), max(px), max(py)]])
        image = None
        for i in range(int(i0[0]), int(i1[0]) + 1):
            for j in range(int(j0[0]), int(j1[0]) + 1):
                cle = f"{i}_{j}"
                if not (self._dossiers()[0] / f"{cle}.pkl.gz").exists():
                    continue
                t = self.tuile_donnees(cle)
                if t is None:
                    continue
                png = tuile(t["L_coeur"], t["grille"], f.merc, z, x, y, masque=masque, source=self._source())
                if png is None:
                    continue
                im = Image.open(io.BytesIO(png)).convert("RGBA")
                image = im if image is None else Image.alpha_composite(image, im)
        if image is None:
            return None
        buf = io.BytesIO()
        image.save(buf, "PNG", optimize=False)
        return buf.getvalue()

    def cellules_geojson(self, bbox=None, max_mailles: int = 60000) -> dict:
        """Les mailles signalées de toute la carte (score des détecteurs au
        moins 0,5), et toutes les mailles d'une emprise lon/lat quand on
        zoome : envoyer les deux millions d'hexagones d'un coup n'aurait pas
        de sens."""
        if bbox is None:
            idx = np.flatnonzero(self.S.proba >= 0.5)
        else:
            tr = self.jeu.depuis_wgs84()
            xs, ys = tr.transform([bbox[0], bbox[2], bbox[0], bbox[2]], [bbox[1], bbox[1], bbox[3], bbox[3]])
            cx, cy = self.maillage.centres(self.R.ids)
            m = (cx >= min(xs)) & (cx <= max(xs)) & (cy >= min(ys)) & (cy <= max(ys))
            idx = np.flatnonzero(m)
            if len(idx) > max_mailles:
                return {"type": "FeatureCollection", "features": [], "trop": int(len(idx))}
        return self._geojson(idx)

    def _geojson(self, idx) -> dict:
        vers = self._wgs84()
        som = self.maillage.sommets(self.R.ids[idx])
        lon, lat = vers.transform(som[..., 0].ravel(), som[..., 1].ravel())
        lon = np.round(np.asarray(lon).reshape(som.shape[:2]), 6)
        lat = np.round(np.asarray(lat).reshape(som.shape[:2]), 6)
        fr = self.R.fractions[idx].astype(np.float64)
        from .rendu import COULEURS_NIVEAUX

        rgb = np.clip(fr @ COULEURS_NIVEAUX[:, :3].astype(np.float64), 0, 255).astype(np.uint8)
        alpha = 0.18 + 0.62 * (1.0 - fr[:, 0])
        cause, _, proba = self._explic()
        feats = []
        for k, i in enumerate(idx):
            feats.append({
                "type": "Feature",
                "id": int(i),
                "geometry": {"type": "Polygon", "coordinates": [list(zip(lon[k].tolist(), lat[k].tolist(), strict=False))]},
                "properties": {
                    "i": int(i), "p": round(float(proba[i]), 4), "p0": round(float(self.S.proba[i]), 4), "x": cause[i],
                    "c": int(self.S.consensus[i]), "t": self.S.type_principal[i],
                    "col": "#{:02x}{:02x}{:02x}".format(*tuple(rgb[k])), "a": round(float(alpha[k]), 3), "q": round(float(self.R.qualite[i]), 3),
                },
            })
        return {"type": "FeatureCollection", "features": feats}

    def resume(self) -> dict:
        r = super().resume()
        d = Decoupage(**self.decoupage)
        r["national"] = {"tuile_km": d.tuile / 1000, "n_tuiles": int(len(np.unique(self.tuile_de, axis=0))) if self.tuile_de is not None else 0,
                         "variante": getattr(self, "variante", None)}
        return r


def assembler(gpkg: Path, travail: Path, meta: dict, pas=PAS_DEFAUT, journal=print, seuils=None, variante: str | None = "auto") -> AnalyseNationale:
    from pyproj import CRS

    seuils = seuils_propres(seuils)
    if variante == "auto":
        variante = cle_variante(pas, seuils)
    d = Decoupage(**meta["decoupage"])
    morceaux = []
    for f in sorted(dossiers_variante(travail, variante)[0].glob("*.pkl.gz")):
        t = _lire(f)
        if t is None:
            continue
        i, j = map(int, f.name.split(".")[0].split("_"))
        morceaux.append(((i, j), t))
    if not morceaux:
        raise ValueError("Aucune tuile couverte : rien à assembler.")
    q = np.concatenate([t["q"] for _, t in morceaux]).astype(np.int64)
    r = np.concatenate([t["r"] for _, t in morceaux]).astype(np.int64)
    qmin, rmin = int(q.min()), int(r.min())
    ox, oy = d.origine_maillage()
    M = Maillage(pas, ox, oy, qmin, rmin, int(q.max()) - qmin + 1, int(r.max()) - rmin + 1)
    ids = (q - qmin) * M.nr + (r - rmin)
    cat = lambda cle: np.concatenate([t[cle] for _, t in morceaux])  # noqa: E731
    X = {k: np.concatenate([t["X"][k] for _, t in morceaux]) for k in morceaux[0][1]["X"]}
    detail = {k: np.concatenate([t["detail"][k] for _, t in morceaux]) for k in morceaux[0][1]["detail"]}
    tuile_de = np.concatenate([np.tile(np.array(cle, dtype=np.int16), (len(t["q"]), 1)) for cle, t in morceaux])
    R = ResultatDescripteurs(
        ids, cat("n_px"), cat("fractions").astype(np.float64), cat("qualite"), X, detail, cat("a_scorer"), None,
        n_zones=int(sum(t["n_zones"] for _, t in morceaux)), seuils=morceaux[0][1]["seuils"],
    )
    journal(f"Assemblage : {len(ids)} mailles de {pas:g} m, {int(R.a_scorer.sum())} comparées ; score...")
    t0 = time.time()
    ignorer = ("transitions_brutales",) if meta["binaire"] else ()
    S = scorer(R.X, R.a_scorer, ignorer=ignorer)
    journal(f"  score : {time.time() - t0:.0f} s")
    # Objets : numérotation nationale, rattachés à la maille nationale.
    debut = np.cumsum([0] + [len(t["q"]) for _, t in morceaux])
    table, par_maille = [], {}
    for k, ((i, j), t) in enumerate(morceaux):
        for o in t["objets"]:
            o = dict(o)
            o["id_local"] = o["id"]
            o["tuile"] = f"{i}_{j}"
            o["maille"] = int(debut[k] + o["maille"])
            o["id"] = len(table)
            table.append(o)
            par_maille.setdefault(o["maille"], []).append(o["id"])
    for v in par_maille.values():
        v.sort(key=lambda jj: table[jj]["rarete"])
    crs = CRS.from_wkt(meta["crs"])
    jeu = JeuCouverture(gpkg, crs, np.empty(0, dtype=object), np.empty(0, dtype=np.uint8), meta["binaire"], meta["res"], meta["attributs"], None, meta.get("pixel_source"))
    apercu = np.load(travail / "apercu.npy")
    ga = _grille_apercu(d)
    ext = exterieur_national(apercu)
    apercu = apercu.copy()
    apercu[ext] = EXTERIEUR
    O = ObjetsNationaux(table, par_maille)
    a = AnalyseNationale(
        jeu=jeu, zone=None, params=Parametres(pas=pas, seuils=seuils), grille=d.grille, L=None, maillage=M, R=R, S=S, O=O,
        durees={"total_national": None}, travail=Path(travail).resolve(), decoupage=d.__dict__, tuile_de=tuile_de, apercu=apercu, grille_apercu=ga,
        variante=variante,
    )
    O.analyse = a
    return a


def calculer(gpkg: Path, sortie_precalcul: Path | None = None, racine_travail: Path | None = None, tuile=TUILE_M, marge=MARGE_M, pas=PAS_DEFAUT, journal=print,
             seuils=None) -> Path:
    """Toute la chaîne. Renvoie le chemin de l'analyse préparée. Chaque
    taille de mailles (et chaque jeu de seuils) donne sa propre analyse
    préparée : les précédentes restent disponibles."""
    from . import precalcul

    gpkg = Path(gpkg).resolve()
    travail = dossier_travail(gpkg, racine_travail)
    travail.mkdir(parents=True, exist_ok=True)
    seuils = seuils_propres(seuils)
    cle = cle_variante(pas, seuils)
    suivi = Suivi(travail, cle, pas, seuils)
    t = time.time()
    try:
        meta = decouper(gpkg, travail, tuile, marge, journal, suivi)
        journal("Rastérisation des tuiles")
        rasteriser_tuiles(travail, meta, journal, suivi)
        journal("Critères et objets, tuile par tuile")
        calculer_tuiles(travail, meta, pas, journal, seuils, suivi)
        suivi.maj("assemblage", message=f"Score des mailles de {float(pas):g} m de toute la carte", reste_s=None, force=True)
        t1 = time.time()
        a = assembler(gpkg, travail, meta, pas, journal, seuils, cle)
        suivi.noter("assemblage_s", round(time.time() - t1, 1), variante=True)
        a.durees = {"calcul_national_s": round(time.time() - t, 0)}
        cible = precalcul.chemin_variante(Path(sortie_precalcul or gpkg.parent / "precalcul"), gpkg, cle)
        journal(f"Enregistrement de l'analyse préparée : {cible}")
        suivi.maj("enregistrement", message="Enregistrement de l'analyse préparée", force=True)
        t1 = time.time()
        r = a.resume()
        precalcul.enregistrer(a, cible, {
            "variante": cle, "pas": float(pas), "seuils": seuils, "mailles": int(r["n_mailles"]),
            "calcule_le": time.strftime("%Y-%m-%d %H:%M"), "duree_calcul_s": round(time.time() - suivi.etat["debut"]),
        })
        suivi.noter("enregistrement_s", round(time.time() - t1, 1), variante=True)
        suivi.noter("mailles", int(r["n_mailles"]), variante=True)
        suivi.noter("pas", float(pas), variante=True)
        suivi.noter("fin", time.strftime("%Y-%m-%d %H:%M"), variante=True)
        suivi.maj("fini", message="Terminé", reste_s=0, force=True, precalcul=cible.name)
    except BaseException as e:
        etape = suivi.etat.get("phase")
        message = "mémoire insuffisante" if isinstance(e, MemoryError) else f"{type(e).__name__} : {e}"
        suivi.maj("erreur" if not isinstance(e, KeyboardInterrupt) else "arrete", message=message, force=True, etape=etape)
        raise
    journal(f"Terminé en {(time.time() - t) / 60:.0f} min : {r['n_mailles']} mailles, {r['n_anomalies']} au-dessus de {a.params.seuil}")
    return cible


def main():
    ap = argparse.ArgumentParser(description="Analyse d'une carte nationale, tuile par tuile (reprend là où elle s'est arrêtée).")
    ap.add_argument("fichier")
    ap.add_argument("--sortie", default=None, help="dossier des analyses préparées (par défaut : precalcul/ à côté du fichier)")
    ap.add_argument("--travail", default=None, help="dossier de travail (par défaut : national/ à côté du fichier)")
    ap.add_argument("--tuile-km", type=float, default=TUILE_M / 1000)
    ap.add_argument("--pas", type=float, default=PAS_DEFAUT)
    ap.add_argument("--seuils", default="", help='seuils par type modifiés, en JSON, par exemple {"isole_ecart": 1}')
    ap.add_argument("--preset", default="", help="préréglage proposé dont on prend les seuils : optimise, general ou artefacts")
    args = ap.parse_args()

    def journal(m):
        print(time.strftime("%H:%M:%S"), m, flush=True)

    # Arrêt demandé depuis le site (SIGTERM) : on le note comme un arrêt, pas
    # comme une panne. Le calcul reprendra où il s'est arrêté.
    import signal

    def arret(*_):
        raise KeyboardInterrupt("arrêt demandé")

    try:
        signal.signal(signal.SIGTERM, arret)
    except (ValueError, OSError):
        pass
    seuils = json.loads(args.seuils) if args.seuils else None
    if args.preset:
        from .presets import par_id

        p = par_id(args.preset)
        if p is None:
            ap.error("préréglage inconnu : optimise, general ou artefacts")
        seuils = {**(p["seuils"] or {}), **(seuils or {})} or None
    calculer(Path(args.fichier), Path(args.sortie) if args.sortie else None, Path(args.travail) if args.travail else None, args.tuile_km * 1000, MARGE_M, args.pas, journal,
             seuils)


if __name__ == "__main__":
    # Lancé avec « python -m », ce fichier s'appelle __main__ : les classes
    # enregistrées dans l'analyse porteraient ce nom et le serveur web ne
    # saurait pas les relire. On passe donc par le vrai module.
    from carto_anomalies import national as _module

    _module.main()
