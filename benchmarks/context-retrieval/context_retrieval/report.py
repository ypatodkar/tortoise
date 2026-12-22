"""Aggregate stored results into report.json and report.md."""

import random
from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .store import JevCache, Results, read_json, write_json

MIN_DECISIVE = 30
ROUNDS = 2000
VIEWS = {"context": "Unchanged context (primary)", "diff": "Only the diff is free", "full": "All gold, changed fragments pinned first"}
SIZES = ((0, 100), (100, 400), (400, 1600), (1600, None))  # changed-code tokens
SCOPES = {"": "All", "inside_": "Within changed files", "outside_": "Outside changed files"}
PHASES = ("discovery", "graph_build", "rank", "fusion", "jev_api", "selection", "packing")
SUBSET = ("jev",)  # strategies run on a predetermined subset only
PAPER = ("file_recall", "file_precision", "nontrivial_file_recall", "fragment_recall", "fragment_precision", "line_f1")


def label(name):
    if name.startswith("hybrid@"):
        return f"RRF + Jev, top {name.split('@')[1]}"
    return {"ego": "EGO", "ppr": "PPR", "bm25": "BM25", "rrf": "RRF", "jev": "Full Jev", "diffctx": "diffctx"}.get(name, name)


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def percentile(values, q):
    values = sorted(v for v in values if v is not None)
    return values[min(len(values) - 1, int(q * len(values)))] if values else None


class Bootstrap:
    """95% percentile intervals. One resampling plan per sample size, shared by every metric."""

    def __init__(self, rounds=ROUNDS, seed=7):
        self.rounds, self.seed, self.plans = rounds, seed, {}

    def plan(self, n):
        if n not in self.plans:
            rng = random.Random(self.seed + n)
            self.plans[n] = [[rng.randrange(n) for _ in range(n)] for _ in range(self.rounds)]
        return self.plans[n]

    def interval(self, values):
        values = [v for v in values if v is not None]
        if len(values) < 2:
            return None
        means = sorted(sum(values[i] for i in idx) / len(values) for idx in self.plan(len(values)))
        return [means[int(0.025 * self.rounds)], means[int(0.975 * self.rounds) - 1]]


BOOT = Bootstrap()


def summary(values):
    values = [v for v in values if v is not None]
    return {"mean": mean(values), "ci": BOOT.interval(values), "n": len(values)} if values else None


def spread(values):
    return {"mean": mean(values), "p50": percentile(values, 0.5), "p95": percentile(values, 0.95)}


def policy_label(b):
    return "auto" if b == "auto" else b[:-1] + ":1" if b.endswith("x") else f"{int(b) / 1000:g}K"


def size_label(low, high):
    return f"{low:,}+" if high is None else f"under {high:,}" if not low else f"{low:,}–{high - 1:,}"


def size_of(tokens):
    return next(size_label(lo, hi) for lo, hi in SIZES if tokens >= lo and (hi is None or tokens < hi))


def recall(result, budget, view="context", scope=""):
    v = (result.get("views") or {}).get(view)
    return v["budget"][budget][scope + "recall"] if v else None


def file_recall(result, budget):
    p = result.get("paper", {}).get(budget)
    return p["file_recall"] if p else None


def losses(selected, discovery):
    """Where gold is lost, per scope. The parts add to 1, over instances with gold in that scope."""
    out = {}
    for s in SCOPES:
        pairs = [(a[f"{s}recall"], d[f"{s}recall"]) for a, d in zip(selected, discovery)
                 if a is not None and d[f"{s}recall"] is not None]
        out[s.rstrip("_") or "all"] = {
            "instances": len(pairs), "found": mean([a for a, _ in pairs]),
            "missed_ranking": mean([d - a for a, d in pairs]), "missed_discovery": mean([1 - d for _, d in pairs]),
        } if pairs else None
    return out


def paired(rows, a, b, metric):
    """Wins, losses and ties of `a` against `b`, with the mean difference and its interval."""
    pairs = [(metric(r[a]), metric(r[b])) for r in rows if a in r and b in r]
    pairs = [(x, y) for x, y in pairs if x is not None and y is not None]
    if not pairs:
        return None
    d = [x - y for x, y in pairs]
    return {"n": len(d), "wins": sum(x > 1e-9 for x in d), "losses": sum(x < -1e-9 for x in d),
            "ties": sum(abs(x) <= 1e-9 for x in d), "delta": mean(d), "ci": BOOT.interval(d)}


