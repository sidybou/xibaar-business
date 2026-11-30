"""Collecte automatique des nouvelles d'affaires du Sénégal (Xibaar Business).

Ce programme lit sources.json, interroge Google Actualités pour chaque
recherche, retire les doublons et écrit le résultat dans articles.json.
Il n'utilise que des outils inclus dans Python : rien à installer.
"""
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
MODELES = ["gemini-3.5-flash-lite", "gemini-flash-latest", "gemini-2.5-flash"]  # essayés dans cet ordre
ADRESSE_IA = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
RENOUVELER_APRES = timedelta(hours=3)   # on régénère au plus toutes les 3 heures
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


def appel_ia(modele, texte, cle_api):
    corps = json.dumps({
        "systemInstruction": {"parts": [{"text": CONSIGNE}]},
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


def demander_ia(texte):
    cle_api = os.environ.get("GEMINI_API_KEY", "").strip()
    if not cle_api:
        raise RuntimeError("pas de clé GEMINI_API_KEY dans les secrets du dépôt")
    erreurs = []
    for modele in MODELES:
        try:
            resultat = appel_ia(modele, texte, cle_api)
            print(f"Essentiel : réponse obtenue avec {modele}.")
            return resultat
        except Exception as e:
            print(f"Essentiel : {modele} a échoué ({e}).")
            erreurs.append(modele)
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

    liste = sorted(articles.values(), key=lambda a: a["date"], reverse=True)[:MAX]

    precedent = None
    try:
        with open("articles.json", encoding="utf-8") as f:
            precedent = json.load(f).get("essentiel")
    except Exception:
        pass
    noms = {s["id"]: s["nom"] for s in config["secteurs"]}

    sortie = {
        "maj": datetime.now(timezone.utc).isoformat(),
        "secteurs": [{"id": s["id"], "nom": s["nom"], "couleur": s["couleur"]} for s in config["secteurs"]],
        "essentiel": essentiel(liste, noms, precedent),
        "articles": liste,
    }
    with open("articles.json", "w", encoding="utf-8") as f:
        json.dump(sortie, f, ensure_ascii=False, indent=1)
    print(f"{len(liste)} articles enregistrés.")


if __name__ == "__main__":
    main()
