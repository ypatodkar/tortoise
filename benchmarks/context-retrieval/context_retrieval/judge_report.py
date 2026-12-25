"""Can a local model replace Jev? Compares a local-judge run with a Jev run on the same changes.

Both runs share candidates, PPR and RRF; only the judge differs. So PPR's results must be identical
(a check that the data and code match), and every difference in RRF + Jev, PPR + Jev and the stopping
rule comes from the judge. Also reports how far the two judges agree question by question, and the
local model's speed. Gold is read only from stored results, after every ranking was made.
"""

import json
from pathlib import Path

import numpy as np

from . import stats
from .cut_report import at, pct, pts, tokens_used
from .jev import JevScorer
from .local_judge import LocalJudge, speed
from .report import has_context, label
from .store import JevCache, Results, read_json

BUDGET = "8000"
METRICS = ("recall", "token_precision", "outside_recall")


def ranks(v):
    """Average ranks, ties shared."""
    order = np.argsort(v, kind="mergesort")
    r = np.empty(len(v))
    r[order] = np.arange(len(v), dtype=float)
    _, inverse, counts = np.unique(v, return_inverse=True, return_counts=True)
    sums = np.bincount(inverse, weights=r)
    return (sums / counts)[inverse]


def agreement(workdir, local, ref, instances):
    """Both judges' scores on every shortlisted question both answered."""
    from .runner import Part
    from .scorers import RrfScorer
    cache = JevCache(workdir / "jev-cache.sqlite3")
    try:
        mine, theirs, pairs = LocalJudge(local, cache), JevScorer(ref, cache, ""), []
        for i in instances:
            path = workdir / "candidates" / f"{i}.json.gz"
            if not path.exists():
                continue
            p = Part(read_json(path))
            head = [c for c, _ in RrfScorer(local.rrf_k).rank(p.diff, p.context, p.scoring_ms).ranked
                    [: max(local.hybrid_shortlists)]]
            _, _, lk, lc, _ = mine.plan(p.diff, head)
            _, _, jk, jc, _ = theirs.plan(p.diff, head)
            pairs += [(lc[lk[c.id]]["score"], jc[jk[c.id]]["score"]) for c in head if lk[c.id] in lc and jk[c.id] in jc]
        pace = speed(cache, local.jev_model)
    finally:
        cache.close()
    if len(pairs) < 3:
        return {"questions": len(pairs)}, pace
    a, b = np.array(pairs).T
    share = lambda v, t: float((v >= t).mean())
    return {"questions": len(pairs), "spearman": float(np.corrcoef(ranks(a), ranks(b))[0, 1]),
            "pearson": float(np.corrcoef(a, b)[0, 1]), "mean": [float(a.mean()), float(b.mean())],
            "at_least": {str(t): [share(a, t), share(b, t)] for t in (1, 2, 3)}}, pace


def build(workdir, local, ref):
    workdir = Path(workdir)
    fp, rfp = local.fingerprint(), ref.fingerprint()
    if local.judge != "local" or ref.judge != "typesafe":
        raise ValueError("judge-report compares a local-judge config (--config) with a Jev config (--against)")
    run = read_json(workdir / "runs" / f"{fp}.json")
    store = Results(workdir / "results.sqlite3")
    try:
        mine, failures = store.load(fp)
        theirs, _ = store.load(rfp)
    finally:
        store.close()
    if not theirs:
        raise ValueError(f"No results of the Jev run {rfp} in {workdir}: is --against the right config?")
    by = {fp: {}, rfp: {}}
    for f, stored in ((fp, mine), (rfp, theirs)):
        for instance, strategy, data in stored:
            by[f].setdefault(instance, {})[strategy] = data
    names = {fp: [s for s in local.names()], rfp: [s for s in ref.names()]}
    common = [i for i in run["instances"] if "_instance" in by[fp].get(i, {}) and "_instance" in by[rfp].get(i, {})
              and "ppr_jev" in by[fp][i] and "ppr_jev" in by[rfp][i]]
    gold = [i for i in common if has_context(by[fp][i])]
    repo = lambda i: by[fp][i]["_instance"]["repo"]

    def board(f, strategies):
        out = {}
        for s in strategies:
            out[s] = {"label": label(s), "budgets": {}}
            for b in map(str, local.budgets):
                values = lambda key: [at(by[f][i][s], b, key) for i in gold if s in by[f][i]]
                tokens = []
                for i in common:
                    path = workdir / "inspect" / f / f"{i}.json.gz"
                    if path.exists():
                        tokens.append(tokens_used(read_json(path), s, b))
                out[s]["budgets"][b] = {"recall": stats.mean(values("recall")),
                                        "token_precision": stats.mean(values("token_precision")),
                                        "outside_recall": stats.mean(values("outside_recall")),
                                        "tokens_used": stats.mean(tokens)}
        return out

    def compare(a, b, metric):
        ids = [i for i in gold if a in by[fp][i] and b in by[rfp][i]]
        out = stats.paired([(at(by[fp][i][a], BUDGET, metric), at(by[rfp][i][b], BUDGET, metric)) for i in ids],
                           [repo(i) for i in ids])
        return out and out | {"local": a, "jev": b, "metric": metric}

    pairs = [(s, s) for s in ("hybrid@200", "ppr_jev") if s in names[fp] and s in names[rfp]]
    pairs += [(s, s) for s in names[fp] if s.startswith("ppr_jev_cut@") and s in names[rfp]]
    cuts = [[s for s in names[f] if s.startswith("ppr_jev_cut@")] for f in (fp, rfp)]
    if len(cuts[0]) == 1 and len(cuts[1]) == 1 and cuts[0] != cuts[1]:
        pairs.append((cuts[0][0], cuts[1][0]))  # each run's chosen stopping rule
    comparisons = [x for x in (compare(a, b, m) for a, b in pairs for m in METRICS) if x]
    same = sum(by[fp][i].get("ppr", {}).get("views") == by[rfp][i].get("ppr", {}).get("views") for i in common)
    agree, pace = agreement(workdir, local, ref, common)
    out = {"local": local.jev_model, "fingerprint": fp, "jev_fingerprint": rfp, "changes": len(common),
           "with_gold": len(gold), "repositories": len({repo(i) for i in common}), "ppr_identical": same,
           "local_board": board(fp, names[fp]), "jev_board": board(rfp, names[rfp]), "comparisons": comparisons,
           "agreement": agree, "speed": {"answers": pace[0], "ms_per_answer": pace[1], "prompt_tokens": pace[2]},
           "failures": [list(f.values()) for f in failures]}
    stem = "judge-report-" + local.jev_model.removeprefix("local:").replace("/", "_")
    (workdir / f"{stem}.json").write_text(json.dumps(out, indent=1, default=str))
    (workdir / f"{stem}.md").write_text(markdown(out))
    return f"{stem}.md"


