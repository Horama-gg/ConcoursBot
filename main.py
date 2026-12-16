
import os
import re
import json
import html
import sqlite3
import hashlib
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET

from datetime import date, datetime, timedelta

WEBHOOK = os.environ.get("DISCORD_WEBHOOK")
DB_FILE = "concours.db"

MAX_RESULTS = 15
MAX_FEED_SIZE = 5 * 1024 * 1024
MIN_SCORE = 50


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
# DETECTION DU TYPE DE LOT
# -----------------------------

PRIZE_TYPES = [
    (
        "Argent",
        40,
        [
            "argent", "cash prize", "en espèces",
            "somme de", "gagner .* euros",
            "virement bancaire", "money prize"
        ]
    ),
    (
        "Ordinateur",
        40,
        [
            "ordinateur", "pc gamer", "pc portable",
            "laptop", "macbook", "ordinateur portable"
        ]
    ),
    (
        "Téléphone",
        40,
        [
            "smartphone", "iphone", "téléphone",
            "telephone", "samsung galaxy", "portable"
        ]
    ),
    (
        "Carte cadeau",
        38,
        [
            "carte cadeau", "gift card",
            "bon d'achat", "bon cadeau",
            "voucher", "chèque cadeau", "cheque cadeau"
        ]
    ),
    (
        "Tablette",
        36,
        [
            "ipad", "tablette", "tablet"
        ]
    ),
    (
        "Console",
        35,
        [
            "playstation", "ps5", "ps5",
            "xbox", "nintendo switch", "console"
        ]
    ),
    (
        "High-tech",
        32,
        [
            "télévision", "television", "tv 4k",
            "smartwatch", "montre connectée",
            "casque bluetooth", "appareil photo",
            "drone", "écran gaming", "ecran gaming"
        ]
    )
]


def detect_prize(text):
    text = text.lower()

    for category, points, keywords in PRIZE_TYPES:
        for keyword in keywords:
            if re.search(keyword, text):
                return category, points

    return None, 0


# -----------------------------
# DETECTION DES CONDITIONS
# -----------------------------

def is_likely_paid(text):
    words = [
        "paid entry",
        "purchase required",
        "achat obligatoire",
        "payant",
        "frais de participation",
        "subscription required",
        "abonnement obligatoire",
        "commande obligatoire"
    ]

    text = text.lower()
    return any(word in text for word in words)


def free_entry_score(text):
    phrases = [
        "sans obligation d'achat",
        "sans obligation d achat",
        "aucun achat requis",
        "participation gratuite",
        "jeu gratuit",
        "concours gratuit",
        "free to enter",
        "no purchase necessary",
        "no purchase required",
        "free entry"
    ]

    text = text.lower()

    if any(phrase in text for phrase in phrases):
        return 25, "Indication de gratuité trouvée"

    return 0, "Gratuité non vérifiée"


def eligibility_score(text):
    phrases = [
        "résidents français",
        "residents francais",
        "résidents de france",
        "residents de france",
        "france métropolitaine",
        "france metropolitaine",
        "ouvert aux français",
        "ouvert aux francais",
        "worldwide",
        "international",
        "all countries",
        "worldwide entry"
    ]

    text = text.lower()

    if any(phrase in text for phrase in phrases):
        return 20, "Accessibilité France/international mentionnée"

    return 0, "Pays autorisés non vérifiés"


# -----------------------------
# DETECTION DE DATE LIMITE
# -----------------------------

def detect_deadline(text):
    text = text.lower()

    labels = [
        "date limite",
        "fin du concours",
        "se termine le",
        "closes",
        "ends on",
        "deadline"
    ]

    date_patterns = [
        (r"\b(\d{4}-\d{2}-\d{2})\b", "%Y-%m-%d"),
        (r"\b(\d{2}/\d{2}/\d{4})\b", "%d/%m/%Y"),
        (r"\b(\d{2}-\d{2}-\d{4})\b", "%d-%m-%Y")
    ]

    for label in labels:
        position = text.find(label)

        if position == -1:
            continue

        section = text[position:position + 120]

        for pattern, date_format in date_patterns:
            match = re.search(pattern, section)

            if not match:
                continue

            try:
                deadline = datetime.strptime(
                    match.group(1),
                    date_format
                ).date()

                if deadline >= date.today() + timedelta(days=3):
                    return 15, deadline.strftime("%d/%m/%Y")

                return 0, deadline.strftime("%d/%m/%Y")

            except ValueError:
                continue

    return 0, None


