"""Prepare candidates, score them, evaluate, and persist after every strategy."""

import hashlib
import json
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from . import aider_map as aidermap
from . import gold as goldmap
from . import budget, metrics
from . import pr_metadata
from .candidates import Candidate, ExportError, export, native, parse
from .config import INTENT_STRATEGIES, JEV_STRATEGIES, LOCAL_MODEL_STRATEGIES, ROOT, api_key, shortlist_strategy
from .dataset import GoldSpan, load_gold, select
from .jev import JevScorer
from .local_judge import make as make_judge
from .repos import RepoCache, RepoError, git
from .scorers import RrfScorer, build, pr_text
from .semantic import EmbeddingStore
from .store import BudgetExceeded, JevCache, Results, read_json, write_json

KEPT = 50  # ranked candidates stored per strategy for inspection
INTENTS = (("ppr_jev_title", "title"), ("ppr_jev_desc", "description"))  # strategy, PR text it adds
SHOWN = 8000  # characters of source stored per inspected fragment
ARTIFACT = 3  # raise when the prepared files change shape
GOLD = 2  # likewise for the gold files
EXTRA = 1  # likewise for the supplement files (later budgets, Aider)
# Code whose change would change a ranking or a metric. A frozen run refuses to continue if it changes.
FROZEN_CODE = ("aider_map.py", "aider_helper.py", "budget.py", "candidates.py", "config.py", "dataset.py", "gold.py",
               "jev.py", "local_judge.py", "metrics.py", "pr_metadata.py", "runner.py", "scorers.py", "semantic.py", "store.py")


class NotFrozen(RuntimeError):
    pass


def code_hash():
    h = hashlib.sha256()
    for name in FROZEN_CODE + ("../diffctx/export-rankings.patch",):
        h.update(name.encode() + b"\0" + (ROOT / "context_retrieval" / name).read_bytes())
    return h.hexdigest()


def artifact_rest(artifact):
    return {k: v for k, v in artifact.items() if k not in ("native", "native_context", "native_ms", "native_context_ms")}


def main_budget(config):
    """The budget used for headline numbers, per-phase packing time and diffctx selection time."""
    return "4000" if 4000 in config.budgets else str(config.budgets[0])


def count_tokens(text):
    from diffctx import _diffctx  # built by setup.sh; not needed to read reports
    return _diffctx.count_tokens(text)


def nearest(ranked, spans, overlap):
    """For each gold line set, the rank at which the ranking has covered it, or None."""
    left = {i: (path, set(rest), len(rest)) for i, (path, rest) in enumerate(spans)}
    found = [None] * len(spans)
    for n, c in enumerate(ranked, 1):
        for i, (path, rest, size) in list(left.items()):
            if c.path == path:
                rest.difference_update(range(c.start, c.end + 1))
                if size - len(rest) >= overlap * size:
                    found[i] = n
                    del left[i]
        if not left:
            break
    return found


class Part:
    """The whole change, or one review unit of it."""

    def __init__(self, artifact, changed_elsewhere=frozenset()):
        candidates = [Candidate(**x) for x in artifact["candidates"]]
        self.diff, self.scoring_ms = artifact["diff"], dict(artifact["scoring_ms"])
        self.diff_tokens, self.changed_tokens = artifact["diff_tokens"], artifact["changed_tokens"]
        self.changed = sorted((x for x in candidates if x.core), key=lambda x: (x.path, x.start))
        self.context = [x for x in candidates if not x.core and x.id not in changed_elsewhere]


