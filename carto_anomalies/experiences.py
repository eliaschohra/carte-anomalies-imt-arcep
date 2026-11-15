"""Expériences de validation, rejouables.

    python -m carto_anomalies.experiences donnees/2026_T2_couv_974_ZEOP_4G_data.gpkg --sortie resultats/

Chaque expérience répond à une question qu'on s'est posée en construisant
la méthode :

E1  Les longues frontières droites sont-elles vraiment anormales, ou juste
    la queue d'une distribution naturelle ?
E2  Les quatre types de défauts fabriqués sont-ils détectés et bien typés ?
E4  Quelle taille de maille capture le mieux les objets d'anomalie ?
E5  Les trois détecteurs disent-ils la même chose ?

Les résultats sont écrits dans un JSON et les figures en PDF (pour le
dossier LaTeX) et en PNG (pour le site).
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import shapely
from scipy.stats import spearmanr

from . import controle as ctrl
from .descripteurs import calculer_descripteurs
from .lecture import lire_couverture
from .maillage import Maillage
from .objets import Objets
from .rasterisation import Grille, marquer_exterieur, rasteriser_niveaux
from .scoring import CONTEXTE, scorer

# Palette catégorielle validée (contraste et daltonisme), dans un ordre fixe.
C = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100"]
ENCRE, GRIS, FOND = "#1f2a2c", "#7c8789", "#ffffff"


def _style():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": ["Latin Modern Roman", "DejaVu Serif"],
            "font.size": 9,
            "axes.edgecolor": GRIS,
            "axes.labelcolor": ENCRE,
            "xtick.color": GRIS,
            "ytick.color": GRIS,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.color": "#e6e8e6",
            "grid.linewidth": 0.6,
            "figure.dpi": 150,
            "savefig.bbox": "tight",
            "legend.frameon": False,
        }
    )
    return plt


def _sauver(fig, dossier: Path, nom: str):
    fig.savefig(dossier / f"{nom}.pdf")
    fig.savefig(dossier / f"{nom}.png", dpi=220)



def preparer(chemin, pas=500.0):
    jeu = lire_couverture(chemin)
    g = Grille.depuis_emprise(jeu.emprise, jeu.resolution_native)
    L = marquer_exterieur(rasteriser_niveaux(jeu.parts, jeu.niveau, g))
    m = Maillage.couvrant(g.emprise, pas)
    R = calculer_descripteurs(L, g, m, jeu.binaire)
    ign = ("transitions_brutales",) if jeu.binaire else ()
    S = scorer(R.X, R.a_scorer, ignorer=ign)
    O = Objets(L, R, g, m, jeu.binaire)
    return jeu, g, L, m, R, S, O, ign


def e0_donnees(jeu):
    """Faits sur la donnée brute : grille de 10 m, segments, monopixels."""
    c, idx = shapely.get_coordinates(shapely.get_rings(jeu.parts), return_index=True)
    sur_grille = np.mean((np.abs(c[:, 0] - np.round(c[:, 0] / 10) * 10) < 0.05) & (np.abs(c[:, 1] - np.round(c[:, 1] / 10) * 10) < 0.05))
    d = np.diff(c, axis=0)[idx[1:] == idx[:-1]]
    lg = np.hypot(d[:, 0], d[:, 1])
    axe = (np.abs(d[:, 0]) < 1e-6) | (np.abs(d[:, 1]) < 1e-6)
    aires = shapely.area(jeu.parts)
    return {
        "polygones": int(len(jeu.parts)),
        "sommets": int(len(c)),
        "part_sommets_grille_10m": float(sur_grille),
        "segments": int(len(lg)),
        "part_segments_axes": float(axe.mean()),
        "segments_axes_250m": int((axe & (lg >= 250)).sum()),
        "segments_diag_250m": int((~axe & (lg >= 250)).sum()),
        "monopixels_100m2": int((np.abs(aires - 100) < 1).sum()),
        "trous": int(shapely.get_num_interior_rings(jeu.parts).sum()),
        "par_niveau": {int(k): int((jeu.niveau == k).sum()) for k in np.unique(jeu.niveau)},
    }


def e1_queue(R, g, plt, dossier):
    """Ajustement d'une queue géométrique sur les longueurs de frontières droites.

    Si les frontières étaient « naturelles », la probabilité qu'une suite
    droite continue d'un pixel de plus serait à peu près constante : le nombre
    de suites de longueur l décroît alors géométriquement, c'est une droite en
    échelle log. On ajuste cette droite entre 50 et 200 m et on compare ce
    qu'elle prédit au-delà de 250 m avec ce qu'on observe.
    """
    h = R.hist_runs.astype(float)
    res = g.res
    l = np.arange(len(h))
    fen = (l * res >= 50) & (l * res <= 200) & (h > 0)
    pente, origine = np.polyfit(l[fen], np.log(h[fen]), 1)
    seuil = int(np.ceil(250 / res))
    attendu = float(np.exp(origine + pente * np.arange(seuil, 400)).sum())
    observe = int(h[seuil:].sum())
    fig, ax = plt.subplots(figsize=(5.2, 3.0))
    ok = h > 0
    ax.scatter(l[ok] * res, h[ok], s=7, color=C[0], label="frontières observées", zorder=3)
    xx = np.arange(1, max(l[ok].max(), seuil + 10) + 1)
    ax.plot(xx * res, np.exp(origine + pente * xx), color=ENCRE, lw=1.2, label="décroissance géométrique ajustée (50 à 200 m)")
    ax.axvline(250, color=C[1], lw=1, ls="--")
    ax.text(258, 0.12, "seuil 250 m", color=ENCRE, fontsize=8)
    ax.set_yscale("log")
    ax.set_ylim(0.05, h[ok].max() * 3)
    ax.set_xlabel("longueur de la frontière droite (m)")
    ax.set_ylabel("nombre de frontières")
    ax.legend(loc="upper right", fontsize=8)
    ax.text(0.98, 0.55, f"au-delà de 250 m : {int(h[seuil:].sum())} observées\npour {attendu:.1f} attendues".replace(".", ","), transform=ax.transAxes, ha="right", fontsize=8, color=ENCRE)
    _sauver(fig, dossier, "e1_queue_frontieres")
    plt.close(fig)
    return {"pente": float(pente), "raison": float(np.exp(pente)), "attendu_250m": attendu, "observe_250m": observe, "total": int(h.sum())}


def e2_injection(L, g, m, R, S, binaire, ign, graines=(7, 11, 23)):
    tous = []
    for gr in graines:
        L2, poses = ctrl.injecter(L, g, m, R, S, graine=gr)
        R2 = calculer_descripteurs(L2, g, m, binaire)
        S2 = scorer(R2.X, R2.a_scorer, ignorer=ign)
        O2 = Objets(L2, R2, g, m, binaire)
        tous.append(ctrl.evaluer(poses, R2, S2, O2, 0.9))
        if gr == graines[0]:
            garde = (L2, R2, poses)
    agr = {}
    for run in tous:
        for r in run:
            a = agr.setdefault(r["defaut"], {"type": r["type"], "n": 0, "detectes": 0, "bien_types": 0, "objet_trouve": 0, "rangs": []})
            for k in ("n", "detectes", "bien_types", "objet_trouve"):
                a[k] += r[k]
            a["rangs"].append(r["rang_median_pct"])
    for a in agr.values():
        a["rang_median_pct"] = float(np.median(a.pop("rangs")))
    return agr, garde


def e4_maillage(L, g, binaire, ign, O_ref, plt, dossier, pas=(250, 350, 500, 700, 1000, 1500)):
    """Taille de maille : combien des 50 objets les plus rares tombent dans
    une maille signalée (score >= 0,9), et quelle part de la zone est signalée.
    Les objets sont calculés sur le raster, donc indépendants du maillage :
    c'est ce qui permet de comparer les tailles entre elles (problème de
    l'unité spatiale modifiable)."""
    top = sorted(O_ref.table, key=lambda o: o["rarete"])[:50]
    xs = np.array([o["x"] for o in top])
    ys = np.array([o["y"] for o in top])
    lignes = []
    for p in pas:
        t = time.time()
        m = Maillage.couvrant(g.emprise, float(p))
        R = calculer_descripteurs(L, g, m, binaire)
        S = scorer(R.X, R.a_scorer, ignorer=ign)
        pos = np.full(m.n, -1)
        pos[R.ids] = np.arange(len(R.ids))
        cel = pos[m.indice(xs, ys)]
        capt = np.mean([(c >= 0) and S.proba[c] >= 0.9 for c in cel])
        signal = float((S.proba[R.a_scorer] >= 0.9).mean())
        surf = float((S.proba >= 0.9).sum() * m.aire / 1e6)
        lignes.append({"pas": p, "mailles": int(len(R.ids)), "px_par_maille": float(m.aire / g.res**2), "capture_top50": float(capt), "part_signalee": signal, "surface_signalee_km2": surf, "duree_s": round(time.time() - t, 1)})
    fig, ax = plt.subplots(figsize=(5.2, 3.0))
    P = [r["pas"] for r in lignes]
    ax.plot(P, [100 * r["capture_top50"] for r in lignes], color=C[0], lw=2, marker="o", ms=4)
    ax.plot(P, [100 * r["part_signalee"] for r in lignes], color=C[1], lw=2, marker="o", ms=4)
    ax.text(P[-1] + 30, 100 * lignes[-1]["capture_top50"], "objets rares captés", color=ENCRE, fontsize=8, va="center")
    ax.text(P[-1] + 30, 100 * lignes[-1]["part_signalee"], "mailles signalées", color=ENCRE, fontsize=8, va="center")
    ax.set_xlabel("pas du maillage (m)")
    ax.set_ylabel("%")
    ax.set_xlim(150, P[-1] + 420)
    ax.set_xticks(P)
    ax.set_ylim(0, 105)
    _sauver(fig, dossier, "e4_maillage")
    plt.close(fig)
    return lignes


