# Détection d'anomalies sur les cartes de couverture mobile

Projet commande entreprise n° 81 d'IMT Atlantique, réalisé pour l'Arcep entre septembre 2026 et janvier 2027.

Dépôt : https://github.com/eliaschohra/carte-anomalies-imt-arcep

Chaque trimestre, l'Arcep publie les cartes de couverture mobile simulées par les opérateurs. Certaines zones y ont des formes qu'aucune propagation radio ne produit : coupures parfaitement droites, petits trous isolés, bandes d'un pixel de large. Cet outil les repère sans exemple préalable. Il découpe la carte en mailles, mesure sept critères sur chacune, attribue un score entre 0 et 1 avec trois détecteurs non supervisés (ECOD, Isolation Forest et distance aux plus proches voisins), et explique chaque maille suspecte par des défauts mesurés et localisés au pixel près.

Le guide d'installation au format PDF, `docs/guide_installation.pdf`, reprend les parties « Lancer l'outil sur un ordinateur », « Installer l'outil sur un serveur » et « L'accès équipe » de ce fichier.

## Ce que fait l'outil

L'outil s'ouvre dans un navigateur. Il affiche d'abord la carte telle que l'Arcep la publie, au pixel près, sur un fond de carte de l'IGN. Un bouton lance l'analyse de toute la carte ou d'une région dessinée au rectangle, au lasso ou au polygone. On obtient alors :

- les mailles signalées, colorées de l'ocre au cramoisi selon leur score ;
- les objets d'anomalie entourés au pixel près : frontière droite, trou ou îlot isolé, bande fine, transition brutale, confettis d'une zone morcelée ;
- pour chaque maille, le détail : l'avis des trois détecteurs, les défauts trouvés (« frontière droite de 1,2 km », « trou de 1,3 ha »), la vue au pixel près, la photo aérienne à la date de la carte, le bâti et le relief ;
- des exports : un classeur Excel pour les équipes métier, avec un lien qui rouvre chaque anomalie dans l'outil, un GeoPackage pour QGIS, un CSV, et un rapport PDF des cas les plus suspects.

Tous les seuils et tous les poids du score sont réglables dans l'interface, et trois préréglages commentés sont livrés. Les sites des opérateurs (antennes 4G et 5G déclarées à l'Arcep) s'affichent par-dessus la carte. Un expert peut dire, pour chaque anomalie, si elle est vraie ou fausse : ces avis forment le jeu d'entraînement d'un futur modèle supervisé. Une carte peut être déposée (jusqu'à 2 Go) ou importée directement par son lien data.arcep.fr. Les cartes nationales sont calculées par tuiles de 25 km et s'ouvrent ensuite en quelques secondes.

Le site qui accompagne l'outil présente la démarche, les données, les critères, les détecteurs, la validation et le code, avec la bibliographie. Le dossier technique en PDF est dans `dossier/dossier.pdf`.

## Ce que contient le dépôt

| Dossier | Contenu |
|---|---|
| `carto_anomalies/` | le package Python : lecture des cartes, calcul, serveur web, pages et interface |
| `deploiement/` | le script d'installation sur un serveur Ubuntu, le calcul de la France entière et les commandes utiles |
| `docs/` | le guide d'installation (PDF et sources LaTeX) |
| `dossier/` | le dossier technique (sources LaTeX, figures, PDF compilé) |
| `outils/` | la construction du site et du dossier, et le guide du code |
| `resultats/` | les résultats des expériences de validation |
| `donnees/` | les cartes de l'Arcep, absentes du dépôt car trop lourdes |

Les fichiers à lire en premier dans le code sont `carto_anomalies/pipeline.py`, qui enchaîne toutes les étapes, et `carto_anomalies/app.py`, qui les met à disposition de l'interface. Le guide du code (page « Code » du site) explique chaque module.

## Lancer l'outil sur un ordinateur

Il faut Python 3.11 ou plus récent, et rien d'autre : ni clé d'API, ni base de données, ni compte.

Récupérez le projet, soit avec Git :

```bash
git clone https://github.com/eliaschohra/carte-anomalies-imt-arcep.git
cd carte-anomalies-imt-arcep
```

soit par le bouton « Code », puis « Download ZIP », sur la page du dépôt, et décompressez l'archive.

