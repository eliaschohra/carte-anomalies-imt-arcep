"""Comparer la couverture simulée à des mesures réelles (en cours de travail).

Les cartes de couverture sont des simulations. L'Arcep publie aussi des
mesures faites sur le terrain, test par test, avec la position, l'opérateur,
la technologie et le résultat :

- ses campagnes annuelles de qualité de service (data.arcep.fr, dossier
  mobile/mesures_qualite_arcep), mesurées par l'Arcep au point près ;
- les mesures de partenaires grand public (dossier
  mobile/mesures_crowdsourcing), plus nombreuses mais dont les positions
  sont souvent arrondies (0,01 degré, soit environ 1 km).

Les deux jeux suivent le même format : un CSV séparé par des points-virgules,
une ligne par test, avec latitude_start et longitude_start en WGS 84,
operator, techno_start, protocole et un indicateur de réussite propre à
chaque protocole. On en tire, pour chaque mesure, un verdict « réussi » ou
« échoué », puis on la place sur l'analyse ouverte : niveau de couverture
déclaré au pixel près, maille, et maille signalée ou non.

Une mesure contredit la carte quand elle échoue là où la couverture déclarée
est bonne ou très bonne, ou quand elle réussit là où aucune couverture n'est
déclarée. On compte ces contradictions dans les mailles signalées et
ailleurs : si les anomalies de l'outil correspondent à de vrais problèmes,
les contradictions doivent y être plus fréquentes.

    python -m carto_anomalies.mesures FICHIER.csv
"""

from __future__ import annotations

import gzip
import pickle
import re
import sys
import time
from pathlib import Path

import numpy as np

# Jeux connus, proposés dans l'outil. Les fichiers de l'Arcep passent par
# data.arcep.fr, qui renvoie vers son stockage.
SOURCES = [
    {
        "id": "qos_outremer_2025_habitations",
        "titre": "Campagne Arcep 2025, outre-mer, internet mobile (lieux de vie)",
        "detail": "Mesures de l'Arcep sur le terrain, dont La Réunion : pages web, vidéo, débits. Position au mètre près.",
        "url": "https://data.arcep.fr/mobile/mesures_qualite_arcep/2025/Outremer/2025_QoS_Outremer_data_habitations.csv",
        "territoires": ["974", "971", "972", "973", "977", "978"],
    },
    {
        "id": "qos_outremer_2025_transports",
        "titre": "Campagne Arcep 2025, outre-mer, internet mobile (transports)",
        "detail": "Mêmes tests, mesurés le long des routes.",
        "url": "https://data.arcep.fr/mobile/mesures_qualite_arcep/2025/Outremer/2025_QoS_Outremer_data_transports.csv",
        "territoires": ["974", "971", "972", "973", "977", "978"],
    },
    {
        "id": "qos_outremer_2026_habitations",
        "titre": "Campagne Arcep 2026, Antilles et Guyane, internet mobile",
        "detail": "Mesures de l'Arcep sur le terrain, sans La Réunion cette année.",
        "url": "https://data.arcep.fr/mobile/mesures_qualite_arcep/2026/Outremer/2026_QoS_Outremer_data_habitations.csv",
        "territoires": ["971", "972", "973", "977", "978"],
    },
    {
        "id": "qos_metropole_2025_habitations",
        "titre": "Campagne Arcep 2025, métropole, internet mobile (lieux de vie)",
        "detail": "Mesures de l'Arcep sur le terrain en métropole. Fichier d'environ 90 Mo.",
        "url": "https://data.arcep.fr/mobile/mesures_qualite_arcep/2025/Metropole/2025_QoS_Metropole_data_habitations.csv",
        "territoires": ["metropole"],
    },
    {
        "id": "crowd_2026_t2_ookla",
        "titre": "Mesures grand public, deuxième trimestre 2026 (Ookla)",
        "detail": "Tests de débit faits par les utilisateurs. Positions arrondies à environ 1 km.",
        "url": "https://data.arcep.fr/mobile/mesures_crowdsourcing/2026_T2/2026_T2_crowd_Ookla.csv",
        "territoires": ["metropole"],
    },
    {
        "id": "crowd_2026_t2_speedchecker",
        "titre": "Mesures grand public, deuxième trimestre 2026 (Speedchecker)",
        "detail": "Petit jeu de tests de débit faits par les utilisateurs.",
        "url": "https://data.arcep.fr/mobile/mesures_crowdsourcing/2026_T2/2026_T2_crowd_Speedchecker.csv",
        "territoires": ["metropole"],
    },
]

