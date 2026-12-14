#!/usr/bin/env bash
# =============================================================================
# France entière : cartes 4G de métropole des quatre opérateurs, chacune avec
# les seuils par défaut (qui servent aussi au préréglage « Général »), avec
# « Optimisé » et avec « Défauts de fabrication », en mailles de 1 000 m.
#
# À lancer sur le serveur, depuis /opt/carto/projet, sous l'utilisateur carto
# (voir README.md, « Calculer la France entière ») :
#
#     bash deploiement/calculer_france.sh [TRIMESTRE] [OPÉRATEURS...]
#
#     TRIMESTRE    2026_T2 par défaut
#     OPÉRATEURS   OF SFR0 BOUY FREE par défaut (codes des fichiers de l'Arcep)
#
# Les cartes déjà téléchargées et les calculs déjà faits sont gardés : relancé
# après une coupure, le script reprend là où il s'était arrêté. Chaque France
# apparaît dans l'outil dès qu'elle est finie.
# =============================================================================
set -u
TRIMESTRE="${1:-2026_T2}"
shift || true
OPERATEURS=("$@")
[ ${#OPERATEURS[@]} -gt 0 ] || OPERATEURS=(OF SFR0 BOUY FREE)
PAS=1000
PRESETS=("" optimise artefacts)

cd "$(dirname "$0")/.."
PY="${PY:-/opt/carto/venv/bin/python}"
[ -x "$PY" ] || PY=python3
B="https://data.arcep.fr/mobile/couvertures_theoriques/$TRIMESTRE/Metropole/00_Metropole"
mkdir -p donnees

for op in "${OPERATEURS[@]}"; do
  nom="${TRIMESTRE}_couv_Metropole_${op}_4G_data"
  if [ ! -f "donnees/$nom.gpkg" ]; then
    echo "$(date +%T) téléchargement de $nom"
    tmp="$(mktemp -d)"
    if curl -fsSL "$B/$nom.gpkg.7z" -o "$tmp/$nom.gpkg.7z"; then
      7z e -y -o"donnees" "$tmp/$nom.gpkg.7z" >/dev/null
    else
      echo "  introuvable sur data.arcep.fr, ignoré"
    fi
    rm -rf "$tmp"
  fi
  [ -f "donnees/$nom.gpkg" ] || continue
  for preset in "${PRESETS[@]}"; do
    echo "$(date +%T) === $nom, ${preset:-réglages par défaut}"
    if [ -n "$preset" ]; then
      "$PY" -m carto_anomalies.national "donnees/$nom.gpkg" --pas "$PAS" --preset "$preset"
    else
      "$PY" -m carto_anomalies.national "donnees/$nom.gpkg" --pas "$PAS"
    fi
  done
done
echo "$(date +%T) France entière terminée"
