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
# "union" interleaves the EGO and BM25 rankings (our construction; see the README).
# "semantic" ranks by a local embedding model; "bm25_semantic" fuses BM25 and semantic with RRF.
# "aider" is Aider's repo-map ranking mapped onto the shared candidates.
# "ppr_jev" keeps PPR's picks in the edited files and gives PPR's other slots to RRF + Jev.
# "ppr_jev_title" and "ppr_jev_desc" are the same, with Jev also shown the pull request's title, or its
# title and cleaned description (developer intent; see pr_metadata.py).
INTENT_STRATEGIES = ("ppr_jev_title", "ppr_jev_desc")
# "ppr_jev_cut" is PPR + Jev with a stopping rule: it keeps only fragments Jev scored at least T, so a
# budget becomes a ceiling instead of a target. One strategy per threshold in `cut_thresholds` and
# protected count in `cut_protect`, stored as "ppr_jev_cut@T" or "ppr_jev_cut@T+K".
# Run by default; the intent variants run only when a config names them, so earlier defaults hold.
DEFAULT_STRATEGIES = ("ego", "ppr", "bm25", "diffctx", "union", "semantic", "bm25_semantic", "aider", "rrf", "hybrid",
                      "jev", "ppr_jev")
STRATEGIES = DEFAULT_STRATEGIES + INTENT_STRATEGIES + ("ppr_jev_cut",)
JEV_STRATEGIES = ("jev", "hybrid", "ppr_jev", "ppr_jev_cut") + INTENT_STRATEGIES
LOCAL_MODEL_STRATEGIES = ("semantic", "bm25_semantic")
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
    strategies: tuple = DEFAULT_STRATEGIES
    ppr_alpha: float = 0.60
    rrf_k: int = 60
    # Jev reranks the top N RRF candidates; each N is its own strategy, "hybrid@N".
    hybrid_shortlists: tuple = (25, 50, 100, 200)
    # Full Jev (every candidate) runs only on these instances; empty means all of them.
    jev_ids: tuple = ()
    # RRF + Jev runs only on these instances; empty means all of them.
    hybrid_ids: tuple = ()
    # The first N instances of the seeded order are the exploratory pilot. Every other instance is
    # unseen: it is evaluated only under a frozen configuration (see `freeze`).
    pilot_instances: int = 0
    # Headline budget for the pilot, and for every unseen cohort.
    pilot_budget: int = 4000
    validation_budget: int = 8000
    # Every instance is unseen, even with no pilot: evaluate only under a frozen configuration.
    # Not part of the fingerprint, like the other cohort settings.
    confirmatory: bool = False
    # Developer-intent variants read the pull request's title and cleaned description from this file
    # in the workdir (written by `pr-metadata`). Its SHA-256 is pinned here, so a run cannot quietly
    # use different text; descriptions are cut to this many estimated tokens.
    pr_metadata: str = "pr-metadata.json"
    pr_metadata_sha256: str = ""
    pr_description_tokens: int = 300
    # PPR + Jev with a stopping rule ("ppr_jev_cut"): keep a fragment only if Jev scored it at least
    # T (0 to 4). Fragments outside the Jev shortlist have no score and are dropped, except that PPR's
    # first K picks in the edited files are always kept. One strategy per (T, K) pair.
    cut_thresholds: tuple = ()
    cut_protect: tuple = (0,)
    # Local embedding model for "semantic" (chosen on throughput: 297 fragments/s on an M3 Pro).
    semantic_model: str = "ibm-granite/granite-embedding-small-english-r2"
    semantic_fragment_tokens: int = 512  # model tokens per candidate (path, symbol, code)
    semantic_query_tokens: int = 2048  # model tokens of the diff used as the query
    semantic_batch: int = 32
    # Aider repo-map, in its own environment, with diffctx's fair-input protocol.
    aider_version: str = "aider-chat==0.86.2"
    aider_timeout_seconds: int = 900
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
    # Jev. With judge = "local", an open-weight model served on jev_endpoint (an OpenAI-compatible chat
    # endpoint such as llama-server's) answers Jev's questions instead (local_judge.py); jev_model is then
    # "local:<name the server serves>", which keeps its answers and results apart from Jev's.
    judge: str = "typesafe"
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
        if self.pilot_instances < 0 or self.pilot_instances > self.instances:
            raise ValueError("pilot_instances must be between 0 and instances")
        if self.ratios and min(self.ratios) < 1:
            raise ValueError("ratios must be at least 1 (1:1 context to changed code)")
        if self.review_window_tokens - self.review_reserve_tokens < 1000:
            raise ValueError("review_window_tokens must leave at least 1,000 tokens after the reserve")
        if set(self.strategies) & set(INTENT_STRATEGIES) and not self.pr_metadata_sha256:
            raise ValueError("Developer-intent strategies need pr_metadata_sha256 (printed by pr-metadata)")
        if "ppr_jev_cut" in self.strategies and (not self.cut_thresholds or not self.cut_protect
                                                  or not all(0 <= t <= 4 for t in self.cut_thresholds)
                                                  or min(self.cut_protect) < 0):
            raise ValueError("ppr_jev_cut needs cut_thresholds between 0 and 4 and cut_protect of at least 0")
        if self.judge not in ("typesafe", "local"):
            raise ValueError('judge must be "typesafe" or "local"')
        if self.judge == "local":
            if not self.jev_model.startswith("local:") or self.jev_model in ("local:", "local:CHOOSE"):
                raise ValueError('A local judge needs jev_model = "local:<name the server serves>" (or --jev-model)')
            if self.jev_price_per_mtok != 0:
                raise ValueError("A local judge costs nothing: set jev_price_per_mtok = 0")
            if set(self.strategies) & set(INTENT_STRATEGIES):
                raise ValueError("The local judge has no developer-intent prompt")
        elif self.jev_model.startswith("local:"):
            raise ValueError('jev_model "local:..." needs judge = "local"')
        if self.jev_diff_tokens + self.jev_fragment_tokens > 30_000:
            raise ValueError("Diff plus fragment must stay under Jev's 32k per-question limit")

    def names(self):
        """Stored strategy names, with one hybrid per shortlist size."""
        out = []
        for s in self.strategies:
            if s == "hybrid":
                out += [f"hybrid@{n}" for n in sorted(self.hybrid_shortlists)]
            elif s == "ppr_jev_cut":
                out += [cut_name(t, k) for t, k in self.cuts()]
            else:
                out.append(s)
        return out

    def cuts(self):
        """(threshold, protected) pairs for "ppr_jev_cut", in a fixed order."""
        return [(t, k) for t in sorted(self.cut_thresholds) for k in sorted(self.cut_protect)]

    def runs_jev(self, instance_id):
        return matches(instance_id, self.jev_ids)

    def runs_hybrid(self, instance_id):
        return matches(instance_id, self.hybrid_ids)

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
        # Added later; left out when unused so earlier fingerprints stay valid.
        if set(self.strategies) & set(LOCAL_MODEL_STRATEGIES):
            value |= {k: getattr(self, k) for k in ("semantic_model", "semantic_fragment_tokens", "semantic_query_tokens")}
        if "aider" in self.strategies:
            value["aider_version"] = self.aider_version
        if set(self.strategies) & set(INTENT_STRATEGIES):
            value |= {k: getattr(self, k) for k in ("pr_metadata_sha256", "pr_description_tokens")}
        if "ppr_jev_cut" in self.strategies:
            value |= {k: getattr(self, k) for k in ("cut_thresholds", "cut_protect")}
        if self.judge == "local":
            from .local_judge import PROMPT_VERSION
            value |= {"judge": self.judge, "local_prompt": PROMPT_VERSION}
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


def shortlist_strategy(name):
    """Strategies that call Jev on the RRF shortlist, so run only on `hybrid_ids`."""
    return name.startswith(("hybrid@", "ppr_jev_cut@")) or name == "ppr_jev" or name in INTENT_STRATEGIES


def cut_name(threshold, protected):
    return f"ppr_jev_cut@{threshold:g}" + (f"+{protected}" if protected else "")


def matches(instance_id, ids):
    """Empty `ids` matches everything; an id may be given whole or as its trailing hash."""
    return not ids or any(instance_id == i or instance_id.endswith("__" + i) for i in ids)


def load(path=None, **overrides):
    values = tomllib.loads(Path(path).read_text()) if path else {}
    known = {f.name for f in dataclasses.fields(Config)}
    unknown = set(values) - known
    if unknown:
        raise ValueError(f"Unknown settings in {path}: {sorted(unknown)}")
    values.update({k: v for k, v in overrides.items() if v is not None})
    return Config(**values)
