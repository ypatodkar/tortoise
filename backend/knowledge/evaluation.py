"""Revision-scoped intrinsic measurements. All computations use local data."""

import json
import math
import re
from itertools import groupby
from statistics import median


def distribution(values):
    if not values:
        return {"count": 0, "min": None, "median": None, "p95": None, "max": None}
    values = sorted(values)
    return {
        "count": len(values),
        "min": values[0],
        "median": median(values),
        "p95": values[math.ceil(len(values) * 0.95) - 1],
        "max": values[-1],
    }


def lexical_tokens(text):
    return sum(1 for _ in re.finditer(r"\w+|[^\w\s]", text))


def evaluate(storage, scope, config):
    storage.prepare_context(scope, config)
    rows = storage.chunks(scope, config, " ORDER BY f.file_key,c.start_byte,c.end_byte,c.id")
    with storage.catalog.connection() as db:
        sizes = db.execute(
            """SELECT coalesce(sum(r.size_bytes),0),
            coalesce(sum(CASE WHEN f.status='parsed' THEN r.size_bytes ELSE 0 END),0)
            FROM repository_files r LEFT JOIN kb_files f ON f.repo=r.repository_id AND f.sha=r.commit_sha
            AND f.path=r.path AND f.strategy=? WHERE r.repository_id=? AND r.commit_sha=? AND r.kind='file'""",
            (scope[2], *scope[:2]),
        ).fetchone()
        attempts = db.execute(
            """SELECT a.usage_cost,a.reserved_tokens,t.latency_ms,count(*) AS members
            FROM kb_request_metrics t JOIN kb_attempts a ON a.id=t.attempt
            JOIN kb_attempt_chunks m ON m.attempt_id=a.id JOIN kb_chunks c ON c.id=m.chunk_id
            JOIN kb_files f USING(file_key)
            WHERE f.repo=? AND f.sha=? AND f.strategy=? AND t.profile=? AND t.selection=?
            AND t.latency_ms IS NOT NULL GROUP BY a.id""",
            (*scope, config.profile, config.context_key),
        ).fetchall()
    covered = summary_tokens = source_tokens = duplicate_chunks = 0
    lengths, descriptions, seen = [], [], set()
    for _, file_rows in groupby(rows, key=lambda r: r["file_key"]):
        right, blob = 0, None
        for row in file_rows:
            a, b = row["start_byte"], row["end_byte"]
            lengths.append(b - a)
            covered += max(0, b - max(right, a))
            right = max(right, b)
            key = row["content_hash"]
            duplicate_chunks += key in seen
            seen.add(key)
            if row["summary_status"] == "success":
                if blob is None:
                    blob = storage.blob(scope[0], row["blob"])
                summary = json.loads(row["description"])
                descriptions.append(len(summary["description"]))
                summary_tokens += lexical_tokens(" ".join([summary["description"], *summary["keywords"]]))
                source_tokens += lexical_tokens(blob[a:b].decode())
    members = sum(row["members"] for row in attempts)
    metered = [row for row in attempts if row["reserved_tokens"] == 0]
    measured_members = sum(row["members"] for row in metered)
    return dict(
        tracked_bytes=sizes[0],
        parsed_bytes=sizes[1],
        covered_bytes=covered,
        coverage=covered / sizes[1] if sizes[1] else None,
        chunk_bytes=distribution(lengths),
        overlapping_bytes=sum(lengths) - covered,
        duplicate_chunks=duplicate_chunks,
        description_chars=distribution(descriptions),
        summary_tokens=summary_tokens,
        summarized_source_tokens=source_tokens,
        summary_source_ratio=summary_tokens / source_tokens if source_tokens else None,
        measured_requests=len(attempts),
        attempted_chunks=members,
        metered_chunks=measured_members,
        avg_cost_usd=sum(r["usage_cost"] for r in metered) / measured_members if measured_members else None,
        avg_latency_ms=sum(r["latency_ms"] for r in attempts) / members if members else None,
    )