def strategy_entry(name, rows, info, settings, budgets):
    results = [r[name] for r in rows]
    entry = {"label": label(name), "kind": "selection" if name == "diffctx" else "ranking",
             "subset": name in SUBSET, "instances": len(results), "views": {}}
    for view in VIEWS:
        pairs = [(r["views"][view], x) for r, x in zip(results, info) if r["views"].get(view)]
        v = [p for p, _ in pairs]
        found = [x["views"][view]["discovery"] for _, x in pairs]
        if not v:
            entry["views"][view] = None
            continue
        budget, offered = {}, [b for b in settings.policies(view) if b in v[0]["budget"]]  # diffctx: fixed only
        for b in offered:
            m = [x["budget"][b] for x in v]
            avg = {k: mean([x[k] for x in m]) for k in m[0]}
            avg["ci"] = {k: BOOT.interval([x[k] for x in m]) for k in ("recall", "token_precision", "inside_recall", "outside_recall")}
            kind, size = settings.policies(view)[b]
            avg["utilization"] = mean([x["tokens_used"] / size for x in m]) if kind == "fixed" else None
            avg["recall_per_1k"] = avg["recall"] / avg["tokens_used"] * 1000 if avg["recall"] is not None and avg["tokens_used"] else None
            budget[b] = avg
        ranking = None
        if v[0]["ranking"] is not None:
            keys = v[0]["ranking"].keys()
            ranking = {k: mean([x["ranking"][k] for x in v]) for k in keys}
            ranking["ci"] = {k: BOOT.interval([x["ranking"][k] for x in v]) for k in ("ndcg@10", "mrr", "recall@10") if k in keys}
        entry["views"][view] = {"instances": len(v), "ranking": ranking, "budget": budget,
                                "losses": {b: losses([x["budget"][b] for x in v], found) for b in offered}}
    keys = budgets + (["auto"] if name == "diffctx" else [])
    entry["paper"] = {b: {k: summary([r["paper"][b][k] for r in results]) for k in PAPER} for b in keys}
    discovery = [x["discovery_ms"] for x in info]
    entry["latency_ms"] = spread([r["latency_ms"] for r in results])
    entry["end_to_end_ms"] = spread([r["latency_ms"] + d for r, d in zip(results, discovery)])
    entry["phases"] = {p: spread([d if p == "discovery" else (r.get("phases") or {}).get(p, 0.0) for r, d in zip(results, discovery)])
                       for p in PHASES}
    entry["phases"] = {p: v for p, v in entry["phases"].items() if p == "discovery" or (v["mean"] or 0) > 0}
    api = [r["api"] for r in results if r.get("api")]
    entry["api"] = None if not api else {
        "questions": mean([a["questions"] for a in api]), "fresh_questions": sum(a["fresh_questions"] for a in api),
        "requests": mean([a["requests"] for a in api]), "input_tokens": mean([a["input_tokens"] for a in api]),
        "cost_usd": mean([r["cost_usd"] for r in results]), "cost_total_usd": sum(r["cost_usd"] for r in results)}
    entry["cost_usd"] = mean([r["cost_usd"] for r in results])
    entry["tokens"] = mean([r["tokens"] for r in results])
    return entry


def strata(rows, names, budgets, key):
    groups = {}
    for r in rows:
        groups.setdefault(key(r["_instance"]), []).append(r)
    out = []
    for g, members in groups.items():
        out.append({"label": g, "instances": len(members),
                    "with_context": sum(bool(m["_instance"]["views"]["context"]["gold_spans"]) for m in members),
                    "recall": {s: {b: mean([recall(m[s], b) for m in members if s in m]) for b in budgets} for s in names},
                    "file_recall": {s: {b: mean([file_recall(m[s], b) for m in members if s in m]) for b in budgets} for s in names}})
    return out


