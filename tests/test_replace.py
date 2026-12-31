from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support
from dochub.library import PUBLIC_OWNER_ID
from dochub.paths import inbox_dir, markdown_dir


def _multipart_replace(
    *,
    file_bytes: bytes,
    filename: str = "memo.docx",
    content_type: str = "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    markdown: str | None = "# Updated",
    library: str | None = None,
    boundary: str = "----ReplaceBoundary",
) -> tuple[str, bytes]:
    parts: list[bytes] = [
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        + file_bytes
        + b"\r\n"
    ]
    if markdown is not None:
        parts.append(
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="markdown"; filename="memo.md"\r\n'
                "Content-Type: text/markdown\r\n\r\n"
            ).encode("utf-8")
            + markdown.encode("utf-8")
            + b"\r\n"
        )
    if library is not None:
        parts.append(
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="library"\r\n\r\n'
                f"{library}\r\n"
            ).encode("utf-8")
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


class ReplaceFileApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.app, self.worker, self.qmd = support.make_app(
            self.data,
            public_curators=("curator",),
            max_upload_bytes=1024,
        )

    def tearDown(self):
        self.app.store.close()
        self.tmp.cleanup()

    def _headers(self, user="alice", content_type="application/json"):
        return {"X-User-Id": user, "Content-Type": content_type}

    def _upload(
        self,
        relative: str,
        *,
        content: bytes = b"PK-v1",
        markdown: str = "# v1\n\nold body",
        user: str = "alice",
        library: str | None = None,
        filename: str | None = None,
    ) -> dict:
        body: dict = {
            "filename": filename or Path(relative).name,
            "content_base64": base64.b64encode(content).decode(),
            "markdown": markdown,
            "relative_path": relative,
        }
        if library:
            body["library"] = library
        resp = self.app.handle("POST", "/v1/files", self._headers(user), json.dumps(body).encode())
        self.assertEqual(resp.status, 202, resp.body)
        return json.loads(resp.body)

    def test_multipart_replace_keeps_id_and_paths_updates_disk_tree_and_reindexes(self):
        created = self._upload(
            "contracts/2026_NDA.docx",
            content=b"PK-original-docx",
            markdown="# NDA v1\n\n15 days",
            filename="2026_NDA.docx",
        )
        file_id = created["file"]["id"]
        first_task_id = created["task"]["id"]

        ct, raw = _multipart_replace(
            file_bytes=b"PK-revised-docx-longer-payload",
            filename="2026_NDA_revised.docx",
            markdown="# NDA v2\n\n30 days",
            library="private",
        )
        resp = self.app.handle(
            "POST",
            f"/v1/files/{file_id}/replace",
            self._headers("alice", ct),
            raw,
        )
        self.assertEqual(resp.status, 202, resp.body)
        payload = json.loads(resp.body)
        self.assertEqual(payload["file"]["id"], file_id)
        self.assertEqual(payload["file"]["original_filename"], "2026_NDA.docx")
        self.assertEqual(payload["file"]["inbox_relpath"], "contracts/2026_NDA.docx")
        self.assertEqual(payload["file"]["markdown_relpath"], "contracts/2026_NDA.md")
        self.assertEqual(payload["file"]["size_bytes"], len(b"PK-revised-docx-longer-payload"))
        self.assertEqual(
            payload["file"]["sha256"],
            hashlib.sha256(b"PK-revised-docx-longer-payload").hexdigest(),
        )
        self.assertEqual(payload["task"]["status"], "pending")
        self.assertEqual(payload["task"]["stage"], "qmd_update")
        self.assertEqual(payload["task"]["file_id"], file_id)
        self.assertNotEqual(payload["task"]["id"], first_task_id)
        # Superseded pending ingest task was removed.
        self.assertIsNone(self.app.store.get_task(first_task_id))

        # Content endpoints serve the replaced original & markdown immediately.
        inbox_resp = self.app.handle("GET", f"/v1/files/{file_id}/content?tree=inbox", self._headers(), b"")
        self.assertEqual(inbox_resp.status, 200)
        self.assertEqual(inbox_resp.body, b"PK-revised-docx-longer-payload")

        md_resp = self.app.handle("GET", f"/v1/files/{file_id}/content?tree=markdown", self._headers(), b"")
        self.assertEqual(md_resp.status, 200)
        md_text = md_resp.body.decode("utf-8")
        self.assertIn("# NDA v2", md_text)
        self.assertIn("30 days", md_text)
        self.assertIn(f'dochub_file_id: "{file_id}"', md_text)
        self.assertIn("dochub_updated_at:", md_text)

        # Tree reflects updated inbox & markdown sizes with same id.
        tree_resp = self.app.handle("GET", "/v1/tree?library=private", self._headers(), b"")
        self.assertEqual(tree_resp.status, 200)
        contracts = json.loads(tree_resp.body)["tree"]["children"][0]
        node_file = contracts["children"][0]["file"]
        self.assertEqual(node_file["id"], file_id)
        self.assertEqual(node_file["size_bytes"], len(b"PK-revised-docx-longer-payload"))
        self.assertEqual(node_file["markdown_size_bytes"], len(md_resp.body))

        # Worker runs qmd update + embed for the replaced file.
        self.assertTrue(self.worker.process_one())
        self.assertFalse(self.worker.process_one())
        self.assertEqual([c[0] for c in self.qmd.calls if c[0] in {"update", "embed"}], ["update", "embed"])
        done = self.app.store.get_task(payload["task"]["id"])
        self.assertIsNotNone(done)
        self.assertEqual(done.status, "succeeded")

    def test_json_replace_works_and_preserves_distinct_markdown_path(self):
        pdf = self._upload("docs/report.pdf", content=b"%PDF-1", markdown="# pdf")
        docx = self._upload("docs/report.docx", content=b"PK-1", markdown="# docx v1")
        docx_id = docx["file"]["id"]
        docx_md_rel = docx["file"]["markdown_relpath"]
        self.assertNotEqual(docx_md_rel, pdf["file"]["markdown_relpath"])

        body = json.dumps(
            {
                "filename": "report_revised.docx",
                "content_base64": base64.b64encode(b"PK-2").decode(),
                "markdown": "# docx v2",
                "library": "private",
            }
        ).encode()
        resp = self.app.handle("POST", f"/v1/files/{docx_id}/replace", self._headers(), body)
        self.assertEqual(resp.status, 202)
        replaced = json.loads(resp.body)["file"]
        self.assertEqual(replaced["id"], docx_id)
        self.assertEqual(replaced["markdown_relpath"], docx_md_rel)

        root = self.data / "users" / "alice"
        self.assertIn("# pdf", (markdown_dir(root) / pdf["file"]["markdown_relpath"]).read_text(encoding="utf-8"))
        self.assertIn("# docx v2", (markdown_dir(root) / docx_md_rel).read_text(encoding="utf-8"))

    def test_replace_isolation_and_public_library_guards(self):
        priv = self._upload("notes/memo.docx", content=b"PK-alice", markdown="# alice", user="alice")
        priv_id = priv["file"]["id"]
        pub = self._upload(
            "policy/guide.docx",
            content=b"PK-pub-v1",
            markdown="# pub v1",
            user="curator",
            library="public",
        )
        pub_id = pub["file"]["id"]

        ct, raw = _multipart_replace(file_bytes=b"PK-hack", markdown="# hack", library="private")
        # Missing X-User-Id -> 400
        no_user = self.app.handle("POST", f"/v1/files/{priv_id}/replace", {"Content-Type": ct}, raw)
        self.assertEqual(no_user.status, 400)

        # Unknown file id -> 404
        missing = self.app.handle("POST", "/v1/files/does-not-exist/replace", self._headers("alice", ct), raw)
        self.assertEqual(missing.status, 404)

        # Bob cannot replace Alice's private file -> 404
        other = self.app.handle("POST", f"/v1/files/{priv_id}/replace", self._headers("bob", ct), raw)
        self.assertEqual(other.status, 404)
        self.assertEqual(
            (inbox_dir(self.data / "users" / "alice") / "notes" / "memo.docx").read_bytes(),
            b"PK-alice",
        )

        # Non-curator cannot replace public file -> 403
        ct_pub, raw_pub = _multipart_replace(file_bytes=b"PK-pub-v2", markdown="# pub v2", library="public")
        bob_pub = self.app.handle("POST", f"/v1/files/{pub_id}/replace", self._headers("bob", ct_pub), raw_pub)
        self.assertEqual(bob_pub.status, 403)

        # Even a curator passing library=private cannot replace a public file -> 403
        mismatch_pub = self.app.handle("POST", f"/v1/files/{pub_id}/replace", self._headers("curator", ct), raw)
        self.assertEqual(mismatch_pub.status, 403)

        # Passing library=public on a private file -> 404
        mismatch_priv = self.app.handle(
            "POST", f"/v1/files/{priv_id}/replace", self._headers("alice", ct_pub), raw_pub
        )
        self.assertEqual(mismatch_priv.status, 404)

        # Curator passing library=public can replace a public file -> 202
        ok_pub = self.app.handle("POST", f"/v1/files/{pub_id}/replace", self._headers("curator", ct_pub), raw_pub)
        self.assertEqual(ok_pub.status, 202)
        pub_payload = json.loads(ok_pub.body)
        self.assertEqual(pub_payload["file"]["id"], pub_id)
        self.assertEqual(pub_payload["file"]["library"], "public")
        self.assertEqual(pub_payload["file"]["user_id"], PUBLIC_OWNER_ID)
        self.assertEqual(
            (inbox_dir(self.data / "public") / "policy" / "guide.docx").read_bytes(),
            b"PK-pub-v2",
        )

    def test_replace_validation_errors(self):
        created = self._upload("docs/a.docx", content=b"PK-1", markdown="# v1")
        file_id = created["file"]["id"]

        # Missing markdown -> 400
        ct, raw = _multipart_replace(file_bytes=b"PK-2", markdown=None)
        no_md = self.app.handle("POST", f"/v1/files/{file_id}/replace", self._headers("alice", ct), raw)
        self.assertEqual(no_md.status, 400)
        self.assertEqual(json.loads(no_md.body)["error"], "markdown_required")

        # Empty file -> 400
        empty_body = json.dumps({"content_base64": "", "markdown": "# v2"}).encode()
        empty = self.app.handle("POST", f"/v1/files/{file_id}/replace", self._headers(), empty_body)
        self.assertEqual(empty.status, 400)
        self.assertEqual(json.loads(empty.body)["error"], "empty_file")

        # Oversize file (>1024 bytes configured in setUp) -> 413
        ct_big, raw_big = _multipart_replace(file_bytes=b"X" * 2048, markdown="# big")
        big = self.app.handle("POST", f"/v1/files/{file_id}/replace", self._headers("alice", ct_big), raw_big)
        self.assertEqual(big.status, 413)
        self.assertEqual(json.loads(big.body)["error"], "too_large")

    def test_replace_while_ingest_running_enqueues_followup_task(self):
        created = self._upload("docs/live.docx", content=b"PK-v1", markdown="# v1")
        file_id = created["file"]["id"]
        running = self.app.store.claim()
        self.assertIsNotNone(running)
        self.assertEqual(running.status, "running")

        ct, raw = _multipart_replace(file_bytes=b"PK-v2", markdown="# v2", library="private")
        resp = self.app.handle("POST", f"/v1/files/{file_id}/replace", self._headers("alice", ct), raw)
        self.assertEqual(resp.status, 202)
        new_task_id = json.loads(resp.body)["task"]["id"]

        # Running task stays running; new task stays pending until running finishes.
        self.assertEqual(self.app.store.get_task(running.id).status, "running")
        self.assertEqual(self.app.store.get_task(new_task_id).status, "pending")
        self.assertIsNone(self.app.store.claim())

        self.app.store.succeed(running.id)
        claimed_next = self.app.store.claim()
        self.assertIsNotNone(claimed_next)
        self.assertEqual(claimed_next.id, new_task_id)

    def test_replace_rollback_restores_previous_files_on_write_failure(self):
        created = self._upload("docs/safe.docx", content=b"PK-original", markdown="# original")
        file_id = created["file"]["id"]
        root = self.data / "users" / "alice"
        inbox_path = inbox_dir(root) / "docs" / "safe.docx"
        md_path = markdown_dir(root) / "docs" / "safe.md"
        original_md = md_path.read_text(encoding="utf-8")

        ct, raw = _multipart_replace(file_bytes=b"PK-corrupted", markdown="# corrupted", library="private")
        with patch("dochub.httpapi.atomic_write_text", side_effect=OSError("disk full")):
            resp = self.app.handle("POST", f"/v1/files/{file_id}/replace", self._headers("alice", ct), raw)
        self.assertEqual(resp.status, 500)
        # Both inbox & markdown files and SQLite row are preserved intact.
        self.assertEqual(inbox_path.read_bytes(), b"PK-original")
        self.assertEqual(md_path.read_text(encoding="utf-8"), original_md)
        row = self.app.store.get_file(file_id)
        self.assertIsNotNone(row)
        self.assertEqual(row.sha256, hashlib.sha256(b"PK-original").hexdigest())


if __name__ == "__main__":
    unittest.main()
