## Vue d'ensemble

Le code suit l'ordre du calcul. Chaque étape prend le résultat de la précédente et ne garde que ce dont la suivante a besoin :

1. `lecture` lit le GeoPackage et éclate les multipolygones en morceaux simples ;
2. `rasterisation` reconstitue le raster des niveaux à 10 m ;
3. `maillage` construit la grille hexagonale et dit à quelle maille appartient chaque pixel ;
4. `descripteurs` calcule les sept critères de chaque maille ;
5. `scoring` combine les critères en un score entre 0 et 1 ;
6. `objets` extrait les anomalies précises (segments, trous, bandes, ruptures) ;
7. `justification` et `explication` écrivent les phrases et regardent le terrain ;
8. `pipeline` enchaîne le tout et produit les exports, `rapport` le rapport PDF, `fonds` choisit la photo aérienne à la date de la carte, et `app` sert l'interface.

Chaque onglet de cette page suit une étape. Les extraits de code sont le code exact de l'outil, avec le fichier et la ligne où il commence ; le dernier onglet donne le code source complet, fichier par fichier.

La fonction qui enchaîne tout est la même pour la ligne de commande, les expériences et l'interface. C'est un choix volontaire : ce qu'on montre au client doit pouvoir être reproduit par une commande, sans passer par l'interface.

::: code pipeline.analyser

Les arguments `progression` et `etape` ne servent qu'à afficher l'avancement dans l'interface : chaque étape reçoit une fonction qui ramène sa propre progression (de 0 à 1) dans la portion de la barre qui lui revient.

## Lecture

La lecture passe par `pyogrio`, le moteur de lecture rapide de geopandas. Un fichier Arcep contient une ligne par niveau ; on éclate chaque multipolygone en morceaux avec `shapely.get_parts`, qui le fait en une seule opération vectorisée au lieu d'une boucle Python.

::: code lecture.lire_couverture

Trois détails comptent :

- les niveaux sont codés 1, 2, 3 dans l'ordre de la qualité, ce qui permet de mesurer un saut de niveau par une simple différence ;
- un fichier sans niveaux (la 5G) est traité comme une carte binaire, tout ce qui est couvert passant au niveau 3 ;
- on construit un index spatial (`STRtree`) sur les morceaux, pour ne rastériser que ceux qui touchent une sélection.

La résolution du raster d'origine est estimée à partir des segments des contours. C'est cette fonction qui nous a fait comprendre que les polygones étaient un raster vectorisé : le premier quartile des longueurs des segments alignés vaut exactement 10 m.

::: code lecture._estimer_resolution

## Rastérisation

Pour revenir au raster, on doit savoir, pour chaque pixel, quel polygone contient son centre. On applique la règle pair-impair : depuis le centre d'un pixel, une demi-droite vers la gauche coupe un nombre impair de contours si et seulement si le pixel est à l'intérieur. Cette règle gère d'elle-même les trous et les îlots dans les trous.

En pratique, on ne trace pas de demi-droite par pixel. Pour chaque segment de contour, on calcule où il coupe chaque ligne de centres de pixels, et on pose un « interrupteur » à cet endroit. Une somme cumulée le long de chaque ligne donne ensuite l'intérieur. Tout est vectorisé, et on avance par blocs de lignes pour limiter la mémoire.

::: code rasterisation.rasteriser_parite

La ligne `np.cumsum(..., dtype=np.uint8) & 1` mérite une remarque : la somme cumulée en entiers de 8 bits déborde au-delà de 255, mais comme 256 est pair, la parité reste juste. On économise ainsi huit fois la mémoire d'une somme en entiers de 64 bits.

Après la rastérisation, on repère l'extérieur. C'est la correction qui a fait disparaître la côte des anomalies : une zone sans couverture reliée au bord de la sélection est de la mer ou de l'extérieur, pas un trou.

::: code rasterisation.marquer_exterieur

## Maillage

