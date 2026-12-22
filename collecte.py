"""Collecte automatique des nouvelles d'affaires du Sénégal (Xibaar Business).

Ce programme lit sources.json, interroge Google Actualités pour chaque
recherche, retire les doublons et écrit le résultat dans articles.json.
Il n'utilise que des outils inclus dans Python : rien à installer.
"""
import collections
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

with open("sources.json", encoding="utf-8") as f:
    config = json.load(f)

JOURS = config.get("jours", 7)
MAX = config.get("max_articles", 200)
LIMITE = datetime.now(timezone.utc) - timedelta(days=JOURS)


def adresse(recherche):
    params = {"q": f"{recherche} when:{JOURS}d", "hl": "fr", "gl": "SN", "ceid": "SN:fr"}
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)


def telecharger(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Xibaar Business)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def cle(titre):
    t = unicodedata.normalize("NFKD", titre).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()[:90]


EXCLURE = []  # rempli plus bas, après la définition de cle()


def exclu(titre):
    """Vrai si le titre contient un mot de la liste « exclure » (faits divers, sport, politique pure)."""
    t = " " + cle(titre) + " "
    return any(" " + m + " " in t for m in EXCLURE)


def lire_flux(contenu, secteur, articles):
    racine = ET.fromstring(contenu)
    for item in racine.iter("item"):
        titre = (item.findtext("title") or "").strip()
        lien = (item.findtext("link") or "").strip()
        el = item.find("source")
        source = (el.text or "").strip() if el is not None else ""
        if source and titre.endswith(" - " + source):
            titre = titre[: -len(" - " + source)].strip()
        try:
            date = parsedate_to_datetime(item.findtext("pubDate"))
        except Exception:
            continue
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        k = cle(titre)
        if exclu(titre):
            continue
        if date < LIMITE or not k or not lien.startswith("http") or k in articles:
            continue
        articles[k] = {
            "titre": titre,
            "source": source or "Source",
            "lien": lien,
            "date": date.astimezone(timezone.utc).isoformat(),
            "secteur": secteur,
        }


# ---------------------------------------------------------------------------
# L'essentiel en 2 minutes : rédigé par l'IA gratuite de Google (Gemini)
# La clé est rangée dans les secrets du dépôt GitHub sous le nom GEMINI_API_KEY.
# ---------------------------------------------------------------------------
MODELES = ["gemini-3.5-flash-lite", "gemini-flash-latest"]  # essayés dans cet ordre (2.5 Flash a été retiré par Google)
ADRESSE_IA = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
RENOUVELER_APRES = timedelta(hours=6)   # l'essentiel est régénéré au plus toutes les 6 heures (4 fois par jour)

# Budget d'appels à l'IA, pour rester largement dans l'offre gratuite de Google.
# Google ne publie plus ses limites gratuites exactes : on vise bas.
#   essentiel : 4 appels par jour au plus
#   catégories : 1 appel toutes les 3 heures au plus, soit 8 par jour
# Le plafond ci-dessous coupe tout appel supplémentaire, quoi qu'il arrive.
# Sans compte de facturation chez Google, un dépassement ne coûte rien : l'IA refuse
# simplement de répondre jusqu'au lendemain, et l'application continue sans elle.
APPELS_PAR_JOUR = 15
COMPTEUR = {"jour": "", "appels": 0}


class LimiteAtteinte(Exception):
    pass
GARDER_AU_PLUS = timedelta(hours=36)    # au-delà, un ancien essentiel n'est plus affiché

CONSIGNE = """Tu rédiges « L'essentiel en 2 minutes » de Xibaar Business, une application
d'actualité économique du Sénégal destinée à la diaspora sénégalaise, pressée.

On te donne une liste numérotée de titres d'articles récents (titre, source, secteur).
Choisis les 3 nouvelles d'affaires les plus importantes pour comprendre l'économie du
Sénégal aujourd'hui. Écarte les faits divers, le sport, la politique partisane et les
doublons (un même événement repris par plusieurs médias ne compte qu'une fois).

Pour chacune, écris en français simple :
- "fait" : le fait, reformulé en une phrase courte et claire ;
- "pourquoi" : une phrase qui explique pourquoi c'est important pour l'économie du pays.

Règles strictes : n'invente aucun chiffre, nom, date ni détail absent du titre. Si le
contexte manque, reste général plutôt que d'inventer.

Réponds uniquement en JSON, sous la forme :
{"points": [{"id": <numéro du titre>, "fait": "...", "pourquoi": "..."}]}"""


