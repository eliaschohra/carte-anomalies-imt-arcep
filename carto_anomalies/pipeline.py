"""Enchaînement complet : lecture, rastérisation, maillage, descripteurs, score.

Utilisable seul en ligne de commande, sans l'interface :

    python -m carto_anomalies.pipeline donnees/2026_T2_couv_974_ZEOP_4G_data.gpkg --sortie resultats/

ce qui écrit un GeoPackage des mailles (ouvrable dans QGIS) et un CSV trié
par score. C'est la même fonction que celle appelée par l'interface, pour que
ce qui est montré au client soit rejouable par une commande.
"""

from __future__ import annotations

import argparse
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import shapely

from . import controle as ctrl
from .descripteurs import SEUILS_DEFAUT, ResultatDescripteurs, calculer_descripteurs
from . import explication as expl
from .justification import TYPES, justifier
from .lecture import JeuCouverture, lire_couverture
from .objets import Objets
from .maillage import PAS_DEFAUT, Maillage, creer_maillage
from .rasterisation import Grille, choisir_resolution, marquer_exterieur, nettoyer_crenelage, rasteriser_niveaux
from .rendu import COULEURS_NIVEAUX, image_mercator, tuile, vignette
from .scoring import MODELES, Scores, scorer

TERRITOIRES = {
    "971": "Guadeloupe", "972": "Martinique", "973": "Guyane", "974": "La Réunion", "975": "Saint-Pierre-et-Miquelon",
    "976": "Mayotte", "977": "Saint-Barthélemy", "978": "Saint-Martin", "metropole": "France métropolitaine",
}
USAGES = {"data": "internet mobile", "voix": "voix et SMS", "voix_sms": "voix et SMS"}


def titre_carte(attr: dict | None, nom_fichier: str = "") -> str:
    """« ZEOP · 4G internet mobile · fin T2 2026 · La Réunion (974) » : de quoi
    savoir d'un coup d'œil de quelle carte vient une liste."""
    import re

    attr = attr or {}
    m = re.match(r"^(\d{4})_T(\d)_", nom_fichier or "")
    d = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(attr.get("date") or ""))
    trimestre = f"T{m[2]} {m[1]}" if m else f"T{(int(d[2]) + 2) // 3} {d[1]}" if d else ""
    periode = (f"fin {trimestre}" + (f" ({d[3]}/{d[2]}/{d[1]})" if d else "")) if trimestre else ""
    code = str(attr.get("dept") or "")
    lieu = TERRITOIRES.get(code.lower(), code)
    if lieu and code and lieu != code:
        lieu = f"{lieu} ({code})" if code.isdigit() else lieu
    techno = " ".join(v for v in (str(attr.get("techno") or ""), USAGES.get(str(attr.get("usage") or ""), str(attr.get("usage") or ""))) if v)
    morceaux = [str(attr.get("operateur_commercial") or ""), techno, periode, lieu]
    return " · ".join(v for v in morceaux if v) or nom_fichier


@dataclass
class Parametres:
    pas: float | None = None  # None = taille par défaut (PAS_DEFAUT, 500 m)
    ignorer_exterieur: bool = True
    controle: bool = False
    seuil: float = 0.9  # score à partir duquel on parle d'anomalie
    forme: str = "hexagone"  # ou "carre"
    seuils: dict = field(default_factory=dict)  # réglages par type, voir SEUILS_DEFAUT
    poids: dict = field(default_factory=dict)  # importance de chaque critère dans le score
    poids_modeles: dict = field(default_factory=dict)  # importance de chaque détecteur
    regles: dict = field(default_factory=dict)  # explication par le terrain, voir explication.REGLES_DEFAUT

    def par_defaut(self) -> bool:
        """Vrai si l'analyse correspond aux réglages par défaut (et peut donc
        être servie depuis une analyse préparée à l'avance)."""
        s = {k: v for k, v in (getattr(self, "seuils", None) or {}).items() if k in SEUILS_DEFAUT and float(v) != float(SEUILS_DEFAUT[k])}
        p = {k: v for k, v in (getattr(self, "poids", None) or {}).items() if float(v) != 1.0}
        pm = {k: v for k, v in (getattr(self, "poids_modeles", None) or {}).items() if float(v) != 1.0}
        return (self.pas is None or float(self.pas) == PAS_DEFAUT) and self.forme == "hexagone" and not s and not p and not pm and self.ignorer_exterieur


