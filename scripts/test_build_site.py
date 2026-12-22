import json
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

from build_site import build, render_episode, sitemap, public_base, SITEMAP_NS
from episode_urls import assign_slug, validate_slugs
from sync_feed import synchronize
from test_sync_feed import rss

ROOT = Path(__file__).resolve().parents[1]


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.canonicals = []
        self.meta = {}
        self.schema = None
        self.inside_schema = False
        self.schema_text = ''
        self.h1_count = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if 'href' in a:
            self.links.append(a['href'])
        if 'src' in a:
            self.links.append(a['src'])
        if tag == 'link' and a.get('rel') == 'canonical':
            self.canonicals.append(a['href'])
        if tag == 'meta':
            self.meta[a.get('name') or a.get('property')] = a.get('content')
        if tag == 'h1':
            self.h1_count += 1
        if tag == 'script' and a.get('type') == 'application/ld+json':
            self.inside_schema = True

    def handle_data(self, data):
        if self.inside_schema:
            self.schema_text += data

    def handle_endtag(self, tag):
        if tag == 'script' and self.inside_schema:
            self.inside_schema = False
            self.schema = json.loads(self.schema_text)


def parse(html):
    parser = PageParser()
    parser.feed(html)
    return parser


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.output = Path(cls.temporary.name) / 'site'
        cls.data = json.loads((ROOT / 'episodes.json').read_text(encoding='utf-8'))
        cls.config = json.loads((ROOT / 'config.json').read_text(encoding='utf-8'))
        cls.index = (ROOT / 'index.html').read_text(encoding='utf-8')
        cls.base = public_base(ROOT)
        build(ROOT, cls.output)

    def test_every_episode_has_real_page_and_canonical(self):
        episodes = self.data['episodes']
        urls = set()
        for e in episodes:
            path = self.output / 'episodios' / e['slug'] / 'index.html'
            parser = parse(path.read_text(encoding='utf-8'))
            canonical = self.base + 'episodios/' + e['slug'] + '/'
            self.assertEqual(parser.canonicals, [canonical])
            self.assertEqual(parser.meta['og:url'], canonical)
            self.assertEqual(parser.schema['url'], canonical)
            self.assertEqual(parser.schema['name'], e['title'])
            self.assertEqual(parser.schema['@type'], 'PodcastEpisode')
            self.assertEqual(parser.meta['twitter:image'], parser.meta['og:image'])
            self.assertEqual(parser.h1_count, 1)
            self.assertIn(e['ivoox'], parser.links)
            if e.get('spotify'):
                self.assertIn(e['spotify'], parser.links)
            if int(e.get('season') or 0) >= 4 and e.get('youtube'):
                self.assertIn(e['youtube'], parser.links)
            elif e.get('youtube'):
                self.assertNotIn(e['youtube'], parser.links)
            self.assertNotIn(canonical, urls)
            urls.add(canonical)
            self.assertIn('../../#archivo-de-programas', parser.links)
            self.assertIn('../../privacidad/', parser.links)
            self.assertIn('../../assets/js/common.js?v=120', parser.links)
            self.assertNotIn('../../assets/js/site.js?v=120', parser.links)
            for link in parser.links:
                parsed = urlparse(link)
                if not parsed.scheme and parsed.path:
                    target = (path.parent / parsed.path).resolve()
                    self.assertTrue(target.exists(), f'{path}: {link}')
        self.assertEqual(len(urls), len(episodes))
        self.assertEqual(len(list((self.output / 'episodios').glob('*/index.html'))), len(episodes))

    def test_sitemap_and_secret(self):
        xml = ET.parse(self.output / 'sitemap.xml')
        urls = [e.text for e in xml.findall(f'.//{{{SITEMAP_NS}}}loc')]
        self.assertEqual(len(urls), len(self.data['episodes']) + 1)
        self.assertEqual(len(urls), len(set(urls)))
        self.assertIn(self.base, urls)
        self.assertEqual(parse((self.output / 'index.html').read_text(encoding='utf-8')).schema['@type'], 'PodcastSeries')
        self.assertNotIn(self.base + 'secreto/', urls)
        self.assertIn('noindex', (self.output / 'secreto/index.html').read_text())
        self.assertIn('Sitemap: ' + self.base + 'sitemap.xml', (self.output / 'robots.txt').read_text())
        self.assertFalse((self.output / 'scripts').exists())
        self.assertFalse((self.output / '.github').exists())
        self.assertTrue((self.output / 'privacidad/index.html').is_file())
        self.assertEqual((self.output / 'episodes.json').read_bytes(), (ROOT / 'episodes.json').read_bytes())

    def test_escaped_feed_input_and_old_youtube_omitted(self):
        e = dict(self.data['episodes'][0], title='Un título </script><script>alert(1)</script>',
                 description='<img src=x onerror=alert(1)> & " texto', season=2,
                 youtube='https://youtu.be/0123456789A')
        html = render_episode(self.index, self.config, e, self.base)
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertNotIn('<img src=x onerror=alert(1)>', html)
        parser = parse(html)
        self.assertEqual(parser.schema['name'], e['title'])
        self.assertNotIn(e['youtube'], parser.links)

    def test_build_refuses_existing_destination(self):
        with self.assertRaises(ValueError):
            build(ROOT, self.output)
        with self.assertRaises(ValueError):
            build(ROOT, ROOT / 'assets' / 'would-be-recursive')

    def test_slug_collision_and_rename(self):
        used = set()
        a = {'id': 'https://www.ivoox.com/123', 'title': '6x01 - Título Épico'}
        b = {'id': 'https://www.ivoox.com/456', 'title': '6x01 Título épico'}
        self.assertEqual(assign_slug(a, used), '6x01-titulo-epico')
        self.assertEqual(assign_slug(b, used), '6x01-titulo-epico-456')
        a['title'] = 'Otra cosa'
        self.assertEqual(assign_slug(a, set()), '6x01-titulo-epico')
        self.assertEqual(len(validate_slugs([a,b], required=True)), 2)
        with self.assertRaises(ValueError):
            validate_slugs([a, dict(b, slug=a['slug'])], required=True)
        with self.assertRaises(ValueError):
            validate_slugs([dict(a,slug='../escape')], required=True)

    def test_new_rss_episode_and_rename_preserve_permanent_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'data').mkdir()
            (root / 'config.json').write_text(json.dumps(self.config))
            existing = self.data['episodes'][0]
            (root / 'episodes.json').write_text(json.dumps({'episodes': [existing], 'searchRevision': '1.0.3'}))
            new_id = '999999999'
            synchronize(root, rss((new_id, '6x04 - Próximo episodio')))
            new = next(e for e in json.loads((root / 'episodes.json').read_text())['episodes'] if e['id'].endswith(new_id))
            self.assertEqual(new['slug'], '6x04-proximo-episodio')
            synchronize(root, rss((new_id, '6x04 - Título corregido')))
            new = next(e for e in json.loads((root / 'episodes.json').read_text())['episodes'] if e['id'].endswith(new_id))
            self.assertEqual(new['title'], '6x04 - Título corregido')
            self.assertEqual(new['slug'], '6x04-proximo-episodio')
            self.assertIn(self.base + 'episodios/6x04-proximo-episodio/', sitemap(self.base, [new]).decode())


if __name__ == '__main__':
    unittest.main()
