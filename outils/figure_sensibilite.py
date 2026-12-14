"""Figures de la courbe de sensibilité et de la comparaison des préréglages.

    python outils/figure_sensibilite.py

Lit resultats/sensibilite_<carte>.json (comptes relevés avec l'outil sur la
4G de ZEOP, T2 2026, mailles de 500 m) et écrit dossier/figures/sensibilite
et dossier/figures/presets (PNG et PDF).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "outils"))
from construire import _matplotlib_plex  # noqa: E402

COULEURS = {"Discontinuité rectiligne": "#141414", "Zone isolée": "#c41e5a", "Bande fine": "#e8aa14", "Transition brutale": "#d6602d",
            "Morcellement": "#7846a0", "Écart au voisinage": "#2f7fb8", "Atypie combinée": "#8a8a8a"}


def main():
    d = json.loads((RACINE / "resultats" / "sensibilite_2026_T2_couv_974_ZEOP_4G_data.json").read_text(encoding="utf-8"))
    plt = _matplotlib_plex()
    sortie = RACINE / "dossier" / "figures"

    # 1. Sensibilité au score de signalement
    s = d["seuils"]
    fig, ax = plt.subplots(figsize=(6.2, 3.0))
    ax.plot(s, d["total"], color="#206068", lw=2.6, alpha=.75, label="Toutes les mailles")
    for t, v in sorted(d["par_type"].items(), key=lambda kv: -kv[1][40]):
        ax.plot(s, v, color=COULEURS.get(t, "#999"), lw=1.4, label=t)
    ax.axvline(0.9, color="#b8202e", ls=(0, (3, 2)), lw=1.2)
    ax.text(0.903, 175, "défaut 0,90", color="#b8202e", fontsize=8, va="top")
    ax.axvspan(0.67, 0.97, color="#206068", alpha=.06, lw=0)
    ax.text(0.82, 205, "palier : de 157 à 148 mailles", color="#206068", fontsize=8, ha="center")
    ax.set_xlim(0.5, 0.99)
    ax.set_ylim(0, 215)
    ax.set_xlabel("score de signalement")
    ax.set_ylabel("mailles signalées")
    ax.xaxis.set_major_formatter(lambda x, _: f"{x:.2f}".replace(".", ","))
    ax.legend(loc="center left", bbox_to_anchor=(1.01, 0.5), fontsize=8)
    for ext in ("png", "pdf"):
        fig.savefig(sortie / f"sensibilite.{ext}")
    plt.close(fig)

    # 2. Ce que retient chaque préréglage
    P = d["preselections"]
    noms = [("par_defaut", "Par défaut\n(score 0,90)"), ("optimise", "Optimisé\n(score 0,90)"), ("artefacts", "Défauts de\nfabrication (0,95)")]
    types = ["Transition brutale", "Zone isolée", "Écart au voisinage", "Atypie combinée", "Bande fine", "Morcellement"]
    fig, ax = plt.subplots(figsize=(6.2, 2.5))
    for i, (k, lib) in enumerate(noms):
        g = 0
        for t in types:
            n = P[k]["par_type"].get(t, 0)
            if n:
                ax.barh(i, n, left=g, color=COULEURS[t], height=.6, label=t if i == 0 or t not in P["par_defaut"]["par_type"] else None)
                if n >= 6:
                    ax.text(g + n / 2, i, str(n), color="white", fontsize=7.5, ha="center", va="center")
                g += n
        ax.text(g + 2, i, f"{P[k]['mailles']} mailles", va="center", fontsize=8.5)
    ax.set_yticks(range(len(noms)), [l for _, l in noms])
    ax.invert_yaxis()
    ax.set_xlim(0, 185)
    ax.set_xlabel("mailles signalées, par type principal")
    h, l = ax.get_legend_handles_labels()
    vus = dict(zip(l, h))
    ax.legend([vus[t] for t in types if t in vus], [t for t in types if t in vus], loc="lower right", fontsize=7.5, ncol=2)
    for ext in ("png", "pdf"):
        fig.savefig(sortie / f"presets.{ext}")
    plt.close(fig)
    print("figures écrites dans", sortie)


if __name__ == "__main__":
    main()
