"""Exact cosine over unit-length Float32 vectors, with deterministic tie-breaking."""

import json
import time
from heapq import nsmallest
import numpy as np
from observability.tracing import Operation, operation


def rank(storage, source, scope, key, query_vector, k):
    if type(k) is not int or not 1 <= k <= 100:
        raise ValueError("Choose a result limit from 1 to 100.")
    with operation(Operation.SEM_RANK) as span, storage.db(scope.repo) as db:
        start = time.perf_counter()
        cursor = db.execute(
            """SELECT chunk,value FROM docs JOIN vectors USING(hash) WHERE scope=?""", (key,)
        )
        q = np.frombuffer(query_vector, dtype="<f4")
        best = []
        while rows := cursor.fetchmany(256):
            matrix = np.frombuffer(b"".join(r["value"] for r in rows), dtype="<f4").reshape(
                len(rows), q.size
            )
            scores = np.clip(matrix @ q, -1, 1)
            best = nsmallest(k, [*best, *((-float(s), r["chunk"]) for s, r in zip(scores, rows))])
        latency = (time.perf_counter() - start) * 1000
        span.latency_ms = latency
        span.item_count = len(best)
        read = source.reader(scope)
        hits = []
        for negative, chunk in best:
            doc = json.loads(
                db.execute(
                    "SELECT metadata FROM docs WHERE scope=? AND chunk=?", (key, chunk)
                ).fetchone()[0]
            )
            original, _ = read(doc)
            hits.append(dict(**doc, repo=scope.repo, sha=scope.sha, score=-negative, original=original))
        return hits, latency
