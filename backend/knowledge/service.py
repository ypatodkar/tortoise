"""Resumable local indexing and explicitly authorized enrichment."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from threading import Event, Lock
from contextvars import copy_context

from filelock import FileLock, Timeout
from openai import APIConnectionError, APIStatusError

from backend.ingestion import git
from observability.tracing import Operation, Outcome, operation
from .context import shared_header
from .enrichment import Provider, RateLimit, plan_requests, validated_results
from .storage import Storage
from .structure import analyze, classify, clean


class Knowledge:
    def __init__(self, ingestion, provider=Provider):
        self.ingestion = ingestion
        self.db = Storage(ingestion.catalog, self.blob)
        self.provider = provider
        self.jobs = ThreadPoolExecutor(max_workers=2, thread_name_prefix="knowledge")
        self.rate = RateLimit()
        self._init = Lock()
        self.initialized = False

    def initialize(self):
        with self._init:
            if not self.initialized:
                self.ingestion.initialize()
                self.db.initialize()
                self.initialized = True

    def blob(self, repo, oid):
        store = self.ingestion.root / str(repo) / "repository.git"
        return git.git("cat-file", "blob", oid, cwd=store).stdout

    def lock(self, repo):
        return FileLock(self.ingestion.root / f"{repo}.knowledge.lock", thread_local=False, timeout=0)

    def preview(self, scope, config):
        self.initialize()
        result = self.db.preview(scope, config)
        if result["status"] in ("indexing", "enriching"):
            try:
                with self.lock(scope[0]):
                    result = self.db.preview(scope, config)
                    if result["status"] in ("indexing", "enriching"):
                        self.db.recover(scope[0])
                        self.db.job(scope, "interrupted")
                        result = self.db.preview(scope, config)
            except Timeout:
                pass
        return result

    def start(self, scope, config, action, *, authorized=False, user_ref=None, repo_ref=None):
        self.initialize()
        if action not in ("preview", "enrich") or (action == "enrich" and not authorized):
            raise ValueError("Explicit source transfer authorization is required.")
        lock = self.lock(scope[0])
        try:
            lock.acquire()
        except Timeout:
            return False
        try:
            self.db.recover(scope[0])
            self.db.job(scope, "indexing" if action == "preview" else "enriching")
            self.jobs.submit(self.run, scope, config, action, lock, user_ref, repo_ref)
        except BaseException:
            lock.release()
            raise
        return True

    def run(self, scope, config, action, lock, user_ref, repo_ref):
        try:
            with operation(Operation.INDEX, user_ref=user_ref, repo_ref=repo_ref) as root:
                if action == "preview":
                    for file in self.db.todo(scope):
                        self.index_file(scope, config, file)
                else:
                    self.enrich(scope, config)
                with operation(Operation.ESTIMATE) as span:
                    result = self.db.preview(scope, config)
                    span.input_tokens = result["estimated_input"]
                    span.output_tokens = result["estimated_output"]
                    span.estimated_cost_usd = result["estimated_cost"]
                    span.planned_requests = result["estimated_requests"]
                status = "ready"
                if action == "enrich" and result["summaries"] < result["chunks"]:
                    status = "partial"
                if result["parse_failures"] or result["summary_failures"]:
                    root.outcome = Outcome.FAILED
                self.db.job(scope, status)
        except Exception:
            self.db.job(scope, "failed")
        finally:
            lock.release()

    def index_file(self, scope, config, file):
        lang, reason = classify(file, config.file_bytes)
        status = "skipped"
        result = ([], [], [], [])
        if not reason:
            try:
                source = self.blob(scope[0], file["blob_hash"])
                header = source[:2048].lower()
                if b"\0" in source or any(
                    mark in header
                    for mark in (
                        b"@generated",
                        b"code generated",
                        b"auto-generated",
                        b"automatically generated",
                    )
                ):
                    reason = "generated or binary"
                else:
                    result = analyze(source, lang, config.chunk_bytes)
                    status = "parsed"
            except (ValueError, RecursionError, git.GitError):
                status, reason = "failed", "unreadable blob, encoding or syntax"
        self.db.save_file(scope, file, lang, status, reason, result)

    def enrich(self, scope, config):
        self.db.prepare_context(scope, config)
        rows = self.db.chunks(scope, config, " ORDER BY f.path,c.start_byte,c.id")
        with operation(Operation.CACHE) as cache:
            groups, oversized = plan_requests(rows, config)
            cache.cache_hits = sum(row["summary_status"] == "success" for row in rows)
            cache.cache_misses = sum(map(len, groups)) + len(oversized)
        if not groups:
            return
        client = self.provider()
        read = lru_cache(maxsize=8)(self.blob)
        try:
            stop = Event()
            with ThreadPoolExecutor(max_workers=config.concurrency) as workers:
                futures = [
                    workers.submit(copy_context().run, self.summarize, group, config, client, read, stop)
                    for group in groups
                ]
                for future in futures:
                    future.result()
        finally:
            client.close()

    def summarize(self, rows, config, client, read, stop, retry=0):
        while rows and not stop.is_set():
            blob = read(rows[0]["repo"], rows[0]["blob"])
            sources = [blob[row["start_byte"]:row["end_byte"]].decode() for row in rows]
            attempt = self.db.reserve(rows, config)
            if attempt is None:
                # A smaller request may still fit the repository's remaining budget.
                if len(rows) > 1:
                    middle = len(rows) // 2
                    self.summarize(rows[:middle], config, client, read, stop, retry)
                    self.summarize(rows[middle:], config, client, read, stop, retry)
                return
            self.rate.wait(config.rpm)
            if stop.is_set():
                self.db.finish(attempt, rows, config, {}, "cancelled", None)
                return
            if config.context_mode == "additional":
                # Only the selected excerpts cross the provider boundary.
                rows = [dict(rows[0], request_header=shared_header(rows, blob)), *rows[1:]]
            rows, retryable = self.request(attempt, rows, sources, config, client, stop)
            if not rows or not retryable or retry >= config.retries:
                return
            stop.wait(min(2**retry, 8))
            retry += 1

    def request(self, attempt, rows, sources, config, client, stop):
        valid, usage = {}, None
        retryable, uncertain = True, False
        with operation(Operation.SUMMARY) as span:
            span.request_count = 1
            span.group_size = len(rows)
            try:
                started = time.monotonic()
                response = client.generate(config, rows, sources)
                latency_ms = (time.monotonic() - started) * 1000
                if response.usage:
                    usage = response.usage.input_tokens, response.usage.output_tokens
                    span.input_tokens, span.output_tokens = usage
                    span.usage_cost_usd = config.price(*usage)
                uncertain = usage is None
                valid, invalid = validated_results(
                    response.output_text, rows, incomplete=response.status == "incomplete"
                )
                status = "invalid_output" if invalid or response.status != "completed" else "success"
                if response.status == "incomplete":
                    details = getattr(response, "incomplete_details", None)
                    status = "output_limit" if getattr(details, "reason", None) == "max_output_tokens" else "incomplete_output"
                elif invalid and valid:
                    status = "partial_output"
            except Exception as exc:
                latency_ms = (time.monotonic() - started) * 1000
                http = getattr(exc, "status_code", 0)
                retryable = isinstance(exc, APIConnectionError) or (
                    isinstance(exc, APIStatusError) and (http in (408, 409, 429) or http >= 500)
                )
                uncertain = usage is None and (not http or http == 408 or http >= 500)
                status = f"http_{http}" if http else "unconfirmed"
                if http:
                    span.http_status = http
                if getattr(exc, "code", None) == "insufficient_quota":
                    status = "insufficient_quota"
                if http in (400, 401, 403, 404) or status == "insufficient_quota":
                    stop.set()
                    retryable = False
            if status != "success":
                span.outcome = Outcome.FAILED
            pending = [row for row in rows if row["id"] not in valid]
            span.failed_chunks = len(pending)
            span.failure_rate = len(pending) / len(rows)
            self.db.finish(attempt, rows, config, valid, status, usage, uncertain=uncertain, latency_ms=latency_ms)
            if status == "output_limit" and len(pending) == 1:
                pending = [dict(pending[0], retry_output_limit=True)]
            return pending, retryable

    def detail(self, scope, config, chunk_id):
        self.db.prepare_context(scope, config)
        rows = self.db.chunks(scope, config, " AND c.id=?", (chunk_id,))
        if not rows:
            return None
        row = rows[0]
        facts, comments = self.db.file_data(row["file_key"])
        start, end = row["start_byte"], row["end_byte"]
        source = self.blob(scope[0], row["blob"])
        row.update(
            original=source[start:end].decode(),
            cleaned=clean(source, comments, start, end).decode(),
            attempts=self.db.attempts(row["id"], config),
            facts=[f for f in facts if f["start_byte"] < end and f["end_byte"] > start],
            description=json.loads(row["description"]) if row["description"] else None,
        )
        return row
