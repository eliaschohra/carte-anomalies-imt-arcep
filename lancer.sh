#!/usr/bin/env bash
# Lance l'interface sur macOS ou Linux (équivalent de lancer.bat sous Windows).
# Au premier lancement, crée un environnement .venv et installe les paquets
# (quelques minutes), ensuite c'est immédiat. Le navigateur s'ouvre sur
# http://127.0.0.1:8050 ; Ctrl+C dans ce terminal arrête l'outil.
set -e
cd "$(dirname "$0")"

# Python 3.11 ou plus récent : le python3 livré avec macOS est souvent trop
# ancien (3.9), on cherche donc d'abord une version récente.
PY=""
for p in python3.13 python3.12 python3.11 python3; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY="$p"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Il faut Python 3.11 ou plus récent."
  echo "  macOS : installez-le depuis https://www.python.org/downloads/ (ou : brew install python@3.12)"
  echo "  Linux : sudo apt install python3 python3-venv"
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "Création de l'environnement Python avec $("$PY" --version)..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
fi
exec .venv/bin/python -m carto_anomalies.app "$@"
