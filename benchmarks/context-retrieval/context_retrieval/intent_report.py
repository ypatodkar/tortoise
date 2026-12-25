"""Developer-intent experiment: PPR + Jev 200 with and without the pull request's own text.

Three variants share candidates, shortlist, budgets and packing; only what Jev is shown differs:
A = PPR + Jev (diff and candidate), B = A plus the PR title, C = A plus title and cleaned description.

Decision rule, fixed before any result: adopt a variant only if its recall gain over A at 8K is
positive and significant after Holm correction (repository-clustered bootstrap). A gain of at least
2 points whose interval includes zero is "promising" and needs a held-out confirmation; anything
else is "do not adopt". Fewer than 30 changes with gold makes every result exploratory.

Everything after the decision (subgroups, restricted comparisons, failure attribution, examples) is
descriptive. Gold is read here only after every ranking was stored.
"""

import json
from pathlib import Path

from . import pr_metadata, stats
from .dataset import Instance, patch_lines, patched_paths
from .report import Cohort, at, entry, has_context, label, losses, rank_metric
from .store import JevCache, Results, read_json

BUDGET = "8000"
VARIANTS = (("ppr_jev", "A"), ("ppr_jev_title", "B"), ("ppr_jev_desc", "C"))
NAMES = tuple(s for s, _ in VARIANTS)
REFERENCE = ("ppr", "rrf", "hybrid@200")  # shown for scale; not part of any decision
PAIRS = (("ppr_jev_title", "ppr_jev"), ("ppr_jev_desc", "ppr_jev"), ("ppr_jev_desc", "ppr_jev_title"))
QUESTIONS = {("ppr_jev_title", "ppr_jev"): "Does the title help?",
             ("ppr_jev_desc", "ppr_jev"): "Does developer intent help overall?",
             ("ppr_jev_desc", "ppr_jev_title"): "Does the description add value beyond the title?"}
TESTED = ("recall", "outside_recall", "token_precision")
MIN_N = 30
PROMISING = 0.02
SHORTLIST = 200
CAUSES = ("retrieved", "not discovered", "outside Jev shortlist", "packing", "ranking")


# -- Decision -------------------------------------------------------------------------------------

def recommend(comparisons, n):
    """The pre-registered decision for B and C against A."""
    out = {}
    for x in comparisons:
        if x["metric"] != "recall" or x["b_name"] != "ppr_jev":
            continue
        sig = x["p_holm"] is not None and x["p_holm"] < 0.05
        if sig and x["delta"] > 0:
            verdict = "adopt"
        elif sig and x["delta"] < 0:
            verdict = "do not adopt (significantly worse)"
        elif x["delta"] >= PROMISING:
            verdict = "promising: confirm on held-out changes"
        else:
            verdict = "do not adopt"
        out[x["a_name"]] = verdict + (" (exploratory: fewer than 30 changes with gold)" if n < MIN_N else "")
    return out


def paired_rank(rows, a, b, key):
    """Paired comparison of a ranking metric (nDCG@10, MRR) on changes with gold."""
    rows = [r for r in rows if has_context(r)]
    pairs = [(rank_metric(r[a], key), rank_metric(r[b], key)) for r in rows]
    return stats.paired(pairs, [r["_instance"]["repo"] for r in rows], 2000)


# -- Characteristics of each change, known before any result ------------------------------------

def bins(value, edges, unit=""):
    """Label of the bin holding `value`; edges are lower bounds in increasing order."""
    for lo, hi in zip(edges, list(edges[1:]) + [None]):
        if value >= lo and (hi is None or value < hi):
            return f"{lo:,}+{unit}" if hi is None else (f"{lo:,}{unit}" if hi - lo == 1 else f"{lo:,}–{hi - 1:,}{unit}")


