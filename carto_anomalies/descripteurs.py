"""Descripteurs calculés pour chaque maille.

Chaque descripteur est orienté de la même façon : plus il est grand, plus la
maille est suspecte. Ça simplifie le scoring (ECOD peut alors ne regarder que
la queue droite) et surtout la lecture des justifications.

Les descripteurs reprennent les quatre familles d'anomalies de notre
recherche :
1. zone isolée          -> zones_isolees, micro_zones
2. polygone très fin     -> bandes_fines
3. discontinuité / trou  -> bords_rectilignes (et zones_isolees pour les trous)
4. valeur aberrante      -> ecart_voisinage
On en ajoute un cinquième qui vient de la physique radio : le signal s'atténue
progressivement, donc passer directement de "très bonne couverture" à "pas de
couverture" sans niveau intermédiaire est suspect (transitions_brutales).
Et un sixième plus général, la densité de frontières, qui mesure le
morcellement.

Tout est calculé sur le raster des niveaux, en trois passes : composantes
connexes (scipy.ndimage.label, 4-connexité), puis transitions et bandes fines
par blocs de lignes, puis frontières droites. Les comptages par maille se font
avec numpy.bincount.
"""

from __future__ import annotations

import math
import warnings
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from .maillage import Maillage
from .rasterisation import HORS_ZONE, Grille

# Bits du raster de "drapeaux", utilisé pour surligner les pixels en cause
# dans la vignette de détail d'une maille.
BIT_BANDE = 1
BIT_ENCLAVE = 2
BIT_RECTILIGNE = 4
BIT_MICRO = 8
BIT_BRUTAL = 16
BIT_PETIT = 32  # pixel d'une petite zone (interne, jamais surligné)

# Seuils réglables, en unités physiques (mètres, m², niveaux). Ce sont les
# valeurs par défaut ; l'interface permet de les changer type par type et de
# relancer l'analyse. Chaque valeur est justifiée dans le dossier.
SEUILS_DEFAUT = {
    "rect_longueur_m": 500.0,  # voir la note sous ce dictionnaire
    "isole_surface_min_m2": 400.0,  # en dessous : un confetti, pas une zone (4 pixels de 10 m)
    "isole_ecart": 2,  # écart minimal de niveau entre la zone et ce qui l'entoure
    "bande_longueur_m": 150.0,  # longueur minimale d'une bande fine
    "bande_largeur_px": 2,  # largeur maximale d'une bande fine, en pixels
    "bande_part": 0.7,  # part du bord d'une bande occupée par un même niveau
    "isole_part": 0.8,  # part du contour d'une zone isolée bordée par un même niveau
    "rupture_longueur_m": 100.0,  # longueur minimale d'une frontière en rupture
    "morcel_min": 4,  # confettis minimum dans une maille pour parler de morcellement
    "voisinage_z": 3.0,  # écart minimal au voisinage, en écarts robustes
}
# Frontières droites : 1 km au départ (demande de l'Arcep), ramené à 500 m le
# 30 novembre 2026, compté sur une grille d'origine de 10 m (multiplié par la
# taille du pixel d'origine ailleurs, voir calculer_descripteurs). Aucune frontière de La Réunion n'atteint 1 km (la plus
# longue de la 4G de ZEOP fait 660 m), alors que l'excès de frontières droites
# par rapport à des frontières naturelles commence vers 250 m (dossier,
# expérience E1) : 500 m garde les plus nettes. Le préréglage « Défauts de
# fabrication » reprend le kilomètre demandé par l'Arcep.

# Seuils internes, non exposés.
MORCEAU_MIN_PX = 4  # plus petit morceau d'une frontière droite inclinée (pente d'au plus 1/4)
SURFACE_ENCLAVE_MAX_M2 = 50000.0  # 5 ha : au-delà ce n'est plus une "petite" zone
LISSAGE_TRANSITIONS = 20.0  # paires fictives ajoutées pour stabiliser le ratio
# Compatibilité avec les anciens noms
LONGUEUR_RECTILIGNE_M = SEUILS_DEFAUT["rect_longueur_m"]
SURFACE_MICRO_M2 = SEUILS_DEFAUT["isole_surface_min_m2"]

DESCRIPTEURS = [
    "transitions_brutales",
    "densite_frontieres",
    "micro_zones",
    "zones_isolees",
    "bandes_fines",
    "bords_rectilignes",
    "ecart_voisinage",
]


@dataclass
class ResultatDescripteurs:
    ids: np.ndarray  # indices denses des mailles retenues
    n_px: np.ndarray
    fractions: np.ndarray  # (n, 4) part de chaque niveau 0..3
    qualite: np.ndarray  # niveau moyen ramené entre 0 et 1
    X: dict  # nom du descripteur -> tableau (n,)
    detail: dict  # comptages bruts utiles aux justifications
    a_scorer: np.ndarray  # booléen : maille comparée par le modèle
    drapeaux: np.ndarray  # raster uint8 de bits
    # Matière première des objets d'anomalie (voir objets.py) :
    runs: dict = None  # longues frontières droites gardées
    hist_runs: np.ndarray = None  # histogramme de TOUTES les frontières droites, pour la rareté
    enclaves: dict = None  # zones isolées (graine, boîte, niveaux, taille)
    n_zones: int = 0  # nombre total de zones connexes sur la carte
    bandes: dict = None  # bandes fines gardées (graine, boîte, longueur, largeur, niveaux)
    longueurs_bandes: np.ndarray = None  # longueur de toutes les parties fines, pour la rareté
    tailles_ruptures: np.ndarray = None  # taille de toutes les ruptures, pour la rareté
    seuils: dict = None


def _coord_pixels(grille: Grille, r0: int, r1: int):
    cols = grille.x0 + (np.arange(grille.W) + 0.5) * grille.res
    rows = grille.y1 - (np.arange(r0, r1) + 0.5) * grille.res
    return np.broadcast_to(cols, (r1 - r0, grille.W)), np.broadcast_to(rows[:, None], (r1 - r0, grille.W))


def _runs(E: np.ndarray):
    """Débuts et longueurs des suites de True sur chaque ligne de E."""
    Ep = np.zeros((E.shape[0], E.shape[1] + 2), dtype=np.int8)
    Ep[:, 1:-1] = E
    d = np.diff(Ep, axis=1)
    rs, cs = np.nonzero(d == 1)
    re, ce = np.nonzero(d == -1)
    return rs, cs, ce - cs


