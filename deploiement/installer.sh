#!/usr/bin/env bash
# =============================================================================
# Installation de l'outil sur un serveur Ubuntu 24.04
# =============================================================================
#
# À lancer sur le serveur, depuis le dossier du projet copié sur la machine :
#
#     sudo bash carte-anomalies-imt-arcep/deploiement/installer.sh [options]
#
# Options :
#     nom.de.domaine            adresse du site (par défaut : <ip>.sslip.io)
#     --sans-calcul             ne pas relancer le calcul complet des analyses
#     --admin ID:MOTDEPASSE     facultatif : réserver préréglages, avis et calculs à un mot de passe
#     --sans-mot-de-passe       retirer ce mot de passe (tout est ouvert, c'est le réglage par défaut)
#
# Le script peut être relancé autant de fois que nécessaire, par exemple pour
# une mise à jour : les cartes et les analyses déjà présentes sont gardées.
#
# Ce qu'il fait, dans l'ordre :
#     1. vérifie la machine et lit les options ;
#     2. installe les paquets du système (Python, Caddy, 7-Zip) ;
#     3. copie le projet dans /opt/carto/projet ;
#     4. crée l'environnement Python ;
#     5. règle le mot de passe facultatif (aucun par défaut) ;
#     6. télécharge les cartes de La Réunion sur data.arcep.fr ;
#     7. déclare le service « carto » et le serveur web Caddy ;
#     8. ouvre les ports 80 et 443 ;
#     9. démarre le site, puis lance le calcul complet en arrière-plan.
# =============================================================================
set -euo pipefail

# --- 1. Vérifications et options ---------------------------------------------

DOMAINE=""
CALCUL=1
ADMIN=""
RETIRER_ACCES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --sans-calcul)        CALCUL=0 ;;
    --admin)              ADMIN="${2:-}"; shift ;;
    --admin=*)            ADMIN="${1#--admin=}" ;;
    --sans-mot-de-passe)  RETIRER_ACCES=1 ;;
    -*)                   echo "Option inconnue : $1"; exit 1 ;;
    *)                    DOMAINE="$1" ;;
  esac
  shift
done

if [ "$(id -u)" -ne 0 ]; then
  echo "Lancez le script avec sudo."
  exit 1
fi
if ! grep -qi ubuntu /etc/os-release; then
  echo "Ce script est prévu pour Ubuntu 24.04."
  exit 1
fi

SOURCE="$(cd "$(dirname "$0")/.." && pwd)"   # dossier du projet copié
BASE=/opt/carto                               # tout ce qui concerne l'outil
PROJET="$BASE/projet"                         # code, pages et données

# Adresse du site : le nom de domaine donné, sinon <ip>.sslip.io, un service
# qui fait correspondre ce nom à l'adresse IP et permet un certificat HTTPS.
IP="$(curl -4 -s --max-time 10 https://api.ipify.org || hostname -I | awk '{print $1}')"
DOMAINE="${DOMAINE:-${IP//./-}.sslip.io}"

# Les limites de l'outil dépendent de la mémoire de la machine.
MEM_MO="$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)"
if [ "$MEM_MO" -ge 4000 ]; then
  PETITE_MACHINE=0
  SELECTION_MAX_KM2=100000; FICHIER_MAX_MO=300; DEPOT_MAX_MO=2048; FILS=8
else
  PETITE_MACHINE=1
  SELECTION_MAX_KM2=600;    FICHIER_MAX_MO=12;  DEPOT_MAX_MO=100;  FILS=4
  CALCUL=0
fi

echo "== Installation dans $PROJET ($MEM_MO Mo de mémoire), adresse https://$DOMAINE"

# Sur une petite machine, un fichier d'échange évite les arrêts brutaux.
if [ "$PETITE_MACHINE" -eq 1 ] && ! swapon --show | grep -q swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl -w vm.swappiness=10 >/dev/null
fi

# --- 2. Paquets du système ---------------------------------------------------
# Caddy est le serveur web : il reçoit les visites et obtient tout seul le
# certificat HTTPS. Il est pris dans les dépôts d'Ubuntu 24.04.

