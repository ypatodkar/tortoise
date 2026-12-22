"""Ranking metrics and token-budget selection, computed separately."""

import math
from collections import defaultdict

# Scoped metrics judge the same selection against the gold inside or outside the changed files.
SCOPES = ("", "inside_", "outside_")


def lines_of(spans):
    out = defaultdict(set)
    for s in spans:
        out[s.path].update(range(s.start, s.end + 1))
    return out


class Judgments:
    """Gold for one view of one instance. `known` lines are already given to the reviewer."""

    def __init__(self, spans, candidates, modified, overlap, known=()):
        self.given = lines_of(known)
        self.overlap = overlap
        self.modified = modified
        self.spans, self.kept = [], []  # (path, residual gold lines), and their positions in the input
        for i, s in enumerate(spans):
            rest = frozenset(range(s.start, s.end + 1)) - self.given.get(s.path, set())
            # A span mostly present in the changed code needs no retrieval.
            if len(rest) >= (1 - overlap) * (s.end - s.start + 1) and rest:
                self.spans.append((s.path, rest))
                self.kept.append(i)
        self.lines = defaultdict(set)
        for path, rest in self.spans:
            self.lines[path] |= rest
        self.files = set(self.lines)
        self.relevant = {c.id for c in candidates if self.is_relevant(c)}

    def is_relevant(self, c):
        gold = self.lines.get(c.path)
        if not gold:
            return False
        own = set(range(c.start, c.end + 1))
        if len(own & gold) >= self.overlap * len(own):
            return True
        return any(p == c.path and len(own & rest) >= self.overlap * len(rest) for p, rest in self.spans)

    def in_scope(self, path, scope):
        return not scope or (path in self.modified) == (scope == "inside_")

    def covered(self, selected):
        """Whether each gold span is found."""
        have = lines_of(selected)
        return [len(r & have.get(p, set())) >= self.overlap * len(r) for p, r in self.spans]

    def recall(self, selected, scope=""):
        hits = [hit for hit, (p, _) in zip(self.covered(selected), self.spans) if self.in_scope(p, scope)]
        return sum(hits) / len(hits) if hits else None

    def line_recall(self, selected):
        have = lines_of(selected)
        total = sum(map(len, self.lines.values()))
        return sum(len(g & have.get(p, set())) for p, g in self.lines.items()) / total if total else None

    def discovery(self, pool):
        """The most any ranking of `pool` could find."""
        return {f"{s}recall": self.recall(pool, s) for s in SCOPES} | {"line_recall": self.line_recall(pool)}


def ranking(ranked, judgments, ks):
    """`ranked` holds only candidates the strategy scored; shortfall below K counts against it."""
    j, out = judgments, {}
    rel = [c.id in j.relevant for c in ranked]
    files = list(dict.fromkeys(c.path for c in ranked))
    file_rel = [f in j.files for f in files]
    out["mrr"] = next((1 / i for i, r in enumerate(rel, 1) if r), 0.0)
    out["file_mrr"] = next((1 / i for i, r in enumerate(file_rel, 1) if r), 0.0)
    counts = {s: sum(j.in_scope(i.rsplit(":", 1)[0], s) for i in j.relevant) for s in SCOPES}
    for k in ks:
        top = ranked[:k]
        out[f"line_recall@{k}"] = j.line_recall(top)
        for s in SCOPES:
            out[f"{s}recall@{k}"] = j.recall(top, s)
            if out[f"{s}recall@{k}"] is None:  # no gold in this scope
                out[f"{s}precision@{k}"] = out[f"{s}ndcg@{k}"] = None
                continue
            own = [r for r, c in zip(rel, top) if j.in_scope(c.path, s)]
            # Overall precision divides by K. Within a scope it divides by what was retrieved there.
            out[f"{s}precision@{k}"] = sum(own) / (len(own) if s else k) if own or not s else None
            ideal = sum(1 / math.log2(i + 1) for i in range(1, min(k, counts[s]) + 1))
            gain = sum(1 / math.log2(i + 1) for i, (r, c) in enumerate(zip(rel, top), 1) if r and j.in_scope(c.path, s))
            out[f"{s}ndcg@{k}"] = gain / ideal if ideal else 0.0
        out[f"file_recall@{k}"] = sum(file_rel[:k]) / len(j.files)
        out[f"file_precision@{k}"] = sum(file_rel[:k]) / k
    return out