Sous Windows, double-cliquez sur `lancer.bat`. Sous macOS, double-cliquez sur `lancer.command`, ou dans un terminal :

```bash
bash lancer.sh
```

Le premier lancement crée un environnement Python dans le dossier `.venv` et installe les paquets, ce qui prend quelques minutes. Les lancements suivants sont immédiats. Le navigateur s'ouvre tout seul sur http://127.0.0.1:8050.

Le dossier `donnees/` est vide au départ. Dans l'outil, le bouton « Importer » accepte un fichier `.gpkg` ou `.7z`, ou le lien d'une carte sur https://data.arcep.fr/mobile/couvertures_theoriques/.

Sur un ordinateur, aucun mot de passe n'est demandé : toutes les fonctions sont ouvertes.

Si quelque chose bloque :

- « Il faut Python 3.11 ou plus récent » : installez Python depuis python.org (sur macOS, le `python3` du système est souvent trop ancien) ;
- le port 8050 est déjà pris : `python -m carto_anomalies.app --port 8060` ;
- une installation interrompue : supprimez le dossier `.venv` et relancez.

Le rapport PDF des anomalies demande en plus une distribution LaTeX avec `xelatex`. Sans elle, l'outil peut produire le rapport en LaTeX, à compiler par exemple sur Overleaf.

## Installer l'outil sur un serveur

Pour que plusieurs personnes utilisent l'outil sans rien installer, on le met sur un serveur. Il vous faut :

- une machine sous Ubuntu 24.04, avec au moins 4 Go de mémoire (12 Go ou plus pour analyser une carte régionale entière en direct et calculer la France entière) ;
- son adresse IP publique, notée `<IP_DU_SERVEUR>` ci-dessous ;
- la clé SSH qui donne accès à la machine, notée `ma-cle.key`.

Connectez-vous au serveur depuis votre ordinateur :

```bash
ssh -i ma-cle.key ubuntu@<IP_DU_SERVEUR>
```

Puis, sur le serveur :

```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/eliaschohra/carte-anomalies-imt-arcep.git
sudo bash carte-anomalies-imt-arcep/deploiement/installer.sh --admin admin:adminimt
```

Le script installe tout (Python, le serveur web Caddy avec son certificat HTTPS, l'environnement de l'outil), télécharge les cartes de La Réunion sur data.arcep.fr, règle l'accès équipe (voir plus bas), déclare l'outil comme un service qui redémarre de lui-même, et ouvre le pare-feu de la machine. Il affiche à la fin l'adresse du site. Sans nom de domaine, cette adresse est de la forme `https://<ip-avec-des-tirets>.sslip.io`. Avec un nom de domaine qui pointe vers la machine, donnez-le au script : `sudo bash carte-anomalies-imt-arcep/deploiement/installer.sh outil.exemple.fr`.

Le site est en ligne tout de suite. Le script lance ensuite, en arrière-plan, le calcul complet des analyses (de 20 à 40 minutes), que l'on suit avec `sudo journalctl -u carto-calcul -f`. Chaque carte y est préparée avec les réglages par défaut et avec chaque préréglage livré : choisir un préréglage ouvre la carte aussitôt.

Chez certains hébergeurs, il faut aussi ouvrir les ports 80 et 443 dans le pare-feu du réseau, depuis la console de l'hébergeur (voir « Créer la machine virtuelle »).

Sous Windows, OpenSSH refuse une clé lisible par d'autres comptes. Avant la première connexion, dans PowerShell :

```powershell
icacls .\ma-cle.key /inheritance:r
icacls .\ma-cle.key /grant:r "$($env:USERNAME):(R)"
```

Sous macOS ou Linux : `chmod 600 ma-cle.key`.

## L'accès équipe et le mot de passe

Tout le site est en accès libre : l'outil, les pages du projet, le code et les rapports. N'importe qui peut ouvrir une carte, l'analyser, l'exporter et donner son avis sur une anomalie.

Un identifiant et un mot de passe d'équipe servent seulement aux actions qui changent ce que tout le monde voit, ou qui demandent beaucoup de calcul :