@dataclass
class Analyse:
    jeu: JeuCouverture
    zone: shapely.Geometry | None
    params: Parametres
    grille: Grille
    L: np.ndarray
    maillage: Maillage
    R: ResultatDescripteurs
    S: Scores
    O: Objets | None = None
    durees: dict = field(default_factory=dict)
    controle: list = field(default_factory=list)
    comparaisons: list = field(default_factory=list)
    contexte: dict | None = None  # bâti et relief par maille, voir contexte.par_maille

    # -- explication par le terrain ------------------------------------------
    def _explic(self):
        """Cause plausible par maille et score affiché (baissé si la cause
        est plausible). Recalculé à la demande : ça ne coûte rien."""
        regles = getattr(self.params, "regles", None) or {}
        cle = (id(self.S), id(self.contexte), tuple(sorted(regles.items())))
        if getattr(self, "_explic_cache", (None,))[0] != cle:
            cause, texte = expl.expliquer(self.S.type_principal, getattr(self, "contexte", None), regles)
            self._explic_cache = (cle, cause, texte, expl.ajuster(self.S.proba, cause, regles))
        return self._explic_cache[1:]

    @property
    def proba(self) -> np.ndarray:
        """Score affiché : le score des détecteurs, baissé pour les anomalies
        qui ont une explication plausible sur le terrain."""
        return self._explic()[2]

    def classement(self) -> np.ndarray:
        return np.lexsort((-self.S.ordre, -np.round(self.proba, 4)))

    def rescorer(self, poids: dict, poids_modeles: dict, regles: dict) -> "Analyse":
        """Nouvelle analyse avec d'autres poids, sans refaire les critères :
        quelques secondes au lieu d'une minute."""
        from dataclasses import replace

        params = Parametres(**{**{k: getattr(self.params, k) for k in ("pas", "ignorer_exterieur", "controle", "seuil")}, "forme": getattr(self.params, "forme", "hexagone"), "seuils": getattr(self.params, "seuils", {}) or {}}, poids=dict(poids), poids_modeles=dict(poids_modeles), regles=dict(regles))
        ignorer = ("transitions_brutales",) if self.jeu.binaire else ()
        S = scorer(self.R.X, self.R.a_scorer, ignorer=ignorer, poids=params.poids, poids_modeles=params.poids_modeles)
        return replace(self, params=params, S=S)

    def part_par_type(self) -> dict:
        """Part de la zone (mailles comparées) signalée, par type, et part
        qui a une explication plausible."""
        sc = self.R.a_scorer
        n = max(int(sc.sum()), 1)
        p0 = self.S.proba
        cause = self._explic()[0]
        sig = sc & (p0 >= self.params.seuil)
        out = {"comparees": int(sc.sum()), "signalees": int(sig.sum()), "explicables": int((sig & (cause != "")).sum()), "par_type": {}}
        for t in sorted(set(self.S.type_principal[sig])):
            m = sig & (self.S.type_principal == t)
            out["par_type"][t] = {"n": int(m.sum()), "part": float(m.sum() / n), "explicables": int((m & (cause != "")).sum())}
        out["part_signalee"] = float(sig.sum() / n)
        return out

    def _local(self):
        # Les transformateurs pyproj ne doivent pas être partagés entre fils
        # d'exécution : le serveur répond à plusieurs requêtes à la fois
        # (tuiles, détail), on en garde donc un par fil.
        if getattr(self, "_fils", None) is None:
            self._fils = threading.local()
        return self._fils

    def _wgs84(self):
        """Transformateur vers lon/lat, créé une seule fois par fil (le créer
        coûte quelques millisecondes, ce qui pèse sur 1 500 objets)."""
        f = self._local()
        if getattr(f, "wgs84", None) is None:
            f.wgs84 = self.jeu.vers_wgs84()
        return f.wgs84

    def _lonlat(self, geom):
        tr = self._wgs84()
        return shapely.transform(geom, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1])))

    def objets_maille(self, i: int, geometrie: bool = True) -> list:
        """Objets d'anomalie d'une maille, du plus rare au moins rare."""
        return [self._objet_public(j, geometrie) for j in self.O.par_maille.get(i, [])] if self.O else []

    def _objet_public(self, j: int, geometrie: bool = True) -> dict:
        o = self.O.table[j]
        d = {k: v for k, v in o.items() if k not in ("geo", "cotes", "x", "y")}
        lon, lat = self._wgs84().transform(o["x"], o["y"])
        d["centre"] = [float(lon), float(lat)]
        if geometrie:
            d["geometrie"] = shapely.geometry.mapping(self._lonlat(self.O.geometrie(j)))
        return d

    def liste_objets(self, type_: str | None = None, limite: int = 1500) -> list:
        """Tous les objets de la zone, triés par rareté, sans géométrie."""
        if not self.O:
            return []
        ids = [o["id"] for o in self.O.table if (type_ is None or o["type"] == type_)]
        ids.sort(key=lambda j: self.O.table[j]["rarete"])
        return [self._objet_public(j, geometrie=False) for j in ids[:limite]]

    # -- sorties pour l'interface ------------------------------------------
    def resume(self) -> dict:
        sc = self.R.a_scorer
        p = self.S.proba
        return {
            "fichier": self.jeu.chemin.name,
            "attributs": self.jeu.attributs,
            "crs": self.jeu.crs.to_string(),
            "resolution": self.grille.res,
            "resolution_native": self.jeu.resolution_native,
            "raster": [self.grille.W, self.grille.H],
            "pas": self.maillage.pas,
            "aire_maille_km2": self.maillage.aire / 1e6,
            "n_mailles": int(len(self.R.ids)),
            "n_comparees": int(sc.sum()),
            "n_anomalies": int((self.S.proba >= self.params.seuil).sum()),
            "n_explicables": int(((self.S.proba >= self.params.seuil) & (self._explic()[0] != "")).sum()),
            "contexte": (self.contexte or {}).get("sources") if getattr(self, "contexte", None) else None,
            "poids": getattr(self.params, "poids", {}) or {},
            "poids_modeles": getattr(self.params, "poids_modeles", {}) or {},
            "regles": {**expl.REGLES_DEFAUT, **(getattr(self.params, "regles", None) or {})},
            "parts": self.part_par_type(),
            "seuil": self.params.seuil,
            "forme": getattr(self.params, "forme", "hexagone"),
            "seuils": {**SEUILS_DEFAUT, **(getattr(self.params, "seuils", None) or {})},
            "par_defaut": self.params.par_defaut() if hasattr(self.params, "par_defaut") else True,
            "binaire": self.jeu.binaire,
            "durees": self.durees,
            "controle": self.controle,
            "types": TYPES,
            "modeles": list(MODELES),
            "repartition_scores": np.histogram(p[sc], bins=20, range=(0, 1))[0].tolist(),
            "objets": self.O.resume() if self.O else {},
            "comparaisons": self.comparaisons,
        }

    def couleurs(self) -> tuple[np.ndarray, np.ndarray]:
        """Couleur de remplissage de chaque maille : mélange des teintes des
        niveaux pondéré par leur part. On obtient un dégradé continu au lieu
        de quatre aplats, ce qui laisse voir les zones de transition."""
        fr = self.R.fractions
        rgb = fr @ COULEURS_NIVEAUX[:, :3].astype(np.float64)
        alpha = 0.18 + 0.62 * (1.0 - fr[:, 0])
        return np.clip(rgb, 0, 255).astype(np.uint8), alpha

    def __getstate__(self):
        etat = dict(self.__dict__)
        etat.pop("_fils", None)
        return etat

    def cellules_geojson(self) -> dict:
        vers = self.jeu.vers_wgs84()
        som = self.maillage.sommets(self.R.ids)
        lon, lat = vers.transform(som[..., 0].ravel(), som[..., 1].ravel())
        lon = np.round(np.asarray(lon).reshape(som.shape[:2]), 6)
        lat = np.round(np.asarray(lat).reshape(som.shape[:2]), 6)
        rgb, alpha = self.couleurs()
        cause, _, proba = self._explic()
        feats = []
        for i in range(len(self.R.ids)):
            feats.append(
                {
                    "type": "Feature",
                    "id": i,
                    "geometry": {"type": "Polygon", "coordinates": [list(zip(lon[i].tolist(), lat[i].tolist(), strict=False))]},
                    "properties": {
                        "i": i,
                        "p": round(float(proba[i]), 4),
                        "p0": round(float(self.S.proba[i]), 4),
                        "x": cause[i],
                        "c": int(self.S.consensus[i]),
                        "t": self.S.type_principal[i],
                        "col": "#{:02x}{:02x}{:02x}".format(*tuple(rgb[i])),
                        "a": round(float(alpha[i]), 3),
                        "q": round(float(self.R.qualite[i]), 3),
                    },
                }
            )
        return {"type": "FeatureCollection", "features": feats}

    def anomalies(self, seuil: float | None = None, limite: int = 2000) -> list:
        seuil = self.params.seuil if seuil is None else seuil
        cl = self.classement()
        cause, texte, proba = self._explic()
        # Une maille reste listée dès que le score des détecteurs dépasse le
        # seuil, même si elle est explicable : on la montre en vert avec sa
        # raison plutôt que de la cacher.
        idx = cl[self.S.proba[cl] >= seuil][:limite]
        cx, cy = self.maillage.centres(self.R.ids[idx])
        lon, lat = self.jeu.vers_wgs84().transform(cx, cy)
        sortie = []
        for k, i in enumerate(idx):
            j = np.argsort(-self.S.contributions[i])[:3]
            sortie.append(
                {
                    "i": int(i),
                    "p": float(proba[i]),
                    "p0": float(self.S.proba[i]),
                    "x": cause[i],
                    "c": int(self.S.consensus[i]),
                    "t": self.S.type_principal[i],
                    "lon": float(lon[k]),
                    "lat": float(lat[k]),
                    "top": [[self.S.noms[jj], float(self.S.percentiles[i, jj])] for jj in j if self.S.contributions[i, jj] > 0],
                }
            )
        return sortie

    def detail(self, i: int, geometrie: bool = True) -> dict:
        just = justifier(i, self.S.noms, self.R.X, self.S, self.R.detail, self.R.qualite, self.grille.res, getattr(self.R, "seuils", None))
        cx, cy = self.maillage.centres(self.R.ids[[i]])
        lon, lat = self.jeu.vers_wgs84().transform(cx, cy)
        fr = self.R.fractions[i]
        cause, texte, proba = self._explic()
        ctx = None
        if getattr(self, "contexte", None):
            c = self.contexte
            ctx = {
                "part_bati": float(np.nan_to_num(c["part_bati"][i])),
                "n_batiments": int(c["n_batiments"][i]),
                "alt_min": None if np.isnan(c["alt_min"][i]) else float(c["alt_min"][i]),
                "alt_max": None if np.isnan(c["alt_max"][i]) else float(c["alt_max"][i]),
                "denivele": None if np.isnan(c["denivele"][i]) else float(c["denivele"][i]),
            }
        return {
            "i": i,
            "p": float(proba[i]),
            "p0": float(self.S.proba[i]),
            "cause": cause[i],
            "explication": texte[i],
            "contexte": ctx,
            "p_modeles": dict(zip(MODELES, map(float, self.S.proba_modeles[i]), strict=False)),
            "consensus": int(self.S.consensus[i]),
            "type": self.S.type_principal[i],
            "type_texte": TYPES.get(self.S.type_principal[i], ""),
            "compare": bool(self.R.a_scorer[i]),
            "centre": [float(lon[0]), float(lat[0])],
            "centre_proj": [float(cx[0]), float(cy[0])],
            "fractions": {"rien": float(fr[0]), "CL": float(fr[1]), "BC": float(fr[2]), "TBC": float(fr[3])},
            "qualite": float(self.R.qualite[i]),
            "n_px": int(self.R.n_px[i]),
            "rang": int(np.flatnonzero(self.classement() == i)[0]) + 1,
            "objets": self.objets_maille(i, geometrie),
            "micro_zones": int(self.R.detail["n_micro"][i]),
            "emprise_vignette": self._emprise_vignette(i),
            **just,
        }

    def _emprise_vignette(self, i: int) -> list:
        """Emprise de la vignette (même marge que rendu.vignette) en lon/lat,
        pour demander la photo aérienne IGN du même endroit."""
        hexa = self.maillage.sommets(self.R.ids[[i]])[0]
        marge = self.maillage.rayon * 0.45
        x0, x1 = hexa[:, 0].min() - marge, hexa[:, 0].max() + marge
        y0, y1 = hexa[:, 1].min() - marge, hexa[:, 1].max() + marge
        lon, lat = self.jeu.vers_wgs84().transform([x0, x1], [y0, y1])
        return [float(lon[0]), float(lat[0]), float(lon[1]), float(lat[1])]

    def vignette(self, i: int, surligner: int | None = None) -> bytes:
        if surligner is None:
            surligner = self.detail(i)["surligner"]
        return vignette(self.L, self.R.drapeaux, self.grille, self.maillage, int(self.R.ids[i]), surligner=surligner)

    def image(self):
        return image_mercator(self.L, self.grille, self.jeu.crs)

    def tuile(self, z: int, x: int, y: int, masque: int = 15) -> bytes | None:
        f = self._local()
        if getattr(f, "merc", None) is None:
            from pyproj import Transformer

            f.merc = Transformer.from_crs(3857, self.jeu.crs, always_xy=True)
        return tuile(self.L, self.grille, f.merc, z, x, y, masque=masque)

    def emprise_geo(self) -> list:
        minx, miny, maxx, maxy = self.grille.emprise
        t = np.linspace(0, 1, 20)
        bx = np.concatenate([minx + t * (maxx - minx), np.full(20, maxx), minx + t * (maxx - minx), np.full(20, minx)])
        by = np.concatenate([np.full(20, miny), miny + t * (maxy - miny), np.full(20, maxy), miny + t * (maxy - miny)])
        lon, lat = self._wgs84().transform(bx, by)
        return [float(np.min(lon)), float(np.min(lat)), float(np.max(lon)), float(np.max(lat))]

    def tableau(self):
        """GeoDataFrame des mailles, dans le CRS d'origine."""
        import geopandas as gpd

        som = self.maillage.sommets(self.R.ids)
        geoms = shapely.polygons(som)
        data = {
            "score": self.proba,
            "score_detecteurs": self.S.proba,
            "explicable": self._explic()[0].astype(str),
            "explication": self._explic()[1].astype(str),
            "consensus": self.S.consensus,
            "type": self.S.type_principal.astype(str),
            "compare": self.R.a_scorer,
            "part_rien": self.R.fractions[:, 0],
            "part_CL": self.R.fractions[:, 1],
            "part_BC": self.R.fractions[:, 2],
            "part_TBC": self.R.fractions[:, 3],
        }
        for j, m in enumerate(MODELES):
            data["score_" + m.split()[0].lower()] = self.S.proba_modeles[:, j]
        for k, v in self.R.X.items():
            data[k] = v
        gdf = gpd.GeoDataFrame(data, geometry=geoms, crs=self.jeu.crs)
        if getattr(self, "contexte", None):
            gdf["part_bati"] = np.nan_to_num(self.contexte["part_bati"])
            gdf["denivele_m"] = self.contexte["denivele"]
        gdf = gdf.iloc[self.classement()]
        gdf.insert(0, "rang", np.arange(1, len(gdf) + 1))
        return gdf

    def maille_en(self, lon: float, lat: float) -> int | None:
        """Numéro de la maille qui contient un point lon/lat (None si le point
        tombe hors des mailles de cette analyse). Sert aux liens « ouvrir
        dans l'outil » : un numéro de maille ne vaut que pour une analyse
        donnée, alors qu'une position vaut pour toutes."""
        x, y = self.jeu.depuis_wgs84().transform([lon], [lat])
        mid = int(self.maillage.indice(np.asarray(x), np.asarray(y))[0])
        k = np.flatnonzero(self.R.ids == mid)
        if not len(k):
            return None
        cx, cy = self.maillage.centres(self.R.ids[k[:1]])
        if np.hypot(cx[0] - x[0], cy[0] - y[0]) > self.maillage.pas:
            return None
        return int(k[0])

    def exporter(self, format_: str, url_outil: str | None = None) -> bytes:
        if format_ == "xlsx":
            return self.exporter_excel(url_outil)
        gdf = self.tableau()
        if format_ == "csv":
            df = gdf.drop(columns="geometry")
            c = gdf.geometry.centroid
            df.insert(0, "x", c.x.round(1))
            df.insert(1, "y", c.y.round(1))
            return df.to_csv(index=False).encode("utf-8")
        with tempfile.TemporaryDirectory() as d:
            chemin = Path(d) / "mailles.gpkg"
            gdf.to_file(chemin, layer="mailles", driver="GPKG")
            return chemin.read_bytes()

    def exporter_excel(self, url_outil: str | None = None) -> bytes:
        """Classeur Excel pour l'équipe de l'Arcep, trois feuilles :

        - « Anomalies » : une ligne par maille signalée, dans l'ordre du
          classement, avec sa phrase d'explication, son objet principal, ses
          coordonnées GPS, un lien vers la photo aérienne sur Géoportail et un
          lien qui rouvre la maille dans l'outil ;
        - « Objets » : chaque objet d'anomalie de ces mailles, avec sa mesure
          et sa rareté ;
        - « Réglages » : la carte et les réglages qui ont produit la liste,
          pour savoir d'où elle vient.
        Chaque feuille commence par le titre de la carte (opérateur,
        technologie, trimestre, territoire). Les colonnes sont filtrables et
        le titre et les en-têtes restent visibles quand on descend.
        """
        import datetime
        import io
        from urllib.parse import quote

        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        PETROLE, BLANC, GRIS = "206068", "FFFFFF", "6B7280"
        LIEN = Font(color=PETROLE, underline="single")
        cause, raison, proba = self._explic()
        cl = self.classement()
        signalees = [int(i) for i in cl if proba[i] >= self.params.seuil]
        r = self.resume()
        attr = self.jeu.attributs or {}
        nom = Path(self.jeu.chemin).name
        titre = titre_carte(attr, nom)
        if self.zone is not None:
            zone_txt = f"région sélectionnée de {self.zone.area / 1e6:,.0f} km²".replace(",", " ")
        else:
            zone_txt = "toute la carte"
        aujourd_hui = datetime.date.today()
        sous_titre = (
            f"Zone analysée : {zone_txt} · {len(signalees)} mailles signalées (score ≥ {str(round(self.params.seuil, 2)).replace('.', ',')}) "
            f"sur {r['n_comparees']} comparées · mailles de {r['pas']:.0f} m · "
            f"réglages {'par défaut' if r.get('par_defaut') else 'modifiés'} · exporté le {aujourd_hui:%d/%m/%Y}"
        )
        note = (
            "« Outil » rouvre la carte dans l'outil, centrée sur la maille (analyse aux réglages par défaut). "
            "« Photo » ouvre la photo aérienne sur Géoportail."
            if url_outil else "« Photo » ouvre la photo aérienne sur Géoportail."
        )

        def lien_outil(lon, lat):
            return f"{url_outil}?carte={quote(nom)}&lon={lon:.5f}&lat={lat:.5f}" if url_outil else None

        def geoportail(lon, lat):
            return f"https://www.geoportail.gouv.fr/carte?c={lon:.5f},{lat:.5f}&z=17&l0=ORTHOIMAGERY.ORTHOPHOTOS::GEOPORTAIL:OGC:WMTS(1)&permalink=yes"

        wb = Workbook()
        wb.properties.title = f"Anomalies de couverture : {titre}"
        wb.properties.subject = sous_titre
        wb.properties.creator = "Outil de détection d'anomalies (IMT Atlantique pour l'Arcep)"

        def feuille(ws, entetes, lignes, largeurs, liens=(), avec_note=False):
            """Titre sur trois lignes, puis le tableau. `liens` : numéros de
            colonnes (à partir de 1) dont la valeur est une adresse web."""
            ws.append([f"Anomalies de couverture : {titre}"])
            ws.append([sous_titre])
            ws.append([note if avec_note else ""])
            ws["A1"].font = Font(bold=True, size=14, color=PETROLE)
            ws["A2"].font = Font(size=10, color=GRIS)
            ws["A3"].font = Font(size=10, italic=True, color=GRIS)
            ws.row_dimensions[1].height = 22
            h = 4
            ws.append(entetes)
            for c in ws[h]:
                c.font = Font(bold=True, color=BLANC)
                c.fill = PatternFill("solid", fgColor=PETROLE)
                c.alignment = Alignment(vertical="center", wrap_text=True)
            for ligne in lignes:
                ws.append(ligne)
            for j, w in enumerate(largeurs, 1):
                ws.column_dimensions[get_column_letter(j)].width = w
            for row in ws.iter_rows(min_row=h + 1):
                for c in row:
                    c.alignment = Alignment(vertical="top", wrap_text=isinstance(c.value, str) and len(c.value) > 40)
                    if c.column in liens and c.value:
                        c.hyperlink, c.value, c.font = c.value, "ouvrir", LIEN
            ws.freeze_panes = f"A{h + 1}"
            ws.auto_filter.ref = f"A{h}:{get_column_letter(len(entetes))}{max(ws.max_row, h + 1)}"
            ws.print_title_rows = f"1:{h}"
            ws.page_setup.orientation = "landscape"
            ws.page_setup.fitToWidth = 1
            ws.page_setup.fitToHeight = 0
            ws.sheet_properties.pageSetUpPr.fitToPage = True
            return h

        # 1. Anomalies
        ws = wb.active
        ws.title = "Anomalies"
        lignes, objets = [], []
        for i in signalees:
            d = self.detail(i, geometrie=False)
            lon, lat = d["centre"]
            crit = max(d.get("criteres", []), key=lambda c: c.get("part", 0), default={})
            obj = d["objets"][0] if d["objets"] else None
            ligne = [
                d["rang"], i, round(d["p"], 3), d["type"], "oui" if d["cause"] else "non", d["explication"] or "",
                crit.get("texte", ""), obj["texte"] if obj else "", round(lat, 5), round(lon, 5),
                round(100 * d["fractions"]["TBC"], 1), round(100 * d["fractions"]["BC"], 1), round(100 * d["fractions"]["CL"], 1),
                round(100 * d["fractions"]["rien"], 1), geoportail(lon, lat),
            ]
            if url_outil:
                ligne.append(lien_outil(lon, lat))
            lignes.append(ligne)
            for o in d["objets"]:
                olon, olat = o["centre"]
                mesure = ", ".join(
                    f"{lib} {o[k]:.0f} {u}" for k, lib, u in (("longueur_m", "longueur", "m"), ("largeur_m", "largeur", "m"), ("surface_m2", "surface", "m²")) if o.get(k)
                )
                lo = [i, d["rang"], o["type"], mesure, f"{o.get('rare_n', '')} sur {o.get('rare_total', '')}", o["texte"], round(olat, 5), round(olon, 5), geoportail(olon, olat)]
                if url_outil:
                    lo.append(lien_outil(olon, olat))
                objets.append(lo)
        entetes = ["Rang", "Maille", "Score", "Type", "Explicable", "Explication par le terrain", "Ce qui rend la maille suspecte", "Objet principal",
                   "Latitude", "Longitude", "Très bonne (%)", "Bonne (%)", "Limitée (%)", "Aucune (%)", "Photo"]
        largeurs = [7, 9, 8, 22, 11, 30, 60, 60, 11, 11, 10, 10, 10, 10, 9]
        liens = (15, 16) if url_outil else (15,)
        if url_outil:
            entetes.append("Outil")
            largeurs.append(9)
        h = feuille(ws, entetes, lignes, largeurs, liens, avec_note=True)
        for rr in range(h + 1, ws.max_row + 1):
            ws.cell(row=rr, column=3).number_format = "0.00"
            ws.cell(row=rr, column=9).number_format = ws.cell(row=rr, column=10).number_format = "0.00000"
        # 2. Objets
        entetes = ["Maille", "Rang de la maille", "Type", "Mesure", "Au moins aussi marqués", "Description", "Latitude", "Longitude", "Photo"]
        largeurs = [9, 10, 22, 34, 22, 80, 11, 11, 9]
        if url_outil:
            entetes.append("Outil")
            largeurs.append(9)
        feuille(wb.create_sheet("Objets"), entetes, objets, largeurs, liens=(9, 10) if url_outil else (9,), avec_note=True)
        # 3. Réglages
        reglages = [
            ["Carte", titre], ["Fichier", nom], ["Opérateur", attr.get("operateur_commercial", "")], ["Technologie", attr.get("techno", "")],
            ["Usage", attr.get("usage", "")], ["Territoire", attr.get("dept", "")], ["Fin du trimestre", attr.get("date", "")],
            ["Zone analysée", zone_txt], ["Mailles", r["n_mailles"]], ["Mailles comparées", r["n_comparees"]],
            ["Pas des mailles (m)", r["pas"]], ["Forme des mailles", r.get("forme", "hexagone")], ["Seuil de signalement", self.params.seuil],
            ["Mailles signalées", len(signalees)], ["Réglages", "par défaut" if r.get("par_defaut") else "modifiés"],
        ] + [[f"Seuil : {k}", v] for k, v in r.get("seuils", {}).items()] + [["Exporté le", aujourd_hui.isoformat()]]
        feuille(wb.create_sheet("Réglages"), ["Paramètre", "Valeur"], reglages, [34, 60])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()


