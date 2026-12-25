"""Aggregate stored results into report.json and report.md (schema 4).

Results are reported per cohort, and strategies are compared only on identical instances:
  pilot       the first `pilot_instances` changes of the seeded order; exploratory; headline 4K
  validation  the unseen changes in the RRF + Jev cohort, evaluated under a frozen configuration; 8K
  combined    pilot plus validation (every change with RRF + Jev); 8K
  full        every change, local strategies only; 8K
"""

from datetime import datetime, timezone
from pathlib import Path

from . import stats
from .config import Config, shortlist_strategy
from .store import JevCache, Results, read_json, write_json

SCHEMA = 4
MIN_N = 30  # fewer instances than this make any conclusion exploratory
COVERAGE = 0.95  # a strategy below this share of a cohort is reported on its own instances only
SIZES = ((0, 100), (100, 400), (400, 1600), (1600, None))  # changed-code tokens
PHASES = ("discovery", "graph_build", "rank", "query_embedding", "mapping", "fusion", "jev_api", "selection", "packing")
LABELS = {"ego": "EGO", "ppr": "PPR", "bm25": "BM25", "rrf": "RRF", "jev": "Full Jev", "diffctx": "diffctx (native)",
          "union": "EGO ∪ BM25", "semantic": "Semantic", "bm25_semantic": "BM25 + semantic (RRF)", "aider": "Aider RepoMap",
          "ppr_jev": "PPR + Jev", "ppr_jev_title": "PPR + Jev + PR title",
          "ppr_jev_desc": "PPR + Jev + PR title and description"}
ABOUT = {
    "ego": "diffctx's bounded graph expansion around the changed code",
    "ppr": "Personalized PageRank over diffctx's code graph",
    "bm25": "Keyword match between the diff and each fragment",
    "diffctx": "diffctx as shipped: EGO over its graph and BM25 discovery, its own packing and stopping rule",
    "union": "EGO and BM25 rankings interleaved, duplicates dropped (our construction)",
    "semantic": "Cosine similarity of a local embedding model (granite-embedding-small-english-r2)",
    "bm25_semantic": "BM25 and semantic rankings fused with reciprocal rank fusion",
    "aider": "Aider's repo-map ranking (fair input), mapped onto the shared candidates",
    "rrf": "EGO, PPR and BM25 fused with reciprocal rank fusion; no API",
    "ppr_jev": "PPR's picks in the edited files; PPR's slots in other files go to RRF + Jev's best remaining picks",
    "ppr_jev_title": "PPR + Jev, with Jev also shown the pull request's original title",
    "ppr_jev_desc": "PPR + Jev, with Jev also shown the original title and cleaned description (up to 300 tokens)",
}
COHORTS = {
    "pilot": ("Pilot", "The original 50 changes. Exploratory: strategies were examined on them before the expansion."),
    "validation": ("Validation", "Unseen changes with RRF + Jev, evaluated only after the configuration was frozen."),
    "combined": ("Combined RRF + Jev", "Pilot and validation together: every change where RRF + Jev ran."),
    "full": ("All 500 (local)", "Every change, every strategy that needs no API."),
}


def label(name):
    if name.startswith("hybrid@"):
        return f"RRF + Jev, top {name.split('@')[1]}"
    if name.startswith("ppr_jev_cut@"):
        t, _, k = name.split("@")[1].partition("+")
        return f"PPR + Jev, Jev ≥ {t}" + (f", first {k} edited-file picks kept" if k else "")
    return LABELS.get(name, name)


def about(name):
    if name.startswith("hybrid@"):
        return f"Jev reranks the top {name.split('@')[1]} RRF candidates; the rest keep their RRF order"
    if name.startswith("ppr_jev_cut@"):
        t, _, k = name.split("@")[1].partition("+")
        return (f"PPR + Jev's order, keeping only fragments Jev scored at least {t}"
                + (f" plus PPR's first {k} picks in the edited files" if k else "") + "; stops before the budget is full")
    return ABOUT.get(name, "")


