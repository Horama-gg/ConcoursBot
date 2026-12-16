
import os
import re
import json
import html
import time
import sqlite3
import hashlib
import urllib.request
import xml.etree.ElementTree as ET

from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser


# ==================================================
# CONFIGURATION
# ==================================================

WEBHOOK = os.environ.get("DISCORD_WEBHOOK")

DB_FILE = "concours.db"
MAX_RESULTS = 15
MAX_FEED_SIZE = 5 * 1024 * 1024
MIN_SCORE = 35

USER_AGENT = "ConcoursBot/5.0 (public contest discovery)"


# ==================================================
# BASE DE DONNEES
# ==================================================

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


def already_seen(identifier):
    with sqlite3.connect(DB_FILE) as db:
        return db.execute(
            "SELECT 1 FROM concours WHERE id = ?",
            (identifier,)
        ).fetchone() is not None


def save_contest(item):
    with sqlite3.connect(DB_FILE) as db:
        db.execute(
            "INSERT OR IGNORE INTO concours VALUES (?, ?, ?, ?)",
            (
                item["id"],
                item["title"],
                item["link"],
                item["country"]
            )
        )


# ==================================================
# NETTOYAGE DU TEXTE
# ==================================================

def clean_text(value):
    value = html.unescape(value or "")
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


# ==================================================
# DETECTION DE LA VALEUR
# ==================================================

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


# ==================================================
# DETECTION DES LOTS
# ==================================================

PRIZE_TYPES = [
    (
        "Argent",
        40,
        [
            "argent",
            "cash prize",
            "en espèces",
            "somme de",
            "virement bancaire",
            "money prize"
        ]
    ),
    (
        "Ordinateur",
        40,
        [
            "ordinateur",
            "pc gamer",
            "pc portable",
            "laptop",
            "macbook",
            "ordinateur portable"
        ]
    ),
    (
        "Téléphone",
        40,
        [
            "smartphone",
            "iphone",
            "téléphone",
            "telephone",
            "samsung galaxy"
        ]
    ),
    (
        "Carte cadeau",
        38,
        [
            "carte cadeau",
            "gift card",
            "bon d'achat",
            "bon cadeau",
            "voucher",
            "chèque cadeau",
            "cheque cadeau"
        ]
    ),
    (
        "Tablette",
        36,
        [
            "ipad",
            "tablette",
            "tablet"
        ]
    ),
    (
        "Console",
        35,
        [
            "playstation",
            "ps5",
            "xbox",
            "nintendo switch",
            "console"
        ]
    ),
    (
        "High-tech",
        32,
        [
            "télévision",
            "television",
            "tv 4k",
            "smartwatch",
            "montre connectée",
            "casque bluetooth",
            "appareil photo",
            "drone",
            "écran gaming",
            "ecran gaming"
        ]
    )
]


def detect_prize(text):
    text = text.lower()

    for category, points, keywords in PRIZE_TYPES:
        for keyword in keywords:
            if re.search(re.escape(keyword), text):
                return category, points

    return None, 0


# ==================================================
# CONDITIONS DE PARTICIPATION
# ==================================================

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
        return 25, "Gratuité indiquée dans la fiche"

    return 0, "Gratuité à vérifier"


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
        return 20, "Pays autorisés mentionnés"

    return 0, "Pays autorisés à vérifier"


# ==================================================
# DATE LIMITE
# ==================================================

def detect_deadline(text):
    text = text.lower()

    labels = [
        "date limite",
        "fin du concours",
        "se termine le",
        "closes",
        "ends on",
        "deadline",
        "clôture le",
        "cloture le"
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


# ==================================================
# CLASSEMENT SUR 100
# ==================================================

def calculate_score(text):
    category, prize_points = detect_prize(text)

    if category is None:
        return None

    free_points, free_status = free_entry_score(text)

    eligibility_points, eligibility_status = (
        eligibility_score(text)
    )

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
        "prize_points": prize_points,
        "free_points": free_points,
        "free_status": free_status,
        "eligibility_points": eligibility_points,
        "eligibility_status": eligibility_status,
        "deadline_points": deadline_points,
        "deadline": deadline
    }


# ==================================================
# LECTURE RSS
# ==================================================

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


def scan_rss_source(source, candidates, seen):
    url = source.get("url", "")

    if not url.startswith("https://"):
        return

    print(f"Lecture RSS : {source.get('name', 'Inconnue')}")

    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT}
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

        if result is None or result["score"] < MIN_SCORE:
            continue

        identifier = hashlib.sha256(
            link.encode("utf-8")
        ).hexdigest()

        if identifier in seen or already_seen(identifier):
            continue

        seen.add(identifier)

        candidates.append(
            make_item(
                identifier,
                title,
                link,
                source,
                combined,
                result
            )
        )


# ==================================================
# LECTURE DES PAGES WEB
# ==================================================

class ContestPageParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.cards = []
        self.current = None
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag in ("h2", "h3", "h4"):
            self.finish_card()

            self.current = {
                "text": [],
                "links": []
            }

        if tag == "a" and self.current is not None:
            self.anchor = {
                "href": attrs.get("href", ""),
                "text": []
            }

    def handle_data(self, data):
        if self.current is not None:
            self.current["text"].append(data)

        if self.anchor is not None:
            self.anchor["text"].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            if self.current is not None:
                self.current["links"].append({
                    "href": self.anchor["href"],
                    "text": clean_text(
                        " ".join(self.anchor["text"])
                    )
                })

            self.anchor = None

    def finish_card(self):
        if self.current is not None:
            text = clean_text(
                " ".join(self.current["text"])
            )

            if text and self.current["links"]:
                self.cards.append({
                    "text": text,
                    "links": self.current["links"]
                })

        self.current = None
        self.anchor = None

    def close(self):
        super().close()
        self.finish_card()


