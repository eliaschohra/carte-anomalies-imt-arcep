"""Préréglages livrés avec l'outil.

Un préréglage règle trois choses à la fois :
- les seuils de détection des objets (onglet Analyse, « Régler les seuils ») ;
- le poids de chaque critère dans le score (onglet Score) ;
- le score minimal pour qu'une maille soit signalée.

Les trois préréglages ci-dessous sont fournis à tous. L'équipe peut les ajuster
depuis le site : la version ajustée est enregistrée à part (presets_seuils.json,
avec l'historique des versions) et l'original reste toujours restaurable.
Leur texte dit pourquoi ils sont réglés ainsi : c'est notre avis, à partir des
cartes de La Réunion et de la France que nous avons regardées une à une.
"""

PERTINENCE = {
    # Notre avis sur chaque type, montré à côté des anomalies (de 1 à 3) : à
    # quel point un objet de ce type signale un vrai défaut de la carte.
    "Discontinuité rectiligne": (3, "Une frontière parfaitement droite et longue n'existe pas dans la nature : presque toujours une limite de tuile ou de traitement."),
    "Transition brutale": (3, "Passer sans transition de « très bonne » à « aucune » couverture arrive rarement sur le terrain : souvent un défaut de simulation ou de fusion."),
    "Zone isolée": (2, "Trou ou îlot de couverture : parfois un vrai relief ou un bâtiment, parfois un artefact. À regarder sur la photo."),
    "Écart au voisinage": (2, "Une maille qui tranche sur ses voisines : utile pour repérer une zone mal simulée, moins précis sur la cause."),
    "Bande fine": (1, "Lanière d'un ou deux pixels : très fréquente le long des frontières, souvent un simple effet de découpage sans conséquence pour l'usager."),
    "Morcellement": (1, "Frontière mitée de petits confettis : bruit habituel des cartes simulées, rarement un défaut qui compte."),
    "Atypie combinée": (2, "Aucun critère extrême seul, mais une combinaison rare : à regarder au cas par cas."),
}

INTEGRES = [
    {
        "id": "optimise",
        "nom": "Optimisé (recommandé)",
        "integre": True,
        "description": (
            "Notre réglage pour l'usage courant. On baisse ce qui produit surtout du bruit : les bandes fines "
            "(on ne garde que celles longues d'au moins 250 m, et leur poids dans le score est divisé par deux), le morcellement (il faut au moins 8 confettis, et son poids passe à un quart) et les zones isolées de moins de 800 m². "
            "On renforce ce qui signale presque toujours un défaut de fabrication de la carte : les frontières "
            "droites (poids 1,5) et les transitions brutales (poids 1,25). Résultat : moins de "
            "mailles signalées, mais une bien plus grande part de vrais défauts."
        ),
        "seuils": {"bande_longueur_m": 250, "morcel_min": 8, "isole_surface_min_m2": 800},
        "poids": {"bandes_fines": 0.5, "micro_zones": 0.25, "densite_frontieres": 0.5, "bords_rectilignes": 1.5, "transitions_brutales": 1.25},
        "score": 0.9,
    },
    {
        "id": "general",
        "nom": "Général (large)",
        "integre": True,
        "description": (
            "Presque aucun tri : tous les critères comptent autant, les seuils sont ceux d'origine et une maille "
            "est signalée dès un score de 0,75. On obtient beaucoup de mailles, à trier soi-même dans le tableur "
            "(bouton Exporter, une colonne par critère, triable). Utile pour une première revue d'un nouveau "
            "territoire, ou pour décider soi-même de ce qui compte."
        ),
        "seuils": {},
        "poids": {},
        "score": 0.75,
    },
    {
        "id": "artefacts",
        "nom": "Défauts de fabrication (strict)",
        "integre": True,
        "description": (
            "Seulement ce qui ressemble à une erreur de traitement de la carte, avec très peu de fausses alertes : "
            "frontières droites d'au moins 1 km, le seuil demandé par l'Arcep (poids 2), transitions brutales d'au moins 150 m (poids 1,5), "
            "bandes longues d'au moins 300 m. Le morcellement, la densité de frontières et les petites zones "
            "isolées ne comptent plus, et il faut un score de 0,95. Peu de mailles, presque toutes à corriger : "
            "le bon point de départ pour un signalement à l'opérateur."
        ),
        "seuils": {"rect_longueur_m": 1000, "rupture_longueur_m": 150, "bande_longueur_m": 300,
                   "morcel_min": 12, "isole_surface_min_m2": 2000, "isole_ecart": 3},
        "poids": {"bords_rectilignes": 2, "transitions_brutales": 1.5, "bandes_fines": 1, "micro_zones": 0, "densite_frontieres": 0,
                  "zones_isolees": 0.75, "ecart_voisinage": 0.5},
        "score": 0.95,
    },
]


def par_id(pid: str) -> dict | None:
    return next((p for p in INTEGRES if p["id"] == pid), None)