def characteristics(rows, records, instances):
    """{instance: {dimension: group}}. Fixed bins chosen before the run, except dependency
    complexity, which is split at the sample's terciles of candidate-pool size (not an outcome)."""
    pools = sorted(r["_instance"]["candidates"] for r in rows.values())
    t1, t2 = (pools[len(pools) // 3], pools[2 * len(pools) // 3]) if pools else (0, 0)
    out = {}
    for i, r in rows.items():
        info, inst, rec = r["_instance"], instances.get(i), records.get(i) or {}
        lines = patch_lines(inst.patch) if inst else None
        files = len(patched_paths(inst.patch) - {"/dev/null"}) if inst else None
        pool = info["candidates"]
        out[i] = {
            "PR size (changed lines)": None if lines is None else
            "small (<300)" if lines < 300 else "medium (300–1,000)" if lines <= 1000 else "large (>1,000)",
            "Description quality": rec.get("quality", "missing") if rec.get("quality") != "none" else "missing",
            "Language": info["language"],
            "Changed files": None if files is None else bins(files, (1, 2, 4), " files"),
            "Changed functions (fragments)": bins(info["changed_fragments"], (0, 2, 4, 8)),
            "Repository": info["repo"],
            "Dependency complexity (candidate pool)":
                f"low (<{t1:,})" if pool < t1 else f"medium ({t1:,}–{t2 - 1:,})" if pool < t2 else f"high ({t2:,}+)",
            "_lines": lines, "_files": files,
        }
    return out


ORDER = {"PR size (changed lines)": ["small (<300)", "medium (300–1,000)", "large (>1,000)"],
         "Description quality": ["missing", "unknown", "short", "medium", "detailed"]}


def stratum(name, rows):
    ctx = [r for r in rows if has_context(r)]
    mean = lambda s: stats.mean([at(r[s], BUDGET, "recall") for r in ctx])
    out = {"group": name, "changes": len(rows), "with_gold": len(ctx),
           "repositories": len({r["_instance"]["repo"] for r in rows}), "recall": {s: mean(s) for s in NAMES}}
    for a, b in PAIRS:
        d = [at(r[a], BUDGET, "recall") - at(r[b], BUDGET, "recall") for r in ctx]
        out[f"{a}-{b}"] = {"delta": stats.mean(d), "wlt": [sum(x > 1e-9 for x in d), sum(x < -1e-9 for x in d),
                                                          sum(abs(x) <= 1e-9 for x in d)]}
    return out


def breakdowns(rows, traits):
    out = {}
    for dim in next(iter(traits.values()), {}):
        if dim.startswith("_"):
            continue
        groups = {}
        for i, r in rows.items():
            if traits[i][dim] is not None:
                groups.setdefault(traits[i][dim], []).append(r)
        order = ORDER.get(dim) or sorted(groups, key=lambda g: (-len(groups[g]), g))
        out[dim] = [stratum(g, groups[g]) for g in order if g in groups]
    return out


# -- Failure attribution, per gold span ---------------------------------------------------------

def cause(span, strategy, inspection):
    """Why one gold span was or was not retrieved by `strategy` at 8K.

    not discovered: no candidate covers it, so no ranking could retrieve it (candidate generation).
    outside Jev shortlist: discovered, not in RRF's top 200, and not in a file the change edits
      (where PPR keeps its own picks), so Jev never judged it (candidate generation / shortlist).
    packing: ranked above the lowest-ranked fragment that was kept, yet left out because it did not
      fit the remaining budget (context packing).
    ranking: judged by Jev or PPR but ranked below everything kept (reranking).
    """
    g, n = span
    st = inspection["strategies"].get(strategy)
    if st is None:
        return None
    if st["selected"].get(BUDGET, {}).get("found", [False] * (n + 1))[n]:
        return "retrieved"
    if not g["discovered"]:
        return "not discovered"
    rrf = (inspection["strategies"].get("rrf") or {}).get("ranks", [None] * (n + 1))[n]
    if not g["changed_file"] and (rrf is None or rrf > SHORTLIST):
        return "outside Jev shortlist"
    rank = st["ranks"][n]
    top = {cid: k for k, (cid, _) in enumerate(st["top"], 1)}
    kept = [top.get(cid) for cid in st["selected"].get(BUDGET, {}).get("ids", [])]
    deepest = None if None in kept else max(kept, default=0)
    if rank is not None and (deepest is None and rank <= len(top) or deepest is not None and rank < deepest):
        return "packing"
    return "ranking"


def attribution(rows, inspections):
    """Per variant, how unchanged gold spans end up; and per pair, spans gained and lost by cause."""
    per, moves = {s: dict.fromkeys(CAUSES, 0) for s in NAMES}, {}
    spans_by = {}
    for i in rows:
        ins = inspections.get(i)
        if not ins:
            continue
        spans = [(g, n) for n, g in enumerate(ins["gold"]) if not g["given"]]
        spans_by[i] = spans
        for s in NAMES:
            for sp in spans:
                c = cause(sp, s, ins)
                if c:
                    per[s][c] += 1
    for a, b in PAIRS:
        gained, lost = {}, {}
        for i, spans in spans_by.items():
            for sp in spans:
                ca, cb = cause(sp, a, inspections[i]), cause(sp, b, inspections[i])
                if ca == "retrieved" and cb != "retrieved":
                    gained[cb] = gained.get(cb, 0) + 1  # what B (the reference) lost it to
                elif cb == "retrieved" and ca != "retrieved":
                    lost[ca] = lost.get(ca, 0) + 1
        moves[f"{a}-{b}"] = {"gained": gained, "lost": lost}
    return {"spans": sum(len(s) for s in spans_by.values()), "per_variant": per, "moves": moves}


# -- Examples -------------------------------------------------------------------------------------

def span_view(ins, n, strategies):
    g = ins["gold"][n]
    return {"path": g["path"], "lines": [g["start"], g["end"]], "changed_file": g["changed_file"],
            "discovered": g["discovered"], "rrf_rank": (ins["strategies"].get("rrf") or {}).get("ranks", [None] * (n + 1))[n],
            **{s: {"rank": ins["strategies"][s]["ranks"][n], "cause": cause((g, n), s, ins)}
               for s in strategies if s in ins["strategies"]}}


def new_picks(ins, a, b, k=4):
    """Fragments `a` kept at 8K that `b` did not, with whether each is relevant."""
    ids_a = ins["strategies"][a]["selected"].get(BUDGET, {}).get("ids", [])
    ids_b = set(ins["strategies"][b]["selected"].get(BUDGET, {}).get("ids", []))
    out = []
    for cid in ids_a:
        if cid not in ids_b and cid in ins["fragments"]:
            f = ins["fragments"][cid]
            out.append({"id": cid, "symbol": f["symbol"], "relevant": f["relevant"], "tokens": f["tokens"],
                        "changed_file": f["changed_file"]})
    return out[:k]


def examples(rows, records, inspections, a, b, k=4):
    """Changes where `a` gained or lost most recall against `b`, with what changed."""
    scored = []
    for i, r in rows.items():
        if not has_context(r):
            continue
        ra, rb = at(r[a], BUDGET, "recall"), at(r[b], BUDGET, "recall")
        rec, ins = records.get(i) or {}, inspections.get(i)
        x = {"instance": i, "repo": r["_instance"]["repo"], "delta": ra - rb, "a": ra, "b": rb,
             "outside_a": at(r[a], BUDGET, "outside_recall"), "outside_b": at(r[b], BUDGET, "outside_recall"),
             "ndcg_a": rank_metric(r[a], "ndcg@10"), "ndcg_b": rank_metric(r[b], "ndcg@10"),
             "changed_tokens": r["_instance"]["changed_tokens"], "quality": rec.get("quality"),
             "title": rec.get("title"), "description": rec.get("description") or "",
             "modified": (ins or {}).get("modified", []), "spans": [], "picked_a": [], "picked_b": []}
        if ins:
            x["spans"] = [span_view(ins, n, (b, a)) for n, g in enumerate(ins["gold"]) if not g["given"]]
            x["picked_a"], x["picked_b"] = new_picks(ins, a, b), new_picks(ins, b, a)
        scored.append(x)
    scored.sort(key=lambda x: x["delta"])
    return {"improved": [x for x in reversed(scored) if x["delta"] > 1e-9][:k],
            "degraded": [x for x in scored if x["delta"] < -1e-9][:k]}


# -- How Jev's scores moved -----------------------------------------------------------------------

def spearman(x, y):
    import numpy as np
    if len(x) < 3:
        return None
    rx, ry = np.argsort(np.argsort(x)), np.argsort(np.argsort(y))
    if rx.std() == 0 or ry.std() == 0:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def jev_shift(workdir, config, rows, records, inspections):
    """Per change, Jev's answers for A, B and C on the same RRF top-200 shortlist, read from the cache
    (the whole change; a change split into review units is judged on its whole-change shortlist).
    A candidate overlaps gold if it shares any line with an unchanged gold span."""
    from .jev import JevScorer
    from .runner import Part
    from .scorers import RrfScorer, pr_text
    intents = (("ppr_jev", None), ("ppr_jev_title", "title"), ("ppr_jev_desc", "description"))
    cache = JevCache(Path(workdir) / "jev-cache.sqlite3")
    jev = JevScorer(config, cache, "unused")
    out = {}
    try:
        for i, r in rows.items():
            path = Path(workdir) / "candidates" / f"{i}.json.gz"
            if not path.exists():
                continue
            p = Part(read_json(path))
            short = [x for x, _ in RrfScorer(config.rrf_k).rank(p.diff, p.context, p.scoring_ms).ranked[:SHORTLIST]]
            scores = {}
            for s, intent in intents:
                _, _, keys, cached, batches = jev.plan(p.diff, short, pr_text(records.get(i), intent))
                if batches:
                    break
                scores[s] = [cached[keys[x.id]]["score"] for x in short]
            if len(scores) < 3:
                continue
            gold = [(g["path"], g["start"], g["end"]) for g in (inspections.get(i) or {}).get("gold", []) if not g["given"]]
            hits = [any(x.path == gp and x.start <= ge and x.end >= gs for gp, gs, ge in gold) for x in short]
            order = {s: sorted(range(len(short)), key=lambda k: (-v[k], k)) for s, v in scores.items()}
            rank = {s: {k: n for n, k in enumerate(o, 1)} for s, o in order.items()}
            sel = {s: set(r[s]["selected"].get(BUDGET, [])) for s, _ in intents}
            x = {"shortlist": len(short), "gold_candidates": sum(hits),
                 "mean_score": {s: sum(v) / len(v) for s, v in scores.items()},
                 "gold_mean_rank": {s: (sum(rank[s][k] for k, h in enumerate(hits) if h) / sum(hits)) if any(hits) else None
                                    for s in scores},
                 "gold_mean_score": {s: (sum(v[k] for k, h in enumerate(hits) if h) / sum(hits)) if any(hits) else None
                                     for s, v in scores.items()},
                 "other_mean_score": {s: (sum(v[k] for k, h in enumerate(hits) if not h) / (len(v) - sum(hits)))
                                      if len(v) > sum(hits) else None for s, v in scores.items()}}
            for a, b in PAIRS:
                d = [abs(u - v) for u, v in zip(scores[a], scores[b])]
                x[f"{a}-{b}"] = {
                    "mean_abs_delta": sum(d) / len(d), "max_abs_delta": max(d),
                    "bucket_changed": sum(round(u) != round(v) for u, v in zip(scores[a], scores[b])) / len(d),
                    "spearman": spearman(scores[a], scores[b]),
                    "top10_overlap": len(set(order[a][:10]) & set(order[b][:10])) / min(10, len(short)),
                    "top20_overlap": len(set(order[a][:20]) & set(order[b][:20])) / min(20, len(short)),
                    "selection_jaccard": len(sel[a] & sel[b]) / len(sel[a] | sel[b]) if sel[a] | sel[b] else 1.0,
                    "gold_rank_shift": None if not any(hits) else x["gold_mean_rank"][a] - x["gold_mean_rank"][b]}
            out[i] = x
    finally:
        cache.close()
    return out


def shift_summary(shift):
    m = lambda v: stats.mean([y for y in v if y is not None])
    out = {"changes": len(shift), "with_gold_in_shortlist": sum(bool(x["gold_candidates"]) for x in shift.values())}
    for a, b in PAIRS:
        k = f"{a}-{b}"
        xs = [x[k] for x in shift.values()]
        g = [x for x in xs if x["gold_rank_shift"] is not None]
        out[k] = {"mean_abs_delta": m([x["mean_abs_delta"] for x in xs]), "max_abs_delta": max((x["max_abs_delta"] for x in xs), default=None),
                  "bucket_changed": m([x["bucket_changed"] for x in xs]), "spearman": m([x["spearman"] for x in xs]),
                  "top10_overlap": m([x["top10_overlap"] for x in xs]), "top20_overlap": m([x["top20_overlap"] for x in xs]),
                  "selection_jaccard": m([x["selection_jaccard"] for x in xs]),
                  "selection_changed": sum(x["selection_jaccard"] < 1 for x in xs),
                  "gold_rank_shift": m([x["gold_rank_shift"] for x in g]),
                  "gold_rank_better": sum(x["gold_rank_shift"] < -1e-9 for x in g),
                  "gold_rank_worse": sum(x["gold_rank_shift"] > 1e-9 for x in g)}
    for s, _ in VARIANTS:
        out[s] = {"gold_mean_score": m([x["gold_mean_score"][s] for x in shift.values()]),
                  "other_mean_score": m([x["other_mean_score"][s] for x in shift.values()]),
                  "gold_mean_rank": m([x["gold_mean_rank"][s] for x in shift.values()])}
    return out


def shift_examples(rows, records, inspections, shift, a, b, k=3):
    """When recall never moves, the changes where Jev moved gold-overlapping candidates furthest."""
    key = f"{a}-{b}"
    ranked = sorted((i for i in shift if shift[i][key]["gold_rank_shift"] is not None),
                    key=lambda i: shift[i][key]["gold_rank_shift"])
    pick = lambda ids: [i for i in ids if abs(shift[i][key]["gold_rank_shift"]) > 1e-9][:k]
    full = examples({i: rows[i] for i in shift if i in rows}, records, inspections, a, b, k=len(rows))
    by = {x["instance"]: x for x in full["improved"] + full["degraded"]}
    def detail(i):
        if i in by:
            x = dict(by[i])
        else:
            r, rec, ins = rows[i], records.get(i) or {}, inspections.get(i) or {}
            x = {"instance": i, "repo": r["_instance"]["repo"], "delta": 0.0, "a": at(r[a], BUDGET, "recall"),
                 "b": at(r[b], BUDGET, "recall"), "outside_a": at(r[a], BUDGET, "outside_recall"),
                 "outside_b": at(r[b], BUDGET, "outside_recall"), "ndcg_a": rank_metric(r[a], "ndcg@10"),
                 "ndcg_b": rank_metric(r[b], "ndcg@10"), "changed_tokens": r["_instance"]["changed_tokens"],
                 "quality": rec.get("quality"), "title": rec.get("title"), "description": rec.get("description") or "",
                 "modified": ins.get("modified", []),
                 "spans": [span_view(ins, n, (b, a)) for n, g in enumerate(ins.get("gold", [])) if not g["given"]],
                 "picked_a": new_picks(ins, a, b) if ins else [], "picked_b": new_picks(ins, b, a) if ins else []}
        return x | {"shift": shift[i][key], "gold_mean_rank": shift[i]["gold_mean_rank"],
                    "gold_candidates": shift[i]["gold_candidates"]}
    return {"improved": [detail(i) for i in pick(ranked)], "degraded": [detail(i) for i in pick(list(reversed(ranked)))]}


# -- Latency and spend ----------------------------------------------------------------------------

def latency(rows, s):
    """Three kinds, never mixed: the attributed estimate every report uses (each cached answer charged
    the API time it took when first asked, at the configured concurrency, plus local phases); and the
    wall time measured in this run, separately for changes with fresh Jev requests and fully cached ones."""
    vals = [r[s] for r in rows if s in r]
    est = [v["latency_ms"] for v in vals]
    live = [v["wall_ms"] for v in vals if v.get("wall_ms") is not None and (v.get("api") or {}).get("fresh_questions")]
    cached = [v["wall_ms"] for v in vals if v.get("wall_ms") is not None and not (v.get("api") or {}).get("fresh_questions")]
    q = lambda v, p: stats.percentile(v, p)
    return {"estimated": {"n": len(est), "p50": q(est, .5), "p95": q(est, .95)},
            "measured_live": {"n": len(live), "p50": q(live, .5), "p95": q(live, .95)},
            "measured_cached": {"n": len(cached), "p50": q(cached, .5), "p95": q(cached, .95)}}


# -- Build ----------------------------------------------------------------------------------------

def build(workdir, config, parquet=None):
    workdir = Path(workdir)
    fp = config.fingerprint()
    run = read_json(workdir / "runs" / f"{fp}.json")
    store = Results(workdir / "results.sqlite3")
    stored, failures = store.load(fp)
    store.close()
    cache = JevCache(workdir / "jev-cache.sqlite3")
    usage = cache.usage()
    cache.close()
    records = pr_metadata.load(workdir / config.pr_metadata, config.pr_metadata_sha256)
    by = {}
    for instance, strategy, data in stored:
        by.setdefault(instance, {})[strategy] = data
    reference = [s for s in REFERENCE if any(s in by.get(i, {}) for i in run["instances"])]
    names = [*reference, *NAMES]
    rows = {i: by[i] for i in run["instances"] if i in by and all(s in by[i] for s in ("_instance", *NAMES))}
    cohort = Cohort("intent", rows, names, BUDGET, False)
    n_gold = sum(has_context(r) for r in rows.values())

    instances = {}
    parquet = Path(parquet or workdir / "contextbench_verified.parquet")
    if parquet.exists():
        import pyarrow.parquet as pq
        cols = list(Instance.__dataclass_fields__)
        for x in pq.read_table(parquet, columns=cols).to_pylist():
            if x["instance_id"] in rows:
                instances[x["instance_id"]] = Instance(**x)
    inspections = {}
    for i in rows:
        path = workdir / "inspect" / fp / f"{i}.json.gz"
        if path.exists():
            inspections[i] = read_json(path)

    leaderboard = {s: entry(cohort, s, [BUDGET]) for s in names}
    comparisons = [cohort.compare(a, b, m, BUDGET) for a, b in PAIRS for m in TESTED]
    comparisons = [x for x in comparisons if x]
    for x, p in zip(comparisons, stats.holm([x["p"] for x in comparisons])):
        x["p_holm"] = p
    ranking = [paired_rank(list(rows.values()), a, b, k) | {"a_name": a, "b_name": b, "metric": k}
               for a, b in PAIRS for k in ("ndcg@10", "mrr")]
    # B vs C on changes whose description survived cleaning: where C's question differs from B's.
    described = {i: r for i, r in rows.items() if (records.get(i) or {}).get("description")}
    restricted = Cohort("described", described, names, BUDGET, False)
    restricted_cmp = [x for x in (restricted.compare("ppr_jev_desc", "ppr_jev_title", m, BUDGET) for m in TESTED) if x]
    restricted_rank = [paired_rank(list(described.values()), "ppr_jev_desc", "ppr_jev_title", k)
                       | {"a_name": "ppr_jev_desc", "b_name": "ppr_jev_title", "metric": k} for k in ("ndcg@10", "mrr")]
    traits = characteristics(rows, records, instances)
    shift = jev_shift(workdir, config, rows, records, inspections)
    used = [r for r in records.values() if r.get("instance_id") in rows]
    report = {
        "fingerprint": fp, "budget": int(BUDGET), "changes": len(rows), "with_gold": n_gold,
        "with_outside_gold": sum(at(r["ppr_jev"], BUDGET, "outside_recall") is not None for r in rows.values()),
        "repositories": len({r["_instance"]["repo"] for r in rows.values()}),
        "exploratory": True,  # a first look on 50 changes, whatever the result
        "variants": {s: {"key": k, "label": label(s)} for s, k in VARIANTS}, "reference": reference,
        "leaderboard": leaderboard, "latency": {s: latency(list(rows.values()), s) for s in names},
        "comparisons": comparisons, "ranking": ranking,
        "restricted": {"changes": len(described), "with_gold": sum(has_context(r) for r in described.values()),
                       "comparisons": restricted_cmp, "ranking": restricted_rank},
        "recommendation": recommend(comparisons, n_gold),
        "breakdowns": breakdowns(rows, traits),
        "losses": {s: losses(cohort, s, BUDGET) for s in NAMES},
        "attribution": attribution(rows, inspections),
        "examples": {f"{a}-{b}": examples(rows, records, inspections, a, b) for a, b in PAIRS},
        "jev_shift": shift_summary(shift), "jev_shift_changes": shift,
        "shift_examples": {f"{a}-{b}": shift_examples(rows, records, inspections, shift, a, b) for a, b in PAIRS},
        "metadata": {"description_tokens": config.pr_description_tokens,
                     "with_description": sum(bool(r.get("description")) for r in used),
                     "truncated": sum(bool(r.get("description_truncated")) for r in used),
                     "renamed_titles": sum(bool(r.get("title_renamed")) for r in used),
                     "edited_descriptions": sum(bool(r.get("description_edits")) for r in used)},
        "ledger": usage, "failures": [list(f) for f in failures],
        "fresh_questions": {s: sum((r[s].get("api") or {}).get("fresh_questions", 0) for r in rows.values()) for s in NAMES},
    }
    (workdir / "intent-report.json").write_text(json.dumps(report, indent=1, default=str))
    (workdir / "intent-report.md").write_text(markdown(report))
    return report


# -- Markdown -------------------------------------------------------------------------------------

def pct(x):
    return "–" if x is None else f"{x * 100:.1f}%"


def pts(x):
    return "–" if x is None else f"{x * 100:+.1f} pts"


def ci(x):
    return "–" if not x else f"[{x[0] * 100:+.1f}, {x[1] * 100:+.1f}]"


def sec(ms):
    return "–" if ms is None else f"{ms / 1000:.1f} s"


def num(x, spec):
    return "–" if x is None else format(x, spec)


def pval(p):
    return "–" if p is None else "<0.001" if p < 0.001 else f"{p:.3f}"


def markdown(r):
    L = lambda s: f"{r['variants'][s]['key']}: {r['variants'][s]['label']}" if s in r["variants"] else label(s)
    K = lambda s: r["variants"][s]["key"] if s in r["variants"] else label(s)
    out = ["# Developer intent: does the PR's title and description help PPR + Jev?", "",
           f"{r['changes']} changes ({r['with_gold']} with unchanged gold context, {r['with_outside_gold']} with gold "
           f"outside the changed files) from {r['repositories']} repositories, budget {r['budget'] // 1000}K, run "
           f"`{r['fingerprint']}`. Exploratory: a first look on 50 changes; any adoption needs a held-out confirmation.", "",
           "Decision rule, fixed before the run: adopt only if the recall gain over A is positive and significant after "
           "Holm correction (repository-clustered bootstrap); a gain of 2 points or more with an interval that includes "
           "zero is promising and needs confirmation; otherwise do not adopt.", "", "## Recommendation", ""]
    for s, verdict in r["recommendation"].items():
        out.append(f"- **{L(s)}**: {verdict}.")
    out += ["", "## Results at 8K", "",
            "| Strategy | Recall@8K [clustered CI] | Precision@8K | MRR | nDCG@10 | Cross-file recall | "
            "Context utilization | Jev input tokens per PR | Cost per PR |", "|" + " --- |" * 9]
    for s, e in r["leaderboard"].items():
        m = e["budgets"][str(r["budget"])]
        api = e["api"] or {}
        out.append(f"| {L(s)} | {pct(m['recall']['mean'])} {ci(m['recall'].get('cluster_ci'))} | "
                   f"{pct(m['token_precision']['mean'])} | {e['ranking']['mrr']:.3f} | {e['ranking']['ndcg@10']:.3f} | "
                   f"{pct(m['outside_recall']['mean'])} (n={m['outside_recall']['n']}) | {pct(m['utilization']['mean'])} | "
                   f"{api.get('input_tokens', 0):,.0f} | ${e['cost_usd']:.4f} |")
    out += ["", "Precision@8K is token precision: the share of retrieved tokens in relevant fragments. Cross-file recall "
            "counts only gold outside the files the change edits. Context utilization is tokens used over the 8K budget. "
            "Cost per PR is what each variant's Jev questions cost on their own, whether answered now or from the cache; "
            "PPR, RRF and RRF + Jev are references, not part of the decision.", "",
            "## Latency", "",
            "| Strategy | Estimated P50 | Estimated P95 | Measured live P50 | Measured live P95 (n) | "
            "Cached replay P50 | Cached replay P95 (n) |", "|" + " --- |" * 7]
    for s, x in r["latency"].items():
        e, lv, cc = x["estimated"], x["measured_live"], x["measured_cached"]
        out.append(f"| {L(s)} | {sec(e['p50'])} | {sec(e['p95'])} | {sec(lv['p50'])} | {sec(lv['p95'])} ({lv['n']}) | "
                   f"{sec(cc['p50'])} | {sec(cc['p95'])} ({cc['n']}) |")
    out += ["", "*Estimated*: ranking plus packing, with every Jev answer charged the API time measured when it was first "
            "asked, at the configured concurrency; comparable across variants, and what earlier reports show. "
            "*Measured live*: wall time of the scoring call in this run on changes that sent Jev requests. *Cached replay*: "
            "the same on changes answered entirely from the cache (A everywhere; C where it asks B's question). Shared "
            "candidate discovery is excluded from all three.", "",
            "## Paired comparisons", "", "| Question | Comparison | Metric | n | Delta | Paired 95% CI | "
            "Clustered 95% CI | Holm p | W–L–T |", "|" + " --- |" * 9]
    for x in r["comparisons"]:
        out.append(f"| {QUESTIONS[(x['a_name'], x['b_name'])]} | {K(x['a_name'])} − {K(x['b_name'])} | "
                   f"{x['metric'].replace('_', ' ')} | {x['n']} | {pts(x['delta'])} | {ci(x['ci'])} | "
                   f"{ci(x['cluster_ci'])} | {pval(x['p_holm'])} | {x['wins']}–{x['losses']}–{x['ties']} |")
    out += ["", "Holm correction across these nine tests. Ranking metrics (descriptive):", "",
            "| Comparison | Metric | n | Delta | Clustered 95% CI | W–L–T |", "|" + " --- |" * 6]
    for x in r["ranking"]:
        if x.get("n"):
            c = x["cluster_ci"]
            out.append(f"| {K(x['a_name'])} − {K(x['b_name'])} | {x['metric']} | {x['n']} | {x['delta']:+.3f} | "
                       + (f"[{c[0]:+.3f}, {c[1]:+.3f}]" if c else "–") + f" | {x['wins']}–{x['losses']}–{x['ties']} |")
    rs = r["restricted"]
    out += ["", f"### C − B on changes with a usable description ({rs['changes']} changes, {rs['with_gold']} with gold)", "",
            "Elsewhere C asks exactly B's question, so ties there are by construction. Descriptive, outside the Holm family.",
            "", "| Metric | n | Delta | Clustered 95% CI | p (unadjusted) | W–L–T |", "|" + " --- |" * 6]
    for x in rs["comparisons"]:
        out.append(f"| {x['metric'].replace('_', ' ')} | {x['n']} | {pts(x['delta'])} | {ci(x['cluster_ci'])} | "
                   f"{pval(x['p'])} | {x['wins']}–{x['losses']}–{x['ties']} |")
    for x in rs["ranking"]:
        if x.get("n"):
            c = x["cluster_ci"]
            out.append(f"| {x['metric']} | {x['n']} | {x['delta']:+.3f} | " + (f"[{c[0]:+.3f}, {c[1]:+.3f}]" if c else "–")
                       + f" | {pval(x['p'])} | {x['wins']}–{x['losses']}–{x['ties']} |")
    out += ["", "## Breakdowns", "", "Recall@8K by group. Small groups are descriptive only; read the counts before the "
            "deltas. W–L–T counts changes with gold.", ""]
    for dim, groups in r["breakdowns"].items():
        out += [f"### {dim}", "", "| Group | Changes | With gold | Repos | A | B | C | B − A (W–L–T) | C − A (W–L–T) | "
                "C − B (W–L–T) |", "|" + " --- |" * 10]
        for g in groups:
            rec = g["recall"]
            cell = lambda k: f"{pts(g[k]['delta'])} ({'–'.join(map(str, g[k]['wlt']))})"
            out.append(f"| {g['group']} | {g['changes']} | {g['with_gold']} | {g['repositories']} | "
                       f"{pct(rec['ppr_jev'])} | {pct(rec['ppr_jev_title'])} | {pct(rec['ppr_jev_desc'])} | "
                       f"{cell('ppr_jev_title-ppr_jev')} | {cell('ppr_jev_desc-ppr_jev')} | "
                       f"{cell('ppr_jev_desc-ppr_jev_title')} |")
        out.append("")
    out += ["Description quality is the cleaned description's estimated length before the 300-token cut: missing (none "
            "after cleaning), short (under 30), medium (30–149), detailed (150+); unknown when GitHub's edit history "
            "does not reach the original description, which is then left out. Changed functions are the diffctx "
            "fragments the change touches. Dependency complexity is the size of the shared candidate pool, split at the "
            "sample's terciles.", "", "## Where relevant context is lost", ""]
    out += ["| Variant | Found | Missed: ranking | Missed: budget | Missed: discovery |", "|" + " --- |" * 5]
    for s, x in r["losses"].items():
        a = x.get("all")
        if a:
            out.append(f"| {L(s)} | {pct(a['found'])} | {pct(a['missed_ranking'])} | {pct(a['missed_budget'])} | "
                       f"{pct(a['missed_discovery'])} |")
    at_ = r["attribution"]
    out += ["", f"Per gold span ({at_['spans']} unchanged spans):", "",
            "| Variant | " + " | ".join(CAUSES) + " |", "|" + " --- |" * (len(CAUSES) + 1)]
    for s, x in at_["per_variant"].items():
        out.append(f"| {L(s)} | " + " | ".join(str(x[c]) for c in CAUSES) + " |")
    out += ["", "*Not discovered* and *outside Jev shortlist* are candidate-generation failures: Jev never saw the code. "
            "*Packing*: ranked above something that was kept, but left out because it did not fit. *Ranking*: judged, "
            "but ranked below everything kept (Jev reranking, or PPR in the edited files).", "",
            "| Pair | Spans gained (and what the reference lost them to) | Spans lost (and why) |", "| --- | --- | --- |"]
    for key, x in at_["moves"].items():
        a, b = key.split("-")
        fmt = lambda d: ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda kv: -kv[1])) or "none"
        out.append(f"| {K(a)} vs {K(b)} | {sum(x['gained'].values())}: {fmt(x['gained'])} | "
                   f"{sum(x['lost'].values())}: {fmt(x['lost'])} |")
    js = r["jev_shift"]
    out += ["", "## How Jev's scores moved", "",
            f"Jev's answers for all three variants on the same RRF top-200 shortlist, from the cache, on {js['changes']} "
            f"changes ({js['with_gold_in_shortlist']} with a gold-overlapping candidate in the shortlist). Scores are Jev's "
            "expected rubric score, 0–4.", "",
            "| Pair | Mean abs score change | Max | Bucket changed | Spearman | Top-10 overlap | Top-20 overlap | "
            "8K selection Jaccard (changes differing) | Gold mean rank shift (better–worse) |", "|" + " --- |" * 9]
    for a, b in PAIRS:
        x = js[f"{a}-{b}"]
        f2 = lambda v: "–" if v is None else f"{v:.3f}"
        out.append(f"| {K(a)} vs {K(b)} | {f2(x['mean_abs_delta'])} | {f2(x['max_abs_delta'])} | {pct(x['bucket_changed'])} | "
                   f"{f2(x['spearman'])} | {pct(x['top10_overlap'])} | {pct(x['top20_overlap'])} | "
                   f"{pct(x['selection_jaccard'])} ({x['selection_changed']}) | "
                   f"{num(x['gold_rank_shift'], '+.2f')} "
                   f"({x['gold_rank_better']}–{x['gold_rank_worse']}) |")
    out += ["", "| Variant | Mean score, gold-overlapping candidates | Mean score, others | Mean Jev rank of gold-overlapping |",
            "|" + " --- |" * 4]
    for s, _ in VARIANTS:
        x = js[s]
        f2 = lambda v: "–" if v is None else f"{v:.3f}"
        out.append(f"| {L(s)} | {f2(x['gold_mean_score'])} | {f2(x['other_mean_score'])} | "
                   f"{num(x['gold_mean_rank'], '.1f')} |")
    out += ["", "*Bucket changed*: share of candidates whose rounded score differs. *Gold mean rank shift*: mean change in "
            "the Jev rank (1 = best of 200) of gold-overlapping candidates; negative means they moved up. A candidate "
            "overlaps gold if it shares any line with an unchanged gold span."]
    for key, ex in [*r["examples"].items(), *(("shift:" + k, v) for k, v in r["shift_examples"].items())]:
        shifted = key.startswith("shift:")
        a, b = key.removeprefix("shift:").split("-")
        for kind in ("improved", "degraded"):
            what = "moved gold-overlapping candidates up the most" if kind == "improved" else "moved them down the most"
            out += ["", f"## {K(a)} {kind} the most against {K(b)}" if not shifted else f"## {K(a)} vs {K(b)}: Jev {what}", ""]
            if not ex[kind]:
                out.append("None.")
            for x in ex[kind]:
                out.append(f"### `{x['instance'].rsplit('__', 1)[-1]}` {x['repo']}: recall {pct(x['b'])} → {pct(x['a'])} "
                           f"({pts(x['delta'])})")
                out.append("")
                out.append(f"- Title: “{x['title']}”. Description ({x['quality']}): "
                           + (f"“{x['description'][:300].replace(chr(10), ' ')}”" if x["description"] else "none"))
                if x.get("shift"):
                    sh = x["shift"]
                    out.append(f"- Jev: gold-overlapping candidates in the shortlist {x['gold_candidates']}, mean rank "
                               f"{x['gold_mean_rank'][b]:.1f} → {x['gold_mean_rank'][a]:.1f}; mean abs score change "
                               f"{sh['mean_abs_delta']:.3f}; top-20 overlap {pct(sh['top20_overlap'])}; 8K selection "
                               f"Jaccard {pct(sh['selection_jaccard'])}.")
                out.append(f"- Changed files: {', '.join(x['modified'][:6])}; {x['changed_tokens']:,} changed tokens. "
                           f"Cross-file recall {pct(x['outside_b'])} → {pct(x['outside_a'])}; nDCG@10 "
                           f"{x['ndcg_b'] or 0:.3f} → {x['ndcg_a'] or 0:.3f}.")
                for sp in x["spans"]:
                    sa, sb = sp.get(a, {}), sp.get(b, {})
                    if sa.get("cause") != sb.get("cause"):
                        out.append(f"- Gold `{sp['path']}:{sp['lines'][0]}-{sp['lines'][1]}`"
                                   f"{' (changed file)' if sp['changed_file'] else ''}: {K(b)} rank {sb.get('rank')} "
                                   f"({sb.get('cause')}) → {K(a)} rank {sa.get('rank')} ({sa.get('cause')}); RRF rank "
                                   f"{sp['rrf_rank']}{' (in shortlist)' if sp['rrf_rank'] and sp['rrf_rank'] <= SHORTLIST else ''}.")
                fmt = lambda picks: "; ".join(f"`{p['id']}`{' ✓' if p['relevant'] else ''}" for p in picks) or "none"
                out.append(f"- Kept at 8K only by {K(a)} (✓ = relevant fragment): {fmt(x['picked_a'])}. "
                           f"Only by {K(b)}: {fmt(x['picked_b'])}.")
                out.append("")
    m = r["metadata"]
    out += ["## Metadata and spend", "",
            f"- Descriptions present after cleaning: {m['with_description']} of {r['changes']}; cut at "
            f"{m['description_tokens']} estimated tokens: {m['truncated']}.",
            f"- Original text used: {m['renamed_titles']} titles were renamed later and {m['edited_descriptions']} "
            "descriptions edited later; the versions from when each PR was opened were used.",
            f"- Fresh Jev questions in this run: " + ", ".join(f"{K(s)} {n:,}" for s, n in r["fresh_questions"].items()) + ".",
            f"- Jev ledger in this workdir: {r['ledger']['requests']} requests, ${r['ledger']['cost_usd']:.4f}.",
            f"- Failures: {len(r['failures'])}.", ""]
    return "\n".join(out)
