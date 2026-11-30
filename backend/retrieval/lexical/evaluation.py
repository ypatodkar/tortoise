"""User-authored, snapshot-bound location judgments and macro-averaged metrics."""

import json
from .storage import connection


def save(storage, scope, query, targets):
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise ValueError("Enter a benchmark query of 1–512 characters.")
    if not isinstance(targets, list) or not 1 <= len(targets) <= 200:
        raise ValueError("Provide at least one labeled location (up to 200).")
    cleaned = []
    seen = set()
    for t in targets:
        if not isinstance(t, dict):
            raise ValueError("Each judgment needs a file path and relevance label.")
        path, symbol, a, b, label = (
            t.get(k) for k in ("path", "symbol", "start_line", "end_line", "label")
        )
        if (
            not isinstance(path, str)
            or not path.strip()
            or len(path) > 4096
            or type(label) is not int
            or not 0 <= label <= 3
        ):
            raise ValueError("Supply a file path and an integer relevance label from 0 to 3.")
        if symbol is not None and (not isinstance(symbol, str) or len(symbol) > 2048):
            raise ValueError("Invalid symbol.")
        if (a, b) != (None, None) and (type(a) is not int or type(b) is not int or not 1 <= a <= b):
            raise ValueError("Supply both line numbers as a positive inclusive range.")
        key = (path, symbol or None, a, b)
        if key in seen:
            raise ValueError("A location may have only one label per query.")
        seen.add(key)
        cleaned.append(dict(zip(("path", "symbol", "start_line", "end_line", "label"), (*key, label))))
    with connection(storage.control) as db:
        db.execute(
            """INSERT INTO benchmarks(repo,sha,query,targets) VALUES(?,?,?,?)
            ON CONFLICT(repo,sha,query) DO UPDATE SET targets=excluded.targets""",
            (scope.repo, scope.sha, query.strip(), json.dumps(cleaned)),
        )


def dataset(storage, scope):
    with connection(storage.control, readonly=True) as db:
        return [
            dict(id=r["id"], query=r["query"], targets=json.loads(r["targets"]))
            for r in db.execute(
                "SELECT * FROM benchmarks WHERE repo=? AND sha=? ORDER BY id", (scope.repo, scope.sha)
            )
        ]


def metrics(results, targets, k):
    positives = [t for t in targets if t["label"] > 0]
    matched, credited = set(), []
    reciprocal = 0.0
    for rank, r in enumerate(results[:k], 1):
        if any(
            r["path"] == p["path"]
            and r["start_line"] <= p["end_line"]
            and p["start_line"] <= r["end_line"]
            for p in credited
        ):
            continue
        for i, t in enumerate(positives):
            if (
                i in matched
                or r["path"] != t["path"]
                or (t.get("symbol") and r["symbol"] != t["symbol"])
            ):
                continue
            if t.get("start_line") is not None and (
                r["end_line"] < t["start_line"] or r["start_line"] > t["end_line"]
            ):
                continue
            matched.add(i)
            credited.append(r)
            if not reciprocal:
                reciprocal = 1 / rank
            break
    return dict(
        precision=len(matched) / k,
        recall=len(matched) / len(positives) if positives else None,
        mrr=reciprocal,
    )
