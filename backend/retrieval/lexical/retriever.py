"""Literal BM25 queries against an isolated corpus. Scores increase with relevance."""

import json
import math
import time
from dataclasses import asdict

from observability.tracing import Operation, operation
from .indexer import field_values
from .storage import CONFIGS, DEFAULT_WEIGHTS, table
from .tokenizer import matches_exact, field_tokens, query_terms


def validate(k, weights):
    if type(k) is not int or not 1 <= k <= 100:
        raise ValueError("Top K must be an integer between 1 and 100.")
    if not isinstance(weights, dict) or any(
        field not in DEFAULT_WEIGHTS
        or type(value) not in (int, float)
        or not 0 <= value <= 100
        or not math.isfinite(value)
        for field, value in weights.items()
    ):
        raise ValueError("Weights must be numbers between 0 and 100 for known fields.")
    return DEFAULT_WEIGHTS | weights


def search(
    db, scope, read, query, config, tokenizer, k, weights, exact=False, *, user_ref=None, repo_ref=None
):
    name = table(config, tokenizer)
    fields = CONFIGS[config]
    weights = validate(k, weights)
    if type(exact) is not bool:
        raise ValueError("Exact must be a boolean.")
    terms = query_terms(query, tokenizer, exact)
    active = [f for f in fields if weights[f] > 0]
    start = time.perf_counter()
    hits = []
    with operation(Operation.LEX_SEARCH, user_ref=user_ref, repo_ref=repo_ref) as span:
        span.configuration = config
        if terms and active:
            operator = " AND " if exact else " OR "
            match = (
                "{"
                + " ".join(active)
                + "} : ("
                + operator.join('"' + t.replace('"', '""') + '"' for t in terms)
                + ")"
            )
            params = [weights[f] for f in fields] + [match]
            sql = f"""SELECT d.data,bm25({name},{",".join("?" for _ in fields)}) AS rank
                FROM {name} JOIN docs d ON d.id={name}.rowid WHERE {name} MATCH ?
                ORDER BY rank,d.chunk_id"""
            if not exact:
                sql += " LIMIT ?"
                params.append(k)
            for row in db.execute(sql, params):
                doc = json.loads(row["data"])
                original, cleaned = read(doc)
                values = field_values(doc, original, cleaned)
                if exact and not any(
                    matches_exact(values[f], query.strip()) for f in active
                ):
                    continue
                matched = (
                    set(terms)
                    if exact
                    else {word.casefold() for f in active for word in field_tokens(values[f], tokenizer)}
                )
                hits.append(
                    {
                        **asdict(scope),
                        **doc,
                        "score": -row["rank"],
                        "original": original,
                        "matching_terms": [t for t in terms if t in matched],
                    }
                )
                if len(hits) == k:
                    break
        latency = (time.perf_counter() - start) * 1000
        span.item_count, span.latency_ms = len(hits), latency
    return dict(configuration=config, tokenizer=tokenizer, results=hits, latency_ms=latency)
