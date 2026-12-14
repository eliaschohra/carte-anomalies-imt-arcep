"""Serveur de l'outil et des pages de présentation.

On a choisi une application web plutôt qu'un exécutable ou une application
Java : le calcul reste en Python, avec exactement le code de la ligne de
commande, et l'Arcep n'a rien à installer, une adresse suffit.

En local :      python -m carto_anomalies.app
Sur le serveur : gunicorn "carto_anomalies.app:creer_app()" (voir deploiement/)

Réglages par variables d'environnement :
  CARTO_DONNEES      dossiers de .gpkg séparés par « ; » (ou « : » sous Linux)
  CARTO_PUBLIC       1 sur un serveur public : dépôt de fichiers limité
  CARTO_DEPOT_MAX_MO taille maximale d'un fichier déposé (100 par défaut en public)
  CARTO_SELECTION_MAX_KM2  surface maximale d'une sélection calculée en direct en public (600)
  CARTO_FICHIER_MAX_MO     taille maximale d'une carte analysée en entier en direct en public (12)
  CARTO_ARCEP              1 pour autoriser l'import direct depuis data.arcep.fr (1 par défaut)
  CARTO_ADMIN_USER, CARTO_ADMIN_HASH   accès équipe : tout le site reste ouvert ; l'identifiant et le
                           mot de passe servent aux actions de l'équipe (préréglages, avis, France
                           entière, calculs du serveur). CARTO_ADMIN_HASH est un hachage werkzeug,
                           jamais le mot de passe en clair
  CARTO_SECRET             clé de signature des sessions (générée et gardée sur le disque sinon)

Les calculs lourds tournent dans un fil d'exécution séparé, un seul à la
fois ; l'interface interroge /api/tache/<id> pour afficher la progression.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import shapely
from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_from_directory, session

from . import contexte as C
from .descripteurs import SEUILS_DEFAUT
from .explication import REGLES_DEFAUT
from .lecture import lire_couverture
from .maillage import PAS_DEFAUT
from .pipeline import Parametres, analyser
from .precalcul import charger as charger_precalcul
from .precalcul import chemin_cache
from .precalcul import variantes as variantes_precalcul
from .rasterisation import EXTERIEUR, Grille, choisir_resolution, marquer_exterieur, rasteriser_niveaux
from .rendu import image_mercator

RACINE = Path(__file__).resolve().parent
STATIQUE = RACINE / "static"
CONTENU = STATIQUE / "contenu"

PAGES = [
    ("projet", "Projet"),
    ("donnees", "Données"),
    ("demarche", "Démarche"),
    ("maillage", "Maillage"),
    ("anomalies", "Anomalies"),
    ("detecteurs", "Détecteurs"),
    ("validation", "Validation"),
    ("guide", "L'outil"),
]
# La page « L'outil » (mode d'emploi) est générée sous le nom outil.json ;
# /outil est l'outil lui-même.
FICHIER_PAGE = {"guide": "outil"}


class LRU(OrderedDict):
    """Dictionnaire borné : sur 1 Go de mémoire, on ne garde que l'essentiel."""

    def __init__(self, taille):
        super().__init__()
        self.taille = taille

    def __setitem__(self, k, v):
        super().__setitem__(k, v)
        self.move_to_end(k)
        while len(self) > self.taille:
            self.popitem(last=False)


class CouvertureSeule:
    """Couverture d'une carte pas encore analysée, servie en tuiles au pixel
    près (mêmes couleurs et mêmes calques par niveau que l'analyse)."""

    def __init__(self, L, grille, crs, source=None):
        self.L, self.grille, self.crs = L, grille, crs
        self.source = source  # grille du pixel d'origine, pour le dessiner net (voir rendu.caler_sur_source)
        self._fils = threading.local()

    def tuile(self, z, x, y, masque=15):
        from pyproj import Transformer

        from .rendu import tuile

        if getattr(self._fils, "merc", None) is None:
            self._fils.merc = Transformer.from_crs(3857, self.crs, always_xy=True)
        return tuile(self.L, self.grille, self._fils.merc, z, x, y, masque=masque, source=self.source)


class Etat:
    def __init__(self, dossiers, public, depot_max_mo):
        self.dossiers = [Path(d) for d in dossiers]
        self.public = public
        self.depot_max = depot_max_mo * 1024 * 1024
        self.depots = Path(os.environ.get("CARTO_DEPOTS", Path.home() / ".carto_anomalies" / "depots"))
        self.executeur = ThreadPoolExecutor(max_workers=1)
        self.verrou = threading.Lock()
        self.taches = LRU(50)
        self.jeux = LRU(1)  # fichiers complets (polygones), coûteux
        self.analyses = LRU(3)
        self.images = LRU(3)
        self.apercus = LRU(4)
        self.couvertures = LRU(2)  # couverture seule au pixel près, par carte ouverte
        self.tuiles = LRU(2000)
        self.rapports = LRU(3)
        self.cadres = LRU(20)  # système, emprise et résolution d'une carte, pour l'estimation du temps
        self.surfaces = LRU(20)  # surface couverte (hors mer) d'une carte, en m², même usage
        self.journal_durees = self.depots.parent / "durees_analyses.jsonl"
        self.calculs = {}  # calculs nationaux lancés depuis le site : pid -> Popen
        self.vitesses = {}  # vitesse mesurée du calcul national, par dossier de travail
        # France entière : une seule copie en mémoire, partagée par tous les
        # visiteurs (plusieurs Go : la recharger à chaque ouverture faisait
        # tomber le serveur). Clé : chemin de l'analyse préparée.
        self.national_ouvert = {}
        self.verrou_france = threading.Lock()
        # Analyses déjà faites, gardées sur le disque : après un redémarrage du
        # serveur, ou quand la mémoire a fait de la place pour une autre
        # analyse, on les relit au lieu de répondre « analyse expirée ».
        self.sessions = Path(os.environ.get("CARTO_SESSIONS", self.dossiers[0] / "sessions"))
        self.verrou_sessions = threading.Lock()

    def fichiers(self) -> dict:
        """Fichiers disponibles, identifiés par une empreinte : l'interface ne
        manipule jamais de chemin, pour qu'on ne puisse pas lire n'importe
        quel fichier du serveur."""
        vus, deja = {}, set()
        for d in self.dossiers + [self.depots]:
            if not d.exists():
                continue
            for f in sorted(d.rglob("*.gpkg")):
                fid = hashlib.sha1(str(f.resolve()).encode()).hexdigest()[:10]
                signature = (f.name, f.stat().st_size)  # même fichier rangé à deux endroits
                if fid in vus or signature in deja:
                    continue
                deja.add(signature)
                # Le précalcul peut être à côté du fichier ou dans n'importe
                # quel dossier de données (il est identifié par nom et taille).
                candidats = [chemin_cache(p / "precalcul", f) for p in [f.parent, *self.dossiers]]
                cache = next((c for c in candidats if c.exists()), candidats[0])
                entree = {"id": fid, "chemin": f, "nom": f.name, "taille": f.stat().st_size, "prepare": cache.exists(), "cache": cache}
                if taille_nationale(entree["taille"]):
                    # France entière : une analyse préparée par taille de
                    # mailles ; on ouvre par défaut la plus récente.
                    vs = variantes_precalcul([p / "precalcul" for p in [f.parent, *self.dossiers]], f)
                    entree["variantes"] = [{"id": v["cle"] or "_", "pas": v.get("pas") or pas_de_cle(v["cle"]), "seuils": v.get("seuils") or {}} for v in vs]
                    if vs:
                        entree["prepare"], entree["cache"] = True, vs[0]["chemin"]
                vus[fid] = entree
        return vus


class Arrete(Exception):
    """Levée dans un calcul quand quelqu'un demande son arrêt."""


def taille_nationale(octets: int) -> bool:
    """Carte trop grande pour être chargée d'un bloc (la France entière) :
    elle se calcule tuile par tuile, voir national.py."""
    from .national import TAILLE_NATIONALE_MO

    return octets > float(os.environ.get("CARTO_NATIONAL_MO", TAILLE_NATIONALE_MO)) * 1024 * 1024


def pas_de_cle(cle: str | None) -> float | None:
    """p1000-s1a2b3c -> 1000."""
    try:
        return float(cle.split("-")[0][1:]) if cle else None
    except ValueError:
        return None


def processus_vivant(pid) -> bool:
    """Le processus tourne-t-il encore ? (sans jamais l'arrêter : sous
    Windows, os.kill(pid, 0) le tuerait)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # processus fini mais pas encore ramassé (zombie)
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[-1][:1] != "Z"
    except OSError:
        return True


def memoire_disponible() -> tuple[float | None, float | None]:
    """(mémoire disponible, mémoire totale) en octets. Sur le serveur, le
    site tourne dans un service limité (MemoryMax) : un calcul lancé depuis
    le site partage cette limite, c'est elle qui compte."""
    dispo, total = [], None
    try:
        lignes = dict(ligne.split(":", 1) for ligne in Path("/proc/meminfo").read_text().splitlines() if ":" in ligne)
        dispo.append(int(lignes["MemAvailable"].split()[0]) * 1024)
        total = int(lignes["MemTotal"].split()[0]) * 1024
    except (OSError, KeyError, ValueError):
        pass
    try:
        rel = next(ligne.split("::", 1)[1] for ligne in Path("/proc/self/cgroup").read_text().splitlines() if ligne.startswith("0::"))
        base = Path("/sys/fs/cgroup") / rel.strip().lstrip("/")
        mx = (base / "memory.max").read_text().strip()
        if mx != "max":
            dispo.append(int(mx) - int((base / "memory.current").read_text()))
            total = min(total or int(mx), int(mx))
    except (OSError, StopIteration, ValueError):
        pass
    if os.name == "nt":
        import ctypes

        class Etat(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        e = Etat()
        e.dwLength = ctypes.sizeof(Etat)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(e)):
            dispo.append(e.ullAvailPhys)
            total = e.ullTotalPhys
    return (float(min(dispo)) if dispo else None), (float(total) if total else None)



def installer_acces(app: Flask, E) -> None:
    """Accès équipe. Tout le site est ouvert (outil, pages, code, rapports) ;
    l'identifiant et le mot de passe servent seulement aux actions de
    l'équipe : créer, modifier ou supprimer un préréglage, voir et retirer
    les avis, lancer un calcul de la France entière, piloter les calculs du
    serveur. Le serveur ne garde qu'un hachage du mot de passe, dans un
    fichier d'environnement lisible par root (voir deploiement/installer.sh)."""
    import hmac
    import secrets

    from werkzeug.security import check_password_hash

    utilisateur = os.environ.get("CARTO_ADMIN_USER", "")
    hachage = os.environ.get("CARTO_ADMIN_HASH", "")
    actif = bool(utilisateur and hachage)
    cle = os.environ.get("CARTO_SECRET")
    if not cle:
        f = E.depots.parent / "secret_session"
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            if not f.exists():
                f.write_text(secrets.token_hex(32))
                f.chmod(0o600)
            cle = f.read_text().strip()
        except OSError:
            cle = secrets.token_hex(32)
    app.secret_key = cle
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=7 * 24 * 3600)

    def connecte() -> bool:
        return not actif or session.get("equipe") is True

    # Pour les actions réservées à l'équipe (lancer la France entière).
    app.config["CARTO_ACCES_ACTIF"] = actif
    app.config["CARTO_CONNECTE"] = connecte

    @app.context_processor
    def variables():
        return {"connecte": connecte(), "acces_actif": actif}

    @app.route("/connexion", methods=["GET", "POST"])
    def connexion():
        erreur = ""
        suite = request.values.get("suite", "/")
        if not suite.startswith("/") or suite.startswith("//"):
            suite = "/"
        if request.method == "POST":
            ok_u = hmac.compare_digest(request.form.get("identifiant", ""), utilisateur)
            ok_p = bool(hachage) and check_password_hash(hachage, request.form.get("mot_de_passe", ""))
            if actif and ok_u and ok_p:
                session.clear()
                session["equipe"] = True
                session.permanent = True
                return redirect(suite)
            time.sleep(1.0)  # ralentit les essais au hasard
            erreur = "Identifiant ou mot de passe incorrect."
        return render_template("connexion.html", pages=[], actif="", erreur=erreur, suite=suite)

    @app.get("/deconnexion")
    def deconnexion():
        session.clear()
        return redirect("/outil")


