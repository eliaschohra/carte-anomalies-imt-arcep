"""Construit le dossier PDF et les pages du site à partir d'une source unique.

    python outils/construire.py

1. lit les résultats des expériences (resultats/*.json) et l'analyse
   précalculée de la carte de référence ;
2. écrit dossier/chiffres.tex et dossier/tables/*.tex, pour que tous les
   nombres du texte viennent des expériences et jamais d'une recopie ;
3. compile le PDF (xelatex + bibtex) ;
4. convertit chaque section en HTML avec pandoc (citations résolues,
   formules laissées à KaTeX), puis découpe chaque page en onglets, un par
   sous-section ;
5. construit le guide du code à partir du code lui-même.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
DOSSIER = RACINE / "dossier"
STATIQUE = RACINE / "carto_anomalies" / "static"
CONTENU = STATIQUE / "contenu"
PAQUET = RACINE / "carto_anomalies"
sys.path.insert(0, str(RACINE))

REFERENCE = "2026_T2_couv_974_ZEOP_4G_data"

# Photos réelles : nom local, adresse directe de l'image, page source.
PHOTOS = {
    "landsat7_slcoff.jpg": ("https://d9-wret.s3.us-west-2.amazonaws.com/assets/palladium/production/s3fs-public/thumbnails/image/SLC-off-to-SLC-on_gap_mask_salton_sea.jpg", ["SLC-off"]),
    "piton_neiges.jpg": ("https://assets.science.nasa.gov/content/dam/science/esd/eo/images/imagerecords/152000/152265/snowpeak_oli_2022143_lrg.jpg", ["snowpeak"]),
    "radar_reunion.jpg": ("https://assets.science.nasa.gov/content/dam/science/psd/photojournal/pia/pia01/pia01811/PIA01811.jpg", ["PIA01811"]),
    "mafate.jpg": ("https://imaggeo.egu.eu/media/uploads/2011/04/04/921/ee3b8c884ea89681f5ea42b3c964d928a51631d16368101a16ce02e390b139c2.jpg", ["ee3b8c884", "mafate", "921"]),
}

PAGES = [
    ("projet", "Le projet"),
    ("donnees", "Les données"),
    ("demarche", "La démarche"),
    ("maillage", "Le maillage"),
    ("anomalies", "Les anomalies"),
    ("detecteurs", "Les détecteurs"),
    ("validation", "Validation"),
    ("outil", "L'outil"),
]
LIENS_SECTIONS = {
    "sec:donnees": "donnees",
    "sec:maillage": "maillage",
    "sec:anomalies": "anomalies",
    "sec:detecteurs": "detecteurs",
    "sec:validation": "validation",
    "sec:outil": "guide",
    "explicables": "anomalies#explicables",
    "sec:reglages": "anomalies#sec:reglages",
    "heuristique": "detecteurs#heuristique",
    "presets": "anomalies#presets",
    "seuil": "validation#seuil",
}


def fr(x, d=1):
    """Nombre au format français (virgule, espace fine pour les milliers)."""
    if isinstance(x, int) or (isinstance(x, float) and d == 0):
        return f"{int(round(x)):,}".replace(",", "\\,")
    return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", "\\,")


# ---------------------------------------------------------------------------
# 1. chiffres et tables
# ---------------------------------------------------------------------------


def charger():
    exp = json.loads((RACINE / "resultats" / f"experiences_{REFERENCE}.json").read_text(encoding="utf-8"))
    from carto_anomalies.precalcul import charger as charger_precalcul

    cache = sorted((RACINE / "donnees" / "precalcul").glob(f"{REFERENCE}.*.analyse.gz"))
    analyse, _ = charger_precalcul(max(cache, key=lambda f: f.stat().st_mtime))
    return exp, analyse


def chiffres(exp, a) -> dict:
    import numpy as np

    e0, e1, e2, e3, e4, e5, e6 = (exp[k] for k in ("e0", "e1", "e2", "e3", "e4", "e5", "e6"))
    abl = {l["retire"]: l["rang_median_pct"] for l in e6}
    capt = {l["pas"]: l["capture_top50"] for l in e4}
    surf = {l["pas"]: l["surface_signalee_km2"] for l in e4}
    tot = sum(v["n"] for v in e2.values())
    rho = np.array(e5["spearman"])
    hors = [rho[i, j] for i in range(3) for j in range(3) if i < j]
    sc = a.R.a_scorer
    brut = (a.R.X["transitions_brutales"][sc] > 0).mean()
    c = {
        "DateDossier": "Novembre 2026",
        "ResolutionNative": fr(exp["resolution"], 0),
        "NbPolygones": fr(e0["polygones"]),
        "NbSommets": fr(e0["sommets"]),
        "NbSegments": fr(e0["segments"]),
        "PartGrille": fr(100 * e0["part_sommets_grille_10m"], 1),
        "PartAxes": fr(100 * e0["part_segments_axes"], 1),
        "NbMonopixels": fr(e0["monopixels_100m2"]),
        "NbTrousPoly": fr(e0["trous"]),
        "SegDiagLongs": fr(e0["segments_diag_250m"]),
        "RunsTotal": fr(e1["total"]),
        "RunsObs": fr(e1["observe_250m"]),
        "RunsAttendu": fr(e1["attendu_250m"], 1),
        "RaisonGeom": fr(e1["raison"], 2),
        "RapportQueue": fr(round(e1["observe_250m"] / e1["attendu_250m"]), 0),
        "InjTotal": fr(tot),
        "InjDetectes": fr(sum(v["detectes"] for v in e2.values())),
        "InjTypes": fr(sum(v["bien_types"] for v in e2.values())),
        "PasAuto": fr(exp["pas"], 0),
        "NbMailles": fr(exp["mailles"]),
        "NbComparees": fr(exp["comparees"]),
        "NbAnomalies": fr(int((a.S.proba >= 0.9).sum())),
        "PartMaillesBrutales": fr(100 * brut, 1),
        "NbMaillesBrutales": fr(int((a.R.X["transitions_brutales"][sc] > 0).sum())),
        "CaptDeuxCentCinquante": fr(100 * capt[250], 0),
        "CaptMilleCinqCents": fr(100 * capt[1500], 0),
        "CaptAuto": fr(100 * capt[int(exp["pas"])], 0),
        "SurfDeuxCentCinquante": fr(surf[250], 0),
        "SurfMilleCinqCents": fr(surf[1500], 0),
        "SurfAuto": fr(surf[int(exp["pas"])], 0),
        "TopK": fr(e3["top_k"]),
        "JaccardGraines": fr(float(np.mean(e3["jaccard_graines"])), 2),
        "JaccardGrainesMin": fr(float(np.min(e3["jaccard_graines"])), 2),
        "JaccardBoot": fr(float(np.mean(e3["jaccard_bootstrap"])), 2),
        "SpearmanBoot": fr(float(np.mean(e3["spearman_bootstrap"])), 3),
        "SpearmanMin": fr(float(min(hors)), 2),
        "SpearmanMax": fr(float(max(hors)), 2),
        "RecouvMin": fr(100 * min(e5["recouvrement_top5"].values()), 0),
        "RecouvMax": fr(100 * max(e5["recouvrement_top5"].values()), 0),
        # Comptes obtenus avec les premières versions des critères (règle
        # locale pour les bandes, écart brut à la moyenne des voisines), sur
        # la même carte, avant leur révision d'octobre. Gardés ici pour que
        # le dossier puisse comparer.
        "BandesAvant": fr(1335),
        "VoisinageAvant": fr(79),
        "BandesApres": fr(sum(1 for o in a.O.table if o["type"] == "Bande fine")),
        "VoisinageApres": fr(int(((a.S.proba >= 0.9) & (a.S.type_principal == "Écart au voisinage")).sum())),
    }
    noms = {"Trou": ("Trou", "zones_isolees"), "Bande": ("Bande", "bandes_fines"), "Coupure": ("Coupure", "bords_rectilignes"), "Rupture": ("Rupture", "transitions_brutales")}
    for defaut, (nom, crit) in noms.items():
        v = e2[defaut]
        c[f"Inj{nom}Det"] = fr(v["detectes"])
        c[f"Inj{nom}N"] = fr(v["n"])
        c[f"Inj{nom}Type"] = fr(v["bien_types"])
        c[f"Abl{nom}Avec"] = fr(abl["aucun"][defaut], 1)
        c[f"Abl{nom}Sans"] = fr(abl[crit][defaut], 1)
    return c


def ecrire_chiffres(c: dict):
    CONTENU.mkdir(exist_ok=True)
    web = {k: v.replace("\\,", "\u202f") for k, v in c.items()}
    (CONTENU / "chiffres.json").write_text(json.dumps(web, ensure_ascii=False), encoding="utf-8")
    lignes = ["% Fichier généré par outils/construire.py à partir des expériences. Ne pas modifier à la main."]
    lignes += [f"\\newcommand{{\\{k}}}{{{v}}}" for k, v in c.items()]
    (DOSSIER / "chiffres.tex").write_text("\n".join(lignes) + "\n", encoding="utf-8")


def tables(exp, a):
    T = DOSSIER / "tables"
    T.mkdir(exist_ok=True)
    # fichiers utilisés
    fichiers = [(REFERENCE, "référence de toutes les expériences")]
    for r in exp.get("e7", []):
        fichiers.append((r["fichier"].replace(".gpkg", ""), "comparaison"))
    lignes = ["\\begin{tabularx}{\\linewidth}{@{}Xl@{}}", "\\toprule", "Fichier & Usage \\\\", "\\midrule"]
    lignes += [f"\\texttt{{{f.replace('_', '\\_')}}} & {u} \\\\" for f, u in fichiers]
    lignes += ["\\bottomrule", "\\end{tabularx}"]
    (T / "fichiers.tex").write_text("\n".join(lignes), encoding="utf-8")
    # maillage
    lignes = ["\\begin{tabular}{@{}rrrrr@{}}", "\\toprule", "Pas (m) & Mailles & Pixels par maille & Objets rares captés & Mailles signalées \\\\", "\\midrule"]
    for l in exp["e4"]:
        lignes.append(f"{fr(l['pas'], 0)} & {fr(l['mailles'])} & {fr(l['px_par_maille'], 0)} & {fr(100 * l['capture_top50'], 0)}~\\% & {fr(100 * l['part_signalee'], 1)}~\\% \\\\")
    lignes += ["\\bottomrule", "\\end{tabular}"]
    (T / "maillage.tex").write_text("\n".join(lignes), encoding="utf-8")
    # injection
    lignes = ["\\begin{tabular}{@{}llrrrr@{}}", "\\toprule", "Défaut & Type attendu & Signalés & Bien typés & Objet trouvé & Rang médian \\\\", "\\midrule"]
    for d, v in exp["e2"].items():
        lignes.append(f"{d} & {v['type']} & {v['detectes']}/{v['n']} & {v['bien_types']}/{v['n']} & {v['objet_trouve']}/{v['n']} & {fr(v['rang_median_pct'], 2)}~\\% \\\\")
    lignes += ["\\bottomrule", "\\end{tabular}"]
    (T / "injection.tex").write_text("\n".join(lignes), encoding="utf-8")
    # ablation
    lib = {"aucun": "aucun (version complète)", "transitions_brutales": "transitions brutales", "densite_frontieres": "densité de frontières", "micro_zones": "micro-zones", "zones_isolees": "zones isolées", "bandes_fines": "bandes fines", "bords_rectilignes": "bords rectilignes", "ecart_voisinage": "écart au voisinage"}
    lignes = ["\\begin{tabular}{@{}lrrrrr@{}}", "\\toprule", "Critère retiré & Trou & Bande & Coupure & Rupture & Haut du classement \\\\", "\\midrule"]
    for l in exp["e6"]:
        r = l["rang_median_pct"]
        lignes.append(f"{lib[l['retire']]} & {fr(r['Trou'], 1)} & {fr(r['Bande'], 1)} & {fr(r['Coupure'], 1)} & {fr(r['Rupture'], 1)} & {fr(100 * l['jaccard_top1'], 0)}~\\% \\\\")
    lignes += ["\\bottomrule", "\\end{tabular}"]
    (T / "ablation.tex").write_text("\n".join(lignes), encoding="utf-8")
    # comparaison croisée
    e7 = exp.get("e7", [])
    if e7:
        ordre = ["Discontinuité rectiligne", "Zone isolée", "Bande fine", "Transition brutale"]
        corps = [
            "Une anomalie peut venir du terrain ou du calcul. Si elle vient du terrain (une falaise, un ravin), les autres opérateurs, qui simulent la même géographie, devraient montrer la même configuration au même endroit. Si elle vient de la chaîne de calcul de ZEOP, elle devrait lui être propre, et persister d'un trimestre à l'autre tant que cette chaîne ne change pas. Pour chaque objet d'anomalie de ZEOP, on cherche la même configuration de pixels dans les autres cartes, rastérisées sur la même grille ; un objet est retrouvé si au moins 80~\\% de ses pixels (ou de sa frontière) sont identiques.",
            "",
            "\\begin{table}[htbp]\\centering\\small",
            "\\caption{Part des objets d'anomalie de ZEOP (4G, 2026 T2) retrouvés à l'identique dans les autres cartes.}",
            "\\begin{tabular}{@{}l" + "r" * len(ordre) + "@{}}",
            "\\toprule",
            "Carte de référence & " + " & ".join(["Rectiligne", "Zone isolée", "Bande fine", "Transition"]) + " \\\\",
            "\\midrule",
        ]
        for r in e7:
            at = r["attributs"]
            nom = f"{at.get('operateur_commercial', '?')} {at.get('techno', '')}, {at.get('date', '')}"
            vals = []
            for t in ordre:
                pt = r["par_type"].get(t, {"objets": 0, "retrouves": 0})
                vals.append(f"{fr(100 * pt['retrouves'] / max(pt['objets'], 1), 0)}~\\%")
            corps.append(f"{nom} & " + " & ".join(vals) + " \\\\")
        corps += ["\\bottomrule", "\\end{tabular}", "\\end{table}", "", "\\begin{figure}[htbp]\\centering", "\\includegraphics[width=0.92\\linewidth]{e7_croise}", "\\caption{Part des objets d'anomalie de ZEOP retrouvés dans chaque carte de référence.}", "\\end{figure}", "", "\\input{tables/croise_commentaire}"]
        (T / "croise.tex").write_text("\n".join(corps), encoding="utf-8")
        if not (T / "croise_commentaire.tex").exists():
            (T / "croise_commentaire.tex").write_text("", encoding="utf-8")
    else:
        (T / "croise.tex").write_text("Cette comparaison se fait avec les cartes des autres opérateurs et des trimestres précédents, données à la commande \\texttt{python -m carto\\_anomalies.experiences} par l'option \\texttt{-{}-references}. Sur le serveur, elle est refaite à chaque recalcul avec les cartes de La Réunion qu'il a téléchargées.", encoding="utf-8")
    # exemples réels
    noms = {"Discontinuité rectiligne": "discontinuite", "Zone isolée": "zone", "Bande fine": "bande", "Transition brutale": "transition"}
    for t, cle in noms.items():
        ex = [e for e in exp.get("e8", []) if e["type"] == t][:1]
        if not ex:
            (T / f"exemple_{cle}.tex").write_text("", encoding="utf-8")
            continue
        e = ex[0]
        lien = f"https://www.geoportail.gouv.fr/carte?c={e['lon']:.5f},{e['lat']:.5f}&z=17&l0=ORTHOIMAGERY.ORTHOPHOTOS::GEOPORTAIL:OGC:WMTS(1)&permalink=yes"
        texte = e["texte"].replace("%", "\\%").replace("²", "\\textsuperscript{2}")
        lat = f"{abs(e['lat']):.4f}".replace(".", ",")
        lon = f"{e['lon']:.4f}".replace(".", ",")
        lien_tex = lien.replace("&", "\\&").replace("%", "\\%")
        corps = [
            "\\paragraph{Exemple réel.} " + texte,
            "",
            "\\begin{figure}[htbp]\\centering",
            f"\\includegraphics[width=0.46\\linewidth]{{{e['fichier']}}}",
            f"\\caption{{{t}, 4G de ZEOP, 2026 T2, vers {lat}°\\,S {lon}°\\,E. Pixels de 10~m, objet surligné, contour de la maille en noir. Orthophoto du même lieu : \\href{{{lien_tex}}}{{Géoportail}}.}}",
            "\\end{figure}",
            f"%OUTIL:/outil?carte={REFERENCE}.gpkg&maille={e['maille']}",
        ]
        (T / f"exemple_{cle}.tex").write_text("\n".join(corps), encoding="utf-8")


def carte_accueil(a):
    """Carte de La Réunion pour la page d'accueil : la couverture déclarée et
    les mailles au-dessus du seuil, directement depuis l'analyse."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.collections import PolyCollection

    from carto_anomalies.rendu import coloriser

    pas = 3
    L = a.L[::pas, ::pas]
    rgba = coloriser(L).astype(float) / 255
    g = a.grille
    fig, ax = plt.subplots(figsize=(7, 6.4))
    ax.imshow(rgba, extent=(g.x0, g.x0 + g.W * g.res, g.y1 - g.H * g.res, g.y1), interpolation="nearest")
    sel = np.flatnonzero(a.S.proba >= 0.9)
    som = a.maillage.sommets(a.R.ids[sel])
    ax.add_collection(PolyCollection(som[:, :6, :], facecolors="#b8202e", edgecolors="#5e0b25", linewidths=0.3, alpha=0.9))
    ax.set_axis_off()
    ax.set_aspect("equal")
    fig.savefig(STATIQUE / "figures" / "carte_reunion.png", dpi=160, bbox_inches="tight", pad_inches=0, transparent=True)
    plt.close(fig)