def pack(ranked, budget, given=None):
    """One policy for every strategy: take in rank order, skip what is redundant or too big."""
    chosen, used, have = [], 0, defaultdict(set)
    for path, lines in (given or {}).items():
        have[path] |= lines
    for c in ranked:
        own = range(c.start, c.end + 1)
        if used + c.tokens > budget or have[c.path].issuperset(own):
            continue
        chosen.append(c)
        used += c.tokens
        have[c.path].update(own)
    return chosen, used


def measure(chosen, judgments):
    """Quality of a selection. A fragment chosen by two review units is paid for twice."""
    j, used = judgments, sum(c.tokens for c in chosen)
    out = {"line_recall": j.line_recall(chosen), "tokens_used": used, "fragments": len(chosen)}
    for s in SCOPES:
        own = [c for c in chosen if j.in_scope(c.path, s)]
        total = sum(c.tokens for c in own)
        out[f"{s}recall"] = j.recall(chosen, s)
        relevant = sum(c.tokens for c in own if j.is_relevant(c))
        # Within a scope, precision is undefined when nothing was retrieved there or nothing is wanted.
        out[f"{s}token_precision"] = (relevant / total if total else None if s else 0.0)
        if s and out[f"{s}recall"] is None:
            out[f"{s}token_precision"] = None
    return out


def oracle(candidates, judgments):
    """Reference ordering that sees gold: densest gold lines per token first."""
    def density(c):
        gold = judgments.lines.get(c.path, set())
        return sum(n in gold for n in range(c.start, c.end + 1)) / c.tokens

    scored = [(density(c), c) for c in candidates]
    return [c for d, c in sorted(scored, key=lambda x: (-x[0], x[1].id)) if d > 0]


def paper(selected, gold_files, changed_files, gold_spans):
    """diffctx's ContextBench metrics (benchmarks/adapters/evaluator.py at paper-v2), on a selection
    that includes the changed code. Gold files are the patch files plus every annotated file;
    a fragment counts as a hit on any line overlap."""
    files = {c.path for c in selected}
    gold, changed = set(gold_files), set(changed_files)
    hit = files & gold
    nontrivial = gold - changed
    by_path = defaultdict(list)
    for c in selected:
        by_path[c.path].append(range(c.start, c.end + 1))
    spans = defaultdict(list)
    for p, a, b in gold_spans:
        spans[p].append(range(a, b + 1))
    overlaps = lambda r, others: any(r.start < o.stop and o.start < r.stop for o in others)
    gold_hits = sum(overlaps(r, by_path.get(p, [])) for p, rs in spans.items() for r in rs)
    sel_hits = sum(overlaps(range(c.start, c.end + 1), spans.get(c.path, [])) for c in selected)
    n_gold = sum(map(len, spans.values()))
    f1s = []
    for p, rs in spans.items():
        g = set().union(*map(set, rs))
        s = set().union(*map(set, by_path.get(p, []))) if p in by_path else set()
        tp = len(g & s)
        prec, rec = (tp / len(s) if s else 0.0), (tp / len(g) if g else 0.0)
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    return {
        "file_recall": len(hit) / len(gold) if gold else 0.0,
        "file_precision": len(hit) / len(files) if files else 0.0,
        "nontrivial_file_recall": len(files & nontrivial) / len(nontrivial) if nontrivial else None,
        "fragment_recall": gold_hits / n_gold if n_gold else None,
        "fragment_precision": sel_hits / len(selected) if selected else 0.0,
        "line_f1": sum(f1s) / len(f1s) if f1s else None,
    }