# -----------------------------
# NOTATION SUR 100
# -----------------------------

def calculate_score(text):
    category, prize_points = detect_prize(text)

    if category is None:
        return None

    free_points, free_status = free_entry_score(text)
    eligibility_points, eligibility_status = eligibility_score(text)
    deadline_points, deadline = detect_deadline(text)

    score = (
        prize_points
        + free_points
        + eligibility_points
        + deadline_points
    )

    return {
        "score": min(score, 100),
        "category": category,
        "free_points": free_points,
        "free_status": free_status,
        "eligibility_points": eligibility_points,
        "eligibility_status": eligibility_status,
        "deadline_points": deadline_points,
        "deadline": deadline
    }


# -----------------------------
# ENVOI DISCORD
# -----------------------------

def send_discord(rank, total, item):
    value = item["value"]

    if value is None:
        prize = "Valeur du lot non précisée"
    else:
        formatted_value = (
            f"{value:,.2f}"
            .replace(",", " ")
            .replace(".", ",")
        )
        prize = f"Valeur annoncée : {formatted_value} €"

    score = item["score"]

    if score >= 80:
        level = "🔥 EXCELLENT"
    elif score >= 65:
        level = "⭐ TRÈS INTÉRESSANT"
    else:
        level = "👍 INTÉRESSANT"

    deadline_text = (
        item["deadline"]
        if item["deadline"]
        else "Non précisée"
    )

    message = (
        f"🏆 **CONCOURS INTÉRESSANT {rank}/{total}**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🎁 **{item['title'][:180]}**\n"
        f"📦 Type de lot : **{item['category']}**\n"
        f"💰 {prize}\n\n"
        f"📊 **Note : {score}/100 — {level}**\n"
        f"• Lot : {item['prize_points']}/40\n"
        f"• Gratuité : {item['free_points']}/25\n"
        f"• Accessibilité : {item['eligibility_points']}/20\n"
        f"• Date limite : {item['deadline_points']}/15\n\n"
        f"🆓 {item['free_status']}\n"
        f"🌍 {item['eligibility_status']}\n"
        f"⏳ Date limite : {deadline_text}\n"
        f"🌐 Pays de la source : {item['country']}\n\n"
        f"⚠️ Vérifie toujours le règlement officiel avant de participer.\n"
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
            "User-Agent": "ConcoursBot/4.0"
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

            print(
                f"Lecture de la source : "
                f"{source.get('name', 'Inconnue')}"
            )

            request = urllib.request.Request(
                url,
                headers={"User-Agent": "ConcoursBot/4.0"}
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

            print(f"{len(entries)} éléments trouvés.")

            for entry in entries[:30]:
                data = get_entry_data(entry)

                if not data:
                    continue

                title, description, link = data
                combined = title + " " + description

                if is_likely_paid(combined):
                    continue

                result = calculate_score(combined)

                # On ignore les lots qui ne correspondent pas
                # aux catégories recherchées.
                if result is None:
                    continue

                # On ignore les concours trop peu intéressants.
                if result["score"] < MIN_SCORE:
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
                    "value": euro_value(combined),
                    "score": result["score"],
                    "category": result["category"],
                    "prize_points": result["score"]
                    - result["free_points"]
                    - result["eligibility_points"]
                    - result["deadline_points"],
                    "free_points": result["free_points"],
                    "free_status": result["free_status"],
                    "eligibility_points": result["eligibility_points"],
                    "eligibility_status": result["eligibility_status"],
                    "deadline_points": result["deadline_points"],
                    "deadline": result["deadline"]
                })

        except Exception as error:
            print(
                f"Erreur avec {source.get('name', 'source')}: {error}"
            )

    # Meilleures notes en premier.
    candidates.sort(
        key=lambda item: (
            item["score"],
            item["value"] or 0
        ),
        reverse=True
    )

    selected = candidates[:MAX_RESULTS]
    total = len(selected)

    print(
        f"{len(candidates)} concours intéressants trouvés "
        f"(note minimale : {MIN_SCORE}/100)."
    )

    if not selected:
        print("Aucun concours assez intéressant à publier.")
        return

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

            print(
                f"Annonce envoyée : {item['title']} "
                f"({item['score']}/100)"
            )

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