class Runner:
    def __init__(self, config, workdir, parquet, log=print):
        self.config, self.dir, self.parquet, self.log = config, Path(workdir).resolve(), parquet, log
        self.results = Results(self.dir / "results.sqlite3")
        self.cache = JevCache(self.dir / "jev-cache.sqlite3")
        self.repos = RepoCache(self.dir / "repos", config.max_repo_cache_gb, config.min_free_disk_gb, config.keep_repos)
        key = api_key()
        self.jev = make_judge(config, self.cache, key)
        local = set(config.strategies) & set(LOCAL_MODEL_STRATEGIES)
        self.embeddings = EmbeddingStore(self.dir / "embeddings.sqlite3") if local else None
        self.scorers = build(config, self.jev, self.embeddings)
        # Pull request text for the developer-intent variants; checked against the pinned hash.
        intent = set(config.strategies) & set(INTENT_STRATEGIES)
        self.pr = pr_metadata.load(self.dir / config.pr_metadata, config.pr_metadata_sha256) if intent else {}

    def paths(self, instance):
        name = instance.instance_id
        return self.dir / "candidates" / f"{name}.json.gz", self.dir / "gold" / f"{name}.json"

    def inspection(self, instance):
        return self.dir / "inspect" / self.config.fingerprint() / f"{instance.instance_id}.json.gz"

    def extra_path(self, instance):
        return self.dir / "extra" / f"{instance.instance_id}.json.gz"

    def extra(self, instance):
        path = self.extra_path(instance)
        data = read_json(path) if path.exists() else {}
        return data if data.get("version") == EXTRA else {"version": EXTRA}

    def prepared(self, instance):
        """Candidates and gold exist for these settings. Never rewritten once they do: later work
        (another budget's diffctx selection, Aider) goes to the supplement file instead."""
        c, path = self.config, self.paths(instance)[0]
        if not all(p.exists() for p in self.paths(instance)):
            return False
        a = read_json(path)
        return (a.get("version") == ARTIFACT and read_json(self.paths(instance)[1]).get("version") == GOLD
                and a["ppr_alpha"] == c.ppr_alpha
                and (not self.oversized(a) or a["split"] == [c.review_window_tokens, c.review_reserve_tokens]))

    def missing(self, instance, artifact=None):
        """What the supplement still needs: (diffctx budgets, whether Aider is due). Only for strategies
        the run has: diffctx's own selections are read by "diffctx" alone, so without it none are due."""
        a = artifact or read_json(self.paths(instance)[0])
        extra = self.extra(instance)
        have = set(a["native"]) | set(extra.get("native", {}))
        due = "diffctx" in self.config.strategies
        budgets = [b for b in self.config.budgets if due and str(b) not in have]
        return budgets, "aider" in self.config.strategies and "aider" not in extra

    @staticmethod
    def natives(artifact, extra):
        """diffctx's selections and their timings, from the candidates file and the supplement."""
        return {k: artifact[k] | extra.get(k, {}) for k in ("native", "native_context", "native_ms", "native_context_ms")}

    def oversized(self, artifact):
        c = self.config
        return not budget.fits(artifact["changed_tokens"], artifact["diff_tokens"], c.review_window_tokens,
                               c.review_reserve_tokens)

    # -- Stage 1: repository work, needed once per instance ---------------------------------

    def discover(self, tree, budgets=()):
        """Candidates and scores for HEAD~1..HEAD."""
        c = self.config
        exported = export(tree, c.ppr_alpha, c.instance_timeout_seconds, c.rayon_threads, budgets)
        candidates = parse(exported)
        if not candidates:
            raise ExportError("diffctx produced no candidate fragments")
        diff = git(tree, "diff", "-M", "HEAD~1", "HEAD").decode(errors="replace")
        return exported, {
            "diff": diff, "diff_tokens": count_tokens(diff),
            "changed_tokens": count_tokens("\n".join(p.changed for p in budget.parse_pieces(diff))),
            "candidates": [asdict(x) for x in candidates], "scoring_ms": exported["scoring_ms"],
        }

    def prepare(self, instance):
        c, (candidate_path, gold_path) = self.config, self.paths(instance)
        tree = self.repos.checkout(instance)
        try:
            exported, whole = self.discover(tree, c.budgets)
            if "aider" in c.strategies:
                extra = self.extra(instance)
                extra["aider"] = self.aider(tree, whole["diff"])
                write_json(self.extra_path(instance), extra)
            zero = git(tree, "diff", "-U0", "-M", "HEAD~1", "HEAD").decode(errors="replace")
            changes = goldmap.parse_changes(zero)
            write_json(gold_path, self.map_gold(instance, tree, changes))
            units = []
            if self.oversized(whole):
                patched = git(tree, "rev-parse", "HEAD").decode().strip()
                for unit, head in self.split(instance, tree, patched, whole["diff"]):
                    git(tree, "reset", "--quiet", "--hard", head)
                    units.append(self.discover(tree)[1] | {"paths": list(unit.paths)})
            write_json(candidate_path, whole | {
                "version": ARTIFACT, "instance": instance.instance_id, "ppr_alpha": c.ppr_alpha,
                "modified": sorted({x.new_path for x in changes.values() if x.new_path}),
                "discovery_ms": exported["discovery_ms"], "units": units,
                "native": {b: [asdict(x) for x in v] for b, v in native(exported).items()},
                "native_context": {b: [asdict(x) for x in v] for b, v in native(exported, "native_context").items()},
                "native_ms": exported["native_ms"], "native_context_ms": exported["native_context_ms"],
                "diffctx_ms": exported["diffctx_ms"],
                "split": [c.review_window_tokens, c.review_reserve_tokens] if units else None,
            })
        finally:
            self.repos.discard(instance)

    def aider(self, tree, diff):
        c = self.config
        try:
            return aidermap.run(tree, diff, c.budgets, c.aider_version, c.aider_timeout_seconds)
        except aidermap.AiderError as exc:
            return {"error": str(exc)[:500]}

    def supplement(self, instance):
        """Adds what a prepared instance lacks, without touching its candidates: diffctx's own
        selection at new budgets (from a fresh diffctx run) and Aider's ranking."""
        c, artifact = self.config, read_json(self.paths(instance)[0])
        budgets, aider_due = self.missing(instance, artifact)
        if not budgets and not aider_due:
            return
        extra = self.extra(instance)
        tree = self.repos.checkout(instance)
        try:
            if budgets:
                exported = export(tree, c.ppr_alpha, c.instance_timeout_seconds, c.rayon_threads, budgets)
                for k, key in (("native", "native"), ("native_context", "native_context")):
                    picked = native(exported, key)
                    extra.setdefault(k, {}).update({str(b): [asdict(x) for x in picked[str(b)]] for b in budgets})
                for k in ("native_ms", "native_context_ms"):
                    extra.setdefault(k, {}).update({str(b): exported[k][str(b)] for b in budgets})
                # How far the fresh run's candidates match the stored ones (diffctx is deterministic).
                stored, fresh = {x["path"] + f":{x['start']}-{x['end']}" for x in artifact["candidates"]}, \
                    {x.id for x in parse(exported)}
                extra.setdefault("pool_match", {})[",".join(map(str, budgets))] = (
                    len(stored & fresh) / len(stored | fresh) if stored | fresh else 1.0)
            if aider_due:
                extra["aider"] = self.aider(tree, artifact["diff"])
            write_json(self.extra_path(instance), extra)
        finally:
            self.repos.discard(instance)

    def split(self, instance, tree, patched, diff):
        """[(unit, commit)], each checked against the window using its real diff."""
        window, reserve = self.config.review_window_tokens, self.config.review_reserve_tokens
        for margin in budget.MARGINS:
            out = []
            for unit in budget.split(diff, window, reserve, count_tokens, margin):
                head = self.repos.isolate(tree, instance.base_commit, patched, unit)
                text = git(tree, "diff", "-M", "HEAD~1", "HEAD").decode(errors="replace")
                changed = count_tokens("\n".join(p.changed for p in budget.parse_pieces(text)))
                if not budget.fits(changed, count_tokens(text), window, reserve):
                    break
                out.append((unit, head))
            else:
                return out
        raise budget.CannotSplit(f"No split of this change fits a {window:,}-token window")

    def map_gold(self, instance, tree, changes):
        mapped, sources, dropped, verified, texts, after = [], [], [], 0, {}, {}
        spans = load_gold(self.parquet, instance.instance_id)
        for s in spans:
            if s.path not in texts:
                try:
                    texts[s.path] = git(tree, "show", f"HEAD~1:{s.path}").decode(errors="replace")
                except RepoError:
                    texts[s.path] = None
            text = texts[s.path]
            new = None if text is None else goldmap.map_span(s, changes, len(text.splitlines()))
            if new is None:
                dropped.append([s.path, s.start, s.end])
                continue
            verified += goldmap.content_matches(s, text)
            if new.path not in after:
                after[new.path] = git(tree, "show", f"HEAD:{new.path}").decode(errors="replace").split("\n")
            mapped.append([new.path, new.start, new.end])
            sources.append("\n".join(after[new.path][new.start - 1 : new.end])[:SHOWN])
        modified = {x.new_path for x in changes.values() if x.new_path}
        # diffctx's paper gold: the patch files plus every annotated file, found at HEAD or not.
        files = sorted(modified | {p for p, _, _ in mapped} | {p for p, _, _ in dropped})
        return {"version": GOLD, "spans": mapped, "sources": sources, "dropped": dropped, "files": files,
                "annotated": len(spans), "content_verified": verified}

    # -- Stage 2: scoring and evaluation, from stored candidates -----------------------------

    def evaluate(self, instance):
        c, fp, name = self.config, self.config.fingerprint(), instance.instance_id
        self.check_frozen(instance)
        done = self.results.done(fp, name)
        # Full Jev and RRF + Jev run only on their predetermined subsets; the rest run everywhere.
        due = lambda s: (s.name != "jev" or c.runs_jev(name)) and (not shortlist_strategy(s.name) or c.runs_hybrid(name))
        todo = [s for s in self.scorers if s.name not in done and due(s)]
        native_due = "diffctx" in c.strategies and "diffctx" not in done
        map_due = "aider" in c.strategies and "aider_map" not in done and "maps" in (self.extra(instance).get("aider") or {})
        if "_instance" in done and not todo and not native_due and not map_due and self.inspection(instance).exists():
            return
        artifact = read_json(self.paths(instance)[0])
        extra = self.extra(instance)
        whole = Part(artifact)
        parts = [whole]
        if self.oversized(artifact):
            # Changed code is shown in one unit or another, so no unit pays to retrieve it.
            changed_ids = {x.id for x in whole.changed}
            parts = [Part(u, changed_ids) for u in artifact["units"]]
        for p in {id(p): p for p in [whole, *parts]}.values():
            # Aider ran once on the whole change; a review unit uses it restricted to its candidates.
            p.scoring_ms["aider"] = extra.get("aider")
            # The pull request's own text, for the developer-intent variants (never gold).
            p.scoring_ms["pr"] = self.pr.get(name)

        # Rank first; gold is read only after every scorer has returned.
        rankings, stopped = [], None
        for scorer in todo:
            try:
                # Measured wall time of this call: live for fresh Jev requests, a cache read otherwise.
                # Reported apart from latency_ms, which charges cached answers what they took when asked.
                start = time.perf_counter()
                first = scorer.rank(whole.diff, whole.context, whole.scoring_ms)
                rest = [first] if parts[0] is whole else [scorer.rank(p.diff, p.context, p.scoring_ms) for p in parts]
                rankings.append((scorer.name, first, rest, (time.perf_counter() - start) * 1000))
            except BudgetExceeded as exc:
                stopped = exc
            except Exception as exc:
                self.results.fail(fp, name, scorer.name, f"{type(exc).__name__}: {exc}")
                self.log(f"  {name} {scorer.name}: {type(exc).__name__}: {exc}")

        gold = read_json(self.paths(instance)[1])
        views = self.views(artifact, whole, [GoldSpan(*s) for s in gold["spans"]])
        limits = [{r: budget.allocate(r, p.changed_tokens, p.diff_tokens, c.review_window_tokens, c.review_reserve_tokens)
                   for r in c.ratios} for p in parts]
        main = main_budget(c)

        def select(view, label, first, rest):
            """Fragments one policy keeps, given the ranking for the whole change and for each unit."""
            kind, value = c.policies(view)[label]
            j, pinned = views[view], view != "context"
            if kind == "fixed":
                return metrics.pack((whole.changed if pinned else []) + first, value, j.given)[0]
            return [x for part, limit, ranked in zip(parts, limits, rest)
                    for x in metrics.pack((part.changed if pinned else []) + ranked, limit[value].tokens, j.given)[0]]

        paper = lambda chosen: metrics.paper(chosen, gold["files"], artifact["modified"], gold["spans"])

        if "_instance" not in done:
            info = {
                "repo": instance.repo, "language": instance.language, "candidates": len(whole.context),
                "candidate_tokens": sum(x.tokens for x in whole.context), "changed_fragments": len(whole.changed),
                "changed_tokens": whole.changed_tokens, "diff_tokens": whole.diff_tokens,
                "discovery_ms": sum(artifact["discovery_ms"].values()), "discovery_phases": artifact["discovery_ms"],
                "units": [{"changed_tokens": p.changed_tokens, "diff_tokens": p.diff_tokens} for p in parts],
                "budgets": {f"{r:g}x": sum(x[r].tokens for x in limits) for r in c.ratios},
                "limited": {f"{r:g}x": any(x[r].limited for x in limits) for r in c.ratios},
                "gold": {k: gold[k] if isinstance(gold[k], int) else len(gold[k])
                         for k in gold if k not in ("sources", "version")},
                "jev_subset": c.runs_jev(name), "views": {},
            }
            for view, j in views.items():
                pool = lambda part: part.context + (part.changed if view != "context" else [])
                data = info["views"][view] = {"gold_spans": len(j.spans), "relevant": len(j.relevant)}
                if j.spans:
                    ideal, ideals = metrics.oracle(pool(whole), j), [metrics.oracle(pool(p), j) for p in parts]
                    pinless = lambda label: self.ideal(c.policies(view)[label], j, ideal, ideals, limits)
                    data |= {"discovery": j.discovery(pool(whole)),
                             "oracle": {b: metrics.measure(pinless(b), j) for b in c.policies(view)}}
            # Every candidate at once: the most any strategy could reach on diffctx's file metric.
            info["paper_ceiling"] = paper(whole.changed + whole.context)
            self.results.save(fp, name, "_instance", info)

        for strategy, first, rest, wall_ms in rankings:
            order, orders = [x for x, _ in first.ranked], [[x for x, _ in r.ranked] for r in rest]
            phases = dict(first.detail.get("phases", {}))
            start = time.perf_counter()
            select("context", main, order, orders)
            phases["packing"] = (time.perf_counter() - start) * 1000
            data = {"latency_ms": first.latency_ms + phases["packing"], "tokens": first.tokens, "cost_usd": first.cost_usd,
                    "scored": len(order), "phases": phases, "api": first.detail.get("api"),
                    "offline": first.detail.get("offline"), "views": {}, "selected": {}, "wall_ms": wall_ms}
            if parts[0] is not whole:
                data["units"] = {k: sum(getattr(r, k) for r in rest) for k in ("latency_ms", "tokens", "cost_usd")}
            for view, j in views.items():
                data["views"][view] = None if not j.spans else {
                    "ranking": metrics.ranking((whole.changed if view != "context" else []) + order, j, c.k),
                    "budget": {b: metrics.measure(select(view, b, order, orders), j) for b in c.policies(view)},
                }
            data["paper"] = {b: paper(select("full", b, order, orders)) for b in c.policies("full")}
            if strategy == "rrf":
                # Shortlist recall: the most a reranker of the top N could recover, before any budget.
                sizes = sorted(set(c.hybrid_shortlists) | {10, 400})
                data["shortlist"] = {view: {str(n): j.discovery(order[:n]) for n in sizes}
                                     for view, j in views.items() if j.spans}
            data["selected"] = {b: [x.id for x in select("context", b, order, orders)] for b in c.policies("context")}
            data["top"] = [[x.id, round(s, 6)] for x, s in first.ranked[:KEPT]]
            data["gold_ranks"] = nearest(order, views["context"].spans, c.overlap)
            self.results.save(fp, name, strategy, data)

        if native_due:
            self.results.save(fp, name, "diffctx", self.native(self.natives(artifact, extra) | artifact_rest(artifact),
                                                               views, paper, main))
        if "aider" in c.strategies and "aider_map" not in done and isinstance(extra.get("aider"), dict) \
                and "maps" in extra["aider"]:
            # Aider's own map, judged only on diffctx's file metrics: it shows signatures, not fragments.
            maps = extra["aider"]["maps"]
            files = lambda b: [Candidate(f, 1, 1, "", None, 0, "") for f in maps.get(str(b), [])]
            self.results.save(fp, name, "aider_map", {
                "paper": {str(b): {k: v for k, v in paper(files(b)).items()
                                   if k in ("file_recall", "file_precision", "nontrivial_file_recall")}
                          for b in c.budgets},
                "map_ms": extra["aider"].get("map_ms"), "rank_ms": extra["aider"].get("ms")})
        self.inspect(instance, artifact, gold, views["context"], [whole] if parts[0] is whole else [whole, *parts])
        if stopped:
            raise stopped

    def native(self, artifact, views, paper, main):
        """diffctx's own selections, judged exactly like the others. A selection, not a ranking."""
        c = self.config
        full = {b: [Candidate(**x) for x in v] for b, v in artifact["native"].items()}
        # Changed code is given in the context view, so only diffctx's unchanged picks count.
        context = {b: [x for x in (Candidate(**y) for y in v) if not x.core] for b, v in artifact["native_context"].items()}
        ms = artifact["diffctx_ms"]
        phases = {"graph_build": ms["graph_build"], "rank": ms["scoring"], "selection": artifact["native_context_ms"][main]}
        budgets = [str(b) for b in c.budgets]  # diffctx has no diff-relative budget
        return {
            "latency_ms": sum(phases.values()), "tokens": 0, "cost_usd": 0.0, "scored": None, "phases": phases, "api": None,
            "views": {
                "context": None if not views["context"].spans else {
                    "ranking": None, "budget": {b: metrics.measure(context[b], views["context"]) for b in budgets}},
                "diff": None,  # diffctx has no rule for retrieving the rest of a changed function
                "full": None if not views["full"].spans else {
                    "ranking": None, "budget": {b: metrics.measure(full[b], views["full"]) for b in budgets}},
            },
            "auto": metrics.measure(full["auto"], views["full"]) if views["full"].spans else None,
            "auto_tokens": sum(x.tokens for x in full["auto"]),
            "paper": {b: paper(full[b]) for b in budgets + ["auto"]},
            "selected": {b: [x.id for x in context[b]] for b in budgets},
            "picked": {b: [[x.path, x.start, x.end, x.tokens] for x in context[b]] for b in budgets},
            "top": [], "gold_ranks": [None] * len(views["context"].spans),
        }

    @staticmethod
    def ideal(policy, j, whole, parts, limits):
        kind, value = policy
        if kind == "fixed":
            return metrics.pack(whole, value, j.given)[0]
        return [x for ranked, limit in zip(parts, limits) for x in metrics.pack(ranked, limit[value].tokens, j.given)[0]]

    def views(self, artifact, whole, spans):
        everything = whole.context + whole.changed
        shown = [GoldSpan(p.new_path, p.new_start + 1, p.new_start + p.new_len)
                 for p in budget.parse_pieces(whole.diff) if p.new_path and p.new_len]
        judge = lambda pool, known: metrics.Judgments(spans, pool, set(artifact["modified"]), self.config.overlap, known)
        return {
            # Primary: code still missing once the reviewer has the changed fragments.
            "context": judge(whole.context, whole.changed),
            # Only the diff is free. The rest of each changed fragment is retrieved first and charged.
            "diff": judge(everything, shown),
            # Nothing is free, as in diffctx: changed fragments are pinned first and charged.
            "full": judge(everything, ()),
        }

    def inspect(self, instance, artifact, gold, j, parts):
        """Everything needed to look at one change: gold, retrieved fragments and what was missed."""
        fp, name = self.config.fingerprint(), instance.instance_id
        rows = self.results.instance(fp, name)
        sources = {x.id: x for part in reversed(parts) for x in part.context}
        discovered = j.covered(parts[0].context)
        position = {i: n for n, i in enumerate(j.kept)}  # gold index -> index among spans to retrieve
        out = {
            "id": name, "repo": instance.repo, "language": instance.language, "diff": artifact["diff"][:200_000],
            "diff_truncated": len(artifact["diff"]) > 200_000, "modified": artifact["modified"],
            "changed_tokens": artifact["changed_tokens"], "diff_tokens": artifact["diff_tokens"],
            "budgets": rows["_instance"]["budgets"],
            "units": [{"paths": u["paths"], "changed_tokens": u["changed_tokens"], "diff_tokens": u["diff_tokens"]}
                      for u in artifact["units"]] if len(parts) > 1 else [],
            "gold": [{"path": p, "start": a, "end": b, "source": text, "changed_file": p in j.modified,
                      "given": i not in position, "discovered": i in position and discovered[position[i]]}
                     for i, ((p, a, b), text) in enumerate(zip(gold["spans"], gold["sources"]))],
            "dropped": gold["dropped"], "fragments": {}, "strategies": {},
        }
        for strategy, data in rows.items():
            if strategy == "_instance" or "selected" not in data:  # aider_map holds file metrics only
                continue
            for b, picks in data.get("picked", {}).items():
                for path, start, end, tokens in picks:
                    i = f"{path}:{start}-{end}"
                    if i not in sources:
                        sources[i] = Candidate(path, start, end, "", None, tokens, "")
            chosen = {}
            for b, ids in data["selected"].items():
                hit = j.covered([sources[i] for i in ids])
                chosen[b] = {"ids": ids, "found": [g in position and hit[position[g]] for g in range(len(gold["spans"]))]}
            out["strategies"][strategy] = {
                "scored": data["scored"], "top": data["top"], "selected": chosen,
                "ranks": [data["gold_ranks"][position[g]] if g in position else None for g in range(len(gold["spans"]))]}
            for i in {i for i, _ in data["top"]} | {i for ids in data["selected"].values() for i in ids}:
                x = sources[i]
                out["fragments"][i] = {
                    "path": x.path, "start": x.start, "end": x.end, "symbol": x.symbol, "kind": x.kind, "tokens": x.tokens,
                    "relevant": j.is_relevant(x), "changed_file": x.path in j.modified, "source": x.content[:SHOWN]}
        write_json(self.inspection(instance), out)

    # -- Orchestration -----------------------------------------------------------------------

    def run(self, prepare_only=False):
        self.prepare_only = prepare_only
        instances = select(self.parquet, self.config)
        fp = self.config.fingerprint()
        write_json(self.dir / "runs" / f"{fp}.json", {
            "fingerprint": fp, "config": asdict(self.config), "instances": [i.instance_id for i in instances]})
        groups = defaultdict(list)
        for i in instances:
            groups[i.repo].append(i)
        self.log(f"{len(instances)} instances, {len(groups)} repositories, run {fp}")
        if self.config.judge == "local" and self.config.workers > 1:
            self.log("Note: workers > 1 interleaves changes, so the local server cannot reuse each diff from its "
                     "prompt cache. Use workers = 1.")
        if self.jev is None and set(self.config.strategies) & set(JEV_STRATEGIES):
            self.log("TYPESAFE_API_KEY is not set: skipping jev, hybrid and ppr_jev. Rerun with a key to add them.")
        # One repository per worker, so its clone is shared and removed once finished.
        with ThreadPoolExecutor(self.config.workers) as pool:
            stops = [s for s in pool.map(self.run_group, groups.values()) if s]
        if stops:
            self.log(f"Stopped paid scoring: {stops[0]}. Raise jev_cost_limit_usd and rerun to continue.")
        return fp

    def run_group(self, group):
        fp, stopped = self.config.fingerprint(), None
        try:
            for i in group:
                self.results.clear_failures(fp, i.instance_id)
                try:
                    if not self.prepared(i):
                        self.prepare(i)
                    elif any(self.missing(i)):
                        self.supplement(i)
                    if not getattr(self, "prepare_only", False):
                        self.evaluate(i)
                    self.log(f"  {'prepared' if getattr(self, 'prepare_only', False) else 'done'} {i.instance_id}")
                except BudgetExceeded as exc:
                    stopped = exc  # local strategies still run for the remaining instances
                except NotFrozen as exc:
                    self.results.fail(fp, i.instance_id, "frozen", exc)
                    self.log(f"  skipped {i.instance_id}: {exc}")
                except (RepoError, ExportError, budget.CannotSplit) as exc:
                    self.results.fail(fp, i.instance_id, "prepare", exc)
                    self.log(f"  failed {i.instance_id}: {exc}")
                except Exception as exc:
                    self.results.fail(fp, i.instance_id, "internal", traceback.format_exc()[-500:])
                    self.log(f"  failed {i.instance_id}: {type(exc).__name__}: {exc}")
        finally:
            self.repos.release(group[0].repo)
        return stopped

    def estimate(self):
        """Cost of the Jev work not yet cached, for prepared instances: the largest RRF shortlist, plus
        every candidate where full Jev runs. Shortlists overlap, so each question is counted once."""
        c = self.config
        jev = self.jev if c.judge == "local" else JevScorer(c, self.cache, "unused")
        rows, longest = [], max(c.hybrid_shortlists)
        for i in select(self.parquet, c):
            if not self.prepared(i):
                continue
            a = read_json(self.paths(i)[0])
            whole = Part(a)
            parts = [whole]
            if self.oversized(a):
                parts += [Part(u, {x.id for x in whole.changed}) for u in a["units"]]
            total = [0, 0, 0.0]
            for p in parts:
                wanted = {}
                shortlist = []
                if set(c.strategies) & {"hybrid", "ppr_jev", "ppr_jev_cut", *INTENT_STRATEGIES} and c.runs_hybrid(i.instance_id):
                    shortlist = [x for x, _ in RrfScorer(c.rrf_k).rank(p.diff, p.context, p.scoring_ms).ranked[:longest]]
                    wanted |= {x.id: x for x in shortlist}
                if "jev" in c.strategies and c.runs_jev(i.instance_id):
                    wanted |= {x.id: x for x in p.context}
                tokens, cost = jev.estimate_cost(p.diff, list(wanted.values()))
                n = len(wanted)
                # Each intent variant asks the shortlist again with its own PR text; a variant whose
                # text is the same as another's (or absent) finds its answers in the cache.
                variants = [intent for name, intent in INTENTS if name in c.strategies]
                texts = {json.dumps(pr_text(self.pr.get(i.instance_id), v), sort_keys=True) for v in variants}
                for text in sorted(texts):
                    pr = json.loads(text)
                    if pr and shortlist:
                        more = jev.estimate_cost(p.diff, shortlist, pr)
                        n, tokens, cost = n + len(shortlist), tokens + more[0], cost + more[1]
                total = [total[0] + n, total[1] + tokens, total[2] + cost]
            rows.append((i.instance_id, *total))
        return rows

    # -- Freezing: unseen instances are evaluated only under a recorded configuration -----------

    def freeze_path(self):
        return self.dir / "frozen" / f"{self.config.fingerprint()}.json"

    def freeze(self):
        c = self.config
        record = {"fingerprint": c.fingerprint(), "code_sha256": code_hash(), "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                  "hybrid_ids": list(c.hybrid_ids), "pilot_instances": c.pilot_instances,
                  "pilot_budget": c.pilot_budget, "validation_budget": c.validation_budget, "config": asdict(c)}
        if self.freeze_path().exists():
            old = read_json(self.freeze_path())
            if old["code_sha256"] != record["code_sha256"] or old["hybrid_ids"] != record["hybrid_ids"]:
                raise NotFrozen(f"Run {record['fingerprint']} was frozen at {old['frozen_at']} with other code or "
                                "cohort; it cannot be refrozen. Change the configuration to start a new run.")
            return old
        write_json(self.freeze_path(), record)
        return record

    def pilot_ids(self):
        if not hasattr(self, "_pilot"):
            c = self.config
            self._pilot = {i.instance_id for i in select(self.parquet, c)[: c.pilot_instances]}
        return self._pilot

    def check_frozen(self, instance):
        """Pilot instances are exploratory. Any other is evaluated only once the run is frozen and
        only while its code is unchanged."""
        c = self.config
        if not c.confirmatory and (not c.pilot_instances or instance.instance_id in self.pilot_ids()):
            return
        if not hasattr(self, "_frozen"):
            path = self.freeze_path()
            self._frozen = read_json(path) if path.exists() else None
        if self._frozen is None:
            raise NotFrozen("unseen instance; run `freeze` before evaluating it")
        if self._frozen["code_sha256"] != code_hash() or self._frozen["hybrid_ids"] != list(c.hybrid_ids):
            raise NotFrozen("code or cohort changed since the run was frozen")

    # -- Local embeddings ----------------------------------------------------------------------

    def embed(self, embedder_factory=None, shard=(0, 1)):
        """Embeds every prepared instance's candidates and diffs not yet cached. Resumable.
        `shard` (k, n) takes every n-th instance from the k-th, so n processes can share the work."""
        from .semantic import Embedder, plan
        if self.embeddings is None:
            self.embeddings = EmbeddingStore(self.dir / "embeddings.sqlite3")
        embedder, total = None, 0
        for n, i in enumerate(select(self.parquet, self.config)):
            if n % shard[1] != shard[0] or not self.prepared(i):
                continue
            a = read_json(self.paths(i)[0])
            whole = Part(a)
            pools = [(whole.diff, whole.context)]
            if self.oversized(a):
                pools += [(p.diff, p.context) for p in (Part(u, {x.id for x in whole.changed}) for u in a["units"])]
            todo = plan(self.config, pools)
            keys = self.embeddings.missing(list(todo))
            if not keys:
                continue
            embedder = embedder or (embedder_factory or Embedder)(self.config)
            for tokens in sorted({todo[k][1] for k in keys}):
                group = [k for k in keys if todo[k][1] == tokens]
                for s in range(0, len(group), 2048):  # persist as it goes
                    part = group[s : s + 2048]
                    vectors = embedder.encode([todo[k][0] for k in part], tokens)
                    self.embeddings.put([(k, v, ms) for k, (v, ms) in zip(part, vectors)])
            total += len(keys)
            self.log(f"  embedded {i.instance_id}: {len(keys)} new, {self.embeddings.count():,} cached")
        return total

    def close(self):
        self.results.close()
        self.cache.close()
        if self.embeddings is not None:
            self.embeddings.close()