La grille hexagonale utilise des coordonnées axiales : chaque maille est repérée par deux entiers $(q, r)$. Pour savoir dans quelle maille tombe un point, on calcule des coordonnées fractionnaires puis on les arrondit à l'hexagone le plus proche. L'arrondi se fait en coordonnées cubiques $(q, r, s)$ avec $q + r + s = 0$ : on arrondit les trois, puis on corrige celle qui s'est le plus écartée, pour que la somme reste nulle.

::: code maillage.Maillage

L'indice d'une maille est « dense » : il ne sert qu'à ranger les comptages dans un tableau. `np.bincount` peut alors compter, en une seule opération, les pixels de chaque niveau dans chaque maille, ce qui est beaucoup plus rapide qu'un regroupement.

La taille par défaut est fixe : 500 m entre deux centres voisins, c'est-à-dire la largeur d'un hexagone d'un côté plat à l'autre, quelle que soit la surface analysée. Pour calculer la France par morceaux, `couvrant` accepte une origine imposée : deux fenêtres différentes partagent alors exactement les mêmes hexagones.

On peut aussi choisir des mailles carrées. La classe a exactement les mêmes méthodes que la grille hexagonale (indice, centres, sommets, voisines), ce qui fait que tout le reste du calcul fonctionne sans changement : seule la fabrique `creer_maillage` choisit l'une ou l'autre.

::: code maillage.MaillageCarre

L'écart au voisinage a besoin des voisines sur deux couronnes. On les obtient en prenant les voisines des voisines, puis en retirant la maille elle-même et les doublons.

::: code maillage._anneau

## France entière

Une carte nationale ne tient pas en mémoire d'un bloc à 10 m. Le module `national` découpe le calcul en tuiles de 25 km, sans rien changer au calcul lui-même. D'abord, le fichier est lu ligne par ligne et chaque polygone est rangé dans les tuiles qu'il touche ; un grand polygone est découpé à la fenêtre de chaque tuile au lieu d'être recopié en entier.

::: code national.decouper

Une tuile ne voit pas la côte : une zone sans couverture qui touche son bord peut être la mer comme un trou au milieu des terres. On repère donc l'extérieur sur un aperçu national à 100 m, puis on le précise au pixel près dans chaque tuile : toute zone vide connexe qui touche l'extérieur national est extérieure.

::: code national.appliquer_exterieur

Chaque tuile est calculée avec une marge de 3 km et ne garde que les mailles dont le centre est dans son cœur. Le résultat de chaque tuile est écrit sur le disque : un calcul interrompu reprend où il s'était arrêté.

::: code national.calculer_tuiles

L'assemblage réunit les mailles de toutes les tuiles sur un maillage national et les note ensemble. Les pixels restent sur le disque, tuile par tuile : l'outil les relit seulement pour la maille ou la portion de carte qu'on regarde.

::: code national.assembler

## Critères

Les critères sont calculés en trois passes sur le raster. L'ordre des passes compte, parce qu'un pixel ne doit être attribué qu'à un seul type d'anomalie.

