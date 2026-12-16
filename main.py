
import os
import json
import sqlite3
import hashlib
import urllib.request
import xml.etree.ElementTree as ET

WEBHOOK = os.environ["DISCORD_WEBHOOK"]
DB_FILE = "concours.db"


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


def send_discord(title, link, country):
    message = (
        f"🎁 **{title[:200]}**\n"
        f"🌍 Pays : {country}\n"
        f"🔗 {link}"
    )

    data = json.dumps({"content": message}).encode("utf-8")

    request = urllib.request.Request(
        WEBHOOK,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        response.read()


def scan_sources():
    with open("sources.json", encoding="utf-8") as file:
        sources = json.load(file)

    for source in sources:
        try:
            request = urllib.request.Request(
                source["url"],
                headers={"User-Agent": "ConcoursBot/1.0"}
            )

            with urllib.request.urlopen(request, timeout=20) as response:
                xml_data = response.read()

            root = ET.fromstring(xml_data)
            entries = root.findall(".//item")

            if not entries:
                entries = root.findall(
                    ".//{http://www.w3.org/2005/Atom}entry"
                )

            for entry in entries[:15]:
                title = entry.findtext("title", default="Concours")

                link = entry.findtext("link", default="")

                if not link:
                    link_element = entry.find(
                        "{http://www.w3.org/2005/Atom}link"
                    )
                    if link_element is not None:
                        link = link_element.get("href", "")

                if not link:
                    continue

                # Un filtre prudent : les sources doivent être
                # consacrées aux concours gratuits.
                text = (title + " " + link).lower()

                if any(word in text for word in [
                    "paid entry", "purchase required",
                    "achat obligatoire", "payant"
                ]):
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

                    send_discord(
                        title,
                        link,
                        source.get("country", "International")
                    )

                    db.execute(
                        "INSERT INTO concours VALUES (?, ?, ?, ?)",
                        (
                            identifier,
                            title,
                            link,
                            source.get("country", "International")
                        )
                    )

        except Exception as error:
            print(
                f"Erreur avec {source.get('name', 'source')}: {error}"
            )


if __name__ == "__main__":
    init_db()
    scan_sources()
    print("Recherche terminée.")
