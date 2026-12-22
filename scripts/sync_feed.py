#!/usr/bin/env python3
"""Import new iVoox episodes without rewriting the curated catalogue."""
import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from episode_urls import assign_slug, validate_slugs

FEED_URL = "https://feeds.ivoox.com/feed_fg_f11530283_filtro_1.xml"
PODCAST_ID = "11530283"
SPOTIFY_SHOW = "https://open.spotify.com/show/2UxggItJ39KHwQRCY6PCFi"
YOUTUBE_CHANNEL = "UCNyU8sVem4O3_-ppPJcdJig"
YOUTUBE_FEED = "https://www.youtube.com/feeds/videos.xml?channel_id=" + YOUTUBE_CHANNEL
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
ROOT = Path(__file__).resolve().parents[1]
MEDIA = [
    ("Cómic", r"\b(?:comics?|manga)\b"),
    ("Cine", r"\b(?:cine|peliculas?|films?)\b"),
    ("Series", r"\b(?:series?|anime)\b"),
    ("Videojuegos", r"\b(?:videojuegos?|gaming)\b"),
    ("Libros", r"\b(?:libros?|novelas?)\b"),
]


def normalized(value):
    return "".join(c for c in unicodedata.normalize("NFD", value.lower())
                   if not unicodedata.combining(c))


# Editorial decisions for the remaining programmes of season 6. These are
# title aliases, not matches to mentions inside unrelated RSS descriptions.
PLANNED_WORKS = (
    (r"\bthe bear\b", ("Series",), ("The Bear",)),
    (r"\bzelda\b", ("Videojuegos",), ("Zelda", "The Legend of Zelda", "La leyenda de Zelda")),
    (r"\bjo\s*jo(?:s|\s+s)?\s+bizarre\s+adventures?\b", ("Cómic", "Series"), ("JoJo", "JoJo's Bizarre Adventure", "Jojos Bizarre Adventure", "manga", "anime")),
    (r"\banimal man\b", ("Cómic",), ("Animal Man",)),
    (r"\b(?:hot fuzz|arma fatal)\b", ("Cine",), ("Hot Fuzz", "Arma fatal")),
)


def planned_work(title, season):
    """Apply known editorial decisions only to the current programme format."""
    if season is not None and season < 4:
        return None
    key = title_key(title)
    # JoJo may appear as a short title, but never confuse it with Jojo Rabbit.
    short = re.sub(r"^\s*\d+\s*x\s*\d+\s*", "", key).strip()
    for pattern, categories, keywords in PLANNED_WORKS:
        if re.search(pattern, key) or ("JoJo" in keywords and short in {"jojo", "jojos", "jojo s"}):
            return list(categories), list(keywords)
    return None


def short_editorial_title(title, season):
    """Recognise short Panini planning titles without confusing Marvel/DC works."""
    if season != 6:
        return False
    key = re.sub(r"^\s*(?:hdp\s+(?:special\s+)?)?\d+\s*x\s*\d+\s*[-–—:.,]*\s*", "", normalized(title))
    words = set(re.findall(r"[a-z0-9]+", key))
    qualifiers = {"marvel", "dc", "plan", "planes", "catalogo", "catalogos", "avance"}
    allowed = qualifiers | {"panini", "comic", "comics", "y", "e", "de", "del", "para", "el", "la", "los", "las", "editorial", "editoriales", "hdp", "special", "especial"}
    years = {w for w in words if re.fullmatch(r"20\d{2}", w)}
    return "panini" in words and bool(words & qualifiers or years) and words <= allowed | years


