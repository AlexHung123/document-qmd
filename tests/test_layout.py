from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import support
from dochub.layout import LayoutError, ensure_public_tree, ensure_user_tree
from dochub.paths import inbox_dir, markdown_dir, qmd_dir


class LayoutTests(unittest.TestCase):
    def test_creates_fixed_tree_and_local_index(self):
        with tempfile.TemporaryDirectory() as raw:
            data = Path(raw)
            qmd = support.FakeQmd()
            root = ensure_user_tree(data, "alice", qmd)
            self.assertTrue(inbox_dir(root).is_dir())
            self.assertTrue(markdown_dir(root).is_dir())
            self.assertTrue((qmd_dir(root) / "index.yml").is_file())
            self.assertTrue((qmd_dir(root) / "index.sqlite").is_file())
            text = (qmd_dir(root) / "index.yml").read_text(encoding="utf-8")
            self.assertIn("markdown:", text)
            self.assertIn(json.dumps(str(markdown_dir(root))), text)
            self.assertEqual(qmd.calls[0][0], "init")
            self.assertEqual(Path(qmd.calls[0][1]), root)

    def test_updates_collection_path(self):
        with tempfile.TemporaryDirectory() as raw:
            data = Path(raw)
            qmd = support.FakeQmd()
            root = ensure_user_tree(data, "alice", qmd)
            yml = qmd_dir(root) / "index.yml"
            yml.write_text(
                'collections:\n  markdown:\n    path: "/old/path"\n    pattern: "**/*.md"\nmodels:\n  embed: x\n',
                encoding="utf-8",
            )
            ensure_user_tree(data, "alice", qmd)
            text = yml.read_text(encoding="utf-8")
            self.assertIn(json.dumps(str(markdown_dir(root))), text)
            self.assertIn("embed: x", text)
            self.assertNotIn("/old/path", text)

    def test_skips_init_when_index_sqlite_exists(self):
        with tempfile.TemporaryDirectory() as raw:
            data = Path(raw)
            qmd = support.FakeQmd()
            ensure_user_tree(data, "alice", qmd)
            self.assertEqual([c[0] for c in qmd.calls], ["init"])
            ensure_user_tree(data, "alice", qmd)
            self.assertEqual([c[0] for c in qmd.calls], ["init"])
            ensure_public_tree(data, qmd)
            self.assertEqual([c[0] for c in qmd.calls], ["init", "init"])
            ensure_public_tree(data, qmd)
            self.assertEqual([c[0] for c in qmd.calls], ["init", "init"])

    def test_inits_when_index_sqlite_missing(self):
        with tempfile.TemporaryDirectory() as raw:
            data = Path(raw)
            qmd = support.FakeQmd()
            root = ensure_user_tree(data, "alice", qmd)
            sqlite = qmd_dir(root) / "index.sqlite"
            self.assertTrue(sqlite.is_file())
            sqlite.unlink()
            ensure_user_tree(data, "alice", qmd)
            self.assertEqual([c[0] for c in qmd.calls], ["init", "init"])
            self.assertTrue(sqlite.is_file())

    def test_raises_when_init_does_not_create_sqlite(self):
        class BrokenQmd(support.FakeQmd):
            def init_index(self, user_root: Path) -> None:
                self.calls.append(("init", str(user_root)))

        with tempfile.TemporaryDirectory() as raw:
            data = Path(raw)
            qmd = BrokenQmd()
            with self.assertRaises(LayoutError):
                ensure_user_tree(data, "alice", qmd)
            self.assertEqual(qmd.calls[0][0], "init")

    def test_concurrent_ensure_user_tree_runs_init_once(self):
        import threading
        import time

        class SlowInitQmd(support.FakeQmd):
            def init_index(self, user_root: Path) -> None:
                time.sleep(0.05)
                super().init_index(user_root)

        with tempfile.TemporaryDirectory() as raw:
            data = Path(raw)
            qmd = SlowInitQmd()
            barrier = threading.Barrier(4)
            errors: list[Exception] = []

            def worker():
                try:
                    barrier.wait()
                    ensure_user_tree(data, "alice", qmd)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertEqual([c[0] for c in qmd.calls if c[0] == "init"], ["init"])
