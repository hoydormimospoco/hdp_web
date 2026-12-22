"""Allocate permanent, human-readable episode paths. Never rename an assigned slug."""
import re
import unicodedata

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def valid_slug(value):
    return isinstance(value, str) and len(value) <= 120 and bool(SLUG.fullmatch(value))


def slug_from_title(title):
    folded = unicodedata.normalize("NFKD", str(title)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", folded).strip("-")[:90].rstrip("-") or "episodio"


def assign_slug(episode, used):
    """Set only new records' slugs; resolve collisions with their immutable iVoox ID."""
    if episode.get("slug"):
        value = episode["slug"]
        if not valid_slug(value) or value in used:
            raise ValueError(f"Slug inválido o duplicado: {value!r}")
    else:
        base = slug_from_title(episode["title"])
        value = base
        if value in used:
            identifier = re.search(r"/(\d+)/?$", episode["id"])
            if not identifier:
                raise ValueError(f"ID no válido para resolver la URL: {episode['id']}")
            value = f"{base}-{identifier.group(1)}"
            if value in used:
                raise ValueError(f"Colisión de URL: {value}")
        episode["slug"] = value
    used.add(value)
    return value


def validate_slugs(episodes, *, required=False):
    used = set()
    for episode in episodes:
        value = episode.get("slug")
        if value is None and not required:
            continue
        if not valid_slug(value) or value in used:
            raise ValueError(f"URL permanente ausente, inválida o duplicada: {episode['id']} ({value!r})")
        used.add(value)
    return used
