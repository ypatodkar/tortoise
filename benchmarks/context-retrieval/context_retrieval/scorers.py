"""Interchangeable scoring strategies over one shared candidate list.

Each returns only the candidates it scored, best first. None of them receives gold.
"""

import time
from dataclasses import dataclass, field
from itertools import zip_longest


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


def merge_phases(rankings):
    """Phases of rankings run together: EGO and PPR share one graph build; the rest add up."""
    out = {}
    for r in rankings:
        for k, v in r.detail.get("phases", {}).items():
            out[k] = max(out.get(k, 0.0), v) if k == "graph_build" else out.get(k, 0.0) + v
    return out


def merge_offline(rankings):
    out = {}
    for r in rankings:
        for k, v in r.detail.get("offline", {}).items():
            out[k] = out.get(k, 0.0) + v
    return out


class RrfScorer:
    """Reciprocal rank fusion. By default of EGO, PPR and BM25, with no API."""

    def __init__(self, k, parts=None, name="rrf"):
        self.k, self.name = k, name
        self.parts = parts or [DiffctxScorer(p) for p in ("ego", "ppr", "bm25")]

    def rank(self, diff, candidates, timings):
        runs = [p.rank(diff, candidates, timings) for p in self.parts]
        start = time.perf_counter()
        fused = {}
        for run in runs:
            for i, (c, _) in enumerate(run.ranked, 1):
                fused[c] = fused.get(c, 0.0) + 1 / (self.k + i)
        ranked = order(fused.items())
        phases = merge_phases(runs) | {"fusion": (time.perf_counter() - start) * 1000}
        offline = merge_offline(runs)
        return ranking(ranked, phases, detail={"offline": offline} if offline else {})


class UnionScorer:
    """EGO and BM25 rankings interleaved (EGO 1, BM25 1, EGO 2, ...), duplicates dropped, no score
    fusion. A ranking-level union over the shared candidates; diffctx itself unions graph and BM25
    discovery before EGO scoring, which is what "diffctx" and "ego" already measure."""

    name = "union"

    def rank(self, diff, candidates, timings):
        runs = [DiffctxScorer(p).rank(diff, candidates, timings) for p in ("ego", "bm25")]
        start = time.perf_counter()
        out, seen = [], set()
        for pair in zip_longest(*(r.ranked for r in runs)):
            for item in pair:
                if item is not None and item[0].id not in seen:
                    seen.add(item[0].id)
                    out.append(item[0])
        ranked = [(c, 1 / n) for n, c in enumerate(out, 1)]
        return ranking(ranked, merge_phases(runs) | {"fusion": (time.perf_counter() - start) * 1000})


class AiderScorer:
    """Aider's repo-map ranking, computed during preparation, mapped onto the shared candidates."""

    name = "aider"

    def rank(self, diff, candidates, timings):
        from .aider_map import candidate_order
        data = timings.get("aider")
        if not data or data.get("error"):
            raise RuntimeError(f"No Aider ranking: {(data or {}).get('error', 'not prepared')}")
        start = time.perf_counter()
        ordered = candidate_order(data["ranked"], candidates)
        ranked = [(c, 1 / n) for n, c in enumerate(ordered, 1)]
        return ranking(ranked, {"rank": data["ms"], "mapping": (time.perf_counter() - start) * 1000})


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


class PprJevScorer(HybridScorer):
    """PPR decides the slots. Every slot PPR gives to a file the change does not edit goes instead to
    the best remaining pick of RRF + Jev (the largest shortlist), which may come from any file.
    Duplicates are dropped and the rest of the RRF + Jev ranking follows. Uses the same Jev answers
    as that hybrid, and is charged their full cost."""

    def __init__(self, jev, config):
        super().__init__(jev, config, max(config.hybrid_shortlists))
        self.name = "ppr_jev"

    def rank(self, diff, candidates, timings):
        from .budget import parse_pieces
        hybrid = super().rank(diff, candidates, timings)  # RRF already ranks with PPR
        ppr = DiffctxScorer("ppr").rank(diff, candidates, timings)
        start = time.perf_counter()
        edited = {p.new_path for p in parse_pieces(diff) if p.new_path}
        jev = iter(c for c, _ in hybrid.ranked)
        out, used = [], set()

        def take(c):
            if c is not None and c.id not in used:
                used.add(c.id)
                out.append(c)

        for c, _ in ppr.ranked:
            take(c if c.path in edited else next((x for x in jev if x.id not in used), None))
        for c, _ in hybrid.ranked:
            take(c)
        ranked = [(c, 1 / n) for n, c in enumerate(out, 1)]
        phases = hybrid.detail["phases"] | {"fusion": hybrid.detail["phases"].get("fusion", 0.0) + (time.perf_counter() - start) * 1000}
        return ranking(ranked, phases, tokens=hybrid.tokens, cost_usd=hybrid.cost_usd,
                       detail={"api": hybrid.detail["api"], "shortlist": hybrid.detail["shortlist"]})


def build(config, jev=None, embeddings=None):
    from .semantic import SemanticScorer
    out = []
    for name in config.strategies:
        if name in ("ego", "ppr", "bm25"):
            out.append(DiffctxScorer(name))
        elif name == "rrf":
            out.append(RrfScorer(config.rrf_k))
        elif name == "union":
            out.append(UnionScorer())
        elif name == "aider":
            out.append(AiderScorer())
        elif name == "semantic" and embeddings is not None:
            out.append(SemanticScorer(config, embeddings))
        elif name == "bm25_semantic" and embeddings is not None:
            out.append(RrfScorer(config.rrf_k, [DiffctxScorer("bm25"), SemanticScorer(config, embeddings)],
                                 "bm25_semantic"))
        elif name == "jev" and jev is not None:
            out.append(JevRanker(jev, config))
        elif name == "hybrid" and jev is not None:
            out += [HybridScorer(jev, config, n) for n in sorted(config.hybrid_shortlists)]
        elif name == "ppr_jev" and jev is not None:
            out.append(PprJevScorer(jev, config))
    return out
