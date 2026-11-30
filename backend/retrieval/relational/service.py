"""In-process graph service. Readers see only committed graph generations."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from filelock import Timeout
from observability.tracing import Operation, operation
from . import evaluation, indexer, retriever
from .storage import Storage


class Busy(ValueError):
    pass


class RelationalService:
    def __init__(self, source, root):
        self.source, self.storage = source, Storage(root)
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="relational")

    def status(self, scope):
        state = self.storage.status(scope)
        if state["state"] == "indexing":
            try:
                with self.storage.lock(scope):
                    state = self.storage.status(scope)
                    if state["state"] == "indexing":
                        self.storage.job(
                            scope,
                            "interrupted",
                            state["done"],
                            state["total"],
                            "Refresh to resume graph indexing.",
                        )
                        state = self.storage.status(scope)
            except Timeout:
                pass
        return state

    def maintain(self, scope, action, *, background=False):
        if action not in ("build", "refresh", "delete"):
            raise ValueError("Unknown graph operation.")
        lock = self.storage.lock(scope)
        try:
            lock.acquire()
        except Timeout:
            raise Busy("Another graph index operation is running for this repository.") from None

        def run():
            try:
                with operation(Operation.REL_INDEX) as span:
                    if action == "delete":
                        self.storage.delete(scope)
                        return
                    stats = indexer.synchronize(self.storage, self.source, scope)
                    span.item_count = stats["symbols"]
                    span.latency_ms = stats["duration_ms"]
                    self.storage.job(scope, "ready", stats["files"], stats["files"])
                    return stats
            except Exception as exc:
                self.storage.job(
                    scope,
                    "failed",
                    error=str(exc)
                    if isinstance(exc, ValueError)
                    else "Graph indexing failed. Refresh to retry.",
                )
                raise
            finally:
                lock.release()

        try:
            self.storage.job(scope, "indexing")
            if background:
                self.executor.submit(copy_context().run, run)
                return
        except BaseException:
            lock.release()
            raise
        return run()

    def execute(self, scope, action, body):
        with self.storage.open(scope, write=action == "save_judgment") as db:
            if action == "judgments":
                return dict(cases=evaluation.cases(db, scope.sha))
            if action == "save_judgment":
                evaluation.save(db, scope.sha, body.get("case"))
                return dict(saved=True)
            if not db.execute("SELECT 1 FROM publications WHERE scope=?", (scope.key,)).fetchone():
                raise ValueError("Build the relational index for this snapshot first.")
            if action == "query":
                return retriever.query(db, self.source, scope, body)
            if action == "evaluate":
                return evaluation.evaluate(db, scope.sha)
            raise ValueError("Unknown relational action.")
