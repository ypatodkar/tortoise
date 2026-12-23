"""report.md: an executive summary first, then compact tables per cohort."""

from .report import budget_label, label

STATUS = {"supported": "Supported", "not_supported": "Not supported", "contradicted": "Contradicted",
          "mixed": "Mixed", "exploratory": "Exploratory", "insufficient": "Not measured", "answered": "Answered"}


def num(v, digits=3):
    return "–" if v is None else f"{v:.{digits}f}"


def pct(v):
    return "–" if v is None else f"{v:.0%}"


def ms(v):
    return "–" if v is None else f"{v / 1000:.1f} s" if v >= 1000 else f"{v:.0f} ms"


def money(v):
    return "–" if v is None else "$0" if v == 0 else f"${v:.4f}"


def ci(i):
    return "" if not i else f" [{i[0]:.2f}, {i[1]:.2f}]"


def pval(p):
    return "–" if p is None else "<0.001" if p < 0.001 else f"{p:.3f}"


def table(head, rows):
    return ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head), *("| " + " | ".join(r) + " |" for r in rows), ""]


def comparison_rows(comps):
    return [[label(x["a_name"]) + " vs " + label(x["b_name"]), x["metric"].replace("_", " "), budget_label(x["budget"]),
             x["cohort"], str(x["n"]), f"{x['delta']:+.3f}" + ci(x["ci"]), f"{x['delta']:+.3f}" + ci(x["cluster_ci"]),
             pval(x.get("p_holm")), f"{x['wins']}–{x['losses']}–{x['ties']}"] for x in comps]