def budget_label(b):
    return "auto" if b == "auto" else f"{int(b) / 1000:g}K"


def size_label(low, high):
    return f"{low:,}+" if high is None else f"under {high:,}" if not low else f"{low:,}–{high - 1:,}"


def size_of(tokens):
    return next(size_label(lo, hi) for lo, hi in SIZES if tokens >= lo and (hi is None or tokens < hi))


# -- Per-instance accessors ------------------------------------------------------------------

def view(result, name="context"):
    return (result.get("views") or {}).get(name)


def at(result, budget, key, name="context"):
    v = view(result, name)
    return v["budget"][budget].get(key) if v and budget in v["budget"] else None


def rank_metric(result, key):
    v = view(result)
    return v["ranking"].get(key) if v and v.get("ranking") else None


def paper(result, budget, key):
    p = (result.get("paper") or {}).get(budget)
    return p.get(key) if p else None


def has_context(row):
    return bool(row["_instance"]["views"]["context"]["gold_spans"])


METRICS = {
    "recall": lambda r, b: at(r, b, "recall"),
    "inside_recall": lambda r, b: at(r, b, "inside_recall"),
    "outside_recall": lambda r, b: at(r, b, "outside_recall"),
    "token_precision": lambda r, b: at(r, b, "token_precision"),
    "line_recall": lambda r, b: at(r, b, "line_recall"),
    "file_recall": lambda r, b: paper(r, b, "file_recall"),
    "file_precision": lambda r, b: paper(r, b, "file_precision"),
    "nontrivial_file_recall": lambda r, b: paper(r, b, "nontrivial_file_recall"),
}
FILE_LEVEL = ("file_recall", "file_precision", "nontrivial_file_recall")  # judged on every change


# -- Cohorts ---------------------------------------------------------------------------------

class Cohort:
    def __init__(self, key, rows, strategies, budget, confirmatory):
        self.key, self.rows, self.budget, self.confirmatory = key, rows, budget, confirmatory
        n = len(rows)
        cover = {s: sum(s in r for r in rows.values()) for s in strategies}
        # Strategies that completed (almost) everywhere define the identical comparison set.
        self.required = [s for s in strategies if n and cover[s] >= COVERAGE * n]
        self.partial = [s for s in strategies if 0 < cover[s] < COVERAGE * n]
        self.coverage = cover
        self.common = {i: r for i, r in rows.items() if all(s in r for s in self.required)}

    @staticmethod
    def repo(row):
        return row["_instance"]["repo"]

    def members(self, strategy):
        """Instances where `strategy` is judged: the common set, or its own for a partial strategy."""
        if strategy in self.required:
            return list(self.common.values())
        return [r for r in self.rows.values() if strategy in r]

    def values(self, strategy, metric, budget, rows=None):
        rows = self.members(strategy) if rows is None else rows
        if metric not in FILE_LEVEL:
            rows = [r for r in rows if has_context(r)]
        return [METRICS[metric](r[strategy], budget) for r in rows], [self.repo(r) for r in rows]

    def compare(self, a, b, metric="recall", budget=None, rounds=stats.ROUNDS):
        """Paired comparison on the instances where both ran."""
        budget = budget or self.budget
        rows = [r for r in self.rows.values() if a in r and b in r and (metric in FILE_LEVEL or has_context(r))]
        out = stats.paired([(METRICS[metric](r[a], budget), METRICS[metric](r[b], budget)) for r in rows],
                           [self.repo(r) for r in rows], rounds)
        return out and out | {"a_name": a, "b_name": b, "metric": metric, "budget": budget, "cohort": self.key}


