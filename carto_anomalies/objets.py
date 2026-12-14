"""Objets d'anomalie : ce qui, précisément, rend une maille suspecte.

Le score par maille dit où regarder. Mais pour l'Arcep, « la maille 5654 est
suspecte » ne suffit pas : il faut pouvoir dire « ce segment de 630 m, ici,
sépare de la très bonne couverture d'une couverture limitée en ligne
parfaitement droite ». On extrait donc des objets géométriques, chacun avec
ses mesures et sa rareté sur l'ensemble de la zone :

- segment rectiligne : une frontière droite d'au moins 500 m (réglable), même légèrement inclinée ;
- zone isolée : un trou ou un îlot de plus de 400 m², bordé sur au moins
  80 % de son contour par un même niveau, avec au moins deux niveaux d'écart ;
- bande fine : une lanière d'au plus deux pixels de large et d'au moins
  150 m de long, coincée dans un même niveau (l'équivalent raster des
  « sliver polygons » en SIG) ;
- transition brutale : une portion de frontière d'au moins 100 m où l'on
  passe d'un niveau à un niveau non voisin sans palier intermédiaire ;
- morcellement : les confettis d'une maille morcelée (au moins 4 par
  défaut), regroupés en un seul objet par maille pour pouvoir les montrer.

Toutes ces valeurs sont des réglages par défaut, modifiables dans l'outil.

La rareté est une fréquence empirique : la part des objets du même genre, sur
toute la zone analysée, qui sont au moins aussi marqués. C'est elle qui
permet d'écrire « 3 frontières sur 1,2 million sont aussi longues ».
"""

from __future__ import annotations

import math
import threading

import numpy as np
import shapely
from scipy import ndimage

from .descripteurs import BIT_BANDE, BIT_BRUTAL, BIT_ENCLAVE, BIT_MICRO
from .lecture import NOMS_NIVEAUX

HUIT = np.ones((3, 3), dtype=bool)  # 8-connexité : une bande en diagonale reste d'un seul tenant
NIV_COURT = {0: "rien", 1: "limitée", 2: "bonne", 3: "très bonne"}


def _n(v) -> str:
    """Nombre entier avec espace fine comme séparateur de milliers."""
    return f"{int(round(v)):,}".replace(",", "\u202f")


def _pluriel(n: int, sing: str, plur: str) -> str:
    return sing if n <= 1 else plur


def _niv(k) -> str:
    return NOMS_NIVEAUX.get(int(k), "hors zone").lower()


def _composantes(masque: np.ndarray, taille_min: int):
    """Composantes connexes d'un masque : graine, boîte, taille."""
    lab, n = ndimage.label(masque, structure=HUIT)
    if n == 0:
        return None
    taille = np.bincount(lab.ravel(), minlength=n + 1)
    idx = np.flatnonzero(lab.ravel())
    labs = lab.ravel()[idx]
    W = masque.shape[1]
    r, c = idx // W, idx % W
    graine = np.full(n + 1, np.iinfo(np.int64).max)
    np.minimum.at(graine, labs, idx)
    boites = [np.full(n + 1, v, dtype=np.int64) for v in (masque.shape[0], 0, W, 0)]
    np.minimum.at(boites[0], labs, r)
    np.maximum.at(boites[1], labs, r)
    np.minimum.at(boites[2], labs, c)
    np.maximum.at(boites[3], labs, c)
    garder = np.flatnonzero(taille >= taille_min)
    garder = garder[garder > 0]
    return {
        "taille": taille[garder],
        "graine": graine[garder],
        "r0": boites[0][garder],
        "r1": boites[1][garder],
        "c0": boites[2][garder],
        "c1": boites[3][garder],
        "n_total": n,
        "toutes_tailles": taille[1:],
    }