- créer, modifier ou supprimer un préréglage ;
- voir les avis des experts (onglet Avis), les retirer et télécharger le jeu d'entraînement ;
- lancer ou arrêter un calcul de la France entière ;
- voir et arrêter les calculs en cours sur le serveur.

On se connecte par le bouton « Accès équipe », en haut à droite du site.

**L'accès de l'équipe et de l'Arcep : identifiant `admin`, mot de passe `adminimt`.**

Le mot de passe se règle sur le serveur, à l'installation ou à n'importe quel moment :

```bash
sudo bash carte-anomalies-imt-arcep/deploiement/installer.sh --sans-calcul --admin IDENTIFIANT:MOTDEPASSE
```

Pour en changer, on relance la même commande avec le nouveau mot de passe. Le mot de passe n'est écrit nulle part en clair sur le serveur : il n'en garde qu'un hachage, dans `/opt/carto/admin.env`, lisible par l'administrateur seulement. Une mise à jour sans `--admin` garde l'accès déjà réglé.

Comme ce dépôt est public, nous conseillons de choisir un nouveau mot de passe dès que l'adresse du site circule au-delà de l'équipe et de l'Arcep.

Pour retirer l'accès équipe :

```bash
sudo bash carte-anomalies-imt-arcep/deploiement/installer.sh --sans-calcul --sans-mot-de-passe
```

Sur un serveur sans accès équipe, les préréglages ne peuvent plus être modifiés et les avis ne sont plus lisibles depuis le site (ils restent enregistrés dans `/opt/carto/avis_anomalies.jsonl`).

## Mettre à jour

Sur le serveur :

```bash
cd carte-anomalies-imt-arcep && git pull && sudo bash deploiement/installer.sh --sans-calcul
```

Les cartes, les analyses, les préréglages de l'équipe et les avis déjà présents sur le serveur sont gardés. Retirez `--sans-calcul` si la mise à jour touche aux critères ou au score : le calcul complet est alors relancé. Le site redémarre en une dizaine de secondes.

Quelques commandes utiles sur le serveur :

```bash
sudo systemctl status carto        # état du site
sudo journalctl -u carto -f        # journal du site en direct (Ctrl+C pour quitter)
sudo systemctl restart carto       # redémarrer le site
```

## Calculer la France entière

Une carte de la métropole (plus de 300 Mo) ne s'analyse pas d'un bloc : le serveur la calcule une fois, par tuiles de 25 km, puis l'outil l'ouvre en quelques secondes. Un préréglage qui change les seuils demande son propre calcul ; ses poids et son score s'appliquent ensuite à l'ouverture, sans recalcul.

Le script `deploiement/calculer_france.sh` télécharge les cartes 4G de métropole des quatre opérateurs pour un trimestre, puis calcule chacune avec les seuils par défaut (qui servent aussi au préréglage « Général »), avec « Optimisé » et avec « Défauts de fabrication », en mailles de 1 000 m :

```bash
sudo systemd-run --unit=carto-france --uid=carto --working-directory=/opt/carto/projet -p MemoryMax=9G -p Nice=10 \
  /bin/bash /opt/carto/projet/deploiement/calculer_france.sh 2026_T2
sudo journalctl -u carto-france -f
```

Comptez de une à deux heures par carte et par préréglage sur une machine à quatre cœurs. Chaque France apparaît dans l'outil dès qu'elle est finie, sans redémarrer le site. Le calcul tourne à part : un redémarrage ou une mise à jour du site ne l'arrêtent pas, et s'il est interrompu, la même commande le reprend où il s'était arrêté. Le fichier `deploiement/README.md` détaille le calcul d'une seule carte et ses options.

## Préréglages

Dans le bloc « Réglages de détection », la liste « Préréglage » règle d'un coup les seuils de détection, le poids de chaque critère et le score de signalement. Trois sont livrés avec l'outil (`carto_anomalies/presets.py`), chacun avec un texte qui dit pourquoi il est réglé ainsi :

- **Optimisé (recommandé)** : on baisse ce qui fait surtout du bruit (bandes fines d'au moins 250 m et poids 0,5, morcellement à partir de 8 confettis et poids 0,25, zones isolées d'au moins 800 m²) et on renforce les frontières droites (×1,5) et les transitions brutales (×1,25) ;
- **Général (large)** : aucun tri, score de 0,75, à trier soi-même dans le tableur ;
- **Défauts de fabrication (strict)** : seulement ce qui ressemble à une erreur de traitement (frontières droites d'au moins 1 km, le seuil demandé par l'Arcep, transitions de 150 m, bandes de 300 m), score de 0,95.

