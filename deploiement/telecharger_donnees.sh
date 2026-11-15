#!/usr/bin/env bash
# Télécharge les cartes de couverture de La Réunion depuis data.arcep.fr et
# les décompresse. Les fichiers déjà présents ne sont pas retéléchargés.
# Usage : bash telecharger_donnees.sh <dossier>
set -euo pipefail
DEST="${1:-donnees}"
mkdir -p "$DEST"
BASE_URL=https://data.arcep.fr/mobile/couvertures_theoriques
FICHIERS=(
  2026_T2/Outremer/974_LaReunion/2026_T2_couv_974_ZEOP_4G_data
  2026_T2/Outremer/974_LaReunion/2026_T2_couv_974_ZEOP_5G_data
  2026_T2/Outremer/974_LaReunion/2026_T2_couv_974_OF_4G_data
  2026_T2/Outremer/974_LaReunion/2026_T2_couv_974_SRR_4G_data
  2026_T2/Outremer/974_LaReunion/2026_T2_couv_974_TELC_4G_data
  2026_T1/Outremer/974_LaReunion/2026_T1_couv_974_ZEOP_4G_data
  2025_T4/Outremer/974_LaReunion/2025_T4_couv_974_ZEOP_4G_data
)
for f in "${FICHIERS[@]}"; do
  nom="$(basename "$f").gpkg"
  if [ -f "$DEST/$nom" ]; then echo "déjà présent : $nom"; continue; fi
  echo "téléchargement : $nom"
  if curl -fsSL "$BASE_URL/$f.gpkg.7z" -o "/tmp/$nom.7z"; then
    7z e -y -o"$DEST" "/tmp/$nom.7z" >/dev/null && rm -f "/tmp/$nom.7z"
  else
    echo "  introuvable sur data.arcep.fr, ignoré"
  fi
done
