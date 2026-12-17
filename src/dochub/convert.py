from __future__ import annotations

import json
import re

_OPENING_FM_RE = re.compile(r"^---[ \t]*\r?\n")
_CLOSING_FM_RE = re.compile(r"^(?:---|\.\.\.)[ \t]*(?:\r?\n|$)", re.MULTILINE)
_YAML_TOP_KEY_RE = re.compile(r"^([A-Za-z0-9_.\-]+)[ \t]*:(?:[ \t]|$)")


def _extract_yaml_front_matter(body: str) -> tuple[list[str], str] | None:
    """Return (front_matter_lines, rest_body) only when `body` begins with real YAML front matter.

    Markdown starting with a `---` thematic break / slide separator is left
    untouched so body content between horizontal rules is never lost.
    """
    opening = _OPENING_FM_RE.match(body)
    if not opening:
        return None
    tail = body[opening.end() :]
    closing = _CLOSING_FM_RE.search(tail)
    if not closing:
        return None
    raw_block = tail[: closing.start()]
    rest = tail[closing.end() :]
    block_lines = raw_block.splitlines()
    saw_key = False
    for line in block_lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in (" ", "\t"):
            if not saw_key:
                return None
            continue
        if not _YAML_TOP_KEY_RE.match(line):
            return None
        saw_key = True
    return block_lines, rest


def _drop_overwritten_keys(lines: list[str], overwrite: set[str]) -> list[str]:
    kept: list[str] = []
    skipping = False
    for line in lines:
        if skipping:
            if not line.strip() or line[0] in (" ", "\t"):
                continue
            skipping = False
        match = _YAML_TOP_KEY_RE.match(line)
        if match and match.group(1) in overwrite:
            skipping = True
            continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return kept


def merge_front_matter(body: str, meta: dict[str, str]) -> str:
    extracted = _extract_yaml_front_matter(body)
    if extracted is not None:
        fm_lines, rest = extracted
        kept_lines = _drop_overwritten_keys(fm_lines, set(meta.keys()))
    else:
        kept_lines = []
        rest = body

    lines = ["---", *kept_lines]
    for key, value in meta.items():
        lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n" + rest.lstrip("\n")
