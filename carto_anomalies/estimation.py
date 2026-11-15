"""Temps de calcul estimé, affiché avant de lancer une analyse.

Le temps d'une analyse dépend surtout de deux nombres, connus avant tout
calcul :

- le nombre de pixels du raster (surface de la zone divisée par le carré de
  la résolution) : la rastérisation et les critères le parcourent en entier ;
- le nombre de mailles (surface divisée par l'aire d'une maille) : le score
  (trois détecteurs) et le calcul par maille en dépendent. C'est là
  qu'intervient la taille des mailles : à surface égale, des mailles de
  100 m sont 25 fois plus nombreuses que des mailles de 500 m.

Les coefficients ci-dessous ont été mesurés sur La Réunion (ZEOP 4G) avec
des zones de 25 km² à toute l'île et des mailles de 20 m à 1 km (voir
COEFFICIENTS). Comme le serveur n'a pas la même vitesse que la machine de
mesure, chaque analyse lancée sur le serveur note sa durée réelle dans un
petit journal, et l'estimation est corrigée par le rapport médian « réel /
prévu » des dernières analyses. L'estimation se recale donc toute seule.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

# Secondes, mesurées sur une machine à 2 cœurs : 17 analyses de La Réunion,
# de 25 km² à toute l'île (37 millions de pixels) et de 20 m à 1 km de
# maille. Écart médian entre prévu et mesuré : 7 %, au plus 32 %.
COEFFICIENTS = {
    "fixe": 0.9,  # import, préparation
    "par_mpx": 0.74,  # par million de pixels, à la puissance 1,1 (rastérisation + critères)
    "exposant_pixels": 1.1,
    "par_kmaille": 0.026,  # par millier de mailles (score, calcul par maille)
    "image_par_mpx": 0.19,  # image de couverture affichée à la fin (7 s pour toute l'île)
    "lecture_tuile": 1.5,  # carte nationale : lecture d'une tuile de 25 km
    "controle": 1.9,  # le contrôle refait critères et score : environ x 1,9
}
JOURNAL_MAX = 200


def aire_maille(pas: float, forme: str = "hexagone") -> float:
    return pas * pas * (math.sqrt(3) / 2 if forme != "carre" else 1.0)


def prevoir(pixels: float, n_mailles: float, controle: bool = False, tuiles: int = 0) -> float:
    """Durée brute prévue (s), avant correction par la vitesse du serveur."""
    c = COEFFICIENTS
    t = c["fixe"] + c["par_mpx"] * (pixels / 1e6) ** c["exposant_pixels"] + c["par_kmaille"] * n_mailles / 1e3
    if controle:
        t *= c["controle"]
    return t + c["image_par_mpx"] * pixels / 1e6 + c["lecture_tuile"] * tuiles


def facteur_serveur(journal: Path | None) -> tuple[float, int]:
    """Rapport médian durée réelle / durée prévue sur les dernières analyses
    de ce serveur (1 si aucune), et le nombre d'analyses utilisées."""
    if journal is None or not journal.exists():
        return 1.0, 0
    rapports = []
    try:
        for ligne in journal.read_text(encoding="utf-8").splitlines()[-30:]:
            d = json.loads(ligne)
            if d.get("prevu", 0) > 0.5 and d.get("reel", 0) > 0:
                rapports.append(d["reel"] / d["prevu"])
    except (OSError, ValueError):
        return 1.0, 0
    if not rapports:
        return 1.0, 0
    rapports.sort()
    m = rapports[len(rapports) // 2]
    return min(max(m, 0.25), 8.0), len(rapports)


def noter(journal: Path | None, pixels: float, n_mailles: float, controle: bool, reel: float) -> None:
    """Ajoute une analyse au journal (et le garde court)."""
    if journal is None:
        return
    try:
        journal.parent.mkdir(parents=True, exist_ok=True)
        lignes = journal.read_text(encoding="utf-8").splitlines() if journal.exists() else []
        lignes.append(json.dumps({
            "quand": time.strftime("%Y-%m-%d %H:%M"), "pixels": int(pixels), "mailles": int(n_mailles), "controle": bool(controle),
            "prevu": round(prevoir(pixels, n_mailles, controle), 2), "reel": round(reel, 2),
        }))
        journal.write_text("\n".join(lignes[-JOURNAL_MAX:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def estimer(emprise, surface_m2: float, res_native: float, pas: float, forme: str = "hexagone", controle: bool = False,
            tuiles: int = 0, journal: Path | None = None) -> dict:
    """Ce que l'interface affiche sous la taille des mailles."""
    from .rasterisation import Grille, choisir_resolution

    res = choisir_resolution(emprise, res_native)
    g = Grille.depuis_emprise(emprise, res)
    pixels = g.W * g.H
    n_mailles = surface_m2 / aire_maille(pas, forme)
    facteur, n_mesures = facteur_serveur(journal)
    s = prevoir(pixels, n_mailles, controle, tuiles) * facteur
    return {
        "secondes": round(s, 1),
        # Fourchette : sur les mesures, l'écart est au plus de 32 % ; on
        # l'élargit un peu pour une carte plus morcelée que La Réunion.
        "bas": round(s * 0.7, 1),
        "haut": round(s * 1.4, 1),
        "pixels": int(pixels),
        "resolution": res,
        "degrade": res > res_native,
        "n_mailles": int(round(n_mailles)),
        "facteur_serveur": round(facteur, 2),
        "mesures_serveur": n_mesures,
    }


# --------------------------------------------------------------------------
# France entière (calcul national, tuile par tuile)
# --------------------------------------------------------------------------
#
# Mesuré le 3 novembre 2026 sur un PC de bureau (diag/bench_national.py) :
# La Réunion 4G découpée en tuiles de 25 km, mailles de 200 m à 2 km.
#
#   mailles   par tuile   assemblage   pic mémoire de l'assemblage
#   200 m     8,33 s      9,4 s        81 Mo (72 465 mailles)
#   500 m     8,10 s      4,4 s        15 Mo (11 648 mailles)
#   1 000 m   8,08 s      4,0 s         7 Mo
#   2 000 m   8,07 s      4,0 s         5 Mo
#
# Le temps par tuile ne dépend presque pas de la taille des mailles : il passe
# à parcourir les pixels de 10 m (composantes connexes, frontières), et une
# tuile en compte toujours 9,6 millions. La taille des mailles joue sur la
# mémoire et sur le score final, proportionnels au nombre de mailles.
NATIONAL = {
    "decoupage_s_par_mo": 0.31,  # lecture du fichier et rangement par tuile
    "raster_s_par_tuile": 0.41,
    "tuile_s": 8.07,  # critères et objets d'une tuile, hors mailles
    "tuile_s_par_maille": 33e-6,  # en plus, par maille de la tuile
    "assemblage_s": 4.0,
    "assemblage_s_par_maille": 74e-6,
    "enregistrement_s": 5.0,  # image nationale et fichier préparé
    "enregistrement_s_par_maille": 11e-6,
    "ouverture_s": 2.0,
    "ouverture_s_par_maille": 2e-6,
    "memoire_base_mo": 400,  # Python, bibliothèques, aperçu national
    "memoire_ko_par_maille": 1.1,  # pic de l'assemblage
    "memoire_site_ko_par_maille": 0.6,  # analyse ouverte dans le site
    "part_tuiles_utiles": 0.55,  # tuiles non vides / rectangle englobant (métropole)
    "km2_par_tuile_utile": 540.0,  # surface couverte moyenne d'une tuile utile de 625 km²
}
TAILLES_NATIONALES = (250, 500, 750, 1000, 1500, 2000, 3000, 5000)


def mailles_par_tuile(pas: float, tuile_m: float = 25_000.0, marge_m: float = 3_000.0) -> float:
    """Mailles calculées dans une tuile, marge comprise."""
    return (tuile_m + 2 * marge_m) ** 2 / aire_maille(pas)


def duree_tuile(pas: float, facteur: float = 1.0) -> float:
    c = NATIONAL
    return facteur * (c["tuile_s"] + c["tuile_s_par_maille"] * mailles_par_tuile(pas))


def estimer_national(pas: float, n_tuiles: int, surface_m2: float, a_faire: dict, facteur: float, recale: bool,
                     memoire_dispo_o: float | None = None) -> dict:
    """Durée d'un calcul de la France entière avec des mailles de `pas` m.

    `a_faire` dit ce qui reste à calculer : {"decoupage_mo": taille du
    fichier si le découpage n'est pas fait, "rasters": tuiles à rastériser,
    "tuiles": tuiles dont les critères manquent pour cette taille}. Les
    étapes déjà faites (découpage, rasters, tuiles d'un calcul interrompu)
    ne sont pas recomptées."""
    c = NATIONAL
    n = surface_m2 / aire_maille(pas)
    etapes = []
    if a_faire.get("decoupage_mo"):
        etapes.append(("Découpage du fichier en tuiles", facteur * c["decoupage_s_par_mo"] * a_faire["decoupage_mo"]))
    if a_faire.get("rasters"):
        etapes.append(("Rastérisation à 10 m", facteur * c["raster_s_par_tuile"] * a_faire["rasters"]))
    etapes.append(("Critères, tuile par tuile", a_faire.get("tuiles", n_tuiles) * duree_tuile(pas, facteur)))
    etapes.append(("Score de toutes les mailles", facteur * (c["assemblage_s"] + c["assemblage_s_par_maille"] * n)))
    etapes.append(("Enregistrement", facteur * (c["enregistrement_s"] + c["enregistrement_s_par_maille"] * n)))
    s = sum(t for _, t in etapes)
    memoire = (c["memoire_base_mo"] * 1e6 + c["memoire_ko_par_maille"] * 1e3 * n)
    # Le calcul, puis le site qui ouvre le résultat : les deux doivent tenir.
    faisable = memoire_dispo_o is None or max(memoire, c["memoire_site_ko_par_maille"] * 1e3 * n) < 0.9 * memoire_dispo_o
    return {
        "pas": pas,
        "mailles": int(round(n)),
        "secondes": round(s),
        "bas": round(s * (0.8 if recale else 0.5)),
        "haut": round(s * (1.3 if recale else 2.0)),
        "etapes": [[m, round(t)] for m, t in etapes],
        "ouverture_s": round(c["ouverture_s"] + c["ouverture_s_par_maille"] * n, 1),
        "memoire_o": int(memoire),
        "memoire_site_o": int(c["memoire_site_ko_par_maille"] * 1e3 * n),
        "faisable": bool(faisable),
    }