# Codes opérateur des noms de fichiers de couverture et noms utilisés dans
# les fichiers de mesures (en minuscules, sans accents).
OPERATEURS = {
    "OF": ["orange"],
    "ORANGE": ["orange"],
    "SFR": ["sfr"],
    "SRR": ["srr", "sfr"],
    "FREE": ["free"],
    "TELC": ["free", "telco"],
    "BOUY": ["bouygues"],
    "BYT": ["bouygues"],
    "ZEOP": ["zeop"],
    "DIGI": ["digicel"],
    "MAOR": ["maore"],
}

COLONNES = {
    "lat": ["latitude_start", "latitude", "lat", "y"],
    "lon": ["longitude_start", "longitude", "lon", "lng", "x"],
    "operateur": ["operator", "operateur", "nom_operateur"],
    "techno": ["techno_start", "techno", "technologie", "network_type"],
    "protocole": ["protocole", "protocol", "test_type"],
    "debit": ["bitrate_dl"],
}
# Indicateurs de réussite, dans l'ordre où on les cherche : un seul est rempli
# par ligne selon le protocole du test.
DRAPEAUX = [
    "download_ok",
    "dl_superior_3mbps",
    "loaded_in_less_10_secondes",
    "quality_correct",
    "upload_ok",
    "ping_result",
    "crspa",
    "sms_success",
    "bilan",
]
DEBIT_MIN = 3.0  # Mbit/s, le seuil des campagnes de l'Arcep pour un débit correct


def _norm(s: str) -> str:
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFD", str(s).lower()) if unicodedata.category(c) != "Mn").strip()


def _separateur(chemin: Path) -> str:
    with open(chemin, "rb") as f:
        tete = f.readline().decode("utf-8", "replace")
    return ";" if tete.count(";") >= tete.count(",") else ","


def lire(chemin: Path) -> dict:
    """Lit un fichier de mesures et garde, pour chaque test localisé : la
    position, l'opérateur, la technologie, le protocole et le verdict."""
    import pandas as pd

    chemin = Path(chemin)
    sep = _separateur(chemin)
    tete = pd.read_csv(chemin, sep=sep, nrows=0, encoding="utf-8", encoding_errors="replace")
    noms = {_norm(c): c for c in tete.columns}

    def trouver(cands):
        return next((noms[c] for c in cands if c in noms), None)

    cols = {k: trouver(v) for k, v in COLONNES.items()}
    if not cols["lat"] or not cols["lon"]:
        raise ValueError("Pas de colonnes de latitude et de longitude dans ce fichier.")
    drapeaux = [noms[d] for d in DRAPEAUX if d in noms]
    garder = [c for c in [*cols.values(), *drapeaux] if c]
    df = pd.read_csv(chemin, sep=sep, usecols=garder, dtype=str, encoding="utf-8", encoding_errors="replace", low_memory=False)

    def nombre(serie):
        return pd.to_numeric(serie.str.replace(",", ".", regex=False), errors="coerce")

    lat = nombre(df[cols["lat"]]).to_numpy(float)
    lon = nombre(df[cols["lon"]]).to_numpy(float)
    ok = np.full(len(df), np.nan)
    for d in drapeaux:
        v = nombre(df[d]).to_numpy(float)
        prend = np.isnan(ok) & np.isin(v, (0.0, 1.0))
        ok[prend] = v[prend]
    if cols["debit"]:
        debit = nombre(df[cols["debit"]]).to_numpy(float)
        prend = np.isnan(ok) & ~np.isnan(debit)
        ok[prend] = (debit[prend] >= DEBIT_MIN).astype(float)
    techno = df[cols["techno"]].fillna("").to_numpy(str) if cols["techno"] else np.full(len(df), "")
    ok[np.char.lower(techno.astype(str)) == "pas de service"] = 0.0

    garde = np.isfinite(lat) & np.isfinite(lon) & ~np.isnan(ok) & (np.abs(lat) <= 90) & (np.abs(lon) <= 180)

    def texte(cle):
        if not cols[cle]:
            return np.full(int(garde.sum()), "")
        return df[cols[cle]].fillna("").astype(str).str.strip().to_numpy()[garde]

    # Précision des positions : les mesures grand public sont souvent
    # arrondies au centième de degré, ce qui change ce qu'on peut en dire.
    decimales = df[cols["lat"]].dropna().astype(str).str.split(r"[.,]").str[1].str.len()
    prec = float(decimales.median()) if len(decimales) else 6.0
    return {
        "lat": lat[garde],
        "lon": lon[garde],
        "ok": ok[garde].astype(bool),
        "operateur": texte("operateur"),
        "techno": texte("techno"),
        "protocole": texte("protocole"),
        "n_lignes": int(len(df)),
        "decimales": prec,
        "nom": chemin.name,
    }