COULEURS_TYPES = {
    "Discontinuité rectiligne": "#141414",
    "Zone isolée": "#c41e5a",
    "Bande fine": "#e8aa14",
    "Transition brutale": "#d6602d",
    "Morcellement": "#7846a0",
    "Écart au voisinage": "#2f7fb5",
    "Atypie combinée": "#8a8f8c",
}


def _matplotlib_plex():
    """Matplotlib avec les polices du site (IBM Plex)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    for f in (PAQUET / "polices").glob("*.ttf"):
        font_manager.fontManager.addfont(str(f))
    plt.rcParams.update({"font.family": "IBM Plex Sans", "font.size": 9, "axes.edgecolor": "#6f7a7c", "axes.labelcolor": "#1f2a2c",
                         "xtick.color": "#6f7a7c", "ytick.color": "#6f7a7c", "axes.spines.top": False, "axes.spines.right": False,
                         "figure.dpi": 160, "savefig.bbox": "tight", "legend.frameon": False})
    return plt


def figures_analyse(a):
    """Figures tirées de l'analyse de référence, refaites à chaque calcul :
    la carte des mailles signalées par type, et le score avec la répartition
    des types."""
    import numpy as np
    from matplotlib.collections import PolyCollection

    from carto_anomalies.rendu import coloriser

    plt = _matplotlib_plex()
    F = DOSSIER / "figures"
    seuil = 0.9
    sig = np.flatnonzero(a.proba >= seuil)
    types = a.S.type_principal.astype(str)
    # 1. carte des mailles signalées par type
    pas = 3
    rgba = coloriser(a.L[::pas, ::pas]).astype(float) / 255
    rgba[..., 3] *= 0.55
    g = a.grille
    fig, ax = plt.subplots(figsize=(7.2, 6.4))
    ax.imshow(rgba, extent=(g.x0, g.x0 + g.W * g.res, g.y1 - g.H * g.res, g.y1), interpolation="nearest")
    som = a.maillage.sommets(a.R.ids[sig])
    for t, c in COULEURS_TYPES.items():
        k = types[sig] == t
        if k.any():
            ax.add_collection(PolyCollection(som[k][:, :6, :], facecolors=c, edgecolors="white", linewidths=0.4))
            ax.plot([], [], "h", color=c, ms=8, label=f"{t} ({int(k.sum())})")
    ax.legend(loc="lower left", fontsize=8, handletextpad=0.3, borderaxespad=0.2)
    ax.set_axis_off()
    ax.set_aspect("equal")
    fig.savefig(F / "carte_objets.png", dpi=170)
    plt.close(fig)
    # 2. score et types
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(9, 3.1), gridspec_kw={"width_ratios": [1.25, 1]})
    sc = a.proba[a.R.a_scorer]
    a1.hist(sc, bins=50, range=(0, 1), color="#68a09c", edgecolor="white", linewidth=0.3)
    a1.set_yscale("log")
    a1.axvline(seuil, color="#b8202e", lw=1.2, ls="--")
    a1.text(seuil - 0.01, a1.get_ylim()[1] * 0.5, f"seuil {seuil:.1f}".replace(".", ","), color="#b8202e", ha="right", fontsize=8)
    a1.set_xlabel("score des mailles comparées")
    a1.xaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"{v:.1f}".replace(".", ",")))
    a1.set_ylabel("nombre de mailles (échelle log)")
    noms = [t for t in COULEURS_TYPES if (types[sig] == t).any()]
    n = [int((types[sig] == t).sum()) for t in noms]
    a2.barh(noms[::-1], n[::-1], color=[COULEURS_TYPES[t] for t in noms][::-1])
    for y, v in enumerate(n[::-1]):
        a2.text(v + max(n) * 0.02, y, str(v), va="center", fontsize=8, color="#1f2a2c")
    a2.set_xlabel(f"mailles signalées ({len(sig)})")
    a2.spines["left"].set_visible(False)
    a2.tick_params(axis="y", length=0)
    fig.tight_layout()
    fig.savefig(F / "score_types.png", dpi=170)
    plt.close(fig)


def photos():
    """Copie les photos fournies (dossier donnees_arcep) sous leur nom standard."""
    sources = [RACINE / "donnees", RACINE / "donnees" / "photos"]
    dest = DOSSIER / "photos"
    dest.mkdir(exist_ok=True)
    web = STATIQUE / "photos"
    web.mkdir(exist_ok=True)
    for nom, (_, motifs) in PHOTOS.items():
        for s in sources:
            for f in s.glob("*") if s.exists() else []:
                if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and any(m.lower() in f.name.lower() for m in motifs):
                    shutil.copy(f, dest / nom)
                    # version allégée pour le site
                    try:
                        from PIL import Image

                        im = Image.open(f).convert("RGB")
                        im.thumbnail((1600, 1600))
                        im.save(web / nom, quality=85)
                    except Exception:
                        shutil.copy(f, web / nom)


# ---------------------------------------------------------------------------
# 2. PDF
# ---------------------------------------------------------------------------


def compiler_pdf():
    def run(*cmd):
        r = subprocess.run(cmd, cwd=DOSSIER, capture_output=True, text=True)
        return r

    for etape in (("xelatex", "-interaction=nonstopmode", "dossier.tex"), ("bibtex", "dossier"), ("xelatex", "-interaction=nonstopmode", "dossier.tex"), ("xelatex", "-interaction=nonstopmode", "dossier.tex")):
        run(*etape)
    log = (DOSSIER / "dossier.log").read_text(errors="ignore")
    erreurs = [l for l in log.splitlines() if l.startswith("!")]
    if erreurs:
        print("Erreurs LaTeX :", *erreurs[:10], sep="\n  ")
    #     shutil.copy(DOSSIER / "dossier.pdf", STATIQUE / "dossier.pdf")
    print("PDF :", (DOSSIER / "dossier.pdf").stat().st_size // 1024, "ko")


# ---------------------------------------------------------------------------
# 3. HTML
# ---------------------------------------------------------------------------


def _deplier_inputs(texte: str) -> str:
    def rempl(m):
        f = DOSSIER / (m.group(1) + ("" if m.group(1).endswith(".tex") else ".tex"))
        return _deplier_inputs(f.read_text(encoding="utf-8")) if f.exists() else ""

    return re.sub(r"\\input\{([^}]+)\}", rempl, texte)


def _photo_html(m):
    nom, page, legende, credit = m.groups()
    nettoyer = lambda t: re.sub(r"\\emph\{([^}]*)\}", r"<em>\1</em>", t.replace("~", "\u00a0"))  # noqa: E731
    legende, credit = nettoyer(legende), nettoyer(credit)
    local = STATIQUE / "photos" / nom
    src = f"/static/photos/{nom}" if local.exists() else PHOTOS[nom][0]
    return f"PHOTO{len(_PHOTOS_HTML)}PHOTO", _PHOTOS_HTML.append(
        f'<figure class="photo"><img src="{src}" alt="" loading="lazy"><figcaption>{legende} <span class="credit">Crédit : {credit}. <a href="{page}" target="_blank" rel="noopener">Source</a></span></figcaption></figure>'
    )


_PHOTOS_HTML: list[str] = []


def section_html(nom: str, macros: str) -> str:
    src = (DOSSIER / "sections" / f"{nom}.tex").read_text(encoding="utf-8")
    src = _deplier_inputs(src)
    # pandoc lit mieux un tabular simple qu'un tabularx à colonnes personnalisées.
    src = re.sub(r"\\begin\{tabularx\}\{\\linewidth\}\{((?:[^{}]|\{[^{}]*\})*)\}", lambda m: "\\begin{tabular}{" + re.sub("[XY]", "l", m.group(1).replace("@{}", "")) + "}", src)
    src = src.replace("\\end{tabularx}", "\\end{tabular}")
    # Renvois : vers les autres pages sur le site.
    for lab, cible in LIENS_SECTIONS.items():
        page = cible.split("#")[0]
        fichier = {"guide": "outil"}.get(page, page)
        texte = "l'onglet correspondant" if fichier == nom else "la page " + dict(PAGES)[fichier].lower()
        src = re.sub(r"(?:la )?section~\\ref\{" + re.escape(lab) + r"\}", lambda m, c=cible, t=texte: "\\href{/" + c + "}{" + t + "}", src)
    src = re.sub(r"^%OUTIL:(\S+)$", lambda m: "\\href{" + m.group(1).replace("&", "\\&") + "}{Ouvrir cet exemple dans l'outil}", src, flags=re.M)
    src = re.sub(r"\s*\(figure~\\ref\{[^}]+\}\)", "", src)
    src = re.sub(r"figure~\\ref\{[^}]+\}", "la figure ci-dessous", src)
    # Photos : remplacées par un repère, réinjectées en HTML après pandoc.
    def photo(m):
        repere, _ = _photo_html(m)
        return "\n\n" + repere + "\n\n"

    src = re.sub(r"\\photo\{([^}]*)\}\{([^}]*)\}\{((?:[^{}]|\{[^{}]*\})*)\}\{([^}]*)\}", photo, src)
    entree = macros + "\n" + src
    r = subprocess.run(
        ["pandoc", "-f", "latex", "-t", "html5", "--katex", "--citeproc", f"--bibliography={DOSSIER / 'references.bib'}", "-M", "lang=fr-FR", "-M", "link-citations=true", "-M", "reference-section-title=Références de la page"],
        input=entree,
        capture_output=True,
        text=True,
    )
    if r.returncode:
        raise RuntimeError(r.stderr)
    html = r.stdout
    for i, h in enumerate(_PHOTOS_HTML):
        html = re.sub(rf"<p>PHOTO{i}PHOTO</p>", h, html)
    # Figures : PNG servis par le site.
    html = re.sub(r'src="([a-z0-9_]+)"', r'src="/static/figures/\1.png"', html)
    html = re.sub(r'src="([a-z0-9_]+\.(?:png|jpg))"', r'src="/static/figures/\1"', html)
    html = re.sub(r'<img src="/static/figures/([^"]+)"', r'<img loading="lazy" src="/static/figures/\1"', html)
    return html


def auteurs_repetes(html: str) -> str:
    """Le style de citation remplace un auteur répété par « ——— ». On remet
    le nom, plus lisible, en le reprenant de l'entrée précédente."""
    entrees = re.split(r'(<div id="ref-[^"]+" class="csl-entry"[^>]*>\n?)', html)
    precedent = ""
    for k in range(2, len(entrees), 2):
        texte = entrees[k]
        if texte.startswith("———"):
            entrees[k] = precedent + texte[3:]
        else:
            m = re.match(r"(.+?)\. (?=\d{4})", texte, flags=re.S)
            precedent = m.group(1) if m else precedent
    return "".join(entrees)


