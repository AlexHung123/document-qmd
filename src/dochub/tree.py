from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .paths import (
    ensure_relative_dir,
    inbox_dir,
    markdown_dir,
    markdown_relpath_for,
    normalize_relative_path,
    safe_join,
)
from .queue import FileRow


class DeleteConflict(Exception):
    """Target exists but is the wrong type for this delete."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def create_folder(user_root: Path, rel: str) -> str:
    """Create the same relative folder under inbox/ and markdown/."""
    rel = normalize_relative_path(rel)
    ensure_relative_dir(inbox_dir(user_root), rel)
    ensure_relative_dir(markdown_dir(user_root), rel)
    return rel


def delete_file(user_root: Path, inbox_rel: str, markdown_rel: str | None = None) -> dict[str, Any]:
    """Unlink one inbox file and its markdown counterpart. Leaves parent dirs."""
    rel = normalize_relative_path(inbox_rel)
    inbox_path = safe_join(inbox_dir(user_root), rel)
    md_rel = markdown_rel or markdown_relpath_for(rel)
    md_rel = normalize_relative_path(md_rel)
    md_path = safe_join(markdown_dir(user_root), md_rel)

    if inbox_path.is_dir() or (not inbox_path.exists() and md_path.is_dir() and not md_path.is_file()):
        raise DeleteConflict("is_directory", "path is an existing folder")

    inbox_existed = inbox_path.is_file()
    md_existed = md_path.is_file()
    if not inbox_existed and not md_existed:
        raise FileNotFoundError(rel)

    if inbox_existed:
        inbox_path.unlink()
    if md_existed:
        md_path.unlink()

    return {
        "path": rel,
        "type": "file",
        "inbox_relpaths": [rel] if inbox_existed else [],
        "markdown_relpaths": [md_rel] if md_existed else [],
        "folders": 0,
    }


def delete_folder(user_root: Path, rel: str) -> dict[str, Any]:
    """Remove a folder under inbox/ and markdown/, including descendants."""
    rel = normalize_relative_path(rel)
    inbox_path = safe_join(inbox_dir(user_root), rel)
    md_path = safe_join(markdown_dir(user_root), rel)

    if inbox_path.is_file() or md_path.is_file():
        raise DeleteConflict("is_file", "path is a file")

    inbox_is_dir = inbox_path.is_dir()
    md_is_dir = md_path.is_dir()
    if not inbox_is_dir and not md_is_dir:
        raise FileNotFoundError(rel)

    inbox_files = _list_files_under(inbox_path, inbox_dir(user_root)) if inbox_is_dir else []
    markdown_files = _list_files_under(md_path, markdown_dir(user_root)) if md_is_dir else []
    folders = 0
    if inbox_is_dir:
        folders = sum(1 for _dirpath, _dirnames, _filenames in os.walk(inbox_path))
    elif md_is_dir:
        folders = sum(1 for _dirpath, _dirnames, _filenames in os.walk(md_path))

    if inbox_is_dir:
        shutil.rmtree(inbox_path)
    if md_is_dir:
        shutil.rmtree(md_path)

    return {
        "path": rel,
        "type": "dir",
        "inbox_relpaths": inbox_files,
        "markdown_relpaths": markdown_files,
        "folders": folders,
    }


def _list_files_under(path: Path, root: Path) -> list[str]:
    root_res = root.resolve()
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = sorted(name for name in dirnames if not name.startswith("."))
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            out.append(_rel_to(root_res, Path(dirpath) / name))
    return out


def build_inbox_tree(user_root: Path, files: list[FileRow], prefix: str | None = None) -> dict[str, Any]:
    """Nested directory tree from inbox/, with file rows attached by inbox_relpath."""
    inbox = inbox_dir(user_root)
    by_rel = {row.inbox_relpath: row for row in files}
    root_node: dict[str, Any] = {"type": "dir", "name": "", "path": "", "children": []}
    if not inbox.is_dir():
        return _subtree(root_node, prefix)

    nodes: dict[str, dict[str, Any]] = {"": root_node}
    inbox_res = inbox.resolve()
    for dirpath, dirnames, filenames in os.walk(inbox_res):
        dirnames[:] = sorted(name for name in dirnames if not name.startswith("."))
        filenames = sorted(name for name in filenames if not name.startswith("."))
        rel_dir = _rel_to(inbox_res, Path(dirpath))
        parent = _dir_node(nodes, rel_dir)
        for name in dirnames:
            child_rel = name if not rel_dir else f"{rel_dir}/{name}"
            child = _dir_node(nodes, child_rel)
            if child not in parent["children"]:
                parent["children"].append(child)
        for name in filenames:
            child_rel = name if not rel_dir else f"{rel_dir}/{name}"
            row = by_rel.get(child_rel)
            parent["children"].append(
                {
                    "type": "file",
                    "name": name,
                    "path": child_rel,
                    "file": _file_brief(row) if row else None,
                }
            )
        parent["children"].sort(key=lambda n: (0 if n["type"] == "dir" else 1, n["name"]))
    return _subtree(root_node, prefix)


def _rel_to(root: Path, path: Path) -> str:
    rel = path.resolve().relative_to(root)
    text = str(rel).replace("\\", "/")
    return "" if text == "." else text


def _dir_node(nodes: dict[str, dict[str, Any]], rel: str) -> dict[str, Any]:
    if rel in nodes:
        return nodes[rel]
    name = rel.rsplit("/", 1)[-1] if rel else ""
    node = {"type": "dir", "name": name, "path": rel, "children": []}
    nodes[rel] = node
    if rel:
        parent_rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
        parent = _dir_node(nodes, parent_rel)
        if node not in parent["children"]:
            parent["children"].append(node)
    return node


def _file_brief(row: FileRow) -> dict[str, Any]:
    brief = {
        "id": row.id,
        "original_filename": row.original_filename,
        "inbox_relpath": row.inbox_relpath,
        "markdown_relpath": row.markdown_relpath,
        "size_bytes": row.size_bytes,
        "task_id": row.task_id,
        "created_at": row.created_at,
    }
    if row.size_bytes is not None:
        brief["inbox_size_bytes"] = row.size_bytes
    if row.markdown_size_bytes is not None:
        brief["markdown_size_bytes"] = row.markdown_size_bytes
    return brief


def _subtree(root: dict[str, Any], prefix: str | None) -> dict[str, Any]:
    if not prefix:
        return root
    rel = normalize_relative_path(prefix)
    node = root
    for part in rel.split("/"):
        match = next((c for c in node.get("children", []) if c["type"] == "dir" and c["name"] == part), None)
        if match is None:
            raise FileNotFoundError(rel)
        node = match
    return node