1. **Composantes connexes.** Pour chaque niveau, `scipy.ndimage.label` numérote les zones d'un seul tenant. On en tire les confettis (400 m² ou moins, qui tranchent d'au moins deux niveaux) et les zones isolées (bordées à 80 % par un même niveau, avec au moins deux niveaux d'écart). Une zone plus étroite que deux pixels en moyenne est laissée aux bandes fines, mais seulement si elle est assez longue pour en être une (150 m par défaut) : un petit amas en L reste une zone isolée.
1b. **Zones composites.** Une petite zone peut mêler deux niveaux, par exemple un carré de couverture limitée parsemé de pixels sans couverture au milieu de très bonne couverture. Morceau par morceau, aucun n'est entouré par un seul niveau. Pour chaque niveau A, on étiquette donc aussi les zones d'un seul tenant faites d'autres niveaux que A ; on garde celles de 2 000 m² à 5 ha, entourées par A, dont la moitié des pixels sont à deux niveaux ou plus et dont le bord est brutal (ou qui forment un rectangle parfait). Les confettis qu'elles contiennent sont retirés du morcellement.
2. **Bandes fines.** Ouverture morphologique de chaque niveau par un carré de trois pixels : ce qui disparaît est plus étroit que trois pixels. On garde les morceaux longs, rectilignes et bordés par un même niveau.
3. **Transitions.** On repère les paires de pixels voisins avec deux niveaux d'écart ou plus, hors pixels déjà attribués et hors bords des petites zones, puis on ne garde que les ruptures d'au moins 100 m.
4. **Frontières droites.** On cherche les suites de frontières consécutives le long des lignes, puis le long des colonnes.

Tous les seuils viennent d'un dictionnaire de valeurs par défaut, que l'interface peut remplacer type par type.

Pour savoir ce qui borde chaque zone, on ne repasse pas sur tout le raster à chaque fois : on calcule une seule fois la liste des paires de pixels voisins de niveaux différents, et on la réutilise pour chaque niveau.

::: code descripteurs._aretes

::: code descripteurs._classes_voisines

La fonction principale enchaîne les passes.

::: code descripteurs.calculer_descripteurs

Cette fonction est longue parce qu'elle fait tout en un minimum de passages sur 37 millions de pixels. Les commentaires dans le code découpent les passes. Pour les bandes fines, la longueur et la largeur d'un morceau viennent des valeurs propres de la covariance de ses pixels : pour un segment de $N$ pixels, la variance le long de l'axe vaut $(N^2 - 1)/12$.

La détection des suites de frontières est une astuce classique : on encadre chaque ligne de zéros, on prend la différence, et les débuts et fins de suites sont les positions où la différence vaut +1 et -1.

::: code descripteurs._runs

## Score

Le score combine trois détecteurs. ECOD est écrit directement : pour chaque critère, on trie les valeurs et `np.searchsorted` donne, pour chaque maille, combien de mailles ont une valeur au moins aussi grande. Le logarithme de cette proportion mesure la rareté.

::: code scoring._ecod_droite

Avant Isolation Forest et la distance aux voisins, les critères sont mis à la même échelle (division par le 90e centile, puis logarithme), sinon le critère qui a les plus grandes valeurs dominerait les distances.

::: code scoring._transformer

La fonction principale enchaîne les trois détecteurs, les ramène entre 0 et 1 par la normalisation de Kriegel, fait la moyenne et attribue le type. Le type est la famille de critères qui apporte le plus au score ECOD. Si aucun critère n'est dans les 5 % les plus extrêmes, c'est la combinaison qui est rare, et on parle d'atypie combinée.

::: code scoring.scorer

La distance aux plus proches voisins demande une précaution. La plupart des mailles ont exactement les mêmes critères (une couverture uniforme donne des critères tous nuls) : à La Réunion, 1 800 vecteurs distincts pour 11 600 mailles. Avec autant de copies, l'arbre de recherche dégénère et le temps croît comme le carré du nombre de mailles : 100 s pour 185 000 mailles, plusieurs heures pour la France. On fait donc la recherche sur les vecteurs distincts, puis on déplie les répétitions. Le résultat est exactement le même (écart de 10⁻¹⁶ sur La Réunion) ; la France entière passe en une dizaine de secondes.

::: code scoring._knn_moyen

Les poids réglables dans l'onglet Score entrent à deux endroits de cette fonction : ils multiplient l'apport ECOD de chaque critère, et ils étirent ou écrasent les axes avant Isolation Forest et les plus proches voisins. Le score final est la moyenne des trois détecteurs, pondérée par leurs poids. L'analyse garde les critères en mémoire ; changer un poids appelle seulement cette fonction, d'où un recalcul en quelques secondes.

::: code scoring._unifier

## Objets

Les objets d'anomalie sont ce qui rend le résultat lisible. Le calcul des critères a déjà gardé la trace des longues frontières droites et des enclaves ; on y ajoute les bandes et les ruptures en regroupant les pixels marqués en zones d'un seul tenant (8-connexité, pour qu'une bande en diagonale reste d'un seul morceau).

::: code objets._composantes

La rareté d'un objet est une fréquence empirique : la part des objets du même genre, sur toute la zone, qui sont au moins aussi marqués. C'est ce qui permet d'écrire « 3 frontières sur 983 542 sont aussi longues ».

::: code objets._rarete_queue

La géométrie d'un objet n'est calculée que quand on clique dessus : on relit la zone dans le raster et on la convertit en polygone en assemblant une boîte par suite horizontale de pixels.

::: code objets.Objets

## Terrain

Le module `contexte` va chercher deux informations sur la Géoplateforme de l'IGN, sans clé. Les bâtiments viennent du service WFS de la BD TOPO : on découpe la zone en carrés de 4 km, on pagine par 5 000 bâtiments, et on ne garde de chacun que son centre et sa surface au sol. Un bâtiment n'est compté que dans le carré qui contient son centre.

::: code contexte.batiments

Les altitudes viennent du service de calcul altimétrique, interrogé en POST par paquets de 5 000 points, en respectant la limite de 5 requêtes par seconde.

::: code contexte.altitudes

Les deux sont rangés sur des grilles (50 m pour le bâti, 100 m pour le relief) et gardés sur le disque. On en tire ensuite, pour n'importe quel maillage, la part de bâti et le dénivelé de chaque maille.

::: code contexte.par_maille

Les règles d'explication sont volontairement simples, pour que l'équipe métier puisse les discuter : une maille signalée est explicable si elle est bâtie ou en relief marqué et que son type peut s'expliquer ainsi. Une discontinuité rectiligne ne l'est jamais.

::: code explication.expliquer

## Exports

L'export Excel est pensé pour une équipe qui trie, filtre et annote. Chaque feuille commence par le titre de la carte (opérateur, technologie, trimestre, territoire) et une ligne qui dit d'où vient la liste : zone analysée, nombre de mailles signalées, taille des mailles, réglages, date d'export. Viennent ensuite les mailles signalées dans l'ordre du classement, avec la phrase du critère qui pèse le plus, l'objet principal, les coordonnées GPS, un lien vers Géoportail et un lien qui rouvre l'endroit dans l'outil ; puis les objets un par un ; puis les réglages. La mise en forme (en-têtes pétrole, titre et en-têtes figés, filtres, impression en paysage) est faite avec openpyxl.

Le lien vers l'outil donne une position plutôt qu'un numéro de maille : un numéro ne vaut que pour une analyse donnée (une région, une autre taille de maille changent la numérotation), alors qu'une position vaut pour toutes. L'outil cherche la maille qui contient ce point dans l'analyse ouverte.

::: code pipeline.maille_en

::: code pipeline.exporter_excel

Les exports GeoPackage et CSV partent du même tableau, une ligne par maille, trié par score.

::: code pipeline.tableau

## Rapport

Le rapport PDF est écrit en LaTeX par le serveur, avec les polices du site (IBM Plex), fournies dans le paquet. La première page résume l'analyse et montre toute la zone, avec les mailles détaillées cerclées et numérotées ; les mailles sont ensuite présentées deux par page. Pour chaque maille, on découpe un carré autour d'elle dans le raster, on colorie en orange les pixels en cause qui sont à l'intérieur de la maille, et on les entoure avec une étiquette.

::: code rapport.image_pixels

La photo aérienne vient du service WMS de l'IGN, qui renvoie de temps en temps une erreur passagère : on réessaie donc plusieurs fois avant d'abandonner. Le relief est calculé à partir d'une grille de 70 x 70 altitudes du RGE ALTI (un point tous les 20 m environ) : ombrage avec un soleil au nord-ouest à 45 degrés, et courbes de niveau. Les trois images de chaque anomalie sont obligatoires : s'il en manque une, le rapport n'est pas produit et l'outil dit lesquelles manquent. Le rapport est livré en LaTeX (une archive avec le .tex, les images et les polices, qui se compile avec XeLaTeX, sur Overleaf par exemple) ou directement en PDF.

::: code rapport.image_relief

La vue d'ensemble de la première page reprend toute la zone au pixel près, réduite, avec les mailles signalées et les numéros du rapport.

::: code rapport.apercu_general

## Fond photo

Le fond photo de la carte est le millésime de photo aérienne le plus proche de la date de la carte. Plutôt que de figer la liste des millésimes dans le code, on lit une fois par jour le catalogue du service de tuiles de l'IGN et on garde les couches datées qui couvrent l'endroit.

::: code fonds.couches_datees

Le choix préfère un millésime antérieur ou égal à la date de la carte : la photo montre alors un terrain qui existait au moment du calcul. Si la carte est plus récente que le dernier millésime daté, la photo la plus récente est la plus proche.

::: code fonds.millesime

## Contrôle et comparaison

Le contrôle par défauts injectés fabrique quatre défauts dans des mailles saines, en évitant de toucher deux mailles voisines pour pouvoir attribuer chaque détection à un seul défaut.

::: code controle.injecter

La comparaison avec une autre carte rastérise la carte de référence sur la même grille, puis vérifie pour chaque objet si la même configuration de pixels s'y retrouve.

::: code comparaison._present

## Serveur et interface

Le serveur est une petite application Flask. Les calculs longs tournent dans un fil d'exécution séparé, un seul à la fois, et l'interface demande régulièrement où ils en sont. Les analyses complètes des cartes publiées sont calculées à l'avance et rechargées depuis un fichier compressé, ce qui rend l'ouverture immédiate ; les limites de taille des calculs en direct se règlent par variables d'environnement selon la mémoire du serveur.

::: code precalcul.enregistrer

Une analyse se lance par une requête de l'interface ; le calcul tourne en arrière-plan et l'interface suit sa progression. La case « Lever la limite de taille » transmet `sans_limite` : les limites de surface et de taille de fichier ne s'appliquent plus.

::: code app.lancer_analyse

L'accès direct à une maille par son numéro passe par la même requête que le clic sur la carte. Un numéro hors de l'analyse renvoie un message clair plutôt qu'une erreur.

::: code app.maille

Avant de lancer une analyse, l'outil affiche le temps qu'elle prendra. Il dépend surtout de deux nombres connus d'avance : les pixels du raster (la rastérisation et les critères les parcourent tous) et les mailles (le score en dépend, et c'est là que joue leur taille : à surface égale, des mailles de 100 m sont 25 fois plus nombreuses que des mailles de 500 m). Les coefficients ont été mesurés sur La Réunion ; comme le serveur n'a pas la même vitesse, chaque analyse note sa durée réelle et l'estimation est corrigée par le rapport médian « réel / prévu » des dernières analyses.

