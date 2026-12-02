from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

import support
from dochub.library import PUBLIC_OWNER_ID
from dochub.paths import inbox_dir, markdown_dir
from dochub.queue import REINDEX_KIND


class DeleteApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.app, self.worker, self.qmd = support.make_app(self.data)

    def tearDown(self):
        self.app.store.close()
        self.tmp.cleanup()

    def _headers(self, user="alice", content_type="application/json"):
        return {"X-User-Id": user, "Content-Type": content_type}

    def _upload(self, relative, markdown="# n", user="alice", library=None, filename=None, content=b"%PDF"):
        body = {
            "filename": filename or Path(relative).name,
            "content_base64": base64.b64encode(content).decode(),
            "markdown": markdown,
            "relative_path": relative,
        }
        if library:
            body["library"] = library
        return self.app.handle("POST", "/v1/files", self._headers(user), json.dumps(body).encode())

    def test_delete_file_by_id_removes_disk_and_row(self):
        up = self._upload("docs/note.pdf", markdown="# hello")
        self.assertEqual(up.status, 202)
        file_id = json.loads(up.body)["file"]["id"]
        root = self.data / "users" / "alice"
        self.assertTrue((inbox_dir(root) / "docs" / "note.pdf").is_file())
        self.assertTrue((markdown_dir(root) / "docs" / "note.md").is_file())

        resp = self.app.handle("DELETE", f"/v1/files/{file_id}", self._headers(), b"")
        self.assertEqual(resp.status, 200)
        payload = json.loads(resp.body)
        self.assertEqual(payload["deleted"]["path"], "docs/note.pdf")
        self.assertEqual(payload["deleted"]["type"], "file")
        self.assertEqual(payload["deleted"]["file_ids"], [file_id])
        self.assertEqual(payload["task"]["kind"], REINDEX_KIND)
        self.assertEqual(payload["task"]["status"], "pending")

        self.assertFalse((inbox_dir(root) / "docs" / "note.pdf").exists())
        self.assertFalse((markdown_dir(root) / "docs" / "note.md").exists())
        self.assertTrue((inbox_dir(root) / "docs").is_dir())
        self.assertIsNone(self.app.store.get_file(file_id))
        missing = self.app.handle("GET", f"/v1/files/{file_id}", self._headers(), b"")
        self.assertEqual(missing.status, 404)

    def test_delete_file_by_path(self):
        self._upload("docs/note.pdf")
        resp = self.app.handle(
            "POST",
            "/v1/files/delete",
            self._headers(),
            json.dumps({"path": "docs/note.pdf"}).encode(),
        )
        self.assertEqual(resp.status, 200)
        self.assertFalse((self.data / "users" / "alice" / "inbox" / "docs" / "note.pdf").exists())
        self.assertEqual(self.app.store.list_files("alice"), [])

    def test_delete_unregistered_disk_file(self):
        root = self.data / "users" / "alice"
        inbox = inbox_dir(root) / "legacy" / "old.pdf"
        md = markdown_dir(root) / "legacy" / "old.md"
        inbox.parent.mkdir(parents=True)
        md.parent.mkdir(parents=True)
        inbox.write_bytes(b"%PDF")
        md.write_text("# old", encoding="utf-8")
        resp = self.app.handle(
            "POST",
            "/v1/files/delete",
            self._headers(),
            json.dumps({"path": "legacy/old.pdf"}).encode(),
        )
        self.assertEqual(resp.status, 200)
        self.assertFalse(inbox.exists())
        self.assertFalse(md.exists())
        self.assertEqual(json.loads(resp.body)["task"]["kind"], REINDEX_KIND)

    def test_delete_unknown_file_404(self):
        resp = self.app.handle("DELETE", "/v1/files/missing-id", self._headers(), b"")
        self.assertEqual(resp.status, 404)
        resp = self.app.handle(
            "POST",
            "/v1/files/delete",
            self._headers(),
            json.dumps({"path": "nope/file.pdf"}).encode(),
        )
        self.assertEqual(resp.status, 404)

    def test_delete_file_path_that_is_folder_conflicts(self):
        self.app.handle("POST", "/v1/folders", self._headers(), json.dumps({"path": "docs"}).encode())
        resp = self.app.handle(
            "POST",
            "/v1/files/delete",
            self._headers(),
            json.dumps({"path": "docs"}).encode(),
        )
        self.assertEqual(resp.status, 409)
        self.assertEqual(json.loads(resp.body)["error"], "is_directory")

    def test_bob_cannot_delete_alice_private_file(self):
        up = self._upload("docs/note.pdf")
        file_id = json.loads(up.body)["file"]["id"]
        resp = self.app.handle("DELETE", f"/v1/files/{file_id}", self._headers("bob"), b"")
        self.assertEqual(resp.status, 404)
        self.assertTrue((self.data / "users" / "alice" / "inbox" / "docs" / "note.pdf").is_file())
        self.assertIsNotNone(self.app.store.get_file(file_id))

    def test_reupload_same_path_after_delete(self):
        first = self._upload("docs/note.pdf", content=b"AAAA", markdown="# a")
        self.assertEqual(first.status, 202)
        file_id = json.loads(first.body)["file"]["id"]
        self.app.handle("DELETE", f"/v1/files/{file_id}", self._headers(), b"")
        second = self._upload("docs/note.pdf", content=b"BBBB", markdown="# b")
        self.assertEqual(second.status, 202)
        payload = json.loads(second.body)["file"]
        self.assertEqual(payload["inbox_relpath"], "docs/note.pdf")
        inbox = self.data / "users" / "alice" / "inbox" / "docs" / "note.pdf"
        self.assertEqual(inbox.read_bytes(), b"BBBB")

    def test_delete_file_cancels_pending_ingest_and_enqueues_reindex(self):
        up = self._upload("docs/note.pdf")
        ingest_id = json.loads(up.body)["task"]["id"]
        file_id = json.loads(up.body)["file"]["id"]
        resp = self.app.handle("DELETE", f"/v1/files/{file_id}", self._headers(), b"")
        self.assertEqual(resp.status, 200)
        self.assertIsNone(self.app.store.get_task(ingest_id))
        reindex = json.loads(resp.body)["task"]
        self.assertTrue(self.worker.process_one())
        self.assertEqual([c[0] for c in self.qmd.calls if c[0] in {"update", "embed"}], ["update", "embed"])
        self.assertEqual(self.app.store.get_task(reindex["id"]).status, "succeeded")

    def test_delete_while_ingest_running_skips_worker(self):
        up = self._upload("docs/note.pdf")
        file_id = json.loads(up.body)["file"]["id"]
        claimed = self.app.store.claim()
        self.assertIsNotNone(claimed)
        resp = self.app.handle("DELETE", f"/v1/files/{file_id}", self._headers(), b"")
        self.assertEqual(resp.status, 200)
        running = self.app.store.get_task(claimed.id)
        self.assertEqual(running.status, "running")
        self.assertIsNone(running.file_id)
        self.assertTrue(running.payload.get("deleted"))
        self.worker.run_stages(running)
        self.app.store.succeed(running.id)
        self.assertEqual(self.app.store.get_task(running.id).status, "succeeded")
        self.assertEqual([c[0] for c in self.qmd.calls if c[0] in {"update", "embed"}], [])
        self.assertTrue(self.worker.process_one())
        self.assertEqual([c[0] for c in self.qmd.calls if c[0] in {"update", "embed"}], ["update", "embed"])

    def test_second_delete_coalesces_reindex(self):
        a = self._upload("docs/a.pdf")
        b = self._upload("docs/b.pdf")
        a_id = json.loads(a.body)["file"]["id"]
        b_id = json.loads(b.body)["file"]["id"]
        first = json.loads(self.app.handle("DELETE", f"/v1/files/{a_id}", self._headers(), b"").body)
        second = json.loads(self.app.handle("DELETE", f"/v1/files/{b_id}", self._headers(), b"").body)
        self.assertEqual(first["task"]["id"], second["task"]["id"])
        reindexes = [t for t in self.app.store.list_tasks("alice") if t.kind == REINDEX_KIND]
        self.assertEqual(len(reindexes), 1)

    def test_delete_empty_folder_keeps_ancestors_no_reindex(self):
        self.app.handle("POST", "/v1/folders", self._headers(), json.dumps({"path": "contracts/2024"}).encode())
        resp = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers(),
            json.dumps({"path": "contracts/2024"}).encode(),
        )
        self.assertEqual(resp.status, 200)
        payload = json.loads(resp.body)
        self.assertEqual(payload["deleted"]["type"], "dir")
        self.assertIsNone(payload["task"])
        root = self.data / "users" / "alice"
        self.assertFalse((inbox_dir(root) / "contracts" / "2024").exists())
        self.assertFalse((markdown_dir(root) / "contracts" / "2024").exists())
        self.assertTrue((inbox_dir(root) / "contracts").is_dir())
        self.assertTrue((markdown_dir(root) / "contracts").is_dir())

    def test_delete_folder_recursive(self):
        self.app.handle("POST", "/v1/folders", self._headers(), json.dumps({"path": "contracts/2024/empty"}).encode())
        up = self._upload("contracts/2024/report.pdf", markdown="# report")
        file_id = json.loads(up.body)["file"]["id"]
        resp = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers(),
            json.dumps({"path": "contracts/2024"}).encode(),
        )
        self.assertEqual(resp.status, 200)
        payload = json.loads(resp.body)
        self.assertIn(file_id, payload["deleted"]["file_ids"])
        self.assertGreaterEqual(payload["deleted"]["files"], 1)
        self.assertEqual(payload["task"]["kind"], REINDEX_KIND)
        root = self.data / "users" / "alice"
        self.assertFalse((inbox_dir(root) / "contracts" / "2024").exists())
        self.assertFalse((markdown_dir(root) / "contracts" / "2024").exists())
        self.assertTrue((inbox_dir(root) / "contracts").is_dir())
        self.assertIsNone(self.app.store.get_file(file_id))
        missing = self.app.handle("GET", "/v1/tree?path=contracts/2024", self._headers(), b"")
        self.assertEqual(missing.status, 404)

    def test_delete_folder_via_query_alias(self):
        self.app.handle("POST", "/v1/folders", self._headers(), json.dumps({"path": "notes"}).encode())
        resp = self.app.handle("DELETE", "/v1/folders?path=notes", self._headers(), b"")
        self.assertEqual(resp.status, 200)
        self.assertFalse((self.data / "users" / "alice" / "inbox" / "notes").exists())

    def test_delete_missing_folder_404(self):
        resp = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers(),
            json.dumps({"path": "nope"}).encode(),
        )
        self.assertEqual(resp.status, 404)

    def test_delete_folder_path_that_is_file_conflicts(self):
        self._upload("docs/note.pdf")
        resp = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers(),
            json.dumps({"path": "docs/note.pdf"}).encode(),
        )
        self.assertEqual(resp.status, 409)
        self.assertEqual(json.loads(resp.body)["error"], "is_file")

    def test_delete_folder_second_time_404(self):
        self.app.handle("POST", "/v1/folders", self._headers(), json.dumps({"path": "notes"}).encode())
        first = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers(),
            json.dumps({"path": "notes"}).encode(),
        )
        self.assertEqual(first.status, 200)
        second = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers(),
            json.dumps({"path": "notes"}).encode(),
        )
        self.assertEqual(second.status, 404)

    def test_delete_asymmetric_markdown_only_folder(self):
        md = markdown_dir(self.data / "users" / "alice") / "onlymd"
        md.mkdir(parents=True)
        (md / "a.md").write_text("# a", encoding="utf-8")
        resp = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers(),
            json.dumps({"path": "onlymd"}).encode(),
        )
        self.assertEqual(resp.status, 200)
        self.assertFalse(md.exists())
        self.assertEqual(json.loads(resp.body)["task"]["kind"], REINDEX_KIND)

    def test_path_traversal_rejected(self):
        resp = self.app.handle(
            "POST",
            "/v1/files/delete",
            self._headers(),
            json.dumps({"path": "../bob/x.pdf"}).encode(),
        )
        self.assertEqual(resp.status, 400)
        resp = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers(),
            json.dumps({"path": "../bob"}).encode(),
        )
        self.assertEqual(resp.status, 400)

    def test_delete_requires_path_or_id(self):
        resp = self.app.handle("POST", "/v1/files/delete", self._headers(), json.dumps({}).encode())
        self.assertEqual(resp.status, 400)
        resp = self.app.handle("POST", "/v1/folders/delete", self._headers(), json.dumps({}).encode())
        self.assertEqual(resp.status, 400)


class PublicDeleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.app, self.worker, self.qmd = support.make_app(self.data, public_curators=("alice",))

    def tearDown(self):
        self.app.store.close()
        self.tmp.cleanup()

    def _headers(self, user="alice"):
        return {"X-User-Id": user, "Content-Type": "application/json"}

    def test_non_curator_cannot_delete_public_file(self):
        up = self.app.handle(
            "POST",
            "/v1/files",
            self._headers("alice"),
            json.dumps(
                {
                    "filename": "policy.md",
                    "content_base64": base64.b64encode(b"# p").decode(),
                    "markdown": "# p",
                    "relative_path": "spr/policy.md",
                    "library": "public",
                }
            ).encode(),
        )
        self.assertEqual(up.status, 202)
        file_id = json.loads(up.body)["file"]["id"]
        denied = self.app.handle("DELETE", f"/v1/files/{file_id}", self._headers("bob"), b"")
        self.assertEqual(denied.status, 403)
        self.assertTrue((self.data / "public" / "inbox" / "spr" / "policy.md").is_file())
        self.assertIsNotNone(self.app.store.get_file(file_id))

    def test_curator_deletes_public_file_and_reindexes_public_root(self):
        up = self.app.handle(
            "POST",
            "/v1/files",
            self._headers("alice"),
            json.dumps(
                {
                    "filename": "policy.md",
                    "content_base64": base64.b64encode(b"# p").decode(),
                    "markdown": "# p",
                    "relative_path": "spr/policy.md",
                    "library": "public",
                }
            ).encode(),
        )
        file_id = json.loads(up.body)["file"]["id"]
        self.assertTrue(self.worker.process_one())
        self.qmd.calls.clear()
        resp = self.app.handle("DELETE", f"/v1/files/{file_id}", self._headers("alice"), b"")
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(resp.body)["library"], "public")
        self.assertFalse((self.data / "public" / "inbox" / "spr" / "policy.md").exists())
        self.assertIsNone(self.app.store.get_file(file_id))
        self.assertEqual(self.app.store.list_files(PUBLIC_OWNER_ID), [])
        self.assertTrue(self.worker.process_one())
        public_root = (self.data / "public").resolve()
        updates = [c for c in self.qmd.calls if c[0] == "update"]
        self.assertEqual(len(updates), 1)
        self.assertEqual(Path(updates[0][1]).resolve(), public_root)

    def test_non_curator_cannot_delete_public_folder(self):
        self.app.handle(
            "POST",
            "/v1/folders",
            self._headers("alice"),
            json.dumps({"path": "spr", "library": "public"}).encode(),
        )
        denied = self.app.handle(
            "POST",
            "/v1/folders/delete",
            self._headers("bob"),
            json.dumps({"path": "spr", "library": "public"}).encode(),
        )
        self.assertEqual(denied.status, 403)
        self.assertTrue((self.data / "public" / "inbox" / "spr").is_dir())
