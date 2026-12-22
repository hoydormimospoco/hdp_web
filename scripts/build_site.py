#!/usr/bin/env python3
"""Build the static site to an empty deployment folder; source remains untouched."""
import argparse
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import xml.etree.ElementTree as ET

from episode_urls import validate_slugs
from sync_feed import validate_catalogue

ROOT = Path(__file__).resolve().parents[1]
VERSION = '120'
SITE_NAME = 'Hoy Dormimos Poco'
PUBLIC_FILES = ('index.html', 'CNAME', 'LICENSE', 'episodes.json', 'config.json', 'assets', 'data', 'secreto')
PLATFORM_META = (
    ('ivoox', 'iVoox', 'assets/ivoox.svg', {'www.ivoox.com', 'ivoox.com'}),
    ('spotify', 'Spotify', 'assets/icons/spotify.svg', {'open.spotify.com'}),
    ('youtube', 'YouTube', 'assets/icons/youtube.svg', {'youtu.be', 'www.youtube.com', 'youtube.com'}),
)
COPY_ICON = '<svg width="17" height="17" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/></svg>'
MONTHS = ('ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sept', 'oct', 'nov', 'dic')
SITEMAP_NS = 'http://www.sitemaps.org/schemas/sitemap/0.9'
try:
    LOCAL_TIMEZONE = ZoneInfo('Europe/Madrid')
except ZoneInfoNotFoundError:
    # Windows without the IANA timezone database can still preview the site.
    LOCAL_TIMEZONE = timezone.utc


def h(value):
    return escape(str(value if value is not None else ''), quote=True)


def public_base(root):
    domain = (root / 'CNAME').read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}', domain):
        raise ValueError(f'CNAME inválido: {domain!r}')
    return 'https://' + domain + '/'


def external_url(value, hosts=None):
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        return None
    try:
        parsed = urlparse(value)
        if parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password and (hosts is None or parsed.hostname in hosts):
            return value
    except ValueError:
        pass
    return None


def episode_url(base, episode):
    return base + 'episodios/' + episode['slug'] + '/'


def safe_description(text, length=160):
    value = ' '.join(str(text or '').split())
    # Strip common boilerplate at the end for previews; body remains complete.
    value = re.split(r'Además podéis seguirnos', value, maxsplit=1, flags=re.I)[0].strip()
    if len(value) <= length:
        return value
    cut = value[:length-1].rsplit(' ', 1)[0].rstrip(' ,.;:')
    return (cut or value[:length-1]) + '…'


def jsonld(data):
    # Escape script delimiters even if the feed contains HTML or malicious strings.
    value = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    for char, escaped in (('<', '\\u003c'), ('>', '\\u003e'), ('&', '\\u0026'), ('\u2028', '\\u2028'), ('\u2029', '\\u2029')):
        value = value.replace(char, escaped)
    return '<script type="application/ld+json">' + value + '</script>'


def metadata(title, description, canonical, image, image_alt, *, kind='website'):
    fields = [
        ('name', 'description', description), ('name', 'referrer', 'no-referrer'),
        ('property', 'og:type', kind), ('property', 'og:locale', 'es_ES'),
        ('property', 'og:site_name', SITE_NAME), ('property', 'og:title', title),
        ('property', 'og:description', description), ('property', 'og:url', canonical),
        ('property', 'og:image', image), ('property', 'og:image:alt', image_alt),
        ('name', 'twitter:card', 'summary'), ('name', 'twitter:title', title),
        ('name', 'twitter:description', description), ('name', 'twitter:image', image),
        ('name', 'twitter:image:alt', image_alt),
    ]
    return (f'<title>{h(title)}</title>\n<link rel="canonical" href="{h(canonical)}">\n'
            + '\n'.join(f'<meta {key}="{h(name)}" content="{h(value)}">' for key, name, value in fields))


def shell_fragment(index, tag):
    matches = re.findall(r'<' + tag + r'\b[^>]*>.*?</' + tag + r'>', index, re.S)
    if len(matches) != 1:
        raise ValueError(f'No se encontró una única etiqueta {tag} en la portada.')
    return matches[0]


