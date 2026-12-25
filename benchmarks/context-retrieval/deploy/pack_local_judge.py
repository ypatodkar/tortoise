"""Packs what a machine running the local judge needs, from the workdirs where Jev's runs were made.

Run from benchmarks/context-retrieval on the machine holding those workdirs (the EC2 instance):

    .venv/bin/python deploy/pack_local_judge.py local-judge-data.tar

For each step it copies the prepared candidates and gold of the config's changes, the dataset, Jev's
answer cache, and Jev's stored results and inspection files for that run (to compare with). Nothing
else: no clones, no API keys. The archive unpacks into work-tune/ and work-confirm/.
"""

import hashlib
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from context_retrieval.config import load, matches  # noqa: E402

# (workdir there, workdir in the archive, the Jev run's config)
PARTS = (("work-pprjev", "work-tune", "configs/cut-tune.toml"),
         ("work-confirm", "work-confirm", "configs/cut-confirm.toml"))


def copy_db(src, dst, fingerprint=None):
    """A consistent copy of a SQLite file; for results, only one run's rows."""
    with sqlite3.connect(src) as a, sqlite3.connect(dst) as b:
        a.backup(b)
        if fingerprint:
            b.execute("DELETE FROM results WHERE fingerprint != ?", (fingerprint,))
            b.execute("DELETE FROM failures WHERE fingerprint != ?", (fingerprint,))
            b.commit()
            b.execute("VACUUM")


def main(out):
    out = Path(out).resolve()
    with tarfile.open(out, "w") as tar, tempfile.TemporaryDirectory() as temp:
        for there, here, config_path in PARTS:
            config = load(ROOT / config_path)
            src, fp = ROOT / there, config.fingerprint()
            ids = sorted(p.name.removesuffix(".json.gz") for p in (src / "candidates").glob("*.json.gz")
                         if matches(p.name.removesuffix(".json.gz"), config.ids))
            missing = [x for x in config.ids if not any(i.endswith("__" + x) for i in ids)]
            if missing:
                print(f"{there}: not prepared, so left out: {', '.join(missing)}")
            dataset = next(d for d in (src, ROOT / "work") if (d / "contextbench_verified.parquet").exists())
            files = [("contextbench_verified.parquet", dataset / "contextbench_verified.parquet"),
                     (f"runs/{fp}.json", src / "runs" / f"{fp}.json")]
            for i in ids:
                files += [(f"candidates/{i}.json.gz", src / "candidates" / f"{i}.json.gz"),
                          (f"gold/{i}.json", src / "gold" / f"{i}.json")]
                inspect = src / "inspect" / fp / f"{i}.json.gz"
                if inspect.exists():
                    files.append((f"inspect/{fp}/{i}.json.gz", inspect))
            for name, path in files:
                tar.add(path, f"{here}/{name}")
            for name, fingerprint in (("results.sqlite3", fp), ("jev-cache.sqlite3", None)):
                copy = Path(temp) / f"{here}-{name}"
                copy_db(src / name, copy, fingerprint)
                tar.add(copy, f"{here}/{name}")
            print(f"{here}: {len(ids)} changes from {there}, Jev run {fp}")
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"{out} {out.stat().st_size / 1e6:,.0f} MB sha256 {digest}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "local-judge-data.tar")
