import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import report
from .config import ROOT, load
from .dataset import patch_lines, representative, select, stratified
from .runner import Runner


def csv(value):
    return tuple(x.strip() for x in value.split(",") if x.strip())


def main():
    p = argparse.ArgumentParser(prog="context_retrieval", description="Context retrieval benchmark")
    p.add_argument("command", choices=["select", "pick", "cohort", "prepare", "embed", "estimate", "freeze", "run", "report", "upload"])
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
    p.add_argument("--s3-uri", help="for upload, e.g. s3://bucket/prefix")
    p.add_argument("--count", type=int, default=10, help="for pick and cohort: how many instances")
    p.add_argument("--shard", default="0/1", help="for embed: k/n, every n-th instance from the k-th")
    a = p.parse_args()
    names = ("instances", "seed", "ids", "languages", "repositories", "strategies", "workers", "jev_cost_limit_usd")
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
