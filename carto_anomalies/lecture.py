"""Lecture des fichiers de couverture publiés par l'Arcep.

Les fichiers .gpkg de l'Arcep contiennent en général une ligne par niveau de
couverture (TBC, BC, CL), chaque ligne étant un MultiPolygon qui regroupe des
dizaines de milliers de morceaux. Pour La Réunion (ZEOP 4G) on a 3 lignes mais
environ 78 000 polygones une fois éclatés.

En regardant les coordonnées, on s'est rendu compte que les contours sont des
escaliers de 10 m : presque tous les segments sont horizontaux ou verticaux et
font un multiple de 10 m. Les polygones sont donc très probablement issus d'un
raster de 10 m vectorisé par l'opérateur ou par l'Arcep. C'est ce constat qui
oriente toute la suite : on repasse en raster pour calculer les descripteurs,
ce qui est à la fois plus rapide et plus fidèle à la donnée d'origine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyogrio
import shapely
from pyproj import CRS, Transformer

# Codage des niveaux dans le raster. On garde un ordre croissant de qualité,
# ce qui permet de mesurer un "saut" entre deux niveaux par une simple
# différence (|3 - 0| = 3 veut dire très bonne couverture contre rien).
NIVEAUX = {"CL": 1, "BC": 2, "TBC": 3}
NOMS_NIVEAUX = {0: "Pas de couverture", 1: "Couverture limitée", 2: "Bonne couverture", 3: "Très bonne couverture"}


@dataclass
class JeuCouverture:
    """Un fichier chargé en mémoire, prêt à être découpé par sélection."""

    chemin: Path
    crs: CRS
    parts: np.ndarray  # polygones simples (shapely), un par morceau
    niveau: np.ndarray  # niveau 1..3 de chaque morceau
    binaire: bool  # True si le fichier n'a pas de niveaux (cas de la 5G)
    resolution_native: float  # pas de la grille de calcul (m), voir resolution_calcul
    attributs: dict = field(default_factory=dict)
    arbre: shapely.STRtree | None = None
    pixel_source: dict | None = None  # pixel de l'opérateur : côtés (m) et angle (°)

    @property
    def emprise(self) -> tuple[float, float, float, float]:
        return tuple(shapely.total_bounds(self.parts))

    def vers_wgs84(self) -> Transformer:
        return Transformer.from_crs(self.crs, 4326, always_xy=True)

    def depuis_wgs84(self) -> Transformer:
        return Transformer.from_crs(4326, self.crs, always_xy=True)

    def selection(self, zone: shapely.Geometry | None) -> np.ndarray:
        """Indices des morceaux dont la boîte englobante touche la zone.

        On ne fait volontairement aucune intersection géométrique exacte ici :
        la rastérisation se charge du découpage, et un vrai clip sur des
        centaines de milliers de polygones serait le poste le plus lent.
        """
        if zone is None:
            return np.arange(len(self.parts))
        return self.arbre.query(zone)


RES_CALCUL_MAX = 10.0  # m : la grille de calcul n'est jamais plus grossière
RES_CALCUL_MIN = 5.0  # m : ni plus fine (en dessous, aucune donnée Arcep n'a de sens)


def estimer_pixel_source(parts: np.ndarray, n_max: int = 3000) -> dict | None:
    """Retrouve le pixel du raster que l'opérateur a vectorisé.

    Les contours sont des escaliers : deux directions perpendiculaires, et des
    marches qui font un multiple du pixel. Sur La Réunion, ces directions sont
    les axes du système (UTM) et le pixel fait 10 m. En métropole ce n'est pas
    le cas : FREE publie un raster d'environ 42 x 61 m, posé sur une grille
    qui n'est pas celle du Lambert-93, si bien que ses escaliers sont tournés
    de quelques degrés (de -4° en Bretagne à +3° en Alsace).

    La première version ne regardait que les segments parfaitement
    horizontaux ou verticaux. En métropole il n'en reste presque pas (0,3 %),
    seulement des petits bouts dus aux découpages, et elle trouvait un « pixel »
    de 3 à 8 m qui n'existe pas. On cherche donc d'abord l'orientation
    dominante des segments (pondérée par leur longueur), puis la plus petite
    marche courante dans chacune des deux directions.

    Renvoie {escalier, pas_x, pas_y, angle, part} ou None si l'échantillon est
    trop petit. escalier=False : vrais polygones vectoriels, sans pixel.
    """
    ech = parts[: min(n_max, len(parts))]
    if len(ech) == 0:
        return None
    coords, idx = shapely.get_coordinates(shapely.get_exterior_ring(ech), return_index=True)
    d = np.diff(coords, axis=0)[idx[1:] == idx[:-1]]
    L = np.hypot(d[:, 0], d[:, 1])
    ok = L > 0.5
    d, L = d[ok], L[ok]
    if len(L) < 50:
        return None
    a180 = np.degrees(np.arctan2(d[:, 1], d[:, 0])) % 180.0
    h, _ = np.histogram(a180 % 90.0, bins=360, range=(0.0, 90.0), weights=L)
    h = h + np.roll(h, 1) + np.roll(h, -1)
    theta = (int(np.argmax(h)) + 0.5) * 0.25

    def ecart(a, cible):
        return np.abs((a - cible + 90.0) % 180.0 - 90.0)

    s1 = ecart(a180, theta) < 1.5
    s2 = ecart(a180, (theta + 90.0) % 180.0) < 1.5
    part = float((s1 | s2).mean())
    if part < 0.6 or s1.sum() < 20 or s2.sum() < 20:
        return {"escalier": False, "part": part}
    pas_1, pas_2 = float(np.quantile(L[s1], 0.15)), float(np.quantile(L[s2], 0.15))
    angle = theta if theta <= 45.0 else theta - 90.0
    if abs(angle) < 0.25:
        angle = 0.0
    # pas_x : marches proches de l'horizontale, pas_y : proches de la verticale.
    pas_x, pas_y = (pas_1, pas_2) if theta <= 45.0 else (pas_2, pas_1)
    return {"escalier": True, "pas_x": round(pas_x, 1), "pas_y": round(pas_y, 1), "angle": round(angle, 1), "part": round(part, 3)}


def _phase(v: np.ndarray, pas: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pour chaque pas candidat : concentration des coordonnées sur une grille
    de ce pas (1 = toutes sur la grille) et décalage de la grille."""
    E = np.exp(2j * np.pi * v[None, :] / pas[:, None]).mean(axis=1)
    return np.abs(E), (np.angle(E) / (2 * np.pi)) * pas