def creer_app(dossiers=None, public=None, depot_max_mo=None) -> Flask:
    app = Flask(__name__, static_folder=None, template_folder=str(RACINE / "templates"))
    sep = ";" if ";" in os.environ.get("CARTO_DONNEES", "") else os.pathsep
    if dossiers is None:
        dossiers = [d for d in os.environ.get("CARTO_DONNEES", "").split(sep) if d]
        base = RACINE.parent
        for d in (base / "donnees", base.parent / "Projet-commande-ARCEP-d-tection-d-anomalies" / "data" / "raw"):
            if d.exists():
                dossiers.append(str(d))
    if public is None:
        public = os.environ.get("CARTO_PUBLIC", "0") == "1"
    if depot_max_mo is None:
        depot_max_mo = int(os.environ.get("CARTO_DEPOT_MAX_MO", "100" if public else "4000"))
    E = Etat(dossiers, public, depot_max_mo)
    app.config["MAX_CONTENT_LENGTH"] = E.depot_max + 1024 * 1024
    installer_acces(app, E)

    NOMS_TACHES = {
        "_importer_arcep": "Import d'une carte",
        "_ouvrir": "Ouverture d'une carte",
        "_analyser": "Analyse",
    }

    def tache(fonction, *args, nom=None):
        """Lance un calcul en arrière-plan (un seul à la fois) et renvoie son
        numéro. Le calcul peut être arrêté : chaque appel à progression()
        vérifie si un arrêt a été demandé et interrompt alors le calcul."""
        tid = uuid.uuid4().hex[:10]
        etat = {"id": tid, "nom": nom or NOMS_TACHES.get(fonction.__name__, "Calcul"), "etat": "attente", "message": "En attente",
                "avancement": 0.0, "debut": time.time(), "etapes": [], "arret": False}
        E.taches[tid] = etat

        def progression(msg, f):
            if etat["arret"]:
                raise Arrete()
            with E.verrou:
                court = msg.split(" (")[0]
                if not etat["etapes"] or etat["etapes"][-1][0] != court:
                    etat["etapes"].append([court, round(time.time() - etat["debut"], 1)])
                etat["message"] = msg
                etat["avancement"] = float(min(max(f, 0.0), 1.0))

        def executer():
            if etat["arret"]:  # arrêté avant même de commencer
                etat["etat"], etat["message"] = "arrete", "Calcul arrêté avant de commencer."
                etat["duree"] = 0.0
                return
            etat["etat"] = "en cours"
            etat["debut_calcul"] = time.time()
            try:
                etat["resultat"] = fonction(progression, *args)
                etat["etat"] = "fini"
                etat["avancement"] = 1.0
            except Arrete:
                etat["etat"] = "arrete"
                etat["message"] = "Calcul arrêté."
            except MemoryError:
                etat["etat"] = "erreur"
                etat["message"] = "Mémoire insuffisante sur le serveur : sélectionnez une région plus petite."
            except Exception as e:  # l'erreur est renvoyée telle quelle à l'interface
                traceback.print_exc()
                etat["etat"] = "erreur"
                etat["message"] = f"{type(e).__name__} : {e}"
            etat["duree"] = round(time.time() - etat["debut"], 1)

        E.executeur.submit(executer)
        return tid

    def est_national(f) -> bool:
        return taille_nationale(f["taille"])

    # -- France entière : tailles de mailles prêtes, durées, lancement ------
    # Chaque taille de mailles calculée pour la France donne une analyse
    # préparée à part. Le bloc « France entière » de l'outil montre celles
    # qui sont prêtes (ouverture en quelques secondes) et, pour les autres,
    # la durée du calcul estimée d'après la vitesse réelle du serveur ; on
    # peut lancer le calcul depuis l'outil, il tourne en arrière-plan.

    def travail_de(f) -> Path:
        from .national import dossier_travail

        for racine in [None, *[Path(d) / "national" for d in E.dossiers]]:
            t = dossier_travail(f["chemin"], racine)
            if (t / "meta.json").exists():
                return t
        return dossier_travail(f["chemin"])

    def variantes_de(f) -> list[dict]:
        vs = variantes_precalcul([p / "precalcul" for p in [f["chemin"].parent, *E.dossiers]], f["chemin"])
        for v in vs:
            v["id"] = v["cle"] or "_"
            if not v.get("pas"):
                v["pas"] = pas_de_cle(v["cle"])
            if not v.get("pas"):
                # Calcul d'avant les variantes : sa taille est notée à côté de ses tuiles.
                try:
                    v["pas"] = float((travail_de(f) / "tuiles" / "pas.txt").read_text())
                except (OSError, ValueError):
                    pass
            v.setdefault("seuils", {})
        return vs

    def variante_pour(vs, pas, seuils):
        """(variante, à jour) : la France déjà calculée pour cette taille et
        ces seuils. À défaut d'un calcul avec les critères actuels, on rend
        celui d'avant (à jour = False) : il reste ouvrable, l'outil propose
        seulement de le refaire."""
        from .descripteurs import SEUILS_DEFAUT
        from .national import DEFAUTS_PAR_VERSION, VERSION_CRITERES, cle_variante, seuils_propres, version_de_cle

        s = seuils_propres(seuils)
        neuve = cle_variante(pas, s)
        v = next((v for v in vs if v["cle"] == neuve), None)
        if v:
            return v, True
        # Calculs d'avant les critères actuels : ouvrables, à refaire.
        anciens = [v for v in vs if version_de_cle(v["cle"]) < VERSION_CRITERES and float(v.get("pas") or 0) == float(pas)]
        anciens.sort(key=lambda v: -version_de_cle(v["cle"]))

        def propres_de(v):
            return {k: float(x) for k, x in (v.get("seuils") or {}).items()}

        # 1. Mêmes valeurs effectives (défauts de l'époque + réglages notés).
        voulu = {k: float(x) for k, x in {**SEUILS_DEFAUT, **s}.items()}
        for v in anciens:
            d = DEFAUTS_PAR_VERSION.get(version_de_cle(v["cle"]), SEUILS_DEFAUT)
            if {k: float(x) for k, x in {**d, **propres_de(v)}.items()} == voulu:
                return v, False
        # 2. Même rôle : réglages par défaut de l'époque, ou mêmes écarts aux
        #    défauts (un préréglage calculé avant que les défauts changent).
        for v in anciens:
            if propres_de(v) == {k: float(x) for k, x in s.items()}:
                return v, False
        return None, False

    def analyse_reglage(f, params):
        """Analyse préparée avec les seuils d'un préréglage livré, si les
        autres réglages qui changent le calcul sont ceux par défaut."""
        from .precalcul import chemin_reglage

        if params.controle or params.forme != "hexagone" or not params.ignorer_exterieur:
            return None
        if params.pas is not None and float(params.pas) != PAS_DEFAUT:
            return None
        if any(float(v) != 1.0 for v in (params.poids_modeles or {}).values()):
            return None
        for p in [f["chemin"].parent, *E.dossiers]:
            c = chemin_reglage(p / "precalcul", f["chemin"], params.seuils)
            if c is not None and c.exists():
                return c
        return None

    def trouver_variante(f, pas, seuils):
        return variante_pour(variantes_de(f), pas, seuils)[0]

    def vitesse_nationale(travail: Path) -> tuple[float, dict]:
        """Rapport « durée réelle d'une tuile sur ce serveur / durée mesurée
        sur la machine de référence », d'après les calculs déjà faits."""
        from .estimation import duree_tuile, facteur_serveur

        # Recalculée dès qu'un calcul note de nouvelles durées.
        try:
            version = (travail / "durees.json").stat().st_mtime
        except OSError:
            version = 0
        memo = E.vitesses.get(str(travail))
        if memo and memo[0] == version:
            return memo[1], memo[2]
        res = None
        try:
            d = json.loads((travail / "durees.json").read_text())
        except (OSError, ValueError):
            d = {}
        for cle, v in (d.get("variantes") or {}).items():
            t = v.get("tuiles") or {}
            if t.get("n", 0) >= 5 and (res is None or t["n"] > res[1]["tuiles"]):
                pas = v.get("pas") or pas_de_cle(cle) or PAS_DEFAUT
                moy = t["s"] / t["n"]
                res = (moy / duree_tuile(pas), {"source": "mesure", "tuiles": t["n"], "par_tuile_s": round(moy, 1), "pas": pas})
        if res is None and (travail / "tuiles").exists():
            # Calcul d'avant ces mesures : les dates d'écriture des tuiles
            # donnent le temps de chacune (les arrêts, plus longs, sont exclus).
            ts = np.sort([p.stat().st_mtime for p in (travail / "tuiles").glob("*.pkl.gz")])
            ecarts = np.diff(ts)
            ecarts = ecarts[ecarts < 900]
            if len(ecarts) >= 5:
                try:
                    pas = float((travail / "tuiles" / "pas.txt").read_text())
                except (OSError, ValueError):
                    pas = PAS_DEFAUT
                moy = float(ecarts.sum()) / len(ecarts)
                res = (moy / duree_tuile(pas), {"source": "dates", "tuiles": int(len(ecarts)), "par_tuile_s": round(moy, 1), "pas": pas})
        if res is None:
            f_, n = facteur_serveur(E.journal_durees)
            res = (f_, {"source": "defaut", "analyses": n})
        E.vitesses[str(travail)] = (version, res[0], res[1])
        return res

    def etat_decoupage(f, travail: Path) -> dict:
        """Ce qui est déjà fait, quelle que soit la taille des mailles."""
        from .estimation import NATIONAL
        from .national import TUILE_M, VERSION_DECOUPAGE

        try:
            meta = json.loads((travail / "meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        if meta.get("decoupe_finie") and meta.get("version") == VERSION_DECOUPAGE:
            n = sum(1 for _ in (travail / "seaux").glob("*.pkl"))
            try:
                faites = len((travail / "rasters" / "faites.txt").read_text().split())
            except OSError:
                faites = 0
            return {"decoupe": True, "n_tuiles": n, "rasters": max(0, n - faites), "decoupage_mo": 0}
        _, emprise, _ = _cadre(f["id"])
        ni = math.ceil((emprise[2] - emprise[0]) / TUILE_M)
        nj = math.ceil((emprise[3] - emprise[1]) / TUILE_M)
        n = max(1, round(ni * nj * NATIONAL["part_tuiles_utiles"]))
        return {"decoupe": False, "n_tuiles": n, "rasters": n, "decoupage_mo": f["taille"] / 1e6, "approx": True}

    def etat_calcul(travail: Path) -> dict | None:
        """Calcul de la France en cours (ou dernier calcul), lu sur le disque :
        il peut avoir été lancé depuis l'outil ou par la commande du serveur."""
        for pid, p in list(E.calculs.items()):
            if p.poll() is not None:  # ramasse les processus finis
                E.calculs.pop(pid, None)
        try:
            e = json.loads((travail / "calcul_en_cours.json").read_text())
        except (OSError, ValueError):
            return None
        fini = e.get("phase") in ("fini", "erreur", "arrete")
        e["actif"] = not fini and processus_vivant(e.get("pid")) and time.time() - e.get("maj", 0) < 1800
        if not fini and not e["actif"]:
            e["etape"], e["phase"] = e.get("phase"), "interrompu"
        e["depuis_s"] = round(time.time() - e.get("debut", time.time()))
        return e

    def droit_lancer() -> tuple[bool, str]:
        if app.config.get("CARTO_ACCES_ACTIF"):
            return app.config["CARTO_CONNECTE"](), "Réservé à l'équipe : connectez-vous pour lancer un calcul de la France entière."
        if E.public:
            return False, "Sur ce serveur public, la France entière se calcule depuis le serveur (voir deploiement/README.md)."
        return True, ""

    def surface_nationale(f, vs, dec) -> tuple[float, bool]:
        """Surface couverte (m²), pour compter les mailles d'une taille."""
        from .estimation import NATIONAL, aire_maille

        for v in vs:
            if v.get("mailles") and v.get("pas"):
                return v["mailles"] * aire_maille(v["pas"]), True
        if f["id"] in E.surfaces:
            return E.surfaces[f["id"]], True
        return dec["n_tuiles"] * NATIONAL["km2_par_tuile_utile"] * 1e6, False

    def panneau_national(f, seuils=None, pas_en_plus=None) -> dict:
        from .estimation import TAILLES_NATIONALES, estimer_national
        from .national import cle_variante, dossiers_variante, seuils_propres

        s = seuils_propres(seuils)
        travail = travail_de(f)
        vs = variantes_de(f)
        dec = etat_decoupage(f, travail)
        facteur, calibrage = vitesse_nationale(travail)
        surface, surface_connue = surface_nationale(f, vs, dec)
        dispo, total = memoire_disponible()
        calcul = etat_calcul(travail)
        tailles = set(TAILLES_NATIONALES) | {float(v["pas"]) for v in vs if v.get("pas") and v.get("seuils", {}) == s}
        if pas_en_plus:
            try:
                tailles.add(float(pas_en_plus))
            except (TypeError, ValueError):
                pass
        lignes = []
        for p in sorted(float(x) for x in tailles):
            cle = cle_variante(p, s)
            prete, a_jour = variante_pour(vs, p, s)
            dossier_t = dossiers_variante(travail, cle)[0]
            faites = sum(1 for _ in dossier_t.glob("*.pkl.gz")) if dossier_t.exists() else 0
            est = estimer_national(p, dec["n_tuiles"], surface, {**dec, "tuiles": max(0, dec["n_tuiles"] - faites)}, facteur,
                                   calibrage["source"] != "defaut", dispo)
            ligne = {"pas": p, "cle": cle, "mailles": est["mailles"], "estimation": est, "tuiles_faites": faites,
                     "en_cours": bool(calcul and calcul["actif"] and calcul.get("variante") == cle)}
            if prete:
                ligne.update(prete=True, id=prete["id"], mailles=prete.get("mailles") or est["mailles"], ouverture_s=prete.get("ouverture_s"),
                             calcule_le=prete.get("calcule_le") or time.strftime("%Y-%m-%d %H:%M", time.localtime(prete["mtime"])),
                             duree_calcul_s=prete.get("duree_calcul_s"), ancienne=not a_jour)
            lignes.append(ligne)
        ok, raison = droit_lancer()
        return {
            "lignes": lignes,
            "variantes": [{k: v.get(k) for k in ("id", "pas", "seuils", "mailles", "calcule_le", "duree_calcul_s", "ouverture_s")} for v in vs],
            "seuils": s, "calibrage": calibrage, "facteur": round(facteur, 2), "decoupage": dec, "surface_km2": round(surface / 1e6), "surface_connue": surface_connue,
            "memoire_dispo_o": dispo, "memoire_totale_o": total, "calcul": calcul, "peut_lancer": ok, "raison": raison,
        }

    def lancer_national(f, pas: float, seuils: dict) -> dict:
        import subprocess
        import sys

        from .national import cle_variante

        travail = travail_de(f)
        travail.mkdir(parents=True, exist_ok=True)
        cle = cle_variante(pas, seuils)
        vs = variantes_de(f)
        sortie = vs[0]["chemin"].parent if vs else f["chemin"].parent / "precalcul"
        cmd = [sys.executable, "-m", "carto_anomalies.national", str(f["chemin"]), "--pas", f"{pas:g}", "--sortie", str(sortie), "--travail", str(travail.parent)]
        if seuils:
            cmd += ["--seuils", json.dumps(seuils)]
        options = {"cwd": str(RACINE.parent), "stdin": subprocess.DEVNULL, "env": {**os.environ, "PYTHONUNBUFFERED": "1"}}
        if os.name == "nt":
            options["creationflags"] = 0x00000200 | 0x00004000 | 0x08000000  # nouveau groupe, priorité basse, sans fenêtre
        else:
            import shutil

            if shutil.which("nice"):
                cmd = ["nice", "-n", "10", *cmd]  # le site reste fluide pendant le calcul
            options["start_new_session"] = True
        journal = open(travail / f"journal_{cle}.txt", "ab")
        p = subprocess.Popen(cmd, stdout=journal, stderr=subprocess.STDOUT, **options)
        journal.close()
        E.calculs[p.pid] = p
        etat = {"pid": p.pid, "variante": cle, "pas": pas, "seuils": seuils, "debut": time.time(), "maj": time.time(), "phase": "lancement",
                "fait": 0, "total": 0, "reste_s": None, "message": "Démarrage du calcul"}
        (travail / "calcul_en_cours.json").write_text(json.dumps(etat, ensure_ascii=False))
        return etat

    def fichier_national(d):
        f = E.fichiers().get((d or {}).get("jeu"))
        if f is None:
            abort(404, "Fichier inconnu")
        if not est_national(f):
            abort(400, "Ce n'est pas une carte nationale.")
        return f

    @app.post("/api/national")
    def national_etat():
        d = request.json or {}
        return jsonify(panneau_national(fichier_national(d), d.get("seuils"), d.get("pas")))

    @app.post("/api/national/lancer")
    def national_lancer():
        from .national import seuils_propres

        ok, raison = droit_lancer()
        if not ok:
            abort(403, raison)
        d = request.json or {}
        f = fichier_national(d)
        try:
            pas = float(d.get("pas"))
        except (TypeError, ValueError):
            abort(400, "Taille de maille invalide")
        if not 100 <= pas <= 20000:
            abort(400, "La taille des mailles doit être comprise entre 100 m et 20 km.")
        s = seuils_propres(d.get("seuils"))
        for autre in E.fichiers().values():
            if est_national(autre):
                e = etat_calcul(travail_de(autre))
                if e and e["actif"]:
                    abort(409, f"Un calcul de la France est déjà en cours (mailles de {e.get('pas', 0):g} m). Attendez sa fin ou arrêtez-le.")
        if variante_pour(variantes_de(f), pas, s)[1]:
            abort(400, "Cette taille de mailles est déjà calculée : ouvrez-la.")
        p = panneau_national(f, s, pas)
        ligne = next(x for x in p["lignes"] if x["pas"] == pas)
        if not ligne["estimation"]["faisable"]:
            abort(400, f"Mémoire insuffisante : il faudrait environ {ligne['estimation']['memoire_o'] / 1e9:.1f} Go. Choisissez des mailles plus grandes.")
        lancer_national(f, pas, s)
        return jsonify(panneau_national(f, s, pas))

    @app.post("/api/national/arreter")
    def national_arreter():
        import signal

        ok, raison = droit_lancer()
        if not ok:
            abort(403, raison)
        d = request.json or {}
        f = fichier_national(d)
        e = etat_calcul(travail_de(f))
        if not e or not e["actif"]:
            abort(400, "Aucun calcul en cours pour cette carte.")
        pid = int(e["pid"])
        if pid in E.calculs:
            E.calculs[pid].terminate()
        elif os.name != "nt":
            os.kill(pid, signal.SIGTERM)
        else:
            abort(400, "Ce calcul a été lancé depuis le serveur : arrêtez-le depuis le serveur.")
        return jsonify(panneau_national(f, d.get("seuils"), d.get("pas")))

    def jeu_region(f, zone_geo, progression):
        """Polygones d'une région d'une carte nationale, sans lire toute la
        carte : depuis le découpage du calcul national s'il existe, sinon en
        ne lisant que les lignes du fichier qui touchent la région."""
        from .lecture import infos_fichier
        from .national import dossier_travail, jeu_region as region_decoupee
        from pyproj import Transformer

        info = infos_fichier(f["chemin"])
        tr = Transformer.from_crs(4326, info["crs"], always_xy=True)
        geo = shapely.geometry.shape(zone_geo)
        zone = shapely.transform(geo, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1])))
        b = shapely.bounds(zone)
        progression("Lecture de la région", 0.05)
        for racine in [None, *[Path(d) / "national" for d in E.dossiers]]:
            travail = dossier_travail(f["chemin"], racine)
            if (travail / "meta.json").exists():
                return region_decoupee(f["chemin"], travail, b)
        return lire_couverture(f["chemin"], None, bbox=b)

    def jeu_complet(fid, progression=None):
        if fid not in E.jeux:
            f = E.fichiers().get(fid)
            if f is None:
                abort(404, "Fichier inconnu")
            E.jeux.clear()  # libère l'ancien avant de lire le nouveau
            E.jeux[fid] = lire_couverture(f["chemin"], progression)
        return E.jeux[fid]

    def rattacher_contexte(a):
        # Contexte (bâti, relief) déjà téléchargé pour cette carte : on le
        # rattache sans rien redemander au réseau.
        if getattr(a, "contexte", None) is None:
            try:
                ctx = C.chercher(E.dossiers + [E.depots], a.jeu.chemin, a.grille.emprise)
                if ctx is not None:
                    a.contexte = C.par_maille(ctx, a.maillage, a.R.ids)
            except Exception:
                traceback.print_exc()

    SESSIONS_MAX = 40

    def garder_session(aid, a, source):
        """Note sur le disque comment retrouver l'analyse aid : le chemin de
        l'analyse préparée, ou l'analyse elle-même si elle vient d'être
        calculée (enregistrée en arrière-plan)."""
        try:
            E.sessions.mkdir(parents=True, exist_ok=True)
            if source is None:
                if getattr(a, "national", False):
                    return  # France recalculée (nouveaux poids) : trop lourde à garder
                source = {"type": "session"}

                def ecrire():
                    try:
                        from .precalcul import enregistrer

                        enregistrer(a, E.sessions / f"{aid}.analyse.gz")
                        (E.sessions / f"{aid}.json").write_text(json.dumps(source))
                        anciens = sorted(E.sessions.glob("*.json"), key=lambda q: q.stat().st_mtime, reverse=True)[SESSIONS_MAX:]
                        for q in anciens:
                            for r in (q, q.with_suffix(".analyse.gz")):
                                r.unlink(missing_ok=True)
                    except Exception:
                        traceback.print_exc()

                threading.Thread(target=ecrire, daemon=True).start()
            else:
                (E.sessions / f"{aid}.json").write_text(json.dumps(source))
        except Exception:
            traceback.print_exc()

    def restaurer(aid):
        """Relit une analyse déjà faite que la mémoire a oubliée."""
        if not all(c in "0123456789abcdef" for c in aid) or len(aid) != 10:
            return None
        with E.verrou_sessions:
            if aid in E.analyses and aid in E.images:
                return E.analyses[aid]
            try:
                source = json.loads((E.sessions / f"{aid}.json").read_text())
            except (OSError, ValueError):
                return None
            try:
                if source.get("type") == "precalcul":
                    f = E.fichiers().get(source.get("fid"))
                    cible = Path(source["chemin"])
                    if f is None or not cible.exists():
                        return None
                    a, image = france(f, cible) if source.get("national") else charger_variante(f, cible)
                else:
                    a, image = charger_precalcul(E.sessions / f"{aid}.analyse.gz")
            except Exception:
                traceback.print_exc()
                return None
            rattacher_contexte(a)
            E.analyses[aid] = a
            E.images[aid] = image
            try:
                os.utime(E.sessions / f"{aid}.json")
            except OSError:
                pass
            return a

    def publier(a, image, source=None):
        rattacher_contexte(a)
        aid = uuid.uuid4().hex[:10]
        E.analyses[aid] = a
        E.images[aid] = image
        garder_session(aid, a, source)
        return {
            "analyse": aid,
            "resume": a.resume(),
            "image": {"url": f"/api/analyse/{aid}/couverture.png", "coins": image[1]},
            "tuiles": {"url": f"/api/analyse/{aid}/tuile/{{z}}/{{x}}/{{y}}.png", "emprise": a.emprise_geo()},
        }

    def meta_jeu(fid, jeu, nom):
        minx, miny, maxx, maxy = jeu.emprise if len(jeu.parts) else (0, 0, 0, 0)
        return {"jeu": fid, "nom": nom, "attributs": jeu.attributs, "crs": jeu.crs.to_string(), "binaire": jeu.binaire, "resolution_native": jeu.resolution_native, "pixel_source": getattr(jeu, "pixel_source", None)}

    # -- pages --------------------------------------------------------------

    def contenu(nom):
        f = CONTENU / f"{nom}.json"
        if not f.exists():
            abort(404)
        return json.loads(f.read_text(encoding="utf-8"))

    @app.get("/")
    def accueil():
        f = CONTENU / "chiffres.json"
        c = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        return render_template("accueil.html", pages=PAGES, actif="", c=c)

    @app.get("/outil")
    def outil():
        return render_template("outil.html", pages=PAGES, actif="outil")

    @app.get("/code")
    def code():
        return render_template("page.html", pages=PAGES, actif="code", page=contenu("code"), nom="code")

    @app.get("/references")
    def references():
        return render_template("references.html", pages=PAGES, actif="references", refs=contenu("references")["html"])

    @app.get("/rapports")
    def rapports():
        """Documents remis à l'Arcep. Pour en ajouter un, déposer le PDF dans
        static/rapports/ et ajouter sa ligne dans static/rapports/rapports.json
        (le plus récent en premier) ; sans ligne, il est listé sous son nom."""
        dossier = STATIQUE / "rapports"
        liste = []
        f = dossier / "rapports.json"
        if f.exists():
            liste = json.loads(f.read_text(encoding="utf-8"))
        connus = {r["fichier"] for r in liste}
        for pdf in sorted(dossier.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True):
            if pdf.name not in connus:
                liste.append({"fichier": pdf.name, "titre": pdf.stem.replace("_", " "), "date": ""})
        for r in liste:
            p = dossier / r["fichier"]
            r["taille"] = f"{p.stat().st_size / 1e6:.1f} Mo".replace(".", ",") if p.exists() else ""
        liste = [r for r in liste if (dossier / r["fichier"]).exists()]
        return render_template("rapports.html", pages=PAGES, actif="rapports", rapports=liste)

    @app.get("/rapports/<path:nom>")
    def rapport_pdf(nom):
        return send_from_directory(STATIQUE / "rapports", nom)

    @app.get("/<nom>")
    def page(nom):
        if nom not in dict(PAGES):
            abort(404)
        return render_template("page.html", pages=PAGES, actif=nom, page=contenu(FICHIER_PAGE.get(nom, nom)), nom=nom)

    @app.context_processor
    def version_statique():
        """v("app.js") donne /static/app.js?v=<date du fichier> : après une
        mise à jour, le navigateur charge le nouveau fichier au lieu de
        garder l'ancien en cache."""
        def v(nom):
            try:
                return f"/static/{nom}?v={int((STATIQUE / nom).stat().st_mtime)}"
            except OSError:
                return f"/static/{nom}"
        return {"v": v}

    @app.get("/static/<path:chemin>")
    def statique(chemin):
        if chemin.endswith((".js", ".css")) and "v" not in request.args:
            return send_from_directory(STATIQUE, chemin, max_age=0)  # toujours revérifié
        return send_from_directory(STATIQUE, chemin, max_age=3600)

    # -- fichiers --------------------------------------------------------

    @app.get("/api/fichiers")
    def fichiers():
        liste = [{k: v for k, v in f.items() if k not in ("chemin", "cache")} | {"dossier": "déposé" if E.depots in f["chemin"].parents else "données", "national": est_national(f)} for f in E.fichiers().values()]
        liste.sort(key=lambda f: (not f["prepare"], f["nom"]))
        return jsonify({
            "fichiers": liste,
            "public": E.public,
            "depot_max_mo": E.depot_max // 1024 // 1024,
            "selection_max_km2": float(os.environ.get("CARTO_SELECTION_MAX_KM2", "600")),
            "arcep": os.environ.get("CARTO_ARCEP", "1") == "1",
        })

    @app.post("/api/depot")
    def depot():
        f = request.files.get("fichier")
        if f is None or not f.filename.lower().endswith(".gpkg"):
            abort(400, "Il faut un fichier .gpkg")
        E.depots.mkdir(parents=True, exist_ok=True)
        nom = "".join(c for c in Path(f.filename).name if c.isalnum() or c in "._-") or "depot.gpkg"
        cible = E.depots / nom
        ecrit = 0
        with open(cible, "wb") as sortie:
            while bloc := f.stream.read(8 << 20):
                ecrit += len(bloc)
                if ecrit > E.depot_max:
                    sortie.close()
                    cible.unlink(missing_ok=True)
                    abort(413, f"Fichier trop volumineux pour ce serveur (maximum {E.depot_max // 1024 // 1024} Mo)")
                sortie.write(bloc)
        fid = hashlib.sha1(str(cible.resolve()).encode()).hexdigest()[:10]
        return jsonify({"id": fid, "nom": cible.name})

    def _importer_arcep(progression, url):
        """Télécharge une carte directement depuis data.arcep.fr, sur le
        serveur. Rien ne transite par le poste de l'utilisateur : c'est ce qui
        permet de travailler sur une carte de plusieurs centaines de Mo depuis
        un ordinateur qui n'a pas la place de la stocker."""
        import shutil
        import subprocess
        import tempfile
        import urllib.parse
        import urllib.request

        u = urllib.parse.urlparse(url.strip())
        if u.scheme != "https" or u.hostname != "data.arcep.fr" or not (u.path.endswith(".gpkg.7z") or u.path.endswith(".gpkg")):
            raise ValueError("Seuls les liens https://data.arcep.fr/... vers un fichier .gpkg ou .gpkg.7z sont acceptés.")
        nom = Path(urllib.parse.unquote(u.path)).name
        E.depots.mkdir(parents=True, exist_ok=True)
        gpkg = E.depots / nom.removesuffix(".7z")
        if gpkg.exists():
            progression("Déjà présent sur le serveur", 1.0)
        else:
            with tempfile.TemporaryDirectory(dir=E.depots) as tmp:
                cible = Path(tmp) / nom
                try:
                    rep = urllib.request.urlopen(url, timeout=60)
                except Exception as e:
                    raise ValueError(f"Téléchargement impossible depuis data.arcep.fr ({e}). Vérifiez le lien, ou que le serveur a accès à Internet.") from e
                with rep, open(cible, "wb") as sortie:
                    total = int(rep.headers.get("Content-Length") or 0)
                    if total > E.depot_max:
                        raise ValueError(f"Fichier trop volumineux pour ce serveur ({total // 2**20} Mo, maximum {E.depot_max // 2**20} Mo).")
                    lu = 0
                    while bloc := rep.read(4 << 20):
                        lu += len(bloc)
                        if lu > E.depot_max:
                            raise ValueError("Fichier trop volumineux pour ce serveur.")
                        sortie.write(bloc)
                        progression(f"Téléchargement ({lu // 2**20} Mo)", 0.8 * lu / total if total else 0.4)
                if nom.endswith(".7z"):
                    progression("Décompression", 0.85)
                    try:
                        import py7zr

                        with py7zr.SevenZipFile(cible) as z:
                            z.extractall(tmp)
                    except ImportError:
                        subprocess.run(["7z", "e", "-y", f"-o{tmp}", str(cible)], check=True, capture_output=True)
                trouves = list(Path(tmp).rglob("*.gpkg"))
                if not trouves:
                    raise ValueError("L'archive ne contient pas de fichier .gpkg.")
                shutil.move(str(trouves[0]), gpkg)
        fid = hashlib.sha1(str(gpkg.resolve()).encode()).hexdigest()[:10]
        return {"id": fid, "nom": gpkg.name}

    # -- Mesures réelles (en cours de travail) --------------------------------
    # Comparer la couverture simulée aux mesures de terrain publiées par
    # l'Arcep : voir mesures.py. Le fichier est téléchargé ou déposé une fois,
    # réduit aux colonnes utiles et gardé sur le serveur.

    def dossier_mesures() -> Path:
        d = E.depots / "mesures"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def mesures_de(mid: str) -> dict:
        from . import mesures as M

        if not re.fullmatch(r"[A-Za-z0-9_.-]+", mid or ""):
            abort(400, "Jeu de mesures inconnu")
        cache = E.__dict__.setdefault("mesures_ouvertes", LRU(2))
        if mid not in cache:
            f = dossier_mesures() / f"{mid}.mesures.gz"
            if not f.exists():
                abort(404, "Jeu de mesures introuvable sur le serveur, rechargez-le")
            cache[mid] = M.charger(f)
        return cache[mid]

    def _preparer_mesures(progression, csv: Path):
        from . import mesures as M

        progression("Lecture des mesures", 0.85)
        m = M.lire(csv)
        mid = re.sub(r"[^A-Za-z0-9_.-]", "_", csv.stem)
        M.enregistrer(m, dossier_mesures() / f"{mid}.mesures.gz")
        r = M.resume(m)
        (dossier_mesures() / f"{mid}.json").write_text(json.dumps(r, ensure_ascii=False))
        E.__dict__.setdefault("mesures_ouvertes", LRU(2))[mid] = m
        return {"id": mid, "resume": r}

    def _importer_mesures(progression, url):
        import urllib.parse
        import urllib.request

        u = urllib.parse.urlparse(url.strip())
        if u.scheme != "https" or u.hostname != "data.arcep.fr" or not u.path.endswith(".csv"):
            raise ValueError("Seuls les liens https://data.arcep.fr/... vers un fichier .csv sont acceptés.")
        nom = Path(urllib.parse.unquote(u.path)).name
        csv = dossier_mesures() / nom
        if not csv.exists():
            tmp = csv.with_suffix(".part")
            try:
                rep = urllib.request.urlopen(url, timeout=60)
            except Exception as e:
                raise ValueError(f"Téléchargement impossible depuis data.arcep.fr ({e}).") from e
            with rep, open(tmp, "wb") as sortie:
                total = int(rep.headers.get("Content-Length") or 0)
                lu = 0
                while bloc := rep.read(4 << 20):
                    lu += len(bloc)
                    sortie.write(bloc)
                    progression(f"Téléchargement des mesures ({lu // 2**20} Mo)", 0.8 * lu / total if total else 0.4)
            tmp.replace(csv)
        return _preparer_mesures(progression, csv)

    # -- Antennes des opérateurs (sites mobiles déclarés à l'Arcep) ----------
    def dossier_sites() -> Path:
        d = E.depots / "sites"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _trimestre_precedent(t: str) -> str:
        a, q = int(t[:4]), int(t[-1])
        return f"{a - 1}_T4" if q == 1 else f"{a}_T{q - 1}"

    def _telecharger_sites(progression, t, zone):
        """Télécharge la liste des sites d'un trimestre. L'Arcep la publie
        avec un ou deux trimestres de retard : si le trimestre demandé n'est
        pas encore en ligne, on prend le plus récent des quatre précédents, et
        on le dit."""
        import urllib.error
        import urllib.request

        from . import sites as SI

        demande, essais = t, []
        for _ in range(5):
            csv = dossier_sites() / f"{t}_sites_{zone}.csv"
            if csv.exists() or (dossier_sites() / f"{t}_{zone}.npz").exists():
                break
            url = SI.URL.format(t=t, zone=zone)
            try:
                rep = urllib.request.urlopen(url, timeout=60)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    essais.append(t)
                    progression(f"Antennes {t.replace('_', ' ')} pas encore publiées, essai du trimestre précédent", 0.1)
                    t = _trimestre_precedent(t)
                    continue
                raise ValueError(f"Liste des antennes {t.replace('_', ' ')} inaccessible sur data.arcep.fr ({e}).") from e
            except Exception as e:
                raise ValueError(f"Liste des antennes {t.replace('_', ' ')} inaccessible sur data.arcep.fr ({e}).") from e
            tmp = csv.with_suffix(".part")
            with rep, open(tmp, "wb") as sortie:
                total = int(rep.headers.get("Content-Length") or 0)
                lu = 0
                while bloc := rep.read(1 << 20):
                    lu += len(bloc)
                    sortie.write(bloc)
                    progression(f"Téléchargement des antennes {t.replace('_', ' ')} ({lu // 2**20} Mo)", 0.8 * lu / total if total else 0.4)
            tmp.replace(csv)
            break
        else:
            raise ValueError(f"Aucune liste d'antennes publiée sur data.arcep.fr entre {t.replace('_', ' ')} et {demande.replace('_', ' ')}.")
        npz = dossier_sites() / f"{t}_{zone}.npz"
        if not npz.exists():
            progression("Lecture des antennes", 0.9)
            SI.enregistrer(SI.lire(dossier_sites() / f"{t}_sites_{zone}.csv"), npz)
        return {"pret": True, "trimestre": t, "demande": demande}

    def liste_imports() -> list:
        l = []
        for f in sorted(dossier_sites().glob("import_*.json")):
            try:
                l.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return l

    @app.get("/api/sites/imports")
    def sites_imports():
        return jsonify({"imports": liste_imports()})

    @app.post("/api/sites/importer")
    def sites_importer():
        """Calque d'antennes du client, dans n'importe quel format courant
        (voir sites.importer). Gardé sur le serveur pour toute l'équipe."""
        from . import sites as SI

        f = request.files.get("fichier")
        if not f or not f.filename:
            abort(400, "Aucun fichier reçu")
        ext = Path(f.filename).suffix.lower()
        if ext not in SI.FORMATS:
            abort(400, f"Format non pris en charge ({ext}). Formats acceptés : {', '.join(SI.FORMATS)}")
        iid = uuid.uuid4().hex[:8]
        brut = dossier_sites() / f"import_{iid}{ext}"
        f.save(brut)
        nom = " ".join(str(request.form.get("nom") or Path(f.filename).stem).split())[:80]
        try:
            donnees = SI.importer(brut, nom)
        except Exception as e:
            brut.unlink(missing_ok=True)
            abort(400, f"Lecture impossible : {e}")
        SI.enregistrer(donnees, dossier_sites() / f"import_{iid}.npz")
        meta = {"id": iid, "nom": nom, "fichier": f.filename, "n": int(len(donnees["lon"])), "operateurs": donnees["operateurs"][:30],
                "date": time.strftime("%Y-%m-%d %H:%M")}
        (dossier_sites() / f"import_{iid}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return jsonify({"import": meta, "imports": liste_imports()})

    @app.post("/api/sites/imports/<iid>/supprimer")
    def sites_import_supprimer(iid):
        ok, raison = droit_presets()
        if not ok:
            abort(403, raison.replace("préréglage", "calque"))
        if not re.fullmatch(r"[0-9a-f]{8}", iid):
            abort(400, "Calque inconnu")
        for f in dossier_sites().glob(f"import_{iid}*"):
            f.unlink(missing_ok=True)
        return jsonify({"imports": liste_imports()})

    @app.post("/api/sites")
    def sites_zone():
        from . import sites as SI

        d = request.json or {}
        src = str(d.get("source") or "")
        if src.startswith("import:"):
            iid = src.split(":", 1)[1]
            f = dossier_sites() / f"import_{iid}.npz"
            if not re.fullmatch(r"[0-9a-f]{8}", iid) or not f.exists():
                abort(404, "Calque importé introuvable (supprimé ?)")
            emprise = d.get("emprise")
            try:
                emprise = [float(v) for v in emprise] if emprise else None
            except (TypeError, ValueError):
                abort(400, "Emprise invalide")
            r = SI.extraire(SI.charger(f), emprise, None)
            r["de_la_carte"] = []
            r["trimestre"], r["zone"] = "", "import"
            return jsonify(r)
        t = str(d.get("trimestre") or "")
        zone = "Outremer" if d.get("zone") == "Outremer" or re.search(r"_97\d_", str(d.get("fichier") or "")) else "Metropole"
        if not d.get("dept"):
            m = re.search(r"_(97\d)_", str(d.get("fichier") or ""))
            d["dept"] = m.group(1) if m else None
        if not re.fullmatch(r"20\d\d_T[1-4]", t):
            abort(400, "Trimestre invalide (attendu : 2026_T2).")
        f = dossier_sites() / f"{t}_{zone}.npz"
        if not f.exists():
            return jsonify({"tache": tache(_telecharger_sites, t, zone, nom="Antennes des opérateurs")})
        emprise = d.get("emprise")
        try:
            emprise = [float(v) for v in emprise] if emprise else None
        except (TypeError, ValueError):
            abort(400, "Emprise invalide")
        r = SI.extraire(SI.charger(f), emprise, d.get("dept"))
        cibles = SI.operateurs_de_la_carte(d.get("fichier") or "", d.get("operateur"))
        r["de_la_carte"] = [o for o in r["operateurs"] if any(c and SI.norm(o).startswith(c) for c in cibles)]
        r["trimestre"], r["zone"] = t, zone
        return jsonify(r)

    @app.get("/api/mesures")
    def mesures_liste():
        from . import mesures as M

        prets = []
        for f in sorted(dossier_mesures().glob("*.json"), key=lambda q: -q.stat().st_mtime):
            try:
                prets.append({"id": f.stem, "resume": json.loads(f.read_text())})
            except (OSError, ValueError):
                pass
        return jsonify({"sources": M.SOURCES, "prets": prets})

    @app.post("/api/mesures/importer")
    def mesures_importer():
        return jsonify({"tache": tache(_importer_mesures, (request.json or {}).get("url", ""))})

    @app.post("/api/mesures/depot")
    def mesures_depot():
        f = request.files.get("fichier")
        if f is None or not (f.filename or "").lower().endswith(".csv"):
            abort(400, "Déposez un fichier .csv")
        nom = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(f.filename).name)
        csv = dossier_mesures() / nom
        f.save(csv)
        return jsonify({"tache": tache(_preparer_mesures, csv)})

    @app.post("/api/analyse/<aid>/mesures")
    def mesures_comparer(aid):
        from . import mesures as M

        a = _a(aid)
        if getattr(a, "national", False) or getattr(a, "L", None) is None:
            abort(400, "Pour une carte nationale, analysez d'abord une région, puis comparez.")
        q = request.json or {}
        m = mesures_de(q.get("mesures", ""))
        op = q.get("operateur", "auto")
        if op == "auto":
            op = M.operateur_par_defaut(a, m)
        r = M.comparer(a, m, operateur=op or None, techno=q.get("techno") or None, protocoles=q.get("protocoles") or None)
        r["resume"] = M.resume(m)
        return jsonify(r)

    @app.post("/api/arcep")
    def arcep():
        if os.environ.get("CARTO_ARCEP", "1") != "1":
            abort(403, "Import depuis data.arcep.fr désactivé sur ce serveur")
        return jsonify({"tache": tache(_importer_arcep, (request.json or {}).get("url", ""))})

    def charger_variante(f, cible):
        """Ouvre une analyse préparée et note la durée d'ouverture, affichée
        ensuite dans le bloc « France entière »."""
        from .precalcul import ecrire_infos

        t0 = time.time()
        a, image = charger_precalcul(cible)
        if est_national(f):
            r = a.resume()
            ecrire_infos(cible, {"ouverture_s": round(time.time() - t0, 1), "mailles": int(r["n_mailles"]), "pas": float(r["pas"]),
                                 "seuils": getattr(a.params, "seuils", {}) or {}})
        return a, image

    def france(f, cible):
        """Une seule France en mémoire, partagée par tous les visiteurs : on
        ne la relit pas à chaque ouverture (plusieurs Go), et une autre taille
        de mailles prend sa place."""
        cle = str(cible)
        with E.verrou_france:
            if cle not in E.national_ouvert:
                E.national_ouvert.clear()
                E.national_ouvert[cle] = charger_variante(f, cible)
            return E.national_ouvert[cle]

    def _ouvrir(progression, fid, variante=None):
        f = E.fichiers().get(fid)
        if f is None:
            raise ValueError("Fichier inconnu")
        if f["prepare"] and not est_national(f):
            cible = f["cache"]
            if variante and est_national(f):
                v = next((v for v in variantes_de(f) if v["id"] == variante), None)
                if v is None:
                    raise ValueError("Cette taille de mailles n'est plus disponible pour cette carte.")
                cible = v["chemin"]
            progression("Chargement de l'analyse préparée", 0.3)
            if est_national(f):
                a, image = france(f, cible)
            else:
                a, image = charger_variante(f, cible)
            res = meta_jeu(fid, a.jeu, f["nom"])
            res["prepare"] = publier(a, image, {"type": "precalcul", "fid": fid, "chemin": str(cible), "national": est_national(f)})
            E.surfaces[fid] = float(len(a.R.ids)) * a.maillage.aire
            res["national"] = bool(getattr(a, "national", False))
            res["apercu"] = {"url": res["prepare"]["image"]["url"], "coins": image[1]}
            res["emprise"] = _emprise_geo(a.jeu, a.grille.emprise)
            return res
        if est_national(f):
            # Carte nationale : on ne charge jamais son analyse à l'ouverture
            # (plusieurs Go). On montre seulement sa couverture, en tuiles lues
            # dans les rasters du découpage s'il est fait ; les anomalies
            # viennent avec « Lancer l'analyse ».
            from .lecture import infos_fichier
            from .national import CouvertureNationale

            info = infos_fichier(f["chemin"])
            travail = travail_de(f)
            tuiles = None
            if CouvertureNationale.disponible(travail):
                progression("Couverture de la France", 0.5)
                cn = CouvertureNationale(travail, info["crs"])
                E.couvertures[fid] = cn
                from pyproj import Transformer as _T

                minx, miny, maxx, maxy = cn.emprise()
                t4326 = _T.from_crs(info["crs"], 4326, always_xy=True)
                lo, la = t4326.transform([minx, maxx, minx, maxx], [miny, miny, maxy, maxy])
                tuiles = {"url": f"/api/jeu/{fid}/tuile/{{z}}/{{x}}/{{y}}.png", "emprise": [min(lo), min(la), max(lo), max(la)]}
            minx, miny, maxx, maxy = info["emprise"]
            from pyproj import Transformer

            tr = Transformer.from_crs(info["crs"], 4326, always_xy=True)
            lon, lat = tr.transform([minx, maxx, minx, maxx], [miny, miny, maxy, maxy])
            return {
                "jeu": fid, "nom": f["nom"], "attributs": info["attributs"], "crs": info["crs"].to_string(), "binaire": False,
                "resolution_native": 10.0, "emprise": [min(lon), min(lat), max(lon), max(lat)], "apercu": None, "national": True,
                "message": ("Carte nationale : sa couverture s'affiche telle quelle. Lancez l'analyse pour voir les anomalies de la France entière (si sa taille de mailles est déjà calculée), ou sélectionnez une région pour l'analyser tout de suite."
                            if f["prepare"] else "Carte nationale pas encore calculée : sélectionnez une région pour l'analyser tout de suite, ou lancez le calcul de la France entière (bloc « France entière » ci-dessous)."),
                "tuiles": tuiles,
                "pas_prepares": [v["pas"] for v in f.get("variantes") or [] if not v.get("seuils")],
            }
        jeu = jeu_complet(fid, lambda m, x: progression(m, 0.5 * x))
        progression("Couverture au pixel près", 0.55)
        # Résolution d'origine dès que le raster tient en mémoire (La Réunion :
        # 37 millions de pixels) : la carte montre les vrais pixels avant toute
        # analyse, en tuiles, comme après.
        res_ap = choisir_resolution(jeu.emprise, jeu.resolution_native, budget_pixels=8e7)
        g = Grille.depuis_emprise(jeu.emprise, res_ap)
        L = marquer_exterieur(rasteriser_niveaux(jeu.parts, jeu.niveau, g, None, lambda m, x: progression(m, 0.55 + 0.3 * x)))
        E.surfaces[fid] = float((L != EXTERIEUR).sum()) * res_ap**2
        from .lecture import grille_affichage

        E.couvertures[fid] = CouvertureSeule(L, g, jeu.crs, grille_affichage(jeu.pixel_source, res_ap))
        res = meta_jeu(fid, jeu, f["nom"])
        res["tuiles"] = {"url": f"/api/jeu/{fid}/tuile/{{z}}/{{x}}/{{y}}.png", "emprise": _emprise_geo(jeu, jeu.emprise)}
        res["emprise"] = _emprise_geo(jeu, jeu.emprise)
        res["n_polygones"] = int(len(jeu.parts))
        return res

    def _emprise_geo(jeu, emprise):
        minx, miny, maxx, maxy = emprise
        lon, lat = jeu.vers_wgs84().transform([minx, maxx, minx, maxx], [miny, miny, maxy, maxy])
        return [min(lon), min(lat), max(lon), max(lat)]

    @app.post("/api/ouvrir")
    def ouvrir():
        return jsonify({"tache": tache(_ouvrir, request.json["id"], request.json.get("variante"))})

    @app.get("/api/jeu/<fid>/tuile/<int:z>/<int:x>/<int:y>.png")
    def tuile_jeu(fid, z, x, y):
        c = E.couvertures.get(fid)
        if c is None:
            abort(404, "Carte fermée, rouvrez-la")
        t = c.tuile(z, x, y, request.args.get("n", default=15, type=int) & 15)
        if t is None:
            return Response(status=204)
        return Response(t, mimetype="image/png", headers={"Cache-Control": "max-age=86400"})

    @app.get("/api/jeu/<fid>/apercu.png")
    def apercu(fid):
        if fid not in E.apercus:
            abort(404)
        return Response(E.apercus[fid], mimetype="image/png", headers={"Cache-Control": "max-age=3600"})

    # -- analyse ---------------------------------------------------------

    def _analyser(progression, fid, zone_geo, params, sans_limite=False):
        f = E.fichiers().get(fid)
        if f is None:
            raise ValueError("Fichier inconnu")
        if est_national(f):
            if not zone_geo:
                pas = float(params.pas or PAS_DEFAUT)
                v = trouver_variante(f, pas, params.seuils) if params.forme == "hexagone" and not params.controle else None
                if v is not None:
                    progression(f"Chargement de la France à {pas:g} m", 0.5)
                    return publier(*france(f, v["chemin"]), {"type": "precalcul", "fid": fid, "chemin": str(v["chemin"]), "national": True})
                if params.forme != "hexagone" or params.controle:
                    raise ValueError("La France entière se calcule en hexagones et sans contrôle par défauts injectés. Pour essayer des carrés, sélectionnez une région.")
                raise ValueError(
                    f"La France entière avec des mailles de {pas:g} m n'est pas encore calculée. Lancez son calcul dans le bloc « France entière » "
                    "(il tourne en arrière-plan), ou sélectionnez une région pour l'analyser tout de suite."
                )
            jeu = jeu_region(f, zone_geo, progression)
        else:
            jeu = jeu_complet(fid, lambda m, x: progression(m, 0.1 * x))
        zone = None
        if zone_geo:
            geo = shapely.geometry.shape(zone_geo)
            tr = jeu.depuis_wgs84()
            zone = shapely.make_valid(shapely.transform(geo, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1]))))
            if zone.is_empty or zone.area < 1e4:
                raise ValueError("La sélection est vide ou trop petite.")
            lim = float(os.environ.get("CARTO_SELECTION_MAX_KM2", "600"))
            if E.public and not sans_limite and zone.area > lim * 1e6:
                raise ValueError(f"Sur ce serveur, une sélection doit faire moins de {lim:.0f} km², sauf si l'on coche « Lever la limite de taille ».")
        else:
            # Réglages par défaut : on sert l'analyse préparée, instantanée.
            # Les seuils d'un préréglage livré ont aussi la leur ; ses poids
            # s'appliquent ensuite par un nouveau score, sans recalcul.
            # Dès qu'un autre réglage change, on recalcule.
            if f["prepare"] and params.par_defaut() and not params.controle:
                progression("Chargement de l'analyse préparée", 0.5)
                return publier(*charger_precalcul(f["cache"]), {"type": "precalcul", "fid": fid, "chemin": str(f["cache"]), "national": False})
            prepare = analyse_reglage(f, params)
            if prepare is not None:
                progression("Chargement de l'analyse préparée", 0.5)
                try:
                    return publier(*charger_precalcul(prepare), {"type": "precalcul", "fid": fid, "chemin": str(prepare), "national": False})
                except Exception:
                    pass  # fichier illisible : on recalcule
            if E.public and not sans_limite and f["taille"] > float(os.environ.get("CARTO_FICHIER_MAX_MO", "12")) * 1024 * 1024:
                raise ValueError("Cette carte est trop grande pour être analysée en entier sur ce serveur : sélectionnez une région, ou cochez « Lever la limite de taille ».")
        E.analyses.clear()
        E.images.clear()
        t0 = time.time()
        a = analyser(jeu, zone, params, lambda m, x: progression(m, 0.1 + 0.82 * x))
        progression("Image de couverture", 0.94)
        image = a.image()
        # Durée réelle notée pour recaler l'estimation affichée avant calcul.
        from .estimation import noter

        g = a.grille.emprise
        surface = zone.area if zone is not None else (E.surfaces.get(fid) or (g[2] - g[0]) * (g[3] - g[1]))
        noter(E.journal_durees, a.grille.W * a.grille.H, surface / a.maillage.aire, params.controle, time.time() - t0)
        return publier(a, image)

    def _cadre(fid):
        """Système, emprise et pas d'origine d'une carte, sans la relire."""
        if fid in E.jeux:
            j = E.jeux[fid]
            return j.crs, tuple(j.emprise), j.resolution_native
        if fid not in E.cadres:
            from .lecture import infos_fichier

            f = E.fichiers().get(fid)
            if f is None:
                abort(404, "Fichier inconnu")
            info = infos_fichier(f["chemin"])
            E.cadres[fid] = (info["crs"], tuple(info["emprise"]), 10.0)
        return E.cadres[fid]

    @app.post("/api/estimer")
    def estimer_duree():
        """Temps de calcul estimé pour les réglages et la zone en cours,
        affiché avant de lancer l'analyse (voir estimation.py)."""
        from pyproj import Transformer

        from .estimation import estimer
        from .national import TUILE_M

        d = request.json or {}
        fid = d.get("jeu")
        f = E.fichiers().get(fid)
        if f is None:
            abort(404, "Fichier inconnu")
        try:
            pas = float(d.get("pas") or PAS_DEFAUT)
        except (TypeError, ValueError):
            abort(400, "Taille de maille invalide")
        if pas <= 0:
            abort(400, "Taille de maille invalide")
        forme = "carre" if d.get("forme") == "carre" else "hexagone"
        controle = bool(d.get("controle")) and not E.public
        par_defaut = Parametres(pas=pas, forme=forme, ignorer_exterieur=bool(d.get("ignorer_exterieur", True)), seuils=d.get("seuils") or {}).par_defaut()
        national = est_national(f)
        en_cours = sum(1 for t in list(E.taches.values()) if t.get("etat") in ("attente", "en cours"))
        if not d.get("zone") and national:
            # France entière : prête à cette taille (ouverture immédiate), ou
            # calcul en arrière-plan dont on donne la durée.
            if forme != "hexagone" or controle:
                return jsonify({"impossible": True, "en_cours": en_cours})
            if trouver_variante(f, pas, d.get("seuils")):
                return jsonify({"instantane": True, "national": True, "en_cours": en_cours})
            p = panneau_national(f, d.get("seuils"), pas)
            ligne = next(x for x in p["lignes"] if x["pas"] == pas)
            return jsonify({"national_a_calculer": ligne, "peut_lancer": p["peut_lancer"], "calcul": p["calcul"], "en_cours": en_cours})
        if not d.get("zone"):
            if f["prepare"] and par_defaut and not controle:
                return jsonify({"instantane": True, "en_cours": en_cours})
        crs, emprise, res_native = _cadre(fid)
        tuiles = 0
        if d.get("zone"):
            tr = Transformer.from_crs(4326, crs, always_xy=True)
            geo = shapely.geometry.shape(d["zone"])
            zone = shapely.make_valid(shapely.transform(geo, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1]))))
            emprise, surface = shapely.bounds(zone), zone.area
            if national:
                tuiles = math.ceil((emprise[2] - emprise[0]) / TUILE_M + 1) * math.ceil((emprise[3] - emprise[1]) / TUILE_M + 1)
        else:
            # Toute la carte : la surface couverte, mer exclue, si on la connaît
            # (aperçu ou analyse préparée), sinon le rectangle englobant.
            surface = E.surfaces.get(fid) or (emprise[2] - emprise[0]) * (emprise[3] - emprise[1])
        r = estimer(emprise, surface, res_native, pas, forme, controle, tuiles, E.journal_durees)
        r["en_cours"] = en_cours
        return jsonify(r)

    @app.post("/api/analyser")
    def lancer_analyse():
        d = request.json
        pas = d.get("pas")
        seuils = {}
        for k, v in (d.get("seuils") or {}).items():
            if k in SEUILS_DEFAUT:
                try:
                    seuils[k] = float(v)
                except (TypeError, ValueError):
                    abort(400, f"Réglage invalide : {k}")
        params = Parametres(
            pas=float(pas) if pas else None,
            ignorer_exterieur=bool(d.get("ignorer_exterieur", True)),
            controle=bool(d.get("controle", False)) and not E.public,
            seuil=float(d.get("seuil", 0.9)),
            forme="carre" if d.get("forme") == "carre" else "hexagone",
            seuils=seuils,
        )
        # « Lever la limite de taille » : on tente l'analyse quelle que soit la
        # surface (jusqu'à un pays entier). Si la mémoire ne suffit pas, seul
        # le service s'arrête, puis redémarre tout seul.
        return jsonify({"tache": tache(_analyser, d["jeu"], d.get("zone"), params, bool(d.get("sans_limite")))})

    @app.post("/api/tache/<tid>/arreter")
    def arreter_tache(tid):
        """Arrête un calcul. Celui qui l'a lancé connaît son numéro ; l'équipe
        voit tous les calculs dans le bloc « Calculs sur le serveur »."""
        t = E.taches.get(tid)
        if t is None:
            abort(404)
        if t["etat"] in ("attente", "en cours"):
            t["arret"] = True
            t["message"] = "Arrêt demandé…"
        return jsonify({"etat": t["etat"]})

    def reserve_equipe():
        if not app.config["CARTO_CONNECTE"]():
            abort(403, "Réservé à l'équipe : connectez-vous.")

    def calculs_en_cours():
        liste = []
        for t in list(E.taches.values()):
            if t["etat"] in ("attente", "en cours"):
                liste.append({k: t.get(k) for k in ("id", "nom", "etat", "message", "avancement", "arret")}
                             | {"ecoule": round(time.time() - t.get("debut_calcul", t["debut"]), 1)})
        nationaux = []
        for f in E.fichiers().values():
            if est_national(f):
                try:
                    e = etat_calcul(travail_de(f))
                except Exception:
                    e = None
                if e and e.get("actif"):
                    nationaux.append({"jeu": f["id"], "nom": f["nom"], "pas": e.get("pas"), "phase": e.get("phase"), "depuis_s": e.get("depuis_s")})
        memoire = None
        try:
            for ligne in Path("/proc/self/status").read_text().splitlines():
                if ligne.startswith("VmRSS:"):
                    memoire = int(ligne.split()[1]) * 1024
        except OSError:
            pass
        return {"taches": liste, "nationaux": nationaux, "memoire_o": memoire, "redemarrable": sous_gunicorn()}

    def sous_gunicorn() -> bool:
        return "gunicorn" in " ".join(sys.argv)

    @app.get("/api/serveur/calculs")
    def serveur_calculs():
        reserve_equipe()
        return jsonify(calculs_en_cours())

    @app.post("/api/serveur/arreter_tout")
    def serveur_arreter_tout():
        reserve_equipe()
        for t in list(E.taches.values()):
            if t["etat"] in ("attente", "en cours"):
                t["arret"] = True
                t["message"] = "Arrêt demandé…"
        return jsonify(calculs_en_cours())

    @app.post("/api/serveur/redemarrer")
    def serveur_redemarrer():
        """Dernier recours, quand un calcul ne s'arrête pas (bloqué dans une
        opération longue) : on tue le processus de l'application. Gunicorn en
        relance aussitôt un neuf ; les analyses ouvertes sont oubliées, les
        cartes préparées se rouvrent en quelques secondes. Un calcul de la
        France lancé depuis l'outil continue (c'est un processus à part)."""
        import signal

        reserve_equipe()
        if not sous_gunicorn():
            abort(400, "En local, fermez la fenêtre de l'outil (ou Ctrl+C) puis relancez-le.")
        pid = os.getpid()
        print(f"Redémarrage forcé demandé depuis l'outil (processus {pid})", flush=True)
        threading.Timer(0.5, lambda: os.kill(pid, signal.SIGKILL)).start()
        return jsonify({"ok": True})

    @app.get("/api/tache/<tid>")
    def suivi(tid):
        t = E.taches.get(tid)
        if t is None:
            abort(404)
        with E.verrou:
            sortie = {k: v for k, v in t.items() if k != "resultat"}
            sortie["ecoule"] = round(time.time() - t["debut"], 1)
            if t["etat"] == "fini":
                sortie["resultat"] = t.get("resultat")
        return jsonify(sortie)

    def _a(aid):
        a = E.analyses.get(aid)
        if a is None or aid not in E.images:
            a = restaurer(aid)
        if a is None:
            abort(404, "Analyse introuvable sur le serveur, rouvrez la carte")
        return a

    @app.get("/api/analyse/<aid>/mailles.geojson")
    def mailles(aid):
        a = _a(aid)
        bbox = request.args.get("bbox")
        if bbox and getattr(a, "national", False):
            try:
                b = [float(v) for v in bbox.split(",")]
            except ValueError:
                abort(400, "bbox invalide")
            return jsonify(a.cellules_geojson(b))
        return jsonify(a.cellules_geojson())

    @app.get("/api/analyse/<aid>/anomalies")
    def anomalies(aid):
        return jsonify(_a(aid).anomalies(request.args.get("seuil", type=float)))

    @app.get("/api/analyse/<aid>/objets")
    def objets(aid):
        return jsonify(_a(aid).liste_objets(request.args.get("type") or None))

    @app.get("/api/analyse/<aid>/objet/<int:j>")
    def objet(aid, j):
        a = _a(aid)
        if hasattr(a, "_completer_objets"):
            a._completer_objets()
        if not a.O or j >= len(a.O.table):
            abort(404)
        return jsonify(a._objet_public(j))

    @app.get("/api/analyse/<aid>/fond")
    def fond_photo(aid):
        """Couche de photo aérienne la plus proche de la date de la carte."""
        from .fonds import disponibles, millesime

        a = _a(aid)
        x0, y0, x1, y1 = a.emprise_geo()
        date = (a.jeu.attributs or {}).get("date")
        lon, lat = (x0 + x1) / 2, (y0 + y1) / 2
        return jsonify({"date_carte": date, **millesime(date, lon, lat), "disponibles": disponibles(lon, lat)})

    @app.get("/api/analyse/<aid>/maille/<int:i>")
    def maille(aid, i):
        a = _a(aid)
        if not 0 <= i < len(a.R.ids):
            abort(404, f"Pas de maille n° {i} dans cette analyse (de 0 à {len(a.R.ids) - 1}).")
        return jsonify(a.detail(i))

    # -- Avis sur les anomalies -------------------------------------------------
    # « Vraie anomalie », « fausse alerte » ou « je ne sais pas », donné par un
    # expert sur une maille. Chaque avis garde tout ce qu'il faut pour entraîner
    # plus tard un modèle de classification : la carte, la position, le type, le
    # score, la valeur et la rareté de chaque critère, les objets trouvés. Un
    # fichier par ligne (JSON Lines) à côté des dépôts, exportable en CSV.
    fichier_avis = E.depots.parent / "avis_anomalies.jsonl"
    verrou_avis = threading.Lock()
    VERDICTS = {"vraie": "Vraie anomalie", "fausse": "Fausse alerte", "incertain": "Je ne sais pas"}

    def lire_avis() -> list:
        try:
            lignes = fichier_avis.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        sortie = []
        for l in lignes:
            try:
                sortie.append(json.loads(l))
            except ValueError:
                continue
        # Le dernier avis sur une même maille d'une même carte remplace les précédents.
        derniers = {}
        for a in sortie:
            derniers[(a.get("fichier"), a.get("pas"), round(a.get("lon", 0), 4), round(a.get("lat", 0), 4))] = a
        return [a for a in derniers.values() if a.get("verdict") in VERDICTS]

    @app.post("/api/analyse/<aid>/avis")
    def avis_donner(aid):
        a = _a(aid)
        d = request.json or {}
        verdict = d.get("verdict")
        if verdict not in VERDICTS and verdict != "efface":
            abort(400, "Avis inconnu")
        try:
            i = int(d["maille"])
        except (KeyError, TypeError, ValueError):
            abort(400, "Maille manquante")
        det = a.detail(i, geometrie=False)
        lon, lat = det["centre"]
        crit = {c["nom"]: {"valeur": c["valeur"], "centile": c["percentile"], "part": c["part"]} for c in det.get("criteres", [])}
        ligne = {
            "date": time.strftime("%Y-%m-%d %H:%M:%S"), "verdict": verdict, "commentaire": " ".join(str(d.get("commentaire", "")).split())[:500],
            "equipe": bool(app.config["CARTO_CONNECTE"]()) if app.config.get("CARTO_ACCES_ACTIF") else None,
            "preset": str(d.get("preset") or "")[:80],
            "fichier": Path(a.jeu.chemin).name, "attributs": a.jeu.attributs, "pas": float(a.params.pas or 500), "forme": getattr(a.params, "forme", "hexagone"),
            "maille": i, "lon": round(lon, 6), "lat": round(lat, 6), "type": det["type"], "score": round(det["p"], 4), "consensus": det.get("consensus"),
            "fractions": det["fractions"], "criteres": crit,
            "seuils": {k: v for k, v in (getattr(a.params, "seuils", None) or {}).items()},
            "poids": {k: v for k, v in (getattr(a.params, "poids", None) or {}).items()},
            "seuil_score": float(getattr(a.params, "seuil", 0.9)),
            "objets": [{k: o.get(k) for k in ("type", "longueur_m", "largeur_m", "surface_m2", "rarete", "niv_a", "niv_b")} for o in det["objets"]],
        }
        with verrou_avis:
            fichier_avis.parent.mkdir(parents=True, exist_ok=True)
            with open(fichier_avis, "a", encoding="utf-8") as f:
                f.write(json.dumps(ligne, ensure_ascii=False, default=float) + "\n")
        return jsonify({"ok": True, "verdict": verdict})

    @app.get("/api/analyse/<aid>/avis")
    def avis_carte(aid):
        """Avis déjà donnés sur les mailles de cette analyse : {maille: verdict}.
        Réservé à l'équipe, comme l'onglet « Avis » : un visiteur peut donner
        son avis, mais pas lire celui des autres."""
        if not droit_presets()[0]:
            return jsonify({})
        a = _a(aid)
        nom, pas = Path(a.jeu.chemin).name, float(a.params.pas or 500)
        sortie = {}
        for v in lire_avis():
            if v.get("fichier") != nom or v.get("pas") != pas:
                continue
            i = a.maille_en(v["lon"], v["lat"])
            if i is not None:
                sortie[str(i)] = {"verdict": v["verdict"], "commentaire": v.get("commentaire", ""), "date": v.get("date")}
        return jsonify(sortie)

    @app.get("/api/avis")
    def avis_liste():
        """Tous les avis en cours (le dernier sur chaque maille), du plus
        récent au plus ancien, avec des comptes pour l'onglet « Avis ».
        Réservé à l'équipe connectée."""
        from .pipeline import titre_carte

        ok, raison = droit_presets()
        if not ok:
            return jsonify({"avis": [], "comptes": {}, "par_type": {}, "par_carte": {}, "verdicts": VERDICTS,
                            "peut_retirer": False, "verrouille": True, "acces_actif": bool(app.config.get("CARTO_ACCES_ACTIF")),
                            "raison": raison.replace("créer, modifier ou supprimer un préréglage", "voir les avis")})

        avis = sorted(lire_avis(), key=lambda v: str(v.get("date") or ""), reverse=True)
        sortie, par_type, par_carte = [], {}, {}
        compte = {k: 0 for k in VERDICTS}
        for v in avis:
            obj = v.get("objets") or []
            titre = titre_carte(v.get("attributs") or {}, v.get("fichier") or "")
            sortie.append({
                "date": v.get("date"), "verdict": v.get("verdict"), "commentaire": v.get("commentaire", ""),
                "fichier": v.get("fichier"), "titre": titre, "pas": v.get("pas"), "forme": v.get("forme"),
                "maille": v.get("maille"), "lon": v.get("lon"), "lat": v.get("lat"), "type": v.get("type") or "",
                "score": v.get("score"), "preset": v.get("preset", ""), "objets": len(obj), "objet": obj[0]["type"] if obj else "",
            })
            compte[v["verdict"]] = compte.get(v["verdict"], 0) + 1
            t = par_type.setdefault(v.get("type") or "Sans type", {k: 0 for k in VERDICTS})
            t[v["verdict"]] += 1
            c = par_carte.setdefault(v.get("fichier") or "", {"titre": titre, **{k: 0 for k in VERDICTS}})
            c[v["verdict"]] += 1
        return jsonify({"avis": sortie, "comptes": compte, "par_type": par_type, "par_carte": par_carte,
                        "verdicts": VERDICTS, "peut_retirer": ok, "raison": raison})

    @app.post("/api/avis/retirer")
    def avis_retirer():
        """Retire un avis (réservé à l'équipe). Rien n'est effacé du fichier :
        on ajoute une ligne « efface », l'historique reste lisible."""
        ok, raison = droit_presets()
        if not ok:
            abort(403, raison.replace("créer, modifier ou supprimer un préréglage", "retirer un avis"))
        d = request.json or {}
        try:
            cle = (str(d["fichier"]), float(d["pas"]), round(float(d["lon"]), 4), round(float(d["lat"]), 4))
        except (KeyError, TypeError, ValueError):
            abort(400, "Avis mal désigné")
        cible = next((v for v in lire_avis() if (v.get("fichier"), v.get("pas"), round(v.get("lon", 0), 4), round(v.get("lat", 0), 4)) == cle), None)
        if cible is None:
            abort(404, "Cet avis n'existe plus (déjà retiré ?).")
        ligne = {**cible, "date": time.strftime("%Y-%m-%d %H:%M:%S"), "verdict": "efface", "commentaire": "avis retiré depuis l'onglet Avis"}
        with verrou_avis:
            with open(fichier_avis, "a", encoding="utf-8") as f:
                f.write(json.dumps(ligne, ensure_ascii=False, default=float) + "\n")
        return avis_liste()

    @app.get("/api/avis.csv")
    def avis_export():
        """Tous les avis, une ligne par maille, une colonne par donnée : prêt
        pour entraîner un modèle (verdict = la cible). Réservé à l'équipe."""
        import csv

        ok, raison = droit_presets()
        if not ok:
            abort(403, raison.replace("créer, modifier ou supprimer un préréglage", "télécharger les avis"))

        from .descripteurs import DESCRIPTEURS

        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["date", "verdict", "fichier", "operateur", "techno", "territoire", "date_carte", "pas_m", "forme", "maille", "lon", "lat", "type", "score", "detecteurs_d_accord",
                    "tres_bonne_pct", "bonne_pct", "limitee_pct", "aucune_pct"]
                   + [f"{k}_valeur" for k in DESCRIPTEURS] + [f"{k}_centile" for k in DESCRIPTEURS] + ["objets_nombre", "objet_principal", "preset", "equipe", "commentaire", "score_de_signalement", "reglages_json"])
        for v in lire_avis():
            at, fr, cr = v.get("attributs") or {}, v.get("fractions") or {}, v.get("criteres") or {}
            obj = v.get("objets") or []
            w.writerow([v.get("date"), v.get("verdict"), v.get("fichier"), at.get("operateur_commercial", ""), at.get("techno", ""), at.get("dept", ""), at.get("date", ""),
                        v.get("pas"), v.get("forme"), v.get("maille"), v.get("lon"), v.get("lat"), v.get("type"), v.get("score"), v.get("consensus"),
                        *(round(100 * fr.get(k, 0), 2) for k in ("TBC", "BC", "CL", "rien"))]
                       + [cr.get(k, {}).get("valeur", "") for k in DESCRIPTEURS] + [cr.get(k, {}).get("centile", "") for k in DESCRIPTEURS]
                       + [len(obj), obj[0]["type"] if obj else "", v.get("preset", ""), v.get("equipe"), v.get("commentaire", ""), v.get("seuil_score", ""),
                          json.dumps({"seuils": v.get("seuils") or {}, "poids": v.get("poids") or {}}, ensure_ascii=False) if ("seuils" in v or "poids" in v) else ""])
        return Response("\ufeff" + buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=avis_anomalies.csv"})

    @app.get("/api/analyse/<aid>/maille_en")
    def maille_en(aid):
        """Maille qui contient un point lon/lat : les liens de l'export Excel
        donnent une position, valable quelle que soit l'analyse ouverte."""
        a = _a(aid)
        lon, lat = request.args.get("lon", type=float), request.args.get("lat", type=float)
        if lon is None or lat is None:
            abort(400, "lon et lat attendus")
        return jsonify({"i": a.maille_en(lon, lat)})

    @app.get("/api/analyse/<aid>/maille/<int:i>.png")
    def vignette(aid, i):
        return Response(_a(aid).vignette(i, request.args.get("bits", type=int)), mimetype="image/png")

    @app.get("/api/analyse/<aid>/tuile/<int:z>/<int:x>/<int:y>.png")
    def tuile(aid, z, x, y):
        m = request.args.get("n", default=15, type=int) & 15
        cle = (aid, z, x, y, m)
        if cle not in E.tuiles:
            t = _a(aid).tuile(z, x, y, m)
            E.tuiles[cle] = t
        t = E.tuiles[cle]
        if t is None:
            return Response(status=204)
        return Response(t, mimetype="image/png", headers={"Cache-Control": "max-age=86400"})

    @app.get("/api/defauts")
    def defauts():
        from .scoring import CONTEXTE, MODELES

        return jsonify({"seuils": SEUILS_DEFAUT, "regles": REGLES_DEFAUT, "modeles": list(MODELES), "contexte": list(CONTEXTE)})

    # -- Préréglages de seuils ----------------------------------------------
    # Des jeux de seuils nommés (« Strict », « Ville », « Recherche fine »…),
    # que tout le monde peut appliquer en un clic, mais que seule l'équipe
    # connectée peut créer, modifier ou supprimer. Rangés à côté des dépôts,
    # hors du code : une mise à jour du site ne les efface pas.
    fichier_presets = E.depots.parent / "presets_seuils.json"
    verrou_presets = threading.Lock()

    def droit_presets() -> tuple[bool, str]:
        if app.config.get("CARTO_ACCES_ACTIF"):
            if app.config["CARTO_CONNECTE"]():
                return True, ""
            return False, "Réservé à l'équipe : connectez-vous (identifiant et mot de passe) pour créer, modifier ou supprimer un préréglage."
        if E.public:
            return False, "Sur ce serveur, l'accès équipe n'est pas activé : les préréglages ne peuvent pas être modifiés (voir deploiement/README.md)."
        return True, ""  # outil lancé sur son propre ordinateur

    # Fichier : une liste d'entrées. Une entrée dont l'id est celui d'un
    # préréglage proposé (« optimise »…) est la version ajustée par l'équipe ;
    # l'original reste dans presets.py et peut toujours être repris. Chaque
    # entrée garde ses versions précédentes (« versions »), une suppression
    # n'efface rien (« supprime » + date) et chaque écriture laisse une copie
    # datée du fichier entier dans presets_sauvegardes/ (les 50 dernières).
    dossier_sauvegardes = E.depots.parent / "presets_sauvegardes"
    CHAMPS_PRESET = ("nom", "description", "seuils", "poids", "score")
    MAX_VERSIONS = 20

    def lire_presets(avec_supprimes: bool = False) -> list:
        try:
            l = json.loads(fichier_presets.read_text(encoding="utf-8"))
            l = [p for p in l if isinstance(p, dict) and p.get("id")]
        except (OSError, ValueError):
            return []
        return l if avec_supprimes else [p for p in l if not p.get("supprime")]

    def ecrire_presets(l: list) -> None:
        fichier_presets.parent.mkdir(parents=True, exist_ok=True)
        if fichier_presets.exists():
            try:
                dossier_sauvegardes.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fichier_presets, dossier_sauvegardes / f"presets_{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:4]}.json")
                for vieux in sorted(dossier_sauvegardes.glob("presets_*.json"))[:-50]:
                    vieux.unlink(missing_ok=True)
            except OSError:
                pass
        tmp = fichier_presets.with_suffix(".tmp")
        tmp.write_text(json.dumps(l, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(fichier_presets)

    def auteur_de(d: dict) -> str:
        return " ".join(str(d.get("auteur", "")).split())[:40]

    def preset_valide(d: dict) -> dict:
        nom = " ".join(str(d.get("nom", "")).split())[:60]
        if not nom:
            abort(400, "Donnez un nom au préréglage.")
        if nom.lower() == "par défaut":
            abort(400, "Ce nom est réservé aux réglages d'origine.")
        seuils = {}
        for k, v in (d.get("seuils") or {}).items():
            if k not in SEUILS_DEFAUT:
                continue
            try:
                x = float(v)
            except (TypeError, ValueError):
                abort(400, f"Valeur invalide : {k}")
            if not math.isfinite(x) or x < 0:
                abort(400, f"Valeur invalide : {k}")
            if x != float(SEUILS_DEFAUT[k]):
                seuils[k] = x
        from .descripteurs import DESCRIPTEURS

        poids = {}
        for k, v in (d.get("poids") or {}).items():
            if k in DESCRIPTEURS:
                try:
                    x = float(v)
                except (TypeError, ValueError):
                    abort(400, f"Poids invalide : {k}")
                if math.isfinite(x) and 0 <= x <= 5 and x != 1:
                    poids[k] = x
        try:
            score = float(d["score"]) if d.get("score") is not None else None
        except (TypeError, ValueError):
            abort(400, "Score invalide")
        if score is not None and not 0.5 <= score <= 0.99:
            abort(400, "Le score de signalement doit être entre 0,5 et 0,99.")
        return {"nom": nom, "description": " ".join(str(d.get("description", "")).split())[:1200], "seuils": seuils, "poids": poids, "score": score}

    def memes_reglages(a: dict, b: dict) -> bool:
        def norm(p):
            s = {k: float(v) for k, v in (p.get("seuils") or {}).items() if k in SEUILS_DEFAUT and float(v) != float(SEUILS_DEFAUT[k])}
            w = {k: float(v) for k, v in (p.get("poids") or {}).items() if float(v) != 1}
            return s, w, round(float(p["score"] if p.get("score") is not None else 0.9), 4)
        return norm(a) == norm(b)

    def vue_presets() -> list:
        """Préréglages tels que le site les montre : les proposés (avec la
        version de l'équipe s'il y en a une), puis ceux de l'équipe."""
        from .presets import INTEGRES

        l = lire_presets()
        surcharges = {p["id"]: p for p in l if p.get("surcharge")}
        out = []
        for o in INTEGRES:
            s = surcharges.get(o["id"])
            if s is None:
                out.append({**o, "modifie": False, "maj": None, "versions": []})
                continue
            v = {**o, **{k: s[k] for k in ("description", "seuils", "poids", "score") if k in s}}
            v.update(modifie=not memes_reglages(s, o) or s.get("description", o["description"]) != o["description"],
                     original={k: o[k] for k in ("nom", "description", "seuils", "poids", "score")},
                     maj=s.get("maj"), auteur=s.get("auteur", ""), versions=s.get("versions", []))
            out.append(v)
        out += [{**p, "integre": False} for p in l if not p.get("surcharge")]
        return out

    def reponse_presets():
        from .presets import PERTINENCE

        ok, raison = droit_presets()
        corbeille = [{"id": p["id"], "nom": p.get("nom", ""), "supprime": p["supprime"]} for p in lire_presets(True) if p.get("supprime")] if ok else []
        return jsonify({"presets": vue_presets(), "admin": ok, "raison": raison, "acces_actif": bool(app.config.get("CARTO_ACCES_ACTIF")),
                        "corbeille": corbeille,
                        "pertinence": {t: {"niveau": n, "texte": x} for t, (n, x) in PERTINENCE.items()}})

    def verifier_version(actuelle, d: dict, nom: str) -> None:
        """Personne n'écrase sans le savoir le travail d'un autre : le
        navigateur renvoie la version qu'il avait sous les yeux."""
        if (d.get("version") or None) != (actuelle or None):
            abort(409, f"« {nom} » a été modifié entre-temps (version du {actuelle or 'origine'}). "
                       "Les préréglages viennent d'être rechargés : vos curseurs n'ont pas bougé, comparez puis enregistrez à nouveau si besoin.")

    @app.get("/api/presets")
    def presets_liste():
        return reponse_presets()

    @app.post("/api/presets")
    def presets_creer():
        ok, raison = droit_presets()
        if not ok:
            abort(403, raison)
        d = request.json or {}
        p = preset_valide(d)
        with verrou_presets:
            l = lire_presets(True)
            from .presets import INTEGRES

            if any(x.get("nom", "").lower() == p["nom"].lower() for x in [y for y in l if not y.get("supprime") and not y.get("surcharge")] + INTEGRES):
                abort(409, f"Un préréglage s'appelle déjà « {p['nom']} ». Choisissez un autre nom, ou modifiez celui-là.")
            l.append({"id": uuid.uuid4().hex[:8], **p, "maj": time.strftime("%Y-%m-%d %H:%M:%S"), "auteur": auteur_de(d), "versions": []})
            ecrire_presets(l)
        return reponse_presets()

    @app.post("/api/presets/<pid>")
    def presets_modifier(pid):
        """Enregistre une nouvelle version. Pour un préréglage proposé, c'est
        la version de l'équipe qui change (le nom reste, l'original est gardé).
        L'ancienne version passe dans l'historique."""
        from .presets import par_id

        ok, raison = droit_presets()
        if not ok:
            abort(403, raison)
        d = request.json or {}
        integre = par_id(pid)
        if integre is not None:
            d = {**d, "nom": integre["nom"]}
        p = preset_valide(d)
        maintenant = time.strftime("%Y-%m-%d %H:%M:%S")
        with verrou_presets:
            l = lire_presets(True)
            cible = next((x for x in l if x["id"] == pid and not x.get("supprime")), None)
            if integre is not None:
                verifier_version(cible.get("maj") if cible else None, d, integre["nom"])
                if cible is None:
                    cible = {"id": pid, "surcharge": True, "nom": integre["nom"], "versions": [], "maj": None}
                    l.append(cible)
                    ancienne = {k: integre[k] for k in CHAMPS_PRESET}
                    ancienne.update(maj="origine", auteur="")
                else:
                    ancienne = {k: cible.get(k) for k in CHAMPS_PRESET}
                    ancienne.update(maj=cible.get("maj"), auteur=cible.get("auteur", ""))
            else:
                if cible is None:
                    abort(404, "Préréglage introuvable (supprimé entre-temps ?). Enregistrez-le comme nouveau.")
                verifier_version(cible.get("maj"), d, cible.get("nom", ""))
                if any(x["id"] != pid and not x.get("supprime") and not x.get("surcharge") and x.get("nom", "").lower() == p["nom"].lower() for x in l):
                    abort(409, f"Un préréglage s'appelle déjà « {p['nom']} ».")
                ancienne = {k: cible.get(k) for k in CHAMPS_PRESET}
                ancienne.update(maj=cible.get("maj"), auteur=cible.get("auteur", ""))
            if memes_reglages(ancienne, p) and ancienne.get("description") == p["description"] and ancienne.get("nom") == p["nom"]:
                abort(400, "Rien n'a changé par rapport à la version enregistrée.")
            cible["versions"] = ([ancienne] + list(cible.get("versions") or []))[:MAX_VERSIONS]
            cible.update(p, maj=maintenant, auteur=auteur_de(d))
            ecrire_presets(l)
        return reponse_presets()

    @app.post("/api/presets/<pid>/supprimer")
    def presets_supprimer(pid):
        """Un préréglage de l'équipe passe à la corbeille (récupérable). Un
        préréglage proposé ne se supprime pas : on revient à l'original."""
        from .presets import par_id

        ok, raison = droit_presets()
        if not ok:
            abort(403, raison)
        if par_id(pid):
            abort(400, "Les préréglages proposés ne se suppriment pas. Pour annuler les modifications de l'équipe, chargez l'original puis enregistrez.")
        d = request.json or {}
        with verrou_presets:
            l = lire_presets(True)
            cible = next((x for x in l if x["id"] == pid and not x.get("supprime")), None)
            if cible is None:
                abort(404, "Préréglage introuvable.")
            verifier_version(cible.get("maj"), d, cible.get("nom", ""))
            cible["supprime"] = time.strftime("%Y-%m-%d %H:%M:%S")
            ecrire_presets(l)
        return reponse_presets()

    @app.post("/api/presets/<pid>/recuperer")
    def presets_recuperer(pid):
        ok, raison = droit_presets()
        if not ok:
            abort(403, raison)
        with verrou_presets:
            l = lire_presets(True)
            cible = next((x for x in l if x["id"] == pid and x.get("supprime")), None)
            if cible is None:
                abort(404, "Rien à récupérer.")
            nom = cible.get("nom", "")
            if any(x is not cible and not x.get("supprime") and not x.get("surcharge") and x.get("nom", "").lower() == nom.lower() for x in l):
                cible["nom"] = f"{nom} (récupéré)"[:60]
            cible.pop("supprime", None)
            ecrire_presets(l)
        return reponse_presets()

    def _nombres(d, cles=None):
        out = {}
        for k, v in (d or {}).items():
            if cles is not None and k not in cles:
                continue
            try:
                out[k] = float(v)
            except (TypeError, ValueError):
                abort(400, f"Valeur invalide : {k}")
        return out

    @app.post("/api/analyse/<aid>/rescorer")
    def rescorer(aid):
        """Nouveaux poids : on refait seulement le score, pas les critères."""
        from .descripteurs import DESCRIPTEURS
        from .scoring import MODELES

        a = _a(aid)
        d = request.json or {}
        poids = _nombres(d.get("poids"), set(DESCRIPTEURS))
        pm = _nombres(d.get("poids_modeles"), set(MODELES))
        regles = _nombres(d.get("regles"), set(REGLES_DEFAUT))
        image = E.images.get(aid)  # _a vient de la relire si besoin

        def faire(progression):
            progression("Nouveau score", 0.3)
            b = a.rescorer(poids, pm, regles)
            b.contexte = a.contexte
            return publier(b, image)

        return jsonify({"tache": tache(faire, nom="Nouveau score")})

    @app.post("/api/analyse/<aid>/contexte")
    def contexte(aid):
        """Télécharge le bâti et le relief de la zone analysée (une fois par
        zone, gardé ensuite sur le disque)."""
        a = _a(aid)
        if getattr(a, "national", False):
            abort(400, "Le bâti et le relief ne se téléchargent pas pour toute la France : sélectionnez une région.")
        dossier = (E.dossiers[0] if E.dossiers else E.depots)

        def faire(progression):
            ctx = C.chercher(E.dossiers + [E.depots], a.jeu.chemin, a.grille.emprise)
            if ctx is None:
                ctx = C.calculer(a.grille.emprise, a.jeu.crs, progression)
                C.enregistrer(ctx, C.chemin_cache(dossier, a.jeu.chemin, a.grille.emprise))
            progression("Statistiques par maille", 0.98)
            a.contexte = C.par_maille(ctx, a.maillage, a.R.ids)
            return {"resume": a.resume()}

        return jsonify({"tache": tache(faire, nom="Bâti et relief")})

    @app.post("/api/analyse/<aid>/rapport")
    def rapport(aid):
        """Rapport PDF des anomalies (LaTeX compilé sur le serveur)."""
        from . import rapport as rp

        a = _a(aid)
        d = request.json or {}
        n = max(1, min(int(d.get("n", 30)), 200))
        expl_ok = bool(d.get("explicables", True))
        fmt = "pdf" if d.get("format") == "pdf" else "latex"
        url_outil = request.host_url.rstrip("/") + "/outil"

        def faire(progression):
            contenu = rp.generer(a, n, expl_ok, progression, url_outil, format=fmt)
            rid = uuid.uuid4().hex[:10]
            ext = "pdf" if fmt == "pdf" else "zip"
            E.rapports[rid] = (contenu, f"rapport_anomalies_{Path(a.jeu.chemin).stem}.{ext}")
            return {"url": f"/api/rapport/{rid}.{ext}"}

        return jsonify({"tache": tache(faire, nom="Rapport d'anomalies")})

    @app.get("/api/rapport/<rid>.<ext>")
    def rapport_fichier(rid, ext):
        if rid not in E.rapports:
            abort(404, "Rapport expiré, relancez sa création")
        contenu, nom = E.rapports[rid]
        mime = "application/pdf" if nom.endswith(".pdf") else "application/zip"
        return Response(contenu, mimetype=mime, headers={"Content-Disposition": f'attachment; filename="{nom}"'})

    @app.get("/api/analyse/<aid>/couverture.png")
    def couverture(aid):
        _a(aid)
        return Response(E.images[aid][0], mimetype="image/png", headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/analyse/<aid>/export.<fmt>")
    def exporter(aid, fmt):
        if fmt not in ("gpkg", "csv", "xlsx"):
            abort(400)
        a = _a(aid)
        nom = f"{Path(a.jeu.chemin).stem}_{'anomalies' if fmt == 'xlsx' else 'mailles'}.{fmt}"
        mime = {"csv": "text/csv", "gpkg": "application/geopackage+sqlite3", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}[fmt]
        contenu = a.exporter(fmt, request.host_url.rstrip("/") + "/outil") if fmt == "xlsx" else a.exporter(fmt)
        return Response(contenu, mimetype=mime, headers={"Content-Disposition": f'attachment; filename="{nom}"'})

    return app


def main():
    ap = argparse.ArgumentParser(description="Outil de détection d'anomalies sur les cartes de couverture.")
    ap.add_argument("--donnees", action="append", default=[], help="dossier où chercher des .gpkg (répétable)")
    ap.add_argument("--port", type=int, default=8050)
    ap.add_argument("--sans-navigateur", action="store_true")
    args = ap.parse_args()
    dossiers = args.donnees or None
    if dossiers:
        base = RACINE.parent
        dossiers += [str(d) for d in (base / "donnees",) if d.exists()]
    app = creer_app(dossiers)
    url = f"http://127.0.0.1:{args.port}"
    print(f"Outil disponible sur {url}  (Ctrl+C pour arrêter)")
    if not args.sans_navigateur:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=args.port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