def chrome(index, config, prefix):
    header = shell_fragment(index, 'header')
    footer = shell_fragment(index, 'footer')
    header = re.sub(r'href="#([a-z-]+)"', lambda m: f'href="{prefix}{"" if m.group(1)=="inicio" else "#"+m.group(1)}"', header)
    header = header.replace('src="assets/', f'src="{prefix}assets/')
    footer = footer.replace('href="privacidad/"', f'href="{prefix}privacidad/"')
    socials = []
    for name, icon in (('X', 'x'), ('Bluesky', 'bluesky')):
        url = external_url(config.get('social', {}).get(name))
        if url:
            socials.append(f'<a class="footer-social-icon" href="{h(url)}" target="_blank" rel="noopener noreferrer" aria-label="Seguir HdP en {h(name)}" title="{h(name)}"><img src="{prefix}assets/icons/{icon}.svg" alt=""></a>')
    token = '<div class="footer-social-compact" id="social-links"></div>'
    if token not in footer:
        raise ValueError('No se encontró el bloque de redes del pie.')
    footer = footer.replace(token, f'<div class="footer-social-compact" id="social-links">{"".join(socials)}</div>')
    return header, footer


def document(index, config, prefix, head, body):
    header, footer = chrome(index, config, prefix)
    return f'''<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="theme-color" content="#faf9f7">
{head}
<link rel="icon" href="{prefix}assets/logo-hdp.jpg"><link rel="stylesheet" href="{prefix}assets/css/site.css?v={VERSION}"></head><body>
{header}
<main class="wrap episode-main">{body}</main>
{footer}
<script src="{prefix}assets/js/common.js?v={VERSION}"></script></body></html>\n'''


def platform_list(episode):
    result = []
    for field, name, icon, allowed in PLATFORM_META:
        if field == 'youtube' and int(episode.get('season') or 0) < 4:
            continue
        link = external_url(episode.get(field), allowed)
        if link:
            result.append((name, icon, link))
    return result


def effective_categories(episode, config):
    cats = config.get('categoryOverrides', {}).get(episode['id']) or episode.get('categories') or [episode.get('category') or 'Otros']
    return cats if isinstance(cats, list) else [cats]


def render_episode(index, config, episode, base):
    prefix = '../../'
    canonical = episode_url(base, episode)
    title = episode['title']
    description = safe_description(episode.get('description')) or f'Escucha {title}, un episodio del podcast Hoy Dormimos Poco.'
    cover = external_url(episode.get('image'))
    # Feed fallbacks are always the site's own logo; never create arbitrary paths.
    image = cover or base + 'assets/logo-hdp.jpg'
    cover_src = cover or prefix + 'assets/logo-hdp.jpg'
    page_title = f'{title} | HdP'
    head = metadata(page_title, description, canonical, image, 'Portada de ' + title, kind='article')
    platforms = platform_list(episode)
    categories = effective_categories(episode, config)
    published = datetime.fromisoformat(episode['date']).astimezone(LOCAL_TIMEZONE)
    schema = {'@context': 'https://schema.org', '@type': 'PodcastEpisode',
              'name': title, 'url': canonical, 'description': description,
              'image': image, 'datePublished': episode['date'], 'inLanguage': 'es',
              'partOfSeries': {'@type': 'PodcastSeries', 'name': SITE_NAME, 'url': base},
              'genre': categories, 'sameAs': [url for _, _, url in platforms]}
    match = re.match(r'^\s*\d+\s*[xX×]\s*(\d+)', title)
    if match:
        schema['episodeNumber'] = int(match.group(1))
    if episode.get('season'):
        schema['partOfSeason'] = {'@type': 'PodcastSeason', 'seasonNumber': int(episode['season']), 'partOfSeries': {'@type': 'PodcastSeries', 'name': SITE_NAME, 'url': base}}
    head += '\n' + jsonld(schema)
    date = f'{published.day} {MONTHS[published.month-1]} {published.year}'
    meta = ' · '.join(str(part) for part in (f"Temporada {episode['season']}" if episode.get('season') else None, episode.get('programType'), f"Sección: {episode['historicalSection']}" if episode.get('historicalSection') else None, date) if part)
    tags = ''.join(f'<span class="pill" data-category="{h(cat)}">{h(cat)}</span>' for cat in categories)
    links = ''.join(f'<a class="platform-link" href="{h(url)}" target="_blank" rel="noopener noreferrer" aria-label="Escuchar este episodio en {h(name)}"><img src="{prefix}{icon}" alt=""><span>{h(name)}</span></a>' for name, icon, url in platforms)
    listen = f'<div class="detail-listen"><h3>Escúchanos en</h3><div class="platform-grid">{links}</div></div>' if links else ''
    body = f'''<a class="episode-back" href="{prefix}#archivo-de-programas">Volver al archivo de programas</a>
<article class="episode-page"><div class="episode-head"><img class="episode-cover" src="{h(cover_src)}" alt="Portada de {h(title)}" width="235" height="235" referrerpolicy="no-referrer"><div class="episode-info"><div class="eyebrow">EPISODIO DE HDP</div><div class="episode-title-row"><h1>{h(title)}</h1><button class="episode-share" type="button" data-copy-url="{h(canonical)}">{COPY_ICON}<span class="copy-label" aria-live="polite">Copiar enlace</span></button></div><span class="meta">{h(meta)}</span><div class="episode-tags">{tags}</div>{listen}</div></div>
<div class="episode-description"><h2>Sobre el episodio</h2><p>{h(episode.get('description'))}</p></div></article>'''
    return document(index, config, prefix, head, body)


