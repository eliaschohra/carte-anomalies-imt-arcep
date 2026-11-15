@echo off
rem Lance l'interface. Au premier lancement, crée un environnement .venv et
rem installe les paquets (quelques minutes), ensuite c'est immédiat.
cd /d "%~dp0"
if not exist .venv (
    echo Creation de l'environnement Python...
    py -m venv .venv || python -m venv .venv
    .venv\Scripts\python -m pip install --upgrade pip
    .venv\Scripts\python -m pip install -r requirements.txt
)
.venv\Scripts\python -m carto_anomalies.app %*
pause
