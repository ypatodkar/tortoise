"""Shared candidate set and raw diffctx scores, produced once per instance."""

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field

from .repos import GIT_ENV

# Runs in a child process so a timeout or native crash cannot take down the run.
WORKER = """
import sys
from diffctx import _diffctx
sys.stdout.write(_diffctx.export_rankings(sys.argv[1], "HEAD~1..HEAD", float(sys.argv[2]), int(sys.argv[3]),
                                           [int(b) for b in sys.argv[4:]]))
"""


class ExportError(RuntimeError):
    pass


@dataclass(frozen=True)
class Candidate:
    path: str
    start: int
    end: int
    kind: str
    symbol: str | None
    tokens: int
    content: str = field(repr=False)
    core: bool = False
    scores: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def id(self):
        return f"{self.path}:{self.start}-{self.end}"

    @property
    def tiebreak(self):
        # Neutral: neither path order nor discovery order decides equal scores.
        return hashlib.sha256(self.id.encode()).hexdigest()


def export(tree, alpha, timeout, threads, budgets=()):
    """`budgets` are those for which diffctx also returns its own selection."""
    env = os.environ | GIT_ENV | {
        "RAYON_NUM_THREADS": str(threads),
        "DIFFCTX_NO_COMMIT_SIGNAL": "1",  # our commit message carries no information
    }
    env.pop("TYPESAFE_API_KEY", None)
    try:
        p = subprocess.run([sys.executable, "-I", "-c", WORKER, str(tree), str(alpha), str(timeout),
                            *map(str, budgets)],
                           capture_output=True, timeout=timeout, env=env, cwd=os.path.dirname(tree))
    except subprocess.TimeoutExpired as exc:
        raise ExportError(f"diffctx exceeded {timeout}s") from exc
    if p.returncode:
        raise ExportError(f"diffctx exited {p.returncode}: {p.stderr.decode(errors='replace')[-300:]}")
    return json.loads(p.stdout)


def parse(exported):
    """Signature stubs are diffctx packing alternatives for the same code, not candidates."""
    seen = {}
    for f in exported["fragments"]:
        if f["is_signature"]:
            continue
        c = Candidate(f["path"], f["start_line"], f["end_line"], f["kind"], f["symbol"], f["tokens"],
                      f["content"], f["is_core"], f["scores"])
        seen.setdefault(c.id, c)
    return list(seen.values())


def native(exported, key="native"):
    """diffctx's own end-to-end selections, {budget: [Candidate]}. "native_context" holds those made
    under the context rule: changed code is not charged, so only unchanged code uses the budget."""
    out = {}
    for budget, picked in exported[key].items():
        spans = [(f, *map(int, f["lines"].split("-"))) for f in picked]
        out[budget] = [Candidate(f["path"], a, b, "", None, f["tokens"], "", f["changed"]) for f, a, b in spans]
    return out
