"""Maillage hexagonal de la zone étudiée.

Pourquoi des hexagones et pas des carrés ou un maillage adaptatif :
- un hexagone a six voisins tous à la même distance, alors qu'un carré a des
  voisins par les côtés et d'autres par les coins. Pour comparer une maille à
  son voisinage (anomalie 4 de notre recherche), c'est nettement plus propre ;
- à surface égale c'est la forme de pavage la plus compacte, donc l'effet de
  bord sur les descripteurs est le plus faible ;
- on a envisagé un quadtree (mailles qui se subdivisent là où la couverture
  est hétérogène). C'est plus économe en nombre de mailles, mais les mailles
  n'ont plus la même surface et les descripteurs ne sont plus comparables
  entre eux, ce qui fausse un modèle non supervisé. On a donc gardé une taille
  unique, choisie automatiquement.

La taille : 500 m par défaut, quelle que soit la surface analysée. Une
première version choisissait la taille pour avoir environ 12 000 mailles dans
la zone ; sur la France entière, cela donnait des mailles de plusieurs
kilomètres, qui noyaient les défauts. Une taille fixe garde la même finesse
partout : une anomalie de 300 m pèse autant à Paris qu'à La Réunion, et les
résultats de deux zones se comparent. La taille reste réglable dans l'outil.

Ce que mesure la taille : la distance entre les centres de deux hexagones
voisins, c'est-à-dire la largeur d'un hexagone d'un côté plat à l'autre. Un
hexagone de 500 m mesure donc 577 m d'une pointe à l'autre, et couvre
21,7 ha.

Le passage pixel vers maille utilise les coordonnées axiales des hexagones
(méthode classique décrite par Red Blob Games), entièrement vectorisée.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

RAC3 = math.sqrt(3.0)
# Les six directions en coordonnées axiales pour des hexagones à sommet plat.
DIRECTIONS = np.array([(1, 0), (1, -1), (0, -1), (-1, 0), (-1, 1), (0, 1)])

PAS_DEFAUT = 500.0  # m, distance entre centres voisins = largeur entre côtés plats

TAILLES_RONDES = [100, 150, 200, 250, 300, 400, 500, 600, 750, 1000, 1250, 1500, 2000, 2500, 3000, 4000, 5000, 7500, 10000, 15000, 20000]


def taille_automatique(surface_utile_m2: float, res: float, cible: int = 12000, pixels_min: int = 900, forme: str = "hexagone") -> float:
    """Pas (distance entre centres voisins, en m) arrondi à une valeur ronde."""
    aire_cible = surface_utile_m2 / cible
    aire_min = pixels_min * res * res
    aire = max(aire_cible, aire_min)
    # Pour un hexagone de pas p (= distance entre deux centres voisins),
    # l'aire vaut p^2 * sqrt(3) / 2 ; pour un carré, p^2.
    pas = math.sqrt(aire) if forme == "carre" else math.sqrt(2 * aire / RAC3)
    for t in TAILLES_RONDES:
        if t >= pas:
            return float(t)
    return float(TAILLES_RONDES[-1])


@dataclass
class Maillage:
    """Grille hexagonale à sommet plat, indexée de façon dense."""

    pas: float  # distance entre centres voisins (m)
    ox: float  # origine locale (m), pour garder des petits nombres
    oy: float
    qmin: int
    rmin: int
    nq: int
    nr: int

    @property
    def rayon(self) -> float:
        """Rayon du cercle circonscrit (centre vers sommet)."""
        return self.pas / RAC3

    @property
    def aire(self) -> float:
        return self.pas**2 * RAC3 / 2

    @property
    def n(self) -> int:
        return self.nq * self.nr

    @classmethod
    def couvrant(cls, emprise, pas: float, origine=None) -> Maillage:
        """Grille qui couvre l'emprise. Avec une origine fixée, deux fenêtres
        différentes partagent exactement les mêmes hexagones : c'est ce qui
        permet de calculer la France tuile par tuile puis de recoller."""
        minx, miny, maxx, maxy = emprise
        ox, oy = origine if origine is not None else (minx, miny)
        m = cls(pas, ox, oy, 0, 0, 1, 1)
        coins_x = np.array([minx, maxx, minx, maxx])
        coins_y = np.array([miny, miny, maxy, maxy])
        q, r = m._axial_brut(coins_x, coins_y)
        qmin, qmax = int(np.floor(q.min())) - 2, int(np.ceil(q.max())) + 2
        rmin, rmax = int(np.floor(r.min())) - 2, int(np.ceil(r.max())) + 2
        return cls(pas, ox, oy, qmin, rmin, qmax - qmin + 1, rmax - rmin + 1)

    def _axial_brut(self, x, y):
        a = self.rayon
        x = np.asarray(x, dtype=np.float64) - self.ox
        y = np.asarray(y, dtype=np.float64) - self.oy
        q = (2.0 / 3.0) * x / a
        r = (-x / 3.0 + RAC3 / 3.0 * y) / a
        return q, r

    def indice(self, x, y) -> np.ndarray:
        """Indice dense de la maille contenant chaque point (arrondi cubique)."""
        q, r = self._axial_brut(x, y)
        s = -q - r
        rq, rr, rs = np.round(q), np.round(r), np.round(s)
        dq, dr, ds = np.abs(rq - q), np.abs(rr - r), np.abs(rs - s)
        corr_q = (dq > dr) & (dq > ds)
        corr_r = ~corr_q & (dr > ds)
        rq = np.where(corr_q, -rr - rs, rq)
        rr = np.where(corr_r, -rq - rs, rr)
        iq = rq.astype(np.int64) - self.qmin
        ir = rr.astype(np.int64) - self.rmin
        return iq * self.nr + ir

    def qr(self, ids):
        ids = np.asarray(ids)
        return ids // self.nr + self.qmin, ids % self.nr + self.rmin

    def centres(self, ids):
        q, r = self.qr(ids)
        a = self.rayon
        x = a * 1.5 * q + self.ox
        y = a * RAC3 * (r + q / 2.0) + self.oy
        return x, y

    def sommets(self, ids) -> np.ndarray:
        """Tableau (n, 7, 2) des sommets de chaque hexagone, anneau fermé."""
        cx, cy = self.centres(ids)
        ang = np.deg2rad(np.arange(0, 420, 60))
        a = self.rayon
        return np.stack([cx[:, None] + a * np.cos(ang), cy[:, None] + a * np.sin(ang)], axis=-1)

    def voisins(self, ids) -> np.ndarray:
        """Tableau (n, 6) des indices voisins, -1 si hors de la grille."""
        q, r = self.qr(ids)
        qn = q[:, None] + DIRECTIONS[:, 0]
        rn = r[:, None] + DIRECTIONS[:, 1]
        iq, ir = qn - self.qmin, rn - self.rmin
        ok = (iq >= 0) & (iq < self.nq) & (ir >= 0) & (ir < self.nr)
        return np.where(ok, iq * self.nr + ir, -1)

    def anneau(self, ids, k: int = 2) -> np.ndarray:
        return _anneau(self, ids, k)


def _anneau(m, ids, k: int) -> np.ndarray:
    """Voisines jusqu'à la k-ième couronne (sans la maille elle-même ni
    doublons), -1 pour compléter les lignes."""
    ids = np.asarray(ids)
    v = m.voisins(ids)
    if len(ids) == 0:
        # Aucune maille (tuile de bord presque vide, en mer ou à l'étranger) :
        # le reshape plus bas ne sait pas deviner la largeur d'un tableau vide.
        d = v.shape[1]
        return np.empty((0, sum(d ** (i + 1) for i in range(k))), dtype=np.int64)
    couches = [v]
    for _ in range(k - 1):
        plat = v.ravel()
        w = m.voisins(np.maximum(plat, 0))
        w[plat < 0] = -1
        v = w.reshape(len(ids), -1)
        couches.append(v)
    A = np.concatenate(couches, axis=1)
    A[A == ids[:, None]] = -1
    A = np.sort(A, axis=1)
    dup = np.zeros_like(A, dtype=bool)
    dup[:, 1:] = A[:, 1:] == A[:, :-1]
    A[dup] = -1
    return A


@dataclass
class MaillageCarre:
    """Grille carrée, proposée en option. Plus simple à lire (lignes et
    colonnes), mais un carré a quatre voisins par les côtés et quatre par
    les coins, à des distances différentes : c'est pour ça que l'hexagone
    reste le choix par défaut."""

    pas: float  # côté du carré (m)
    ox: float
    oy: float
    nx: int
    ny: int

    @property
    def rayon(self) -> float:
        return self.pas / math.sqrt(2.0)

    @property
    def aire(self) -> float:
        return self.pas**2

    @property
    def n(self) -> int:
        return self.nx * self.ny

    @classmethod
    def couvrant(cls, emprise, pas: float) -> "MaillageCarre":
        minx, miny, maxx, maxy = emprise
        nx = int(np.ceil((maxx - minx) / pas)) + 1
        ny = int(np.ceil((maxy - miny) / pas)) + 1
        return cls(pas, minx, miny, nx, ny)

    def indice(self, x, y) -> np.ndarray:
        ix = np.floor((np.asarray(x, dtype=np.float64) - self.ox) / self.pas).astype(np.int64)
        iy = np.floor((np.asarray(y, dtype=np.float64) - self.oy) / self.pas).astype(np.int64)
        ix = np.clip(ix, 0, self.nx - 1)
        iy = np.clip(iy, 0, self.ny - 1)
        return ix * self.ny + iy

    def centres(self, ids):
        ids = np.asarray(ids)
        ix, iy = ids // self.ny, ids % self.ny
        return self.ox + (ix + 0.5) * self.pas, self.oy + (iy + 0.5) * self.pas

    def sommets(self, ids) -> np.ndarray:
        cx, cy = self.centres(ids)
        h = self.pas / 2
        dx = np.array([-h, h, h, -h, -h])
        dy = np.array([-h, -h, h, h, -h])
        return np.stack([cx[:, None] + dx, cy[:, None] + dy], axis=-1)

    def voisins(self, ids) -> np.ndarray:
        ids = np.asarray(ids)
        ix, iy = ids // self.ny, ids % self.ny
        d = np.array([(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)])
        jx = ix[:, None] + d[:, 0]
        jy = iy[:, None] + d[:, 1]
        ok = (jx >= 0) & (jx < self.nx) & (jy >= 0) & (jy < self.ny)
        return np.where(ok, jx * self.ny + jy, -1)

    def anneau(self, ids, k: int = 2) -> np.ndarray:
        return _anneau(self, ids, k)


FORMES = {"hexagone": Maillage, "carre": MaillageCarre}


def creer_maillage(forme: str, emprise, pas: float):
    return FORMES.get(forme, Maillage).couvrant(emprise, pas)