def hybrid_choice(rows, names, main, entries):
    """The cheapest shortlist whose recall is not credibly below the best shortlist's."""
    hybrids = sorted((n for n in names if n.startswith("hybrid@")), key=lambda n: int(n.split("@")[1]))
    if not hybrids:
        return None
    scored = [r for r in rows if r["_instance"]["views"]["context"]["gold_spans"]]
    by = {n: mean([recall(r[n], main) for r in scored]) or 0 for n in hybrids}
    best = max(hybrids, key=lambda n: (by[n], -int(n.split("@")[1])))
    options = []
    for n in hybrids:
        e = entries[n]
        p = paired(scored, n, best, lambda x: recall(x, main)) if n != best else None
        options.append({"strategy": n, "shortlist": int(n.split("@")[1]), "recall": by[n],
                        "file_recall": (e["paper"][main]["file_recall"] or {}).get("mean"),
                        "cost_usd": e["cost_usd"], "latency_p50_ms": e["latency_ms"]["p50"],
                        "latency_p95_ms": e["latency_ms"]["p95"], "vs_best": p,
                        "credibly_worse": bool(p and p["ci"] and p["ci"][1] < 0)})
    viable = [o for o in options if not o["credibly_worse"]]
    pick = min(viable, key=lambda o: (o["cost_usd"] or 0, o["latency_p50_ms"] or 0))
    rrf = mean([recall(r["rrf"], main) for r in scored]) if all("rrf" in r for r in scored) else None
    gain = paired(scored, pick["strategy"], "rrf", lambda x: recall(x, main)) if rrf is not None else None
    return {"best": best, "choice": pick["strategy"], "options": options, "instances": len(scored), "vs_rrf": gain,
            "decisive": len(scored) >= MIN_DECISIVE}


