# Détection d'anomalies sur les cartes de couverture mobile

Projet commande entreprise n° 81 d'IMT Atlantique, réalisé pour l'Arcep entre septembre 2026 et janvier 2027.

Chaque trimestre, l'Arcep publie les cartes de couverture mobile simulées par les opérateurs. Certaines zones y ont des formes qu'aucune propagation radio ne produit : coupures parfaitement droites, petits trous isolés, bandes d'un pixel de large. Cet outil les repère sans exemple préalable. Il découpe la carte en mailles, mesure sept critères sur chacune, attribue un score entre 0 et 1 avec trois détecteurs non supervisés (ECOD, Isolation Forest et distance aux plus proches voisins), et explique chaque maille suspecte par des défauts mesurés et localisés au pixel près.

Le guide d'installation au format PDF, `docs/guide_installation.pdf`, reprend les parties « Lancer l'outil sur un ordinateur » et « Installer l'outil sur un serveur » de ce fichier.

## Ce que fait l'outil

L'outil s'ouvre dans un navigateur. Il affiche d'abord la carte telle que l'Arcep la publie, au pixel près, sur un fond de carte de l'IGN. Un bouton lance l'analyse de toute la carte ou d'une région dessinée au rectangle, au lasso ou au polygone. On obtient alors :

- les mailles signalées, colorées de l'ocre au cramoisi selon leur score, et en vert quand le terrain explique l'anomalie (bâtiments de la BD TOPO, relief du RGE ALTI) ;
- pour chaque maille, le détail : l'avis des trois détecteurs, les défauts trouvés (« frontière droite de 1,2 km », « trou de 1,3 ha »), la vue au pixel près et la photo aérienne à la date de la carte ;
- des exports : un classeur Excel pour les équipes métier, avec un lien qui rouvre chaque anomalie dans l'outil, un GeoPackage pour QGIS, un CSV, et un rapport PDF des cas les plus suspects.

Tous les seuils et tous les poids du score sont réglables dans l'interface. Une carte peut être déposée (jusqu'à 2 Go) ou importée directement par son lien data.arcep.fr. Les cartes nationales sont calculées par tuiles de 25 km et s'ouvrent ensuite en quelques secondes.

Le site qui accompagne l'outil présente la démarche, les données, les critères, les détecteurs, la validation et le code, avec la bibliographie. Le dossier technique en PDF est dans `dossier/dossier.pdf`.

## Ce que contient le dépôt

| Dossier | Contenu |
|---|---|
| `carto_anomalies/` | le package Python : lecture des cartes, calcul, serveur web, pages et interface |
| `deploiement/` | le script d'installation sur un serveur Ubuntu et ses commandes |
| `docs/` | le guide d'installation (PDF et sources LaTeX) |
| `dossier/` | le dossier technique (sources LaTeX, figures, PDF compilé) |
| `outils/` | la construction du site et du dossier, et le guide du code |
| `resultats/` | les résultats des expériences de validation |
| `donnees/` | les cartes de l'Arcep, absentes du dépôt car trop lourdes |

Les fichiers à lire en premier dans le code sont `carto_anomalies/pipeline.py`, qui enchaîne toutes les étapes, et `carto_anomalies/app.py`, qui les met à disposition de l'interface. Le guide du code (page « Code » du site) explique chaque module.

## Lancer l'outil sur un ordinateur

Il faut Python 3.11 ou plus récent, et rien d'autre : ni clé d'API, ni base de données, ni compte.

Sous Windows, double-cliquez sur `lancer.bat`. Sous macOS, double-cliquez sur `lancer.command`, ou dans un terminal :

```bash
bash lancer.sh
```

Le premier lancement crée un environnement Python dans le dossier `.venv` et installe les paquets, ce qui prend quelques minutes. Les lancements suivants sont immédiats. Le navigateur s'ouvre tout seul sur http://127.0.0.1:8050.

Le dossier `donnees/` est vide au départ. Dans l'outil, le bouton « Importer » accepte un fichier `.gpkg` ou `.7z`, ou le lien d'une carte sur https://data.arcep.fr/mobile/couvertures_theoriques/.

Si quelque chose bloque :

- « Il faut Python 3.11 ou plus récent » : installez Python depuis python.org (sur macOS, le `python3` du système est souvent trop ancien) ;
- le port 8050 est déjà pris : `python -m carto_anomalies.app --port 8060` ;
- une installation interrompue : supprimez le dossier `.venv` et relancez.

Le rapport PDF des anomalies demande en plus une distribution LaTeX avec `xelatex`. Sans elle, l'outil peut produire le rapport en LaTeX, à compiler par exemple sur Overleaf.

## Installer l'outil sur un serveur

Pour que plusieurs personnes utilisent l'outil sans rien installer, on le met sur un serveur. Il vous faut :

- une machine sous Ubuntu 24.04, avec au moins 4 Go de mémoire (12 Go pour analyser une carte régionale entière en direct) ;
- son adresse IP publique, notée `<IP_DU_SERVEUR>` ci-dessous ;
- la clé SSH qui donne accès à la machine, notée `ma-cle.key`.

Nous l'avons installé sur une machine virtuelle Oracle Cloud (2 cœurs ARM, 12 Go de mémoire, Ubuntu 24.04), à une adresse de la forme `https://xxx-xxx-xxx-xxx.sslip.io`. La création de la machine est décrite plus bas.

Depuis votre ordinateur, dans le dossier qui contient la clé et le projet compressé en `carte-anomalies.zip` :