def entry(cohort, s, budgets):
    rows = cohort.members(s)
    ctx = [r for r in rows if has_context(r)]
    out = {"label": label(s), "about": about(s), "instances": len(rows), "with_context": len(ctx),
           "partial": s in cohort.partial, "kind": "selection" if s == "diffctx" else "ranking", "budgets": {}}
    for b in budgets:
        m = {}
        for k in METRICS:
            v, g = cohort.values(s, k, b, rows)
            m[k] = {"mean": stats.mean(v), "n": sum(x is not None for x in v)}
            if k in ("recall", "outside_recall", "file_recall"):
                m[k] |= {"ci": stats.interval(v, 2000), "cluster_ci": stats.clustered(v, g, 2000)[0]}
        used = [at(r[s], b, "tokens_used") for r in ctx]
        m["tokens_used"] = {"mean": stats.mean(used)}
        m["utilization"] = {"mean": stats.mean([u / int(b) for u in used if u is not None])}
        rec, tok = m["recall"]["mean"], m["tokens_used"]["mean"]
        m["recall_per_1k"] = {"mean": rec / tok * 1000 if rec is not None and tok else None}
        out["budgets"][b] = m
    out["ranking"] = None if s == "diffctx" else {
        k: stats.mean([rank_metric(r[s], k) for r in ctx]) for k in ("ndcg@10", "mrr", "recall@10")}
    discovery = [r["_instance"]["discovery_ms"] for r in rows]
    lat = [r[s]["latency_ms"] for r in rows]
    out["latency_ms"] = {"p50": stats.percentile(lat, 0.5), "p95": stats.percentile(lat, 0.95), "mean": stats.mean(lat)}
    e2e = [x + d for x, d in zip(lat, discovery)]
    out["end_to_end_ms"] = {"p50": stats.percentile(e2e, 0.5), "p95": stats.percentile(e2e, 0.95)}
    phases = {}
    for p in PHASES:
        v = [d if p == "discovery" else (r[s].get("phases") or {}).get(p, 0.0) for r, d in zip(rows, discovery)]
        if p == "discovery" or (stats.mean(v) or 0) > 0:
            phases[p] = {"mean": stats.mean(v), "p50": stats.percentile(v, 0.5), "p95": stats.percentile(v, 0.95)}
    out["phases"] = phases
    offline = [r[s].get("offline") for r in rows if r[s].get("offline")]
    out["offline_ms"] = {k: stats.mean([o.get(k, 0) for o in offline]) for k in offline[0]} if offline else None
    api = [r[s]["api"] for r in rows if r[s].get("api")]
    out["cost_usd"] = stats.mean([r[s]["cost_usd"] for r in rows])
    out["api"] = None if not api else {
        "questions": stats.mean([a["questions"] for a in api]), "requests": stats.mean([a["requests"] for a in api]),
        "input_tokens": stats.mean([a["input_tokens"] for a in api]),
        "fresh_questions": sum(a["fresh_questions"] for a in api), "cost_total_usd": sum(r[s]["cost_usd"] for r in rows)}
    return out


def losses(cohort, s, budget):
    """Where relevant code is lost, as shares that add up to 1: never discovered; discovered but
    unable to fit even when chosen perfectly (budget); would fit but was not chosen (ranking)."""
    rows = [r for r in cohort.members(s) if has_context(r)]
    out = {}
    for scope in ("", "inside_", "outside_"):
        trip = []
        for r in rows:
            x = r["_instance"]["views"]["context"]
            found, disc = at(r[s], budget, scope + "recall"), x["discovery"][scope + "recall"]
            best = x["oracle"][budget][scope + "recall"]
            if None not in (found, disc, best):
                trip.append((found, disc, max(best, found)))
        out[scope.rstrip("_") or "all"] = None if not trip else {
            "instances": len(trip), "found": stats.mean([f for f, _, _ in trip]),
            "missed_ranking": stats.mean([b - f for f, _, b in trip]),
            "missed_budget": stats.mean([max(0.0, d - b) for _, d, b in trip]),
            "missed_discovery": stats.mean([1 - max(d, b) for _, d, b in trip])}
    return out


