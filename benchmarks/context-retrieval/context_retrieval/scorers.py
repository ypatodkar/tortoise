"""Interchangeable scoring strategies over one shared candidate list.

Each returns only the candidates it scored, best first. None of them receives gold.
"""

import time
from dataclasses import dataclass, field


@dataclass
class Ranking:
    ranked: list  # [(Candidate, score)]
    latency_ms: float
    tokens: float = 0.0
    cost_usd: float = 0.0
    detail: dict = field(default_factory=dict)  # "phases": {name: ms}, plus API usage for Jev


def order(pairs):
    return sorted(pairs, key=lambda x: (-x[1], x[0].tiebreak))


def ranking(ranked, phases, **rest):
    return Ranking(ranked, sum(phases.values()), detail={"phases": phases} | rest.pop("detail", {}), **rest)


class DiffctxScorer:
    """EGO, PPR or BM25: diffctx's raw score, before filtering, packing or budgeting."""

    def __init__(self, name):
        self.name = name

    def rank(self, diff, candidates, timings):
        pairs = [(c, c.scores[self.name]) for c in candidates if (c.scores.get(self.name) or 0) > 0]
        t = timings[self.name]
        return ranking(order(pairs), {"graph_build": t["graph_build_ms"], "rank": t["rank_ms"]})


class RrfScorer:
    """Reciprocal rank fusion of the three local strategies. No API."""

    name = "rrf"
    parts = ("ego", "ppr", "bm25")

    def __init__(self, k):
        self.k = k

    def rank(self, diff, candidates, timings):
        start = time.perf_counter()
        fused = {}
        for part in self.parts:
            for i, (c, _) in enumerate(DiffctxScorer(part).rank(diff, candidates, timings).ranked, 1):
                fused[c] = fused.get(c, 0.0) + 1 / (self.k + i)
        ranked = order(fused.items())
        # EGO and PPR share one graph build.
        return ranking(ranked, {"graph_build": max(timings[p]["graph_build_ms"] for p in self.parts),
                                "rank": sum(timings[p]["rank_ms"] for p in self.parts),
                                "fusion": (time.perf_counter() - start) * 1000})


class JevRanker:
    name = "jev"

    def __init__(self, jev, config):
        self.jev, self.config = jev, config

    def ask(self, diff, candidates):
        """Answers plus usage. Cost and time are attributed per answer, so a run that finds an
        answer in the cache reports what it would have cost and taken on its own."""
        stats = {}
        answers = self.jev.score(diff, candidates, stats)
        values = list(answers.values())
        tokens = sum(a["tokens"] for a in values)
        usage = {"questions": len(values), "fresh_questions": stats.get("sent", 0),
                 "requests": len({a.get("request") for a in values}), "input_tokens": tokens}
        # Wall time at the configured concurrency, so cached and live runs agree.
        latency = sum(a["latency_ms"] for a in values) / self.config.jev_concurrency
        return answers, tokens, tokens * self.config.jev_price_per_mtok / 1e6, latency, usage

    def rank(self, diff, candidates, timings):
        answers, tokens, cost, latency, usage = self.ask(diff, candidates)
        return ranking(order([(c, answers[c.id]["score"]) for c in candidates]), {"jev_api": latency},
                       tokens=tokens, cost_usd=cost, detail={"api": usage})


class HybridScorer(JevRanker):
    """RRF shortlist of `n` reranked by Jev; the rest keep their RRF order below it."""

    def __init__(self, jev, config, n):
        super().__init__(jev, config)
        self.n, self.name = n, f"hybrid@{n}"

    def rank(self, diff, candidates, timings):
        base = RrfScorer(self.config.rrf_k).rank(diff, candidates, timings)
        head = [c for c, _ in base.ranked[: self.n]]
        answers, tokens, cost, latency, usage = self.ask(diff, head)
        # Shift Jev scores above every RRF score (< 1) to keep one ordered scale.
        ranked = order([(c, 1 + answers[c.id]["score"]) for c in head]) + base.ranked[self.n :]
        return ranking(ranked, base.detail["phases"] | {"jev_api": latency}, tokens=tokens, cost_usd=cost,
                       detail={"api": usage, "shortlist": len(head)})


def build(config, jev=None):
    out = []
    for name in config.strategies:
        if name in ("ego", "ppr", "bm25"):
            out.append(DiffctxScorer(name))
        elif name == "rrf":
            out.append(RrfScorer(config.rrf_k))
        elif name == "jev" and jev is not None:
            out.append(JevRanker(jev, config))
        elif name == "hybrid" and jev is not None:
            out += [HybridScorer(jev, config, n) for n in sorted(config.hybrid_shortlists)]
    return out
