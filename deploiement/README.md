# Le serveur : commandes et cas particuliers

L'installation elle-même est décrite dans le `README.md` à la racine du projet et dans le guide d'installation (`docs/guide_installation.pdf`). Ce fichier rassemble ce qui sert ensuite.

## Ce que fait `installer.sh`

```bash
sudo bash carte-anomalies-imt-arcep/deploiement/installer.sh [nom.de.domaine] [--sans-calcul] [--admin ID:MDP] [--sans-mot-de-passe]
```

Le script installe Python, le serveur web Caddy et 7-Zip, copie le projet dans `/opt/carto/projet`, crée l'environnement Python dans `/opt/carto/venv`, règle l'accès équipe, télécharge les cartes de La Réunion sur data.arcep.fr, déclare le service `carto` et ouvre les ports 80 et 443 du pare-feu de la machine. Il peut être relancé à chaque mise à jour : les cartes, les analyses, les préréglages de l'équipe et les avis déjà présents sur le serveur sont gardés.

Sans `--sans-calcul`, il lance ensuite le calcul complet en arrière-plan (service `carto-calcul`) : analyse de chaque carte de `donnees/` avec les réglages par défaut et avec chaque préréglage livré, bâti et relief de l'IGN, expériences de validation, dossier PDF et pages du site.

Les limites de l'outil s'adaptent à la mémoire de la machine. Avec 12 Go ou plus, une carte jusqu'à 300 Mo s'analyse en entier en direct, les sélections n'ont pas de limite de surface et les fichiers déposés peuvent aller jusqu'à 2 Go. Sur une machine de moins de 4 Go, le script choisit des limites plus prudentes et ne lance pas le calcul complet.

`telecharger_donnees.sh` liste les cartes téléchargées à l'installation. On peut y ajouter d'autres fichiers de data.arcep.fr, ou les importer depuis l'outil par leur lien.

## L'accès équipe

Tout le site est ouvert. L'identifiant et le mot de passe de l'équipe (voir le `README.md` à la racine) servent à créer, modifier ou supprimer un préréglage, à voir et retirer les avis, à lancer un calcul de la France entière et à piloter les calculs du serveur.

```bash
sudo bash carte-anomalies-imt-arcep/deploiement/installer.sh --sans-calcul --admin IDENTIFIANT:MOTDEPASSE   # régler ou changer
sudo bash carte-anomalies-imt-arcep/deploiement/installer.sh --sans-calcul --sans-mot-de-passe              # retirer
```

Le serveur ne garde qu'un hachage du mot de passe, dans `/opt/carto/admin.env`, lisible par root seulement.

## Où sont les choses sur le serveur

| Chemin | Contenu |
|---|---|
| `/opt/carto/projet` | le code, les pages et les cartes (`donnees/`), avec leurs analyses préparées (`donnees/precalcul/`) |
| `/opt/carto/projet/donnees/national/` | le calcul de la France entière, tuile par tuile |
| `/opt/carto/depots` | les cartes déposées ou importées depuis l'outil, et les listes d'antennes |
| `/opt/carto/avis_anomalies.jsonl` | les avis des experts, une ligne par avis |
| `/opt/carto/presets_seuils.json` | les préréglages de l'équipe, avec leurs versions ; copies datées dans `presets_sauvegardes/` |
| `/opt/carto/venv` | l'environnement Python |
| `/opt/carto/admin.env` | l'identifiant et le hachage du mot de passe, s'il y en a un |
| `/etc/systemd/system/carto.service` | le service de l'outil |
| `/etc/caddy/Caddyfile` | la configuration du serveur web |

Pour sauvegarder le travail de l'équipe, il suffit de copier `avis_anomalies.jsonl`, `presets_seuils.json` et `presets_sauvegardes/` : tout le reste se recalcule.

## Commandes courantes

```bash
sudo systemctl status carto              # état du site
sudo journalctl -u carto -f              # journal du site en direct (Ctrl+C pour quitter)
sudo systemctl restart carto             # redémarrer le site
sudo systemctl start carto-calcul        # relancer le calcul complet
sudo journalctl -u carto-calcul -f       # suivre le calcul complet
```