def strata(cohort, key, names):
    groups = {}
    for r in cohort.common.values():
        groups.setdefault(key(r["_instance"]), []).append(r)
    out = []
    for g, members in groups.items():
        ctx = [m for m in members if has_context(m)]
        out.append({"label": g, "instances": len(members), "with_context": len(ctx),
                    "repositories": len({m["_instance"]["repo"] for m in members}),
                    "recall": {s: stats.mean([at(m[s], cohort.budget, "recall") for m in ctx if s in m]) for s in names},
                    "outside_recall": {s: stats.mean([at(m[s], cohort.budget, "outside_recall") for m in ctx if s in m])
                                       for s in names},
                    "file_recall": {s: stats.mean([paper(m[s], cohort.budget, "file_recall") for m in members if s in m])
                                    for s in names}})
    return out


def cohort_report(cohort, budgets):
    names = cohort.required + cohort.partial
    common = list(cohort.common.values())
    ctx = [r for r in common if has_context(r)]
    info = [r["_instance"] for r in ctx]
    out = {"key": cohort.key, "label": COHORTS[cohort.key][0], "description": COHORTS[cohort.key][1],
           "confirmatory": cohort.confirmatory, "budget": cohort.budget, "instances": len(cohort.rows),
           "compared": len(common), "with_context": len(ctx),
           "repositories": len({r["_instance"]["repo"] for r in common}),
           "languages": sorted({r["_instance"]["language"] for r in common}),
           "strategies": names, "partial": cohort.partial, "coverage": cohort.coverage,
           "leaderboard": {s: entry(cohort, s, budgets) for s in names}}
    out["discovery"] = {k: stats.mean([x["views"]["context"]["discovery"][k] for x in info])
                        for k in ("recall", "inside_recall", "outside_recall")}
    out["oracle"] = {b: stats.mean([x["views"]["context"]["oracle"][b]["recall"] for x in info]) for b in budgets}
    out["with_outside_gold"] = sum(x["views"]["context"]["discovery"]["outside_recall"] is not None for x in info)
    out["candidates"] = stats.mean([r["_instance"]["candidates"] for r in common])
    out["discovery_ms"] = stats.mean([r["_instance"]["discovery_ms"] for r in common])
    out["losses"] = {s: losses(cohort, s, cohort.budget) for s in names}
    # Every pair at the headline budget, for the wins/losses matrix (2,000 rounds; the summary uses 10,000).
    out["pairwise"] = {f"{a}|{b}": cohort.compare(a, b, rounds=2000) for a in names for b in names if a != b}
    lists = [r["rrf"].get("shortlist", {}).get("context") for r in ctx if "rrf" in r]
    lists = [x for x in lists if x]
    out["shortlist"] = {n: {k: stats.mean([x[n][k] for x in lists]) for k in ("recall", "outside_recall")}
                        for n in (lists[0] if lists else {})}
    maps = [r["aider_map"]["paper"] for r in common if "aider_map" in r]
    out["aider_map"] = None if not maps else {
        "instances": len(maps),
        "file_recall": {b: stats.mean([m[b]["file_recall"] for m in maps if b in m]) for b in budgets},
        "file_precision": {b: stats.mean([m[b]["file_precision"] for m in maps if b in m]) for b in budgets}}
    out["by_language"] = sorted(strata(cohort, lambda x: x["language"], names), key=lambda g: (-g["instances"], g["label"]))
    order = [size_label(lo, hi) for lo, hi in SIZES]
    out["by_size"] = sorted(strata(cohort, lambda x: size_of(x["changed_tokens"]), names),
                            key=lambda g: order.index(g["label"]))
    return out


# -- Executive summary -----------------------------------------------------------------------

def significant(x):
    """Holm-adjusted p below 0.05. A bootstrap p of exactly 0 is the strongest result, not a missing one."""
    p = x.get("p_holm")
    return p is not None and p < 0.05