def analyser(jeu: JeuCouverture, zone=None, params: Parametres | None = None, progression=None) -> Analyse:
    params = params or Parametres()
    durees = {}

    def etape(nom, debut, fin):
        """Ramène la progression d'une étape dans son intervalle global."""
        if progression is None:
            return None
        return lambda msg, f: progression(msg, debut + (fin - debut) * f)

    t = time.time()
    idx = jeu.selection(zone)
    emprise = shapely.bounds(zone) if zone is not None else jeu.emprise
    res = choisir_resolution(emprise, jeu.resolution_native)
    grille = Grille.depuis_emprise(emprise, res)
    L = rasteriser_niveaux(jeu.parts[idx], jeu.niveau[idx], grille, zone, etape("raster", 0.0, 0.2))
    L = nettoyer_crenelage(L, res, getattr(jeu, "pixel_source", None))
    if params.ignorer_exterieur:
        if progression:
            progression("Repérage de l'extérieur (mer, bords)", 0.2)
        L = marquer_exterieur(L)
    durees["rasterisation"] = round(time.time() - t, 2)

    t = time.time()
    pas = params.pas or PAS_DEFAUT
    maillage = creer_maillage(params.forme, grille.emprise, pas)
    if progression:
        progression(f"Maillage {'carré' if params.forme == 'carre' else 'hexagonal'} ({pas:.0f} m)", 0.25)
    durees["maillage"] = round(time.time() - t, 2)

    t = time.time()
    R = calculer_descripteurs(L, grille, maillage, jeu.binaire, etape("desc", 0.25, 0.75), seuils=params.seuils)
    durees["descripteurs"] = round(time.time() - t, 2)

    t = time.time()
    if progression:
        progression("Score (ECOD, Isolation Forest, kNN)", 0.78)
    ignorer = ("transitions_brutales",) if jeu.binaire else ()
    S = scorer(R.X, R.a_scorer, ignorer=ignorer, poids=params.poids, poids_modeles=params.poids_modeles)
    durees["score"] = round(time.time() - t, 2)

    t = time.time()
    if progression:
        progression("Extraction des objets d'anomalie", 0.8)
    O = Objets(L, R, grille, maillage, jeu.binaire)
    durees["objets"] = round(time.time() - t, 2)

    a = Analyse(jeu, zone, params, grille, L, maillage, R, S, O, durees)

    if params.controle:
        t = time.time()
        if progression:
            progression("Contrôle : injection d'anomalies synthétiques", 0.82)
        L2, poses = ctrl.injecter(L, grille, maillage, R, S)
        R2 = calculer_descripteurs(L2, grille, maillage, jeu.binaire, etape("ctrl", 0.82, 0.97), seuils=params.seuils)
        S2 = scorer(R2.X, R2.a_scorer, ignorer=ignorer, poids=params.poids, poids_modeles=params.poids_modeles)
        O2 = Objets(L2, R2, grille, maillage, jeu.binaire)
        a.controle = ctrl.evaluer(poses, R2, S2, O2, params.seuil)
        del L2, R2, O2
        durees["controle"] = round(time.time() - t, 2)

    if progression:
        progression("Terminé", 1.0)
    return a


