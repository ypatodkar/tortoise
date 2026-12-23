"""Local embedding retrieval. Embeddings are computed once by `embed` and cached by content, so
changes in one repository share most of their work and evaluation never loads the model.

The query is the diff, as for BM25 and Jev. A candidate is embedded as its path, symbol and code.
Scores are cosine similarities; every candidate is ranked.
"""

import hashlib
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np


def fragment_text(c):
    return f"{c.path}\n{c.symbol or ''}\n{c.content}"


def key(model, kind, text):
    return hashlib.sha1(f"{model}\0{kind}\0{text}".encode()).hexdigest()


class MissingEmbeddings(RuntimeError):
    pass


class EmbeddingStore:
    """{key: (float16 vector, encode ms)}; the ms is this text's share of its batch."""

    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, timeout=60, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS vectors(key TEXT PRIMARY KEY, vector BLOB NOT NULL, ms REAL)")

    def missing(self, keys):
        have = set()
        with self.lock:
            for i in range(0, len(keys), 900):
                part = keys[i : i + 900]
                have |= {r[0] for r in self.db.execute(
                    f"SELECT key FROM vectors WHERE key IN ({','.join('?' * len(part))})", part)}
        return [k for k in dict.fromkeys(keys) if k not in have]

    def get(self, keys):
        """(matrix in the order of `keys`, total encode ms). Raises if any is missing."""
        found = {}
        with self.lock:
            unique = list(dict.fromkeys(keys))
            for i in range(0, len(unique), 900):
                part = unique[i : i + 900]
                for k, blob, ms in self.db.execute(
                        f"SELECT key, vector, ms FROM vectors WHERE key IN ({','.join('?' * len(part))})", part):
                    found[k] = (blob, ms or 0.0)
        if len(found) < len(unique):
            raise MissingEmbeddings(f"{len(unique) - len(found)} embeddings missing; run `embed` first")
        matrix = np.stack([np.frombuffer(found[k][0], dtype=np.float16) for k in keys]) if keys else np.zeros((0, 1))
        return matrix.astype(np.float32), sum(found[k][1] for k in unique)

    def put(self, rows):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.executemany("INSERT OR REPLACE INTO vectors VALUES(?,?,?)",
                                [(k, np.asarray(v, dtype=np.float16).tobytes(), ms) for k, v, ms in rows])
            self.db.execute("COMMIT")

    def count(self):
        with self.lock:
            return self.db.execute("SELECT count(*) FROM vectors").fetchone()[0]

    def close(self):
        self.db.close()


class Embedder:
    def __init__(self, config, device=None):
        import torch
        from sentence_transformers import SentenceTransformer

        device = device or ("mps" if torch.backends.mps.is_available() else "cpu")
        self.c = config
        # float32 on CPU: its vectors match those made in float16 on a GPU (cosine >= 0.999); the
        # model's default bfloat16 does not as closely.
        kwargs = {"model_kwargs": {"dtype": torch.float32}} if device == "cpu" else {}
        self.model = SentenceTransformer(config.semantic_model, device=device, **kwargs)
        if device != "cpu":
            self.model.half()

    def encode(self, texts, tokens):
        """[(vector, ms)] in input order, longest batches first so memory peaks early."""
        self.model.max_seq_length = tokens
        order = sorted(range(len(texts)), key=lambda i: -len(texts[i]))
        out = [None] * len(texts)
        b = self.c.semantic_batch
        for s in range(0, len(order), b):
            idx = order[s : s + b]
            start = time.perf_counter()
            vectors = self.model.encode([texts[i] for i in idx], batch_size=b, normalize_embeddings=True,
                                        convert_to_numpy=True, show_progress_bar=False)
            ms = (time.perf_counter() - start) * 1000
            weight = sum(min(len(texts[i]), tokens * 4) for i in idx) or 1
            for i, v in zip(idx, vectors):
                out[i] = (v, ms * min(len(texts[i]), tokens * 4) / weight)
        return out


def plan(config, diffs_and_pools):
    """Texts to embed for the given [(diff, candidates)], as {key: (text, tokens)}."""
    m, todo = config.semantic_model, {}
    for diff, pool in diffs_and_pools:
        todo[key(m, "query", diff)] = (diff, config.semantic_query_tokens)
        for c in pool:
            text = fragment_text(c)
            todo[key(m, "fragment", text)] = (text, config.semantic_fragment_tokens)
    return todo


class SemanticScorer:
    name = "semantic"

    def __init__(self, config, store):
        self.c, self.store = config, store

    def rank(self, diff, candidates, timings):
        from .scorers import order, ranking
        m = self.c.semantic_model
        vectors, index_ms = self.store.get([key(m, "fragment", fragment_text(c)) for c in candidates])
        query, query_ms = self.store.get([key(m, "query", diff)])
        start = time.perf_counter()
        scores = vectors @ query[0] if len(candidates) else []
        ranked = order([(c, float(s)) for c, s in zip(candidates, scores)])
        # Indexing the repository happens before review; the query is embedded at review time.
        return ranking(ranked, {"query_embedding": query_ms, "rank": (time.perf_counter() - start) * 1000},
                       detail={"offline": {"index_embedding": index_ms}})
