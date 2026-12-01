"""Local planning, explicitly authorized execution and snapshot publication."""

import time
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from threading import Lock
from filelock import Timeout
from observability.tracing import Operation, operation
from backend.retrieval.lexical.evaluation import metrics
from . import indexer, retriever
from .provider import MODELS, Provider, ProviderError, RateGate, VOYAGE_DIMENSIONS, VOYAGE_MODEL, VoyageProvider, digest
from .storage import Storage


class Busy(RuntimeError):
    pass


class ConsentError(ValueError):
    pass


class SemanticService:
    def __init__(self, source, root, budget, lexical, provider_factory=None, gate=None):
        self.source, self.storage, self.budget, self.lexical = source, Storage(root), budget, lexical
        self.provider_factory, self.gate = (
            provider_factory,
            gate or RateGate(self.storage.root / "rate.sqlite3"),
        )
        self._providers = {}
        self._provider_lock = Lock()
        self.workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="semantic")

    def provider(self, cfg):
        with self._provider_lock:
            if cfg.provider not in self._providers:
                factory = self.provider_factory or (VoyageProvider if cfg.provider == "voyage" else Provider)
                self._providers[cfg.provider] = factory()
            return self._providers[cfg.provider]

    def status(self, scope, cfg):
        key = self.storage.key(scope, cfg)
        state = self.storage.status(scope.repo, key)
        if state["state"] == "indexing":
            try:
                with self.storage.lock(scope.repo):
                    state = self.storage.status(scope.repo, key)
                    if state["state"] == "indexing":
                        self.storage.job(
                            scope.repo,
                            key,
                            "interrupted",
                            state["done"],
                            state["total"],
                            "Review a refresh to resume using cached vectors.",
                        )
                        state = self.storage.status(scope.repo, key)
            except Timeout:
                pass
        return dict(
            **state,
            scope=asdict(scope),
            model=cfg.model,
            representation_version=cfg.identity[-1],
            dimensions=cfg.dimensions,
            discrete_dimensions={VOYAGE_MODEL: VOYAGE_DIMENSIONS},
            models={m: v[0] for m, v in MODELS.items()},
            usage=self.budget.usage(scope.repo, key),
        )

    def _plan(self, scope, cfg, kind, query=None):
        key = self.storage.key(scope, cfg)
        cases = []
        docs = []
        if kind == "index":
            docs, items = indexer.prepare(self.source, scope, cfg)
            target = [(d["chunk_id"], h, d["file_key"]) for d, h in docs]
        elif kind in ("query", "evaluation"):
            publication = self.storage.status(scope.repo, key)["publication"]
            if not publication:
                raise ValueError("Build the semantic index for this configuration first.")
            if not publication["chunks"]:
                raise ValueError(
                    "This semantic index contains no chunks. Refresh after structural indexing."
                )
            if kind == "evaluation":
                if not self.lexical.status(scope)["publication"]:
                    raise ValueError(
                        "Build the lexical index for this snapshot before comparing benchmarks."
                    )
                cases = self.lexical.benchmarks(scope)
                if not cases:
                    raise ValueError("Save a labeled benchmark query first.")
                texts = [case["query"] for case in cases]
            else:
                if not isinstance(query, str) or not query.strip() or len(query) > 512:
                    raise ValueError("Enter a query of 1–512 characters.")
                texts = [query.strip()]
            items = {}
            for text in texts:
                h = digest(("query", key, text))
                items[h] = indexer.Item(h, text, cfg.estimate_tokens(text))
            target = cases if cases else list(items)
        else:
            raise ValueError("Unknown embedding estimate.")
        cached = self.storage.cached(scope.repo, items)
        groups = list(indexer.batches((v for h, v in items.items() if h not in cached), cfg))
        if kind == "evaluation":
            groups = [[v] for group in groups for v in group]
        tokens = sum(v.tokens for group in groups for v in group)
        left = self.budget.remaining(scope.repo)
        summary = dict(
            kind=kind,
            provider=cfg.provider,
            total=len(docs) if kind == "index" else len(items),
            cache_hits=len(cached),
            cache_misses=len(items) - len(cached),
            requests=len(groups),
            input_tokens=tokens,
            estimated_cost=cfg.cost(tokens),
            max_cost=cfg.cost(tokens) * (cfg.retries + 1),
            plan=digest((kind, key, target, sorted(cached), asdict(cfg), cfg.cost(1000000))),
            **left,
        )
        summary["fits"] = summary["estimated_cost"] <= left["available_cost"] and (
            left["available_tokens"] is None or tokens <= left["available_tokens"]
        )
        return summary, docs, items, groups, cases

    def preview(self, scope, cfg, kind, query=None):
        with operation(Operation.SEM_ESTIMATE) as span:
            summary = self._plan(scope, cfg, kind, query)[0]
            span.cache_hits, span.cache_misses = summary["cache_hits"], summary["cache_misses"]
            span.planned_requests, span.estimated_cost_usd = (
                summary["requests"],
                summary["estimated_cost"],
            )
            return summary

    @staticmethod
    def _review(plan, reviewed, authorized):
        if plan["cache_misses"] and authorized is not True:
            raise ConsentError("Authorize the transfer to the selected embedding provider first.")
        if reviewed != plan["plan"]:
            raise ValueError("The estimate has changed. Review a fresh estimate.")
        if not plan["fits"]:
            raise ValueError("The embedding estimate exceeds the remaining repository budget.")

    def _lock(self, scope):
        lock = self.storage.lock(scope.repo)
        try:
            lock.acquire()
        except Timeout:
            raise Busy("Another semantic operation is running for this repository.") from None
        return lock

    def build(self, scope, cfg, reviewed, authorized, *, background=False):
        start = time.perf_counter()
        lock = self._lock(scope)
        key = self.storage.key(scope, cfg)
        try:
            plan, docs, items, groups, _ = self._plan(scope, cfg, "index")
            self._review(plan, reviewed, authorized)
            provider = self.provider(cfg) if groups else None
            self.storage.job(scope.repo, key, "indexing", plan["cache_hits"], len(items))
            args = (scope, cfg, key, plan, docs, groups, provider, lock, start)
            if background:
                self.workers.submit(copy_context().run, self._build, *args)
                return
        except BaseException:
            lock.release()
            raise
        return self._build(*args)

    def _build(self, scope, cfg, key, plan, docs, groups, provider, lock, start):
        done = plan["cache_hits"]
        total = done + plan["cache_misses"]

        def progress(n):
            nonlocal done
            done += n
            self.storage.job(scope.repo, key, "indexing", done, total)

        try:
            with operation(Operation.SEM_BUILD) as span:
                span.cache_hits, span.cache_misses = plan["cache_hits"], plan["cache_misses"]
                span.estimated_cost_usd = plan["estimated_cost"]
                usage = indexer.generate(
                    self.storage,
                    self.budget,
                    provider,
                    self.gate,
                    scope,
                    key,
                    cfg,
                    groups,
                    "index",
                    progress,
                )
                stats = dict(
                    chunks=len(docs),
                    duration_ms=(time.perf_counter() - start) * 1000,
                    estimated_cost=plan["estimated_cost"],
                    cache_hits=plan["cache_hits"],
                    cache_misses=plan["cache_misses"],
                    updated_at=time.time(),
                    **usage,
                )
                self.storage.publish(scope, cfg, docs, stats)
                span.item_count, span.latency_ms, span.usage_cost_usd = (
                    len(docs),
                    stats["duration_ms"],
                    usage["cost"],
                )
                return stats
        except Exception as exc:
            msg = (
                str(exc)
                if isinstance(exc, (ValueError, ProviderError))
                else "Indexing failed. Review a refresh to retry unfinished inputs."
            )
            self.storage.job(scope.repo, key, "failed", done, total, msg)
            raise
        finally:
            lock.release()

    def delete(self, scope, cfg):
        lock = self._lock(scope)
        try:
            self.storage.delete(scope.repo, self.storage.key(scope, cfg))
        finally:
            lock.release()

    def _search(self, scope, cfg, key, item, k):
        start = time.perf_counter()
        with operation(Operation.SEM_QUERY) as span:
            cached = bool(self.storage.cached(scope.repo, [item.hash]))
            usage = {"cost": 0, "requests": 0, "input_tokens": 0}
            if not cached:
                usage = indexer.generate(
                    self.storage,
                    self.budget,
                    self.provider(cfg),
                    self.gate,
                    scope,
                    key,
                    cfg,
                    [[item]],
                    "query",
                )
            vector = self.storage.vector(scope.repo, item.hash)
            embed_ms = (time.perf_counter() - start) * 1000
            span.latency_ms, span.cache_hits, span.cache_misses = embed_ms, int(cached), int(not cached)
        hits, rank_ms = retriever.rank(self.storage, self.source, scope, key, vector, k)
        return dict(
            configuration="Semantic",
            results=hits,
            latency_ms=(time.perf_counter() - start) * 1000,
            embedding_ms=embed_ms,
            vector_search_ms=rank_ms,
            query_input_tokens=usage["input_tokens"],
            query_cost=usage["cost"],
            cache_hit=cached,
        )

    def execute_queries(self, scope, cfg, kind, query, k, reviewed, authorized):
        if type(k) is not int or not 1 <= k <= 100:
            raise ValueError("Choose a result limit from 1 to 100.")
        if kind not in ("query", "evaluation"):
            raise ValueError("Unknown search operation.")
        lock = self._lock(scope)
        try:
            # Freeze both publications during a benchmark run and read judgments exactly once.
            if kind == "evaluation":
                self.lexical.initialize()
                lex_lock = self.lexical.lock(scope)
                try:
                    lex_lock.acquire()
                except Timeout:
                    raise Busy("The lexical index is being updated.") from None
            try:
                plan, _, items, _, cases = self._plan(scope, cfg, kind, query)
                self._review(plan, reviewed, authorized)
                key = self.storage.key(scope, cfg)
                if kind == "query":
                    return self._search(scope, cfg, key, next(iter(items.values())), k)
                return self._evaluate(scope, cfg, key, k, cases, items)
            finally:
                if kind == "evaluation":
                    lex_lock.release()
        finally:
            lock.release()

    def _evaluate(self, scope, cfg, key, k, cases, items):
        data = {"Lexical": [], "Semantic": []}
        for case in cases:
            lexical = self.lexical.search(scope, case["query"], configurations=["D"], k=k)[0]
            item = items[digest(("query", key, case["query"]))]
            semantic = self._search(scope, cfg, key, item, k)
            for name, run in (("Lexical", lexical), ("Semantic", semantic)):
                data[name].append(
                    dict(
                        **metrics(run["results"], case["targets"], k),
                        latency_ms=run["latency_ms"],
                        query_cost=run.get("query_cost", 0),
                    )
                )
        result = {}
        for name, rows in data.items():
            with operation(Operation.SEM_EVAL) as span:
                means = {}
                for field in ("precision", "recall", "mrr", "latency_ms"):
                    values = [r[field] for r in rows if r[field] is not None]
                    means[field] = sum(values) / len(values) if values else None
                    setattr(span, field, means[field])
                span.item_count = len(rows)
                result[name] = dict(**means, query_cost=sum(r["query_cost"] for r in rows))
        usage = self.budget.usage(scope.repo, key).get("index", {})
        result["Semantic"].update(
            index_cost=usage.get("cost", 0),
            reserved_cost=usage.get("reserved", 0),
            storage_bytes=self.storage.status(scope.repo, key)["payload_bytes"],
        )
        result["Lexical"].update(
            index_cost=0,
            reserved_cost=0,
            storage_bytes=self.lexical.status(scope)["publication"]["size_bytes"],
        )
        return dict(queries=len(cases), k=k, methods=result)
