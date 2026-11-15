"""Rapport PDF des anomalies, pour le tuteur et pour l'Arcep.

L'outil web sert à chercher ; le rapport sert à montrer ce qu'on a trouvé,
sans ordinateur ni connexion. Pour chaque maille signalée, du plus suspect
au moins suspect, on met côte à côte :

1. la couverture déclarée au pixel près, les pixels en cause en orange,
   entourés et légendés avec le type et la mesure principale ;
2. la photographie aérienne de l'IGN sur la même emprise ;
3. le relief, ombré et avec ses courbes de niveau, calculé à partir des
   altitudes du RGE ALTI de l'IGN ;

puis deux courts paragraphes : ce qu'on voit (les mesures) et ce qu'on en
pense (notre interprétation, prudente, et ce qu'il faudrait vérifier).

Le document est écrit en LaTeX et compilé avec xelatex, comme le dossier
technique. Si le serveur n'a pas accès à Internet, la photo et le relief sont
remplacés par un cadre gris : le reste du rapport est produit quand même.
"""

from __future__ import annotations

import io
import json
import re
import math
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer

from .descripteurs import BIT_BANDE, BIT_BRUTAL, BIT_ENCLAVE, BIT_MICRO, BIT_RECTILIGNE
from .rendu import coloriser

ORANGE = (240, 120, 20)
ENCRE = (31, 42, 44)
AGENT = "carto-anomalies (projet IMT Atlantique pour l'Arcep)"
BITS_TYPE = {
    "Discontinuité rectiligne": BIT_RECTILIGNE,
    "Zone isolée": BIT_ENCLAVE,
    "Bande fine": BIT_BANDE,
    "Transition brutale": BIT_BRUTAL,
    "Morcellement": BIT_MICRO,
}

# Ce qu'on en pense, type par type, quand le terrain n'explique rien.
INTERPRETATION = {
    "Discontinuité rectiligne": "Rien sur le terrain ne trace une ligne droite de cette longueur, ni le relief ni le bâti. On pense à une limite de tuile ou de fenêtre de calcul dans la chaîne de simulation de l'opérateur ; la position des antennes publiée par l'ANFR permettrait de le confirmer.",
    "Zone isolée": "Si la photo ne montre ni bâtiment ni relief marqué, rien n'explique qu'un signal disparaisse (ou apparaisse) sur une si petite surface. On pense à un artefact de calcul ; c'est le cas à vérifier en priorité sur le terrain.",
    "Bande fine": "Une lanière aussi étroite et aussi régulière ne ressemble pas à de la propagation radio. On pense à la trace d'un découpage ou d'une fusion entre deux calculs légèrement décalés, comme les « sliver polygons » des superpositions de couches en SIG.",
    "Transition brutale": "Le signal passe d'un niveau à un niveau éloigné sans palier intermédiaire. Derrière une falaise, ça peut arriver ; en terrain dégagé, on pense plutôt à une frontière entre deux zones calculées séparément.",
    "Morcellement": "La frontière est mitée de petits confettis très contrastés. En ville ou en montagne, c'est attendu ; ailleurs, on pense à du bruit de calcul, qu'un filtre majoritaire aurait dû lisser.",
    "Écart au voisinage": "La maille tranche seule sur un voisinage homogène. Ce n'est pas une preuve d'erreur, mais c'est exactement ce qu'un contrôleur regarderait en premier.",
    "Atypie combinée": "Aucun critère n'est extrême à lui seul ; c'est la combinaison qui est rare parmi toutes les mailles. À regarder si la photo ne montre rien de particulier.",
}


# --------------------------------------------------------------------------
# Images
# --------------------------------------------------------------------------


POLICES = Path(__file__).resolve().parent / "polices"


def _police(taille: int, gras: bool = False):
    f = POLICES / ("PlexSans-SemiBold.ttf" if gras else "PlexSans-Regular.ttf")
    if f.exists():
        return ImageFont.truetype(str(f), taille)
    try:
        import matplotlib

        chemin = Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf"
        return ImageFont.truetype(str(chemin), taille)
    except Exception:
        return ImageFont.load_default()