def classify(title, season):
    """Only apply rules that the podcast's current format supports."""
    s = normalized(title)
    categories = [name for name, pattern in MEDIA if re.search(pattern, s)]
    if re.search(r"\b(?:plan(?:es)? editorial(?:es)?|catalogos? editorial(?:es)?)\b", s) or short_editorial_title(title, season):
        return ["Cómic"], "Plan editorial", False
    if re.search(r"\b(?:lo mejor(?: y lo peor)? (?:de(?:l)? )?(?:20\d{2}|ano)\b|pulsiones anuales)", s):
        return categories or ["Cómic", "Cine", "Series", "Videojuegos"], "Lo mejor del año", False
    if re.search(r"\b(?:billy de 40|recordmendaciones|macedonia de legumbres)\b", s):
        return ["Otros"], "Magazine", False
    if re.search(r"\b(?:tu vicio a juicio|entrevista)\b", s):
        return ["Otros"], "Entrevistas", False
    known = planned_work(title, season)
    if known is not None:
        return known[0], "Monográficos", False
    # iVoox doesn't carry our custom categories. Do not guess from mentions in
    # descriptions: mark uncertain episodes for a later editorial review.
    return categories or ["Otros"], "Monográficos" if season is not None and season >= 4 else "Tertulias", True


def https_url(s, allowed_hosts=None):
    if not s:
        return False
    p = urlparse(s)
    return p.scheme == "https" and bool(p.hostname) and (
        allowed_hosts is None or p.hostname in allowed_hosts
    )


def parse_item(item, channel_image):
    link = (item.findtext("link") or "").strip()
    match = re.search(r"_rf_(\d+)_\d+\.html(?:$|[?#])", link)
    if not match or not https_url(link, {"www.ivoox.com", "ivoox.com"}):
        raise ValueError(f"Enlace de episodio iVoox no válido: {link!r}")
    identifier = "https://www.ivoox.com/" + match.group(1)
    guid = (item.findtext("guid") or "").strip()
    # Existing catalogue uses the canonical numeric iVoox GUID. Check any
    # numeric GUID in the feed against the link before trusting its identity.
    guid_match = re.fullmatch(r"https?://(?:www\.)?ivoox\.com/(\d+)/?", guid)
    if guid_match and guid_match.group(1) != match.group(1):
        raise ValueError(f"GUID y enlace no coinciden: {guid!r}")
    title = unescape((item.findtext("title") or "").strip())
    if not title:
        raise ValueError(f"Episodio sin título: {identifier}")
    date = parsedate_to_datetime(item.findtext("pubDate") or "")
    if date.tzinfo is None:
        raise ValueError(f"Fecha sin zona horaria: {identifier}")
    season_raw = (item.findtext(ITUNES + "season") or "").strip()
    title_season = re.match(r"^\s*(\d+)\s*[xX×]\s*\d+", title)
    season = int(season_raw) if season_raw.isdigit() and int(season_raw) > 0 else (
        int(title_season.group(1)) if title_season else None
    )
    duration = (item.findtext(ITUNES + "duration") or "").strip()
    if duration.isdigit():
        seconds = int(duration)
        duration = f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
    image_tag = item.find(ITUNES + "image")
    image = image_tag.get("href", "") if image_tag is not None else ""
    if not https_url(image):
        image = channel_image if https_url(channel_image) else "assets/logo-hdp.jpg"
    categories, program_type, review = classify(title, season)
    known = planned_work(title, season) if program_type == "Monográficos" and not review else None
    episode = {
        "id": identifier,
        "title": title,
        "description": unescape((item.findtext("description") or "").strip()),
        "date": date.astimezone(timezone.utc).isoformat(),
        "season": season,
        "duration": duration,
        "image": image,
        "categories": categories,
        "category": categories[0],
        "ivoox": link,
        "spotify": None,
        "youtube": None,
        "historicalSection": None,
        "programType": program_type,
        "searchKeywords": known[1] if known else [],
        "importedFromFeed": True,
    }
    if review:
        episode["classificationPending"] = True
    return episode


