#!/usr/bin/env bash
# macOS : double-cliquer sur ce fichier dans le Finder ouvre un Terminal et
# lance l'outil (voir lancer.sh).
cd "$(dirname "$0")"
exec bash ./lancer.sh "$@"