def _caler_pas(v: np.ndarray, approx: float) -> tuple[float, float, float]:
    """Pas exact, concentration et origine d'une grille dont on connaît le
    pas à quelques pour cent près (quantile des marches)."""
    pas = np.linspace(approx * 0.94, approx * 1.06, 481)
    c, o = _phase(v, pas)
    i = int(np.argmax(c))
    # Deuxième passe, cent fois plus fine : sur des points éloignés (toute
    # la France), un pas juste au dix-millième près ne suffit pas.
    pas = np.linspace(pas[i] * (1 - 3e-4), pas[i] * (1 + 3e-4), 601)
    c, o = _phase(v, pas)
    i = int(np.argmax(c))
    return float(pas[i]), float(c[i]), float(o[i] % pas[i])


def estimer_grille_source(parts: np.ndarray, crs, n_max: int = 1500) -> dict | None:
    """Grille exacte du raster de l'opérateur : pas, origine, et système dans
    lequel elle est droite. Sert à l'affichage, pour dessiner chaque pixel
    d'origine comme un rectangle propre au lieu de l'escalier qu'il laisse
    sur notre grille de calcul de 10 m.

    - La Réunion : grille de 10 m droite en UTM (« projet ») ;
    - métropole : les escaliers ne sont droits ni en Lambert-93 ni en mètres,
      mais ils le sont exactement en longitude et latitude. Le raster de
      l'opérateur est une grille géographique d'environ 2 secondes d'arc
      (« geo »), soit environ 43 x 62 m au sol en France : des pixels
      rectangles, plus hauts que larges, et c'est la donnée elle-même.
    """
    if len(parts) == 0:
        return None
    # Échantillon réparti sur toute la carte (pas seulement ses premiers
    # morceaux) : plus les points sont éloignés, plus le pas est précis.
    ech = parts[np.linspace(0, len(parts) - 1, min(n_max, len(parts))).astype(int)]
    xy, idx = shapely.get_coordinates(shapely.get_rings(ech), return_index=True)
    if len(xy) < 200:
        return None
    if len(xy) > 30000:
        garde = np.random.default_rng(0).choice(len(xy), 30000, replace=False)
        garde.sort()
    else:
        garde = np.arange(len(xy))

    def essai(X, Y, systeme):
        d = np.diff(np.column_stack([X, Y]), axis=0)[idx[1:] == idx[:-1]]
        lg = np.hypot(d[:, 0], d[:, 1])
        ok = lg > 0
        d, lg = d[ok], lg[ok]
        if len(lg) < 50:
            return None
        hor = np.abs(d[:, 1]) <= 0.02 * lg
        ver = np.abs(d[:, 0]) <= 0.02 * lg
        if (hor | ver).mean() < 0.5 or hor.sum() < 20 or ver.sum() < 20:
            return None
        px, cx, ox = _caler_pas(X[garde], float(np.quantile(np.abs(d[hor, 0]), 0.15)))
        py, cy, oy = _caler_pas(Y[garde], float(np.quantile(np.abs(d[ver, 1]), 0.15)))
        if min(cx, cy) < 0.4:
            return None
        return {"systeme": systeme, "pas_x": px, "pas_y": py, "x0": ox, "y0": oy, "qualite": round(min(cx, cy), 3)}

    g = essai(xy[:, 0], xy[:, 1], "projet")
    if g is not None:
        return g
    try:
        lon, lat = Transformer.from_crs(crs, 4326, always_xy=True).transform(xy[:, 0], xy[:, 1])
    except Exception:
        return None
    # En secondes d'arc, pour garder des nombres lisibles.
    g = essai(np.asarray(lon) * 3600.0, np.asarray(lat) * 3600.0, "geo")
    if g is not None:
        lat_m = float(np.radians(np.mean(lat)))
        g["cote_m"] = round(float(min(g["pas_x"] / 3600 * 111320 * np.cos(lat_m), g["pas_y"] / 3600 * 110574)), 1)
    return g


