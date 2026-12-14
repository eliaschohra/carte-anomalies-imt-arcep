"""Images produites pour l'interface.

Deux choses :
1. l'image de couverture reprojetée en Web Mercator, posée sur le fond de
   carte. Les données sont en UTM ou en Lambert-93, alors que les fonds de
   carte web sont en Web Mercator (EPSG:3857). Poser l'image sans la
   reprojeter décale les bords de plusieurs centaines de mètres (on l'a vu sur
   La Réunion, la convergence des méridiens y est d'environ 0,5 degré). On
   reprojette donc pixel par pixel, au plus proche voisin pour ne pas
   inventer de niveaux intermédiaires ;
2. la vignette d'une maille, à la résolution native, avec les pixels en cause
   surlignés. C'est la preuve visuelle qui accompagne le score.
"""

from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer

from .descripteurs import BIT_BANDE, BIT_BRUTAL, BIT_ENCLAVE, BIT_MICRO, BIT_RECTILIGNE
from .maillage import Maillage
from .rasterisation import Grille

# Couleurs des niveaux (RGBA). Une seule teinte bleu-vert, de plus en plus
# foncée avec la qualité, pour que l'oeil lise un ordre et pas des catégories.
COULEURS_NIVEAUX = np.array(
    [
        [214, 208, 196, 150],  # 0 pas de couverture (intérieur)
        [190, 217, 211, 200],  # 1 couverture limitée
        [104, 160, 156, 215],  # 2 bonne couverture
        [32, 96, 104, 225],  # 3 très bonne couverture
    ],
    dtype=np.uint8,
)

# Surlignage dans les vignettes, du moins au plus prioritaire.
SURLIGNAGE = [
    (BIT_MICRO, (120, 70, 160)),
    (BIT_BRUTAL, (214, 96, 45)),
    (BIT_BANDE, (232, 170, 20)),
    (BIT_ENCLAVE, (196, 30, 90)),
    (BIT_RECTILIGNE, (20, 20, 20)),
]


def coloriser(L: np.ndarray) -> np.ndarray:
    rgba = np.zeros(L.shape + (4,), dtype=np.uint8)
    ok = L <= 3
    rgba[ok] = COULEURS_NIVEAUX[L[ok]]
    return rgba


def png(rgba: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, "PNG", optimize=False, compress_level=6)
    return buf.getvalue()


def image_mercator(L: np.ndarray, grille: Grille, crs, cote_max: int = 4096):
    """Reprojette le raster des niveaux en Web Mercator.

    Renvoie (octets PNG, coins [lon, lat] dans l'ordre haut-gauche,
    haut-droit, bas-droit, bas-gauche) au format attendu par MapLibre.
    """
    vers_merc = Transformer.from_crs(crs, 3857, always_xy=True)
    depuis_merc = Transformer.from_crs(3857, crs, always_xy=True)
    vers_geo = Transformer.from_crs(3857, 4326, always_xy=True)

    # Emprise en Mercator : on échantillonne le pourtour, les bords d'un
    # rectangle UTM ne sont pas droits une fois projetés.
    minx, miny, maxx, maxy = grille.emprise
    t = np.linspace(0, 1, 50)
    bx = np.concatenate([minx + t * (maxx - minx), np.full(50, maxx), maxx - t * (maxx - minx), np.full(50, minx)])
    by = np.concatenate([np.full(50, miny), miny + t * (maxy - miny), np.full(50, maxy), maxy - t * (maxy - miny)])
    mx, my = vers_merc.transform(bx, by)
    mx0, mx1, my0, my1 = mx.min(), mx.max(), my.min(), my.max()

    # Taille de sortie : on garde à peu près le nombre de pixels d'origine,
    # plafonné pour que le navigateur suive.
    larg_m, haut_m = mx1 - mx0, my1 - my0
    pas = max(larg_m, haut_m) / min(cote_max, max(grille.W, grille.H) * 1.05)
    W = max(1, int(np.ceil(larg_m / pas)))
    H = max(1, int(np.ceil(haut_m / pas)))

    sortie = np.full((H, W), 255, dtype=np.uint8)
    xs = mx0 + (np.arange(W) + 0.5) * pas
    for r0 in range(0, H, 256):
        r1 = min(r0 + 256, H)
        ys = my1 - (np.arange(r0, r1) + 0.5) * pas
        X, Y = np.meshgrid(xs, ys)
        sx, sy = depuis_merc.transform(X.ravel(), Y.ravel())
        c = np.floor((np.asarray(sx) - grille.x0) / grille.res).astype(np.int64)
        r = np.floor((grille.y1 - np.asarray(sy)) / grille.res).astype(np.int64)
        ok = (c >= 0) & (c < grille.W) & (r >= 0) & (r < grille.H)
        bloc = np.full(len(c), 255, dtype=np.uint8)
        bloc[ok] = L[r[ok], c[ok]]
        sortie[r0:r1] = bloc.reshape(r1 - r0, W)

    lon0, lat1 = vers_geo.transform(mx0, my1)
    lon1, lat0 = vers_geo.transform(mx0 + W * pas, my1 - H * pas)
    coins = [[lon0, lat1], [lon1, lat1], [lon1, lat0], [lon0, lat0]]
    return png(coloriser(sortie)), coins