def sitemap(base, episodes):
    ET.register_namespace('', SITEMAP_NS)
    q = lambda name: '{' + SITEMAP_NS + '}' + name
    root = ET.Element(q('urlset'))
    for url in [base] + [episode_url(base, e) for e in episodes]:
        child = ET.SubElement(root, q('url'))
        ET.SubElement(child, q('loc')).text = url
    # Do not claim a lastmod date we cannot know for editorial changes.
    ET.indent(root, space='  ')
    return ET.tostring(root, encoding='utf-8', xml_declaration=True) + b'\n'


def build(root, output):
    root, output = root.resolve(), output.resolve()
    if output == root or any(output == root / name or root / name in output.parents for name in PUBLIC_FILES):
        raise ValueError('El destino no puede sustituir el código o los archivos de origen.')
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError('El destino del despliegue debe ser una carpeta nueva o vacía.')
    catalogue = json.loads((root / 'episodes.json').read_text(encoding='utf-8'))
    validate_catalogue(catalogue)
    episodes = catalogue['episodes']
    validate_slugs(episodes, required=True)
    config = json.loads((root / 'config.json').read_text(encoding='utf-8'))
    base = public_base(root)
    index = (root / 'index.html').read_text(encoding='utf-8')
    if f'rel="canonical" href="{base}"' not in index:
        raise ValueError('El dominio de CNAME y la URL canónica de la portada no coinciden.')
    pages = [(e['slug'], render_episode(index, config, e, base)) for e in episodes]
    privacy_text = (root / 'scripts/privacy_body.html').read_text(encoding='utf-8')
    privacy = document(index, config, '../', metadata('Privacidad | HdP', 'Información sobre privacidad de Hoy Dormimos Poco.', base + 'privacidad/', base + 'assets/logo-hdp.jpg', 'Logo de Hoy Dormimos Poco'), '<a class="episode-back" href="../">Volver al inicio</a>' + privacy_text)
    output.mkdir(parents=True, exist_ok=True)
    for name in PUBLIC_FILES:
        src = root / name
        if src.is_dir():
            shutil.copytree(src, output / name)
        else:
            shutil.copy2(src, output / name)
    series_schema = {'@context': 'https://schema.org', '@type': 'PodcastSeries',
                     'name': SITE_NAME, 'url': base, 'inLanguage': 'es',
                     'description': 'Podcast de cómic, cine, series y videojuegos.',
                     'image': base + 'assets/logo-hdp.jpg',
                     'genre': ['Cómic', 'Cine', 'Series', 'Videojuegos'],
                     'sameAs': [url for value in config.get('platforms', {}).values() if (url := external_url(value))]}
    # Add structured data only to the deployment artifact; the editable cover
    # page remains the source of the shared header and footer.
    (output / 'index.html').write_text(index.replace('</head>', jsonld(series_schema) + '</head>', 1), encoding='utf-8')
    for slug, page in pages:
        path = output / 'episodios' / slug
        path.mkdir(parents=True, exist_ok=False)
        (path / 'index.html').write_text(page, encoding='utf-8')
    (output / 'privacidad').mkdir()
    (output / 'privacidad/index.html').write_text(privacy, encoding='utf-8')
    (output / 'sitemap.xml').write_bytes(sitemap(base, episodes))
    (output / 'robots.txt').write_text(f'User-agent: *\nAllow: /\nSitemap: {base}sitemap.xml\n', encoding='utf-8')
    (output / '.nojekyll').touch()
    print(f'{len(episodes)} páginas de episodios, portada, privacidad, sitemap y robots generados en {output}.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    build(args.root, args.output)


if __name__ == '__main__':
    main()
