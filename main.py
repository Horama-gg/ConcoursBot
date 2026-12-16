
import os
import re
import json
import html
import sqlite3
import hashlib
import urllib.request
import xml.etree.ElementTree as ET

WEBHOOK = os.environ.get("DISCORD_WEBHOOK")
DB_FILE = "concours.db"
MAX_RESULTS = 15
MAX_FEED_SIZE = 5 * 1024 * 1024


# -----------------------------
# BASE DE DONNEES
# -----------------------------

def init_db():
    with sqlite3.connect(DB_FILE) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS concours (
                id TEXT PRIMARY KEY,
                title TEXT,
                link TEXT,
                country TEXT
            )
        """)


# -----------------------------
# NETTOYAGE DU TEXTE
# -----------------------------

def clean_text(value):
    value = html.unescape(value or "")
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def get_field(entry, field):
    for element in entry.iter():
        if element.tag.split("}")[-1] == field:
            return element
    return None


def get_entry_data(entry):
    title_element = get_field(entry, "title")

    description_element = None

    for field in ("description", "summary", "encoded", "content"):
        candidate = get_field(entry, field)

        if candidate is not None:
            description_element = candidate
            break

    title = clean_text(
        "".join(title_element.itertext())
        if title_element is not None else ""
    ) or "Concours sans titre"

    description = clean_text(
        "".join(description_element.itertext())
        if description_element is not None else ""
    )

    link_element = get_field(entry, "link")
    link = ""

    if link_element is not None:
        link = (link_element.text or "").strip()

        if not link:
            link = link_element.get("href", "").strip()

    if not link.startswith("https://"):
        return None

    return title, description, link


# -----------------------------
# DETECTION DE LA VALEUR
# -----------------------------

def euro_value(text):
    patterns = [
        r"€\s*([\d\s.,]+)",
        r"([\d\s.,]+)\s*(?:€|EUR)"
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)

        if not match:
            continue

        number = match.group(1).strip().replace(" ", "")

        if "," in number and "." in number:
            if number.rfind(",") > number.rfind("."):
                number = number.replace(".", "").replace(",", ".")
            else:
                number = number.replace(",", "")

        elif "," in number:
            parts = number.split(",")

            number = (
                number.replace(",", ".")
                if len(parts[-1]) <= 2
                else number.replace(",", "")
            )

        elif "." in number:
            parts = number.split(".")

            if len(parts[-1]) == 3:
                number = number.replace(".", "")

        try:
            value = float(number)

            if value > 0:
                return round(value, 2)

        except ValueError:
            continue

    return None


# -----------------------------
# FILTRE PRUDENT
# -----------------------------

def is_likely_paid(text):
    words = [
        "paid entry",
        "purchase required",
        "achat obligatoire",
        "payant",
        "frais de participation",
        "subscription required"
    ]

    text = text.lower()

    return any(word in text for word in words)


# -----------------------------
# ENVOI DISCORD
# -----------------------------

def send_discord(rank, total, item):
    if item["value"] is None:
        prize = "Valeur du lot non précisée"
    else:
        formatted_value = (
            f"{item['value']:,.2f}"
            .replace(",", " ")
            .replace(".", ",")
        )

        prize = f"Valeur annoncée : {formatted_value} €"

    message = (
        f"🏆 **Classement des nouveaux concours : "
        f"{rank}/{total}**\n"
        f"🎁 **{item['title'][:180]}**\n"
        f"💰 {prize}\n"
        f"🌍 Pays : {item['country']}\n"
        f"🔎 Gratuité et conditions à vérifier dans le règlement\n"
        f"🔗 {item['link']}"
    )

    data = json.dumps({
        "content": message,
        "allowed_mentions": {"parse": []}
    }).encode("utf-8")

    request = urllib.request.Request(
        WEBHOOK,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "ConcoursBot/3.0"
        },
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        response.read()


# -----------------------------
# LECTURE DES SOURCES
# -----------------------------

def scan_sources():

    with open("sources.json", encoding="utf-8") as file:
        sources = json.load(file)

    if not isinstance(sources, list):
        raise ValueError("sources.json doit contenir une liste.")

    if not sources:
        print("Aucune source RSS configurée.")
        return

    candidates = []
    seen = set()

    for source in sources:

        try:
            url = source.get("url", "")

            if not url.startswith("https://"):
                print("Source ignorée : URL HTTPS invalide.")
                continue

            print(f"Lecture de la source : {source.get('name', 'Inconnue')}")

            request = urllib.request.Request(
                url,
                headers={"User-Agent": "ConcoursBot/3.0"}
            )

            with urllib.request.urlopen(request, timeout=20) as response:
                xml_data = response.read(MAX_FEED_SIZE + 1)

            if len(xml_data) > MAX_FEED_SIZE:
                raise ValueError("Flux trop volumineux.")

            root = ET.fromstring(xml_data)

            entries = [
                element for element in root.iter()
                if element.tag.split("}")[-1] in ("item", "entry")
            ]

            print(f"{len(entries)} éléments trouvés dans cette source.")

            for entry in entries[:30]:

                data = get_entry_data(entry)

                if not data:
                    continue

                title, description, link = data
                combined = title + " " + description

                if is_likely_paid(combined):
                    continue

                identifier = hashlib.sha256(
                    link.encode("utf-8")
                ).hexdigest()

                if identifier in seen:
                    continue

                with sqlite3.connect(DB_FILE) as db:
                    exists = db.execute(
                        "SELECT 1 FROM concours WHERE id = ?",
                        (identifier,)
                    ).fetchone()

                if exists:
                    continue

                seen.add(identifier)

                candidates.append({
                    "id": identifier,
                    "title": title,
                    "link": link,
                    "country": source.get("country", "International"),
                    "value": euro_value(combined)
                })

        except Exception as error:

            print(
                f"Erreur avec {source.get('name', 'source')}: {error}"
            )

    # Classement : valeurs connues en premier.
    candidates.sort(
        key=lambda item: (
            item["value"] is not None,
            item["value"] or 0
        ),
        reverse=True
    )

    selected = candidates[:MAX_RESULTS]
    total = len(selected)

    print(f"{len(candidates)} nouveaux concours trouvés.")

    if not selected:
        print("Aucun nouveau concours à publier.")
        return

    # Publication
    for index, item in enumerate(selected, start=1):

        try:
            send_discord(index, total, item)

            with sqlite3.connect(DB_FILE) as db:
                db.execute(
                    "INSERT INTO concours VALUES (?, ?, ?, ?)",
                    (
                        item["id"],
                        item["title"],
                        item["link"],
                        item["country"]
                    )
                )

            print(f"Annonce envoyée : {item['title']}")

        except Exception as error:
            print(f"Erreur d'envoi Discord : {error}")


# -----------------------------
# DEMARRAGE
# -----------------------------

if __name__ == "__main__":

    if not WEBHOOK:
        raise RuntimeError(
            "DISCORD_WEBHOOK est absent des secrets GitHub."
        )

    init_db()
    scan_sources()

    print("Recherche terminée.")