def build(workdir, fingerprint):
    workdir = Path(workdir)
    run = read_json(workdir / "runs" / f"{fingerprint}.json")
    wanted = set(run["instances"])
    store = Results(workdir / "results.sqlite3")
    stored, failures = store.load(fingerprint)
    store.close()
    cache = JevCache(workdir / "jev-cache.sqlite3")
    usage = cache.usage()
    cache.close()
    by = {}
    for instance, strategy, data in stored:
        if instance in wanted:
            by.setdefault(instance, {})[strategy] = data
    settings = Config(**{k: tuple(v) if isinstance(v, list) else v for k, v in run["config"].items()})
    order = settings.names()
    counts = {s: sum(s in r for r in by.values()) for s in order}
    present = [s for s in order if counts[s]]
    core = [s for s in present if s not in SUBSET]
    # Strategies are compared on the instances every one of them completed.
    common = {i: r for i, r in by.items() if "_instance" in r and all(s in r for s in core)}
    rows, info = list(common.values()), [r["_instance"] for r in common.values()]
    budgets = [str(b) for b in settings.budgets]
    main = "4000" if "4000" in budgets else budgets[0]

    out = {"schema": 3, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "fingerprint": fingerprint,
           "config": run["config"], "requested": len(wanted), "completed": counts, "compared": len(common),
           "failures": [f for f in failures if f["instance"] in wanted], "jev_usage_all_runs": usage,
           "cost_cap_usd": settings.jev_cost_limit_usd, "main_budget": main, "budgets": budgets,
           # Explicit, because JSON objects may be re-sorted on the way to the dashboard.
           "order": present, "labels": {s: label(s) for s in present}, "strategies": {}, "candidate_set": {}}
    for view in VIEWS:
        v = [x["views"][view] for x in info if x["views"][view]["gold_spans"]]
        out["candidate_set"][view] = {
            "instances": len(v), "discovery": {k: mean([x["discovery"][k] for x in v]) for k in (v[0]["discovery"] if v else {})},
            "scope_instances": {s.rstrip("_") or "all": sum(x["discovery"][f"{s}recall"] is not None for x in v) for s in SCOPES},
            "oracle": {b: {k: mean([x["oracle"][b][k] for x in v]) for k in v[0]["oracle"][b]} for b in budgets} if v else {}}
    out["candidate_set"] |= {
        "mean_candidates": mean([x["candidates"] for x in info]),
        "mean_discovery_ms": mean([x["discovery_ms"] for x in info]),
        "paper_ceiling": {k: mean([x["paper_ceiling"][k] for x in info]) for k in PAPER} if info else {},
        "gold_annotated": sum(x["gold"]["annotated"] for x in info), "gold_dropped": sum(x["gold"]["dropped"] for x in info),
        "gold_content_verified": sum(x["gold"]["content_verified"] for x in info)}
    out["diff_size"] = {k: {"p50": percentile([x[k] for x in info], 0.5), "max": max([x[k] for x in info], default=None)}
                        for k in ("changed_tokens", "diff_tokens")}

    for s in core:
        out["strategies"][s] = strategy_entry(s, rows, info, settings, budgets)
    subset_rows = {}
    for s in present:
        if s in SUBSET:
            members = [r for r in by.values() if "_instance" in r and s in r and all(c in r for c in core)]
            subset_rows[s] = members
            out["strategies"][s] = strategy_entry(s, members, [r["_instance"] for r in members], settings, budgets)
            out["strategies"][s]["instances_ids"] = [i for i, r in by.items() if r in members]

    # Shortlist recall: how much relevant code the top N of RRF holds, before any budget.
    out["shortlist"] = {}
    for view in VIEWS:
        lists = [r["rrf"]["shortlist"][view] for r in rows if "rrf" in r and view in (r["rrf"].get("shortlist") or {})]
        if lists:
            out["shortlist"][view] = {n: {k: summary([x[n][k] for x in lists]) for k in ("recall", "inside_recall", "outside_recall")}
                                      for n in lists[0]}

    scored = [r for r in rows if r["_instance"]["views"]["context"]["gold_spans"]]
    out["pairwise"] = {
        "recall": {b: {f"{a}|{c}": paired(scored, a, c, lambda x, b=b: recall(x, b)) for a in core for c in core if a != c}
                   for b in budgets},
        "file_recall": {b: {f"{a}|{c}": paired(rows, a, c, lambda x, b=b: file_recall(x, b)) for a in core for c in core if a != c}
                        for b in budgets},
    }
    ranked = sorted(core, key=lambda s: -(mean([recall(r[s], main) for r in scored]) or 0))
    if scored and ranked:
        best = ranked[0]
        comparisons = [paired(scored, best, s, lambda x: recall(x, main)) | {"best": best, "other": s} for s in ranked[1:]]
        separated = lambda x: bool(x["ci"]) and x["ci"][0] > 0
        out["verdict"] = {"metric": f"recall of unchanged context within {policy_label(main)} tokens", "budget": main,
                          "leader": best, "instances": len(scored), "minimum_instances": MIN_DECISIVE,
                          "decisive": len(scored) >= MIN_DECISIVE and all(separated(x) for x in comparisons),
                          "indistinguishable": [best] + [x["other"] for x in comparisons if not separated(x)],
                          "comparisons": comparisons, "missing": [s for s in order if s not in present]}
    out["hybrid"] = hybrid_choice(rows, core, main, out["strategies"])

    # Full Jev against every other strategy on its own subset.
    out["subset"] = {}
    for s, members in subset_rows.items():
        sc = [r for r in members if r["_instance"]["views"]["context"]["gold_spans"]]
        out["subset"][s] = {
            "instances": len(members), "with_context": len(sc),
            "recall": {c: {b: summary([recall(r[c], b) for r in sc]) for b in budgets} for c in core + [s]},
            "file_recall": {c: {b: summary([file_recall(r[c], b) for r in members]) for b in budgets} for c in core + [s]},
            "cost_usd": {c: mean([r[c]["cost_usd"] for r in members]) for c in core + [s]},
            "versus": {c: paired(sc, s, c, lambda x: recall(x, main)) for c in core},
        }

    out["by_language"] = sorted(strata(rows, present, budgets, lambda x: x["language"]), key=lambda g: (-g["instances"], g["label"]))
    sizes = [size_label(lo, hi) for lo, hi in SIZES]
    out["by_size"] = sorted(strata(rows, present, budgets, lambda x: size_of(x["changed_tokens"])), key=lambda g: sizes.index(g["label"]))
    out["instances"] = [{
        "id": i, "repo": r["_instance"]["repo"], "language": r["_instance"]["language"],
        "candidates": r["_instance"]["candidates"], "changed_tokens": r["_instance"]["changed_tokens"],
        "units": len(r["_instance"]["units"]), "gold_spans": r["_instance"]["views"]["context"]["gold_spans"],
        "discovery_recall": r["_instance"]["views"]["context"].get("discovery", {}).get("recall"),
        "jev_subset": r["_instance"].get("jev_subset", False),
        "recall": {s: {b: recall(r[s], b) for b in budgets} for s in present if s in r},
        "file_recall": {s: {b: file_recall(r[s], b) for b in budgets} for s in present if s in r},
    } for i, r in common.items()]
    write_json(workdir / "report.json", out)
    (workdir / "report.md").write_text(markdown(out))
    return out