def parse_feed(raw):
    channel = ET.fromstring(raw).find("channel")
    if channel is None or not re.search(r"_sq_f" + PODCAST_ID + r"_\d+\.html",
                                        channel.findtext("link") or ""):
        raise ValueError("El RSS no corresponde a Hoy Dormimos Poco.")
    items = channel.findall("item")
    if not items:
        raise ValueError("El RSS no contiene episodios.")
    unique = {}
    for item in items:
        episode = parse_item(item, channel.findtext("image/url") or "")
        if episode["id"] in unique:
            if unique[episode["id"]] != episode:
                raise ValueError(f"GUID repetido con datos contradictorios: {episode['id']}")
            continue
        unique[episode["id"]] = episode
    return list(unique.values())


def fetch(url, accept):
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; HoyDormimosPoco-FeedSync/1.0; +https://www.hoydormimospoco.com/)",
        "Accept": accept,
    })
    with urlopen(request, timeout=30) as response:
        raw = response.read(10_000_001)
    if len(raw) > 10_000_000:
        raise ValueError("Respuesta demasiado grande.")
    return raw


def fetch_feed():
    return fetch(FEED_URL, "application/rss+xml, application/xml, text/xml")


def title_key(title):
    return re.sub(r"[^a-z0-9]+", " ", normalized(title)).strip()