echo "== Paquets du système"
export DEBIAN_FRONTEND=noninteractive
rm -f /etc/apt/sources.list.d/caddy-stable.list
apt-get update -q
apt-get install -y -q python3-venv python3-pip p7zip-full curl rsync unzip netfilter-persistent iptables-persistent
command -v caddy >/dev/null || apt-get install -y -q caddy
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || { echo "Il faut Python 3.11 ou plus récent : utilisez Ubuntu 24.04."; exit 1; }

# --- 3. Copie du projet ------------------------------------------------------
# L'outil tourne sous un utilisateur dédié, « carto », sans droit de connexion.
# Le code et les pages sont remplacés ; les données et les résultats déjà
# présents sur le serveur sont gardés.

echo "== Copie du projet"
id carto >/dev/null 2>&1 || useradd --system --home "$BASE" --shell /usr/sbin/nologin carto
mkdir -p "$PROJET/donnees" "$BASE/depots"
if [ "$SOURCE" != "$PROJET" ]; then
  rsync -a --exclude '.git' --exclude '.venv' --exclude '__pycache__' --exclude '/donnees' --exclude '/resultats' "$SOURCE"/ "$PROJET"/
  for d in donnees resultats; do
    [ -d "$SOURCE/$d" ] && mkdir -p "$PROJET/$d" && rsync -a --ignore-existing --exclude '__pycache__' "$SOURCE/$d"/ "$PROJET/$d"/
  done
fi

# --- 4. Environnement Python -------------------------------------------------

echo "== Environnement Python"
[ -x "$BASE/venv/bin/python" ] || python3 -m venv "$BASE/venv"
"$BASE/venv/bin/pip" install -q --upgrade pip
"$BASE/venv/bin/pip" install -q -r "$PROJET/requirements.txt" gunicorn

# --- 5. Accès au site --------------------------------------------------------
# Par défaut, aucun mot de passe : tout le site et toutes ses fonctions sont
# ouverts. Avec --admin, un identifiant et un mot de passe réservent les
# actions de l'équipe (préréglages, avis, calculs de la France entière et du
# serveur). Le mot de passe n'est écrit nulle part en clair : seul son hachage
# est gardé dans /opt/carto/admin.env, lisible par root seulement. Sans
# option, le réglage déjà en place est gardé.

if [ "$RETIRER_ACCES" -eq 1 ]; then
  rm -f "$BASE/admin.env"
  echo "== Mot de passe retiré : toutes les fonctions du site sont ouvertes"
fi
if [ -n "$ADMIN" ]; then
  case "$ADMIN" in *:*) ;; *) echo "--admin attend IDENTIFIANT:MOTDEPASSE"; exit 1 ;; esac
  ADMIN_USER="${ADMIN%%:*}" ADMIN_PASS="${ADMIN#*:}" "$BASE/venv/bin/python" - "$BASE/admin.env" <<'PY'
import os, sys
from werkzeug.security import generate_password_hash
with open(sys.argv[1], "w") as f:
    f.write(f"CARTO_ADMIN_USER='{os.environ['ADMIN_USER']}'\nCARTO_ADMIN_HASH='{generate_password_hash(os.environ['ADMIN_PASS'])}'\n")
PY
  echo "== Mot de passe réglé pour l'identifiant ${ADMIN%%:*}"
fi

# --- 6. Cartes de La Réunion -------------------------------------------------

echo "== Cartes de l'Arcep"
bash "$PROJET/deploiement/telecharger_donnees.sh" "$PROJET/donnees"
chown -R carto:carto "$BASE"
if [ -f "$BASE/admin.env" ]; then
  chown root:root "$BASE/admin.env"
  chmod 600 "$BASE/admin.env"
fi

# --- 7. Service « carto » et serveur web -------------------------------------
# Un seul processus, car les calculs en cours sont gardés en mémoire, avec
# plusieurs fils pour servir les pages pendant un calcul. Si une très grosse
# carte dépasse la mémoire (MemoryMax), seul le service s'arrête puis repart :
# la machine reste accessible.

echo "== Service et serveur web"
cat > /etc/systemd/system/carto.service <<UNIT
[Unit]
Description=Outil de détection d'anomalies sur les cartes de couverture
After=network.target