def _chainer(ligne: np.ndarray, debut: np.ndarray, lg: np.ndarray, na: np.ndarray, nb: np.ndarray, seuil: int) -> list:
    """Frontières droites légèrement inclinées.

    Sur le raster de 10 m, une frontière droite qui n'est pas exactement
    horizontale ou verticale devient un escalier : des morceaux droits sur
    des lignes voisines, chacun commençant là où finit le précédent. C'est le
    cas de toutes les cartes de métropole, dont la grille d'origine suit les
    méridiens et les parallèles et apparaît tournée de 1 à 5 degrés en
    Lambert-93 : une coupure parfaitement droite de 2 km y était découpée en
    morceaux de 100 à 500 m, tous sous le seuil.

    On recolle ces morceaux quand ils forment une droite discrète : même
    paire de niveaux, une marche d'une seule ligne, toujours dans le même
    sens, et des morceaux intérieurs de longueurs presque égales (à deux
    pixels près ; les deux bouts peuvent être plus courts). Rend la liste des
    chaînes retenues (indices des morceaux, dans l'ordre), d'au moins deux
    morceaux et d'au moins `seuil` pixels de long en tout."""
    garder = np.flatnonzero(lg >= MORCEAU_MIN_PX)
    if len(garder) < 2:
        return []
    li, de, lo = ligne[garder].astype(np.int64), debut[garder].astype(np.int64), lg[garder].astype(np.int64)
    pa, pb = na[garder], nb[garder]
    base = int(max(de.max(), (de + lo).max())) + 3
    cles = li * base + de
    ordre = np.argsort(cles, kind="stable")
    tri = cles[ordre]

    def successeur(delta):
        voulu = (li + delta) * base + (de + lo)
        k = np.searchsorted(tri, voulu)
        k = np.minimum(k, len(tri) - 1)
        ok = tri[k] == voulu
        j = np.where(ok, ordre[k], -1)
        meme = (j >= 0) & (pa[np.maximum(j, 0)] == pa) & (pb[np.maximum(j, 0)] == pb)
        return np.where(meme, j, -1)

    chaines = []
    for delta in (1, -1):
        suiv = successeur(delta)
        if not (suiv >= 0).any():
            continue
        a_pred = np.zeros(len(li), dtype=bool)
        a_pred[suiv[suiv >= 0]] = True
        for i0 in np.flatnonzero((suiv >= 0) & ~a_pred):
            morceaux = [int(i0)]
            i = int(i0)
            while suiv[i] >= 0:
                i = int(suiv[i])
                morceaux.append(i)
            if lo[morceaux].sum() < seuil:
                continue
            # Découpe en droites régulières : on ajoute les morceaux tant que
            # les morceaux intérieurs restent de longueurs presque égales.
            cour = [morceaux[0]]
            for m in morceaux[1:]:
                essai = cour + [m]
                inter = lo[essai[1:-1]] if len(essai) > 2 else lo[essai]
                if len(essai) > 2 and (inter.max() - inter.min() > 2 or lo[essai[0]] > inter.max() + 2):
                    if len(cour) >= 2 and lo[cour].sum() >= seuil:
                        chaines.append(cour)
                    cour = [m]
                else:
                    cour = essai
            if len(cour) >= 2 and lo[cour].sum() >= seuil:
                inter = lo[cour[1:-1]]
                if len(inter) == 0 or lo[cour[-1]] <= inter.max() + 2:
                    chaines.append(cour)
                elif len(cour) > 2 and lo[cour[:-1]].sum() >= seuil:
                    chaines.append(cour[:-1])
    # Un morceau ne sert qu'à une chaîne : la plus longue.
    chaines.sort(key=lambda c: -int(lo[c].sum()))
    pris = set()
    retenues = []
    for c in chaines:
        if pris.isdisjoint(c):
            pris.update(c)
            retenues.append([int(garder[i]) for i in c])
    return retenues


def _aretes(L: np.ndarray):
    """Paires de pixels voisins (4-connexité) de niveaux différents, dans les
    deux sens, en indices à plat. Calculées une fois : elles servent à savoir
    ce qui borde chaque zone sans repasser sur tout le raster."""
    H, W = L.shape
    idx = np.arange(H * W, dtype=np.int32).reshape(H, W)
    dh = L[:, :-1] != L[:, 1:]
    dv = L[:-1, :] != L[1:, :]
    a = np.concatenate([idx[:, :-1][dh], idx[:-1, :][dv]])
    b = np.concatenate([idx[:, 1:][dh], idx[1:, :][dv]])
    return np.concatenate([a, b]), np.concatenate([b, a])


def _classes_voisines(lab: np.ndarray, nlab: int, L: np.ndarray, k: int, garder: np.ndarray, aretes) -> np.ndarray:
    """Pour chaque composante gardée, nombre de côtés de pixel qu'elle partage
    avec chaque classe voisine : colonnes 0 à 3 pour les niveaux, 4 pour
    l'extérieur et le bord de la sélection."""
    ia, ib = aretes
    Lf, lf = L.ravel(), lab.ravel()
    sel = Lf[ia] == k
    A = lf[ia[sel]]
    m = garder[A]
    comptes = np.bincount(A[m].astype(np.int64) * 5 + np.minimum(Lf[ib[sel][m]], 4), minlength=(nlab + 1) * 5)
    comptes = comptes.reshape(nlab + 1, 5)
    for bord in (lab[0], lab[-1], lab[:, 0], lab[:, -1]):
        u = np.unique(bord)
        comptes[u, 4] += 10**6  # toucher le bord interdit d'être "entouré"
    comptes[0] = 0
    return comptes


def facteur_pixel(cote_source: float | None, res: float) -> int:
    """Combien de pixels de calcul fait le pixel d'origine de l'opérateur.

    Les seuils exprimés « en pixels » (largeur d'une bande fine) parlent du
    pixel de la carte d'origine, pas de notre grille de calcul. À La Réunion
    c'est la même chose (10 m). En métropole le pixel d'origine fait environ
    43 x 62 m et on calcule à 10 m : une bande d'un ou deux pixels d'origine
    fait 40 à 90 m de large, soit 4 à 9 pixels de calcul. Tant qu'on comptait
    en pixels de calcul (2 pixels = 20 m), aucune bande ne pouvait exister en
    métropole : c'est pour ça qu'elles avaient disparu de la France entière
    quand le calcul est passé de 50 m à 10 m (version du 3 novembre)."""
    if not cote_source or cote_source <= res * 1.5:
        return 1
    return max(1, int(round(cote_source / res)))


