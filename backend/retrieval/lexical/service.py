"""Reusable in-process service. Only the HTTP adapter depends on Flask."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Lock

from filelock import FileLock, Timeout
from observability.tracing import Operation, operation
from . import evaluation, indexer, retriever
from .source import MissingChunks
from .storage import CONFIGS, DEFAULT_WEIGHTS, Storage, connection, table
from .tokenizer import TOKENIZERS


class NotReady(ValueError):
    pass


class Busy(ValueError):
    pass


class LexicalService:
    def __init__(self, source, root):
        self.source = source
        self.storage = Storage(root)
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="lexical")
        self._init = Lock()
        self._initialized = False

    def initialize(self):
        with self._init:
            if not self._initialized:
                self.storage.initialize()
                self._initialized = True

    def lock(self, scope):
        return FileLock(str(self.storage.path(scope)) + ".lock", timeout=0, thread_local=False)

    def status(self, scope):
        self.initialize()
        state = self.storage.state(scope)
        if state["state"] in ("building", "updating", "rebuilding", "deleting"):
            try:
                with self.lock(scope):
                    state = self.storage.state(scope)
                    if state["state"] in ("building", "updating", "rebuilding", "deleting"):
                        self.storage.job(
                            scope,
                            "interrupted",
                            state["processed"],
                            state["total"],
                            "Indexing was interrupted. Refresh to resume from the last publication.",
                        )
                        state = self.storage.state(scope)
            except Timeout:
                pass
        return {
            **state,
            "publication": self.storage.publication(scope),
            "fields": CONFIGS,
            "weights": DEFAULT_WEIGHTS,
        }

    def maintain(self, scope, action, *, background=False, user_ref=None, repo_ref=None):
        states = {
            "build": "building",
            "refresh": "updating",
            "rebuild": "rebuilding",
            "delete": "deleting",
        }
        if action not in states:
            raise ValueError("Unknown index operation.")
        self.initialize()
        lock = self.lock(scope)
        try:
            lock.acquire()
        except Timeout as exc:
            raise Busy("An index operation is already running.") from exc
        try:
            self.storage.job(scope, states[action])
            if background:
                self.executor.submit(
                    copy_context().run,
                    self._run,
                    scope,
                    action,
                    states[action],
                    lock,
                    user_ref,
                    repo_ref,
                )
                return
        except BaseException:
            lock.release()
            raise
        return self._run(scope, action, states[action], lock, user_ref, repo_ref)

    def _run(self, scope, action, state, lock, user_ref, repo_ref):
        try:
            with operation(
                {
                    "build": Operation.LEX_BUILD,
                    "rebuild": Operation.LEX_BUILD,
                    "refresh": Operation.LEX_UPDATE,
                    "delete": Operation.LEX_DELETE,
                }[action],
                user_ref=user_ref,
                repo_ref=repo_ref,
            ) as span:
                if action == "delete":
                    path = self.storage.path(scope)
                    if path.exists():
                        with connection(path) as db:
                            db.execute("BEGIN IMMEDIATE")
                            for config in CONFIGS:
                                for tok in TOKENIZERS:
                                    db.execute(f"DROP TABLE IF EXISTS {table(config, tok)}")
                            db.execute("DROP TABLE IF EXISTS docs")
                            db.execute("DROP TABLE IF EXISTS publication")
                            db.commit()
                            db.execute("VACUUM")
                    self.storage.job(scope, "absent")
                    return
                result = indexer.synchronize(
                    self.storage,
                    self.source,
                    scope,
                    action == "rebuild",
                    lambda n, total: self.storage.job(scope, state, n, total),
                )
                span.item_count, span.latency_ms = result["chunks"], result["duration_ms"]
                self.storage.job(scope, "ready", result["chunks"], result["chunks"])
                return result
        except Exception as exc:
            msg = "Index operation failed. Check the local snapshot and retry."
            if isinstance(exc, (MissingChunks, NotReady)):
                msg = str(exc)
            elif isinstance(exc, sqlite3.OperationalError) and (
                "contentless_delete" in str(exc) or "no such module" in str(exc)
            ):
                msg = "Lexical indexing requires SQLite 3.43 or newer with FTS5 enabled."
            self.storage.job(scope, "failed", error=msg)
            raise
        finally:
            lock.release()

    def _open(self, scope):
        if not self.storage.path(scope).exists():
            raise NotReady("Build the lexical index for this snapshot first.")
        return connection(self.storage.path(scope), readonly=True)

    @staticmethod
    def _snapshot(db):
        db.execute("BEGIN")
        if (
            not db.execute("SELECT 1 FROM sqlite_master WHERE name='publication'").fetchone()
            or not db.execute("SELECT 1 FROM publication WHERE id=1").fetchone()
        ):
            raise NotReady("Build the lexical index for this snapshot first.")

    def search(
        self,
        scope,
        query,
        *,
        configurations=("D",),
        tokenizer="code",
        k=10,
        weights=None,
        exact=False,
        user_ref=None,
        repo_ref=None,
    ):
        if (
            not isinstance(configurations, (list, tuple))
            or not configurations
            or len(configurations) > len(CONFIGS)
        ):
            raise ValueError("Select one or more configurations.")
        if (
            not all(isinstance(c, str) and c in CONFIGS for c in configurations)
            or tokenizer not in TOKENIZERS
        ):
            raise ValueError("Unknown retrieval configuration or tokenizer.")
        self.initialize()
        with self._open(scope) as db:
            self._snapshot(db)
            return [
                retriever.search(
                    db,
                    scope,
                    self.source.reader(scope),
                    query,
                    c,
                    tokenizer,
                    k,
                    {} if weights is None else weights,
                    exact,
                    user_ref=user_ref,
                    repo_ref=repo_ref,
                )
                for c in dict.fromkeys(configurations)
            ]

    def benchmarks(self, scope):
        self.initialize()
        return evaluation.dataset(self.storage, scope)

    def save_benchmark(self, scope, query, targets):
        self.initialize()
        evaluation.save(self.storage, scope, query, targets)

    def evaluate(self, scope, *, tokenizer="code", k=10, weights=None, user_ref=None, repo_ref=None):
        weights = retriever.validate(k, {} if weights is None else weights)
        if tokenizer not in TOKENIZERS:
            raise ValueError("Unknown tokenizer.")
        cases = self.benchmarks(scope)
        if not cases:
            raise ValueError("Save a labeled benchmark query before evaluating.")
        output = {}
        with self._open(scope) as db:
            self._snapshot(db)
            for c in ("A", "B", "C", "D"):
                with operation(Operation.LEX_EVALUATE, user_ref=user_ref, repo_ref=repo_ref) as span:
                    span.configuration = c
                    details = []
                    for case in cases:
                        run = retriever.search(
                            db, scope, self.source.reader(scope), case["query"], c, tokenizer, k, weights
                        )
                        scores = evaluation.metrics(run["results"], case["targets"], k)
                        details.append(dict(id=case["id"], **scores, latency_ms=run["latency_ms"]))
                    means = {}
                    for key in ("precision", "recall", "mrr", "latency_ms"):
                        values = [r[key] for r in details if r[key] is not None]
                        means[key] = sum(values) / len(values) if values else None
                        setattr(span, key, means[key])
                    span.item_count = len(details)
                    output[c] = dict(**means, queries=details)
        return output