Pour vérifier que le serveur accède bien aux services de l'IGN (bâti et relief) :

```bash
cd /opt/carto/projet && sudo -u carto /opt/carto/venv/bin/python -m carto_anomalies.contexte; cd ~
```

La commande doit afficher un nombre de bâtiments et des altitudes.

## Calculer la France entière

Une carte nationale (plus de 300 Mo) ne s'analyse pas d'un bloc. Elle se calcule une fois, tuile par tuile, sur une grille de 10 m ; l'outil l'ouvre ensuite en quelques secondes. Le découpage et les rasters sont faits une seule fois par carte ; chaque taille de mailles et chaque jeu de seuils ne refait que les critères. Les poids et le score d'un préréglage s'appliquent à l'ouverture, sans recalcul.

**Les quatre opérateurs, avec chaque préréglage.** Le script `calculer_france.sh` télécharge les cartes 4G de métropole d'un trimestre et les calcule chacune avec les seuils par défaut, « Optimisé » et « Défauts de fabrication », en mailles de 1 000 m :

```bash
sudo systemd-run --unit=carto-france --uid=carto --working-directory=/opt/carto/projet -p MemoryMax=9G -p Nice=10 \
  /bin/bash /opt/carto/projet/deploiement/calculer_france.sh 2026_T2
sudo journalctl -u carto-france -f
```

On peut ne demander que certains opérateurs : `calculer_france.sh 2026_T2 OF FREE`.

**Une seule carte.** Après avoir déposé le fichier dans `/opt/carto/projet/donnees/` :

```bash
sudo systemd-run --unit=carto-national --uid=carto --working-directory=/opt/carto/projet -p MemoryMax=7G \
  /opt/carto/venv/bin/python -m carto_anomalies.national donnees/NOM_DU_FICHIER.gpkg --pas 1000 --preset optimise
sudo journalctl -u carto-national -f
```

`--preset` prend les seuils d'un préréglage livré (`optimise`, `general` ou `artefacts`) ; sans lui, ce sont les seuils par défaut. `--seuils '{"isole_ecart": 1}'` change un seuil à la main.

**Depuis l'outil.** À l'ouverture d'une carte nationale, le bloc « France entière » de l'onglet Analyse liste les tailles de mailles, avec pour chacune la durée du calcul et la mémoire nécessaire, et un bouton pour le lancer (équipe connectée). Le calcul tourne alors dans le service du site : une mise à jour ou un redémarrage l'interrompt, et « Reprendre » le relance où il s'était arrêté.

`--pas` est la largeur des mailles en mètres. Pour la métropole, 1 000 m est conseillé : le pixel des cartes y mesure environ 42 sur 61 m, et une maille de 500 m n'en contiendrait qu'environ 85. Comptez de une à deux heures par carte et par jeu de seuils sur une machine à quatre cœurs, un peu plus pour la première (découpage et rasters). Le calcul lancé par `systemd-run` tourne à part du site, et s'il est interrompu, la même commande le reprend où il s'était arrêté. La mémoire nécessaire dépend de la taille des mailles : environ 1,1 Go à 1 000 m, 3,2 Go à 500 m. Le disque : quelques Go par carte, plus environ 1 Go par jeu de seuils.

## Arrêter un calcul

Dans l'outil, le bouton « Arrêter ce calcul » interrompt un calcul en cours, et le bloc « Calculs sur le serveur » (équipe connectée) les montre tous. Si rien ne répond, `sudo systemctl restart carto` relance l'application en quelques secondes ; les analyses déjà terminées sont gardées sur le disque. Pour arrêter un calcul de la France lancé depuis un terminal :

```bash
sudo systemctl stop carto-france       # ou carto-national
```

## Ajouter un document à la page « Derniers rapports »

Déposez le PDF dans `/opt/carto/projet/carto_anomalies/static/rapports/` et ajoutez sa ligne en tête de `rapports.json`, dans le même dossier (titre, date, résumé). Aucun redémarrage n'est nécessaire.
