"""Fond photo à la date de la carte.

Une carte de couverture décrit le réseau à la fin d'un trimestre. Pour juger
une anomalie, il vaut mieux voir le terrain tel qu'il était à cette date :
un lotissement construit depuis peut expliquer, ou au contraire masquer, un
découpage. L'IGN publie, en plus de la photo aérienne la plus récente, des
mosaïques plus anciennes, une par millésime.

On ne fige pas la liste de ces couches dans le code : on lit une fois par jour
le catalogue (GetCapabilities) du service WMTS de la Géoplateforme, on garde
les couches de photos aériennes datées qui couvrent l'endroit de la carte, et
on prend le millésime le plus proche de la date de la carte, en préférant un
millésime antérieur ou égal (la photo existait au moment de la carte). Les
photos ne sont pas refaites chaque trimestre : on obtient le millésime le plus
proche, pas forcément le même trimestre.

Si le catalogue est injoignable, on revient à la photo la plus récente.
"""

from __future__ import annotations

import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET

CAPACITES = "https://data.geopf.fr/wmts?SERVICE=WMTS&REQUEST=GetCapabilities&VERSION=1.0.0"
PAR_DEFAUT = "ORTHOIMAGERY.ORTHOPHOTOS"
DUREE_CACHE = 24 * 3600
NS = {"w": "http://www.opengis.net/wmts/1.0", "ows": "http://www.opengis.net/ows/1.1"}

_cache = {"quand": 0.0, "couches": None}
_verrou = threading.Lock()


def _annee(identifiant: str) -> int | None:
    """Dernière année écrite dans le nom : ORTHOPHOTOS2000-2005 donne 2005."""
    annees = re.findall(r"(?:19|20)\d{2}", identifiant)
    return int(annees[-1]) if annees else None


def couches_datees(force: bool = False) -> list[dict]:
    """Couches de photos aériennes datées : identifiant, année, emprise."""
    with _verrou:
        if not force and _cache["couches"] is not None and time.time() - _cache["quand"] < DUREE_CACHE:
            return _cache["couches"]
        couches = []
        try:
            req = urllib.request.Request(CAPACITES, headers={"User-Agent": "carto-anomalies (IMT Atlantique pour l'Arcep)"})
            with urllib.request.urlopen(req, timeout=30) as r:
                racine = ET.fromstring(r.read())
            for couche in racine.iter(f"{{{NS['w']}}}Layer"):
                ident = couche.findtext("ows:Identifier", namespaces=NS) or ""
                # Photos aériennes en couleurs naturelles seulement : pas
                # d'infrarouge (IRC), pas de couches sans date.
                if not ident.startswith("ORTHOIMAGERY.ORTHO") or "IRC" in ident.upper():
                    continue
                annee = _annee(ident)
                if annee is None:
                    continue
                formats = [f.text for f in couche.findall("w:Format", NS)]
                jeux = [t.findtext("w:TileMatrixSet", namespaces=NS) for t in couche.findall("w:TileMatrixSetLink", NS)]
                if "PM" not in jeux:
                    continue
                bb = couche.find("ows:WGS84BoundingBox", NS)
                if bb is None:
                    continue
                x0, y0 = map(float, bb.findtext("ows:LowerCorner", namespaces=NS).split())
                x1, y1 = map(float, bb.findtext("ows:UpperCorner", namespaces=NS).split())
                couches.append({
                    "id": ident,
                    "annee": annee,
                    "emprise": (x0, y0, x1, y1),
                    "format": "image/jpeg" if "image/jpeg" in formats else (formats[0] if formats else "image/jpeg"),
                })
        except Exception:
            couches = []
        _cache.update(quand=time.time(), couches=couches)
        return couches


# Selon l'Arcep, une carte datée de la fin d'un trimestre décrit un réseau
# simulé à partir de données recueillies plus tôt : environ deux semestres
# avant la date affichée. On cherche donc la photo trois semestres avant la
# date de la carte (« S-3 »), pour voir le terrain tel qu'il était quand les
# données ont été produites. Une seule constante à changer si besoin.
DECALAGE_MOIS = 18


def annee_reference(date: str | None) -> int | None:
    """Année de la photo à chercher : date de la carte moins DECALAGE_MOIS."""
    m = re.match(r"(\d{4})-(\d{2})", date or "") or re.match(r"(\d{4})", date or "")
    if not m:
        return None
    an, mois = int(m.group(1)), int(m.group(2)) if m.lastindex and m.lastindex >= 2 else 12
    total = an * 12 + (mois - 1) - DECALAGE_MOIS
    return total // 12


def millesime(date: str | None, lon: float, lat: float) -> dict:
    """Couche photo la plus proche de la date de la carte, à cet endroit.

    Renvoie {"id", "annee", "format"} ; annee vaut None pour la photo la plus
    récente (quand aucune couche datée ne convient)."""
    defaut = {"id": PAR_DEFAUT, "annee": None, "format": "image/jpeg"}
    an = annee_reference(date)
    if an is None:
        return defaut
    ici = [c for c in couches_datees() if c["emprise"][0] <= lon <= c["emprise"][2] and c["emprise"][1] <= lat <= c["emprise"][3]]
    if not ici:
        return defaut
    # Carte plus récente que le dernier millésime daté : la photo actuelle
    # est alors la plus proche de la date de la carte.
    if max(c["annee"] for c in ici) < an - 1:
        return defaut
    avant = [c for c in ici if c["annee"] <= an]
    c = max(avant, key=lambda c: c["annee"]) if avant else min(ici, key=lambda c: c["annee"])
    return {"id": c["id"], "annee": c["annee"], "format": c["format"]}


def disponibles(lon: float, lat: float) -> list[dict]:
    """Toutes les photos datées qui couvrent ce point, de la plus récente à
    la plus ancienne (une par année)."""
    ici = [c for c in couches_datees() if c["emprise"][0] <= lon <= c["emprise"][2] and c["emprise"][1] <= lat <= c["emprise"][3]]
    par_annee = {}
    for c in sorted(ici, key=lambda c: (c["annee"], -len(c["id"]))):
        par_annee[c["annee"]] = {"id": c["id"], "annee": c["annee"], "format": c["format"]}
    return [par_annee[a] for a in sorted(par_annee, reverse=True)]


if __name__ == "__main__":
    for c in sorted(couches_datees(), key=lambda c: c["annee"]):
        print(c["annee"], c["id"], c["emprise"])
    print("La Réunion, 2026-06-30 :", millesime("2026-06-30", 55.53, -21.13))
