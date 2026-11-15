"""Contexte du terrain : bâti et relief.

Une anomalie de forme n'est pas forcément une erreur. Les simulations des
opérateurs tiennent compte « du relief et de la végétation, de la présence
d'immeubles et autres obstacles » (Arcep, guide des protocoles). En ville,
les rues et les cours entre les bâtiments découpent la couverture à
l'échelle de 10 m ; en montagne, une crête peut couper le signal net. On
va donc chercher, pour chaque maille, ce qu'il y a sur le terrain, et on s'en
sert ensuite pour dire si une anomalie a une explication plausible
(module explication).

Deux sources de la Géoplateforme de l'IGN, sans clé d'accès :
- les bâtiments de la BD TOPO, par le service WFS (couche
  BDTOPO_V3:batiment). On ne garde de chaque bâtiment que son emprise au sol
  et son centre ;
- les altitudes du RGE ALTI, par le service de calcul altimétrique
  (5 000 points par requête, 5 requêtes par seconde au plus).

Les deux sont ramenés sur des grilles régulières dans le système de la
carte (50 m pour le bâti, 100 m pour le relief), mises en cache sur le
disque : on ne les télécharge qu'une fois par carte. Les statistiques par
maille se calculent ensuite en une fraction de seconde, quelle que soit la
forme ou la taille des mailles.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from pyproj import Transformer

WFS = "https://data.geopf.fr/wfs/ows"
ALTI = "https://data.geopf.fr/altimetrie/1.0/calcul/alti/rest/elevation.json"
COUCHE_BATI = "BDTOPO_V3:batiment"
RESSOURCE_ALTI = "ign_rge_alti_wld"
AGENT = "carto-anomalies (projet IMT Atlantique pour l'Arcep)"
R_TERRE = 6378137.0


@dataclass
class Contexte:
    crs: str
    # Grille du bâti : surface bâtie (m²) et nombre de bâtiments par pixel.
    x0: float
    y1: float
    res: float
    bati: np.ndarray
    nbat: np.ndarray
    # Grille des altitudes (m), NaN hors données (mer).
    ax0: float
    ay1: float
    ares: float
    alt: np.ndarray
    sources: dict = field(default_factory=dict)

    def altitude(self, x, y):
        """Altitude au plus proche point de grille, NaN en dehors."""
        c = np.floor((np.asarray(x) - self.ax0) / self.ares).astype(np.int64)
        r = np.floor((self.ay1 - np.asarray(y)) / self.ares).astype(np.int64)
        H, W = self.alt.shape
        ok = (c >= 0) & (c < W) & (r >= 0) & (r < H)
        v = np.full(np.shape(c), np.nan, dtype=np.float64)
        v[ok] = self.alt[r[ok], c[ok]]
        return v


# --------------------------------------------------------------------------
# Accès réseau
# --------------------------------------------------------------------------


def _requete(url: str, corps: dict | None = None, essais: int = 4, timeout: int = 90):
    """GET ou POST JSON avec quelques nouvelles tentatives espacées (les
    services publics renvoient parfois une erreur passagère)."""
    for k in range(essais):
        try:
            if corps is None:
                req = urllib.request.Request(url, headers={"User-Agent": AGENT})
            else:
                req = urllib.request.Request(url, data=json.dumps(corps).encode(), headers={"User-Agent": AGENT, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as rep:
                return json.loads(rep.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (400, 404) or k == essais - 1:
                raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if k == essais - 1:
                raise
        time.sleep(1.5 * (k + 1))


def _lat_merc(y):
    return np.degrees(2 * np.arctan(np.exp(np.asarray(y) / R_TERRE)) - np.pi / 2)


def batiments(emprise, crs, progression=None, cote: float = 4000.0):
    """Centres (dans le système de la carte) et surfaces au sol (m²) des
    bâtiments de la BD TOPO dans l'emprise. On découpe l'emprise en carrés
    de 4 km et on pagine par 5 000 bâtiments ; un bâtiment n'est compté que
    dans le carré qui contient son centre, pour ne pas le compter deux fois."""
    vers_merc = Transformer.from_crs(crs, 3857, always_xy=True)
    depuis_merc = Transformer.from_crs(3857, crs, always_xy=True)
    minx, miny, maxx, maxy = emprise
    bx, by = vers_merc.transform([minx, maxx, minx, maxx], [miny, miny, maxy, maxy])
    mx0, mx1, my0, my1 = min(bx), max(bx), min(by), max(by)
    # Les distances en Web Mercator sont étirées de 1 / cos(latitude).
    etire = 1 / math.cos(math.radians(float(_lat_merc((my0 + my1) / 2))))
    pas = cote * etire
    xs = np.arange(mx0, mx1, pas)
    ys = np.arange(my0, my1, pas)
    cx, cy, aires = [], [], []
    total, fait = len(xs) * len(ys), 0
    proprietes = "&PROPERTYNAME=geometrie"
    for tx in xs:
        for ty in ys:
            t0, t1 = (tx, ty), (min(tx + pas, mx1), min(ty + pas, my1))
            debut = 0
            while True:
                url = (
                    f"{WFS}?SERVICE=WFS&VERSION=2.0.0&REQUEST=GetFeature&TYPENAMES={COUCHE_BATI}"
                    f"&OUTPUTFORMAT=application/json&SRSNAME=EPSG:3857&COUNT=5000&STARTINDEX={debut}"
                    f"&BBOX={t0[0]:.1f},{t0[1]:.1f},{t1[0]:.1f},{t1[1]:.1f},EPSG:3857{proprietes}"
                )
                try:
                    d = _requete(url)
                except urllib.error.HTTPError as e:
                    if e.code == 400 and proprietes:
                        proprietes = ""  # le nom du champ géométrie a changé : on demande tout
                        continue
                    raise
                feats = d.get("features") or []
                for f in feats:
                    g = f.get("geometry") or {}
                    coords = g.get("coordinates")
                    if not coords:
                        continue
                    anneau = coords[0][0] if g.get("type") == "MultiPolygon" else coords[0]
                    a = np.asarray(anneau, dtype=np.float64)[:, :2]
                    if len(a) < 3:
                        continue
                    px, py = a[:-1, 0].mean(), a[:-1, 1].mean()
                    if not (t0[0] <= px < t1[0] and t0[1] <= py < t1[1]):
                        continue
                    s = 0.5 * abs(np.dot(a[:-1, 0], a[1:, 1]) - np.dot(a[1:, 0], a[:-1, 1]))
                    k = math.cos(math.radians(float(_lat_merc(py))))
                    cx.append(px)
                    cy.append(py)
                    aires.append(s * k * k)
                # Le service peut renvoyer moins que demandé par page : on
                # s'arrête sur le total annoncé quand il est donné.
                total_annonce = d.get("numberMatched", d.get("totalFeatures"))
                if not feats:
                    break
                if isinstance(total_annonce, int):
                    if debut + len(feats) >= total_annonce:
                        break
                elif len(feats) < 5000:
                    break
                debut += len(feats)
            fait += 1
            if progression:
                progression(f"Bâtiments BD TOPO ({len(aires):,} trouvés)".replace(",", " "), 0.6 * fait / total)
    if not aires:
        return np.empty(0), np.empty(0), np.empty(0)
    x, y = depuis_merc.transform(np.array(cx), np.array(cy))
    return np.asarray(x), np.asarray(y), np.array(aires)


def altitudes(x, y, crs, progression=None, debut=0.6, fin=1.0):
    """Altitudes RGE ALTI aux points (x, y) du système de la carte. NaN là où
    le service n'a pas de donnée (il renvoie alors -99999, en mer par
    exemple)."""
    vers_geo = Transformer.from_crs(crs, 4326, always_xy=True)
    lon, lat = vers_geo.transform(np.ravel(x), np.ravel(y))
    lon, lat = np.asarray(lon), np.asarray(lat)
    z = np.full(len(lon), np.nan)
    n = 5000
    for i in range(0, len(lon), n):
        corps = {
            "lon": "|".join(f"{v:.6f}" for v in lon[i : i + n]),
            "lat": "|".join(f"{v:.6f}" for v in lat[i : i + n]),
            "resource": RESSOURCE_ALTI,
            "delimiter": "|",
            "zonly": "true",
        }
        t = time.time()
        d = _requete(ALTI, corps)
        v = np.asarray(d.get("elevations", []), dtype=np.float64)
        v[v <= -9999] = np.nan
        z[i : i + len(v)] = v
        if progression:
            progression("Altitudes RGE ALTI", debut + (fin - debut) * min(1.0, (i + n) / len(lon)))
        time.sleep(max(0.0, 0.22 - (time.time() - t)))  # 5 requêtes par seconde au plus
    return z.reshape(np.shape(x))


# --------------------------------------------------------------------------
# Calcul et cache
# --------------------------------------------------------------------------


def calculer(emprise, crs, progression=None) -> Contexte:
    minx, miny, maxx, maxy = emprise
    surface = (maxx - minx) * (maxy - miny)
    # Résolutions adaptées à la taille de la zone, pour rester raisonnable
    # en nombre de requêtes sur une grande carte.
    res_b = max(50.0, math.sqrt(surface / 4e6))
    res_a = max(100.0, math.sqrt(surface / 5e5))
    W, H = int(math.ceil((maxx - minx) / res_b)), int(math.ceil((maxy - miny) / res_b))
    bati = np.zeros((H, W), dtype=np.float32)
    nbat = np.zeros((H, W), dtype=np.uint16)
    erreurs = []
    try:
        bx, by, ba = batiments(emprise, crs, progression)
        c = np.floor((bx - minx) / res_b).astype(np.int64)
        r = np.floor((maxy - by) / res_b).astype(np.int64)
        ok = (c >= 0) & (c < W) & (r >= 0) & (r < H)
        np.add.at(bati, (r[ok], c[ok]), ba[ok].astype(np.float32))
        np.add.at(nbat, (r[ok], c[ok]), 1)
        n_bat = int(ok.sum())
    except Exception as e:  # le relief reste utile même sans le bâti
        erreurs.append(f"bâti : {e}")
        n_bat = None
    Wa, Ha = int(math.ceil((maxx - minx) / res_a)), int(math.ceil((maxy - miny) / res_a))
    gx = minx + (np.arange(Wa) + 0.5) * res_a
    gy = maxy - (np.arange(Ha) + 0.5) * res_a
    X, Y = np.meshgrid(gx, gy)
    try:
        alt = altitudes(X, Y, crs, progression).astype(np.float32)
    except Exception as e:
        erreurs.append(f"relief : {e}")
        alt = np.full((Ha, Wa), np.nan, dtype=np.float32)
    if n_bat is None and np.isnan(alt).all():
        raise RuntimeError("Contexte indisponible : " + " ; ".join(erreurs))
    sources = {
        "date": time.strftime("%Y-%m-%d"),
        "bati": f"BD TOPO (IGN), couche {COUCHE_BATI}, {n_bat} bâtiments" if n_bat is not None else None,
        "relief": f"RGE ALTI (IGN), grille de {res_a:.0f} m" if not np.isnan(alt).all() else None,
        "erreurs": erreurs,
    }
    return Contexte(str(crs), minx, maxy, res_b, bati, nbat, minx, maxy, res_a, alt, sources)


def cle(chemin_carte: Path, emprise) -> str:
    e = ",".join(f"{v:.0f}" for v in emprise)
    return f"{Path(chemin_carte).stem}.{hashlib.sha1(e.encode()).hexdigest()[:10]}"


def chemin_cache(dossier: Path, chemin_carte: Path, emprise) -> Path:
    return Path(dossier) / "contexte" / f"{cle(chemin_carte, emprise)}.npz"


def enregistrer(ctx: Contexte, cible: Path):
    cible.parent.mkdir(parents=True, exist_ok=True)
    meta = {k: getattr(ctx, k) for k in ("crs", "x0", "y1", "res", "ax0", "ay1", "ares", "sources")}
    tmp = cible.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, bati=ctx.bati, nbat=ctx.nbat, alt=ctx.alt, meta=json.dumps(meta))
    tmp.replace(cible)


def charger(cible: Path) -> Contexte:
    d = np.load(cible, allow_pickle=False)
    m = json.loads(str(d["meta"]))
    return Contexte(m["crs"], m["x0"], m["y1"], m["res"], d["bati"], d["nbat"], m["ax0"], m["ay1"], m["ares"], d["alt"], m["sources"])


def chercher(dossiers, chemin_carte: Path, emprise) -> Contexte | None:
    """Contexte en cache qui couvre l'emprise : celui de la zone exacte, ou
    celui de la carte entière dont la zone est une partie."""
    for d in dossiers:
        dossier = Path(d) / "contexte"
        if not dossier.exists():
            continue
        for f in sorted(dossier.glob(f"{Path(chemin_carte).stem}.*.npz")):
            try:
                ctx = charger(f)
            except Exception:
                continue
            H, W = ctx.bati.shape
            x1, y0 = ctx.x0 + W * ctx.res, ctx.y1 - H * ctx.res
            if ctx.x0 <= emprise[0] + 1 and y0 <= emprise[1] + 1 and x1 >= emprise[2] - 1 and ctx.y1 >= emprise[3] - 1:
                return ctx
    return None


# --------------------------------------------------------------------------
# Statistiques par maille
# --------------------------------------------------------------------------


def par_maille(ctx: Contexte, maillage, ids: np.ndarray) -> dict:
    """Pour chaque maille : part de surface bâtie, nombre de bâtiments,
    altitude minimale, maximale et dénivelé."""
    n = maillage.n
    pos = np.full(n, -1)
    pos[ids] = np.arange(len(ids))
    H, W = ctx.bati.shape
    gx = ctx.x0 + (np.arange(W) + 0.5) * ctx.res
    s_bati = np.zeros(len(ids))
    s_nbat = np.zeros(len(ids))
    for r0 in range(0, H, 512):
        r1 = min(H, r0 + 512)
        gy = ctx.y1 - (np.arange(r0, r1) + 0.5) * ctx.res
        X, Y = np.meshgrid(gx, gy)
        p = pos[np.clip(maillage.indice(X, Y), 0, n - 1)].ravel()
        ok = p >= 0
        s_bati += np.bincount(p[ok], ctx.bati[r0:r1].ravel()[ok], len(ids))
        s_nbat += np.bincount(p[ok], ctx.nbat[r0:r1].ravel()[ok].astype(np.float64), len(ids))
    Ha, Wa = ctx.alt.shape
    X, Y = np.meshgrid(ctx.ax0 + (np.arange(Wa) + 0.5) * ctx.ares, ctx.ay1 - (np.arange(Ha) + 0.5) * ctx.ares)
    p = pos[np.clip(maillage.indice(X, Y), 0, n - 1)].ravel()
    z = ctx.alt.ravel().astype(np.float64)
    ok = (p >= 0) & ~np.isnan(z)
    zmin = np.full(len(ids), np.inf)
    zmax = np.full(len(ids), -np.inf)
    np.minimum.at(zmin, p[ok], z[ok])
    np.maximum.at(zmax, p[ok], z[ok])
    # Les mailles plus petites que la grille d'altitude n'ont parfois aucun
    # point : on lit alors l'altitude aux sommets de la maille.
    vide = ~np.isfinite(zmin)
    if vide.any():
        som = maillage.sommets(ids[vide])
        za = ctx.altitude(som[..., 0], som[..., 1])
        with np.errstate(all="ignore"):
            zmin[vide] = np.nanmin(np.where(np.isnan(za), np.inf, za), axis=1)
            zmax[vide] = np.nanmax(np.where(np.isnan(za), -np.inf, za), axis=1)
    zmin[~np.isfinite(zmin)] = np.nan
    zmax[~np.isfinite(zmax)] = np.nan
    return {
        "part_bati": s_bati / maillage.aire,
        "n_batiments": s_nbat.astype(np.int64),
        "alt_min": zmin,
        "alt_max": zmax,
        "denivele": zmax - zmin,
        "sources": ctx.sources,
    }


def main():
    """Vérifie l'accès aux deux services IGN sur un petit carré de
    Saint-Denis (La Réunion) :  python -m carto_anomalies.contexte"""
    emprise = (338000.0, 7686000.0, 340000.0, 7688000.0)
    ctx = calculer(emprise, "EPSG:2975", lambda m, f: print(f"\r{m} {100 * f:.0f} %   ", end="", flush=True))
    print()
    print("bâti   :", ctx.sources.get("bati"))
    print("relief :", ctx.sources.get("relief"), f"altitudes de {np.nanmin(ctx.alt):.0f} à {np.nanmax(ctx.alt):.0f} m")
    if ctx.sources.get("erreurs"):
        print("erreurs :", ctx.sources["erreurs"])


if __name__ == "__main__":
    main()
