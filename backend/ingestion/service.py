"""Asynchronous onboarding. No dependency on Flask, GitHub sessions or webhook handling."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from filelock import FileLock, Timeout

from observability.tracing import Operation, operation
from . import git
from .catalog import Catalog

ACTIVE = {"queued", "cloning", "fetching", "checking_out", "discovering", "saving"}


@dataclass(frozen=True)
class Repository:
    id: int
    name: str
    default_branch: str
    remote: str
    description: str = ""


class Ingestion:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.catalog = Catalog(self.root / "catalog.sqlite3")
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tortoise-ingestion")
        self._initialized = False
        self._init_lock = Lock()

    def initialize(self):
        with self._init_lock:
            if not self._initialized:
                self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
                self.catalog.initialize()
                self._initialized = True

    def _lock(self, repo_id):
        # The OS releases this on process exit. The worker takes ownership of
        # the request thread's acquired lock; independent API processes share it.
        return FileLock(self.root / f"{repo_id}.lock", thread_local=False, timeout=0)

    def status(self, repo_id):
        self.initialize()
        row = self.catalog.get(repo_id)
        if row and row["status"] in ACTIVE:
            try:
                with self._lock(repo_id):
                    row = self.catalog.get(repo_id)
                    if row["status"] in ACTIVE:
                        self.catalog.stage(repo_id, "failed", "Sync was interrupted. Retry to resume.")
                        row = self.catalog.get(repo_id)
            except Timeout:
                pass
        return row

    def start(self, repo, token, *, user_ref=None, repo_ref=None):
        self.initialize()
        lock = self._lock(repo.id)
        try:
            lock.acquire()
        except Timeout:
            return  # A queued or running job already covers this ID.
        try:
            self.catalog.enqueue(repo)
            self.executor.submit(self._run, repo, token, lock, user_ref, repo_ref)
        except Exception:
            lock.release()
            raise

    def _run(self, repo, token, lock, user_ref, repo_ref):
        try:
            with operation(Operation.INGESTION, user_ref=user_ref, repo_ref=repo_ref):
                self._sync(repo, token)
        except Exception:
            # Never log Git output, tokens, worktree paths or repository data.
            self.catalog.stage(repo.id, "failed", "Sync failed. Check repository access and available disk space, then retry.")
        finally:
            lock.release()

    def _sync(self, repo, token):
        directory = self.root / str(repo.id)
        directory.mkdir(mode=0o700, exist_ok=True)
        store = directory / "repository.git"
        previous = self.catalog.get(repo.id)
        fresh = not store.exists()
        self.catalog.stage(repo.id, "cloning" if fresh else "fetching")
        def progress(percent):
            self.catalog.receiving(repo.id, percent)

        with operation(Operation.CLONE if fresh else Operation.SYNC):
            if fresh:
                git.clone(directory, repo.remote, token, progress=progress)
            sha = git.revision(store, repo.remote, repo.default_branch, token, fresh=fresh, progress=progress)

        path = directory / "checkouts" / sha if sha else store
        files = None
        if sha and (sha != previous["commit_sha"] or not path.is_dir()):
            self.catalog.stage(repo.id, "checking_out")
            with operation(Operation.CHECKOUT):
                path.parent.mkdir(exist_ok=True)
                git.checkout(store, path)
            self.catalog.stage(repo.id, "discovering")
            with operation(Operation.DISCOVERY) as observation:
                files = git.inventory(store, sha, path)
                observation.item_count = len(files)
        self.catalog.stage(repo.id, "saving")
        with operation(Operation.PERSIST) as observation:
            self.catalog.publish(repo, path, sha, files)
            observation.item_count = len(files) if files is not None else 0

        # Clean older and interrupted worktrees only after publishing a complete snapshot.
        checkouts = directory / "checkouts"
        try:
            for old in checkouts.glob("*"):
                if old != path and old.is_dir() and not old.is_symlink():
                    git.remove_checkout(store, old)
        except (git.GitError, OSError):
            pass  # Publication succeeded. A later sync can repeat cleanup.