L'équipe connectée peut ajuster un préréglage ou en créer un nouveau. On choisit un préréglage, on bouge les curseurs : l'outil liste ce qui a changé et propose « Enregistrer dans ce préréglage… », « Enregistrer comme nouveau… » ou « Annuler mes changements ». Rien n'est écrit sans un récapitulatif avant et après, et un clic sur « Confirmer ». Les garde-fous :

- chaque enregistrement garde la version précédente (« Versions précédentes », 20 au plus) ;
- les trois préréglages livrés se modifient aussi, mais leur original reste dans `presets.py` et se recharge depuis « Versions précédentes » ;
- si quelqu'un d'autre a enregistré entre-temps, le serveur refuse et l'outil montre la nouvelle comparaison ;
- un préréglage supprimé va dans « Préréglages supprimés » et se récupère d'un clic ;
- chaque écriture laisse une copie datée de tout le fichier dans `/opt/carto/presets_sauvegardes/` (les 50 dernières).

Dans la liste des anomalies, des points (●●● à ●○○) donnent notre avis sur la probabilité qu'un type d'anomalie soit un vrai défaut de la carte.

## Choisir le score de signalement

L'onglet Score trace, pour chaque score entre 0,50 et 0,99, le nombre de mailles qui seraient signalées, en tout et par type, avec un tableau à 0,80, 0,85, 0,90 et 0,95. Un clic sur la courbe prend la valeur.

## Avis des experts

Dans le détail d'une maille, trois boutons (« Vraie anomalie », « Fausse alerte », « Je ne sais pas ») et un commentaire. Tout le monde peut donner son avis. Chaque avis est gardé avec tous les critères de la maille, les seuils, les poids et le score de signalement de l'analyse, dans `/opt/carto/avis_anomalies.jsonl`.

L'onglet **Avis** (équipe connectée) liste tous les avis en cours, toutes cartes confondues, du plus récent au plus ancien : verdict, type, carte, maille, score, commentaire. On filtre par verdict, type ou carte ; « Voir » va à la maille si la carte est ouverte, « Ouvrir » ouvre la carte à cet endroit dans un nouvel onglet ; « Retirer » annule un avis sans rien effacer du fichier. En tête, les comptes par verdict et par type, avec la part de vraies anomalies parmi les avis tranchés, et ce qu'il manque pour un premier modèle supervisé (au moins 50 vraies anomalies et 50 fausses alertes). « Télécharger le jeu d'entraînement » donne le CSV : une ligne par maille, le verdict comme cible, les critères (valeur et centile), la composition de la couverture, les objets et les réglages.

## Antennes des opérateurs

Dans l'onglet Analyse, le bloc replié « Antennes des opérateurs » affiche en triangles violets les sites mobiles que les opérateurs déclarent chaque trimestre à l'Arcep (`data.arcep.fr/mobile/sites/`) : position, opérateur, 4G, 5G et 5G en 3,5 GHz. Le serveur télécharge la liste du trimestre choisi la première fois, la garde, puis ne renvoie que les sites de la zone de la carte ouverte. Ceux de l'opérateur de la carte sont cochés d'office ; on peut ajouter les autres et passer de la 4G à la 5G. On peut aussi importer son propre calque d'antennes (CSV, TXT, Excel, ODS, GeoJSON, GeoPackage, KML/KMZ, Shapefile en .zip). Le code est dans `carto_anomalies/sites.py`.

## Dernières demandes et mises à jour (décembre 2026)

