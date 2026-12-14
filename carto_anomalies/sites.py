"""Antennes des opérateurs : les sites mobiles déclarés chaque trimestre à
l'Arcep (jeu « Mon Réseau Mobile », dossier data.arcep.fr/mobile/sites/).

Un « site » est un point haut équipé d'antennes : un pylône, un toit, un
château d'eau. Pour chacun, le fichier donne l'opérateur, la position et les
technologies installées (2G, 3G, 4G, 5G, et pour la 5G les bandes de
fréquences). On ne garde ici que le nécessaire pour les dessiner sur la carte
et les compter : longitude, latitude, opérateur, 4G, 5G, 5G en 3,5 GHz.

Pourquoi les afficher à côté d'une carte de couverture : une zone de très
bonne couverture sans aucun site à plusieurs kilomètres, ou un trou au pied
d'une antenne, sont des indices qu'on peut regarder de près. Ce n'est pas une
preuve (le relief, la puissance et l'orientation des antennes comptent), mais
c'est une donnée réelle, publiée par les opérateurs eux-mêmes, qui ne dépend
pas de la simulation.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from pathlib import Path

import numpy as np

URL = "https://data.arcep.fr/mobile/sites/{t}/{t}_sites_{zone}.csv"
OUTREMER = ("971", "972", "973", "974", "976", "977", "978")

# Code de l'opérateur dans le nom des cartes de couverture -> début du nom
# commercial dans le fichier des sites.
CODES = {
    "OF": ["orange"], "ORANGE": ["orange"], "SFR": ["sfr"], "SRR": ["srr", "sfr"], "FREE": ["free"],
    "TELC": ["free", "telco"], "BOUY": ["bouygues"], "BYT": ["bouygues"], "BOUYGUES": ["bouygues"],
    "ZEOP": ["zeop"], "DIGI": ["digicel"], "DIGICEL": ["digicel"], "MAOR": ["maore"],
}

BIT_4G, BIT_5G, BIT_5G_3500 = 1, 2, 4


def norm(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(s).lower()) if unicodedata.category(c) != "Mn").strip()


def trimestre_de(date: str | None) -> str | None:
    """« 2026-06-30 » -> « 2026_T2 »."""
    m = re.match(r"(\d{4})-(\d{2})", str(date or ""))
    if not m:
        return None
    return f"{m.group(1)}_T{(int(m.group(2)) - 1) // 3 + 1}"


def zone_de(dept: str | None) -> str:
    return "Outremer" if str(dept or "") in OUTREMER else "Metropole"


def operateurs_de_la_carte(nom_fichier: str, attribut: str | None) -> list[str]:
    """Débuts de noms d'opérateurs (normalisés) qui correspondent à la carte."""
    nom = Path(nom_fichier).stem.upper()
    code = next((c for c in CODES if re.search(rf"_{c}_", f"_{nom}_")), None)
    return CODES.get(code, []) + ([norm(attribut)] if attribut else [])


def _nombre(v: str) -> float:
    try:
        return float(str(v).replace(",", ".").strip())
    except ValueError:
        return float("nan")


def lire(chemin: Path) -> dict:
    """Lit le CSV des sites (séparateur « ; », décimales à virgule)."""
    brut = Path(chemin).read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            texte = brut.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    lecteur = csv.DictReader(io.StringIO(texte), delimiter=";")
    champs = {norm(c): c for c in (lecteur.fieldnames or [])}

    def col(*noms):
        return next((champs[n] for n in noms if n in champs), None)

    c_op, c_lon, c_lat, c_dep = col("nom_op", "operateur"), col("longitude"), col("latitude"), col("insee_dep", "dep")
    c_4g, c_5g, c_35 = col("site_4g"), col("site_5g"), col("site_5g_3500_m_hz", "site_5g_3500_mhz")
    c_com = col("nom_com", "commune")
    if not (c_op and c_lon and c_lat):
        raise ValueError("Ce fichier ne ressemble pas à une liste de sites de l'Arcep (colonnes nom_op, longitude, latitude).")
    ops, lon, lat, drap, dep, com = [], [], [], [], [], []
    for ligne in lecteur:
        x, y = _nombre(ligne.get(c_lon, "")), _nombre(ligne.get(c_lat, ""))
        if not (np.isfinite(x) and np.isfinite(y)):
            continue
        b = 0
        if c_4g and str(ligne.get(c_4g, "")).strip() == "1":
            b |= BIT_4G
        if c_5g and str(ligne.get(c_5g, "")).strip() == "1":
            b |= BIT_5G
        if c_35 and str(ligne.get(c_35, "")).strip() == "1":
            b |= BIT_5G_3500
        ops.append(str(ligne.get(c_op, "")).strip())
        lon.append(x)
        lat.append(y)
        drap.append(b)
        dep.append(str(ligne.get(c_dep, "") or "").strip())
        com.append(str(ligne.get(c_com, "") or "").strip() if c_com else "")
    noms, op_idx = np.unique(np.array(ops, dtype=object), return_inverse=True)
    deps, dep_idx = np.unique(np.array(dep, dtype=object), return_inverse=True)
    return {
        "lon": np.array(lon, dtype=np.float64), "lat": np.array(lat, dtype=np.float64), "op": op_idx.astype(np.int16),
        "drap": np.array(drap, dtype=np.uint8), "dep": dep_idx.astype(np.int16), "operateurs": [str(n) for n in noms],
        "deps": [str(d) for d in deps], "communes": com,
    }


