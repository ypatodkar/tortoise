"""Stopping rule for PPR + Jev: does keeping only what Jev scored highly raise precision at 8K
without losing much recall?

Two uses, decided by how many cut variants the configuration names:

- Tuning (several variants, on changes where PPR + Jev was already examined). The rule, fixed before
  any result: among the variants whose mean recall at 8K is at most 3 points below PPR + Jev's,
  choose the one with the highest mean token precision at 8K (ties: fewer tokens used). If none
  qualifies, no cutoff is chosen.
- Test (one variant, on changes where no cut variant was ever scored). Pass only if both hold, with
  repository-clustered 95% intervals against PPR + Jev at 8K: token precision rises (lower bound
  above 0) and recall falls by less than 3 points (lower bound above -3). Both must hold, so no
  multiplicity correction is needed (intersection-union).

Gold is read only from stored results, after every ranking was made.
"""

import json
from pathlib import Path

from . import stats
from .report import has_context, label
from .store import Results, read_json

BUDGET = "8000"
MARGIN = 0.03
BASE = "ppr_jev"
REFERENCE = ("ppr", "hybrid@200")


def at(row, budget, key):
    v = (row.get("views") or {}).get("context")
    return v["budget"][budget].get(key) if v and budget in v["budget"] else None


def tokens_used(inspection, strategy, budget):
    """Tokens a strategy selected at a budget, for every change, with or without gold."""
    s = inspection["strategies"].get(strategy)
    if not s or budget not in s["selected"]:
        return None
    return sum(inspection["fragments"][i]["tokens"] for i in s["selected"][budget]["ids"])


def build(workdir, config):
    workdir, fp = Path(workdir), config.fingerprint()
    run = read_json(workdir / "runs" / f"{fp}.json")
    store = Results(workdir / "results.sqlite3")
    stored, failures = store.load(fp)
    store.close()
    by = {}
    for instance, strategy, data in stored:
        by.setdefault(instance, {})[strategy] = data
    cuts = [n for n in config.names() if n.startswith("ppr_jev_cut@")]
    names = [s for s in (*REFERENCE, BASE) if s in config.names()] + cuts
    rows = {i: by[i] for i in run["instances"] if i in by and all(s in by[i] for s in ("_instance", BASE, *cuts))}
    gold = {i: r for i, r in rows.items() if has_context(r)}
    repo = lambda i: rows[i]["_instance"]["repo"]
    inspections = {}
    for i in rows:
        path = workdir / "inspect" / fp / f"{i}.json.gz"
        if path.exists():
            inspections[i] = read_json(path)
    empty = [i for i in rows if i not in gold and i in inspections]

    budgets = [str(b) for b in config.budgets]
    board = {}
    for s in names:
        board[s] = {"label": label(s), "budgets": {}}
        for b in budgets:
            mean = lambda key, ids=gold: stats.mean([at(rows[i][s], b, key) for i in ids if s in rows[i]])
            board[s]["budgets"][b] = {
                "recall": mean("recall"), "token_precision": mean("token_precision"),
                "outside_recall": mean("outside_recall"), "inside_recall": mean("inside_recall"),
                "tokens_used": stats.mean([tokens_used(inspections[i], s, b) for i in rows if i in inspections]),
                "tokens_used_no_gold": stats.mean([tokens_used(inspections[i], s, b) for i in empty]),
            }

    def compare(a, metric, b=BUDGET):
        ids = [i for i in gold if a in rows[i]]
        out = stats.paired([(at(rows[i][a], b, metric), at(rows[i][BASE], b, metric)) for i in ids],
                           [repo(i) for i in ids])
        return out and out | {"a_name": a, "b_name": BASE, "metric": metric, "budget": b}

    comparisons = [x for x in (compare(s, m) for s in cuts for m in ("recall", "token_precision", "outside_recall")) if x]
    base = board[BASE]["budgets"][BUDGET]
    out = {"fingerprint": fp, "judge": config.jev_model, "changes": len(rows), "with_gold": len(gold), "without_gold": len(empty),
           "repositories": len({repo(i) for i in rows}), "budget": int(BUDGET), "margin": MARGIN,
           "leaderboard": board, "comparisons": comparisons, "failures": [list(f) for f in failures],
           "fresh_questions": sum((r[s].get("api") or {}).get("fresh_questions", 0)
                                  for r in rows.values() for s in (BASE, *cuts) if s in r)}
    if len(cuts) > 1:
        ok = [s for s in cuts if board[s]["budgets"][BUDGET]["recall"] >= base["recall"] - MARGIN]
        key = lambda s: (board[s]["budgets"][BUDGET]["token_precision"], -board[s]["budgets"][BUDGET]["tokens_used"])
        out["mode"], out["qualifying"] = "tune", ok
        out["chosen"] = max(ok, key=key) if ok else None
    else:
        p = next((x for x in comparisons if x["metric"] == "token_precision"), None)
        r = next((x for x in comparisons if x["metric"] == "recall"), None)
        passed = bool(p and r and p["cluster_ci"] and r["cluster_ci"]
                      and p["cluster_ci"][0] > 0 and r["cluster_ci"][0] > -MARGIN)
        out["mode"], out["passed"] = "test", passed
    # A local judge's report gets its own name, so it never overwrites Jev's in the same workdir.
    stem = "cut-report" + ("-" + config.jev_model.removeprefix("local:").replace("/", "_") if config.judge == "local" else "")
    out["report"] = f"{stem}.md"
    (workdir / f"{stem}.json").write_text(json.dumps(out, indent=1, default=str))
    (workdir / f"{stem}.md").write_text(markdown(out))
    return out