def e5_accord(S, R, plt, dossier):
    sel = np.flatnonzero(R.a_scorer)
    pm = S.proba_modeles[sel]
    noms = ["ECOD", "Isolation Forest", "kNN"]
    rho = np.array([[spearmanr(pm[:, i], pm[:, j]).statistic for j in range(3)] for i in range(3)])
    k = int(0.05 * len(sel))
    tops = [set(np.argsort(-pm[:, i])[:k]) for i in range(3)]
    paires = {f"{noms[i]} / {noms[j]}": len(tops[i] & tops[j]) / k for i in range(3) for j in range(i + 1, 3)}
    cons = np.bincount(S.consensus[S.proba >= 0.9], minlength=4).tolist()
    fig, ax = plt.subplots(figsize=(3.4, 2.9))
    im = ax.imshow(rho, cmap="Blues", vmin=0, vmax=1)
    ax.set_xticks(range(3), noms, rotation=20)
    ax.set_yticks(range(3), noms)
    ax.grid(False)
    for i in range(3):
        for j in range(3):
            ax.text(j, i, f"{rho[i, j]:.2f}".replace(".", ","), ha="center", va="center", color="white" if rho[i, j] > 0.6 else ENCRE, fontsize=8)
    fig.colorbar(im, ax=ax, fraction=0.046, label="corrélation de Spearman")
    _sauver(fig, dossier, "e5_accord")
    plt.close(fig)
    return {"spearman": rho.tolist(), "recouvrement_top5": paires, "consensus_anomalies": cons}


