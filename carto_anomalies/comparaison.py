"""Comparaison avec une autre carte : autre trimestre ou autre opérateur.

L'idée vient d'un raisonnement simple. Une anomalie peut avoir deux origines :
- le terrain (une falaise, un ravin, une ville dense) : elle doit alors se
  retrouver chez les autres opérateurs au même endroit, puisque tous
  simulent la même géographie ;
- le calcul de l'opérateur (limite de tuile, défaut de fusion) : elle est
  alors propre à cet opérateur, et souvent présente d'un trimestre à
  l'autre tant que la chaîne de calcul ne change pas.

Pour chaque objet d'anomalie, on regarde donc si la même configuration de
pixels existe dans la carte de référence, rastérisée sur la même grille.
"""

from __future__ import annotations

import numpy as np

from .rasterisation import marquer_exterieur, rasteriser_niveaux


def raster_reference(jeu_ref, grille, zone=None):
    idx = jeu_ref.selection(zone)
    L = rasteriser_niveaux(jeu_ref.parts[idx], jeu_ref.niveau[idx], grille, zone)
    return marquer_exterieur(L)


def _present(o, L, Lref, R, grille) -> float:
    """Part de l'objet qu'on retrouve à l'identique dans la référence."""
    geo = o["geo"]
    if geo[0] == "segment":
        _, sens, r, c, lg = geo
        if sens == "h":
            a, b = Lref[r, c : c + lg], Lref[min(r + 1, grille.H - 1), c : c + lg]
        else:
            a, b = Lref[r : r + lg, c], Lref[r : r + lg, min(c + 1, grille.W - 1)]
        ok = (a <= 3) & (b <= 3)
        return float(((a != b) & ok).sum() / max(ok.sum(), 1))
    quoi, val, r, c, r0, r1, c0, c1 = geo
    bloc = L[r0 : r1 + 1, c0 : c1 + 1]
    masque = (bloc == val) if quoi == "classe" else ((R.drapeaux[r0 : r1 + 1, c0 : c1 + 1] & val) > 0)
    if not masque.any():
        return 0.0
    ref = Lref[r0 : r1 + 1, c0 : c1 + 1]
    return float((ref[masque] == bloc[masque]).mean())


def comparer(analyse, jeu_ref, seuil: float = 0.8) -> dict:
    """Annote chaque objet avec sa présence dans la carte de référence."""
    if jeu_ref.crs != analyse.jeu.crs:
        raise ValueError("Les deux cartes n'ont pas le même système de coordonnées.")
    Lref = raster_reference(jeu_ref, analyse.grille, analyse.zone)
    nom = jeu_ref.chemin.name
    at = jeu_ref.attributs
    par_type = {}
    for o in analyse.O.table:
        part = _present(o, analyse.L, Lref, analyse.R, analyse.grille)
        o.setdefault("references", []).append(
            {"fichier": nom, "operateur": at.get("operateur_commercial", "?"), "date": at.get("date", ""), "part_retrouvee": round(part, 3), "present": part >= seuil}
        )
        t = par_type.setdefault(o["type"], [0, 0])
        t[0] += 1
        t[1] += int(part >= seuil)
    # Différence de couverture par maille (niveau moyen, échelle 0 à 1).
    ids = analyse.R.ids
    q_ref = np.zeros(len(ids))
    pas = 64
    cx, cy = analyse.maillage.centres(ids)
    g = analyse.grille
    cc = ((cx - g.x0) / g.res).astype(int)
    rr = ((g.y1 - cy) / g.res).astype(int)
    demi = int(analyse.maillage.rayon / g.res * 0.8)
    for k in range(0, len(ids), pas):
        for j in range(k, min(k + pas, len(ids))):
            b = Lref[max(rr[j] - demi, 0) : rr[j] + demi, max(cc[j] - demi, 0) : cc[j] + demi]
            v = b[b <= 3]
            q_ref[j] = v.mean() / 3 if len(v) else 0.0
    del Lref
    return {
        "fichier": nom,
        "attributs": jeu_ref.attributs,
        "par_type": {t: {"objets": n, "retrouves": p} for t, (n, p) in par_type.items()},
        "delta_qualite": (analyse.R.qualite - q_ref).tolist(),
    }