def calculer_descripteurs(L: np.ndarray, grille: Grille, maillage: Maillage, binaire: bool = False, progression=None, bloc: int = 256, seuils: dict | None = None,
                          cote_source: float | None = None) -> ResultatDescripteurs:
    S = {**SEUILS_DEFAUT, **(seuils or {})}
    H, W, res = grille.H, grille.W, grille.res
    fp = facteur_pixel(cote_source, res)
    n = maillage.n
    drapeaux = np.zeros((H, W), dtype=np.uint8)
    Lp = np.pad(L, 1, constant_values=HORS_ZONE)

    comptes = np.zeros(n * 4, dtype=np.int64)
    paires = np.zeros(n, dtype=np.int64)
    diff = np.zeros(n, dtype=np.int64)
    rect_long = np.zeros(n, dtype=np.float64)
    rect_max = np.zeros(n, dtype=np.float64)
    # La longueur d'une frontière droite se compte comme la largeur des
    # bandes : sur une carte à gros pixels d'origine (environ 43 x 62 m en
    # métropole), le bord plat d'une forme naturelle est fait de gros pixels
    # et peut aligner 800 m ; le seuil est donc multiplié par la taille du
    # pixel d'origine (500 m à La Réunion, environ 2 km en métropole).
    seuil_run = max(4, math.ceil(S["rect_longueur_m"] * fp / res))
    hist_runs = np.zeros(1, dtype=np.int64)
    runs = {k: [] for k in ("sens", "r", "c", "lg", "niv_a", "niv_b", "r2", "c2", "long_m")}
    niveaux_presents = (0, 3) if binaire else (0, 1, 2, 3)

    def histogramme_runs(longueurs):
        """Histogramme de toutes les frontières droites (rareté, expérience E1)."""
        nonlocal hist_runs
        if not len(longueurs):
            return
        h = np.bincount(longueurs)
        if len(h) > len(hist_runs):
            h[: len(hist_runs)] += hist_runs
            hist_runs = h
        else:
            hist_runs[: len(h)] += h

    def ajouter_runs(rows, cols, longueurs, sens):
        """Accumule les longues frontières droites dans les mailles."""
        garder = longueurs >= seuil_run
        rows, cols, longueurs = rows[garder], cols[garder], longueurs[garder]
        if not len(longueurs):
            return
        if sens == "h":  # frontière horizontale : la suite avance en colonnes
            x = grille.x0 + (cols + longueurs / 2) * res
            y = grille.y1 - (rows + 1) * res
            pr = np.repeat(rows, longueurs)
            pc = np.repeat(cols, longueurs) + np.arange(longueurs.sum()) - np.repeat(np.cumsum(longueurs) - longueurs, longueurs)
        else:  # frontière verticale : la suite avance en lignes
            x = grille.x0 + (cols + 1) * res
            y = grille.y1 - (rows + longueurs / 2) * res
            pc = np.repeat(cols, longueurs)
            pr = np.repeat(rows, longueurs) + np.arange(longueurs.sum()) - np.repeat(np.cumsum(longueurs) - longueurs, longueurs)
        # Une frontière droite qui longe une bande fine est le bord de cette
        # bande : on l'attribue à la bande, pas aux bords rectilignes, sinon
        # le même défaut serait compté deux fois.
        cote_b = (drapeaux[np.minimum(pr + 1, H - 1), pc] if sens == "h" else drapeaux[pr, np.minimum(pc + 1, W - 1)]) & BIT_BANDE
        fin = ((drapeaux[pr, pc] & BIT_BANDE) | cote_b) > 0
        debut = np.concatenate([[0], np.cumsum(longueurs)[:-1]])
        part_fine = np.add.reduceat(fin.astype(np.int64), debut) / longueurs
        garder = part_fine <= 0.5
        if not garder.all():
            garde_px = np.repeat(garder, longueurs)
            rows, cols, longueurs, x, y = rows[garder], cols[garder], longueurs[garder], x[garder], y[garder]
            pr, pc = pr[garde_px], pc[garde_px]
            if not len(longueurs):
                return
        ids = maillage.indice(x, y)
        # Niveaux de part et d'autre, lus au milieu de la frontière :
        # nord / sud pour une frontière horizontale, ouest / est sinon.
        if sens == "h":
            mr, mc = rows, cols + longueurs // 2
            na, nb = L[mr, mc], L[np.minimum(mr + 1, H - 1), mc]
        else:
            mr, mc = rows + longueurs // 2, cols
            na, nb = L[mr, mc], L[mr, np.minimum(mc + 1, W - 1)]
        r2, c2 = (rows, cols + longueurs) if sens == "h" else (rows + longueurs, cols)
        for k, v in zip(("sens", "r", "c", "lg", "niv_a", "niv_b", "r2", "c2", "long_m"),
                        (np.full(len(rows), sens), rows, cols, longueurs, na, nb, r2, c2, longueurs * float(res)), strict=True):
            runs[k].append(np.asarray(v))
        np.add.at(rect_long, ids, longueurs * res)
        np.maximum.at(rect_max, ids, longueurs * res)
        drapeaux[pr, pc] |= BIT_RECTILIGNE

    def ajouter_chaine(rows, cols, longueurs, sens):
        """Une frontière droite inclinée, faite de plusieurs morceaux."""
        if sens == "h":
            pr = np.repeat(rows, longueurs)
            pc = np.concatenate([np.arange(c, c + l) for c, l in zip(cols, longueurs, strict=True)])
            cote_b = drapeaux[np.minimum(pr + 1, H - 1), pc] & BIT_BANDE
            # Extrémités de la frontière : début du premier morceau, fin du dernier.
            r_a, c_a, r_b, c_b = rows[0], cols[0], rows[-1], cols[-1] + longueurs[-1]
            dx, dy = (c_b - c_a), (r_b - r_a)
        else:
            pc = np.repeat(cols, longueurs)
            pr = np.concatenate([np.arange(r, r + l) for r, l in zip(rows, longueurs, strict=True)])
            cote_b = drapeaux[pr, np.minimum(pc + 1, W - 1)] & BIT_BANDE
            r_a, c_a, r_b, c_b = rows[0], cols[0], rows[-1] + longueurs[-1], cols[-1]
            dx, dy = (c_b - c_a), (r_b - r_a)
        fin = ((drapeaux[pr, pc] & BIT_BANDE) | cote_b) > 0
        if fin.mean() > 0.5:
            return  # bord d'une bande fine : déjà compté comme bande
        long_m = float(math.hypot(dx, dy) * res)
        m = len(rows) // 2
        if sens == "h":
            x = grille.x0 + (c_a + c_b) / 2 * res
            y = grille.y1 - ((r_a + r_b) / 2 + 1) * res
            na, nb = L[rows[m], cols[m] + longueurs[m] // 2], L[min(rows[m] + 1, H - 1), cols[m] + longueurs[m] // 2]
        else:
            x = grille.x0 + ((c_a + c_b) / 2 + 1) * res
            y = grille.y1 - (r_a + r_b) / 2 * res
            na, nb = L[rows[m] + longueurs[m] // 2, cols[m]], L[rows[m] + longueurs[m] // 2, min(cols[m] + 1, W - 1)]
        i = int(maillage.indice(np.array([x]), np.array([y]))[0])
        if not 0 <= i < n:
            return
        for k, v in zip(("sens", "r", "c", "lg", "niv_a", "niv_b", "r2", "c2", "long_m"),
                        (sens, r_a, c_a, int(longueurs.sum()), na, nb, r_b, c_b, long_m), strict=True):
            runs[k].append(np.asarray([v]))
        rect_long[i] += long_m
        rect_max[i] = max(rect_max[i], long_m)
        drapeaux[pr, pc] |= BIT_RECTILIGNE

    def cellule_centroide(sr, sc, t):
        return maillage.indice(grille.x0 + (sc / t + 0.5) * res, grille.y1 - (sr / t + 0.5) * res)

    # Passe 1 : composantes connexes ----------------------------------------
    # Faite en premier parce que les passes suivantes ont besoin de savoir
    # quels pixels appartiennent à des confettis ou à de petites zones : le
    # bord d'un petit carré isolé n'est pas une « transition brutale », c'est
    # le carré lui-même qui est anormal. Chaque défaut n'est compté qu'une
    # fois, sous un seul nom.
    micro_px = max(1, round(S["isole_surface_min_m2"] / res**2))
    enclave_px = max(micro_px + 1, round(SURFACE_ENCLAVE_MAX_M2 / res**2))
    ecart_min = int(S["isole_ecart"])
    n_micro = np.zeros(n, dtype=np.float64)
    isolees = np.zeros(n, dtype=np.float64)
    n_trous = np.zeros(n, dtype=np.int64)
    n_ilots = np.zeros(n, dtype=np.int64)
    enclaves = {k: [] for k in ("niveau", "entoure", "taille", "graine", "r0", "r1", "c0", "c1", "part", "mixte")}
    n_zones = 0
    micro_tout = np.zeros((H, W), dtype=bool)  # tous les confettis, même faibles
    aretes = _aretes(L)
    for i, k in enumerate(niveaux_presents):
        if progression:
            progression(f"Zones isolées (niveau {k})", 0.3 * i / len(niveaux_presents))
        lab, nlab = ndimage.label(L == k)
        if nlab == 0:
            continue
        n_zones += nlab
        taille = np.bincount(lab.ravel(), minlength=nlab + 1)
        petit = taille <= enclave_px
        petit[0] = False
        micro = petit & (taille <= micro_px)

        # Ce qui borde chaque petite zone. Une zone isolée est bordée sur au
        # moins 80 % de son contour par un même niveau, éloigné du sien d'au
        # moins deux niveaux (réglable). On n'exige pas 100 % : un carré de
        # très bonne couverture posé au milieu de rien, qui touche sur un
        # coin une poche de couverture limitée, reste une zone isolée.
        cv = _classes_voisines(lab, nlab, L, k, petit, aretes)
        total = cv.sum(axis=1)
        dom = cv[:, :4].argmax(axis=1)
        part = np.where(total > 0, cv[np.arange(nlab + 1), dom] / np.maximum(total, 1), 0.0)
        entoure = np.where(part >= S["isole_part"], dom, -1)
        contraste = np.where(entoure >= 0, entoure - k, 0)
        enclave = petit & ~micro & (entoure >= 0) & (np.abs(contraste) >= ecart_min)
        # Les confettis aussi ne comptent que s'ils tranchent : un pixel de
        # couverture limitée au milieu de bonne couverture, c'est la
        # fluctuation normale d'un signal en bord de zone. Un pixel de très
        # bonne couverture au milieu de rien n'a pas d'explication physique.
        contraste_micro = np.where(total > 0, dom - k, 0)
        micro_fort = micro & (part >= 0.5) & (np.abs(contraste_micro) >= ecart_min)

        # Une zone plus étroite que deux pixels en moyenne est une bande, pas
        # une zone isolée : largeur moyenne = surface / plus grande dimension.
        cand = np.flatnonzero(enclave)
        if len(cand):
            pix = np.flatnonzero(enclave[lab.ravel()])
            lb = lab.ravel()[pix]
            pr_, pc_ = pix // W, pix % W
            h0 = np.full(nlab + 1, H)
            h1 = np.zeros(nlab + 1, dtype=np.int64)
            w0 = np.full(nlab + 1, W)
            w1 = np.zeros(nlab + 1, dtype=np.int64)
            np.minimum.at(h0, lb, pr_)
            np.maximum.at(h1, lb, pr_)
            np.minimum.at(w0, lb, pc_)
            np.maximum.at(w1, lb, pc_)
            etendue = np.maximum(h1[cand] - h0[cand], w1[cand] - w0[cand]) + 1
            # Une zone plus courte qu'une bande fine (150 m par défaut) ne peut
            # pas en être une : un petit amas en L de cinq pixels reste une
            # zone isolée, même si sa largeur moyenne est sous deux pixels.
            longue = etendue * res >= S["bande_longueur_m"]
            enclave[cand[(taille[cand] / etendue < 2 * fp) & longue]] = False

        flat = drapeaux.ravel()
        flat[petit[lab.ravel()]] |= BIT_PETIT
        micro_tout.ravel()[micro[lab.ravel()]] = True
        interet = enclave | micro_fort
        idx = np.flatnonzero(interet[lab.ravel()])
        if len(idx) == 0:
            del lab
            continue
        labs = lab.ravel()[idx]
        r, c = idx // W, idx % W
        cr = np.bincount(labs, weights=r, minlength=nlab + 1)
        cc = np.bincount(labs, weights=c, minlength=nlab + 1)
        comp = np.flatnonzero(interet)
        cell = cellule_centroide(cr[comp], cc[comp], taille[comp])
        np.add.at(n_micro, cell[micro_fort[comp]], 1)
        e = enclave[comp]
        np.add.at(isolees, cell[e], np.abs(contraste[comp][e]) * taille[comp][e])
        np.add.at(n_trous, cell[e & (contraste[comp] > 0)], 1)
        np.add.at(n_ilots, cell[e & (contraste[comp] < 0)], 1)

        # On garde chaque zone isolée comme un objet : un pixel graine (pour
        # la retrouver plus tard) et sa boîte englobante.
        graine = np.full(nlab + 1, np.iinfo(np.int64).max)
        np.minimum.at(graine, labs, idx)
        r0 = np.full(nlab + 1, H)
        r1 = np.zeros(nlab + 1, dtype=np.int64)
        c0 = np.full(nlab + 1, W)
        c1 = np.zeros(nlab + 1, dtype=np.int64)
        np.minimum.at(r0, labs, r)
        np.maximum.at(r1, labs, r)
        np.minimum.at(c0, labs, c)
        np.maximum.at(c1, labs, c)
        ce = np.flatnonzero(enclave)
        for k_, v in zip(("niveau", "entoure", "taille", "graine", "r0", "r1", "c0", "c1", "part", "mixte"), (np.full(len(ce), k), entoure[ce], taille[ce], graine[ce], r0[ce], r1[ce], c0[ce], c1[ce], part[ce], np.full(len(ce), -1)), strict=True):
            enclaves[k_].append(np.asarray(v))
        flat[idx[enclave[labs]]] |= BIT_ENCLAVE
        flat[idx[micro_fort[labs]]] |= BIT_MICRO
        del lab

    # Passe 1b : zones isolées composites ----------------------------------
    # Une petite zone peut mêler deux niveaux : un carré de 90 m de couverture
    # limitée, avec quelques pixels sans couverture, posé au milieu de très
    # bonne couverture. Composante par composante, aucun des deux morceaux
    # n'est « entouré » (chacun touche l'autre), et la passe précédente les
    # manque. On cherche donc aussi, pour chaque niveau A, les petites zones
    # d'un seul tenant faites d'autres niveaux que A et entourées par A ; on
    # garde celles dont au moins la moitié des pixels sont à deux niveaux ou
    # plus de A, qui mêlent bien plusieurs niveaux (les autres ont déjà été
    # traitées) et qui font au moins 2 000 m². Ce cas a été trouvé par une
    # seconde vérification, faite directement sur les polygones publiés (voir
    # la page Validation).
    ecart_px = S["isole_ecart"]
    for A in niveaux_presents:
        autre = (L != A) & (L <= 3)
        lab, nlab = ndimage.label(autre)
        if nlab == 0:
            continue
        lf = lab.ravel()
        taille = np.bincount(lf, minlength=nlab + 1)
        loin = np.bincount(lf, weights=(np.abs(L.astype(np.int16) - A) >= ecart_px).ravel(), minlength=nlab + 1)
        # Au moins 20 pixels (2 000 m² à 10 m) : en dessous, un petit amas
        # de pixels mêlés contre le niveau voisin relève du morcellement.
        # Un rectangle parfait (la zone remplit exactement sa boîte) est la
        # signature d'un défaut de calcul : on le garde dès que 30 % de ses
        # pixels sont éloignés de deux niveaux.
        cand = (taille >= max(micro_px + 1, round(2000.0 / res**2))) & (taille <= enclave_px) & (loin >= 0.3 * taille)
        cand[0] = False
        idx = np.flatnonzero(cand)
        if len(idx) == 0:
            del lab
            continue
        lmin = ndimage.minimum(L, lab, idx)
        lmax = ndimage.maximum(L, lab, idx)
        idx = idx[np.asarray(lmin) != np.asarray(lmax)]
        boites = ndimage.find_objects(lab)
        for c_ in idx:
            sl = boites[c_ - 1]
            r0_, r1_ = max(sl[0].start - 1, 0), min(sl[0].stop + 1, H)
            c0_, c1_ = max(sl[1].start - 1, 0), min(sl[1].stop + 1, W)
            sous = lab[r0_:r1_, c0_:c1_] == c_
            if sl[0].start == 0 or sl[1].start == 0 or sl[0].stop == H or sl[1].stop == W:
                continue  # touche le bord de la sélection
            anneau = ndimage.binary_dilation(sous) & ~sous
            if not (L[r0_:r1_, c0_:c1_][anneau] == A).all():
                continue  # touche l'extérieur
            # Le bord de la zone doit être brutal : un creux naturel passe par
            # le niveau intermédiaire (un anneau de bonne couverture autour d'un
            # cœur de couverture limitée, au milieu de très bonne couverture).
            # Un défaut de calcul, lui, pose directement le niveau éloigné
            # contre le niveau qui l'entoure. On exige donc qu'au moins la
            # moitié des pixels du bord de la zone soient à deux niveaux ou plus.
            h_, w_ = sl[0].stop - sl[0].start, sl[1].stop - sl[1].start
            rectangle = int(taille[c_]) == h_ * w_ and min(h_, w_) >= 3
            bord_ = sous & ndimage.binary_dilation(~sous)
            brutal = (np.abs(L[r0_:r1_, c0_:c1_][bord_].astype(np.int16) - A) >= ecart_px).mean() >= 0.5
            if not rectangle and (loin[c_] < 0.5 * taille[c_] or not brutal):
                continue
            d_ = drapeaux[r0_:r1_, c0_:c1_]
            if ((d_[sous] & BIT_ENCLAVE) > 0).any():
                continue  # déjà une zone isolée
            t_ = int(taille[c_])
            if t_ / max(h_, w_) < 2 and max(h_, w_) * res >= S["bande_longueur_m"]:
                continue  # trop étroite et assez longue : c'est une bande
            vals = L[r0_:r1_, c0_:c1_][sous]
            comptes_ = np.bincount(vals, minlength=4)
            dom_, sec_ = np.argsort(comptes_)[::-1][:2]
            # Les confettis compris dans la zone font partie de la zone : on
            # les retire du morcellement, pour ne compter le défaut qu'une fois.
            micro_ici = (d_ & BIT_MICRO) > 0
            if (micro_ici & sous).any():
                n_m = ndimage.label(micro_ici & sous)[1]
                rr_, cc_ = np.nonzero(sous)
                cel = cellule_centroide(np.array([rr_.mean() + r0_]), np.array([cc_.mean() + c0_]), 1)
                n_micro[cel] = np.maximum(n_micro[cel] - n_m, 0)
                d_[micro_ici & sous] &= ~np.uint8(BIT_MICRO)
            d_[sous] |= BIT_ENCLAVE
            rr_, cc_ = np.nonzero(sous)
            cel = cellule_centroide(np.array([rr_.mean() + r0_]), np.array([cc_.mean() + c0_]), 1)
            contraste_ = float(np.abs(vals.astype(int) - A).mean())
            np.add.at(isolees, cel, contraste_ * t_)
            np.add.at(n_trous if dom_ < A else n_ilots, cel, 1)
            g_ = (rr_[0] + r0_) * W + (cc_[0] + c0_)
            for k_, v in zip(("niveau", "entoure", "taille", "graine", "r0", "r1", "c0", "c1", "part", "mixte"),
                             (dom_, A, t_, g_, sl[0].start, sl[0].stop - 1, sl[1].start, sl[1].stop - 1, 1.0, sec_ if comptes_[sec_] > 0 else -1), strict=True):
                enclaves[k_].append(np.asarray([v]))
        del lab

    # Passe 2a : bandes fines ----------------------------------------------
    # Une bande fine est une partie d'une zone qui fait au plus deux pixels
    # de large sur une grande longueur. On la trouve par ouverture
    # morphologique (Serra, 1982) : ce qui disparaît quand on « ouvre » la
    # zone avec un carré de 3 pixels est plus étroit que ce carré. On ne
    # garde ensuite que les parties assez longues et bordées de part et
    # d'autre par un même niveau : un liseré de couverture limitée entre de
    # la bonne couverture et rien du tout, c'est le dégradé normal du signal,
    # pas un défaut. Ce qu'on cherche, c'est l'équivalent raster des
    # « sliver polygons », une lanière coincée au milieu d'une autre zone.
    if progression:
        progression("Bandes fines", 0.32)
    larg = max(1, int(round(S["bande_largeur_px"]))) * fp  # en pixels de calcul
    struct = np.ones((larg + 1, larg + 1), dtype=bool)
    cote_ouv = larg + 1 if (larg + 1) % 2 else larg + 2  # fenêtre impaire, centrée
    bande_min_px = S["bande_longueur_m"] / res
    bandes = {k: [] for k in ("niveau", "autour", "longueur_m", "largeur_m", "pixels", "graine", "r0", "r1", "c0", "c1")}
    longueurs_bandes = []
    long_bandes = np.zeros(n, dtype=np.float64)
    px_bandes = np.zeros(n, dtype=np.int64)
    exclu_bande = micro_tout | ((drapeaux & BIT_ENCLAVE) > 0)
    del micro_tout
    for i, k in enumerate(niveaux_presents):
        M = L == k
        if fp == 1:
            ouvert = ndimage.binary_opening(M, structure=struct)
        else:
            # Grand carré : deux filtres séparables, bien plus rapides qu'une
            # ouverture binaire avec un élément de 9 x 9 pixels.
            ouvert = ndimage.maximum_filter(ndimage.minimum_filter(M, size=cote_ouv), size=cote_ouv)
        fin = M & ~ouvert & ~exclu_bande
        del ouvert
        del M
        lab, nlab = ndimage.label(fin, structure=np.ones((3, 3), dtype=bool))
        del fin
        if nlab == 0:
            continue
        pix = np.flatnonzero(lab.ravel())
        lb = lab.ravel()[pix]
        r = (pix // W).astype(np.float64)
        c = (pix % W).astype(np.float64)
        t = np.bincount(lb, minlength=nlab + 1).astype(np.float64)
        t1 = np.maximum(t, 1)
        sr, sc = np.bincount(lb, r, nlab + 1), np.bincount(lb, c, nlab + 1)
        vr = np.bincount(lb, r * r, nlab + 1) / t1 - (sr / t1) ** 2
        vc = np.bincount(lb, c * c, nlab + 1) / t1 - (sc / t1) ** 2
        cv_ = np.bincount(lb, r * c, nlab + 1) / t1 - (sr / t1) * (sc / t1)
        # Longueur le long de l'axe principal : pour un segment de N pixels,
        # la variance vaut (N^2 - 1) / 12, d'où N = racine(12 x variance).
        rac = np.sqrt(((vr - vc) / 2) ** 2 + cv_**2)
        lam = (vr + vc) / 2 + rac
        lam2 = np.maximum((vr + vc) / 2 - rac, 0)
        longueur = np.sqrt(12 * np.maximum(lam, 0) + 1)
        largeur = t / np.maximum(longueur, 1)
        # Étalement perpendiculaire à l'axe : une lanière reste dans un
        # couloir étroit, alors qu'un amas de pixels fins dans une zone
        # bruitée part dans tous les sens. On demande que le couloir fasse
        # moins de 15 % de la longueur (et au moins 4 pixels de tolérance).
        couloir = np.sqrt(12 * lam2 + 1)
        longueurs_bandes.append(longueur[1:] * res)
        cand = (longueur >= bande_min_px) & (largeur <= larg + 0.5) & (couloir <= np.maximum(2 * larg, 0.15 * longueur))
        cand[0] = False
        if not cand.any():
            del lab
            continue
        cvb = _classes_voisines(lab, nlab, L, k, cand, aretes)
        tot = cvb.sum(axis=1)
        dom = cvb[:, :4].argmax(axis=1)
        part = np.where(tot > 0, cvb[np.arange(nlab + 1), dom] / np.maximum(tot, 1), 0)
        # Le bord de la sélection compte comme « autre chose » ; on le retire
        # avant de calculer la part pour qu'une bande qui touche le bord ne
        # soit pas écartée pour ça seulement.
        bord = cvb[:, 4] >= 10**6
        tot_sans_bord = tot - np.where(bord, 10**6, 0)
        part = np.where(bord, cvb[np.arange(nlab + 1), dom] / np.maximum(tot_sans_bord, 1), part)
        ext = (cvb[:, 4] - np.where(bord, 10**6, 0)) / np.maximum(tot_sans_bord, 1)
        garder = cand & (part >= S["bande_part"]) & (ext < 0.3)
        g = np.flatnonzero(garder)
        if len(g):
            sel = garder[lb]
            drapeaux.ravel()[pix[sel]] |= BIT_BANDE
            graine = np.full(nlab + 1, np.iinfo(np.int64).max)
            np.minimum.at(graine, lb[sel], pix[sel])
            boite = [np.full(nlab + 1, v, dtype=np.int64) for v in (H, 0, W, 0)]
            np.minimum.at(boite[0], lb[sel], (pix[sel] // W))
            np.maximum.at(boite[1], lb[sel], (pix[sel] // W))
            np.minimum.at(boite[2], lb[sel], (pix[sel] % W))
            np.maximum.at(boite[3], lb[sel], (pix[sel] % W))
            for k_, v in zip(
                ("niveau", "autour", "longueur_m", "largeur_m", "pixels", "graine", "r0", "r1", "c0", "c1"),
                (np.full(len(g), k), dom[g], longueur[g] * res, largeur[g] * res, t[g].astype(np.int64), graine[g], boite[0][g], boite[1][g], boite[2][g], boite[3][g]),
                strict=True,
            ):
                bandes[k_].append(np.asarray(v))
            cell = cellule_centroide(sr[g], sc[g], t[g])
            np.add.at(long_bandes, cell, longueur[g] * res)
            np.add.at(px_bandes, cell, t[g].astype(np.int64))
        del lab

    del aretes
    # Pixels exclus des transitions : confettis, bandes et petites zones.
    exclu_p = np.pad((drapeaux & (BIT_MICRO | BIT_BANDE | BIT_ENCLAVE | BIT_PETIT)) > 0, 1)

    # Passe 2b : par blocs de lignes ---------------------------------------
    for b0 in range(0, H, bloc):
        b1 = min(b0 + bloc, H)
        if progression:
            progression("Transitions", 0.45 + 0.35 * b0 / H)
        X, Y = _coord_pixels(grille, b0, b1)
        ids = maillage.indice(X, Y)
        C = Lp[b0 + 1 : b1 + 1, 1:-1]
        haut = Lp[b0:b1, 1:-1]
        bas = Lp[b0 + 2 : b1 + 2, 1:-1]
        gauche = Lp[b0 + 1 : b1 + 1, :-2]
        droite = Lp[b0 + 1 : b1 + 1, 2:]
        ok = C <= 3
        Mp = exclu_p[b0 : b1 + 2]
        net = ok & ~Mp[1:-1, 1:-1]
        nets = (Mp[1:-1, 2:], Mp[2:, 1:-1], Mp[1:-1, :-2], Mp[:-2, 1:-1])

        comptes += np.bincount((ids[ok] * 4 + C[ok]).ravel(), minlength=n * 4)

        Ci = C.astype(np.int16)
        brut_px = np.zeros(C.shape, dtype=bool)
        for voisin, mv in ((droite, nets[0]), (bas, nets[1])):  # une fois par paire
            v = ok & (voisin <= 3)
            d = np.abs(Ci - voisin.astype(np.int16))
            paires += np.bincount(ids[v], minlength=n)
            diff += np.bincount(ids[v & (d > 0)], minlength=n)
            brut_px |= v & (d >= 2) & net & ~mv
        for voisin, mv in ((gauche, nets[2]), (haut, nets[3])):
            v = ok & (voisin <= 3)
            brut_px |= v & (np.abs(Ci - voisin.astype(np.int16)) >= 2) & net & ~mv
        if not binaire:
            drapeaux[b0:b1][brut_px] |= BIT_BRUTAL
    del exclu_p

    # Une rupture n'est retenue que si elle court sur une longueur minimale
    # (100 m par défaut). Une paire de pixels isolés qui se touchent avec deux
    # niveaux d'écart, c'est du bruit de découpage, pas une frontière. Les
    # pixels en rupture sont des deux côtés de la frontière, d'où la
    # longueur approchée par (nombre de pixels / 2) x résolution.
    brut = np.zeros(n, dtype=np.float64)
    tailles_ruptures = np.array([], dtype=np.int64)
    if not binaire:
        if progression:
            progression("Ruptures de niveau", 0.82)
        lab, nlab = ndimage.label((drapeaux & BIT_BRUTAL) > 0, structure=np.ones((3, 3), dtype=bool))
        if nlab:
            t = np.bincount(lab.ravel(), minlength=nlab + 1)
            tailles_ruptures = t[1:]
            petit = t * res / 2 < S["rupture_longueur_m"]
            petit[0] = True
            pix = np.flatnonzero(lab.ravel())
            lb = lab.ravel()[pix]
            enlever = petit[lb]
            drapeaux.ravel()[pix[enlever]] &= np.uint8(0xFF ^ BIT_BRUTAL)
            reste = pix[~enlever]
            if len(reste):
                X = grille.x0 + (reste % W + 0.5) * res
                Y = grille.y1 - (reste // W + 0.5) * res
                brut = np.bincount(maillage.indice(X, Y), minlength=n) / 2.0
        del lab

    # Passe 3 : frontières droites. Faite après les bandes pour que leurs
    # bords ne soient pas comptés deux fois. On relève d'abord toutes les
    # suites droites, horizontales par blocs de lignes et verticales par
    # blocs de colonnes, puis on garde les longues et on recolle les
    # escaliers réguliers (frontières droites inclinées, voir _chainer).
    suites = {"h": [], "v": []}
    for b0 in range(0, H, bloc):
        b1 = min(b0 + bloc, H)
        if progression:
            progression("Frontières rectilignes", 0.84 + 0.03 * b0 / H)
        C = L[b0:b1]
        bas = Lp[b0 + 2 : b1 + 2, 1:-1]
        E = (C <= 3) & (bas <= 3) & (bas != C)
        rs, cs, lg = _runs(E)
        suites["h"].append((rs + b0, cs, lg))

    for c0 in range(0, W - 1, bloc):
        c1 = min(c0 + bloc, W - 1)
        if progression:
            progression("Frontières rectilignes", 0.87 + 0.03 * c0 / W)
        A = L[:, c0:c1]
        B = L[:, c0 + 1 : c1 + 1]
        E = (A <= 3) & (B <= 3) & (A != B)
        rs, cs, lg = _runs(np.ascontiguousarray(E.T))  # lignes de E.T = colonnes
        suites["v"].append((cs, rs + c0, lg))

    for sens in ("h", "v"):
        if progression:
            progression("Frontières droites inclinées", 0.90 + (0.02 if sens == "v" else 0))
        if not suites[sens]:
            continue
        rows = np.concatenate([t[0] for t in suites[sens]]).astype(np.int64)
        cols = np.concatenate([t[1] for t in suites[sens]]).astype(np.int64)
        lgs = np.concatenate([t[2] for t in suites[sens]]).astype(np.int64)
        suites[sens] = None
        histogramme_runs(lgs)
        # Niveaux de part et d'autre, au milieu de chaque suite.
        if sens == "h":
            mr, mc = rows, cols + lgs // 2
            na, nb = L[mr, mc], L[np.minimum(mr + 1, H - 1), mc]
            ligne, debut = rows, cols
        else:
            mr, mc = rows + lgs // 2, cols
            na, nb = L[mr, mc], L[mr, np.minimum(mc + 1, W - 1)]
            ligne, debut = cols, rows
        chaines = _chainer(ligne, debut, lgs, na, nb, seuil_run)
        dans_chaine = np.zeros(len(lgs), dtype=bool)
        for c in chaines:
            dans_chaine[c] = True
        seules = ~dans_chaine
        ajouter_runs(rows[seules], cols[seules], lgs[seules], sens)
        for c in chaines:
            ajouter_chaine(rows[c], cols[c], lgs[c], sens)

    # Assemblage par maille -------------------------------------------------
    if progression:
        progression("Assemblage par maille", 0.94)
    comptes = comptes.reshape(n, 4)
    n_px = comptes.sum(axis=1)
    attendu = maillage.aire / res**2
    actives = np.flatnonzero(n_px >= 0.3 * attendu)

    npx = n_px[actives].astype(np.float64)
    fr = comptes[actives] / npx[:, None]
    qualite = (fr * np.arange(4)).sum(axis=1) / 3.0
    couverte = fr[:, 0] < 1.0

    # Écart au voisinage, version robuste. On compare la qualité de la maille
    # à la médiane de ses deux couronnes de voisines, et on divise par la
    # dispersion de ces voisines (écart absolu médian, Rousseeuw et Croux,
    # 1993). C'est le principe des statistiques de valeurs aberrantes
    # spatiales de Shekhar et al. (2003) : une maille sur une pente régulière
    # (côte, flanc de montagne) a des voisines dispersées, son écart est donc
    # relativisé ; une maille qui tranche sur un voisinage homogène ressort.
    pos = np.full(n, -1)
    pos[actives] = np.arange(len(actives))
    vois = maillage.anneau(actives, 2)
    vpos = np.where(vois >= 0, pos[np.maximum(vois, 0)], -1)
    valide = vpos >= 0
    qv = np.where(valide, qualite[np.maximum(vpos, 0)], np.nan)
    nb = valide.sum(axis=1)
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # mailles sans voisine : NaN attendu
        med = np.nanmedian(qv, axis=1)
        mad = 1.4826 * np.nanmedian(np.abs(qv - med[:, None]), axis=1)
    med = np.where(nb > 0, med, qualite)
    mad = np.where(nb > 0, mad, 0.0)
    z = np.abs(qualite - med) / (mad + 0.05)
    z = np.where(nb >= 4, z, 0.0)
    # Une maille qui tranche mais dont une voisine directe lui ressemble
    # n'est pas isolée : c'est le bout d'une vallée à l'ombre d'une crête,
    # ou le bord d'une zone qui continue à côté. On ne garde l'écart que si
    # aucune voisine directe n'est plus proche de la maille que de la
    # médiane du voisinage (la maille est seule à trancher).
    v1 = maillage.voisins(actives)
    v1pos = np.where(v1 >= 0, pos[np.maximum(v1, 0)], -1)
    q1 = np.where(v1pos >= 0, qualite[np.maximum(v1pos, 0)], np.nan)
    with np.errstate(invalid="ignore"):
        semblables = (np.abs(q1 - qualite[:, None]) < 0.5 * np.abs(qualite - med)[:, None]).sum(axis=1)
    z = np.where(semblables == 0, z, 0.0)
    ecart = np.where(z >= S["voisinage_z"], z, 0.0)
    couverte_vois = (np.where(v1pos >= 0, couverte[np.maximum(v1pos, 0)], False)).any(axis=1)

    # Morcellement : confettis rapportés à la longueur de frontière (en km).
    # En dessous d'un nombre minimal de confettis par maille, on considère
    # que c'est le grain normal d'une frontière vectorisée.
    d_ = diff[actives].astype(np.float64)
    nm = n_micro[actives]
    morcel = np.where(nm >= S["morcel_min"], nm / (d_ * res / 1000.0 + 0.5), 0.0)

    X = {
        "transitions_brutales": np.zeros(len(actives)) if binaire else brut[actives] / (d_ + LISSAGE_TRANSITIONS),
        "densite_frontieres": d_ / np.maximum(paires[actives], 1),
        "micro_zones": morcel,
        "zones_isolees": isolees[actives] / npx,
        "bandes_fines": long_bandes[actives] / maillage.pas,
        "bords_rectilignes": rect_long[actives] / maillage.pas,
        "ecart_voisinage": ecart,
    }
    detail = {
        "paires": paires[actives],
        "frontieres": diff[actives],
        "brutales": brut[actives].astype(np.int64),
        "n_micro": nm.astype(np.int64),
        "n_trous": n_trous[actives],
        "n_ilots": n_ilots[actives],
        "px_fins": px_bandes[actives],
        "long_bandes_m": long_bandes[actives],
        "rect_long_m": rect_long[actives],
        "rect_max_m": rect_max[actives],
        "qualite_voisins": med,
        "dispersion_voisins": mad,
        "z_voisinage": z,
        "n_voisins": nb,
    }
    # On ne compare au modèle que les mailles où il se passe quelque chose :
    # couvertes, ou voisines d'une maille couverte (un trou franc en plein
    # milieu d'une zone couverte doit pouvoir remonter). La mer et les zones
    # vides loin de tout restent hors du calcul, sinon elles écraseraient la
    # distribution "normale".
    a_scorer = couverte | couverte_vois

    if progression:
        progression("Descripteurs terminés", 1.0)
    cat = lambda d: {k: (np.concatenate(v) if v else np.array([], dtype=np.int64)) for k, v in d.items()}  # noqa: E731
    return ResultatDescripteurs(
        actives,
        n_px[actives],
        fr,
        qualite,
        X,
        detail,
        a_scorer,
        drapeaux,
        cat(runs),
        hist_runs,
        cat(enclaves),
        n_zones,
        cat(bandes),
        np.concatenate(longueurs_bandes) if longueurs_bandes else np.array([]),
        tailles_ruptures,
        S,
    )