class SpotifyEpisodes(HTMLParser):
    """Public show page: only links visibly labelled with the episode title."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.link = None
        self.parts = []
        self.matches = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        match = re.fullmatch(r"(?:https://open\.spotify\.com)?/episode/([A-Za-z0-9]{22})(?:\?[^#]*)?", href)
        self.link = "https://open.spotify.com/episode/" + match.group(1) if match else None
        self.parts = []

    def handle_data(self, data):
        if self.link:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.link:
            key = title_key(" ".join(self.parts))
            if key:
                self.matches.setdefault(key, set()).add(self.link)
            self.link = None


def spotify_links(raw):
    parser = SpotifyEpisodes()
    parser.feed(raw.decode("utf-8"))
    return parser.matches


def youtube_links(raw):
    atom = "{http://www.w3.org/2005/Atom}"
    yt = "{http://www.youtube.com/xml/schemas/2015}"
    tree = ET.fromstring(raw)
    if tree.findtext(atom + "title") != "Hoy Dormimos Poco":
        raise ValueError("Canal de YouTube inesperado.")
    matches = {}
    for entry in tree.findall(atom + "entry"):
        if entry.findtext(yt + "channelId") != YOUTUBE_CHANNEL:
            continue
        vid = entry.findtext(yt + "videoId") or ""
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            key = title_key(entry.findtext(atom + "title") or "")
            if key:
                matches.setdefault(key, set()).add("https://youtu.be/" + vid)
    return matches


def enrich_links(episodes, *, spotify_page=None, youtube_feed=None, online=False):
    """Best-effort matching: only new imported records and only unique titles."""
    count = 0
    for field, url, accept, source, parser in (
        ("spotify", SPOTIFY_SHOW, "text/html", spotify_page, spotify_links),
        ("youtube", YOUTUBE_FEED, "application/atom+xml, application/xml", youtube_feed, youtube_links),
    ):
        pending = [e for e in episodes if e.get("importedFromFeed") and not e.get(field)
                   and (field != "youtube" or (e.get("season") or 0) >= 4)]
        if not pending or (source is None and not online):
            continue
        try:
            matches = parser(source if source is not None else fetch(url, accept))
        except Exception as exc:
            print(f"::warning::{field}: no se pudieron comprobar los enlaces: {exc}")
            continue
        used = {e[field] for e in episodes if e.get(field)}
        for e in pending:
            key = title_key(e["title"])
            urls = matches.get(key, set())
            # No fuzzy matching, duplicate titles, or duplicate URLs.
            if len(urls) != 1 or sum(title_key(other["title"]) == key for other in episodes) != 1:
                continue
            link = next(iter(urls))
            if link in used:
                continue
            e[field] = link
            used.add(link)
            count += 1
            print(f"Enlace verificado en {field}: {e['title']} — {link}")
    return count


def validate_catalogue(data):
    episodes = data.get("episodes")
    if not isinstance(episodes, list) or not episodes or data.get("searchRevision") != "1.0.3":
        raise ValueError("El catálogo no es compatible con la versión de búsqueda actual.")
    seen = set()
    for episode in episodes:
        identifier = episode.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in seen:
            raise ValueError(f"Identificador existente inválido o duplicado: {identifier!r}")
        seen.add(identifier)
        date = datetime.fromisoformat(episode["date"])
        if date.tzinfo is None:
            raise ValueError(f"Fecha existente sin zona horaria: {identifier}")
    validate_slugs(episodes)
    return seen


def write_if_changed(path, content):
    if path.exists() and path.read_bytes() == content:
        return False
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)
    return True


def synchronize(root, raw=None, *, spotify_page=None, youtube_feed=None, online=False):
    catalogue_path = root / "episodes.json"
    backup_path = root / "data" / "catalogo-local.js"
    data = json.loads(catalogue_path.read_text(encoding="utf-8"))
    config = json.loads((root / "config.json").read_text(encoding="utf-8"))
    seen = validate_catalogue(data)
    additions = []
    refreshed = 0
    if raw is not None:
        incoming = {episode["id"]: episode for episode in parse_feed(raw)}
        additions = [episode for episode in incoming.values() if episode["id"] not in seen]
        used_slugs = validate_slugs(data["episodes"])
        for episode in additions:
            assign_slug(episode, used_slugs)
        # Only feed-managed metadata may be refreshed on subsequent imports.
        # Editorial categories, keywords, verified links and legacy records
        # remain untouched, even if a description changes upstream.
        for episode in data["episodes"]:
            source = incoming.get(episode["id"])
            if not episode.get("importedFromFeed") or source is None:
                continue
            fields = ("title", "description", "date", "duration", "image", "ivoox")
            changed = {key: source[key] for key in fields if episode.get(key) != source[key]}
            if changed:
                episode.update(changed)
                refreshed += 1
    if additions or refreshed:
        data["episodes"] = sorted(data["episodes"] + additions,
                                  key=lambda e: datetime.fromisoformat(e["date"]), reverse=True)
        data["source"] = FEED_URL
        validate_catalogue(data)
    links_added = enrich_links(data["episodes"], spotify_page=spotify_page,
                               youtube_feed=youtube_feed, online=online)
    if additions or refreshed or links_added:
        data["updated"] = datetime.now(timezone.utc).isoformat()
    # Calculate both outputs before writing. Retain all curated records,
    # including their manually verified links, keywords and classification.
    backup = ("window.HDP_LOCAL_DATA = " +
              json.dumps({"episodes": data, "config": config}, ensure_ascii=False,
                         separators=(",", ":")) + ";\n").encode("utf-8")
    if additions or refreshed or links_added:
        catalogue = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        write_if_changed(catalogue_path, catalogue)
    write_if_changed(backup_path, backup)
    for episode in additions:
        print(f"Nuevo: {episode['title']} ({episode['id']})")
        if episode.get("classificationPending"):
            print(f"::warning::Clasificación provisional: {episode['title']}")
    print(f"{len(additions)} nuevos, {refreshed} actualizados, {links_added} enlaces añadidos; {len(data['episodes'])} programas en el catálogo.")
    return additions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--feed", type=Path, help="Usar una copia local del RSS (pruebas).")
    source.add_argument("--local-only", action="store_true", help="Regenerar respaldo sin consultar iVoox.")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--spotify-page", type=Path, help="Página de Spotify guardada para pruebas.")
    parser.add_argument("--youtube-feed", type=Path, help="RSS de YouTube guardado para pruebas.")
    args = parser.parse_args()
    try:
        raw = None if args.local_only else args.feed.read_bytes() if args.feed else fetch_feed()
        synchronize(args.root.resolve(), raw,
                    spotify_page=args.spotify_page.read_bytes() if args.spotify_page else None,
                    youtube_feed=args.youtube_feed.read_bytes() if args.youtube_feed else None,
                    online=not args.local_only and args.feed is None)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