::: code estimation.prevoir

La page « Derniers rapports » liste les PDF déposés dans `static/rapports/`, avec le titre et la date donnés dans `rapports.json` ; un PDF sans fiche est listé sous son nom.

::: code app.rapports

La couverture est affichée en tuiles calculées à la demande, au format des fonds de carte web. Pour chaque pixel d'écran de la tuile, on cherche le pixel de 10 m qui le contient, au plus proche voisin. C'est ce qui fait que les objets d'anomalie, dessinés en vecteur, tombent exactement sur les pixels à tous les zooms.

::: code rendu.tuile

Les analyses de chaque carte du serveur sont préparées à l'avance, avec les seuils par défaut et avec ceux de chaque préréglage livré. Quand on choisit un préréglage, l'outil sert l'analyse préparée avec ses seuils, puis applique ses poids par un nouveau score, ce qui ne demande pas de recalcul ; tout autre réglage relance le calcul.

::: code precalcul.seuils_prepares

Par défaut, le site n'a aucun mot de passe : toutes les fonctions sont ouvertes. Un identifiant et un mot de passe facultatifs, réglés à l'installation, peuvent réserver à l'équipe les préréglages, la lecture des avis et les calculs de la France entière et du serveur ; le serveur n'en garde alors qu'un hachage.

::: code app.installer_acces

Une carte peut être importée directement depuis data.arcep.fr : c'est le serveur qui télécharge le fichier, pour qu'une carte de plusieurs centaines de mégaoctets n'ait jamais à passer par le poste de l'utilisateur.

L'interface est écrite en JavaScript sans framework, avec MapLibre GL pour la carte. Les fonds de carte viennent de la Géoplateforme de l'IGN, qui ne demande pas de clé. Le calcul, lui, est entièrement dans les modules décrits ci-dessus : l'interface ne fait qu'appeler le serveur et afficher ses réponses.
