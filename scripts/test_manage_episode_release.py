import json
from pathlib import Path
import tempfile
import unittest

from manage_episode_release import (MARKER, auto_tags_at_revision, checked_catalogues,
                                    commit_catalogue, create_releases, git,
                                    next_version, pending_releases, release_notes)
from sync_feed import synchronize


def episode(number, title, *, imported=False, date="2026-01-01T00:00:00+00:00"):
    record = {
        "id": f"https://www.ivoox.com/{number}", "title": title,
        "description": "Descripción", "date": date, "duration": "01:00:00",
        "season": 6, "image": "https://static-1.ivoox.com/cover.jpg",
        "categories": ["Cine"], "category": "Cine",
        "ivoox": f"https://www.ivoox.com/abc-audios-mp3_rf_{number}_1.html",
        "spotify": None, "youtube": None, "programType": "Monográficos",
        "searchKeywords": ["editorial"],
    }
    if imported:
        record["importedFromFeed"] = True
    return record


def put_catalogue(root, episodes):
    data = {"updated": "2026-12-22T00:00:00+00:00", "source": "test",
            "searchRevision": "1.0.3", "episodes": episodes}
    (root / "episodes.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    synchronize(root, None)


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.remote = base / "remote.git"
        self.root = base / "checkout"
        git(base, "init", "--bare", "--initial-branch=main", str(self.remote))
        git(base, "clone", str(self.remote), str(self.root))
        git(self.root, "config", "user.name", "Test")
        git(self.root, "config", "user.email", "test@example.invalid")
        (self.root / "data").mkdir()
        (self.root / "config.json").write_text("{}", encoding="utf-8")
        self.legacy = episode(123, "6x01 Anterior")
        put_catalogue(self.root, [self.legacy])
        git(self.root, "add", ".")
        git(self.root, "commit", "-m", "Versión 1.1.0")
        git(self.root, "tag", "1.1.0")
        git(self.root, "push", "--tags", "origin", "main")
        self.initial = git(self.root, "rev-parse", "HEAD").stdout.strip()
        self.new = episode(456, "6x04 Programa de prueba", imported=True, date="2027-01-10T00:00:00+00:00")
        self.new["classificationPending"] = True

    def remote_refs(self):
        return git(self.root, "ls-remote", "origin").stdout

    def test_new_episode_branch_merge_tag_and_release_retry(self):
        put_catalogue(self.root, [self.new, self.legacy])
        self.assertEqual(commit_catalogue(self.root, "100", "1"), "1.1.1")
        final = git(self.root, "rev-parse", "HEAD").stdout.strip()
        parents = git(self.root, "rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
        self.assertEqual(len(parents), 3)
        self.assertEqual(parents[1], self.initial)
        self.assertIn("auto/episodio-6x04-100-1", git(self.root, "log", "-1", "--format=%s").stdout)
        self.assertIn(f"{final}\trefs/heads/main", self.remote_refs())
        self.assertIn(f"{final}\trefs/tags/1.1.1^{{}}", self.remote_refs())
        self.assertNotIn("refs/heads/auto/", self.remote_refs())
        self.assertEqual(auto_tags_at_revision(self.root, self.initial), [])
        notes = auto_tags_at_revision(self.root, final)
        self.assertEqual([tag for tag, _ in notes], ["1.1.1"])
        self.assertIn("6x04 Programa de prueba", notes[0][1])
        self.assertIn("Clasificación provisional", notes[0][1])

        # Simulate the release failing after the remote merge/tag. A later
        # invocation can recover it, and does not create another version.
        self.assertIsNone(commit_catalogue(self.root, "101", "1"))
        published = []
        calls = []

        def fake_gh(root, *args):
            if args[0] == "api":
                return json.dumps([[{"tag_name": tag} for tag in published]])
            self.assertEqual(args[:3], ("release", "create", "1.1.1"))
            self.assertIn("--verify-tag", args)
            self.assertEqual(Path(args[args.index("--notes-file") + 1]).read_text(), notes[0][1])
            calls.append(args)
            published.append(args[2])
            return "https://example.invalid/release"

        self.assertEqual(pending_releases(self.root, final, "test/hdp", fake_gh), notes)
        self.assertEqual(create_releases(self.root, final, "test/hdp", fake_gh), ["1.1.1"])
        self.assertEqual(create_releases(self.root, final, "test/hdp", fake_gh), [])
        self.assertEqual(len(calls), 1)

    def test_metadata_only_does_not_increment_version(self):
        put_catalogue(self.root, [self.new, self.legacy])
        commit_catalogue(self.root, "100", "1")
        self.new["spotify"] = "https://open.spotify.com/episode/2uIbMa2p6W0xQ3gQ11KisM"
        put_catalogue(self.root, [self.new, self.legacy])
        self.assertIsNone(commit_catalogue(self.root, "101", "1"))
        self.assertEqual(git(self.root, "tag", "--list").stdout.splitlines(), ["1.1.0", "1.1.1"])
        self.assertNotIn("refs/heads/auto/", self.remote_refs())
        self.assertIn("auto/catalogo-101-1", git(self.root, "log", "-1", "--format=%s").stdout)

    def test_invalid_changes_never_push(self):
        put_catalogue(self.root, [self.new])
        with self.assertRaises(ValueError):
            commit_catalogue(self.root, "100", "1")
        self.assertNotIn("refs/heads/auto/", self.remote_refs())
        self.assertIn(f"{self.initial}\trefs/heads/main", self.remote_refs())
        changed = dict(self.legacy, title="Modificación histórica")
        put_catalogue(self.root, [self.new, changed])
        with self.assertRaises(ValueError):
            checked_catalogues(self.root)

    def test_atomic_push_does_not_override_newer_main(self):
        put_catalogue(self.root, [self.new, self.legacy])
        other = self.root.parent / "other"
        git(self.root.parent, "clone", str(self.remote), str(other))
        git(other, "config", "user.name", "Other")
        git(other, "config", "user.email", "other@example.invalid")
        (other / "note.txt").write_text("Cambio humano")
        git(other, "add", "note.txt")
        git(other, "commit", "-m", "Cambio manual concurrente")
        git(other, "push", "origin", "main")
        from subprocess import CalledProcessError
        with self.assertRaises(CalledProcessError):
            commit_catalogue(self.root, "100", "1")
        newer = git(other, "rev-parse", "HEAD").stdout.strip()
        self.assertIn(f"{newer}\trefs/heads/main", self.remote_refs())
        self.assertNotIn("refs/tags/1.1.1", self.remote_refs())

    def test_no_changes_and_stable_version(self):
        self.assertIsNone(commit_catalogue(self.root, "100", "1"))
        self.assertEqual(next_version(["1.1.0", "1.0.9", "2.0.0-beta", "1.1.9", "1.1.10"]), "1.1.11")
        self.assertEqual(auto_tags_at_revision(self.root, "HEAD"), [])

    def test_multiple_episodes_one_batch_release(self):
        other = episode(457, "6x05 Segundo", imported=True, date="2027-01-11T00:00:00+00:00")
        put_catalogue(self.root, [other, self.new, self.legacy])
        self.assertEqual(commit_catalogue(self.root, "200", "1"), "1.1.1")
        notes = auto_tags_at_revision(self.root, "HEAD")[0][1]
        self.assertIn("6x04 Programa de prueba", notes)
        self.assertIn("6x05 Segundo", notes)
        self.assertIn("auto/episodios-1.1.1-200-1", git(self.root, "log", "-1", "--format=%s").stdout)

    def test_markdown_text_safe(self):
        record = dict(self.new, title="6x04 [T](https://bad.example) @user <script>")
        notes = release_notes([record])
        self.assertNotIn("<script>", notes)
        self.assertNotIn("@user", notes)
        self.assertIn("\\[T\\]", notes)


if __name__ == "__main__":
    unittest.main()