def markdown(r):
    L, out = r["labels"], ["# Context retrieval benchmark", ""]
    cost = r["cost"]
    frozen = r.get("frozen")
    out += [f"{r['evaluated']} of {r['requested']} ContextBench Verified changes evaluated (run `{r['fingerprint']}`). "
            + (f"Configuration frozen {frozen['frozen_at']} (code `{frozen['code_sha256'][:12]}`) before unseen changes "
               "were evaluated. " if frozen else "Not frozen: every result is exploratory. ")
            + f"Jev spend on this workdir's ledger: {money(cost['ledger']['cost_usd'])} of a {money(cost['cap_usd'])} cap.", ""]

    out += ["## Executive summary", "",
            "Statuses: **Supported** means every listed comparison favours the claim after Holm correction "
            "(repository-clustered bootstrap, p < 0.05). **Not supported** means no credible difference. "
            "**Exploratory** means fewer than 30 changes or pilot-only evidence.", ""]
    for q in r["summary"]:
        out += [f"**{q['id']}. {q['question']}** — *{STATUS.get(q['status'], q['status'])}* "
                f"({q['cohort']}, n = {q['n']})", "", q["answer"], "", f"Limitation: {q['limitations']}", ""]
    family = next((q["comparisons"] for q in r["summary"] if q["id"] == 7), [])
    if family:
        out += ["### Pre-specified comparisons", "",
                "Delta is the first strategy minus the second. Paired: resampling changes. Clustered: resampling "
                "repositories with all their changes. W–L–T: changes won, lost and tied.", ""]
        out += table(["Comparison", "Metric", "Budget", "Cohort", "n", "Paired 95% CI", "Clustered 95% CI", "Holm p",
                      "W–L–T"], comparison_rows(family))
    six = next((q for q in r["summary"] if q["id"] == 6), None)
    if six:
        out += ["### Quality, cost and latency (combined RRF + Jev cohort)", ""]
        out += table(["Strategy", "Recall", "Cost per change", "P50", "P95", "Offline indexing", "Against the best (clustered CI)"], [
            [L[t["strategy"]] + (" ←" if t["strategy"] == six["choice"] else ""), num(t["recall"]), money(t["cost_usd"]),
             ms(t["p50_ms"]), ms(t.get("p95_ms")), ms(t.get("offline_ms")),
             "best" if not t["vs_best"] else f"{t['vs_best']['delta']:+.3f}" + ci(t["vs_best"]["cluster_ci"])]
            for t in sorted(six["tradeoff"], key=lambda t: -(t["recall"] or 0))])

    out += ["## Cohorts", ""]
    out += table(["Cohort", "Changes", "Compared", "With unchanged gold", "Repositories", "Headline budget", "Role"], [
        [c["label"], str(c["instances"]), str(c["compared"]), str(c["with_context"]), str(c["repositories"]),
         budget_label(c["budget"]), "confirmatory" if c["confirmatory"] else "exploratory" if c["key"] == "pilot"
         else "descriptive"] for c in (r["cohorts"][k] for k in r["cohort_order"])])

    for key in r["cohort_order"]:
        c = r["cohorts"][key]
        b = c["budget"]
        out += [f"## {c['label']}", "", c["description"] + f" Headline budget {budget_label(b)}; compared on "
                f"{c['compared']} identical changes ({c['with_context']} need unchanged context).", ""]
        if c["partial"]:
            out += ["Partial coverage, reported on their own changes: " + ", ".join(
                f"{L[s]} ({c['coverage'][s]} of {c['instances']})" for s in c["partial"]) + ".", ""]
        lb = c["leaderboard"]
        order = sorted(c["strategies"], key=lambda s: -(lb[s]["budgets"][b]["recall"]["mean"] or 0))
        out += table(["Strategy", "Recall (clustered CI)", "Within", "Outside", "Token precision", "Recall / 1K",
                      "nDCG@10", "MRR", "File recall", "File precision", "Non-trivial files", "P50", "P95", "Cost"], [
            [L[s], num(m["recall"]["mean"]) + ci(m["recall"].get("cluster_ci")), num(m["inside_recall"]["mean"]),
             num(m["outside_recall"]["mean"]), num(m["token_precision"]["mean"]), num(m["recall_per_1k"]["mean"]),
             num((lb[s]["ranking"] or {}).get("ndcg@10")), num((lb[s]["ranking"] or {}).get("mrr")),
             num(m["file_recall"]["mean"]), num(m["file_precision"]["mean"]), num(m["nontrivial_file_recall"]["mean"]),
             ms(lb[s]["latency_ms"]["p50"]), ms(lb[s]["latency_ms"]["p95"]), money(lb[s]["cost_usd"])]
            for s in order for m in [lb[s]["budgets"][b]]])
        budgets = r["budgets"]
        out += table(["Recall by budget"] + [budget_label(x) for x in budgets],
                     [[L[s]] + [num(lb[s]["budgets"][x]["recall"]["mean"]) for x in budgets] for s in order]
                     + [["*Best possible (oracle)*"] + [num(c["oracle"][x]) for x in budgets]])
        d = c["discovery"]
        out += [f"Candidate discovery reaches {pct(d['recall'])} of the relevant unchanged code "
                f"({pct(d['inside_recall'])} within changed files, {pct(d['outside_recall'])} outside), "
                f"about {num(c['candidates'], 0)} candidates per change.", ""]
        if c.get("shortlist"):
            out += ["RRF shortlist recall (before any budget): " + ", ".join(
                f"top {n} {pct(v['recall'])}" for n, v in c["shortlist"].items()) + ".", ""]
        if c.get("aider_map"):
            m = c["aider_map"]
            out += [f"Aider's native map (file metrics only, {m['instances']} changes): file recall "
                    + ", ".join(f"{budget_label(x)} {num(m['file_recall'][x])}" for x in budgets) + ".", ""]
        losses = [(s, c["losses"][s]["all"]) for s in order if c["losses"][s]["all"]]
        out += table(["Where relevant code is lost", "Found", "Ranking", "Budget", "Never discovered"],
                     [[L[s], pct(x["found"]), pct(x["missed_ranking"]), pct(x["missed_budget"]),
                       pct(x["missed_discovery"])] for s, x in losses])
        top = order[: min(5, len(order))]
        for title, groups in (("language", c["by_language"]), ("change size (changed-code tokens)", c["by_size"])):
            out += [f"Recall by {title} (exploratory: small groups):", ""]
            out += table(["Group", "Changes", "With gold", "Repos"] + [L[s] for s in top],
                         [[g["label"], str(g["instances"]), str(g["with_context"]), str(g["repositories"])]
                          + [num(g["recall"].get(s)) for s in top] for g in groups])

    out += ["## Method notes", "",
            "- Every ranking strategy orders the same candidates (diffctx's discovery) and is packed by one rule "
            "within the same budget; gold is read only after every strategy has ranked.",
            "- **EGO ∪ BM25** is our construction: the diffctx paper defines no ranking-level union. diffctx itself "
            "unions graph and BM25 discovery before EGO scoring, which **diffctx (native)** and **EGO** already measure.",
            "- **Aider RepoMap** follows diffctx's fair-input protocol (aider-chat 0.86.2; files and identifiers visible "
            "in the diff). Its ranking is mapped onto the shared candidates; its native map is judged on file metrics only.",
            "- **Semantic** uses ibm-granite/granite-embedding-small-english-r2 locally (diff as query; path, symbol and "
            "code as documents, 512 tokens). Repository indexing time is offline and reported separately.",
            "- **diffctx (native)** is a selection with its own stopping rule, so it has no ranking metrics.",
            "- Cost is the Jev API only; local strategies are free. Latency excludes shared candidate discovery.", ""]
    if r["failures"]:
        stages = {}
        for f in r["failures"]:
            stages[f["stage"]] = stages.get(f["stage"], 0) + 1
        out += ["## Failures", "", ", ".join(f"{n} at {s}" for s, n in sorted(stages.items())) + ".", ""]
    return "\n".join(out)