def resume(m: dict) -> dict:
    def compte(a):
        v, n = np.unique(a, return_counts=True)
        return [{"valeur": str(x), "n": int(k)} for x, k in sorted(zip(v, n), key=lambda t: -t[1]) if str(x)]

    return {
        "nom": m["nom"],
        "n": int(len(m["lat"])),
        "n_lignes": m["n_lignes"],
        "reussis": int(m["ok"].sum()),
        "operateurs": compte(m["operateur"]),
        "technos": compte(m["techno"]),
        "protocoles": compte(m["protocole"]),
        "precision_m": round(111_000 * 10 ** -m["decimales"]) if m["decimales"] < 4 else None,
        "emprise": [float(m["lon"].min()), float(m["lat"].min()), float(m["lon"].max()), float(m["lat"].max())] if len(m["lat"]) else None,
    }


def enregistrer(m: dict, chemin: Path) -> None:
    tmp = Path(str(chemin) + ".tmp")
    with gzip.open(tmp, "wb", compresslevel=3) as f:
        pickle.dump(m, f, protocol=pickle.HIGHEST_PROTOCOL)
    tmp.replace(chemin)


def charger(chemin: Path) -> dict:
    with gzip.open(chemin, "rb") as f:
        return pickle.load(f)


def operateur_par_defaut(analyse, m: dict) -> str | None:
    """L'opérateur des mesures qui correspond à la carte ouverte, d'après le
    code du nom de fichier (ZEOP, OF, SRR...) ou son attribut."""
    nom = Path(str(getattr(analyse.jeu, "chemin", ""))).stem.upper()
    code = next((c for c in OPERATEURS if re.search(rf"_{c}_", f"_{nom}_")), None)
    cands = OPERATEURS.get(code, []) + [_norm(analyse.jeu.attributs.get("operateur_commercial", ""))]
    presents = {_norm(o): o for o in np.unique(m["operateur"])}
    for c in cands:
        for n, o in presents.items():
            if c and (n == c or n.startswith(c)):
                return o
    return None


