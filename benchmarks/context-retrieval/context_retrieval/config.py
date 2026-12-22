"""Run configuration. Every value that can change a result is part of the fingerprint."""

import dataclasses
import hashlib
import json
import os
import tomllib
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
# "diffctx" is diffctx's own end-to-end selection: EGO scoring over the union of its graph,
# test-file and BM25 discovery, packed by its submodular selection with its stopping rule.
STRATEGIES = ("ego", "ppr", "bm25", "diffctx", "rrf", "hybrid", "jev")
JEV_STRATEGIES = ("jev", "hybrid")
EVALUATION = 3  # raise when metrics change, so stored results are recomputed


def api_key():
    """TYPESAFE_API_KEY from the environment, this directory's .env, or the repository's."""
    name = "TYPESAFE_API_KEY"
    found = [os.environ.get(name)] + [dotenv_values(d / ".env").get(name) for d in (ROOT, ROOT.parent.parent)]
    return next((v.strip() for v in found if v and v.strip()), "")


@dataclasses.dataclass(frozen=True)
class Config:
    # Selection
    instances: int = 3
    seed: int = 42
    ids: tuple = ()
    languages: tuple = ()
    repositories: tuple = ()
    require_outside_gold: bool = False
    # Strategies
    strategies: tuple = STRATEGIES
    ppr_alpha: float = 0.60
    rrf_k: int = 60
    # Jev reranks the top N RRF candidates; each N is its own strategy, "hybrid@N".
    hybrid_shortlists: tuple = (25, 50, 100, 200)
    # Full Jev (every candidate) runs only on these instances; empty means all of them.
    jev_ids: tuple = ()
    # Evaluation
    k: tuple = (5, 10, 20, 50)
    budgets: tuple = (2000, 4000, 8000)
    # Context tokens per changed-code token, e.g. (1, 2, 3, 5). Off by default.
    ratios: tuple = ()
    # Reviewer input limit (gpt-6.2-sol: 922K, separate from its 128K output). Changes that do not
    # fit with 1:1 context are split into review units.
    review_window_tokens: int = 922_000
    review_reserve_tokens: int = 20_000  # instructions, tool definitions and history
    overlap: float = 0.5
    # Jev
    jev_model: str = "jev-1.16.0"
    jev_endpoint: str = "https://api.typesafe.ai/v1/systemone"
    jev_price_per_mtok: float = 0.042
    jev_cost_limit_usd: float = 1.0
    jev_concurrency: int = 4
    jev_requests_per_second: float = 5.0
    jev_tokens_per_second: float = 200_000.0
    jev_retries: int = 5
    jev_timeout_seconds: float = 60.0
    jev_request_tokens: int = 40_000
    jev_questions_per_request: int = 40
    jev_diff_tokens: int = 12_000
    jev_fragment_tokens: int = 6_000
    # Execution
    workers: int = 1
    instance_timeout_seconds: int = 600
    rayon_threads: int = 4
    max_repo_cache_gb: float = 10.0
    min_free_disk_gb: float = 10.0
    keep_repos: bool = False

    def __post_init__(self):
        for f in dataclasses.fields(self):
            if isinstance(getattr(self, f.name), list):
                object.__setattr__(self, f.name, tuple(getattr(self, f.name)))
        unknown = set(self.strategies) - set(STRATEGIES)
        if unknown:
            raise ValueError(f"Unknown strategies: {sorted(unknown)}")
        for name in ("instances", "workers", "jev_concurrency", "jev_questions_per_request"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.jev_cost_limit_usd < 0 or not 0 < self.overlap <= 1:
            raise ValueError("jev_cost_limit_usd must be >= 0 and overlap in (0, 1]")
        if not self.hybrid_shortlists or min(self.hybrid_shortlists) < 1:
            raise ValueError("hybrid_shortlists must be positive")
        if self.ratios and min(self.ratios) < 1:
            raise ValueError("ratios must be at least 1 (1:1 context to changed code)")
        if self.review_window_tokens - self.review_reserve_tokens < 1000:
            raise ValueError("review_window_tokens must leave at least 1,000 tokens after the reserve")
        if self.jev_diff_tokens + self.jev_fragment_tokens > 30_000:
            raise ValueError("Diff plus fragment must stay under Jev's 32k per-question limit")

    def names(self):
        """Stored strategy names, with one hybrid per shortlist size."""
        out = []
        for s in self.strategies:
            out += [f"hybrid@{n}" for n in sorted(self.hybrid_shortlists)] if s == "hybrid" else [s]
        return out

    def runs_jev(self, instance_id):
        return not self.jev_ids or any(instance_id == i or instance_id.endswith("__" + i) for i in self.jev_ids)

    def policies(self, view):
        """{label: ("fixed", tokens) or ("ratio", ratio)}. diffctx-style budgets include changed code."""
        out = {str(b): ("fixed", b) for b in self.budgets}
        if view != "full":
            out |= {f"{r:g}x": ("ratio", r) for r in self.ratios}
        return out

    def fingerprint(self):
        """Identifies settings that affect stored per-instance results."""
        keys = ("strategies", "ppr_alpha", "rrf_k", "hybrid_shortlists", "k", "budgets", "overlap", "ratios",
                "review_window_tokens", "review_reserve_tokens", "jev_model", "jev_diff_tokens", "jev_fragment_tokens")
        value = {k: getattr(self, k) for k in keys} | {"evaluation": EVALUATION}
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


def load(path=None, **overrides):
    values = tomllib.loads(Path(path).read_text()) if path else {}
    known = {f.name for f in dataclasses.fields(Config)}
    unknown = set(values) - known
    if unknown:
        raise ValueError(f"Unknown settings in {path}: {sorted(unknown)}")
    values.update({k: v for k, v in overrides.items() if v is not None})
    return Config(**values)
