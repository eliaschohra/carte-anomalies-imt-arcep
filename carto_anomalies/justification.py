"""Phrases de justification affichées dans le volet de détail.

L'idée : un score seul n'aide pas l'Arcep à décider. Pour chaque maille on
reprend les critères qui pèsent le plus dans le score ECOD, avec la valeur
mesurée, sa position par rapport aux autres mailles, et une phrase qui dit
pourquoi on pense que c'est suspect. Les phrases sont volontairement
prudentes : on signale une forme improbable, on ne prouve pas une erreur.
"""

from __future__ import annotations

from .descripteurs import (
    BIT_BANDE,
    BIT_BRUTAL,
    BIT_ENCLAVE,
    BIT_MICRO,
    BIT_RECTILIGNE,
    SEUILS_DEFAUT,
)
from .scoring import CONTEXTE, FAMILLES

LIBELLES = {
    "transitions_brutales": "Transitions brutales",
    "densite_frontieres": "Densité de frontières",
    "micro_zones": "Morcellement",
    "zones_isolees": "Zones isolées",
    "bandes_fines": "Bandes fines",
    "bords_rectilignes": "Bords rectilignes",
    "ecart_voisinage": "Écart au voisinage",
}

BITS = {
    "transitions_brutales": BIT_BRUTAL,
    "micro_zones": BIT_MICRO,
    "zones_isolees": BIT_ENCLAVE,
    "bandes_fines": BIT_BANDE,
    "bords_rectilignes": BIT_RECTILIGNE,
}

# Description courte de chaque type, reprise dans la liste des anomalies.
TYPES = {
    "Transition brutale": "Passage direct entre niveaux éloignés, sans dégradé intermédiaire.",
    "Morcellement": "Frontière mitée de confettis de quelques pixels.",
    "Zone isolée": "Trou ou îlot bordé presque entièrement par un même niveau, avec un fort écart.",
    "Bande fine": "Lanière étroite et longue coincée dans un autre niveau, typique d'un défaut de découpage.",
    "Discontinuité rectiligne": "Frontière droite et longue, qui rappelle une limite de tuile.",
    "Écart au voisinage": "Niveau moyen qui tranche sur un voisinage homogène.",
    "Atypie combinée": "Aucun critère extrême seul, mais une combinaison rare.",
}


def _virgules(s: str) -> str:
    """Nombres décimaux à la française : 3.3 devient 3,3."""
    import re

    return re.sub(r"(?<=\d)\.(?=\d)", ",", s)


def _rarete(pct: float) -> str:
    reste = max(0.0, 100.0 * (1.0 - pct))
    if reste < 0.1:
        return "aucune autre maille de la zone ne fait plus"
    if reste < 1:
        return f"moins de {reste:.1f} % des mailles font plus"
    return f"{reste:.0f} % des mailles font plus"


