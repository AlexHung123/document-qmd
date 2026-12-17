from __future__ import annotations

import unittest

import support  # noqa: F401
from dochub.convert import merge_front_matter


class ConvertTests(unittest.TestCase):
    def test_merge_existing_front_matter(self):
        body = "---\ntitle: Old\n---\n\nHello\n"
        out = merge_front_matter(body, {"dochub_file_id": "x"})
        self.assertIn("dochub_file_id", out)
        self.assertIn("title", out)
        self.assertIn("Hello", out)

    def test_adds_front_matter_when_missing(self):
        out = merge_front_matter("# Hello\n", {"dochub_source": "a.pdf"})
        self.assertTrue(out.startswith("---\n"))
        self.assertIn("dochub_source", out)
        self.assertIn("# Hello", out)

    def test_preserves_markdown_body_between_horizontal_rules(self):
        body = "---\n# Slide 1\n\nImportant paragraph without colons.\n---\n# Slide 2\n"
        out = merge_front_matter(body, {"dochub_file_id": "id1"})
        self.assertIn('dochub_file_id: "id1"', out)
        self.assertIn("# Slide 1", out)
        self.assertIn("Important paragraph without colons.", out)
        self.assertIn("# Slide 2", out)

    def test_preserves_yaml_lists_and_multiline_scalars(self):
        body = (
            "---\n"
            "title: Policy\n"
            "tags:\n"
            "  - finance\n"
            "  - 2025\n"
            "summary: |\n"
            "  Line one\n"
            "  Line two\n"
            'dochub_file_id: "old"\n'
            "---\n\n"
            "# Body\n"
        )
        out = merge_front_matter(body, {"dochub_file_id": "new"})
        self.assertIn("title: Policy", out)
        self.assertIn("  - finance", out)
        self.assertIn("  - 2025", out)
        self.assertIn("  Line one", out)
        self.assertIn("  Line two", out)
        self.assertIn('dochub_file_id: "new"', out)
        self.assertNotIn('"old"', out)
        self.assertIn("# Body", out)