def caler_sur_source(X: np.ndarray, Y: np.ndarray, depuis_merc: Transformer, g: dict):
    """Ramène chaque point (Web Mercator) au centre du pixel d'origine qui le
    contient, puis le passe dans le système de la carte.

    Notre grille de calcul fait 10 m et reste droite dans le système de la
    carte. Le pixel de l'opérateur, lui, peut être plus gros et posé sur une
    autre grille (en métropole : environ 2 secondes d'arc en longitude et en
    latitude, soit à peu près 43 x 62 m). Recopié sur nos 10 m, il devient un
    escalier irrégulier : de près, on voyait des « pixels » de toutes les
    tailles. En allant lire la couleur au centre de chaque pixel d'origine,
    chacun redevient un rectangle net, tous de la même taille."""
    if g.get("systeme") == "geo":
        R = 6378137.0
        lon = np.degrees(X / R) * 3600.0
        lat = np.degrees(2.0 * np.arctan(np.exp(Y / R)) - np.pi / 2) * 3600.0
        lon = g["x0"] + (np.floor((lon - g["x0"]) / g["pas_x"]) + 0.5) * g["pas_x"]
        lat = g["y0"] + (np.floor((lat - g["y0"]) / g["pas_y"]) + 0.5) * g["pas_y"]
        X = np.radians(lon / 3600.0) * R
        Y = R * np.log(np.tan(np.pi / 4 + np.radians(lat / 3600.0) / 2))
        return depuis_merc.transform(X, Y)
    sx, sy = depuis_merc.transform(X, Y)
    sx = g["x0"] + (np.floor((np.asarray(sx) - g["x0"]) / g["pas_x"]) + 0.5) * g["pas_x"]
    sy = g["y0"] + (np.floor((np.asarray(sy) - g["y0"]) / g["pas_y"]) + 0.5) * g["pas_y"]
    return sx, sy


def tuile(L: np.ndarray, grille: Grille, depuis_merc: Transformer, z: int, x: int, y: int, taille: int = 256, masque: int = 15, source: dict | None = None) -> bytes | None:
    """Tuile XYZ (Web Mercator) de la couverture, au plus proche voisin.

    Au lieu d'une seule grande image reprojetée, forcément sous-échantillonnée
    sur une carte entière, on sert la couverture en tuiles calculées à la
    demande : à chaque niveau de zoom, chaque pixel d'écran va chercher le
    pixel de 10 m qui le contient. Les objets d'anomalie, dessinés en
    vecteur, tombent alors exactement sur les pixels à tous les zooms.
    """
    R = 6378137.0
    cote = 2 * np.pi * R / 2**z
    mx0 = -np.pi * R + x * cote
    my1 = np.pi * R - y * cote
    t = (np.arange(taille) + 0.5) * cote / taille
    X, Y = np.meshgrid(mx0 + t, my1 - t)
    if source:
        sx, sy = caler_sur_source(X.ravel(), Y.ravel(), depuis_merc, source)
    else:
        sx, sy = depuis_merc.transform(X.ravel(), Y.ravel())
    c = np.floor((np.asarray(sx) - grille.x0) / grille.res).astype(np.int64)
    r = np.floor((grille.y1 - np.asarray(sy)) / grille.res).astype(np.int64)
    ok = (c >= 0) & (c < grille.W) & (r >= 0) & (r < grille.H)
    if not ok.any():
        return None
    v = np.full(len(c), 255, dtype=np.uint8)
    v[ok] = L[r[ok], c[ok]]
    # Masque des niveaux affichés (bit k pour le niveau k) : on peut ne
    # regarder que la très bonne couverture, ou que la couverture limitée.
    if masque != 15:
        for k in range(4):
            if not masque & (1 << k):
                v[v == k] = 255
    rgba = coloriser(v.reshape(taille, taille))
    return png(rgba)


def vignette(L: np.ndarray, drapeaux: np.ndarray, grille: Grille, maillage: Maillage, cell: int, cote: int = 420, surligner: int = 0xFF) -> bytes:
    """Vue rapprochée d'une maille, pixels en cause surlignés."""
    hexa = maillage.sommets(np.array([cell]))[0]
    marge = maillage.rayon * 0.45
    x0, x1 = hexa[:, 0].min() - marge, hexa[:, 0].max() + marge
    y0, y1 = hexa[:, 1].min() - marge, hexa[:, 1].max() + marge
    c0 = int(np.clip(np.floor((x0 - grille.x0) / grille.res), 0, grille.W))
    c1 = int(np.clip(np.ceil((x1 - grille.x0) / grille.res), 0, grille.W))
    r0 = int(np.clip(np.floor((grille.y1 - y1) / grille.res), 0, grille.H))
    r1 = int(np.clip(np.ceil((grille.y1 - y0) / grille.res), 0, grille.H))
    sous = L[r0:r1, c0:c1]
    rgba = coloriser(sous)
    rgba[sous > 3] = (246, 245, 242, 255)  # extérieur en blanc cassé
    rgba[..., 3] = 255
    d = drapeaux[r0:r1, c0:c1]
    for bit, couleur in SURLIGNAGE:
        if surligner & bit:
            rgba[(d & bit) > 0, :3] = couleur
    h, w = sous.shape
    echelle = max(1, int(cote / max(h, w, 1)))
    img = Image.fromarray(rgba, "RGBA").resize((w * echelle, h * echelle), Image.NEAREST)
    trace = ImageDraw.Draw(img)
    pts = [((x - grille.x0) / grille.res - c0, (grille.y1 - y) / grille.res - r0) for x, y in hexa]
    trace.line([(px * echelle, py * echelle) for px, py in pts], fill=(30, 30, 30, 255), width=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
