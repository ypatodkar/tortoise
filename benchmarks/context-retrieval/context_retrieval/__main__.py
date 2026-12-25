import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import cut_report, intent_report, judge_report, local_judge, pr_metadata, report
from .config import ROOT, load
from .dataset import patch_lines, representative, select, stratified
from .runner import Runner


def csv(value):
    return tuple(x.strip() for x in value.split(",") if x.strip())


def main():
    p = argparse.ArgumentParser(prog="context_retrieval", description="Context retrieval benchmark")
    p.add_argument("command", choices=["select", "pick", "cohort", "prepare", "embed", "estimate", "freeze", "run", "report",
                                       "upload", "pr-metadata", "pr-reclean", "intent-cohort", "intent-report",
                                       "cut-report", "judge-check", "judge-report", "judge-export", "judge-import"])
    p.add_argument("--config", type=Path)
    p.add_argument("--workdir", type=Path, default=Path(os.getenv("CONTEXT_BENCH_DIR") or ROOT / "work"))
    p.add_argument("--dataset", type=Path)
    p.add_argument("--instances", type=int)
    p.add_argument("--seed", type=int)
    p.add_argument("--ids", type=csv)
    p.add_argument("--languages", type=csv)
    p.add_argument("--repositories", type=csv)
    p.add_argument("--strategies", type=csv)
    p.add_argument("--workers", type=int)
    p.add_argument("--jev-cost-limit-usd", type=float)
    p.add_argument("--jev-model", help='e.g. local:qwen3-4b-instruct-2507, the name llama-server serves (--alias)')
    p.add_argument("--against", type=Path, help="for judge-report: the config of the Jev run to compare with")
    p.add_argument("--file", type=Path, help="for judge-export and judge-import: the answers file (.jsonl.gz)")
    p.add_argument("--s3-uri", help="for upload, e.g. s3://bucket/prefix")
    p.add_argument("--count", type=int, default=10, help="for pick and cohort: how many instances")
    p.add_argument("--shard", default="0/1", help="for embed: k/n, every n-th instance from the k-th")
    p.add_argument("--pool", type=csv, default=(), help="for intent-cohort: configs whose hybrid_ids form the pool")
    p.add_argument("--exclude", type=csv, default=(), help="for intent-cohort: instance ids to leave out")
    a = p.parse_args()
    names = ("instances", "seed", "ids", "languages", "repositories", "strategies", "workers", "jev_cost_limit_usd",
             "jev_model")
    config = load(a.config, **{n: getattr(a, n) for n in names})
    dataset = a.dataset or a.workdir / "contextbench_verified.parquet"

    if a.command == "select":
        for i in select(dataset, config):
            print(i.instance_id, i.repo, i.language)
    elif a.command == "pick":
        # Paste the printed line into the config as jev_ids, so the subset is fixed before any run.
        chosen = representative(select(dataset, config), a.count)
        for i in chosen:
            print(f"# {i.instance_id}  {i.language}  {patch_lines(i.patch)} changed lines")
        print("jev_ids = [" + ", ".join(f'"{i.instance_id.rsplit("__", 1)[-1]}"' for i in chosen) + "]")
    elif a.command == "cohort":
        # The pilot plus `count` unseen instances; paste the printed line into the config as hybrid_ids.
        rows = select(dataset, config)
        pilot, unseen = rows[: config.pilot_instances], rows[config.pilot_instances :]
        chosen = stratified(unseen, a.count, config.seed)
        by = {}
        for i in chosen:
            by.setdefault(i.language, []).append(i)
        for lang, group in by.items():
            print(f"# {lang}: {len(group)} from {len({i.repo for i in group})} repositories")
        short = lambda i: i.instance_id.rsplit("__", 1)[-1]
        print("hybrid_ids = [" + ", ".join(f'"{short(i)}"' for i in pilot + sorted(chosen, key=lambda i: i.instance_id))
              + "]")
    elif a.command == "pr-metadata":
        # Pull request title and description as opened, for every instance; paste the printed hash
        # into the config as pr_metadata_sha256.
        rows = select(dataset, load(None, instances=500))
        records = pr_metadata.build(rows, config.pr_description_tokens)
        digest = pr_metadata.write(a.workdir / config.pr_metadata, records, config.pr_description_tokens)
        by = {}
        for r in records.values():
            by[r["status"]] = by.get(r["status"], 0) + 1
        quality = {}
        for r in records.values():
            if pr_metadata.usable(r):
                quality[r["quality"]] = quality.get(r["quality"], 0) + 1
        print(f"{len(records)} instances: " + ", ".join(f"{k} {v}" for k, v in sorted(by.items())))
        print("Usable, by description quality: " + ", ".join(f"{k} {v}" for k, v in sorted(quality.items())))
        print(f'pr_metadata_sha256 = "{digest}"')
    elif a.command == "pr-reclean":
        # Clean the fetched original descriptions again with the current rules (no GitHub access);
        # paste the printed hash into the config as pr_metadata_sha256.
        path = a.workdir / config.pr_metadata
        records = pr_metadata.reclean(pr_metadata.load(path, config.pr_metadata_sha256), config.pr_description_tokens)
        digest = pr_metadata.write(path, records, config.pr_description_tokens)
        ids = set(config.ids)
        quality = {}
        for r in records.values():
            if pr_metadata.usable(r) and (not ids or r["instance_id"].rsplit("__", 1)[-1] in ids):
                quality[r["quality"]] = quality.get(r["quality"], 0) + 1
        print("Usable" + (" in the config's ids" if ids else "") + ", by description quality: "
              + ", ".join(f"{k} {v}" for k, v in sorted(quality.items())))
        print(f'pr_metadata_sha256 = "{digest}"')
    elif a.command == "intent-cohort":
        # `count` instances with usable pull request text, from the pool where PPR + Jev's answers are
        # cached, by the same stratified sampling as the expansion. Never reads gold or results.
        pool = set()
        for path in a.pool:
            pool |= set(load(path).hybrid_ids)
        records = pr_metadata.load(a.workdir / config.pr_metadata, config.pr_metadata_sha256)
        short = lambda i: i.instance_id.rsplit("__", 1)[-1]
        rows = [i for i in select(dataset, load(None, instances=500))
                if short(i) in pool and short(i) not in a.exclude and pr_metadata.usable(records.get(i.instance_id))]
        chosen = sorted(stratified(rows, a.count, config.seed), key=lambda i: i.instance_id)
        print(f"# {len(rows)} eligible; {len(chosen)} chosen")
        for key in ("language", "quality"):
            by = {}
            for i in chosen:
                value = i.language if key == "language" else records[i.instance_id]["quality"]
                by[value] = by.get(value, 0) + 1
            print(f"# by {key}: " + ", ".join(f"{k} {v}" for k, v in sorted(by.items())))
        print("ids = [" + ", ".join(f'"{short(i)}"' for i in chosen) + "]")
    elif a.command == "intent-report":
        intent_report.build(a.workdir, config)
        print((a.workdir / "intent-report.md").read_text())
    elif a.command == "cut-report":
        print((a.workdir / cut_report.build(a.workdir, config)["report"]).read_text())
    elif a.command == "judge-check":
        sys.exit(0 if local_judge.check(config) else 1)
    elif a.command == "judge-report":
        if not a.against:
            sys.exit("--against configs/<the Jev run>.toml is required")
        out = judge_report.build(a.workdir, config, load(a.against))
        print((a.workdir / out).read_text())
    elif a.command in ("judge-export", "judge-import"):
        from .store import JevCache
        if not a.file:
            sys.exit("--file <answers>.jsonl.gz is required")
        cache = JevCache(a.workdir / "jev-cache.sqlite3")
        try:
            if a.command == "judge-export":
                print(f"Exported {local_judge.export(cache, config.jev_model, a.file):,} answers of {config.jev_model}")
            else:
                print(f"Read {local_judge.load_answers(cache, a.file):,} answers into {a.workdir / 'jev-cache.sqlite3'}")
        finally:
            cache.close()
    elif a.command == "report":
        report.build(a.workdir, config.fingerprint())
        print((a.workdir / "report.md").read_text())
    elif a.command == "upload":
        if not (a.s3_uri or "").startswith("s3://"):
            sys.exit("--s3-uri s3://bucket/prefix is required")
        # Results and caches only: clones are disposable.
        subprocess.run(["aws", "s3", "sync", str(a.workdir), a.s3_uri, "--exclude", "repos/*", "--exclude", "*-wal",
                        "--exclude", "*-shm", "--exclude", "*.tmp"], check=True)
    else:
        runner = Runner(config, a.workdir, dataset)
        try:
            if a.command == "prepare":
                runner.run(prepare_only=True)
            elif a.command == "embed":
                k, n = map(int, a.shard.split("/"))
                print(f"Embedded {runner.embed(shard=(k, n)):,} new texts")
            elif a.command == "freeze":
                record = runner.freeze()
                print(f"Run {record['fingerprint']} frozen at {record['frozen_at']}, code {record['code_sha256'][:12]}")
            elif a.command == "estimate":
                rows = runner.estimate()
                for name, n, tokens, cost in rows:
                    print(f"{name}  {n} Jev questions  {tokens:,} tokens  ${cost:.4f}")
                cost, spent = sum(r[3] for r in rows), runner.cache.spent()
                if config.judge == "local":
                    left = sum(r[1] for r in rows)
                    done, ms, _ = local_judge.speed(runner.cache, config.jev_model)
                    pace = (f"at the {ms:,.0f} ms per answer measured so far, about {left * ms / 3.6e6 / config.jev_concurrency:.1f} "
                            "hours") if done and done >= 20 else "no pace yet (measured after 20 answers)"
                    print(f"{left:,} questions not yet answered by {config.jev_model} in {len(rows)} prepared instances; "
                          f"{pace}.")
                    return
                print(f"Total for {len(rows)} prepared instances: {sum(r[2] for r in rows):,} tokens, ${cost:.4f} "
                      f"not yet cached (conservative).\nAlready spent in this workdir: ${spent:.4f}. "
                      f"Limit: ${config.jev_cost_limit_usd:.2f}, so ${config.jev_cost_limit_usd - spent:.4f} remains.")
            else:
                fp = runner.run()
                report.build(a.workdir, fp)
                print(f"Jev spend in this workdir: ${runner.cache.spent():.4f}\nReport: {a.workdir / 'report.md'}")
        finally:
            runner.close()


if __name__ == "__main__":
    main()