def comparer(analyse, m: dict, operateur: str | None = None, techno: str | None = None, protocoles=None, max_points: int = 20000) -> dict:
    """Place chaque mesure sur l'analyse : niveau déclaré au pixel près,
    maille, maille signalée ou non, et contradiction avec la carte."""
    t0 = time.time()
    sel = np.ones(len(m["lat"]), dtype=bool)
    if operateur:
        sel &= m["operateur"] == operateur
    if techno:
        sel &= m["techno"] == techno
    if protocoles:
        sel &= np.isin(m["protocole"], list(protocoles))
    lon, lat, ok = m["lon"][sel], m["lat"][sel], m["ok"][sel]
    proto = m["protocole"][sel]

    x, y = analyse.jeu.depuis_wgs84().transform(lon, lat)
    x, y = np.asarray(x, float), np.asarray(y, float)
    g = analyse.grille
    col = np.floor((x - g.x0) / g.res).astype(np.int64)
    lig = np.floor((g.y1 - y) / g.res).astype(np.int64)
    dedans = (col >= 0) & (col < g.W) & (lig >= 0) & (lig < g.H)
    niveau = np.full(len(x), -1, dtype=np.int16)
    niveau[dedans] = analyse.L[lig[dedans], col[dedans]]
    # L'absence de couverture reliée au bord de la carte est marquée comme
    # « extérieur » pour l'analyse (la mer). Une mesure y a forcément été faite
    # à terre : pour elle, c'est simplement « pas de couverture ».
    niveau[niveau == 254] = 0
    if analyse.zone is not None:
        import shapely

        dedans &= shapely.contains_xy(analyse.zone, x, y)

    # Maille de chaque mesure, et maille signalée ou non.
    ids = analyse.R.ids
    ordre = np.argsort(ids)
    mid = analyse.maillage.indice(x, y)
    pos = np.searchsorted(ids[ordre], mid)
    pos = np.clip(pos, 0, len(ids) - 1)
    trouve = ids[ordre][pos] == mid
    i_maille = np.where(trouve, ordre[pos], -1)
    dedans &= i_maille >= 0
    p = analyse.proba
    seuil = float(analyse.params.seuil)
    signalee = np.zeros(len(x), dtype=bool)
    signalee[dedans] = p[i_maille[dedans]] >= seuil

    couvert = niveau >= 2  # bonne ou très bonne couverture déclarée
    contredit = (~ok & couvert) | (ok & (niveau == 0))
    d = dedans

    def taux(masque):
        n = int(masque.sum())
        return {"n": n, "echecs": int((~ok & masque).sum()), "contradictions": int((contredit & masque).sum()), "part": round(float((contredit & masque).sum()) / n, 4) if n else None}

    par_niveau = []
    for k, nom in ((3, "Très bonne couverture"), (2, "Bonne couverture"), (1, "Couverture limitée"), (0, "Pas de couverture")):
        msk = d & (niveau == k)
        n = int(msk.sum())
        par_niveau.append({"niveau": k, "nom": nom, "n": n, "reussis": int((ok & msk).sum()), "part_reussite": round(float((ok & msk).sum()) / n, 4) if n else None})

    # Mailles signalées qui portent le plus de contradictions.
    mailles = []
    if d.any():
        im = i_maille[d & contredit & signalee]
        if len(im):
            v, n = np.unique(im, return_counts=True)
            for i, k in sorted(zip(v.tolist(), n.tolist()), key=lambda t: -t[1])[:15]:
                tot = int((d & (i_maille == i)).sum())
                mailles.append({"maille": int(i), "contradictions": int(k), "mesures": tot, "score": round(float(p[i]), 3)})

    idx = np.flatnonzero(d)
    if len(idx) > max_points:
        # Les contradictions d'abord, puis un échantillon régulier du reste.
        prio = idx[contredit[idx]]
        reste = idx[~contredit[idx]]
        reste = reste[:: max(1, len(reste) // max(1, max_points - len(prio)))]
        idx = np.concatenate([prio, reste])[:max_points]
    noms_niv = {-1: "", 0: "aucune", 1: "limitée", 2: "bonne", 3: "très bonne"}
    feats = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [round(float(lon[j]), 6), round(float(lat[j]), 6)]},
            "properties": {"ok": bool(ok[j]), "c": bool(contredit[j]), "n": noms_niv.get(int(niveau[j]), ""), "p": str(proto[j]), "m": int(i_maille[j]), "s": bool(signalee[j])},
        }
        for j in idx
    ]
    return {
        "operateur": operateur,
        "techno": techno,
        "n_selection": int(sel.sum()),
        "n_sur_carte": int(d.sum()),
        "reussis": int((ok & d).sum()),
        "signalees": taux(d & signalee),
        "ailleurs": taux(d & ~signalee),
        "par_niveau": par_niveau,
        "mailles": mailles,
        "points": {"type": "FeatureCollection", "features": feats},
        "affiches": len(feats),
        "duree_s": round(time.time() - t0, 2),
    }


def main():
    m = lire(Path(sys.argv[1]))
    r = resume(m)
    print(f"{r['n']} mesures localisées sur {r['n_lignes']} lignes, {r['reussis']} réussies")
    print("opérateurs :", ", ".join(f"{o['valeur']} ({o['n']})" for o in r["operateurs"][:8]))
    print("technologies :", ", ".join(f"{o['valeur']} ({o['n']})" for o in r["technos"][:6]))
    print("protocoles :", ", ".join(f"{o['valeur']} ({o['n']})" for o in r["protocoles"][:8]))
    if r["precision_m"]:
        print(f"positions arrondies, environ {r['precision_m']} m")


if __name__ == "__main__":
    main()