def appel_ia(modele, consigne, texte, cle_api):
    corps = json.dumps({
        "systemInstruction": {"parts": [{"text": consigne}]},
        "contents": [{"role": "user", "parts": [{"text": texte}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }).encode("utf-8")
    req = urllib.request.Request(ADRESSE_IA.format(modele), data=corps, method="POST", headers={
        "x-goog-api-key": cle_api,
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            brut = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise ValueError(f"HTTP {e.code} : {e.read().decode('utf-8', 'replace')[:300]!r}")
    try:
        parties = json.loads(brut)["candidates"][0]["content"]["parts"]
        contenu = "".join(x.get("text", "") for x in parties)
    except Exception:
        raise ValueError(f"réponse inattendue du service : {brut[:300]!r}")
    # Par sécurité, on garde ce qu'il y a entre les accolades (au cas où du texte entoure le JSON).
    debut, fin = contenu.find("{"), contenu.rfind("}")
    if debut == -1 or fin == -1:
        raise ValueError(f"pas de JSON dans la réponse : {contenu[:300]!r}")
    return json.loads(contenu[debut:fin + 1])


def demander_ia(texte, consigne=None):
    consigne = consigne or CONSIGNE
    cle_api = os.environ.get("GEMINI_API_KEY", "").strip()
    if not cle_api:
        raise RuntimeError("pas de clé GEMINI_API_KEY dans les secrets du dépôt")
    erreurs = []
    for modele in MODELES:
        aujourd_hui = datetime.now(timezone.utc).date().isoformat()
        if COMPTEUR["jour"] != aujourd_hui:
            COMPTEUR.update(jour=aujourd_hui, appels=0)
        if COMPTEUR["appels"] >= APPELS_PAR_JOUR:
            raise LimiteAtteinte(f"plafond de {APPELS_PAR_JOUR} appels par jour atteint")
        COMPTEUR["appels"] += 1
        try:
            try:
                resultat = appel_ia(modele, consigne, texte, cle_api)
            except Exception as e:
                if "HTTP 503" not in str(e) or COMPTEUR["appels"] >= APPELS_PAR_JOUR:
                    raise
                print(f"IA : {modele} surchargé, nouvel essai dans 30 s.")
                time.sleep(30)
                COMPTEUR["appels"] += 1
                resultat = appel_ia(modele, consigne, texte, cle_api)
            print(f"IA : réponse obtenue avec {modele}.")
            return resultat
        except Exception as e:
            print(f"IA : {modele} a échoué ({e}).")
            erreurs.append(modele)
            if "HTTP 429" in str(e):
                # Limite de Google atteinte : inutile d'insister avec un autre modèle.
                raise LimiteAtteinte("limite de l'offre gratuite atteinte chez Google")
    raise RuntimeError("aucun modèle n'a répondu : " + ", ".join(erreurs))


def essentiel(liste, noms_secteurs, precedent):
    maintenant = datetime.now(timezone.utc)

    # On réutilise le précédent s'il est encore récent : cela économise le quota gratuit.
    if precedent:
        try:
            age = maintenant - datetime.fromisoformat(precedent["date"])
        except Exception:
            age = GARDER_AU_PLUS
        if age < RENOUVELER_APRES:
            print("Essentiel : encore récent, on le garde.")
            return precedent

    recents = [a for a in liste if maintenant - datetime.fromisoformat(a["date"]) < timedelta(hours=24)]
    if len(recents) < 5:
        recents = liste[:40]
    recents = recents[:60]
    texte = "\n".join(
        f'{i}. {a["titre"]} ({a["source"]}, {noms_secteurs.get(a["secteur"], "")})'
        for i, a in enumerate(recents, 1)
    )

    try:
        resultat = demander_ia(texte)
        points = []
        for p in resultat.get("points", [])[:3]:
            i = int(p["id"])
            if not 1 <= i <= len(recents) or not p.get("fait") or not p.get("pourquoi"):
                continue
            a = recents[i - 1]
            points.append({
                "fait": str(p["fait"]).strip(),
                "pourquoi": str(p["pourquoi"]).strip(),
                "lien": a["lien"],
                "source": a["source"],
            })
        if not points:
            raise ValueError("réponse de l'IA vide ou illisible")
        print(f"Essentiel : {len(points)} points rédigés par l'IA.")
        return {"date": maintenant.isoformat(), "points": points}
    except Exception as e:
        print(f"Essentiel : IA indisponible ({e}).")
        # En cas d'échec, on garde l'ancien s'il n'est pas trop vieux ; sinon on n'affiche rien.
        if precedent:
            try:
                if maintenant - datetime.fromisoformat(precedent["date"]) < GARDER_AU_PLUS:
                    return precedent
            except Exception:
                pass
        return None


# ---------------------------------------------------------------------------
# Fiabilité des sources (liste dans sources.json, rubrique « fiabilite »)
# ---------------------------------------------------------------------------
def _motifs(noms):
    return [" " + cle(n) + " " for n in noms if cle(n)]


def niveau_source(source, fiables, populaires):
    s = " " + cle(source) + " "
    if any(m in s for m in fiables):
        return "fiable"
    if any(m in s for m in populaires):
        return "populaire"
    return "inconnu"


MOTS_VIDES = set("""avec dans pour sans selon sous vers chez entre leurs leur notre votre cette ces
celui celle ceux elles ils nous vous mais donc plus moins tres tout tous toute toutes apres avant
depuis pendant contre sont etre avoir fait faire sera seront etait encore deja comme aussi alors
senegal senegalais senegalaise senegalaises dakar""".split())


def mots_cles(titre):
    return {m for m in cle(titre).split() if len(m) >= 4 and m not in MOTS_VIDES}


def marquer_confirmations(liste):
    """Badge « confirmé » : même nouvelle reprise par au moins 2 médias différents, dont au moins un fiable."""
    infos = [(a, mots_cles(a["titre"]), datetime.fromisoformat(a["date"])) for a in liste]
    for a, mots, date in infos:
        a.pop("confirme", None)
        if len(mots) < 3:
            continue
        sources = {a["source"]}
        fiable = a.get("niveau") == "fiable"
        for b, mots_b, date_b in infos:
            if b is a or b["source"] in sources or len(mots_b) < 3:
                continue
            if abs(date - date_b) > timedelta(hours=72):
                continue
            commun = len(mots & mots_b)
            if commun >= 3 and commun / min(len(mots), len(mots_b)) >= 0.6:
                sources.add(b["source"])
                fiable = fiable or b.get("niveau") == "fiable"
        if len(sources) >= 2 and fiable:
            a["confirme"] = len(sources)


# ---------------------------------------------------------------------------
# Vérification des catégories par l'IA
# Chaque nouvel article est vérifié une seule fois : l'IA confirme ou corrige son
# secteur, ou l'écarte s'il ne parle pas d'économie sénégalaise. Le résultat est
# gardé dans articles.json pour ne pas redemander aux passages suivants.
# ---------------------------------------------------------------------------
DEFINITIONS = {
    "energie": "pétrole, gaz, raffinage, carburants, électricité (Senelec), centrales, énergies renouvelables (solaire, éolien)",
    "mines": "exploitation minière : or, phosphates, zircon, fer, lithium, sociétés minières, permis et code minier, exportations de minerais",
    "finance": "banques, bourse (BRVM), dette publique, FMI, assurance, microfinance, monnaie, marchés financiers",
    "agri": "agriculture, arachide, riz, horticulture, pêche, élevage, agro-industrie, sécurité alimentaire",
    "infra": "ports, routes, autoroutes, chemins de fer (TER), transports, aéroports, BTP, logement, urbanisme",
    "tech": "télécoms, opérateurs mobiles, numérique, startups, fintech, paiement mobile",
    "politique": "budget de l'État, fiscalité, impôts, croissance, inflation, emploi, réformes et politiques économiques",
    "invest": "investissements, implantation ou expansion d'entreprises, usines, appels d'offres, partenariats commerciaux",
    "sport": "l'argent et les affaires du sport : sponsoring, contrats d'équipementier, transferts et salaires de "
             "joueurs, rachat ou vente de clubs, académies, droits TV, billetterie, stades et infrastructures sportives, "
             "budgets et retombées économiques des compétitions, économie de la lutte (promoteurs, cachets, combats "
             "à gros enjeux financiers)",
}
PAR_LOT = 100            # articles par demande à l'IA (les titres sont courts)
LOTS_PAR_PASSAGE = 2     # le tout premier passage rattrape les ~200 articles existants
INTERVALLE_CLASSEMENT = timedelta(hours=3)  # entre-temps, les nouveaux gardent leur secteur provisoire


def consigne_classement(noms):
    lignes = "\n".join(f'- "{k}" ({noms.get(k, k)}) : {v}' for k, v in DEFINITIONS.items())
    return f"""Tu classes des articles pour Xibaar Business, une application d'actualité économique
du Sénégal. On te donne une liste numérotée de titres d'articles (avec leur source).

Pour chaque titre, choisis UNE catégorie parmi :
{lignes}
- "hors_sujet" : sans lien avec l'économie ou les affaires au Sénégal (faits divers,
  accidents, naufrages, émigration clandestine, catastrophes et drames humains, même s'ils
  touchent une ville de pêcheurs ou un secteur économique ; politique partisane ou élections,
  justice, culture, religion, ou actualité d'un autre pays sans lien direct avec le Sénégal).

Règle stricte pour "sport" : le titre doit à la fois
  (1) mentionner explicitement de l'argent ou une affaire (montant, contrat, sponsor, partenariat
      commercial, transfert conclu avec un club, rachat ou vente d'un club, cachet, droits TV,
      billetterie, budget, investissement dans un stade ou une académie) ;
  (2) concerner le Sénégal (club, fédération, entreprise, lutteur ou joueur sénégalais, ou
      compétition organisée au Sénégal).
Sinon, c'est "hors_sujet". En cas de doute, choisis "hors_sujet".
Exemples "sport" : « Wave devient sponsor maillot de la Ligue 1 sénégalaise », « Le cachet du
combat X contre Y fixé à 150 millions FCFA », « Un investisseur rachète le club de Génération Foot ».
Exemples "hors_sujet" : annonce, préparation ou déclaration avant un combat de lutte sans montant ;
séance photo ; résultat d'un match ; rumeur de mercato ou avenir d'un joueur ; vente ou mercato
d'un club étranger sans joueur ni acteur sénégalais.

Choisis la catégorie qui décrit le sujet principal du titre. En cas de doute entre deux
secteurs économiques, prends le plus précis (par exemple, un investissement dans une mine
va dans "mines", une nouvelle taxe sur les télécoms va dans "politique").

Indique aussi, pour chaque titre, s'il est douteux ("douteux": true) : rumeur ou information non
confirmée (« selon nos informations », « des sources indiquent », « serait », « aurait »), titre
sensationnel ou racoleur (« choc », « révélations », « incroyable », « scandale », « ce que vous
ignorez »), accusation grave sans source officielle, ou affirmation invraisemblable. Un titre factuel
et sobre n'est pas douteux, même s'il annonce une mauvaise nouvelle.

Réponds uniquement en JSON, avec une entrée pour chaque numéro :
{{"resultats": [{{"id": <numéro>, "categorie": "<identifiant>", "douteux": true|false}}]}}"""


def verifier_categories(articles, noms, deja_classes, rejetes, dernier):
    """Modifie `articles` (dictionnaire clé -> article) sur place."""
    # 1. Appliquer ce qui a déjà été décidé lors des passages précédents
    for k in list(articles):
        if k in rejetes:
            del articles[k]
        elif k in deja_classes:
            articles[k]["secteur"], articles[k]["verif"] = deja_classes[k]
            articles[k]["ia"] = True   # reste affiché pendant qu'il attend, le cas échéant, le contrôle « douteux »

    # 2. Faire vérifier les nouveaux parmi ceux qui seront affichés (les MAX plus récents) :
    #    inutile de dépenser des appels pour des articles trop anciens pour apparaître.
    affiches = sorted(articles, key=lambda k: articles[k]["date"], reverse=True)[:MAX]
    # d'abord les nouveaux, ensuite les anciens qui n'ont pas encore eu le contrôle « douteux »
    a_verifier = ([k for k in affiches if not articles[k].get("ia")] +
                  [k for k in affiches if articles[k].get("ia") and articles[k].get("verif") != 2])
    a_verifier = a_verifier[:PAR_LOT * LOTS_PAR_PASSAGE]
    if not a_verifier:
        print("Catégories : rien de nouveau à vérifier.")
        return dernier
    try:
        attente = datetime.now(timezone.utc) - datetime.fromisoformat(dernier)
    except Exception:
        attente = INTERVALLE_CLASSEMENT
    if attente < INTERVALLE_CLASSEMENT:
        print(f"Catégories : {len(a_verifier)} en attente, prochaine vérification dans moins de 3 h.")
        return dernier
    consigne = consigne_classement(noms)
    corriges = ecartes = douteux = verifies = 0
    for n in range(0, len(a_verifier), PAR_LOT):
        lot = a_verifier[n:n + PAR_LOT]
        texte = "\n".join(f'{i}. {articles[k]["titre"]} ({articles[k]["source"]})' for i, k in enumerate(lot, 1))
        try:
            resultat = demander_ia(texte, consigne)
        except Exception as e:
            print(f"Catégories : IA indisponible ({e}) ; on réessaiera plus tard.")
            break
        verifies += len(lot)
        for r in resultat.get("resultats", []):
            try:
                i = int(r["id"])
                categorie = str(r["categorie"]).strip()
            except Exception:
                continue
            if not 1 <= i <= len(lot):
                continue
            k = lot[i - 1]
            if r.get("douteux") is True and articles[k].get("niveau") != "fiable":
                rejetes.add(k)
                del articles[k]
                douteux += 1
                continue
            if categorie == "hors_sujet":
                rejetes.add(k)
                del articles[k]
                ecartes += 1
            elif categorie in DEFINITIONS:
                if articles[k]["secteur"] != categorie:
                    corriges += 1
                articles[k]["secteur"] = categorie
                articles[k]["ia"] = True
                articles[k]["verif"] = 2   # vérifié avec le détecteur de titres douteux
        time.sleep(4)  # reste sous la limite de demandes par minute de l'offre gratuite
    print(f"Catégories : {verifies} articles vérifiés, {corriges} reclassés, {ecartes} écartés, {douteux} douteux retirés.")
    # Même en cas d'échec, on attend 3 h avant de réessayer : cela protège le quota.
    return datetime.now(timezone.utc).isoformat()


def main():
    EXCLURE.extend(cle(m) for m in config.get("exclure", []))
    articles = {}
    for s in config["secteurs"]:
        for recherche in s["recherches"]:
            try:
                lire_flux(telecharger(adresse(recherche)), s["id"], articles)
                print(f"OK      {recherche}")
            except Exception as e:
                print(f"ÉCHEC   {recherche} : {e}")
            time.sleep(1)

    if not articles:
        print("Aucun article récupéré : on garde la version précédente.")
        return

    ancien = {}
    try:
        with open("articles.json", encoding="utf-8") as f:
            ancien = json.load(f)
    except Exception:
        pass
    precedent = ancien.get("essentiel")
    noms = {s["id"]: s["nom"] for s in config["secteurs"]}

    # Fiabilité : on écarte d'emblée les médias inconnus (cela économise aussi le quota de l'IA)
    f = config.get("fiabilite", {})
    fiables, populaires = _motifs(f.get("fiables", [])), _motifs(f.get("populaires", []))
    inconnus = collections.Counter()
    for k in list(articles):
        niveau = niveau_source(articles[k]["source"], fiables, populaires)
        if niveau == "inconnu":
            inconnus[articles[k]["source"]] += 1
            del articles[k]
        else:
            articles[k]["niveau"] = niveau
    if inconnus:
        print(f"Sources : {sum(inconnus.values())} articles de médias non reconnus masqués :",
              ", ".join(f"{s} ({n})" for s, n in inconnus.most_common()))

    # Déjà vérifiés : on garde la décision, sauf pour les médias populaires vérifiés avant
    # l'arrivée du détecteur de titres douteux (ils sont revérifiés une fois).
    deja_classes = {cle(a["titre"]): (a["secteur"], a.get("verif", 1))
                    for a in ancien.get("articles", []) if a.get("ia")}
    rejetes = set(ancien.get("rejetes", []))
    cles_vues = set(articles)
    COMPTEUR.update(ancien.get("compteur_ia") or {})
    dernier = verifier_categories(articles, noms, deja_classes, rejetes, ancien.get("dernier_classement", ""))

    liste = sorted(articles.values(), key=lambda a: a["date"], reverse=True)[:MAX]
    marquer_confirmations(liste)

    resume = essentiel(liste, noms, precedent)
    sortie = {
        "maj": datetime.now(timezone.utc).isoformat(),
        "secteurs": [{"id": s["id"], "nom": s["nom"], "couleur": s["couleur"]} for s in config["secteurs"]],
        "essentiel": resume,
        "articles": liste,
        # on ne garde en mémoire que les rejets encore présents dans les flux (sinon inutiles)
        "rejetes": sorted(k for k in rejetes if k in cles_vues),
        "dernier_classement": dernier,
        "compteur_ia": COMPTEUR,
    }
    with open("articles.json", "w", encoding="utf-8") as f:
        json.dump(sortie, f, ensure_ascii=False, indent=1)
    print(f"{len(liste)} articles enregistrés.")


if __name__ == "__main__":
    main()
