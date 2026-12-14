"""Contrôle par anomalies synthétiques.

Sans étiquettes, c'est la seule mesure chiffrée qu'on peut produire seuls,
et c'est ce que recommande la littérature sur l'évaluation non supervisée
quand aucune vérité terrain n'existe (on injecte des cas connus, on regarde
s'ils remontent). Le principe : on prend des mailles saines, au score bas, on
y fabrique un défaut connu, on relance tout le calcul, et on vérifie deux
choses :

1. la maille abîmée remonte-t-elle dans le classement (détection) ?
2. le type affiché est-il le bon, et l'objet d'anomalie correspondant est-il
   retrouvé dans la maille (typage) ?

Quatre défauts, un par type d'objet :
- trou : un rectangle sans couverture d'environ 80 m x 120 m au milieu de
  très bonne couverture (type attendu : zone isolée) ;
- bande : une ligne d'un pixel de large en couverture limitée sur 500 m
  (type attendu : bande fine) ;
- coupure : un bloc de 400 m x 300 m en bonne couverture, aux bords droits
  (type attendu : discontinuité rectiligne) ;
- rupture : dans une zone de dégradé, on supprime les niveaux
  intermédiaires sur 400 m x 400 m, la très bonne couverture touche alors
  directement l'absence de couverture (type attendu : transition brutale).

Limite qu'on assume : on ne mesure que ce qu'on a fabriqué. Un bon résultat
veut dire que les critères réagissent aux défauts imaginés, pas que l'outil
trouve les vraies erreurs de l'Arcep.
"""

from __future__ import annotations

import numpy as np

DEFAUTS = {
    "Trou": "Zone isolée",
    "Bande": "Bande fine",
    "Coupure": "Discontinuité rectiligne",
    "Rupture": "Transition brutale",
}


def candidats(R, S):
    """Mailles saines pour chaque défaut."""
    fr = R.fractions
    sain = R.a_scorer & (S.proba < 0.3)
    homogene = sain & (fr[:, 3] > 0.85)
    degrade = sain & (fr[:, 3] > 0.3) & (fr[:, 3] < 0.8) & ((fr[:, 1] + fr[:, 2]) > 0.15) & (fr[:, 0] > 0.02)
    return {"Trou": homogene, "Bande": homogene, "Coupure": homogene, "Rupture": degrade}


def injecter(L, grille, maillage, R, S, par_type: int = 10, graine: int = 7):
    """Renvoie une copie de L abîmée et la liste (indice dense, défaut)."""
    rng = np.random.default_rng(graine)
    L2 = L.copy()
    res = grille.res
    poses, interdits = [], set()
    for defaut, masque in candidats(R, S).items():
        ids = rng.permutation(R.ids[masque])
        sains = set(R.ids[masque].tolist())
        k = 0
        for cell in ids:
            if k >= par_type:
                break
            # Pas deux défauts dans des mailles voisines : chaque détection
            # doit pouvoir être attribuée à un seul défaut.
            voisins = set(maillage.voisins(np.array([cell]))[0].tolist()) | {int(cell)}
            if voisins & interdits:
                continue
            # Une coupure d'un kilomètre déborde sur les mailles voisines : on
            # la pose seulement là où les six voisines sont aussi homogènes,
            # pour que sa frontière reste d'un seul tenant.
            if defaut == "Coupure" and not (voisins - {-1}) <= sains:
                continue
            cx, cy = maillage.centres(np.array([cell]))
            c = int((cx[0] - grille.x0) / res)
            r = int((grille.y1 - cy[0]) / res)
            if defaut == "Trou":
                h, w = max(2, int(80 / res)), max(2, int(120 / res))
                z = L2[r - h // 2 : r + h // 2, c - w // 2 : c + w // 2]
                z[z <= 3] = 0
            elif defaut == "Bande":
                lg = max(4, int(500 / res))
                z = L2[r, c - lg // 2 : c + lg // 2]
                z[z <= 3] = 1
            elif defaut == "Coupure":
                # La coupure doit dépasser le seuil de longueur des frontières
                # droites (500 m par défaut) : on trace un rectangle 20 % plus
                # long que ce seuil, centré sur la maille.
                from .descripteurs import SEUILS_DEFAUT

                long_m = max(400.0, 1.2 * SEUILS_DEFAUT["rect_longueur_m"])
                # 60 m de haut : assez pour ne pas être une bande fine, assez
                # peu pour ne pas changer à elle seule le niveau moyen de la
                # maille (sinon c'est l'écart au voisinage qui l'emporte).
                h, w = max(3, int(60 / res)), max(4, int(long_m / res))
                z = L2[r - h // 2 : r + h // 2, c - w // 2 : c + w // 2]
                z[z <= 3] = 2
            else:
                d = max(4, int(400 / res)) // 2
                z = L2[r - d : r + d, c - d : c + d]
                z[(z == 1) | (z == 2)] = 0
            poses.append((int(cell), defaut))
            interdits |= voisins
            if defaut == "Coupure":  # la coupure couvre aussi la couronne suivante
                interdits |= set(maillage.voisins(np.array(sorted(voisins - {-1}))).ravel().tolist())
            k += 1
    return L2, poses


def evaluer(poses, R, S, O, seuil: float):
    """Détection (score de la maille) et typage (objet du bon type) par défaut."""
    pos = {int(c): i for i, c in enumerate(R.ids)}
    ordre = S.classement()
    rang = np.empty(len(ordre))
    rang[ordre] = np.arange(len(ordre)) / max(len(ordre) - 1, 1)
    sortie = []
    for defaut, type_attendu in DEFAUTS.items():
        cells = [pos[c] for c, t in poses if t == defaut and c in pos]
        if not cells:
            continue
        p = S.proba[cells]
        # Deux mesures du typage : le type principal de la maille (celui qui
        # s'affiche dans la liste) et la présence d'un objet du bon type.
        bon_type = int(sum(S.type_principal[i] == type_attendu for i in cells))
        objet = 0
        for i in cells:
            if any(O.table[j]["type"] == type_attendu for j in O.par_maille.get(i, [])):
                objet += 1
        sortie.append(
            {
                "defaut": defaut,
                "type": type_attendu,
                "n": len(cells),
                "detectes": int((p >= seuil).sum()),
                "bien_types": bon_type,
                "objet_trouve": objet,
                "score_median": float(np.median(p)),
                "rang_median_pct": float(np.median(rang[cells]) * 100),
            }
        )
    return sortie