def _fenetre(a, i: int):
    """Emprise carrée autour de la maille, en pixels du raster et en mètres."""
    g = a.grille
    hexa = a.maillage.sommets(a.R.ids[[i]])[0]
    marge = a.maillage.rayon * 0.5
    cx, cy = hexa[:, 0].mean(), hexa[:, 1].mean()
    demi = max(hexa[:, 0].max() - hexa[:, 0].min(), hexa[:, 1].max() - hexa[:, 1].min()) / 2 + marge
    x0, x1, y0, y1 = cx - demi, cx + demi, cy - demi, cy + demi
    c0 = int(np.clip(np.floor((x0 - g.x0) / g.res), 0, g.W))
    c1 = int(np.clip(np.ceil((x1 - g.x0) / g.res), 0, g.W))
    r0 = int(np.clip(np.floor((g.y1 - y1) / g.res), 0, g.H))
    r1 = int(np.clip(np.ceil((g.y1 - y0) / g.res), 0, g.H))
    # Emprise exacte de la découpe, en coordonnées de la carte.
    return (r0, r1, c0, c1), (g.x0 + c0 * g.res, g.y1 - r1 * g.res, g.x0 + c1 * g.res, g.y1 - r0 * g.res), hexa


def image_pixels(a, i: int, d: dict, cote: int = 600) -> Image.Image:
    """Couverture au pixel près, pixels en cause en orange, entourés et
    légendés."""
    if getattr(a, "L", None) is None and hasattr(a, "vue_locale"):
        a, i = a.vue_locale(i)  # carte nationale : les pixels sont dans la tuile de la maille
    g = a.grille
    (r0, r1, c0, c1), _, hexa = _fenetre(a, i)
    sous = a.L[r0:r1, c0:c1]
    rgba = coloriser(sous)
    rgba[sous > 3] = (246, 245, 242, 255)
    rgba[..., 3] = 255
    # Pixels en cause : ceux des types qui pèsent dans le score, à
    # l'intérieur de la maille seulement.
    bits = d.get("surligner", 0) or BITS_TYPE.get(d.get("type"), 0)
    for o in d.get("objets", []):
        bits |= BITS_TYPE.get(o["type"], 0)
    h, w = sous.shape
    X = g.x0 + (np.arange(c0, c1) + 0.5) * g.res
    Y = g.y1 - (np.arange(r0, r1) + 0.5) * g.res
    XX, YY = np.meshgrid(X, Y)
    dedans = a.maillage.indice(XX, YY) == a.R.ids[i]
    cause = ((a.R.drapeaux[r0:r1, c0:c1] & bits) > 0) & dedans
    rgba[cause, :3] = ORANGE
    k = max(1, cote // max(h, w, 1))
    img = Image.fromarray(rgba, "RGBA").convert("RGB").resize((w * k, h * k), Image.NEAREST)
    dr = ImageDraw.Draw(img)
    pts = [((x - g.x0) / g.res - c0, (g.y1 - y) / g.res - r0) for x, y in hexa]
    dr.line([(px * k, py * k) for px, py in pts], fill=ENCRE, width=2)
    if cause.any():
        rr, cc = np.nonzero(cause)
        pad = 4
        box = [(cc.min() - pad) * k, (rr.min() - pad) * k, (cc.max() + 1 + pad) * k, (rr.max() + 1 + pad) * k]
        dr.ellipse(box, outline=(200, 40, 30), width=3)
        etiquette = d.get("etiquette") or d.get("type", "")
        f = _police(max(16, img.width // 26))
        tb = dr.textbbox((0, 0), etiquette, font=f)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        lx = int(min(max(box[0], 4), img.width - tw - 12))
        ly = int(box[1] - th - 14 if box[1] - th - 14 > 4 else min(box[3] + 6, img.height - th - 12))
        dr.rectangle([lx - 4, ly - 3, lx + tw + 6, ly + th + 7], fill=(255, 255, 255), outline=(200, 40, 30))
        dr.text((lx, ly), etiquette, fill=(120, 20, 15), font=f)
    return img


def _cadre_vide(texte: str, cote: int = 600) -> Image.Image:
    img = Image.new("RGB", (cote, cote), (236, 236, 232))
    dr = ImageDraw.Draw(img)
    f = _police(18)
    tb = dr.textbbox((0, 0), texte, font=f)
    dr.text(((cote - tb[2]) / 2, (cote - tb[3]) / 2), texte, fill=(110, 110, 110), font=f)
    return img


class Reseau:
    """Accès aux services IGN. Le service de photographies aériennes renvoie
    de temps en temps une erreur passagère (on l'a constaté : une requête sur
    quatre environ, à l'identique), donc on réessaie plusieurs fois avec une
    pause croissante, et on vérifie que la réponse est bien une image ou des
    altitudes avant de l'accepter."""

    def __init__(self, essais: int = 5):
        self.essais = essais

    def lire(self, url: str, corps: dict | None = None, attendu: str = "image") -> bytes | None:
        for k in range(self.essais):
            try:
                if corps is None:
                    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
                else:
                    req = urllib.request.Request(url, data=json.dumps(corps).encode(), headers={"User-Agent": AGENT, "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    octets = r.read()
                    type_ = r.headers.get("Content-Type", "")
                if attendu == "image" and type_.startswith("image/"):
                    return octets
                if attendu == "json" and b"elevations" in octets[:200]:
                    return octets
            except Exception:
                pass
            time.sleep(1.0 + 1.5 * k)
        return None


def url_photo(a, i: int, cote: int = 600) -> str:
    _, (x0, y0, x1, y1), _ = _fenetre(a, i)
    tr = Transformer.from_crs(a.jeu.crs, 3857, always_xy=True)
    mx, my = tr.transform([x0, x1, x0, x1], [y0, y0, y1, y1])
    return (
        "https://data.geopf.fr/wms-r/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS=ORTHOIMAGERY.ORTHOPHOTOS&STYLES="
        f"&CRS=EPSG:3857&BBOX={min(mx):.2f},{min(my):.2f},{max(mx):.2f},{max(my):.2f}&WIDTH={cote}&HEIGHT={cote}&FORMAT=image/jpeg"
    )


def corps_relief(a, i: int, n: int = 60) -> dict:
    from .contexte import RESSOURCE_ALTI

    _, (x0, y0, x1, y1), _ = _fenetre(a, i)
    X, Y = np.meshgrid(np.linspace(x0, x1, n), np.linspace(y1, y0, n))
    lon, lat = Transformer.from_crs(a.jeu.crs, 4326, always_xy=True).transform(X.ravel(), Y.ravel())
    return {"lon": "|".join(f"{v:.6f}" for v in lon), "lat": "|".join(f"{v:.6f}" for v in lat), "resource": RESSOURCE_ALTI, "delimiter": "|", "zonly": "true"}


def image_photo(a, i: int, reseau: Reseau, octets: bytes | None = None) -> Image.Image | None:
    """Photographie aérienne IGN sur l'emprise, ou None si on n'a pas pu
    l'obtenir."""
    octets = octets or reseau.lire(url_photo(a, i))
    if not octets:
        return None
    try:
        return Image.open(io.BytesIO(octets)).convert("RGB")
    except Exception:
        return None


N_RELIEF = 70  # grille de 70 x 70 altitudes, soit moins de 5 000 points : une seule requête


def image_relief(a, i: int, reseau: Reseau, octets: bytes | None = None, n: int = N_RELIEF, cote: int = 600):
    """Relief de l'emprise à partir des altitudes RGE ALTI de l'IGN : ombrage
    (soleil au nord-ouest, à 45 degrés) et courbes de niveau. Une grille de
    70 x 70 points sur environ 1,3 km donne un point tous les 20 m environ,
    assez pour voir une crête, un talweg ou une falaise à l'échelle d'une
    maille. Renvoie (image, (altitude min, altitude max)), ou (None, None)
    si le service n'a pas répondu."""
    from .contexte import ALTI

    if octets is None:
        octets = reseau.lire(ALTI, corps_relief(a, i, n), attendu="json")
        time.sleep(0.25)  # 5 requêtes par seconde au plus
    if not octets:
        return None, None
    try:
        z = np.asarray(json.loads(octets)["elevations"], dtype=np.float64).reshape(n, n)
    except Exception:
        return None, None
    z[z <= -9999] = np.nan
    if np.isnan(z).all():
        return _cadre_vide("Mer : pas de relief"), None
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LightSource

    _, (x0, y0, x1, y1), _ = _fenetre(a, i)
    pas = (x1 - x0) / (n - 1)
    zf = np.where(np.isnan(z), np.nanmin(z), z)
    ombre = LightSource(azdeg=315, altdeg=45).hillshade(zf, vert_exag=1.5, dx=pas, dy=pas)
    fig = plt.figure(figsize=(6, 6), dpi=cote / 6)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.imshow(ombre, cmap="gray", vmin=0, vmax=1, extent=(0, 1, 0, 1), interpolation="bicubic")
    amplitude = np.nanmax(z) - np.nanmin(z)
    equi = next((e for e in (2, 5, 10, 20, 25, 50, 100, 200) if amplitude / e <= 14), 250)
    niveaux = np.arange(np.floor(np.nanmin(z) / equi) * equi, np.nanmax(z) + equi, equi)
    if len(niveaux) > 1:
        cs = ax.contour(np.linspace(0, 1, n), np.linspace(1, 0, n), z, levels=niveaux, colors="#7a4a1c", linewidths=0.7, alpha=0.85)
        ax.clabel(cs, cs.levels[:: max(1, len(cs.levels) // 5)], fontsize=8, fmt="%d m", inline=True)
    ax.text(0.02, 0.02, f"courbes tous les {equi} m", transform=ax.transAxes, fontsize=9, color="#5a3510", bbox=dict(facecolor="white", alpha=0.75, edgecolor="none", pad=2))
    ax.set_axis_off()
    tampon = io.BytesIO()
    fig.savefig(tampon, format="png")
    plt.close(fig)
    return Image.open(io.BytesIO(tampon.getvalue())).convert("RGB"), (float(np.nanmin(z)), float(np.nanmax(z)))


def apercu_general(a, numeros: dict, cote: int = 1400) -> Image.Image:
    """Toute la zone analysée : la couverture, les mailles signalées en
    rouge (en vert si le terrain les explique), et les mailles détaillées
    dans le rapport cerclées d'orange avec leur numéro."""
    g, L = a.grille, a.L
    if L is None:  # carte nationale : aperçu à 100 m
        g, L = a.grille_apercu, a.apercu
    k = max(1, int(math.ceil(max(g.W, g.H) / cote)))
    rgba = coloriser(L[::k, ::k])
    rgba[L[::k, ::k] > 3] = (250, 250, 248, 255)
    rgba[..., 3] = 255
    img = Image.fromarray(rgba, "RGBA").convert("RGB")
    dr = ImageDraw.Draw(img)
    cause = a._explic()[0]
    sig = np.flatnonzero(a.S.proba >= a.params.seuil)
    cx, cy = a.maillage.centres(a.R.ids[sig])
    for j, x, y in zip(sig, cx, cy, strict=True):
        px, py = (x - g.x0) / g.res / k, (g.y1 - y) / g.res / k
        couleur = (46, 139, 87) if cause[j] else (184, 32, 46)
        dr.ellipse([px - 4, py - 4, px + 4, py + 4], fill=couleur, outline=(255, 255, 255))
    f = _police(max(18, img.width // 55), gras=True)
    r = max(7, img.width // 150)
    for j, x, y in zip(sig, cx, cy, strict=True):
        if j not in numeros:
            continue
        px, py = (x - g.x0) / g.res / k, (g.y1 - y) / g.res / k
        dr.ellipse([px - r, py - r, px + r, py + r], outline=(224, 122, 44), width=max(3, r // 3))
        dr.text((px + r + 2, py - r - 6), str(numeros[j]), fill=(20, 20, 20), font=f, stroke_width=3, stroke_fill=(255, 255, 255))
    return img


# --------------------------------------------------------------------------
# LaTeX
# --------------------------------------------------------------------------


def tex(s) -> str:
    """Échappe un texte pour LaTeX."""
    s = str(s)
    for a, b in (("\\", "\\textbackslash{}"), ("&", "\\&"), ("%", "\\%"), ("$", "\\$"), ("#", "\\#"), ("_", "\\_"), ("{", "\\{"), ("}", "\\}"), ("~", "\\textasciitilde{}"), ("^", "\\textasciicircum{}")):
        s = s.replace(a, b)
    return s.replace(" ", "\\,")


def _gps(v: float) -> str:
    return f"{v:.5f}".replace(".", ",").replace("-", "$-$")


def _n(v, d=0) -> str:
    return f"{v:,.{d}f}".replace(",", "\\,").replace(".", ",")


def _etiquette(d: dict) -> str:
    memes = [o for o in d.get("objets", []) if o["type"] == d.get("type")]
    o = (memes or [None])[0]
    if o:
        if o["type"] == "Discontinuité rectiligne":
            return f"{o['type']}, {o['longueur_m']:.0f} m"
        if o["type"] == "Bande fine":
            return f"{o['type']}, {o['longueur_m']:.0f} m sur {o['largeur_m']:.0f} m"
        if o["type"] == "Zone isolée":
            return f"{o['type']}, {o['surface_m2']:.0f} m²"
        if o["type"] == "Transition brutale":
            return f"{o['type']}, {o.get('longueur_m', 0):.0f} m"
    return d.get("type", "")


def _pense(d: dict) -> str:
    morceaux = []
    if d.get("explication"):
        morceaux.append(d["explication"])
        morceaux.append("On la laisse dans le rapport, avec un score baissé, pour que l'équipe métier puisse confirmer d'un coup d'oeil.")
    else:
        morceaux.append(INTERPRETATION.get(d.get("type"), ""))
    refs = []
    for o in d.get("objets", [])[:1]:
        refs = o.get("references") or []
    if refs:
        presents = [r["operateur"] + " " + r["date"][:7] for r in refs if r.get("present")]
        absents = [r["operateur"] + " " + r["date"][:7] for r in refs if not r.get("present")]
        if presents:
            morceaux.append(f"Le même objet se retrouve dans {', '.join(presents)}, ce qui oriente plutôt vers une cause commune (terrain, ou outil partagé).")
        elif absents:
            morceaux.append(f"On ne le retrouve dans aucune des cartes comparées ({', '.join(absents)}), ce qui oriente vers un défaut propre à cette carte.")
    return " ".join(m for m in morceaux if m)


def generer(a, n: int = 30, inclure_explicables: bool = True, progression=None, url_outil: str | None = None, format: str = "latex", images: dict | None = None) -> bytes:
    """Rapport des n mailles les plus suspectes.

    format « latex » : archive .zip avec rapport.tex et ses images, à
    compiler avec XeLaTeX (sur Overleaf : Menu, Compiler, XeLaTeX).
    format « pdf » : le même rapport, compilé sur le serveur.
    images : photos et altitudes déjà téléchargées, par maille
    ({i: {"photo": octets, "relief": octets}}), sinon on les demande à l'IGN.

    Les trois images de chaque anomalie sont obligatoires : si l'IGN ne
    répond pas pour l'une d'elles malgré plusieurs essais, on s'arrête avec
    un message plutôt que de produire un rapport à trous."""
    if format == "pdf" and shutil.which("xelatex") is None:
        raise RuntimeError("xelatex n'est pas installé sur cette machine : demandez le rapport au format LaTeX, ou générez-le sur le serveur.")
    images = images or {}
    cause = a._explic()[0]
    cl = a.classement()
    choix = [int(i) for i in cl if a.S.proba[i] >= a.params.seuil and (inclure_explicables or not cause[i])][:n]
    numeros = {i: k + 1 for k, i in enumerate(choix)}
    reseau = Reseau()
    r = a.resume()
    attr = a.jeu.attributs or {}
    titre_carte = ", ".join(str(v) for v in (attr.get("operateur_commercial"), attr.get("techno"), attr.get("date")) if v) or a.jeu.chemin.name
    with tempfile.TemporaryDirectory() as dossier:
        racine = Path(dossier)
        D = racine / "images"
        D.mkdir()
        shutil.copytree(POLICES, racine / "polices")
        apercu_general(a, numeros).save(D / "apercu.png")
        blocs = []
        manquantes = []
        for k, i in enumerate(choix):
            if progression:
                progression(f"Anomalie {k + 1} sur {len(choix)}", 0.05 + 0.85 * k / max(len(choix), 1))
            d = a.detail(i)
            d["etiquette"] = _etiquette(d)
            image_pixels(a, i, d).save(D / f"a{k}_pixels.png")
            deja = images.get(i, {})
            photo = image_photo(a, i, reseau, deja.get("photo"))
            rel, zz = image_relief(a, i, reseau, octets=deja.get("relief"))
            if photo is None or rel is None:
                manquantes.append(f"n° {k + 1} (maille {i} : {'photo' if photo is None else ''}{' et ' if photo is None and rel is None else ''}{'relief' if rel is None else ''})")
                continue
            photo.save(D / f"a{k}_photo.jpg", quality=88)
            rel.save(D / f"a{k}_relief.png")
            lon, lat = d["centre"]
            # On décrit d'abord ce qui correspond au type de la maille : les
            # objets de ce type, sinon la phrase du critère qui pèse le plus.
            memes = [o["texte"] for o in d.get("objets", []) if o["type"] == d["type"]][:2]
            if len(memes) == 2:  # le second objet : sa première phrase suffit
                memes[1] = "Une deuxième, ici : " + memes[1].split(". ")[0][0].lower() + memes[1].split(". ")[0][1:] + "."
            crit = [c["texte"] for c in d["criteres"] if not c["contexte"]][:1]
            vu = memes or crit
            autres = [o for o in d.get("objets", []) if o["type"] != d["type"]]
            if autres and len(vu) < 2:
                vu.append(f"On trouve aussi dans la maille : {autres[0]['texte'][0].lower()}{autres[0]['texte'][1:]}")
            ctx = d.get("contexte")
            terrain = []
            if ctx:
                terrain.append(f"{_n(100 * ctx['part_bati'])}~\\% de surface bâtie ({_n(ctx['n_batiments'])} bâtiments)")
                if ctx.get("denivele") is not None:
                    terrain.append(f"{_n(ctx['denivele'])}~m de dénivelé dans la maille")
            elif zz:
                terrain.append(f"altitudes de {_n(zz[0])} à {_n(zz[1])}~m sur l'emprise")
            lien = f"{url_outil}?carte={a.jeu.chemin.name}&maille={i}" if url_outil else None
            couleur = "explicable" if d.get("cause") else "suspect"
            mesure = tex(re.sub(r"(\d)\.(\d)", r"\1,\2", " ".join(vu))) + (f" Sur le terrain : {', '.join(terrain)}." if terrain else "")
            score = f"\\textcolor{{{couleur}}}{{\\textbf{{score {_n(d['p'], 2)}}}}}" + (" (explicable)" if d.get("cause") else "")
            blocs.append(
                "\n".join(
                    [
                        f"\\anomalie{{a{k}}}{{{k + 1}}}{{{tex(d['type'])}}}"
                        f"{{maille {_n(i)}\\quad rang {_n(d['rang'])}\\quad {score}\\quad GPS {_gps(lat)} ; {_gps(lon)}"
                        + (f"\\quad \\href{{{tex(lien)}}}{{ouvrir dans l'outil}}" if lien else "") + "}",
                        f"{{a{k}}}",
                        f"{{{mesure}}}",
                        f"{{{tex(_pense(d))}}}",
                    ]
                )
            )
        if manquantes:
            raise RuntimeError(
                "Le rapport n'a pas été produit : l'IGN n'a pas renvoyé toutes les images, malgré plusieurs essais, pour "
                + ", ".join(manquantes[:6]) + (" et d'autres" if len(manquantes) > 6 else "")
                + ". Relancez-le dans quelques minutes."
            )
        if progression:
            progression("Mise en page", 0.92)
        lignes_types = "\n".join(f"{tex(t)} & {v['n']} & {v['explicables']} & {_n(100 * v['part'], 2)}~\\% \\\\" for t, v in r["parts"]["par_type"].items())
        reglages = []
        for k, v in (getattr(a.params, "seuils", None) or {}).items():
            reglages.append(f"seuil {tex(k)} = {_n(v, 1)}")
        for k, v in (r.get("poids") or {}).items():
            reglages.append(f"poids {tex(k)} = {_n(v, 1)}")
        for k, v in (r.get("poids_modeles") or {}).items():
            reglages.append(f"poids du détecteur {tex(k)} = {_n(v, 1)}")
        lignes_som = []
        for k, i in enumerate(choix):
            lignes_som.append(f"{numeros[i]} & \\hyperref[a{k}]{{{tex(a.S.type_principal[i])}}} & {_n(i)} & {_n(a.proba[i], 2)} & {'oui' if cause[i] else 'non'} & \\pageref{{a{k}}} \\\\")
        sommaire = "\n".join(lignes_som)
        mois = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
        dc = attr.get("date") or ""
        date_carte = f"{int(dc[8:10])} {mois[int(dc[5:7]) - 1]} {dc[:4]}" if re.match(r"\d{4}-\d{2}-\d{2}", dc) else tex(dc)
        auj = time.localtime()
        src = TEMPLATE.format(
            carte=tex(" ".join(str(v) for v in (attr.get("operateur_commercial"), attr.get("techno")) if v) or a.jeu.chemin.name),
            date_carte=date_carte,
            fichier=tex(a.jeu.chemin.name),
            date=f"{auj.tm_mday} {mois[auj.tm_mon - 1]} {auj.tm_year}",
            n_mailles=_n(r["n_mailles"]),
            pas=_n(r["pas"]),
            forme="hexagonales" if getattr(a.params, "forme", "hexagone") == "hexagone" else "carrées",
            n_comparees=_n(r["n_comparees"]),
            seuil=_n(a.params.seuil, 2),
            n_anomalies=_n(r["n_anomalies"]),
            n_explicables=_n(r["n_explicables"]),
            part=_n(100 * r["parts"]["part_signalee"], 1),
            lignes_types=lignes_types or "aucune & & & \\\\",
            reglages=tex("Réglages modifiés : " + " ; ".join(reglages) + ".") if reglages else "Réglages par défaut.",
            contexte="Terrain (bâti BD TOPO, relief RGE ALTI) pris en compte : les mailles explicables sont en vert." if r.get("contexte") else "Terrain non pris en compte pour cette analyse.",
            n_rapport=len(choix),
            sommaire=sommaire or "& & & & & \\\\",
            blocs="\n\n".join(blocs),
            res=_n(a.grille.res),
        )
        (racine / "rapport.tex").write_text(src, encoding="utf-8")
        if format == "latex":
            import zipfile

            (racine / "LISEZMOI.txt").write_text(
                "Rapport d'anomalies au format LaTeX.\n\n"
                "Compiler avec XeLaTeX (deux fois, pour le sommaire et les numéros de page) :\n"
                "    xelatex rapport.tex\n\n"
                "Sur Overleaf : importer l'archive .zip telle quelle, puis Menu > Compiler > XeLaTeX.\n"
                "Les images sont dans le dossier images/ : pour chaque anomalie, la couverture au pixel près\n"
                "(aN_pixels.png), la photographie aérienne IGN (aN_photo.jpg) et le relief ombré (aN_relief.png).\n"
                "Les polices IBM Plex sont dans polices/ (licence SIL Open Font).\n",
                encoding="utf-8",
            )
            tampon = io.BytesIO()
            with zipfile.ZipFile(tampon, "w", zipfile.ZIP_DEFLATED) as z:
                for f in sorted(racine.rglob("*")):
                    if f.is_file():
                        z.write(f, f"rapport_anomalies/{f.relative_to(racine).as_posix()}")
            if progression:
                progression("Rapport prêt", 1.0)
            return tampon.getvalue()
        for _ in range(2):
            subprocess.run(["xelatex", "-interaction=nonstopmode", "rapport.tex"], cwd=racine, capture_output=True, timeout=600)
        pdf = racine / "rapport.pdf"
        if not pdf.exists():
            log = (racine / "rapport.log").read_text(errors="ignore") if (racine / "rapport.log").exists() else ""
            erreurs = [l for l in log.splitlines() if l.startswith("!")][:3]
            raise RuntimeError("La compilation du rapport a échoué : " + " ".join(erreurs))
        if progression:
            progression("Rapport prêt", 1.0)
        return pdf.read_bytes()


TEMPLATE = r"""\documentclass[11pt,a4paper]{{article}}
\usepackage{{fontspec}}
\usepackage[french]{{babel}}
\setmainfont{{PlexSerif}}[Path=polices/, Extension=.ttf, UprightFont=*-Regular, ItalicFont=*-Italic, BoldFont=*-SemiBold, Scale=0.94]
\setsansfont{{PlexSans}}[Path=polices/, Extension=.ttf, UprightFont=*-Regular, ItalicFont=*-Italic, BoldFont=*-SemiBold]
\usepackage[a4paper,margin=1.9cm,top=1.7cm,bottom=2cm]{{geometry}}
\usepackage{{graphicx}}
\graphicspath{{{{images/}}}}
\usepackage{{booktabs}}
\usepackage{{longtable}}
\usepackage{{needspace}}
\usepackage{{xcolor}}
\usepackage[hidelinks]{{hyperref}}
\definecolor{{petrole}}{{HTML}}{{206068}}
\definecolor{{encre}}{{HTML}}{{1F2A2C}}
\definecolor{{gris}}{{HTML}}{{6F7A7C}}
\definecolor{{suspect}}{{HTML}}{{B8202E}}
\definecolor{{explicable}}{{HTML}}{{2E8B57}}
\color{{encre}}
\setlength{{\parindent}}{{0pt}}
\setlength{{\parskip}}{{4pt}}
\setlength{{\LTleft}}{{0pt}}
\pagestyle{{plain}}
\makeatletter
\renewcommand{{\@oddfoot}}{{\hfil{{\sffamily\scriptsize\color{{gris}}\thepage}}\hfil}}
\let\@evenfoot\@oddfoot
\makeatother
% Une anomalie : en-tête, trois vues de la même emprise, ce qu'on mesure, la piste.
\newcommand{{\vue}}[2]{{\begin{{minipage}}[t]{{0.325\linewidth}}\centering\includegraphics[width=\linewidth]{{#1}}\\[1pt]{{\sffamily\scriptsize\color{{gris}}#2}}\end{{minipage}}}}
\newcommand{{\anomalie}}[7]{{%
\par\Needspace{{0.42\textheight}}\vspace{{8pt}}\phantomsection\label{{#1}}%
{{\sffamily\normalsize\bfseries\color{{petrole}}#2.\ #3}}\par\vspace{{1pt}}
{{\sffamily\footnotesize\color{{gris}}#4}}\par\vspace{{4pt}}
\noindent\vue{{#5_pixels.png}}{{Couverture déclarée, pixels de {res}~m}}\hfill\vue{{#5_photo.jpg}}{{Photo aérienne IGN}}\hfill\vue{{#5_relief.png}}{{Relief, RGE ALTI}}\par\vspace{{4pt}}
{{\small #6\par}}\vspace{{2pt}}
{{\small\color{{gris}}{{\sffamily\bfseries À vérifier.}} #7\par}}\vspace{{8pt}}}}
\begin{{document}}

{{\sffamily\small\color{{gris}}Rapport d'anomalies\hfill produit le {date}}}\par\vspace{{6pt}}
{{\sffamily\Large\bfseries {carte}, fin du trimestre au {date_carte}}}\par\vspace{{2pt}}
{{\sffamily\footnotesize\color{{gris}}{fichier}}}\par\vspace{{10pt}}

\textbf{{{n_anomalies} mailles signalées}} (score d'au moins {seuil}) sur {n_comparees} mailles {forme} de {pas}~m comparées, soit {part}~\% de la zone ; {n_explicables} sont explicables par le terrain. {contexte} {reglages} Les {n_rapport} plus suspectes sont détaillées ci-après, deux par page : pour chacune, la couverture au pixel près avec les pixels en cause en orange, la photo aérienne et le relief au même endroit, ce qu'on mesure et la piste à vérifier.

\vspace{{4pt}}
\begin{{center}}
\includegraphics[width=\linewidth,height=0.5\textheight,keepaspectratio]{{apercu.png}}\\[3pt]
{{\sffamily\scriptsize\color{{gris}}Points rouges : mailles signalées (vertes si explicables). Cerclées et numérotées : les mailles détaillées.}}
\end{{center}}

\vspace{{2pt}}
\begin{{center}}\sffamily\footnotesize
\begin{{tabular}}{{@{{}}lrrr@{{}}}}
\toprule
Type & Signalées & Explicables & Part de la zone \\
\midrule
{lignes_types}
\bottomrule
\end{{tabular}}
\end{{center}}
\clearpage

{{\sffamily\normalsize\bfseries\color{{petrole}}Sommaire}}\par\vspace{{2pt}}
{{\sffamily\footnotesize
\begin{{longtable}}{{@{{}}rlrrcr@{{}}}}
\toprule
N° & Type & Maille & Score & Explicable & Page \\
\midrule
\endhead
{sommaire}
\bottomrule
\end{{longtable}}}}
\clearpage

{blocs}

\end{{document}}
"""