def decouper(html: str, titre: str) -> dict:
    """Une page = intro + un onglet par sous-section (h2)."""
    html = re.sub(r"<h1[^>]*>.*?</h1>", "", html, count=1, flags=re.S)
    html = auteurs_repetes(html)
    refs = ""
    m = re.search(r'<div id="refs".*', html, flags=re.S)
    if m:
        refs = m.group(0)
        html = html[: m.start()]
        refs = re.sub(r"<h1[^>]*>.*?</h1>", "", refs, flags=re.S)
    morceaux = re.split(r'<h2 id="([^"]*)"[^>]*>(.*?)</h2>', html, flags=re.S)
    intro = morceaux[0]
    onglets = []
    for i in range(1, len(morceaux), 3):
        onglets.append({"id": morceaux[i], "titre": re.sub("<[^>]+>", "", morceaux[i + 1]).strip(), "html": morceaux[i + 2]})
    return {"titre": titre, "intro": intro, "onglets": onglets, "references": refs}


def pages_html():
    CONTENU.mkdir(exist_ok=True)
    macros = (DOSSIER / "chiffres.tex").read_text(encoding="utf-8")
    for nom, titre in PAGES:
        page = decouper(section_html(nom, macros), titre)
        (CONTENU / f"{nom}.json").write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
        print(f"page {nom} : {len(page['onglets'])} onglets")
    # Bibliographie complète.
    r = subprocess.run(
        ["pandoc", "-f", "latex", "-t", "html5", "--citeproc", f"--bibliography={DOSSIER / 'references.bib'}", "-M", "lang=fr-FR"],
        input="\\nocite{*}",
        capture_output=True,
        text=True,
    )
    (CONTENU / "references.json").write_text(json.dumps({"html": auteurs_repetes(r.stdout)}, ensure_ascii=False), encoding="utf-8")
    (STATIQUE / "figures").mkdir(exist_ok=True)
    for f in [*(DOSSIER / "figures").glob("*.png"), *(DOSSIER / "figures").glob("*.jpg")]:
        shutil.copy(f, STATIQUE / "figures" / f.name)