def _rarete_queue(valeurs_toutes: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Part des valeurs de référence supérieures ou égales à v."""
    tri = np.sort(valeurs_toutes)
    return (len(tri) - np.searchsorted(tri, v, side="left")) / max(len(tri), 1)


def _union_pixels(m: np.ndarray, g, r0: int, c0: int):
    """Union de rectangles : une boîte par suite horizontale de pixels."""
    res = g.res
    boites = []
    for i in range(m.shape[0]):
        ligne = np.concatenate([[0], m[i].astype(np.int8), [0]])
        d = np.diff(ligne)
        for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1), strict=True):
            y0 = g.y1 - (r0 + i + 1) * res
            boites.append(shapely.box(g.x0 + (c0 + a) * res, y0, g.x0 + (c0 + b) * res, y0 + res))
    return shapely.union_all(boites)


class Objets:
    """Table des objets d'anomalie d'une analyse."""

    def __init__(self, L, R, grille, maillage, binaire: bool):
        self.L, self.R, self.grille, self.maillage = L, R, grille, maillage
        res = grille.res
        pos = np.full(maillage.n, -1)
        pos[R.ids] = np.arange(len(R.ids))
        self._pos = pos
        lignes = []

        # 1. Segments rectilignes -------------------------------------------
        ru = R.runs
        if len(ru["lg"]):
            total = R.hist_runs.sum()
            cumul = np.cumsum(R.hist_runs[::-1])[::-1]  # nombre de frontières >= longueur
            n_hist = len(cumul)
            for i in range(len(ru["lg"])):
                sens, r, c, lg = ru["sens"][i], int(ru["r"][i]), int(ru["c"][i]), int(ru["lg"][i])
                # r2, c2, long_m : ajoutés avec les frontières inclinées ; une
                # analyse plus ancienne ne les a pas (frontière d'un seul tenant).
                if "r2" in ru and len(ru["r2"]) == len(ru["lg"]):
                    r2, c2, long_m = int(ru["r2"][i]), int(ru["c2"][i]), float(ru["long_m"][i])
                else:
                    r2, c2, long_m = (r, c + lg, lg * res) if sens == "h" else (r + lg, c, lg * res)
                incline = (r2 != r) if sens == "h" else (c2 != c)
                if sens == "h":
                    x, y = grille.x0 + (c + c2) / 2 * res, grille.y1 - ((r + r2) / 2 + 1) * res
                    cotes = ("nord", "sud")
                    angle = math.degrees(math.atan2(abs(r2 - r), max(abs(c2 - c), 1)))
                else:
                    x, y = grille.x0 + ((c + c2) / 2 + 1) * res, grille.y1 - (r + r2) / 2 * res
                    cotes = ("ouest", "est")
                    angle = math.degrees(math.atan2(abs(c2 - c), max(abs(r2 - r), 1)))
                na, nb = int(ru["niv_a"][i]), int(ru["niv_b"][i])
                k = min(max(int(round(long_m / res)), 0), n_hist - 1)
                n_sup = int(cumul[k]) if long_m / res < n_hist else 0
                rare = max(n_sup, 1) / total  # au moins elle-même
                orient = "est-ouest" if sens == "h" else "nord-sud"
                forme_txt = f"droite de {long_m:.0f} m, orientée {orient}" + (f" et inclinée de {angle:.1f}°" if incline else "")
                lignes.append(
                    {
                        "type": "Discontinuité rectiligne",
                        "forme": "segment",
                        "x": x,
                        "y": y,
                        "longueur_m": round(long_m),
                        "orientation": orient + (f", inclinée de {angle:.1f}°" if incline else ""),
                        "niv_a": na,
                        "niv_b": nb,
                        "cotes": cotes,
                        "rarete": float(rare),
                        "rare_n": max(n_sup, 1),
                        "rare_total": int(total),
                        "geo": ("segment", sens, r, c, lg, r2, c2),
                        "texte": (
                            f"Frontière {forme_txt}, entre {_niv(na)} au {cotes[0]} et {_niv(nb)} au {cotes[1]}. "
                            + (f"Sur les {_n(total)} frontières droites de la zone, {_n(n_sup)} "
                               f"{_pluriel(n_sup, 'est', 'sont')} au moins aussi {_pluriel(n_sup, 'longue', 'longues')}."
                               if n_sup else
                               f"Aucune des {_n(total)} frontières droites d'un seul tenant de la zone n'est aussi longue : "
                               f"celle-ci est faite de morceaux alignés, comme le dessinent les limites de calcul sur une grille inclinée.")
                        ),
                    }
                )

        # 2. Zones isolées -----------------------------------------------------
        en = R.enclaves
        if len(en["taille"]):
            poids = np.abs(en["entoure"] - en["niveau"]) * en["taille"]
            rare = _rarete_queue(poids, poids) * len(poids) / max(R.n_zones, 1)
            for i in range(len(en["taille"])):
                k, e, t = int(en["niveau"][i]), int(en["entoure"][i]), int(en["taille"][i])
                g = int(en["graine"][i])
                r, c = g // grille.W, g % grille.W
                rc = (en["r0"][i] + en["r1"][i]) / 2 + 0.5
                cc = (en["c0"][i] + en["c1"][i]) / 2 + 0.5
                trou = k < e
                pc = 100 * float(en["part"][i]) if "part" in en and len(en["part"]) else 100.0
                k2 = int(en["mixte"][i]) if "mixte" in en and len(en["mixte"]) else -1
                lignes.append(
                    {
                        "type": "Zone isolée",
                        "forme": "trou" if trou else "îlot",
                        "x": grille.x0 + cc * res,
                        "y": grille.y1 - rc * res,
                        "surface_m2": t * res * res,
                        "niv_a": k,
                        "niv_b": e,
                        "rarete": float(rare[i]),
                        "rare_n": int(max(1, round(rare[i] * R.n_zones))),
                        "rare_total": int(R.n_zones),
                        "geo": (("drapeau", BIT_ENCLAVE) if k2 >= 0 else ("classe", k)) + (r, c, int(en["r0"][i]), int(en["r1"][i]), int(en["c0"][i]), int(en["c1"][i])),
                        "texte": (
                            (f"{'Trou' if trou else 'Îlot'} de {_n(t * res * res)} m² mêlant {_niv(k)} et {_niv(k2)}, entouré par de la {_niv(e)} "
                             if k2 >= 0 else
                             f"{'Trou' if trou else 'Îlot'} de {_n(t * res * res)} m² en {_niv(k)}, bordé à {pc:.0f} % par de la {_niv(e)} ")
                            + 
                            f"({abs(e - k)} niveaux d'écart). Sur les {_n(R.n_zones)} zones de la carte, "
                            f"{_n(max(1, round(rare[i] * R.n_zones)))} "
                            f"{_pluriel(max(1, round(rare[i] * R.n_zones)), 'seule est une enclave', 'sont des enclaves')} au moins aussi marquée"
                            f"{_pluriel(max(1, round(rare[i] * R.n_zones)), '', 's')}."
                        ),
                    }
                )

        # 3. Bandes fines -------------------------------------------------------
        bd = R.bandes or {}
        if bd and len(bd.get("pixels", [])):
            rare = _rarete_queue(R.longueurs_bandes, bd["longueur_m"])
            n_tot = len(R.longueurs_bandes)
            for i in range(len(bd["pixels"])):
                g = int(bd["graine"][i])
                r, c = g // grille.W, g % grille.W
                r0, r1, c0, c1 = (int(bd[k][i]) for k in ("r0", "r1", "c0", "c1"))
                lg, la = float(bd["longueur_m"][i]), float(bd["largeur_m"][i])
                k, e = int(bd["niveau"][i]), int(bd["autour"][i])
                n_sup = max(1, round(rare[i] * n_tot))
                lignes.append(
                    {
                        "type": "Bande fine",
                        "forme": "bande",
                        "x": grille.x0 + ((c0 + c1) / 2 + 0.5) * res,
                        "y": grille.y1 - ((r0 + r1) / 2 + 0.5) * res,
                        "pixels": int(bd["pixels"][i]),
                        "longueur_m": round(lg),
                        "largeur_m": round(la, 1),
                        "niv_a": k,
                        "niv_b": e,
                        "rarete": float(rare[i]),
                        "rare_n": int(n_sup),
                        "rare_total": int(n_tot),
                        "geo": ("drapeau", BIT_BANDE, r, c, r0, r1, c0, c1),
                        "texte": (
                            f"Lanière de {_niv(k)} longue d'environ {lg:.0f} m pour {la:.0f} m de large en moyenne, "
                            f"coincée dans de la {_niv(e)}. Une zone aussi étroite et aussi longue ressemble aux "
                            f"« sliver polygons » qui apparaissent quand on superpose deux découpages légèrement décalés. "
                            f"Sur les {_n(n_tot)} parties étroites de la zone, {_n(n_sup)} "
                            f"{_pluriel(n_sup, 'est', 'sont')} au moins aussi {_pluriel(n_sup, 'longue', 'longues')}."
                        ),
                    }
                )

        # 4. Transitions brutales (déjà filtrées par longueur dans les critères)
        if not binaire:
            cr = _composantes((R.drapeaux & BIT_BRUTAL) > 0, 1)
            if cr is not None and len(cr["taille"]):
                ref = R.tailles_ruptures if R.tailles_ruptures is not None and len(R.tailles_ruptures) else cr["toutes_tailles"]
                rare = _rarete_queue(ref, cr["taille"])
                cr["n_total"] = len(ref)
                for i in range(len(cr["taille"])):
                    lignes.append(self._objet_pixels("Transition brutale", "rupture", cr, i, rare[i], BIT_BRUTAL))

        # 5. Morcellement : un objet par maille morcelée, qui regroupe ses
        # confettis (sinon chaque confetti, d'un à quatre pixels, serait un
        # objet à part, et il y en a des milliers).
        lignes += self._lignes_morcellement()

        # Rattachement aux mailles ----------------------------------------------
        self.table = []
        if lignes:
            x = np.array([o["x"] for o in lignes])
            y = np.array([o["y"] for o in lignes])
            cellules = pos[maillage.indice(x, y)]
            for o, cell in zip(lignes, cellules, strict=True):
                if cell >= 0:
                    o["maille"] = int(cell)
                    self.table.append(o)
        for i, o in enumerate(self.table):
            o["id"] = i
        self.par_maille: dict[int, list[int]] = {}
        for o in self.table:
            self.par_maille.setdefault(o["maille"], []).append(o["id"])
        for ids in self.par_maille.values():
            ids.sort(key=lambda j: self.table[j]["rarete"])
        self._morcel_ok = True

    def _lignes_morcellement(self) -> list:
        R, g, m = self.R, self.grille, self.maillage
        X = getattr(R, "X", None) or {}
        if "micro_zones" not in X or "n_micro" not in (R.detail or {}):
            return []
        mz = np.asarray(X["micro_zones"])
        nm = np.asarray(R.detail["n_micro"])
        ks = np.flatnonzero(mz > 0)
        if not len(ks):
            return []
        ref = nm[nm > 0]
        rare = _rarete_queue(ref, nm[ks])
        cx, cy = m.centres(R.ids[ks])
        hexa = m.sommets(R.ids[ks])
        res = g.res
        lignes = []
        for n_, (k, x, y, h) in enumerate(zip(ks, cx, cy, hexa, strict=True)):
            xs, ys = h[:, 0], h[:, 1]
            c0 = max(0, int(np.floor((xs.min() - g.x0) / res)))
            c1 = min(g.W - 1, int(np.floor((xs.max() - g.x0) / res)))
            r0 = max(0, int(np.floor((g.y1 - ys.max()) / res)))
            r1 = min(g.H - 1, int(np.floor((g.y1 - ys.min()) / res)))
            if r1 < r0 or c1 < c0:
                continue
            bloc = (R.drapeaux[r0 : r1 + 1, c0 : c1 + 1] & BIT_MICRO) > 0
            if not bloc.any():
                continue
            poly = shapely.Polygon(h)
            rr, cc = np.nonzero(bloc)
            dedans = shapely.contains_xy(poly, g.x0 + (c0 + cc + 0.5) * res, g.y1 - (r0 + rr + 0.5) * res)
            px = int(dedans.sum())
            if px == 0:
                continue
            niveaux = np.unique(self.L[r0 : r1 + 1, c0 : c1 + 1][rr[dedans], cc[dedans]])
            niveaux = niveaux[niveaux <= 3]
            n_conf = int(nm[k])
            n_sup = max(1, int(round(rare[n_] * len(ref))))
            o = {
                "type": "Morcellement",
                "forme": "confettis",
                "x": float(x),
                "y": float(y),
                "pixels": px,
                "confettis": n_conf,
                "surface_m2": round(px * res * res),
                "etendue_m": float(m.pas),
                "niveaux": [int(v) for v in niveaux],
                "rarete": float(rare[n_]),
                "rare_n": n_sup,
                "rare_total": int(len(ref)),
                "geo": ("hexagone", BIT_MICRO, r0, r1, c0, c1, tuple(float(v) for v in h[:, :2].ravel())),
                "texte": (
                    f"{_n(n_conf)} confettis de couverture dans la maille ({_n(px * res * res)} m² en tout) : de très petites "
                    f"zones, de moins de {_n(R.seuils.get('isole_surface_min_m2', 400) if R.seuils else 400)} m² chacune, "
                    f"d'un niveau qui tranche avec ce qui les entoure. Elles sont surlignées en violet sur la carte. "
                    f"Sur les {_n(len(ref))} mailles de la zone qui ont des confettis, {_n(n_sup)} "
                    f"{_pluriel(n_sup, 'en a', 'en ont')} au moins autant."
                ),
            }
            lignes.append(o)
        return lignes

    _verrou = threading.Lock()

    def completer(self) -> None:
        """Ajoute les objets de morcellement à une table calculée avant qu'ils
        existent (analyse préparée et gardée sur le disque). Les numéros des
        objets déjà présents ne changent pas."""
        if getattr(self, "_morcel_ok", False):
            return
        with Objets._verrou:
            if getattr(self, "_morcel_ok", False):
                return
            try:
                lignes = self._lignes_morcellement()
            except Exception:  # noqa: BLE001 - un objet en moins vaut mieux qu'une page en erreur
                lignes = []
            if lignes:
                x = np.array([o["x"] for o in lignes])
                y = np.array([o["y"] for o in lignes])
                cellules = self._pos[self.maillage.indice(x, y)]
                touchees = set()
                for o, cell in zip(lignes, cellules, strict=True):
                    if cell >= 0:
                        o["maille"] = int(cell)
                        o["id"] = len(self.table)
                        self.table.append(o)
                        self.par_maille.setdefault(o["maille"], []).append(o["id"])
                        touchees.add(o["maille"])
                for c in touchees:
                    self.par_maille[c].sort(key=lambda j: self.table[j]["rarete"])
            self._morcel_ok = True

    def _objet_pixels(self, type_, forme, comp, i, rare, bit):
        g = self.grille
        res = g.res
        graine = int(comp["graine"][i])
        r, c = graine // g.W, graine % g.W
        r0, r1, c0, c1 = (int(comp[k][i]) for k in ("r0", "r1", "c0", "c1"))
        t = int(comp["taille"][i])
        n_tot = int(comp["n_total"])
        n_sup = max(1, round(rare * n_tot))
        bloc = self.L[r0 : r1 + 1, c0 : c1 + 1]
        dr = self.R.drapeaux[r0 : r1 + 1, c0 : c1 + 1]
        niveaux = np.unique(bloc[((dr & bit) > 0) & (bloc <= 3)])
        etendue = max(r1 - r0 + 1, c1 - c0 + 1) * res
        o = {
            "type": type_,
            "forme": forme,
            "x": g.x0 + ((c0 + c1) / 2 + 0.5) * res,
            "y": g.y1 - ((r0 + r1) / 2 + 0.5) * res,
            "pixels": t,
            "etendue_m": float(etendue),
            "niveaux": [int(v) for v in niveaux],
            "rarete": float(rare),
            "rare_n": int(n_sup),
            "rare_total": int(n_tot),
            "geo": ("drapeau", bit, r, c, r0, r1, c0, c1),
        }
        bas, haut = (int(niveaux.min()), int(niveaux.max())) if len(niveaux) else (0, 0)
        o["niv_a"], o["niv_b"] = haut, bas
        o["longueur_m"] = round(t * res / 2)
        o["texte"] = (
            f"Sur environ {t * res / 2:.0f} m de frontière, on passe directement de {_niv(haut)} à {_niv(bas)}, "
            f"sans le palier intermédiaire qu'on attendrait d'un signal qui s'atténue. "
            f"Sur les {_n(n_tot)} ruptures de la zone, {_n(n_sup)} {_pluriel(n_sup, 'est', 'sont')} au moins aussi "
            f"{_pluriel(n_sup, 'étendue', 'étendues')}."
        )
        return o

    # -- géométrie, calculée seulement quand on en a besoin -------------------
    def geometrie(self, oid: int) -> shapely.Geometry:
        g = self.grille
        res = g.res
        geo = self.table[oid]["geo"]
        if geo[0] == "segment" and len(geo) == 7:
            _, sens, r, c, lg, r2, c2 = geo
            if sens == "h":
                return shapely.LineString([(g.x0 + c * res, g.y1 - (r + 1) * res), (g.x0 + c2 * res, g.y1 - (r2 + 1) * res)])
            return shapely.LineString([(g.x0 + (c + 1) * res, g.y1 - r * res), (g.x0 + (c2 + 1) * res, g.y1 - r2 * res)])
        if geo[0] == "segment":
            _, sens, r, c, lg = geo
            if sens == "h":
                y = g.y1 - (r + 1) * res
                return shapely.LineString([(g.x0 + c * res, y), (g.x0 + (c + lg) * res, y)])
            x = g.x0 + (c + 1) * res
            return shapely.LineString([(x, g.y1 - r * res), (x, g.y1 - (r + lg) * res)])
        if geo[0] == "hexagone":
            _, bit, r0, r1, c0, c1, h = geo
            m = (self.R.drapeaux[r0 : r1 + 1, c0 : c1 + 1] & bit) > 0
            poly = shapely.Polygon(np.asarray(h).reshape(-1, 2))
            rr, cc = np.nonzero(m)
            dedans = shapely.contains_xy(poly, g.x0 + (c0 + cc + 0.5) * res, g.y1 - (r0 + rr + 0.5) * res)
            m[:] = False
            m[rr[dedans], cc[dedans]] = True
            return _union_pixels(m, g, r0, c0)
        quoi, val, r, c, r0, r1, c0, c1 = geo
        bloc = self.L[r0 : r1 + 1, c0 : c1 + 1] == val if quoi == "classe" else (self.R.drapeaux[r0 : r1 + 1, c0 : c1 + 1] & val) > 0
        lab, _ = ndimage.label(bloc, structure=HUIT if quoi == "drapeau" else None)
        m = lab == lab[r - r0, c - c0]
        return _union_pixels(m, g, r0, c0)

    def resume(self) -> dict:
        types = {}
        for o in self.table:
            types[o["type"]] = types.get(o["type"], 0) + 1
        return types
