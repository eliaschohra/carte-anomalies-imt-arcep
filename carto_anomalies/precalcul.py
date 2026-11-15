"""Analyses précalculées.

Sur un petit serveur (1 Go de mémoire), analyser toute La Réunion à 10 m
monte à environ 1,1 Go au pic, à cause des composantes connexes sur 37
millions de pixels. On calcule donc une fois, sur un PC, l'analyse complète
de chaque fichier, et on l'enregistre compressée. Le serveur la recharge en
quelques secondes ; seules les sélections plus petites sont calculées en
direct.

    python -m carto_anomalies.precalcul donnees/ --sortie donnees/precalcul/
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import pickle
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

from .lecture import lire_couverture
from .pipeline import Analyse, Parametres, analyser

VERSION = 8  # à incrémenter dès que le calcul change, pour invalider les anciens fichiers


def empreinte(chemin: Path) -> str:
    """Identifie un fichier par son nom et sa taille, sans le relire. On
    n'utilise pas la date : un même fichier retéléchargé sur le serveur doit
    retrouver son précalcul."""
    st = chemin.stat()
    return hashlib.sha1(f"{chemin.name}|{st.st_size}|{VERSION}".encode()).hexdigest()[:12]


def chemin_cache(dossier: Path, gpkg: Path) -> Path:
    return dossier / f"{gpkg.stem}.{empreinte(gpkg)}.analyse.gz"


def chemin_variante(dossier: Path, gpkg: Path, cle: str) -> Path:
    """Analyse préparée d'une carte nationale pour une taille de mailles
    (cle = p1000, p500-s1a2b3c...) : plusieurs peuvent coexister."""
    return dossier / f"{gpkg.stem}.{empreinte(gpkg)}.{cle}.analyse.gz"


def chemin_infos(cible: Path) -> Path:
    """Petit fichier lisible sans ouvrir l'analyse : taille des mailles,
    nombre de mailles, date et durée du calcul, durée d'ouverture."""
    return cible.with_name(cible.name[: -len(".analyse.gz")] + ".infos.json")