def e7_figure_injection(agr, plt, dossier):
    fig, ax = plt.subplots(figsize=(6.2, 2.7))
    noms = list(agr)
    courts = {"Zone isolée": "zone isolée", "Bande fine": "bande fine", "Discontinuité rectiligne": "rectiligne", "Transition brutale": "transition brutale"}
    x = np.arange(len(noms))
    w = 0.26
    for j, (cle, lib) in enumerate((("detectes", "maille signalée"), ("bien_types", "type affiché correct"), ("objet_trouve", "objet du bon type trouvé"))):
        v = [100 * agr[n][cle] / agr[n]["n"] for n in noms]
        b = ax.bar(x + (j - 1) * w, v, w * 0.92, color=C[j], label=lib)
        ax.bar_label(b, labels=[f"{int(round(t))}" for t in v], fontsize=7, padding=1, color=ENCRE)
    ax.set_xticks(x, [f"{n}\n({courts.get(agr[n]['type'], agr[n]['type'])})" for n in noms], fontsize=8)
    ax.set_ylim(0, 115)
    ax.set_ylabel("% des défauts injectés")
    ax.legend(loc="lower left", fontsize=7, ncol=3, bbox_to_anchor=(0, 1.0))
    _sauver(fig, dossier, "e2_injection")
    plt.close(fig)


