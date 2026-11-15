"""Anomalies explicables par le terrain.

Le score repère des formes improbables. Certaines ont pourtant une
explication physique simple, que l'équipe métier donnerait d'un coup d'oeil
sur la photo aérienne :

- en zone bâtie, la simulation tient compte des immeubles : les rues, les
  cours et l'ombre des bâtiments découpent la couverture en lanières et en
  confettis à l'échelle de 10 m. Une bande fine, un morcellement, une
  petite zone isolée ou un écart au voisinage y sont attendus ;
- en relief marqué, une crête coupe le signal net et laisse une poche à
  l'ombre derrière elle. Une transition brutale, une zone isolée, un écart au
  voisinage ou un morcellement y sont plausibles ;
- une frontière parfaitement droite, en revanche, n'a d'explication ni dans
  le bâti ni dans le relief : une discontinuité rectiligne n'est jamais
  marquée comme explicable.

Ce sont des règles simples, qu'on assume comme des hypothèses : elles ne
prouvent pas qu'une anomalie est réelle, elles disent seulement qu'elle a
une cause plausible sur le terrain. On ne la supprime donc pas : on baisse
son score d'une proportion réglable, on l'affiche en vert, et on écrit la
raison à côté.
"""

from __future__ import annotations

import numpy as np

REGLES_DEFAUT = {
    "bati": 1,  # tenir compte du bâti
    "bati_part_min": 0.05,  # part de la maille couverte de bâtiments
    "relief": 1,  # tenir compte du relief
    "denivele_min_m": 150.0,  # dénivelé dans la maille
    "attenuation": 0.5,  # baisse du score d'une anomalie explicable
}

EXPLICABLES = {
    "bati": {"Bande fine", "Morcellement", "Zone isolée", "Écart au voisinage", "Transition brutale", "Atypie combinée"},
    "relief": {"Transition brutale", "Zone isolée", "Écart au voisinage", "Morcellement", "Bande fine", "Atypie combinée"},
}

POURQUOI = {
    "bati": "dans une simulation qui tient compte des immeubles, les rues, les cours et l'ombre des bâtiments découpent la couverture à l'échelle de 10 m",
    "relief": "une crête ou une falaise peut couper le signal net et laisser une poche à l'ombre derrière elle",
}


def _n(v) -> str:
    return f"{int(round(v)):,}".replace(",", " ")


def expliquer(types: np.ndarray, stats: dict | None, regles: dict | None = None):
    """Cause plausible (« bati », « relief » ou chaîne vide) et phrase
    d'explication pour chaque maille."""
    R = {**REGLES_DEFAUT, **(regles or {})}
    n = len(types)
    cause = np.full(n, "", dtype=object)
    texte = np.full(n, "", dtype=object)
    if not stats:
        return cause, texte
    pb = np.nan_to_num(stats["part_bati"])
    den = np.nan_to_num(stats["denivele"])
    nb = stats["n_batiments"]
    for i in range(n):
        t = types[i]
        raisons = []
        if R["bati"] and pb[i] >= R["bati_part_min"] and t in EXPLICABLES["bati"]:
            raisons.append(("bati", f"zone bâtie, {100 * pb[i]:.0f} % de la maille couverte par {_n(nb[i])} bâtiment{'s' if nb[i] > 1 else ''} de la BD TOPO"))
        if R["relief"] and den[i] >= R["denivele_min_m"] and t in EXPLICABLES["relief"]:
            raisons.append(("relief", f"relief marqué, {den[i]:.0f} m de dénivelé dans la maille (RGE ALTI)"))
        if raisons:
            # La cause retenue est la plus marquée des deux, rapportée à son seuil.
            forces = {"bati": pb[i] / max(R["bati_part_min"], 1e-6), "relief": den[i] / max(R["denivele_min_m"], 1e-6)}
            c, phrase = max(raisons, key=lambda r: forces[r[0]])
            cause[i] = c
            autres = [p for k, p in raisons if k != c]
            texte[i] = f"Explicable : {phrase}{' ; ' + autres[0] if autres else ''}. Notre hypothèse : {POURQUOI[c]}."
    return cause, texte


def ajuster(proba: np.ndarray, cause: np.ndarray, regles: dict | None = None) -> np.ndarray:
    R = {**REGLES_DEFAUT, **(regles or {})}
    return np.where(cause != "", proba * (1 - float(R["attenuation"])), proba)