def pct(x):
    return "–" if x is None else f"{x * 100:.1f}%"


def pts(x):
    return "–" if x is None else f"{x * 100:+.1f}"


def tok(x):
    return "–" if x is None else f"{x:,.0f}"


def markdown(r):
    b = str(r["budget"])
    lines = [f"# PPR + Jev with a stopping rule ({r['mode']})", "",
             f"{r['changes']} changes ({r['with_gold']} with needed code outside the diff, {r['without_gold']} without) "
             f"from {r['repositories']} repositories, run `{r['fingerprint']}`. Jev questions sent in this run: "
             f"{r['fresh_questions']}.", ""]
    if r.get("judge", "").startswith("local:"):
        lines += [f"Judge: the local model `{r['judge']}` in Jev's place; \"Jev\" in the labels below means it.", ""]
    if r["mode"] == "tune":
        lines += ["Rule, fixed before the run: among variants whose recall at 8K is at most 3 points below PPR + Jev's, "
                  "the highest token precision at 8K.", "",
                  f"**Chosen: {label(r['chosen'])}** (`{r['chosen']}`)" if r["chosen"] else "**No cutoff qualifies.**", ""]
    else:
        lines += ["Pass rule, fixed before the run: precision at 8K rises (clustered lower bound above 0) and recall at 8K "
                  "falls by less than 3 points (clustered lower bound above −3).", "",
                  f"**{'Passed' if r['passed'] else 'Not passed'}.**", ""]
    lines += [f"## Results at {int(b) // 1000}K", "",
              "| Strategy | Recall | Precision | Cross-file recall | Tokens used (all changes) | Tokens used (no needed code) |",
              "| --- | --- | --- | --- | --- | --- |"]
    for s, e in r["leaderboard"].items():
        m = e["budgets"][b]
        lines.append(f"| {e['label']} | {pct(m['recall'])} | {pct(m['token_precision'])} | {pct(m['outside_recall'])} "
                     f"| {tok(m['tokens_used'])} | {tok(m['tokens_used_no_gold'])} |")
    lines += ["", "## Against PPR + Jev at 8K", "",
              "| Variant | Metric | n | Delta (pts) | Clustered 95% CI | W–L–T |", "| --- | --- | --- | --- | --- | --- |"]
    for x in r["comparisons"]:
        ci = x["cluster_ci"]
        lines.append(f"| {label(x['a_name'])} | {x['metric']} | {x['n']} | {pts(x['delta'])} "
                     f"| [{pts(ci[0]) if ci else '–'}, {pts(ci[1]) if ci else '–'}] "
                     f"| {x['wins']}–{x['losses']}–{x['ties']} |")
    lines += ["", "## Every budget", "", "| Strategy | Budget | Recall | Precision | Tokens used |", "| --- | --- | --- | --- | --- |"]
    for s, e in r["leaderboard"].items():
        for bb, m in e["budgets"].items():
            lines.append(f"| {e['label']} | {int(bb) // 1000}K | {pct(m['recall'])} | {pct(m['token_precision'])} "
                         f"| {tok(m['tokens_used'])} |")
    if r["failures"]:
        lines += ["", f"{len(r['failures'])} failures recorded; see cut-report.json."]
    return "\n".join(lines) + "\n"