def phrase(nom: str, v: float, pct: float, d: dict, res: float, S: dict | None = None) -> str:
    S = {**SEUILS_DEFAUT, **(S or {})}
    rare = _rarete(pct)
    if nom == "transitions_brutales":
        return (
            f"Environ {d['brutales'] * res:.0f} m de frontière où l'on passe directement d'un niveau à un niveau non voisin "
            f"(par exemple très bonne couverture contre absence de couverture), en ruptures d'au moins {S['rupture_longueur_m']:.0f} m. "
            "Le signal radio s'atténue progressivement, on s'attendrait à traverser les niveaux "
            f"intermédiaires. Indice {v:.2f}, {rare}."
        )
    if nom == "micro_zones":
        return (
            f"{d['n_micro']} confettis de {S['isole_surface_min_m2']:.0f} m² ou moins, soit {v:.1f} par km de frontière "
            f"(on ne parle de morcellement qu'à partir de {S['morcel_min']:.0f} confettis dans la maille). "
            f"Ce mitage ressemble davantage à du bruit de calcul qu'à un phénomène de propagation ; {rare}."
        )
    if nom == "zones_isolees":
        morceaux = []
        if d["n_trous"]:
            morceaux.append(f"{d['n_trous']} trou{'s' if d['n_trous'] > 1 else ''}")
        if d["n_ilots"]:
            morceaux.append(f"{d['n_ilots']} îlot{'s' if d['n_ilots'] > 1 else ''}")
        quoi = " et ".join(morceaux) or "Des zones"
        return (
            f"{quoi} bordé{'s' if (d['n_trous'] + d['n_ilots']) > 1 else ''} sur au moins 80 % du contour par un même niveau, "
            f"avec au moins {S['isole_ecart']:.0f} niveaux d'écart. Surface pondérée par l'écart : {v:.1%} de la maille, {rare}. "
            "C'est le cas typique de la petite zone mal couverte au milieu d'une zone bien couverte."
        )
    if nom == "bandes_fines":
        return (
            f"{d['long_bandes_m']:.0f} m cumulés de lanières d'au plus deux pixels ({2 * res:.0f} m) de large, chacune longue "
            f"d'au moins {S['bande_longueur_m']:.0f} m et coincée dans un même niveau. "
            f"Une zone aussi étroite et aussi longue vient plutôt d'un défaut de découpage ou de fusion que du terrain ; {rare}."
        )
    if nom == "bords_rectilignes":
        return (
            f"{d['rect_long_m']:.0f} m de frontières parfaitement droites et alignées sur la grille, dont un segment de "
            f"{d['rect_max_m']:.0f} m (seuil : {S['rect_longueur_m']:.0f} m). Ni le relief ni le bâti ne tracent une ligne "
            f"droite de cette longueur : on pense plutôt à une limite de tuile ou de traitement."
        )
    if nom == "ecart_voisinage":
        return (
            f"Niveau moyen de {d['qualite']:.2f} contre {d['qualite_voisins']:.2f} pour la médiane de ses "
            f"{d['n_voisins']} voisines sur deux couronnes (échelle de 0 à 1), dont la dispersion n'est que de "
            f"{d['dispersion_voisins']:.2f} : l'écart vaut {d['z_voisinage']:.1f} fois la dispersion locale. "
            f"La maille tranche sur un voisinage homogène, {rare}."
        )
    if nom == "densite_frontieres":
        return (
            f"{v:.1%} des paires de pixels sont en frontière. C'est un indicateur de contexte (relief, zone "
            "hétérogène) : il sert à comparer la maille à des mailles semblables mais ne compte pas dans le type."
        )
    return f"Valeur {v:.3f}, {rare}."


def justifier(i: int, noms: list, X: dict, scores, detail: dict, qualite, res: float, seuils: dict | None = None) -> dict:
    """Bloc complet de justification pour la maille d'indice i."""
    d = {k: (v[i].item() if hasattr(v[i], "item") else v[i]) for k, v in detail.items()}
    d["qualite"] = float(qualite[i])
    contrib = scores.contributions[i]
    total = contrib.sum()
    criteres = []
    for j, nom in enumerate(noms):
        v = float(X[nom][i])
        pct = float(scores.percentiles[i, j])
        criteres.append(
            {
                "nom": nom,
                "libelle": LIBELLES[nom],
                "famille": FAMILLES[nom],
                "valeur": v,
                "percentile": pct,
                "part": float(contrib[j] / total) if total > 0 else 0.0,
                "contexte": nom in CONTEXTE,
                "texte": _virgules(phrase(nom, v, pct, d, res, seuils)),
                "bit": BITS.get(nom, 0),
            }
        )
    criteres.sort(key=lambda c: (c["contexte"], -c["part"], -c["percentile"]))
    # On surligne dans la vignette les critères qui pèsent vraiment.
    surligner = 0
    for c in criteres:
        if not c["contexte"] and c["percentile"] >= 0.9 and c["valeur"] > 0:
            surligner |= c["bit"]
    return {"criteres": criteres, "surligner": surligner}
