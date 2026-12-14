"""Refait toute la chaîne après l'ajout de fichiers dans donnees/.

    python outils/tout_refaire.py

1. décompresse les archives .7z de l'Arcep posées dans donnees/ (si py7zr
   est installé, sinon il faut les décompresser à la main) et range les
   photos ;
2. précalcule l'analyse de chaque carte, ses comparaisons avec les autres
   cartes du même territoire et de la même technologie, et son contexte
   (bâti et relief de l'IGN, téléchargés une fois) ;
3. relance les expériences sur la carte de référence, en la comparant aux
   autres opérateurs et aux trimestres précédents ;
4. reconstruit le dossier PDF et les pages du site.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
DONNEES = RACINE / "donnees"
REFERENCE = "2026_T2_couv_974_ZEOP_4G_data.gpkg"


def lancer(*args):
    print(">", " ".join(map(str, args)))
    subprocess.run([sys.executable, *map(str, args)], cwd=RACINE, check=True)


def main():
    for archive in DONNEES.glob("*.7z"):
        try:
            import py7zr

            with py7zr.SevenZipFile(archive) as z:
                z.extractall(DONNEES)
            print("décompressé :", archive.name)
        except ImportError:
            print("py7zr absent : décompressez", archive.name, "à la main (ou pip install py7zr)")
    ref = DONNEES / REFERENCE
    autres = sorted(f for f in DONNEES.glob("*_couv_974_*_4G_data.gpkg") if f.name != REFERENCE)
    lancer("-m", "carto_anomalies.precalcul", DONNEES, "--refaire", "--contexte")
    lancer("-m", "carto_anomalies.experiences", ref, "--sortie", "resultats", "--figures", "dossier/figures", "--references", *autres)
    lancer("outils/construire.py")


if __name__ == "__main__":
    main()
