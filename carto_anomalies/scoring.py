"""Score d'anomalie non supervisé par maille.

On combine trois détecteurs qui regardent les données différemment, parce
qu'aucun ne nous paraît suffisant seul et qu'on n'a pas d'étiquettes pour
trancher :

- ECOD (Li et al., 2022) : pour chaque descripteur on regarde à quel point la
  valeur est extrême dans la distribution empirique, puis on additionne les
  -log(probabilité de queue). Sans hyperparamètre, déterministe, et surtout
  décomposable descripteur par descripteur : c'est lui qui sert à expliquer
  le score et à donner un type d'anomalie.
- Isolation Forest (Liu et al., 2008) : repère les mailles faciles à isoler
  par des coupes aléatoires. Il capte des combinaisons inhabituelles que ECOD,
  qui traite les descripteurs un par un, ne voit pas.
- kNN (distance moyenne aux 20 plus proches voisins dans l'espace des
  descripteurs) : une maille loin de toutes les autres est suspecte. Choisi à
  la place de LOF parce que beaucoup de mailles homogènes ont exactement les
  mêmes descripteurs, et LOF se comporte mal avec des doublons.

Passer d'un score à une "probabilité" : les trois scores n'ont ni la même
échelle ni le même sens. On applique la normalisation gaussienne de Kriegel
et al. (2011, "Interpreting and Unifying Outlier Scores") :
p = max(0, erf((s - moyenne) / (écart-type * racine(2)))).
On fait ensuite la moyenne des trois. Il faut être honnête : ce n'est pas une
probabilité calibrée au sens statistique, puisqu'on n'a aucune anomalie
étiquetée pour la calibrer. C'est un score entre 0 et 1, comparable d'une
maille à l'autre et d'une zone à l'autre, qu'on lit comme un degré de
suspicion. Les retours de l'Arcep sur le haut du classement serviront à le
recaler.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.special import erf
from sklearn.ensemble import IsolationForest
from sklearn.neighbors import NearestNeighbors

from .descripteurs import DESCRIPTEURS

FAMILLES = {
    "transitions_brutales": "Transition brutale",
    "densite_frontieres": "Morcellement",
    "micro_zones": "Morcellement",
    "zones_isolees": "Zone isolée",
    "bandes_fines": "Bande fine",
    "bords_rectilignes": "Discontinuité rectiligne",
    "ecart_voisinage": "Écart au voisinage",
}
TYPE_COMBINE = "Atypie combinée"
MODELES = ("ECOD", "Isolation Forest", "kNN")


@dataclass
class Scores:
    proba: np.ndarray  # score unifié final, 0 pour les mailles non comparées
    proba_modeles: np.ndarray  # (n, 3)
    consensus: np.ndarray  # nombre de modèles au-dessus de 0,5
    contributions: np.ndarray  # (n, d) apport ECOD de chaque descripteur
    percentiles: np.ndarray  # (n, d) rang de la valeur parmi les mailles comparées
    type_principal: np.ndarray  # libellé de la famille dominante
    noms: list
    ordre: np.ndarray  # rang moyen dans les trois modèles, pour départager les ex aequo

    def classement(self) -> np.ndarray:
        """Indices du plus suspect au moins suspect. La normalisation sature
        vers 1 pour les cas extrêmes, donc on départage par le rang moyen."""
        return np.lexsort((-self.ordre, -np.round(self.proba, 4)))


def _ecod_droite(Xs: np.ndarray):
    """Contributions ECOD sur la queue droite et percentiles empiriques."""
    n, d = Xs.shape
    contrib = np.zeros_like(Xs)
    pct = np.zeros_like(Xs)
    for j in range(d):
        v = Xs[:, j]
        tri = np.sort(v)
        sup_ou_egal = n - np.searchsorted(tri, v, side="left")
        strict_inf = np.searchsorted(tri, v, side="left")
        contrib[:, j] = -np.log(sup_ou_egal / n)
        pct[:, j] = strict_inf / n
    return contrib, pct


def _transformer(Xs: np.ndarray) -> np.ndarray:
    """Mise à l'échelle pour les modèles à distance (IF, kNN).

    Les descripteurs sont très asymétriques (beaucoup de zéros, une longue
    queue). On divise par le 90e centile des valeurs non nulles puis on passe
    en log(1 + x), pour qu'un descripteur ne domine pas les distances juste
    à cause de son unité.
    """
    Z = np.empty_like(Xs)
    for j in range(Xs.shape[1]):
        v = Xs[:, j]
        pos = v[v > 0]
        echelle = np.quantile(pos, 0.9) if len(pos) else 1.0
        Z[:, j] = np.log1p(v / max(echelle, 1e-12))
    return Z


def _unifier(s: np.ndarray) -> np.ndarray:
    mu, sigma = s.mean(), s.std()
    if sigma <= 0:
        return np.zeros_like(s)
    return np.clip(erf((s - mu) / (sigma * np.sqrt(2))), 0, 1)


# Descripteurs de contexte : ils entrent dans les modèles multivariés (une
# maille très morcelée est comparée à d'autres mailles morcelées) mais pas
# dans ECOD ni dans le type. Sans ça, les cirques de La Réunion, morcelés à
# cause du relief, ressortaient tous en tête.
CONTEXTE = ("densite_frontieres",)


def _knn_moyen(Z: np.ndarray, k: int) -> np.ndarray:
    """Distance moyenne de chaque maille à ses k plus proches voisines (les
    copies exactes comptent pour une distance nulle).

    Calcul exact, mais sur les vecteurs distincts : la plupart des mailles
    ont exactement les mêmes critères (couverture uniforme, tout à zéro ;
    à La Réunion, 1 800 vecteurs distincts pour 11 600 mailles). Avec ces
    copies, l'arbre de recherche dégénère et le temps croît comme le carré du
    nombre de mailles (100 s pour 185 000 mailles, des heures pour la France).
    Pour un vecteur u présent c(u) fois, les distances aux autres mailles
    sont : 0 répété c(u) - 1 fois, puis d(u, v) répété c(v) fois pour chaque
    autre vecteur v. Les k plus petites sont forcément parmi les k vecteurs
    distincts les plus proches, il suffit donc de chercher k + 1 voisins
    parmi les vecteurs distincts et de déplier les répétitions.
    """
    U, inverse, comptes = np.unique(Z, axis=0, return_inverse=True, return_counts=True)
    inverse = inverse.ravel()
    kk = min(k + 1, len(U))
    dist, idx = NearestNeighbors(n_neighbors=kk).fit(U).kneighbors(U)
    # Le premier voisin trouvé est le vecteur lui-même (distance 0) : on le
    # remplace par ses c(u) - 1 copies, à distance nulle.
    rep = comptes[idx].astype(np.int64)
    soi = idx == np.arange(len(U))[:, None]
    rep[soi] -= 1
    cumul = np.cumsum(rep, axis=1)
    pris = np.clip(np.minimum(cumul, k) - np.concatenate([np.zeros((len(U), 1), dtype=np.int64), np.minimum(cumul, k)[:, :-1]], axis=1), 0, None)
    s = (pris * np.where(soi, 0.0, dist)).sum(axis=1) / np.maximum(pris.sum(axis=1), 1)
    return s[inverse]


def scorer(X: dict, a_scorer: np.ndarray, graine: int = 42, ignorer: tuple = (), poids: dict | None = None, poids_modeles: dict | None = None) -> Scores:
    """poids : importance de chaque critère (1 par défaut, 0 pour l'ignorer).
    poids_modeles : importance de chaque détecteur dans le score final
    (1 chacun par défaut, ce qui donne la moyenne simple)."""
    poids = poids or {}
    poids_modeles = poids_modeles or {}
    noms = [k for k in DESCRIPTEURS if k not in ignorer]
    w = np.array([float(poids.get(k, 1.0)) for k in noms])
    Xall = np.column_stack([X[k] for k in noms]).astype(np.float64)
    n = len(Xall)
    sel = np.flatnonzero(a_scorer)
    Xs = Xall[sel]

    proba = np.zeros(n)
    pm = np.zeros((n, 3))
    contrib = np.zeros((n, len(noms)))
    pct = np.zeros((n, len(noms)))
    types = np.full(n, "", dtype=object)
    ordre = np.zeros(n)
    if len(sel) < 30:
        return Scores(proba, pm, np.zeros(n, dtype=int), contrib, pct, types, noms, ordre)

    c, p = _ecod_droite(Xs)
    ctx = [i for i, k in enumerate(noms) if k in CONTEXTE]
    c[:, ctx] = 0.0
    # Un poids multiplie l'apport du critère : à 2, un critère extrême pèse
    # deux fois plus dans le score ECOD et dans le choix du type ; à 0, il
    # ne compte plus du tout.
    c = c * w[None, :]
    contrib[sel], pct[sel] = c, p
    s_ecod = c.sum(axis=1)

    # Pour les détecteurs à distance, le poids étire ou écrase l'axe du
    # critère : un critère à poids 0 ne sépare plus aucune maille.
    Z = _transformer(Xs) * w[None, :]
    foret = IsolationForest(n_estimators=300, max_samples=min(512, len(sel)), random_state=graine)
    s_if = -foret.fit(Z).score_samples(Z)

    s_knn = _knn_moyen(Z, min(20, len(sel) - 1))

    pm[sel] = np.column_stack([_unifier(s_ecod), _unifier(s_if), _unifier(s_knn)])
    wm = np.array([max(0.0, float(poids_modeles.get(m, 1.0))) for m in MODELES])
    if wm.sum() <= 0:
        wm = np.ones(3)
    proba[sel] = pm[sel] @ (wm / wm.sum())
    rangs = [np.argsort(np.argsort(x)) / (len(x) - 1) for x in (s_ecod, s_if, s_knn)]
    ordre[sel] = np.mean(rangs, axis=0)
    consensus = (pm >= 0.5).sum(axis=1)

    # Type dominant : la famille qui apporte le plus au score ECOD. Si aucun
    # descripteur n'est dans les 5 % les plus extrêmes, c'est la combinaison
    # qui est atypique plutôt qu'un critère précis.
    familles = sorted(set(FAMILLES[k] for k in noms if k not in CONTEXTE))
    par_famille = np.column_stack([contrib[:, [i for i, k in enumerate(noms) if FAMILLES[k] == f and k not in CONTEXTE]].sum(axis=1) for f in familles])
    dominante = np.array(familles, dtype=object)[par_famille.argmax(axis=1)]
    nette = contrib.max(axis=1) >= -np.log(0.05)
    types[sel] = np.where(nette[sel], dominante[sel], TYPE_COMBINE)

    return Scores(proba, pm, consensus, contrib, pct, types, noms, ordre)
