# Le serveur : commandes et cas particuliers

L'installation elle-même est décrite dans le `README.md` à la racine du projet et dans le guide d'installation (`docs/guide_installation.pdf`). Ce fichier rassemble ce qui sert ensuite.

## Ce que fait `installer.sh`

```bash
sudo bash carte-anomalies/deploiement/installer.sh [nom.de.domaine] [--sans-calcul] [--admin ID:MDP] [--sans-mot-de-passe]
```

Le script installe Python, le serveur web Caddy et 7-Zip, copie le projet dans `/opt/carto/projet`, crée l'environnement Python dans `/opt/carto/venv`, télécharge les cartes de La Réunion sur data.arcep.fr, déclare le service `carto` et ouvre les ports 80 et 443. Il peut être relancé à chaque mise à jour : les dossiers `donnees/` et `resultats/` du serveur sont gardés.

Les limites de l'outil s'adaptent à la mémoire de la machine. Avec 12 Go, une carte jusqu'à 300 Mo s'analyse en entier en direct, les sélections n'ont pas de limite de surface et les fichiers déposés peuvent aller jusqu'à 2 Go. Sur une machine de moins de 4 Go, le script choisit des limites plus prudentes et ne lance pas le calcul complet.

`telecharger_donnees.sh` liste les cartes téléchargées à l'installation. On peut y ajouter d'autres fichiers de data.arcep.fr, ou les importer depuis l'outil par leur lien.

## Où sont les choses sur le serveur

| Chemin | Contenu |
|---|---|
| `/opt/carto/projet` | le code, les pages et les cartes (`donnees/`) |
| `/opt/carto/depots` | les cartes déposées ou importées depuis l'outil |
| `/opt/carto/venv` | l'environnement Python |
| `/opt/carto/admin.env` | l'identifiant et le hachage du mot de passe, s'il y en a un |
| `/etc/systemd/system/carto.service` | le service de l'outil |
| `/etc/caddy/Caddyfile` | la configuration du serveur web |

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

Une carte nationale (plus de 300 Mo) ne s'analyse pas d'un bloc. Elle se calcule une fois, tuile par tuile, sur une grille de 10 m ; l'outil l'ouvre ensuite en quelques secondes.

Le plus simple est de passer par l'outil : à l'ouverture d'une carte nationale, le bloc « France entière » de l'onglet Analyse liste les tailles de mailles, avec pour chacune la durée du calcul et la mémoire nécessaire, et un bouton pour le lancer. Le calcul tourne en arrière-plan ; on peut fermer la page, l'arrêter et le reprendre.

On peut aussi le lancer depuis un terminal, après avoir déposé le fichier dans `/opt/carto/projet/donnees/` :

```bash
sudo systemd-run --unit=carto-national --uid=carto --working-directory=/opt/carto/projet \
  -p MemoryMax=7G /opt/carto/venv/bin/python -m carto_anomalies.national donnees/NOM_DU_FICHIER.gpkg --pas 1000
sudo journalctl -u carto-national -f
```

`--pas` est la largeur des mailles en mètres. Pour la métropole, 1 000 m est conseillé : le pixel des cartes y mesure environ 42 sur 61 m, et une maille de 500 m n'en contiendrait qu'environ 85. Le calcul dure environ une heure sur une machine de 2 cœurs ; s'il est interrompu, la même commande le reprend où il s'était arrêté. La mémoire nécessaire dépend de la taille des mailles : environ 1,1 Go à 1 000 m, 3,2 Go à 500 m.

## Arrêter un calcul

Dans l'outil, le bouton « Arrêter ce calcul » interrompt un calcul en cours. Si rien ne répond, `sudo systemctl restart carto` relance l'application en quelques secondes ; les analyses déjà terminées sont gardées sur le disque. Pour arrêter aussi un calcul de la France lancé depuis un terminal :

```bash
sudo systemctl stop carto-national
```

## Ajouter un document à la page « Derniers rapports »

Déposez le PDF dans `/opt/carto/projet/carto_anomalies/static/rapports/` et ajoutez sa ligne en tête de `rapports.json`, dans le même dossier (titre, date, résumé). Aucun redémarrage n'est nécessaire.