- **Frontières droites inclinées.** En métropole, la grille d'origine des cartes apparaît tournée de 1 à 5° dans la grille de calcul : une coupure droite de plusieurs kilomètres y devenait un escalier de petits morceaux, et aucune n'était trouvée. Les morceaux d'une même droite sont maintenant réunis.
- **Seuil des frontières droites ramené à 500 m.** Aucune frontière de La Réunion n'atteint 1 km et le type ne ressortait plus. La longueur se compte en pixels d'origine, comme la largeur des bandes : 500 m sur une carte à pixels de 10 m, environ 2 km en métropole. Le kilomètre demandé par l'Arcep est dans le préréglage « Défauts de fabrication ».
- **Morcellement surligné.** Les confettis d'une maille morcelée sont dessinés sur la carte et dans le détail, et seuls les pixels en cause sont entourés.
- **Onglet Avis**, avec l'export du jeu d'entraînement.
- **Préréglages prêts à l'ouverture.** Chaque carte est préparée avec chaque préréglage livré, et la France entière est calculée pour les quatre opérateurs en 4G, avec chaque préréglage.
- **Boussole** sur la carte, pour remettre le nord en haut et la vue à plat.
- **Accès simplifié.** Tout le site est ouvert ; le mot de passe ne sert plus qu'aux préréglages, aux avis et aux calculs du serveur.
- **Retirés de l'outil** : l'indice de pertinence de la carte (quadrillage gris) et la portée estimée des antennes.
- **Installation** par `git clone`, et pare-feu de la machine ouvert quelle que soit l'image Ubuntu.

## Créer la machine virtuelle

N'importe quelle machine Ubuntu 24.04 convient, chez n'importe quel hébergeur. Il faut :

- l'image Ubuntu 24.04 standard (pas une version « minimal ») ;
- 4 cœurs et 16 Go de mémoire pour être à l'aise avec la France entière (2 cœurs et 12 Go suffisent pour La Réunion) ;
- au moins 50 Go de disque, 100 Go avec la France entière pour plusieurs opérateurs et préréglages ;
- une adresse IPv4 publique, de préférence fixe (réservée), pour que l'adresse du site ne change pas ;
- une clé SSH, dont vous gardez la clé privée : c'est le seul accès à la machine.

Ouvrez ensuite les ports 80 et 443 en TCP depuis `0.0.0.0/0` dans le pare-feu du réseau de l'hébergeur. Par exemple, sur Oracle Cloud : page de l'instance, sous-réseau, Security Lists, Default Security List, Add Ingress Rules. Le pare-feu interne de la machine est ouvert par le script d'installation.

## En ligne de commande

Le calcul ne dépend pas de l'interface. Depuis le dossier du projet, avec l'environnement `.venv` activé :

```bash
python -m carto_anomalies.pipeline donnees/2026_T2_couv_974_ZEOP_4G_data.gpkg --sortie resultats
python -m carto_anomalies.experiences donnees/2026_T2_couv_974_ZEOP_4G_data.gpkg --sortie resultats
python -m carto_anomalies.national donnees/2026_T2_couv_Metropole_OF_4G_data.gpkg --pas 1000 --preset optimise
python outils/tout_refaire.py
```

La première commande analyse une carte et écrit un GeoPackage des mailles et un CSV trié par score. La deuxième rejoue les expériences de validation. La troisième calcule une carte nationale avec les seuils d'un préréglage. La quatrième refait toute la chaîne après l'ajout de cartes dans `donnees/` : analyses préparées pour chaque préréglage, expériences, dossier PDF et pages du site.

## Une piste abandonnée

On a essayé de placer sur l'analyse les tests de qualité de service de l'Arcep. Sur les cartes 4G de La Réunion, presque tous les tests tombent en très bonne couverture, dans les lieux de vie, et seulement quelques-uns dans les mailles signalées : trop peu pour confirmer ou infirmer une anomalie. Le taux de réussite baisse bien avec le niveau déclaré, ce qui valide la carte dans son ensemble, pas ses anomalies. Le bloc a été retiré de l'interface ; le code reste dans `carto_anomalies/mesures.py`.

## L'équipe

Mohamed-Amine Benabdallah, Elias Chohra, Lola Lenée, Maxence Lepetit, Benoît Lot, Quentin Mourier et Alexis Pujol, élèves ingénieurs d'IMT Atlantique, campus de Nantes. Correspondant à l'Arcep : Edouard Daband. Tutrice entreprise : Delphine Paquiry. Tuteur école : Lotfi Lakehal-Ayat.

Données de couverture et sites des opérateurs : Arcep, licence ouverte. Fonds de carte, bâti et relief : IGN Géoplateforme.
