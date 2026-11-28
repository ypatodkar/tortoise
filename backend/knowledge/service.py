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
from .enrichment import Description, Provider, RateLimit
from .storage import Storage
from .structure import analyze, classify, clean


class Knowledge:
    def __init__(self, ingestion, provider=Provider):
        self.ingestion = ingestion
        self.db = Storage(ingestion.catalog)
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
        rows = self.db.chunks(scope, config, " ORDER BY f.path,c.start_byte,c.id")
        pending = {}
        with operation(Operation.CACHE) as cache:
            for row in rows:
                if row["summary_status"] != "success":
                    pending[(row["content_hash"], row["context_hash"])] = row
            cache.cache_hits, cache.cache_misses = len(rows) - len(pending), len(pending)
        if not pending:
            return
        client = self.provider()
        read = lru_cache(maxsize=8)(self.blob)
        try:
            stop = Event()
            with ThreadPoolExecutor(max_workers=config.concurrency) as workers:
                futures = [
                    workers.submit(copy_context().run, self.summarize, row, config, client, read, stop)
                    for row in pending.values()
                ]
                for future in futures:
                    future.result()
        finally:
            client.close()

    def summarize(self, row, config, client, read, stop):
        if stop.is_set():
            return
        with operation(Operation.SUMMARY) as span:
            source = read(row["repo"], row["blob"])[row["start_byte"] : row["end_byte"]].decode()
            for retry in range(config.retries + 1):
                attempt = self.db.reserve(row, config)
                if attempt is None:
                    span.outcome = Outcome.REJECTED
                    return
                usage = None
                try:
                    self.rate.wait(config.rpm)
                    response = client.generate(config, row["context"], source)
                    if response.usage:
                        usage = response.usage.input_tokens, response.usage.output_tokens
                        span.input_tokens = (span.input_tokens or 0) + usage[0]
                        span.output_tokens = (span.output_tokens or 0) + usage[1]
                        span.usage_cost_usd = config.price(span.input_tokens, span.output_tokens)
                    if response.status != "completed":
                        raise ValueError("Incomplete response")
                    desc = Description.model_validate_json(response.output_text)
                except Exception as exc:
                    http = getattr(exc, "status_code", 0)
                    transient = isinstance(exc, APIConnectionError) or (
                        isinstance(exc, APIStatusError) and (http in (408, 409, 429) or http >= 500)
                    )
                    # A network timeout or unmetered response can already have incurred a charge.
                    uncertain = usage is None and (not http or http == 408 or http >= 500)
                    reason = f"http_{http}" if http else ("unconfirmed" if uncertain else "invalid_output")
                    self.db.finish(attempt, row, config, "failed", usage, uncertain=uncertain, reason=reason)
                    if http in (400, 401, 403, 404) or getattr(exc, "code", None) == "insufficient_quota":
                        stop.set()
                        transient = False
                    if transient and retry < config.retries:
                        time.sleep(min(2**retry, 8))
                        continue
                    span.outcome = Outcome.FAILED
                    return
                self.db.finish(
                    attempt, row, config, "success", usage, desc.model_dump_json(), uncertain=usage is None
                )
                return

    def detail(self, scope, config, chunk_id):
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
            attempts=self.db.attempts(row["id"]),
            facts=[f for f in facts if f["start_byte"] < end and f["end_byte"] > start],
            description=json.loads(row["description"]) if row["description"] else None,
        )
        return row