FORMATS = (".csv", ".txt", ".tsv", ".geojson", ".json", ".gpkg", ".kml", ".kmz", ".zip", ".shp", ".xlsx", ".xls", ".ods")


def _colonne(noms, *candidats):
    n = {norm(c).replace(" ", "_"): c for c in noms}
    return next((n[c] for c in candidats if c in n), None)


def importer(chemin: Path, nom_couche: str = "") -> dict:
    """Lit un calque d'antennes du client, quel que soit son format :

    - tableur ou texte (CSV, TSV, TXT, XLSX, ODS) avec des colonnes de
      longitude et latitude (ou x et y avec le système en Lambert-93 ou UTM,
      deviné d'après les valeurs) ;
    - fichier géographique (GeoPackage, GeoJSON, KML/KMZ, Shapefile dans un
      .zip) : points, ou centre des formes si ce sont des polygones.

    Colonnes reconnues si elles existent (noms usuels, accents et
    majuscules ignorés) : opérateur, technologie ou site_4g / site_5g.
    Tout le reste est ignoré.
    """
    import geopandas as gpd
    import pandas as pd

    chemin = Path(chemin)
    ext = chemin.suffix.lower()
    if ext in (".csv", ".txt", ".tsv"):
        brut = chemin.read_bytes()
        texte = next((brut.decode(e) for e in ("utf-8-sig", "cp1252") if _decode_ok(brut, e)), brut.decode("latin-1"))
        sep = max((";", ",", "\t", "|"), key=lambda c: texte.splitlines()[0].count(c) if texte else 0)
        df = pd.read_csv(io.StringIO(texte), sep=sep, dtype=str)
        gdf = None
    elif ext in (".xlsx", ".xls", ".ods"):
        df = pd.read_excel(chemin, dtype=str)
        gdf = None
    else:
        source = f"/vsizip/{chemin}" if ext == ".zip" else str(chemin)
        gdf = gpd.read_file(source)
        if gdf.crs is None:
            gdf = gdf.set_crs(4326)
        gdf = gdf[~gdf.geometry.is_empty & gdf.geometry.notna()]
        geom = gdf.to_crs(3857).geometry.representative_point().to_crs(4326)
        df = pd.DataFrame(gdf.drop(columns="geometry"))
        df["__lon"], df["__lat"] = geom.x.values, geom.y.values
    if not len(df):
        raise ValueError("le fichier ne contient aucune antenne.")
    noms = list(df.columns)
    if gdf is None:
        c_lon = _colonne(noms, "longitude", "lon", "long", "lng", "x_wgs84")
        c_lat = _colonne(noms, "latitude", "lat", "y_wgs84")
        if c_lon and c_lat:
            lon, lat = df[c_lon].map(_nombre).to_numpy(float), df[c_lat].map(_nombre).to_numpy(float)
        else:
            c_x, c_y = _colonne(noms, "x", "coord_x", "easting"), _colonne(noms, "y", "coord_y", "northing")
            if not (c_x and c_y):
                raise ValueError("Colonnes de position introuvables : il faut longitude et latitude (ou x et y).")
            x, y = df[c_x].map(_nombre).to_numpy(float), df[c_y].map(_nombre).to_numpy(float)
            lon, lat = _vers_wgs84(x, y)
    else:
        lon, lat = df["__lon"].to_numpy(float), df["__lat"].to_numpy(float)
    ok = np.isfinite(lon) & np.isfinite(lat) & (np.abs(lon) <= 180) & (np.abs(lat) <= 90)
    if not ok.any():
        raise ValueError("Aucune position valide dans ce fichier.")
    df, lon, lat = df[ok].reset_index(drop=True), lon[ok], lat[ok]
    c_op = _colonne(noms, "nom_op", "operateur", "operator", "op", "exploitant", "opérateur")
    ops = df[c_op].fillna("").astype(str).str.strip().to_numpy(object) if c_op else np.full(len(df), nom_couche or "Antennes importées", dtype=object)
    drap = np.zeros(len(df), dtype=np.uint8)
    c4, c5, c35 = _colonne(noms, "site_4g", "4g"), _colonne(noms, "site_5g", "5g"), _colonne(noms, "site_5g_3500_m_hz", "5g_3500")
    c_tech = _colonne(noms, "techno", "technologie", "technologi", "technology", "systeme", "generation")
    if c4:
        drap |= np.where(df[c4].astype(str).str.strip().isin(["1", "True", "true", "oui", "OUI"]), BIT_4G, 0).astype(np.uint8)
    if c5:
        drap |= np.where(df[c5].astype(str).str.strip().isin(["1", "True", "true", "oui", "OUI"]), BIT_5G, 0).astype(np.uint8)
    if c35:
        drap |= np.where(df[c35].astype(str).str.strip().isin(["1", "True", "true", "oui", "OUI"]), BIT_5G_3500, 0).astype(np.uint8)
    if c_tech:
        t = df[c_tech].fillna("").astype(str).str.upper()
        drap |= np.where(t.str.contains("4G|LTE"), BIT_4G, 0).astype(np.uint8)
        drap |= np.where(t.str.contains("5G|NR"), BIT_5G, 0).astype(np.uint8)
        drap |= np.where(t.str.contains("3500|3,5|3.5"), BIT_5G_3500, 0).astype(np.uint8)
    if not (c4 or c5 or c35 or c_tech):
        drap |= BIT_4G  # technologie inconnue : on la range en 4G pour qu'elle s'affiche d'office
    noms_op, op_idx = np.unique(ops, return_inverse=True)
    return {"lon": lon, "lat": lat, "op": op_idx.astype(np.int16), "drap": drap, "dep": np.zeros(len(df), dtype=np.int16),
            "operateurs": [str(n) or "(sans nom)" for n in noms_op], "deps": [""], "communes": [""] * len(df)}