def cote_source_m(pixel: dict | None) -> float | None:
    """Plus petit côté du pixel d'origine, en mètres (None si inconnu)."""
    if not pixel or not pixel.get("escalier"):
        return None
    g = pixel.get("grille") or {}
    if g.get("systeme") == "geo" and g.get("cote_m"):
        return float(g["cote_m"])
    return float(min(pixel["pas_x"], pixel["pas_y"]))


def resolution_calcul(pixel: dict | None) -> float:
    """Pas de la grille de calcul, déduit du pixel d'origine.

    - escalier aligné sur les axes et pixel fin (La Réunion, 10 m) : on
      calcule au pixel d'origine, chaque pixel est recopié exactement ;
    - escalier tourné ou pixel plus gros (métropole, ~42 x 61 m tourné) :
      on calcule à 10 m. Une grille alignée sur le Lambert-93 ne peut pas
      reproduire exactement un pixel tourné ; à 10 m l'écart reste sous 5 m
      (un demi-pixel de calcul), soit moins d'un huitième du pixel d'origine ;
    - vrais polygones vectoriels : 10 m aussi.
    """
    if not pixel or not pixel.get("escalier"):
        return RES_CALCUL_MAX
    cote = min(pixel["pas_x"], pixel["pas_y"])
    if pixel["angle"] == 0.0 and cote <= RES_CALCUL_MAX + 0.5:
        return float(np.clip(round(cote, 1), RES_CALCUL_MIN, RES_CALCUL_MAX))
    return RES_CALCUL_MAX


def _estimer_resolution(parts: np.ndarray, n_max: int = 3000) -> float:
    """Pas de la grille de calcul (m). Gardé sous ce nom pour le reste du code."""
    return resolution_calcul(estimer_pixel_source(parts, n_max))