[Service]
User=carto
WorkingDirectory=$PROJET
Environment=CARTO_DONNEES=$PROJET/donnees
Environment=CARTO_DEPOTS=$BASE/depots
Environment=CARTO_PUBLIC=1
Environment=CARTO_DEPOT_MAX_MO=$DEPOT_MAX_MO
Environment=CARTO_SELECTION_MAX_KM2=$SELECTION_MAX_KM2
Environment=CARTO_FICHIER_MAX_MO=$FICHIER_MAX_MO
Environment=MPLCONFIGDIR=$BASE/.matplotlib
EnvironmentFile=-$BASE/admin.env
MemoryMax=$((MEM_MO * 85 / 100))M
ExecStart=$BASE/venv/bin/gunicorn -w 1 --threads $FILS -b 127.0.0.1:8050 --timeout 900 --access-logfile - "carto_anomalies.app:creer_app()"
Restart=always
# Un redémarrage n'arrête que gunicorn (qui arrête lui-même ses workers) :
# un calcul de la France lancé depuis le site continue.
KillMode=process

[Install]
WantedBy=multi-user.target
UNIT

mkdir -p /etc/caddy
cat > /etc/caddy/Caddyfile <<CADDY
$DOMAINE {
    encode gzip
    request_body {
        max_size $((DEPOT_MAX_MO + 10))MB
    }
    reverse_proxy 127.0.0.1:8050
}
CADDY

# --- 8. Pare-feu -------------------------------------------------------------
# Certaines images Ubuntu bloquent tout sauf SSH : on ouvre les ports 80 et
# 443 avant la règle de rejet, puis on enregistre. Sur une image sans règle,
# la position 5 n'existe pas : on insère alors en tête.

for port in 80 443; do
  iptables -C INPUT -p tcp --dport $port -j ACCEPT 2>/dev/null \
    || iptables -I INPUT 5 -p tcp --dport $port -j ACCEPT 2>/dev/null \
    || iptables -I INPUT 1 -p tcp --dport $port -j ACCEPT
done
netfilter-persistent save >/dev/null 2>&1 || true

# --- 9. Démarrage ------------------------------------------------------------

systemctl daemon-reload
systemctl enable carto >/dev/null 2>&1
systemctl restart carto
systemctl restart caddy

echo
echo "== Le site répond sur https://$DOMAINE"
echo "   (le certificat HTTPS peut prendre une minute)"

# Calcul complet en arrière-plan : analyse de chaque carte, bâti et relief de
# l'IGN, expériences, dossier PDF et pages du site. Il tourne comme un service,
# il continue si la connexion SSH est coupée, et le site reste en ligne.
if [ "$CALCUL" -eq 1 ]; then
  echo "== Installation de LaTeX et pandoc (dossier PDF et rapports)"
  apt-get install -y -q --no-install-recommends pandoc texlive-xetex texlive-latex-recommended texlive-latex-extra texlive-lang-french lmodern fonts-lmodern fontconfig
  cat > /etc/systemd/system/carto-calcul.service <<UNIT
[Unit]
Description=Calcul complet des analyses, des expériences et du dossier
After=network.target

[Service]
Type=oneshot
TimeoutStartSec=infinity
User=carto
WorkingDirectory=$PROJET
Environment=MPLCONFIGDIR=$BASE/.matplotlib
ExecStart=$BASE/venv/bin/python outils/tout_refaire.py
ExecStartPost=+/bin/systemctl restart carto
UNIT
  systemctl daemon-reload
  systemctl start --no-block carto-calcul
  echo "== Calcul complet lancé en arrière-plan (10 à 30 minutes)"
  echo "   Suivi : sudo journalctl -u carto-calcul -f"
elif command -v xelatex >/dev/null && command -v pandoc >/dev/null; then
  # Sans recalcul : on reconstruit seulement le dossier et les pages à partir
  # des résultats déjà présents sur le serveur.
  echo "== Reconstruction du dossier et des pages"
  sudo -u carto env MPLCONFIGDIR="$BASE/.matplotlib" "$BASE/venv/bin/python" "$PROJET/outils/construire.py" | tail -3
  systemctl restart carto
fi
echo "   Journal du site : sudo journalctl -u carto -f"