# -- Markdown ---------------------------------------------------------------------------------

def cell(v, digits=3):
    return "–" if v is None else f"{v:.{digits}f}"


def ms(v):
    return "–" if v is None else f"{v / 1000:.1f} s" if v >= 1000 else f"{v:.0f} ms"


def money(v):
    return "–" if v is None else "$0" if v == 0 else f"${v:.4f}"


def ci(x):
    return "" if not x or not x.get("ci") else f" [{x['ci'][0]:.2f}, {x['ci'][1]:.2f}]"


def with_ci(value, interval):
    return cell(value) + ("" if not interval else f" [{interval[0]:.2f}, {interval[1]:.2f}]")


def table(head, rows):
    return ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)] + ["| " + " | ".join(r) + " |" for r in rows] + [""]


def markdown(r):
    lines = ["# Context retrieval benchmark", ""]
    st, main, budgets, L = r["strategies"], r["main_budget"], r["budgets"], r["labels"]
    v = r.get("verdict")
    if not v:
        return "\n".join(lines + [f"{r['compared']} of {r['requested']} instances compared; none has unchanged context to find.", ""])
    lead = L[v["leader"]]
    if v["decisive"]:
        lines.append(f"**{lead}** has the best {v['metric']} across {v['instances']} instances, ahead of every other strategy.")
    elif v["instances"] < v["minimum_instances"]:
        lines.append(f"**No conclusion yet.** {v['instances']} instances; at least {v['minimum_instances']} are needed to name a winner.")
    else:
        lines.append(f"**No single winner** on {v['metric']} ({v['instances']} instances). Statistically tied with the leader: "
                     + ", ".join(L[s] for s in v["indistinguishable"]) + ".")
    h = r.get("hybrid")
    if h:
        pick = next(o for o in h["options"] if o["strategy"] == h["choice"])
        gain = h["vs_rrf"]
        lines += ["", f"**{'Recommended' if h['decisive'] else 'Provisional'} hybrid: {L[h['choice']]}.**"
                  + ("" if h["decisive"] else f" Only {h['instances']} instances, so intervals are wide and this can change.")
                  + f" The cheapest shortlist whose recall is not credibly below the best "
                  f"({L[h['best']]}): recall {cell(pick['recall'])}, {money(pick['cost_usd'])} and {ms(pick['latency_p50_ms'])} median per change."
                  + (f" Against RRF alone: {gain['delta']:+.3f} recall{ci(gain)}, {gain['wins']} wins, {gain['losses']} losses, {gain['ties']} ties."
                     if gain else "")]
    c = r["candidate_set"]
    spent = r["jev_usage_all_runs"]["cost_usd"]
    lines += ["", f"Run `{r['fingerprint']}`: {r['compared']} of {r['requested']} instances compared, {len(r['failures'])} failures. "
              f"All strategies ranked the same candidates (mean {c['mean_candidates'] or 0:.0f} per instance) under the same budget rules. "
              f"Jev spend in this workdir: ${spent:.4f} of a ${r['cost_cap_usd']:.2f} cap. Intervals are 95% bootstrap.", ""]

    lines += ["## Leaderboard", "", f"Unchanged context, {policy_label(main)} tokens. Precision is the share of retrieved tokens that are relevant.", ""]
    rows = []
    for s, e in st.items():
        if e["subset"]:
            continue
        b, rk = e["views"]["context"]["budget"][main], e["views"]["context"]["ranking"]
        rows.append([e["label"], with_ci(b["recall"], b["ci"]["recall"]), cell(b["token_precision"]),
                     cell(rk["ndcg@10"]) if rk else "–", cell(b["recall_per_1k"]), f"{b['utilization'] * 100:.0f}%",
                     ms(e["latency_ms"]["p50"]), ms(e["latency_ms"]["p95"]), money(e["cost_usd"])])
    lines += table(["Strategy", "Recall", "Precision", "nDCG@10", "Recall per 1K", "Budget used", "P50", "P95", "Cost"], rows)
    lines += [f"Best possible selection: {cell(c['context']['oracle'].get(main, {}).get('recall'))}. Candidate discovery reached "
              f"{cell(c['context']['discovery'].get('recall'))}. Latency excludes shared discovery ({ms(c['mean_discovery_ms'])} mean).", ""]

    lines += ["## diffctx paper metrics", "", "File-level, as in the diffctx paper: changed code is charged, gold files are the patch files plus "
              "every annotated file, fragments hit on any line overlap.", ""]
    keys = budgets + ["auto"]
    rows = []
    for s, e in st.items():
        if e["subset"]:
            continue
        rows.append([e["label"]] + [with_ci(e["paper"][b]["file_recall"]["mean"], e["paper"][b]["file_recall"]["ci"])
                                   if b in e["paper"] else "–" for b in keys]
                    + [cell(e["paper"]["8000" if "8000" in budgets else main]["file_precision"]["mean"]),
                       cell((e["paper"]["8000" if "8000" in budgets else main]["nontrivial_file_recall"] or {}).get("mean")),
                       cell(e["paper"][main]["fragment_recall"]["mean"]), cell(e["paper"][main]["line_f1"]["mean"])])
    big = policy_label("8000" if "8000" in budgets else main)
    lines += table(["Strategy"] + [f"File recall {policy_label(b)}" for b in keys]
                   + [f"File precision {big}", f"Non-trivial file recall {big}", f"Fragment recall {policy_label(main)}",
                      f"Line F1 {policy_label(main)}"], rows)
    lines += [f"Every candidate together reaches file recall {cell(c['paper_ceiling'].get('file_recall'))}. The paper reports 0.739 for diffctx "
              "on all 500 ContextBench Verified instances at 8K.", ""]

    sl = r["shortlist"].get("context")
    if sl:
        lines += ["## Shortlist recall", "", "Share of relevant unchanged code inside the top N of RRF, before any budget: the most a reranker "
                  "of that shortlist can recover.", ""]
        lines += table(["Top N", "All files", "Changed files", "Other files"],
                       [[n, with_ci(x["recall"]["mean"], x["recall"]["ci"]) if x["recall"] else "–",
                         cell((x["inside_recall"] or {}).get("mean")), cell((x["outside_recall"] or {}).get("mean"))]
                        for n, x in sl.items()])
    if h:
        lines += ["## Hybrid shortlist sizes", "", f"Recall within {policy_label(main)} tokens; difference against the best shortlist."]
        lines += [""] + table(["Shortlist", "Recall", "File recall", "Cost per change", "P50", "P95", "Against best"],
                              [[str(o["shortlist"]), cell(o["recall"]), cell(o["file_recall"]), money(o["cost_usd"]),
                                ms(o["latency_p50_ms"]), ms(o["latency_p95_ms"]),
                                "best" if not o["vs_best"] else f"{o['vs_best']['delta']:+.3f}{ci(o['vs_best'])}"]
                               for o in h["options"]])

    pw = r["pairwise"]["recall"][main]
    core = [s for s in st if not st[s]["subset"]]
    lines += ["## Wins, losses and ties", "", f"Per instance, recall within {policy_label(main)} tokens. Row against column: wins–losses–ties.", ""]
    lines += table([""] + [L[s] for s in core],
                   [[L[a]] + ["·" if a == b else (lambda x: f"{x['wins']}–{x['losses']}–{x['ties']}" if x else "–")(pw.get(f"{a}|{b}"))
                              for b in core] for a in core])
    lines += ["## Paired differences", "", f"Leader minus each strategy, {v['metric']}.", ""]
    lines += table(["Leader", "Other", "Difference", "Wins", "Losses", "Ties"],
                   [[L[x["best"]], L[x["other"]], f"{x['delta']:+.3f}{ci(x)}", str(x["wins"]), str(x["losses"]), str(x["ties"])]
                    for x in v["comparisons"]])

    lines += ["## Latency by phase", "", "Mean per change. Discovery is shared by every strategy; Jev time is estimated at the configured "
              "concurrency, so cached and live runs agree.", ""]
    lines += table(["Strategy"] + [p.replace("_", " ").capitalize() for p in PHASES] + ["Total P50", "Total P95", "With discovery P50"],
                   [[e["label"]] + [ms(e["phases"][p]["mean"]) if p in e["phases"] else "–" for p in PHASES]
                    + [ms(e["latency_ms"]["p50"]), ms(e["latency_ms"]["p95"]), ms(e["end_to_end_ms"]["p50"])] for e in st.values()])
    rows = [[e["label"], cell(e["api"]["questions"], 0), str(e["api"]["fresh_questions"]), cell(e["api"]["requests"], 1),
             f"{e['api']['input_tokens']:,.0f}", money(e["api"]["cost_usd"]), money(e["api"]["cost_total_usd"])]
            for e in st.values() if e["api"]]
    if rows:
        u = r["jev_usage_all_runs"]
        lines += ["## API usage", "", "Per change. Cost is what each strategy would pay on its own; shared answers are paid for once.", ""]
        lines += table(["Strategy", "Questions", "Sent this run", "Requests", "Input tokens", "Cost per change", "Cost, all changes"], rows)
        lines += [f"Ledger: {u['requests']} requests, {u['input_tokens']:,} input tokens, ${u['cost_usd']:.4f}, {u['unsuccessful']} unsuccessful.", ""]

    for title, groups in (("By language", r["by_language"]), ("By change size (changed-code tokens)", r["by_size"])):
        names = [s for s in st if not st[s]["subset"]]
        lines += [f"## {title}", "", f"Recall of unchanged context and diffctx file recall, {policy_label(main)} tokens.", ""]
        lines += table(["Group", "Instances", "Strategy", "Recall", "File recall"],
                       [[g["label"] if i == 0 else "", str(g["instances"]) if i == 0 else "", L[s], cell(g["recall"][s][main]),
                         cell(g["file_recall"][s][main])] for g in groups for i, s in enumerate(names)])

    for s, x in r["subset"].items():
        lines += [f"## {L[s]} on its {x['instances']} predetermined instances", "",
                  f"{x['with_context']} need unchanged context. Every strategy on the same instances.", ""]
        lines += table(["Strategy"] + [f"Recall {policy_label(b)}" for b in budgets] + [f"File recall {policy_label(main)}", "Cost", f"{L[s]} against it"],
                       [[L[c]] + [with_ci((x["recall"][c][b] or {}).get("mean"), (x["recall"][c][b] or {}).get("ci")) for b in budgets]
                        + [cell((x["file_recall"][c][main] or {}).get("mean")), money(x["cost_usd"][c]),
                           "·" if c == s else (lambda p: f"{p['delta']:+.3f}{ci(p)} ({p['wins']}–{p['losses']}–{p['ties']})" if p else "–")(x["versus"].get(c))]
                        for c in list(x["recall"])])

    lines += ["## Within and outside changed files", ""]
    lines += table(["Strategy", "Recall within", "Recall outside", "Precision within", "Precision outside"],
                   [[e["label"]] + [cell(e["views"]["context"]["budget"][main][k]) for k in
                                    ("inside_recall", "outside_recall", "inside_token_precision", "outside_token_precision")]
                    for e in st.values() if not e["subset"]])
    lines += ["## Discovery or ranking", "", "Share of unchanged gold. Not discovered: less than half is in the shared candidates.", ""]
    lines += table(["Strategy", "Found", "Missed by ranking", "Missed by discovery"],
                   [[e["label"]] + [cell(e["views"]["context"]["losses"][main]["all"][k]) for k in ("found", "missed_ranking", "missed_discovery")]
                    for e in st.values() if not e["subset"] and e["views"]["context"]["losses"][main]["all"]])
    lines += ["## Data quality", "", f"{c['gold_annotated']} annotated spans, {c['gold_dropped']} dropped because the file or lines do not "
              f"exist at the evaluated revision, {c['gold_content_verified']} whose text matches the base commit.", ""]
    if r["failures"]:
        clean = lambda e: " ".join(e.split()).replace("|", "/")[-200:]
        lines += ["## Failures", ""] + table(["Instance", "Stage", "Error"], [[f["instance"], f["stage"], clean(f["error"])] for f in r["failures"]])
    return "\n".join(lines)