def lire_couverture(chemin: str | Path, progression=None, bbox=None) -> JeuCouverture:
    """Lit un GeoPackage Arcep et l'éclate en polygones simples.

    Avec bbox (minx, miny, maxx, maxy dans le système du fichier), on ne lit
    que les lignes qui touchent ce rectangle et on ne garde que les morceaux
    qui le touchent : c'est ce qui permet d'analyser une région d'une carte
    nationale sans charger toute la France en mémoire."""
    chemin = Path(chemin)
    if progression:
        progression("Lecture du fichier", 0.05)

    df = pyogrio.read_dataframe(chemin, bbox=tuple(bbox) if bbox is not None else None)
    if df.crs is None:
        raise ValueError("Le fichier n'a pas de système de coordonnées déclaré.")
    crs = CRS.from_user_input(df.crs)

    # On travaille toujours dans un CRS métrique. Les fichiers Arcep le sont
    # déjà (Lambert-93 pour la métropole, UTM pour l'outre-mer), mais on se
    # protège au cas où quelqu'un donnerait un fichier en degrés.
    if crs.is_geographic:
        crs_metrique = df.estimate_utm_crs()
        df = df.to_crs(crs_metrique)
        crs = CRS.from_user_input(crs_metrique)

    if progression:
        progression("Éclatement des multipolygones", 0.5)

    if "niveau" in df.columns:
        codes = df["niveau"].fillna("").astype(str).str.upper().map(NIVEAUX)
    else:
        codes = np.full(len(df), np.nan)
    binaire = bool(np.all(np.isnan(codes.to_numpy(dtype=float))))
    if binaire:
        # Fichier sans niveaux (5G par exemple) : tout ce qui est couvert est
        # rangé dans le niveau le plus haut, faute de mieux.
        codes = np.full(len(df), 3)
    codes = np.nan_to_num(np.asarray(codes, dtype=float), nan=1).astype(np.uint8)

    parts, idx = shapely.get_parts(np.asarray(df.geometry.values), return_index=True)
    # On ne garde que les polygones (un fichier mal formé peut contenir des
    # lignes ou des points perdus, qui n'ont pas de sens pour une couverture).
    garder = shapely.get_type_id(parts) == 3
    parts, idx = parts[garder], idx[garder]
    niveau = codes[idx]
    if bbox is not None and len(parts):
        b = shapely.bounds(parts)
        dedans = (b[:, 0] <= bbox[2]) & (b[:, 2] >= bbox[0]) & (b[:, 1] <= bbox[3]) & (b[:, 3] >= bbox[1])
        parts, niveau = parts[dedans], niveau[dedans]

    attributs = {}
    for col in ("operateur_commercial", "techno", "usage", "date", "dept"):
        if col in df.columns:
            attributs[col] = str(df[col].iloc[0])
    del df  # on ne garde que les morceaux, la table d'origine prend de la place

    if progression:
        progression("Index spatial", 0.85)
    arbre = shapely.STRtree(parts)

    pixel = estimer_pixel_source(parts)
    if pixel and pixel.get("escalier"):
        pixel["grille"] = estimer_grille_source(parts, crs)
    return JeuCouverture(
        chemin=chemin,
        crs=crs,
        parts=parts,
        niveau=niveau,
        binaire=binaire,
        resolution_native=resolution_calcul(pixel),
        attributs=attributs,
        arbre=arbre,
        pixel_source=pixel,
    )


def infos_fichier(chemin: str | Path) -> dict:
    """Système, emprise, nombre de lignes et attributs d'un GeoPackage, sans
    lire les géométries (quelques millisecondes, même pour la France)."""
    chemin = Path(chemin)
    info = pyogrio.read_info(chemin, force_total_bounds=True)
    crs = CRS.from_user_input(info["crs"]) if info.get("crs") else None
    attributs = {}
    try:
        df = pyogrio.read_dataframe(chemin, max_features=1, read_geometry=False)
        for col in ("operateur_commercial", "techno", "usage", "date", "dept"):
            if col in df.columns:
                attributs[col] = str(df[col].iloc[0])
    except Exception:
        pass
    return {"crs": crs, "emprise": tuple(float(v) for v in info["total_bounds"]), "lignes": int(info["features"]), "attributs": attributs}


def grille_affichage(pixel: dict | None, res: float) -> dict | None:
    """Grille d'origine à suivre pour dessiner la couverture, ou None quand
    notre grille de calcul la reproduit déjà pixel pour pixel (La Réunion)."""
    g = (pixel or {}).get("grille")
    if not g:
        return None
    if g.get("systeme") == "projet" and max(g["pas_x"], g["pas_y"]) < 1.5 * res:
        return None
    return g
