from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .qmd import QmdError
from .scope import markdown_relpath_from_result, normalize_search_payload
from .searchreq import SearchRequest, keyword_fallback_queries

HYBRID_MODES = frozenset({"query", "vsearch"})
DEFAULT_HYBRID_SLOTS = 1


class HybridLimiter:
    """Process-wide slot for qmd query / vsearch with optional short wait."""

    def __init__(self, size: int = DEFAULT_HYBRID_SLOTS, wait_seconds: float = 0.0):
        self.size = max(1, int(size))
        self.wait_seconds = max(0.0, float(wait_seconds))
        self._sema = threading.BoundedSemaphore(self.size)

    def try_acquire(self, timeout: float | None = None) -> bool:
        wait = self.wait_seconds if timeout is None else max(0.0, float(timeout))
        if wait <= 0.0:
            return self._sema.acquire(blocking=False)
        return self._sema.acquire(blocking=True, timeout=wait)

    def release(self) -> None:
        try:
            self._sema.release()
        except ValueError:
            pass


def _result_merge_key(item: dict[str, Any], fallback_idx: int) -> tuple[str, Any]:
    rel = markdown_relpath_from_result(item)
    if rel:
        return (f"path:{rel}", item.get("line"))
    for key in ("docid", "file", "path", "filepath", "displayPath"):
        raw = item.get(key)
        if isinstance(raw, str) and raw.strip():
            return (f"{key}:{raw.strip()}", item.get("line"))
    return (f"idx:{fallback_idx}", item.get("line"))


def _numeric_score(item: dict[str, Any]) -> float | None:
    score = item.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    return float(score)


def merge_keyword_batches(batches: list[Any], *, limit: int) -> list[dict[str, Any]]:
    """Merge results from multiple keyword queries (e.g. simplified + traditional lex).

    Deduplicates by (document path/id, line), keeping the highest score per hit,
    and orders by score descending with fair rank interleaving on ties.
    """
    merged: dict[tuple[str, Any], tuple[float, int, int, int, dict[str, Any]]] = {}
    order = 0
    for batch_idx, raw in enumerate(batches):
        items = normalize_search_payload(raw)
        for rank, item in enumerate(items):
            key = _result_merge_key(item, order)
            score = _numeric_score(item)
            sort_score = score if score is not None else float("-inf")
            existing = merged.get(key)
            if existing is None:
                merged[key] = (sort_score, rank, batch_idx, order, item)
                order += 1
            else:
                prev_score, prev_rank, prev_batch, prev_order, _prev_item = existing
                if sort_score > prev_score or (sort_score == prev_score and rank < prev_rank):
                    merged[key] = (
                        sort_score,
                        min(rank, prev_rank),
                        prev_batch,
                        prev_order,
                        item,
                    )
    ordered = sorted(
        merged.values(),
        key=lambda row: (-row[0], row[1], row[2], row[3]),
    )
    if limit < 1:
        return []
    return [row[4] for row in ordered[:limit]]


def _run_keyword_variants(run, queries: list[str], *, limit: int) -> Any:
    if len(queries) <= 1:
        return run("search", queries[0] if queries else "")
    batches: list[Any] = []
    last_error: QmdError | None = None
    for query in queries:
        try:
            batches.append(run("search", query))
        except QmdError as exc:
            last_error = exc
    if not batches and last_error is not None:
        raise last_error
    return merge_keyword_batches(batches, limit=limit)


def search_with_fallback(
    qmd,
    user_root: Path,
    req: SearchRequest,
    *,
    fetch_limit: int,
    semantic_ready: bool | None,
    limiter: HybridLimiter,
) -> tuple[Any, dict[str, str] | None]:
    """Run the requested search; retry `qmd search` in the same user root on hybrid failure.

    Returns (raw_results, fallback_info). fallback_info is None when the
    requested mode ran successfully. Never opens a global qmd sqlite.
    """

    def run(mode: str, query: str) -> Any:
        return qmd.search(
            user_root,
            query,
            mode=mode,
            limit=fetch_limit,
            min_score=req.min_score,
            full=req.full,
            rerank=req.rerank,
            candidate_limit=req.candidate_limit,
        )

    if req.mode not in HYBRID_MODES:
        if req.mode == "search":
            queries = keyword_fallback_queries(req)
            if len(queries) > 1:
                return _run_keyword_variants(run, queries, limit=fetch_limit), None
        return run(req.mode, req.query), None

    kw_queries = keyword_fallback_queries(req)

    if req.fallback and semantic_ready is False:
        raw = _run_keyword_variants(run, kw_queries, limit=fetch_limit)
        return raw, {"reason": "semantic_not_ready", "mode": "search"}

    if not limiter.try_acquire():
        if not req.fallback:
            raise QmdError("hybrid search busy", permanent=False, reason="busy")
        raw = _run_keyword_variants(run, kw_queries, limit=fetch_limit)
        return raw, {"reason": "busy", "mode": "search"}

    try:
        return run(req.mode, req.query), None
    except QmdError as exc:
        if not req.fallback or exc.permanent:
            raise
        hybrid_error = exc
    finally:
        limiter.release()

    try:
        raw = _run_keyword_variants(run, kw_queries, limit=fetch_limit)
    except QmdError as kw_exc:
        raise QmdError(
            f"search failed: hybrid error: {hybrid_error}; keyword error: {kw_exc}",
            permanent=kw_exc.permanent,
            reason=hybrid_error.reason or "qmd_exec_failed",
        ) from kw_exc
    return raw, {"reason": hybrid_error.reason or "qmd_exec_failed", "mode": "search"}
