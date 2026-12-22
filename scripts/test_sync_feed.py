import json
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET

from sync_feed import ITUNES, synchronize, YOUTUBE_CHANNEL, classify


def rss(*records):
    channel = ET.SubElement(root := ET.Element("rss"), "channel")
    ET.SubElement(channel, "link").text = "https://www.ivoox.com/podcast-hoy-dormimos-poco_sq_f11530283_1.html"
    for number, title in records:
        item = ET.SubElement(channel, "item")
        for key, value in {
            "guid": f"https://www.ivoox.com/{number}",
            "link": f"https://www.ivoox.com/episode-audios-mp3_rf_{number}_1.html",
            "title": title, "description": "Descripción.",
            "pubDate": "Tue, 22 Dec 2026 08:30:00 +0200",
            ITUNES + "season": "6", ITUNES + "duration": "3600",
        }.items():
            ET.SubElement(item, key).text = value
        ET.SubElement(item, ITUNES + "image", {"href": "https://static-1.ivoox.com/cover.jpg"})
    return ET.tostring(root, encoding="utf-8")


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "data").mkdir()
        self.old = {"id": "https://www.ivoox.com/123", "title": "6x01 Anterior",
                    "date": "2026-09-10T00:00:00+00:00", "categories": ["Cine"],
                    "spotify": "https://open.spotify.com/episode/old",
                    "programType": "Monográficos", "searchKeywords": ["manual"]}
        self.initial = {"updated": "2026-11-23T00:00:00+00:00", "source": "initial",
                        "episodes": [self.old], "searchRevision": "1.0.3"}
        self.catalogue = self.root / "episodes.json"
        self.catalogue.write_text(json.dumps(self.initial), encoding="utf-8")
        (self.root / "config.json").write_text('{"categoryOverrides":{}}', encoding="utf-8")
        self.feed = rss((123, "Título antiguo cambiado en RSS"), (456, "6x03 - Lo Mejor De 2026"))
        self.backup = self.root / "data/catalogo-local.js"

    def data(self):
        return json.loads(self.catalogue.read_text(encoding="utf-8"))

    def test_import_preserves_legacy_and_is_idempotent(self):
        synchronize(self.root, self.feed)
        data = self.data()
        new = data["episodes"][0]
        self.assertEqual(data["episodes"][1], self.old)
        self.assertEqual(new["id"], "https://www.ivoox.com/456")
        self.assertEqual(new["duration"], "01:00:00")
        self.assertEqual(new["programType"], "Lo mejor del año")
        self.assertEqual(set(new["categories"]), {"Cómic", "Cine", "Series", "Videojuegos"})
        self.assertEqual(new["date"], "2026-12-22T06:30:00+00:00")
        self.assertEqual(data, json.loads(self.backup.read_text().removeprefix(
            "window.HDP_LOCAL_DATA = ").removesuffix(";\n"))["episodes"])
        before = (self.catalogue.read_bytes(), self.backup.read_bytes())
        synchronize(self.root, self.feed)
        self.assertEqual(before, (self.catalogue.read_bytes(), self.backup.read_bytes()))

    def test_late_links_only_for_imported_records(self):
        synchronize(self.root, self.feed)
        spotify = b'<a href="/episode/2uIbMa2p6W0xQ3gQ11KisM"><h4>6x03 - Lo Mejor De 2026</h4></a>'
        youtube = f"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
        <title>Hoy Dormimos Poco</title><entry><yt:channelId>{YOUTUBE_CHANNEL}</yt:channelId>
        <yt:videoId>0123456789A</yt:videoId><title>6x03 Lo Mejor De 2026</title></entry></feed>""".encode()
        synchronize(self.root, self.feed, spotify_page=spotify, youtube_feed=youtube)
        result = self.data()["episodes"]
        self.assertEqual(result[0]["spotify"], "https://open.spotify.com/episode/2uIbMa2p6W0xQ3gQ11KisM")
        self.assertEqual(result[0]["youtube"], "https://youtu.be/0123456789A")
        self.assertEqual(result[1], self.old)

    def test_refresh_only_feed_owned_fields(self):
        synchronize(self.root, self.feed)
        data = self.data()
        data["episodes"][0]["searchKeywords"] = ["manual"]
        data["episodes"][0]["categories"] = ["Cine"]
        self.catalogue.write_text(json.dumps(data), encoding="utf-8")
        synchronize(self.root, rss((123, "Cambio legado"), (456, "6x03 Título corregido")))
        result = self.data()["episodes"]
        self.assertEqual(result[0]["title"], "6x03 Título corregido")
        self.assertEqual(result[0]["searchKeywords"], ["manual"])
        self.assertEqual(result[0]["categories"], ["Cine"])
        self.assertEqual(result[1], self.old)

    def test_partial_feed_never_deletes_records(self):
        synchronize(self.root, rss((456, "6x03 - Lo Mejor De 2026")))
        self.assertEqual(self.data()["episodes"][1], self.old)

    def test_invalid_feed_does_not_change_files(self):
        synchronize(self.root, None)
        before = (self.catalogue.read_bytes(), self.backup.read_bytes())
        for raw in (b"<broken", b"<rss><channel/></rss>", rss(),
                    rss((456, "x"), (456, "y"))):
            with self.assertRaises((ValueError, ET.ParseError)):
                synchronize(self.root, raw)
            self.assertEqual(before, (self.catalogue.read_bytes(), self.backup.read_bytes()))

    def test_ambiguous_platform_match_ignored(self):
        spotify = b'<a href="/episode/2uIbMa2p6W0xQ3gQ11KisM">6x03 - Lo Mejor De 2026</a><a href="/episode/2uIbMa2p6W0xQ3gQ11KisN">6x03 - Lo Mejor De 2026</a>'
        synchronize(self.root, self.feed, spotify_page=spotify)
        self.assertIsNone(self.data()["episodes"][0]["spotify"])

    def test_classification_is_conservative(self):
        self.assertEqual(classify("6x04 Plan Editorial Panini 2027", 6), (["Cómic"], "Plan editorial", False))
        self.assertEqual(classify("6x04 Algo desconocido", 6), (["Otros"], "Monográficos", True))
        self.assertEqual(classify("6x04 Lo mejor de Star Wars", 6)[1], "Monográficos")


    def test_planned_season_classification(self):
        examples = (
            ("6x04 Plan Editorial Panini 2027 - Marvel y DC", ["Cómic"], "Plan editorial"),
            ("6x04 Panini Marvel DC", ["Cómic"], "Plan editorial"),
            ("6x04 - Panini DC 2027", ["Cómic"], "Plan editorial"),
            ("6x05 - The Bear (temporadas 1-4)", ["Series"], "Monográficos"),
            ("6x06 Especial The Legend of Zelda", ["Videojuegos"], "Monográficos"),
            ("6x06 - La leyenda de Zelda", ["Videojuegos"], "Monográficos"),
            ("6x07 JoJo's Bizarre Adventure", ["Cómic", "Series"], "Monográficos"),
            ("6x07 JoJo’s Bizarre Adventure", ["Cómic", "Series"], "Monográficos"),
            ("6x07 JOJOS BIZARRE ADVENTURE", ["Cómic", "Series"], "Monográficos"),
            ("6x07 JoJo's", ["Cómic", "Series"], "Monográficos"),
            ("6x08 Animal Man de Grant Morrison", ["Cómic"], "Monográficos"),
            ("6x09 Hot Fuzz", ["Cine"], "Monográficos"),
            ("6x09 - Arma fatal", ["Cine"], "Monográficos"),
            ("6x09 Hot Fuzz - Arma fatal", ["Cine"], "Monográficos"),
        )
        for title, categories, kind in examples:
            with self.subTest(title=title):
                self.assertEqual(classify(title, 6), (categories, kind, False))
        self.assertEqual(classify("6x04 Plan Editorial Panini: Animal Man", 6), (["Cómic"], "Plan editorial", False))
        self.assertEqual(classify("6x04 Lo mejor de 2027: The Bear", 6), (["Cómic", "Cine", "Series", "Videojuegos"], "Lo mejor del año", False))
        self.assertEqual(classify("6x04 Marvel Zombies", 6), (["Otros"], "Monográficos", True))
        self.assertEqual(classify("6x04 Jojo Rabbit", 6), (["Otros"], "Monográficos", True))
        self.assertEqual(classify("6x04 Panini publica Animal Man", 6), (["Cómic"], "Monográficos", False))

    def test_planned_episodes_import_as_confirmed_with_search_aliases(self):
        records = ((456, "6x04 Panini Marvel DC 2027"), (457, "6x05 The Bear"),
                   (458, "6x06 Especial Zelda"), (459, "6x07 JoJo’s Bizarre Adventure"),
                   (460, "6x08 Animal Man"), (461, "6x09 Arma fatal"))
        synchronize(self.root, rss(*records))
        result = {e["id"].split("/")[-1]: e for e in self.data()["episodes"]}
        expected = {"456": (["Cómic"], "Plan editorial"), "457": (["Series"], "Monográficos"),
                    "458": (["Videojuegos"], "Monográficos"), "459": (["Cómic", "Series"], "Monográficos"),
                    "460": (["Cómic"], "Monográficos"), "461": (["Cine"], "Monográficos")}
        for identifier, (categories, kind) in expected.items():
            e = result[identifier]
            self.assertEqual(e["categories"], categories)
            self.assertEqual(e["category"], categories[0])
            self.assertEqual(e["programType"], kind)
            self.assertNotIn("classificationPending", e)
            self.assertTrue(e["slug"])
        self.assertIn("The Legend of Zelda", result["458"]["searchKeywords"])
        self.assertIn("anime", result["459"]["searchKeywords"])
        self.assertIn("Hot Fuzz", result["461"]["searchKeywords"])
        self.assertEqual(result["123"], self.old)
        before = self.catalogue.read_bytes()
        synchronize(self.root, rss(*records))
        self.assertEqual(before, self.catalogue.read_bytes())


if __name__ == "__main__":
    unittest.main()