def verdict(comparisons, exploratory=False):
    """supported: every comparison credibly favours the claim; contradicted: credible evidence only
    against it; mixed: some of each, or credible for part; not_supported: nothing credible.
    Credible = Holm-adjusted, repository-clustered p < 0.05."""
    good = [c for c in comparisons if c]
    if not good:
        return "insufficient"
    if exploratory or min(c["n"] for c in good) < MIN_N:
        return "exploratory"
    sig = [c for c in good if significant(c)]
    favours = [c for c in sig if c["delta"] > 0]
    opposes = [c for c in sig if c["delta"] < 0]
    if opposes and not favours:
        return "contradicted"
    if favours and len(favours) == len(good):
        return "supported"
    if favours or opposes:
        return "mixed"
    return "not_supported"


def said(x):
    ci = x.get("cluster_ci")
    p = x.get("p_holm")
    sig = "" if p is None else (" (significant)" if p < 0.05 else " (not significant)")
    return (f"{label(x['a_name'])} vs {label(x['b_name'])}: {x['delta']:+.3f} {x['metric'].replace('_', ' ')} "
            f"at {budget_label(x['budget'])}" + (f", clustered 95% CI [{ci[0]:+.3f}, {ci[1]:+.3f}]" if ci else "")
            + (f", Holm p {'<0.001' if p < 0.001 else f'{p:.3f}'}" if p is not None else "") + f", n={x['n']}{sig}")