# ---------------------------------------------------------------------------
# 4. guide du code
# ---------------------------------------------------------------------------


def source_de(module: str, nom: str) -> tuple[str, int]:
    """Texte exact d'une fonction ou d'une classe, et sa première ligne."""
    chemin = PAQUET / f"{module}.py"
    texte = chemin.read_text(encoding="utf-8")
    arbre = ast.parse(texte)
    for n in ast.walk(arbre):
        if isinstance(n, ast.FunctionDef | ast.ClassDef) and n.name == nom:
            debut = (n.decorator_list[0].lineno if n.decorator_list else n.lineno) - 1
            lignes = texte.splitlines()[debut : n.end_lineno]
            return "\n".join(lignes), debut + 1
    raise KeyError(f"{module}.{nom} introuvable")


def guide_code():
    src = (RACINE / "outils" / "guide_code.md").read_text(encoding="utf-8")

    def code(m):
        module, nom = m.group(1), m.group(2)
        texte, ligne = source_de(module, nom)
        return f"\n<div class=\"code-ref\">carto_anomalies/{module}.py, ligne {ligne}</div>\n\n```python\n{texte}\n```\n"

    src = re.sub(r"^::: code ([a-z_]+)\.([A-Za-z_]+)\s*$", code, src, flags=re.M)
    # Dernier onglet : le code source complet, fichier par fichier, dans
    # l'ordre du calcul. Chaque fichier se déplie d'un clic.
    ordre = ["lecture", "rasterisation", "maillage", "descripteurs", "scoring", "objets", "justification", "contexte", "explication",
             "pipeline", "national", "precalcul", "presets", "rendu", "fonds", "rapport", "sites", "comparaison", "controle", "experiences",
             "estimation", "app"]
    morceaux = ["\n## Code source complet\n", "Tout le code Python de l'outil, fichier par fichier, dans l'ordre du calcul. Cliquez sur un fichier pour le déplier.\n"]
    for m in ordre:
        f = PAQUET / f"{m}.py"
        if not f.exists():
            continue
        code_ = f.read_text(encoding="utf-8")
        doc = ast.get_docstring(ast.parse(code_)) or ""
        resume = doc.strip().split("\n\n")[0].replace("\n", " ") if doc else ""
        morceaux.append(f'\n<details class="source"><summary><code>carto_anomalies/{m}.py</code>, {len(code_.splitlines())} lignes. {resume}</summary>\n\n```python\n{code_}\n```\n\n</details>\n')
    src += "\n".join(morceaux)
    r = subprocess.run(["pandoc", "-f", "markdown", "-t", "html5", "--katex", "--highlight-style=pygments"], input=src, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr)
    page = decouper("<h1>x</h1>" + r.stdout, "Le code")
    (CONTENU / "code.json").write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
    print(f"guide du code : {len(page['onglets'])} onglets")


def main():
    # --textes : seulement les pages du site et le guide du code, à partir des
    # sections LaTeX et du chiffres.tex existant (sans les cartes ni le calcul).
    if "--textes" in sys.argv:
        if "--sans-pdf" not in sys.argv:
            compiler_pdf()
        pages_html()
        guide_code()
        return
    exp, a = charger()
    c = chiffres(exp, a)
    ecrire_chiffres(c)
    tables(exp, a)
    (STATIQUE / "figures").mkdir(parents=True, exist_ok=True)
    carte_accueil(a)
    figures_analyse(a)
    photos()
    if "--sans-pdf" not in sys.argv:
        compiler_pdf()
    pages_html()
    guide_code()


if __name__ == "__main__":
    main()