def lire_infos(cible: Path) -> dict:
    import json

    try:
        return json.loads(chemin_infos(cible).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ecrire_infos(cible: Path, infos: dict) -> None:
    import json

    try:
        tout = {**lire_infos(cible), **infos}
        chemin_infos(cible).write_text(json.dumps(tout, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def variantes(dossiers: list[Path], gpkg: Path) -> list[dict]:
    """Analyses préparées d'une carte, toutes tailles de mailles confondues.
    L'analyse d'avant les variantes (sans clé dans le nom) a cle = None."""
    vues, sortie = set(), []
    debut = f"{gpkg.stem}.{empreinte(gpkg)}."
    for d in dossiers:
        if not d.exists():
            continue
        for f in d.glob(debut + "*analyse.gz"):
            reste = f.name[len(debut) : -len("analyse.gz")].rstrip(".")
            cle = reste or None
            if cle in vues or (cle is not None and not cle.startswith("p")):
                continue
            vues.add(cle)
            st = f.stat()
            sortie.append({"cle": cle, "chemin": f, "mtime": st.st_mtime, "taille": st.st_size, **lire_infos(f)})
    sortie.sort(key=lambda v: v["mtime"], reverse=True)
    return sortie


def enregistrer(a: Analyse, cible: Path, infos: dict | None = None):
    # On n'enregistre pas les polygones : ils sont dans le .gpkg et on les
    # relira seulement si quelqu'un demande une sélection plus fine.
    jeu_leger = replace(a.jeu, parts=np.empty(0, dtype=object), niveau=np.empty(0, dtype=np.uint8), arbre=None)
    leger = replace(a, jeu=jeu_leger)
    contenu = {"analyse": leger, "image": a.image(), "version": VERSION}
    cible.parent.mkdir(parents=True, exist_ok=True)
    # Écrit à côté puis renommé : le site peut lister les analyses pendant
    # qu'une France entière s'enregistre.
    tmp = cible.with_name(cible.name + ".tmp")
    with gzip.open(tmp, "wb", compresslevel=6) as f:
        pickle.dump(contenu, f, protocol=pickle.HIGHEST_PROTOCOL)
    if infos:
        ecrire_infos(cible, infos)
    tmp.replace(cible)


class _Lecteur(pickle.Unpickler):
    """Relit aussi les analyses nationales enregistrées par
    « python -m carto_anomalies.national » avant la correction : leurs classes
    y étaient rangées sous __main__, qui n'existe pas dans le serveur web."""

    def find_class(self, module, name):
        if module == "__main__":
            from . import national

            if hasattr(national, name):
                return getattr(national, name)
        return super().find_class(module, name)


def charger(cible: Path):
    with gzip.open(cible, "rb") as f:
        contenu = _Lecteur(f).load()
    if contenu.get("version") != VERSION:
        raise ValueError("Précalcul d'une ancienne version")
    return contenu["analyse"], contenu["image"]


def _cle(gpkg: Path):
    """(département, technologie) lus dans le nom normalisé des fichiers Arcep,
    par exemple 2026_T2_couv_974_ZEOP_4G_data -> ("974", "4G")."""
    morceaux = gpkg.stem.split("_")
    return (morceaux[3], morceaux[5]) if len(morceaux) >= 7 and morceaux[2] == "couv" else None


def comparer_voisins(an, gpkg: Path, tous: list[Path]):
    """Compare l'analyse à toutes les cartes du même territoire et de la même
    technologie (autres opérateurs, autres trimestres)."""
    from .comparaison import comparer

    resumes = []
    for autre in tous:
        if autre == gpkg or _cle(autre) is None or _cle(autre) != _cle(gpkg):
            continue
        jr = lire_couverture(autre)
        resumes.append({k: v for k, v in comparer(an, jr).items() if k != "delta_qualite"})
        del jr
    return resumes


def contexte_pour(an, gpkg: Path, dossier: Path):
    """Bâti et relief de la carte, téléchargés une fois puis gardés dans
    donnees/contexte. Renvoie None (avec un message) si le réseau manque."""
    from . import contexte as C

    try:
        ctx = C.chercher([dossier], gpkg, an.grille.emprise)
        if ctx is None:
            print(f"  contexte de {gpkg.name} : téléchargement du bâti et du relief (IGN)...")
            ctx = C.calculer(an.grille.emprise, an.jeu.crs, lambda m, f: print(f"\r  {m} {100 * f:.0f} %   ", end="", flush=True))
            print()
            C.enregistrer(ctx, C.chemin_cache(dossier, gpkg, an.grille.emprise))
        return C.par_maille(ctx, an.maillage, an.R.ids)
    except Exception as e:
        print(f"  contexte indisponible pour {gpkg.name} : {e}")
        return None


def main():
    ap = argparse.ArgumentParser(description="Précalcule l'analyse complète de chaque .gpkg d'un dossier.")
    ap.add_argument("dossier")
    ap.add_argument("--sortie", default=None)
    ap.add_argument("--refaire", action="store_true", help="recalcule même si le précalcul existe (après ajout de fichiers)")
    ap.add_argument("--contexte", action="store_true", help="ajoute le bâti et le relief de l'IGN (accès Internet nécessaire)")
    a = ap.parse_args()
    dossier = Path(a.dossier)
    sortie = Path(a.sortie) if a.sortie else dossier / "precalcul"
    from .national import TAILLE_NATIONALE_MO

    tous = sorted(dossier.rglob("*.gpkg"))
    for gpkg in tous:
        cible = chemin_cache(sortie, gpkg)
        if gpkg.stat().st_size > TAILLE_NATIONALE_MO * 1024 * 1024:
            # Carte nationale : trop grande pour ce calcul d'un bloc, elle a
            # son propre calcul, tuile par tuile (plusieurs heures, à lancer
            # à part et une seule fois : python -m carto_anomalies.national).
            print(f"carte nationale, calculée à part : {gpkg.name}" + ("" if cible.exists() else " (pas encore préparée)"))
            tous = [g for g in tous if g != gpkg]
            continue
        if cible.exists() and not a.refaire:
            print(f"déjà fait : {gpkg.name}")
            continue
        t = time.time()
        an = analyser(lire_couverture(gpkg), None, Parametres())
        an.comparaisons = comparer_voisins(an, gpkg, tous)
        if a.contexte:
            an.contexte = contexte_pour(an, gpkg, dossier)
        enregistrer(an, cible)
        print(f"{gpkg.name} : {len(an.R.ids)} mailles, {cible.stat().st_size / 1e6:.1f} Mo, {time.time() - t:.0f} s")


if __name__ == "__main__":
    main()