def summary(cohorts, reports, names):
    """The eight questions. Each answer names its cohort, budget, comparisons and sample size."""
    v, f, c = cohorts.get("validation"), cohorts.get("full"), cohorts.get("combined")
    ran = lambda co, *s: co is not None and all(x in co.required + co.partial for x in s)
    jev = [h for h in ("hybrid@100", "hybrid@200") if ran(v, h)]
    top = jev[-1] if jev else None
    family = []  # comparisons that share one Holm correction

    def add(co, a, b, metric="recall"):
        if a and ran(co, a, b):
            x = co.compare(a, b, metric)
            if x:
                family.append(x)
                return x
        return None

    q = {1: [add(v, top, "diffctx"), add(f, "rrf", "diffctx"), add(f, "rrf", "diffctx", "file_recall")],
         2: [add(f, "rrf", s) for s in ("ego", "ppr", "bm25")],
         3: [add(v, h, "rrf") for h in jev],
         4: [add(v, top, s) for s in ("semantic", "bm25_semantic")],
         5: [add(v, top, "rrf", "outside_recall"), add(f, "semantic", "bm25", "outside_recall"),
             add(f, "bm25_semantic", "bm25", "outside_recall")]}
    for x, p in zip(family, stats.holm([x["p"] for x in family])):
        x["p_holm"] = p

    text = {1: ("Does our approach outperform native diffctx?", "validation / full",
                "diffctx selects with its own stopping rule and may leave budget unused; file recall follows its paper."),
            2: ("Does RRF outperform the individual retrieval algorithms?", "full",
                "EGO, PPR and BM25 share diffctx's discovery and candidate pool."),
            3: ("Does Jev measurably improve on RRF alone?", "validation",
                "Unseen changes only; the pilot's result is exploratory and shown separately."),
            4: ("Does Jev outperform conventional embedding retrieval?", "validation",
                "One local embedding model (47M parameters), chosen for throughput; a larger one may do better."),
            5: ("Does semantic reranking improve cross-file retrieval?", "validation / full",
                "Cross-file means outside the files the change modifies; fewer changes have such gold.")}
    out = []
    for n, comps in q.items():
        comps = [x for x in comps if x]
        question, where, limits = text[n]
        out.append({"id": n, "question": question, "status": verdict(comps), "cohort": where,
                    "answer": "; ".join(said(x) for x in comps) or "Not measured.", "comparisons": comps,
                    "n": min((x["n"] for x in comps), default=0), "limitations": limits})

    # 6: quality against cost on the combined cohort.
    if c is not None and c.common:
        lb = reports["combined"]["leaderboard"]
        best = max(c.required, key=lambda s: lb[s]["budgets"][c.budget]["recall"]["mean"] or 0)
        tradeoff = []
        for s in c.required:
            x = c.compare(s, best) if s != best else None
            e = lb[s]
            tradeoff.append({"strategy": s, "recall": e["budgets"][c.budget]["recall"]["mean"], "cost_usd": e["cost_usd"],
                             "p50_ms": e["latency_ms"]["p50"], "p95_ms": e["latency_ms"]["p95"],
                             "offline_ms": sum((e["offline_ms"] or {}).values()) or None, "vs_best": x,
                             "credibly_worse": bool(x and x["cluster_ci"] and x["cluster_ci"][1] < 0)})
        viable = [t for t in tradeoff if not t["credibly_worse"]]
        pick = min(viable, key=lambda t: (t["cost_usd"] or 0, t["p50_ms"] or 0)) if viable else None
        n6 = len([r for r in c.common.values() if has_context(r)])
        out.append({"id": 6, "question": "Which strategy gives the best quality-to-cost trade-off?",
                    "status": "exploratory" if n6 < MIN_N else "answered", "cohort": "combined",
                    "answer": (f"{label(pick['strategy'])}: the cheapest and fastest strategy whose recall at "
                               f"{budget_label(c.budget)} is not credibly below the best ({label(best)}), "
                               f"at ${pick['cost_usd'] or 0:.4f} and {(pick['p50_ms'] or 0) / 1000:.1f} s median per change.")
                    if pick else "No strategy qualifies.",
                    "choice": pick and pick["strategy"], "best": best, "tradeoff": tradeoff, "comparisons": [], "n": n6,
                    "limitations": "Repository-clustered interval against the best; cost is Jev API only; latency "
                                   "excludes shared discovery and, for semantic retrieval, indexing the repository "
                                   "(shown separately as offline time)."})
    # 7: significance across the family.
    sig = [x for x in family if significant(x)]
    out.append({"id": 7, "question": "Are these improvements statistically significant?", "status": "answered",
                "cohort": "all", "n": len(family), "comparisons": family,
                "answer": f"{len(sig)} of {len(family)} pre-specified comparisons are significant after Holm correction "
                          "(repository-clustered bootstrap, 10,000 rounds); "
                          f"{sum(x['delta'] > 0 for x in sig)} favour the first-named strategy.",
                "limitations": "Paired instance-level intervals are narrower; claims rest on the clustered test."})
    # 8: where relevant context is lost, for the best local strategy on every change.
    if f is not None and f.common:
        lb = reports["full"]["leaderboard"]
        best = max(f.required, key=lambda s: lb[s]["budgets"][f.budget]["recall"]["mean"] or 0)
        loss = reports["full"]["losses"][best]
        a, i, o = loss["all"], loss["inside"], loss["outside"]
        answer = (f"For {label(best)} at {budget_label(f.budget)}: {a['found']:.0%} found, {a['missed_ranking']:.0%} "
                  f"lost to ranking, {a['missed_budget']:.0%} would not fit even if chosen perfectly, "
                  f"{a['missed_discovery']:.0%} never discovered.") if a else "Not measured."
        if i and o:
            answer += (f" Within changed files {i['found']:.0%} is found; outside them {o['found']:.0%}, and "
                       f"{o['missed_discovery']:.0%} of the outside code is never discovered.")
        out.append({"id": 8, "question": "Where are we losing relevant context?", "status": "answered",
                    "cohort": "full", "answer": answer, "strategy": best, "losses": loss, "comparisons": [],
                    "n": a["instances"] if a else 0,
                    "limitations": "Shares of annotated unchanged code; annotations are not exhaustive."})
    return sorted(out, key=lambda x: x["id"])


# -- Build -----------------------------------------------------------------------------------

