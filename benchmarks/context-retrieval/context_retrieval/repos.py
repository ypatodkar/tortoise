"""Blobless bare clones shared by a repository's instances, under a storage cap."""

import os
import shutil
import subprocess
import threading
from pathlib import Path

from .budget import revert

# Isolated from the operator's own git configuration, hooks, signing and LFS.
GIT_ENV = {
    "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_LFS_SKIP_SMUDGE": "1",
}


class RepoError(RuntimeError):
    pass


class StorageLimit(RepoError):
    pass


def git(cwd, *args, stdin=None, timeout=900):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | GIT_ENV
    p = subprocess.run(
        ["git", "-c", "core.quotePath=false", "-c", "core.hooksPath=/dev/null", "-C", str(cwd), *args],
        input=stdin, capture_output=True, timeout=timeout, env=env,
    )
    if p.returncode:
        raise RepoError(f"git {args[0]} failed: {p.stderr.decode(errors='replace').strip()[:300]}")
    return p.stdout


def size_gb(path):
    out = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True).stdout
    return int(out.split()[0]) / 1024**2 if out else 0.0


class RepoCache:
    def __init__(self, root, max_gb, min_free_gb, keep=False):
        self.root, self.max_gb, self.min_free_gb, self.keep = Path(root), max_gb, min_free_gb, keep
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock, self.active = threading.Lock(), set()

    def _bare(self, repo):
        return self.root / (repo.replace("/", "__") + ".git")

    def _enforce(self):
        with self.lock:
            idle = [p for p in self.root.glob("*.git") if p.name not in self.active]
            idle.sort(key=lambda p: p.stat().st_mtime)
            while True:
                used, free = size_gb(self.root), shutil.disk_usage(self.root).free / 1024**3
                if used <= self.max_gb and free >= self.min_free_gb:
                    return
                if not idle:
                    raise StorageLimit(
                        f"Repository cache {used:.1f} GB (limit {self.max_gb}), disk free {free:.1f} GB "
                        f"(minimum {self.min_free_gb})"
                    )
                shutil.rmtree(idle.pop(0))

    def acquire(self, instance):
        bare = self._bare(instance.repo)
        with self.lock:
            self.active.add(bare.name)
        self._enforce()
        if not bare.exists():
            partial = bare.with_suffix(".partial")
            shutil.rmtree(partial, ignore_errors=True)
            # Full history matters: diffctx's co-change edges read the last 500 commits.
            git(self.root, "clone", "--quiet", "--bare", "--filter=blob:none", instance.repo_url, str(partial),
                timeout=3600)
            partial.rename(bare)
            self._enforce()
        return bare

    def release(self, repo):
        bare = self._bare(repo)
        with self.lock:
            self.active.discard(bare.name)
            if not self.keep:
                shutil.rmtree(bare, ignore_errors=True)

    def checkout(self, instance):
        """A worktree whose HEAD~1..HEAD is exactly the benchmark patch."""
        bare = self.acquire(instance)
        tree = self.root / "worktrees" / instance.instance_id
        self.discard(instance)
        tree.parent.mkdir(exist_ok=True)
        try:
            git(bare, "cat-file", "-e", instance.base_commit + "^{commit}")
        except RepoError:
            git(bare, "fetch", "--quiet", "--filter=blob:none", "origin", instance.base_commit)
        git(bare, "worktree", "add", "--quiet", "--force", "--detach", str(tree), instance.base_commit)
        git(tree, "apply", "--index", "--whitespace=nowarn", "-", stdin=instance.patch.encode())
        git(tree, "-c", "user.name=benchmark", "-c", "user.email=benchmark@localhost",
            "commit", "--quiet", "--no-verify", "-m", "patch")
        if git(tree, "rev-parse", "HEAD~1").decode().strip() != instance.base_commit:
            raise RepoError("Patched revision is not a child of the base commit")
        # diffctx reads this history while building its graph. Fetch the blobs git needs for
        # rename detection now, so network time is not measured as ranking latency.
        git(tree, "log", "--name-only", "--pretty=format:", "-n500")
        return tree

    def isolate(self, tree, base, patched, unit):
        """Make HEAD~1..HEAD exactly `unit`, by reverting only its changes in the patched revision."""
        git(tree, "reset", "--quiet", "--hard", patched)

        def blob(revision, path):
            row = git(tree, "ls-tree", "-z", revision, "--", path).split(b"\t")[0].split()
            if not row:
                return None, None, b""
            # Submodules have no content here.
            return row[0].decode(), row[2].decode(), b"" if row[1] == b"commit" else git(tree, "cat-file", "blob", row[2])

        for old, new in {(p.old_path, p.new_path) for p in unit.pieces}:
            pieces = [p for p in unit.pieces if (p.old_path, p.new_path) == (old, new)]
            mode, sha, before = blob(base, old) if old else (None, None, b"")
            if new and new != old:
                git(tree, "update-index", "--force-remove", "--", new)
            after_mode, _, after = blob(patched, new) if new else (None, None, b"")
            # Binary, mode-only and submodule changes have no lines to divide.
            whole = pieces[0].index < 0 or "160000" in (mode, after_mode)
            if not whole:
                content = revert(pieces, before, after)
                if old is None and not content:
                    continue  # the whole new file belongs to this unit
                sha = git(tree, "hash-object", "-w", "--stdin", stdin=content).decode().strip()
            if old or not whole:
                git(tree, "update-index", "--add", "--cacheinfo", f"{mode or after_mode},{sha},{old or new}")
        identity = ("-c", "user.name=benchmark", "-c", "user.email=benchmark@localhost")
        before = git(tree, "write-tree").decode().strip()
        parent = git(tree, *identity, "commit-tree", before, "-p", base, "-m", "patch").decode().strip()
        head = git(tree, *identity, "commit-tree", patched + "^{tree}", "-p", parent, "-m", "patch").decode().strip()
        git(tree, "reset", "--quiet", "--hard", head)
        return head

    def discard(self, instance):
        shutil.rmtree(self.root / "worktrees" / instance.instance_id, ignore_errors=True)
        bare = self._bare(instance.repo)
        if bare.exists():
            git(bare, "worktree", "prune", "--expire=now")