def e8_exemples(chemin, dossier):
    """L'objet le plus rare de chaque type, en vue rapprochée, sur les vraies
    données. Sert de galerie d'exemples dans le dossier et sur le site."""
    from .justification import BITS
    from .pipeline import Parametres, analyser
    from .rendu import vignette

    an = analyser(lire_couverture(chemin), None, Parametres())
    bit = {"Discontinuité rectiligne": BITS["bords_rectilignes"], "Zone isolée": BITS["zones_isolees"], "Bande fine": BITS["bandes_fines"], "Transition brutale": BITS["transitions_brutales"]}
    sortie = []
    for t, b in bit.items():
        objs = sorted([o for o in an.O.table if o["type"] == t], key=lambda o: o["rarete"])[:2]
        for k, o in enumerate(objs):
            cle = {"Discontinuité rectiligne": "discontinuite", "Zone isolée": "zone", "Bande fine": "bande", "Transition brutale": "transition"}[t]
            nom = f"exemple_{cle}_{k + 1}"
            png = vignette(an.L, an.R.drapeaux, an.grille, an.maillage, int(an.R.ids[o["maille"]]), cote=520, surligner=b)
            (dossier / f"{nom}.png").write_bytes(png)
            lon, lat = an.jeu.vers_wgs84().transform(o["x"], o["y"])
            sortie.append({"fichier": nom, "type": t, "texte": o["texte"], "lon": float(lon), "lat": float(lat), "rarete": o["rarete"], "maille": o["maille"], "score_maille": float(an.S.proba[o["maille"]])})
    return sortie


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("fichier")
    ap.add_argument("--sortie", default="resultats")
    ap.add_argument("--figures", default=None)
    a = ap.parse_args()
    sortie = Path(a.sortie)
    sortie.mkdir(parents=True, exist_ok=True)
    dossier = Path(a.figures) if a.figures else sortie / "figures"
    dossier.mkdir(parents=True, exist_ok=True)
    plt = _style()

    t0 = time.time()
    jeu, g, L, m, R, S, O, ign = preparer(a.fichier)
    res = {"fichier": Path(a.fichier).name, "resolution": g.res, "pas": m.pas, "mailles": int(len(R.ids)), "comparees": int(R.a_scorer.sum())}
    print("E0 données")
    res["e0"] = e0_donnees(jeu)
    print("E1 queue des frontières droites")
    res["e1"] = e1_queue(R, g, plt, dossier)
    print("E2 injection")
    agr, _ = e2_injection(L, g, m, R, S, jeu.binaire, ign)
    res["e2"] = agr
    e7_figure_injection(agr, plt, dossier)
    print("E5 accord des détecteurs")
    res["e5"] = e5_accord(S, R, plt, dossier)
    print("E4 taille de maille")
    res["e4"] = e4_maillage(L, g, jeu.binaire, ign, O, plt, dossier)
    res["objets_resume"] = O.resume()
    del L, R, S, O
    print("E8 exemples réels")
    res["e8"] = e8_exemples(a.fichier, dossier)
    res["objets"] = res.get("objets_resume")
    res["contexte"] = list(CONTEXTE)
    res["duree_totale_s"] = round(time.time() - t0, 1)
    (sortie / f"experiences_{Path(a.fichier).stem}.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k in ("e1", "e2")}, indent=1, ensure_ascii=False)[:3000])


if __name__ == "__main__":
    main()