def can_read_page(url):
    parsed = urlparse(url)

    if parsed.scheme != "https":
        return False

    robots_url = (
        f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    )

    parser = RobotFileParser()
    parser.set_url(robots_url)

    try:
        parser.read()
        return parser.can_fetch(USER_AGENT, url)

    except Exception as error:
        print(f"Vérification robots.txt impossible : {error}")
        return False


def fetch_web_page(url):
    if not can_read_page(url):
        print(f"Page ignorée : lecture non autorisée ou non vérifiable.")
        return ""

    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT}
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        content_type = response.headers.get(
            "Content-Type", ""
        )

        if "text/html" not in content_type.lower():
            return ""

        data = response.read(MAX_FEED_SIZE + 1)

    if len(data) > MAX_FEED_SIZE:
        return ""

    return data.decode("utf-8", errors="replace")


def get_contest_link(card, source_url):
    source_host = urlparse(source_url).netloc

    for link in card["links"]:
        target = urljoin(source_url, link["href"])

        if (
            urlparse(target).scheme == "https"
            and urlparse(target).netloc == source_host
        ):
            return target

    return ""


def scan_web_source(source, candidates, seen):
    url = source.get("url", "")

    if not url.startswith("https://"):
        return

    print(f"Lecture web : {source.get('name', 'Inconnue')}")

    html_data = fetch_web_page(url)

    if not html_data:
        print("Aucune page exploitable.")
        return

    parser = ContestPageParser()
    parser.feed(html_data)
    parser.close()

    print(f"{len(parser.cards)} fiches détectées.")

    for card in parser.cards:
        combined = card["text"]

        result = calculate_score(combined)

        if result is None or result["score"] < MIN_SCORE:
            continue

        link = get_contest_link(card, url)

        if not link:
            continue

        identifier = hashlib.sha256(
            link.encode("utf-8")
        ).hexdigest()

        if identifier in seen or already_seen(identifier):
            continue

        seen.add(identifier)

        candidates.append(
            make_item(
                identifier,
                combined[:180],
                link,
                source,
                combined,
                result
            )
        )


# ==================================================
# CREATION D'UNE ANNONCE
# ==================================================

def make_item(identifier, title, link, source, text, result):
    return {
        "id": identifier,
        "title": title,
        "link": link,
        "country": source.get("country", "International"),
        "value": euro_value(text),
        "score": result["score"],
        "category": result["category"],
        "prize_points": result["prize_points"],
        "free_points": result["free_points"],
        "free_status": result["free_status"],
        "eligibility_points": result["eligibility_points"],
        "eligibility_status": result["eligibility_status"],
        "deadline_points": result["deadline_points"],
        "deadline": result["deadline"]
    }


# ==================================================
# ENVOI DISCORD
# ==================================================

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
        f"🏆 **CONCOURS {rank}/{total}**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🎁 **{item['title'][:180]}**\n"
        f"📦 Type de lot : **{item['category']}**\n"
        f"💰 {prize}\n\n"
        f"📊 **Note indicative : {score}/100 — {level}**\n"
        f"• Lot : {item['prize_points']}/40\n"
        f"• Gratuité : {item['free_points']}/25\n"
        f"• Accessibilité : {item['eligibility_points']}/20\n"
        f"• Date limite : {item['deadline_points']}/15\n\n"
        f"🆓 {item['free_status']}\n"
        f"🌍 {item['eligibility_status']}\n"
        f"⏳ Date limite : {deadline_text}\n"
        f"🌐 Source : {item['country']}\n\n"
        f"⚠️ Vérifie le règlement officiel, l'âge minimum "
        f"et les pays autorisés avant toute participation.\n"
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
            "User-Agent": USER_AGENT
        },
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        response.read()


# ==================================================
# RECHERCHE GENERALE
# ==================================================

def scan_sources():
    with open("sources.json", encoding="utf-8") as file:
        sources = json.load(file)

    if not isinstance(sources, list):
        raise ValueError("sources.json doit contenir une liste.")

    candidates = []
    seen = set()

    for source in sources:
        try:
            source_type = source.get("type", "rss").lower()

            if source_type == "html":
                scan_web_source(source, candidates, seen)

            elif source_type == "rss":
                scan_rss_source(source, candidates, seen)

            else:
                print(f"Type de source inconnu : {source_type}")

            time.sleep(2)

        except Exception as error:
            print(
                f"Erreur avec {source.get('name', 'source')}: {error}"
            )

    candidates.sort(
        key=lambda item: (
            item["score"],
            item["value"] or 0
        ),
        reverse=True
    )

    selected = candidates[:MAX_RESULTS]

    print(
        f"{len(candidates)} nouveaux concours intéressants trouvés."
    )

    if not selected:
        print("Aucun nouveau concours à publier.")
        return

    for index, item in enumerate(selected, start=1):
        try:
            send_discord(index, len(selected), item)
            save_contest(item)

            print(
                f"Annonce envoyée : {item['title']} "
                f"({item['score']}/100)"
            )

            time.sleep(1)

        except Exception as error:
            print(f"Erreur d'envoi Discord : {error}")


# ==================================================
# DEMARRAGE
# ==================================================

if __name__ == "__main__":

    if not WEBHOOK:
        raise RuntimeError(
            "DISCORD_WEBHOOK est absent des secrets GitHub."
        )

    init_db()
    scan_sources()

    print("Recherche terminée.")
