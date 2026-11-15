"""Rastérisation exacte des polygones de couverture.

Pourquoi un rasteriseur maison plutôt que rasterio ou Pillow :
- rasterio n'a pas toujours de version précompilée pour les Python récents sous
  Windows, et on voulait que l'outil s'installe avec un simple pip ;
- Pillow dessine les polygones contour compris, ce qui grossit chaque zone
  d'un pixel et crée des recouvrements entre niveaux ;
- surtout, il faut gérer correctement les trous (presque 70 000 sur La
  Réunion) et les îlots dans les trous.

On utilise donc la règle pair-impair (even-odd) : un pixel est dans la zone si
une demi-droite partant de son centre traverse un nombre impair de contours.
Concrètement, pour chaque segment de contour on calcule où il coupe chaque
ligne de pixels, on pose un "interrupteur" à cet endroit, puis une somme
cumulée le long de la ligne donne l'intérieur. Tout est vectorisé avec numpy,
et on avance par blocs de lignes pour ne pas exploser la mémoire.

Comme les polygones Arcep sont des escaliers de 10 m, rastériser à 10 m
redonne quasiment le raster d'origine : chaque carré de 10 m contient
exactement un centre de pixel, quel que soit le décalage de la grille.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import shapely
from scipy import ndimage

# Codes réservés : hors de la zone sélectionnée, et "extérieur" (absence de
# couverture reliée au bord, c'est-à-dire la mer pour une île). Tout pixel
# dont le code dépasse 3 est ignoré par les descripteurs.
HORS_ZONE = 255
EXTERIEUR = 254


@dataclass(frozen=True)
class Grille:
    """Grille raster alignée : coin haut gauche (x0, y1), pas res, H x W."""

    x0: float
    y1: float
    res: float
    H: int
    W: int

    @classmethod
    def depuis_emprise(cls, emprise, res: float) -> Grille:
        minx, miny, maxx, maxy = emprise
        x0 = math.floor(minx / res) * res
        y1 = math.ceil(maxy / res) * res
        W = max(1, math.ceil((maxx - x0) / res))
        H = max(1, math.ceil((y1 - miny) / res))
        return cls(x0, y1, res, H, W)

    @property
    def emprise(self):
        return (self.x0, self.y1 - self.H * self.res, self.x0 + self.W * self.res, self.y1)


def choisir_resolution(emprise, res_native: float, budget_pixels: float = 6e7) -> float:
    """Garde la résolution native tant que le raster tient dans le budget.

    6e7 pixels en uint8 font 60 Mo, plus quelques tableaux de travail : ça
    passe sur un PC portable. Au-delà (France entière par exemple), on dégrade
    par multiples entiers du pas natif. On perd alors les détails fins (bandes
    d'un pixel, micro-zones), ce que l'interface signale à l'utilisateur.
    """
    minx, miny, maxx, maxy = emprise
    surface = max(maxx - minx, 1.0) * max(maxy - miny, 1.0)
    if surface / res_native**2 <= budget_pixels:
        return res_native
    facteur = math.ceil(math.sqrt(surface / budget_pixels) / res_native)
    return res_native * facteur


def _anneaux(geoms: np.ndarray):
    """Toutes les coordonnées de tous les anneaux (extérieurs et trous)."""
    anneaux = shapely.get_rings(geoms)
    coords, idx = shapely.get_coordinates(anneaux, return_index=True)
    return coords, idx


def rasteriser_parite(geoms: np.ndarray, grille: Grille, bloc: int = 1024) -> np.ndarray:
    """Masque booléen H x W des pixels dont le centre est dans les polygones."""
    masque = np.zeros((grille.H, grille.W), dtype=bool)
    if len(geoms) == 0:
        return masque

    coords, idx = _anneaux(geoms)
    # Passage en coordonnées pixel : colonnes vers la droite, lignes vers le bas.
    px = (coords[:, 0] - grille.x0) / grille.res
    py = (grille.y1 - coords[:, 1]) / grille.res

    meme = idx[1:] == idx[:-1]  # segments internes à un même anneau
    xa, ya = px[:-1][meme], py[:-1][meme]
    xb, yb = px[1:][meme], py[1:][meme]

    # Un segment coupe la ligne de centres r + 0.5 si lo <= r + 0.5 < hi.
    lo = np.minimum(ya, yb)
    hi = np.maximum(ya, yb)
    r0 = np.ceil(lo - 0.5).astype(np.int64)
    r1 = np.ceil(hi - 0.5).astype(np.int64)
    utile = r1 > r0  # les segments horizontaux ne coupent aucune ligne
    xa, ya, xb, yb, r0, r1 = xa[utile], ya[utile], xb[utile], yb[utile], r0[utile], r1[utile]
    pente = (xb - xa) / (yb - ya)

    W1 = grille.W + 1
    for b0 in range(0, grille.H, bloc):
        b1 = min(b0 + bloc, grille.H)
        sel = (r0 < b1) & (r1 > b0)
        if not sel.any():
            continue
        s0 = np.maximum(r0[sel], b0)
        s1 = np.minimum(r1[sel], b1)
        n = s1 - s0
        # Développement : une entrée par couple (segment, ligne traversée).
        rep = np.repeat(np.arange(len(n)), n)
        decal = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
        r = s0[rep] + decal
        x = xa[sel][rep] + (r + 0.5 - ya[sel][rep]) * pente[sel][rep]
        # Le pixel c est à droite du croisement si c + 0.5 > x.
        c = np.clip(np.floor(x - 0.5).astype(np.int64) + 1, 0, grille.W)
        compte = np.bincount((r - b0) * W1 + c, minlength=(b1 - b0) * W1)
        bascules = compte.astype(np.uint8).reshape(b1 - b0, W1)
        # La parité d'une somme cumulée en uint8 reste juste malgré le
        # débordement (256 est pair), ce qui évite des tableaux en int64.
        masque[b0:b1] = (np.cumsum(bascules, axis=1, dtype=np.uint8)[:, : grille.W] & 1).astype(bool)
    return masque


def rasteriser_niveaux(parts: np.ndarray, niveaux: np.ndarray, grille: Grille, zone=None, progression=None) -> np.ndarray:
    """Raster uint8 des niveaux (0 rien, 1 CL, 2 BC, 3 TBC, 255 hors zone)."""
    L = np.zeros((grille.H, grille.W), dtype=np.uint8)
    for i, niv in enumerate((1, 2, 3)):
        if progression:
            progression(f"Rastérisation niveau {niv}", i / 3)
        sel = parts[niveaux == niv]
        if len(sel):
            L[rasteriser_parite(sel, grille)] = niv
    if zone is not None:
        dedans = rasteriser_parite(np.asarray(shapely.get_parts(zone)), grille)
        L[~dedans] = HORS_ZONE
    return L


def a_nettoyer(pixel: dict | None, res: float) -> bool:
    """Vrai quand le pixel de l'opérateur ne tombe pas pile sur la grille de
    calcul : pixel tourné, ou au moins deux fois plus gros (métropole)."""
    if not pixel or not pixel.get("escalier"):
        return False
    return pixel.get("angle", 0.0) != 0.0 or min(pixel["pas_x"], pixel["pas_y"]) >= 2 * res


def nettoyer_crenelage(L: np.ndarray, res: float, pixel: dict | None) -> np.ndarray:
    """Supprime les miettes créées par la rastérisation d'un pixel tourné.

    En métropole, l'opérateur publie un raster d'environ 42 x 61 m posé de
    travers par rapport au Lambert-93. Recopié sur notre grille droite de
    10 m, chaque coin de ce pixel tourné peut laisser quelques pixels isolés
    d'un autre niveau : des « confettis » qui n'existent pas dans la donnée
    et qui gonfleraient le morcellement là où la grille est la plus tournée
    (Bretagne, Alsace). Aucune zone réelle n'est plus petite qu'un pixel
    d'origine : une composante de moins d'un demi-pixel d'origine est donc
    rendue au niveau qui l'entoure le plus. Sur une carte au pixel exact
    (La Réunion), rien ne change.
    """
    if not a_nettoyer(pixel, res):
        return L
    seuil = max(2, int(0.5 * pixel["pas_x"] * pixel["pas_y"] / res**2))
    L = L.copy()
    croix = ndimage.generate_binary_structure(2, 1)
    for niv in (0, 1, 2, 3):
        m = L == niv
        if not m.any():
            continue
        lab, n = ndimage.label(m, structure=croix)
        if n == 0:
            continue
        taille = np.bincount(lab.ravel(), minlength=n + 1)
        petit = taille < seuil
        petit[0] = False
        if not petit.any():
            continue
        miettes = petit[lab]
        # Niveau voisin le plus fréquent autour de chaque miette.
        lab_m = np.where(miettes, lab, 0)
        anneau = ndimage.grey_dilation(lab_m, footprint=croix) * (~miettes)
        voisin = L[anneau > 0]
        ok = voisin <= 3
        cle = anneau[anneau > 0][ok].astype(np.int64) * 4 + voisin[ok]
        if not len(cle):
            continue
        comptes = np.bincount(cle, minlength=(n + 1) * 4).reshape(n + 1, 4)
        cible = np.where(comptes.sum(1) > 0, comptes.argmax(1), niv).astype(np.uint8)
        L[miettes] = cible[lab[miettes]]
    return L


def marquer_exterieur(L: np.ndarray) -> np.ndarray:
    """Passe en EXTERIEUR les zones sans couverture reliées au bord.

    Première version du scoring : toute la côte de La Réunion ressortait en
    "transition brutale", parce que la très bonne couverture s'arrête net sur
    le trait de côte. Ce n'est pas une anomalie, c'est le découpage à la mer
    fait lors de la publication. On considère donc qu'une zone sans couverture
    qui touche le bord de la sélection (ou la sélection elle-même) est de
    l'extérieur, pas un trou dans la couverture.

    Limite qu'on assume : une grande zone non couverte à l'intérieur des
    terres mais qui touche le bord du rectangle sélectionné sera aussi
    considérée comme extérieure. Il suffit de sélectionner plus large.
    """
    vide = L == 0
    lab, n = ndimage.label(vide)
    if n == 0:
        return L
    bord = np.zeros(n + 1, dtype=bool)
    for tranche in (lab[0], lab[-1], lab[:, 0], lab[:, -1]):
        bord[np.unique(tranche)] = True
    # Contact avec le hors-zone (cas d'une sélection au lasso).
    hz = L == HORS_ZONE
    if hz.any():
        contact = ndimage.binary_dilation(hz) & vide
        bord[np.unique(lab[contact])] = True
    bord[0] = False
    L = L.copy()
    L[bord[lab]] = EXTERIEUR
    return L