def markdown(r):
    b, a = BUDGET, r["agreement"]
    lines = [f"# Local judge `{r['local']}` against Jev", "",
             f"{r['changes']} changes ({r['with_gold']} with needed code outside the diff) from {r['repositories']} "
             f"repositories. Local run `{r['fingerprint']}`, Jev run `{r['jev_fingerprint']}`.", "",
             f"Check: PPR, which uses no judge, is identical in both runs on {r['ppr_identical']} of {r['changes']} "
             "changes" + (" (as it must be)." if r["ppr_identical"] == r["changes"] else
                          ". **It must be identical on all: the two runs do not share candidates or code.**"), "",
             f"## Local judge minus Jev at {int(b) // 1000}K", "",
             "| Local | Jev | Metric | n | Local | Jev | Delta (pts) | Clustered 95% CI | W–L–T |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for x in r["comparisons"]:
        ci = x["cluster_ci"]
        lines.append(f"| {label(x['local'])} | {label(x['jev'])} | {x['metric']} | {x['n']} | {pct(x['a'])} | {pct(x['b'])} "
                     f"| {pts(x['delta'])} | [{pts(ci[0]) if ci else '–'}, {pts(ci[1]) if ci else '–'}] "
                     f"| {x['wins']}–{x['losses']}–{x['ties']} |")
    for title, key in (("Local judge", "local_board"), ("Jev", "jev_board")):
        lines += ["", f"## {title}: every budget", "", "| Strategy | Budget | Recall | Precision | Cross-file recall | Tokens used |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for s, e in r[key].items():
            for bb, m in e["budgets"].items():
                used = "–" if m["tokens_used"] is None else f"{m['tokens_used']:,.0f}"
                lines.append(f"| {e['label']} | {int(bb) // 1000}K | {pct(m['recall'])} | {pct(m['token_precision'])} "
                             f"| {pct(m['outside_recall'])} | {used} |")
    lines += ["", "## Question by question", ""]
    if a.get("spearman") is None:
        lines.append(f"Too few questions answered by both ({a['questions']}).")
    else:
        lines += [f"{a['questions']:,} shortlisted questions answered by both. Rank correlation (Spearman) "
                  f"{a['spearman']:.2f}, linear (Pearson) {a['pearson']:.2f}. Mean score: local {a['mean'][0]:.2f}, "
                  f"Jev {a['mean'][1]:.2f}.", "", "| Score at least | Local | Jev |", "| --- | --- | --- |"]
        lines += [f"| {t} | {pct(v[0])} | {pct(v[1])} |" for t, v in a["at_least"].items()]
    s = r["speed"]
    if s["answers"]:
        lines += ["", f"Speed: {s['answers']:,} local answers, {s['ms_per_answer']:,.0f} ms each on average, "
                  f"{s['prompt_tokens']:,.0f} prompt tokens per question (most of them reused from the prompt cache)."]
    if r["failures"]:
        lines += ["", f"{len(r['failures'])} failures recorded in the local run; see the JSON report."]
    return "\n".join(lines) + "\n"