def _decode_ok(b: bytes, enc: str) -> bool:
    try:
        b.decode(enc)
        return True
    except UnicodeDecodeError:
        return False


def _vers_wgs84(x, y):
    """x et y sans système déclaré : Lambert-93 en métropole, sinon les
    projections UTM de l'outre-mer, choisies d'après l'ordre de grandeur."""
    from pyproj import Transformer

    xm, ym = np.nanmedian(x), np.nanmedian(y)
    if 100000 < xm < 1300000 and 6000000 < ym < 7200000:
        crs = 2154  # Lambert-93
    elif 7500000 < ym < 7800000:
        crs = 2975  # La Réunion
    elif 1500000 < ym < 2000000:
        crs = 5490  # Antilles
    elif 200000 < ym < 700000:
        crs = 2972  # Guyane
    elif 8500000 < ym < 8700000:
        crs = 4471  # Mayotte
    else:
        raise ValueError("x et y dans un système inconnu : ajoutez des colonnes longitude et latitude.")
    return Transformer.from_crs(crs, 4326, always_xy=True).transform(x, y)


def enregistrer(s: dict, cible: Path) -> None:
    np.savez_compressed(cible, lon=s["lon"], lat=s["lat"], op=s["op"], drap=s["drap"], dep=s["dep"],
                        operateurs=np.array(s["operateurs"], dtype=object), deps=np.array(s["deps"], dtype=object),
                        communes=np.array(s["communes"], dtype=object))


def charger(chemin: Path) -> dict:
    z = np.load(chemin, allow_pickle=True)
    return {k: (list(z[k]) if k in ("operateurs", "deps", "communes") else z[k]) for k in z.files}


def _points(s: dict, idx: np.ndarray) -> list:
    if not len(idx):
        return []
    cols = [np.round(s["lon"][idx], 5), np.round(s["lat"][idx], 5), s["op"][idx], s["drap"][idx]]
    return np.column_stack(cols).tolist()


def extraire(s: dict, emprise=None, dept: str | None = None) -> dict:
    """Sites d'une zone (emprise en degrés, et département pour l'outre-mer,
    dont le fichier regroupe toutes les îles), comptés par opérateur."""
    sel = np.ones(len(s["lon"]), dtype=bool)
    if emprise is not None:
        lo0, la0, lo1, la1 = emprise
        sel &= (s["lon"] >= lo0) & (s["lon"] <= lo1) & (s["lat"] >= la0) & (s["lat"] <= la1)
    if dept and str(dept) in OUTREMER and str(dept) in s["deps"]:
        sel &= s["dep"] == s["deps"].index(str(dept))
    idx = np.flatnonzero(sel)
    comptes = []
    for k, nom in enumerate(s["operateurs"]):
        m = s["op"][idx] == k
        if not m.any():
            continue
        d = s["drap"][idx][m]
        comptes.append({"operateur": nom, "sites": int(m.sum()), "4g": int(((d & BIT_4G) > 0).sum()),
                        "5g": int(((d & BIT_5G) > 0).sum()), "5g_3500": int(((d & BIT_5G_3500) > 0).sum())})
    comptes.sort(key=lambda c: -c["sites"])
    return {
        "operateurs": s["operateurs"],
        # Tableau compact : [lon, lat, opérateur, drapeaux] ; le navigateur
        # en fait les points de la carte (plus léger qu'un GeoJSON).
        "points": _points(s, idx),
        "comptes": comptes,
        "n": int(len(idx)),
    }
