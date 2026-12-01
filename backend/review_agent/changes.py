"""Bound deterministic ingestion of pages from the worker's pinned diff tool."""

from .budget import StopReview
from .context import compact

PREFETCH_BYTES = 6500


def ingest_diffs(invoke, limits):
    # Deterministic reads share the normal ledger and tool/deadline limits.
    # Leave room for targeted investigation, including on very large PRs.
    cursor = {}
    visited = set()
    size = 0
    for _ in range(max(1, limits.tool_calls // 2)):
        key = (cursor.get("file_index", 0), cursor.get("line_offset", 0))
        if key in visited:
            break
        visited.add(key)
        page = invoke("get_pr_diff", cursor)
        if not page["ok"]:
            if len(visited) == 1:
                raise StopReview("The pinned diff could not be read.")
            break
        size += len(compact(page.get("items", [])))
        cursor = page.get("next")
        if not isinstance(cursor, dict) or size >= PREFETCH_BYTES:
            break