def main():
    ap = argparse.ArgumentParser(description="Score d'anomalie par maille sur une carte de couverture Arcep.")
    ap.add_argument("fichier")
    ap.add_argument("--sortie", default="resultats")
    ap.add_argument("--pas", type=float, default=None, help="largeur des mailles (m), 500 par défaut")
    ap.add_argument("--controle", action="store_true", help="ajoute le contrôle par anomalies synthétiques")
    ap.add_argument("--seuil", type=float, default=0.9)
    args = ap.parse_args()

    def afficher(msg, f):
        print(f"\r[{f * 100:5.1f} %] {msg:<60}", end="", flush=True)

    jeu = lire_couverture(args.fichier, afficher)
    a = analyser(jeu, None, Parametres(args.pas, True, args.controle, args.seuil), afficher)
    print()
    sortie = Path(args.sortie)
    sortie.mkdir(parents=True, exist_ok=True)
    nom = Path(args.fichier).stem
    (sortie / f"{nom}_mailles.gpkg").write_bytes(a.exporter("gpkg"))
    (sortie / f"{nom}_mailles.csv").write_bytes(a.exporter("csv"))
    r = a.resume()
    print(f"{r['n_mailles']} mailles de {r['pas']:.0f} m, {r['n_comparees']} comparées, {r['n_anomalies']} au-dessus de {args.seuil}")
    for c in a.controle:
        print(f"  contrôle {c['defaut']:<8} {c['detectes']}/{c['n']} détectés, {c['bien_types']}/{c['n']} bien typés, objet {c['objet_trouve']}/{c['n']}, rang médian {c['rang_median_pct']:.1f} %")
    print(f"Durées (s) : {r['durees']}")


if __name__ == "__main__":
    main()