```bash
scp -i ma-cle.key carte-anomalies.zip ubuntu@<IP_DU_SERVEUR>:~
ssh -i ma-cle.key ubuntu@<IP_DU_SERVEUR>
```

Puis, sur le serveur :

```bash
sudo apt-get update && sudo apt-get install -y unzip
unzip -q carte-anomalies.zip
sudo bash carte-anomalies/deploiement/installer.sh
```

Le script installe tout (Python, le serveur web Caddy avec son certificat HTTPS, l'environnement de l'outil), télécharge les cartes de La Réunion sur data.arcep.fr, déclare l'outil comme un service qui redémarre de lui-même, et ouvre les ports du web. Il affiche à la fin l'adresse du site. Sans nom de domaine, cette adresse est de la forme `https://<ip-avec-des-tirets>.sslip.io`. Avec un nom de domaine qui pointe vers la machine, donnez-le au script : `sudo bash carte-anomalies/deploiement/installer.sh outil.exemple.fr`.

Le site est en ligne tout de suite. Le script lance ensuite, en arrière-plan, le calcul complet des analyses, de 10 à 30 minutes, que l'on suit avec `sudo journalctl -u carto-calcul -f`.

Sous Windows, OpenSSH refuse une clé lisible par d'autres comptes. Avant la première connexion, dans PowerShell :

```powershell
icacls .\ma-cle.key /inheritance:r
icacls .\ma-cle.key /grant:r "$($env:USERNAME):(R)"
```

Sous macOS ou Linux : `chmod 600 ma-cle.key`.

## Protéger le site par un mot de passe

Dans cette version, tout le site est en accès libre : l'outil, les pages du projet, le code et les rapports. La protection existe et se réactive en une commande, sur le serveur :

```bash
sudo bash carte-anomalies/deploiement/installer.sh --sans-calcul --admin IDENTIFIANT:MOTDEPASSE
```

L'outil reste alors ouvert à tous, et les pages du projet, le code et les rapports demandent l'identifiant. Le mot de passe n'est écrit nulle part en clair : le serveur n'en garde qu'un hachage, dans `/opt/carto/admin.env`, lisible par l'administrateur seulement. Pour changer de mot de passe, relancez la même commande. Pour tout rouvrir :

```bash
sudo bash carte-anomalies/deploiement/installer.sh --sans-calcul --sans-mot-de-passe
```

## Mettre à jour

On envoie la nouvelle version sur le serveur et on relance le script, comme pour l'installation :

```bash
scp -i ma-cle.key carte-anomalies.zip ubuntu@<IP_DU_SERVEUR>:~
ssh -i ma-cle.key ubuntu@<IP_DU_SERVEUR> "rm -rf carte-anomalies && unzip -q carte-anomalies.zip && sudo bash carte-anomalies/deploiement/installer.sh --sans-calcul"
```

Les cartes et les analyses déjà présentes sur le serveur sont gardées. Retirez `--sans-calcul` si la mise à jour touche aux critères ou au score : le calcul complet est alors relancé. Le site redémarre en une dizaine de secondes.

Quelques commandes utiles sur le serveur :

```bash
sudo systemctl status carto        # état du site
sudo journalctl -u carto -f        # journal du site en direct (Ctrl+C pour quitter)
sudo systemctl restart carto       # redémarrer le site
```

Le fichier `deploiement/README.md` détaille le calcul de la France entière et les autres commandes.

## Créer la machine virtuelle

N'importe quelle machine Ubuntu 24.04 convient. Sur Oracle Cloud, menu Compute, Instances, Create instance :

- image Canonical Ubuntu 24.04 (pas la version Minimal) ;
- forme Ampere VM.Standard.A1.Flex, 2 cœurs et 12 Go de mémoire ;
- un réseau avec sous-réseau public et une adresse IPv4 publique ;
- clé SSH : « Generate a key pair for me », puis enregistrez la clé privée. C'est le seul accès à la machine.

Ouvrez ensuite les ports du web : page de l'instance, sous-réseau, Security Lists, Default Security List, Add Ingress Rules, deux règles TCP depuis `0.0.0.0/0`, sur les ports 80 et 443. Le pare-feu interne de la machine est ouvert par le script d'installation.

## En ligne de commande

Le calcul ne dépend pas de l'interface. Depuis le dossier du projet, avec l'environnement `.venv` activé :

```bash
python -m carto_anomalies.pipeline donnees/2026_T2_couv_974_ZEOP_4G_data.gpkg --sortie resultats
python -m carto_anomalies.experiences donnees/2026_T2_couv_974_ZEOP_4G_data.gpkg --sortie resultats
python outils/tout_refaire.py
```

La première commande analyse une carte et écrit un GeoPackage des mailles et un CSV trié par score. La deuxième rejoue les expériences de validation. La troisième refait toute la chaîne après l'ajout de cartes dans `donnees/` : analyses préparées, expériences, dossier PDF et pages du site.

## L'équipe

Mohamed-Amine Benabdallah, Elias Chohra, Lola Lenée, Maxence Lepetit, Benoît Lot, Quentin Mourier et Alexis Pujol, élèves ingénieurs d'IMT Atlantique, campus de Nantes. Correspondant à l'Arcep : Edouard Daband. Tutrice entreprise : Delphine Paquiry. Tuteur école : Lotfi Lakehal-Ayat.

Données de couverture : Arcep, licence ouverte. Fonds de carte, bâti et relief : IGN Géoplateforme.