def build(workdir, fingerprint):
    workdir = Path(workdir)
    run = read_json(workdir / "runs" / f"{fingerprint}.json")
    wanted = run["instances"]
    store = Results(workdir / "results.sqlite3")
    stored, failures = store.load(fingerprint)
    store.close()
    cache = JevCache(workdir / "jev-cache.sqlite3")
    usage = cache.usage()
    cache.close()
    by = {}
    for instance, strategy, data in stored:
        by.setdefault(instance, {})[strategy] = data
    settings = Config(**{k: tuple(v) if isinstance(v, list) else v for k, v in run["config"].items()})
    names = [s for s in settings.names() if s != "jev"]
    budgets = [str(b) for b in settings.budgets]
    rows = {i: by[i] for i in wanted if i in by and "_instance" in by[i]}
    pilot = set(wanted[: settings.pilot_instances])
    hybrid = {i for i in wanted if settings.hybrid_ids and settings.runs_hybrid(i)}
    local = [s for s in names if not shortlist_strategy(s)]
    pick = lambda b, fallback: str(b) if str(b) in budgets else fallback
    p_budget, v_budget = pick(settings.pilot_budget, budgets[0]), pick(settings.validation_budget, budgets[-1])
    cohorts = {}
    if pilot:
        cohorts["pilot"] = Cohort("pilot", {i: r for i, r in rows.items() if i in pilot}, names, p_budget, False)
    if hybrid - pilot:
        cohorts["validation"] = Cohort("validation", {i: r for i, r in rows.items() if i in hybrid - pilot}, names,
                                       v_budget, True)
    if hybrid:
        cohorts["combined"] = Cohort("combined", {i: r for i, r in rows.items() if i in hybrid}, names, v_budget, False)
    cohorts["full"] = Cohort("full", rows, local if hybrid else names, v_budget if pilot else p_budget, True)
    reports = {k: cohort_report(c, budgets) for k, c in cohorts.items()}
    frozen_path = workdir / "frozen" / f"{fingerprint}.json"
    frozen = read_json(frozen_path) if frozen_path.exists() else None
    present = [s for s in names if any(s in r for r in rows.values())]
    out = {
        "schema": SCHEMA, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fingerprint": fingerprint, "config": run["config"], "requested": len(wanted), "evaluated": len(rows),
        "frozen": frozen and {k: frozen[k] for k in ("frozen_at", "code_sha256", "fingerprint")},
        "budgets": budgets, "order": present, "labels": {s: label(s) for s in present},
        "about": {s: about(s) for s in present},
        "cost": {"cap_usd": settings.jev_cost_limit_usd, "ledger": usage,
                 "remaining_usd": settings.jev_cost_limit_usd - usage["cost_usd"]},
        "cohort_order": list(reports), "cohorts": reports, "summary": summary(cohorts, reports, names),
        "failures": [x for x in failures if x["instance"] in set(wanted)],
        "coverage": {s: sum(s in r for r in rows.values()) for s in settings.names()},
        "instances": [{
            "id": i, "repo": r["_instance"]["repo"], "language": r["_instance"]["language"],
            "candidates": r["_instance"]["candidates"], "changed_tokens": r["_instance"]["changed_tokens"],
            "units": len(r["_instance"]["units"]), "gold_spans": r["_instance"]["views"]["context"]["gold_spans"],
            "discovery_recall": r["_instance"]["views"]["context"].get("discovery", {}).get("recall"),
            "cohorts": [k for k, c in cohorts.items() if i in c.rows],
            "recall": {s: {b: at(r[s], b, "recall") for b in budgets} for s in present if s in r},
            "file_recall": {s: {b: paper(r[s], b, "file_recall") for b in budgets} for s in present if s in r},
        } for i, r in rows.items()],
    }
    from .report_md import markdown
    write_json(workdir / "report.json", out)
    (workdir / "report.md").write_text(markdown(out))
    return out
