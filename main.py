
import os
import json
import sqlite3
import hashlib
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET

WEBHOOK = os.environ.get("DISCORD_WEBHOOK")
DB_FILE = "concours.db"
MAX_FEED_SIZE = 5 * 1024 * 1024
ATOM = "{http://www.w3.org/2005/Atom}"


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


def load_sources():
    with open("sources.json", encoding="utf-8") as file:
        sources = json.load(file)

    if not isinstance(sources, list):
        raise ValueError("sources.json doit contenir une liste.")

    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("Chaque source doit être un objet JSON.")

        url = source.get("url", "")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError("Chaque source doit avoir une URL HTTPS.")

    return sources


def send_discord(title, link, country):
    message = (
        f"🎁 **{title[:200]}**\n"
        f"🌍 Pays : {country[:100]}\n"
        f"🔎 Statut : gratuité à vérifier dans le règlement\n"
        f"🔗 {link}"
    )

    data = json.dumps({"content": message}).encode("utf-8")

    request = urllib.request.Request(
        WEBHOOK,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "ConcoursBot/2.0"
        },
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        response.read()


def get_feed_entries(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "ConcoursBot/2.0"}
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        xml_data = response.read(MAX_FEED_SIZE + 1)

    if len(xml_data) > MAX_FEED_SIZE:
        raise ValueError("Flux trop volumineux.")

    root = ET.fromstring(xml_data)

    # RSS
    entries = root.findall(".//item")

    # Atom
    if not entries:
        entries = root.findall(f".//{ATOM}entry")

    return entries


def extract_entry(entry):
    title = (
        entry.findtext("title")
        or entry.findtext(f"{ATOM}title")
        or "Concours sans titre"
    )

    link = entry.findtext("link", default="").strip()

    if not link:
        link_element = entry.find(f"{ATOM}link")
        if link_element is not None:
            link = link_element.get("href", "").strip()

    if not link.startswith("https://"):
        return None, None

    return title.strip(), link


def is_likely_paid(title, link):
    text = (title + " " + link).lower()

    forbidden_words = [
        "paid entry",
        "purchase required",
        "achat obligatoire",
        "payant",
        "frais de participation",
        "subscription required"
    ]

    return any(word in text for word in forbidden_words)


def scan_sources():
    sources = load_sources()

    if not sources:
        print("Aucune source RSS configurée.")
        return

    for source in sources:
        name = source.get("name", "Source inconnue")
        country = source.get("country", "International")

        try:
            entries = get_feed_entries(source["url"])

            for entry in entries[:15]:
                title, link = extract_entry(entry)

                if not title or not link:
                    continue

                if is_likely_paid(title, link):
                    print(f"Concours ignoré : {title}")
                    continue

                identifier = hashlib.sha256(
                    link.encode("utf-8")
                ).hexdigest()

                with sqlite3.connect(DB_FILE) as db:
                    exists = db.execute(
                        "SELECT 1 FROM concours WHERE id = ?",
                        (identifier,)
                    ).fetchone()

                    if exists:
                        continue

                    send_discord(title, link, country)

                    db.execute(
                        "INSERT INTO concours VALUES (?, ?, ?, ?)",
                        (identifier, title, link, country)
                    )

                print(f"Nouveau concours signalé : {title}")

        except Exception as error:
            print(f"Erreur avec {name} : {error}")


if __name__ == "__main__":
    if not WEBHOOK:
        raise RuntimeError(
            "La variable DISCORD_WEBHOOK est absente."
        )

    init_db()
    scan_sources()
    print("Recherche terminée.")
