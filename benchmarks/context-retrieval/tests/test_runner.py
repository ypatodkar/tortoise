import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq

from context_retrieval import report
from context_retrieval.config import Config
from context_retrieval.repos import RepoCache, RepoError, StorageLimit
from context_retrieval.runner import Runner
from context_retrieval.store import read_json
from tests.test_jev import Server

try:
    from diffctx import _diffctx
except ImportError:
    _diffctx = None

HELPER = "def scale(value):\n    total = value * 2\n    return total\n"
MAIN = "from helper import scale\n\n\ndef run(value):\n    return scale(value)\n"


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          check=True, capture_output=True, text=True).stdout


@unittest.skipUnless(_diffctx, "run setup.sh first")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        origin = self.dir / "origin"
        origin.mkdir()
        git(origin, "init", "-q")
        git(origin, "config", "uploadpack.allowFilter", "true")
        (origin / "helper.py").write_text(HELPER)
        (origin / "main.py").write_text(MAIN)
        (origin / "noise.py").write_text("def unrelated():\n    return 'nothing'\n")
        git(origin, "add", "."), git(origin, "commit", "-qm", "base")
        base = git(origin, "rev-parse", "HEAD").strip()
        (origin / "main.py").write_text("# header\n" + MAIN.replace("scale(value)\n", "scale(value + 1)\n"))
        patch = git(origin, "diff")
        gold = [{"file": "/workspace/o__r__0.1/helper.py", "start_line": 1, "end_line": 3, "content": HELPER},
                {"file": "main.py", "start_line": 4, "end_line": 5, "content": "\n".join(MAIN.split("\n")[3:5])}]
        row = {"instance_id": "x__one", "original_inst_id": "one", "repo": "o/r", "repo_url": origin.as_uri(),
               "language": "python", "base_commit": base, "patch": patch, "gold_context": json.dumps(gold)}
        bad = row | {"instance_id": "x__bad", "patch": "not a patch"}
        self.data = self.dir / "d.parquet"
        pq.write_table(pa.Table.from_pylist([row, bad]), self.data)

    def run_once(self, key="", **kw):
        with mock.patch("context_retrieval.runner.api_key", return_value=key):
            runner = Runner(Config(instances=2, min_free_disk_gb=0, **kw), self.dir / "work", self.data, log=lambda m: None)
        try:
            return report.build(self.dir / "work", runner.run())
        finally:
            runner.close()

    def test_local_run_then_adding_jev_reuses_prepared_candidates(self):
        first = self.run_once()
        self.assertEqual(first["compared"], 1)
        self.assertEqual([(f["instance"], f["stage"]) for f in first["failures"]], [("x__bad", "prepare")])
        self.assertEqual(first["verdict"]["missing"], ["hybrid@25", "hybrid@50", "hybrid@100", "hybrid@200", "jev"])
        self.assertFalse(first["verdict"]["decisive"])
        self.assertEqual(first["candidate_set"]["gold_content_verified"], 2)
        gold = json.loads((self.dir / "work/gold/x__one.json").read_text())
        self.assertEqual(gold["spans"], [["helper.py", 1, 3], ["main.py", 5, 6]])  # shifted by the header
        for s in ("ego", "ppr", "bm25", "rrf"):
            self.assertEqual(first["strategies"][s]["views"]["context"]["ranking"]["recall@5"], 1, s)
        self.assertEqual(list((self.dir / "work/repos").glob("*.git")), [])

        server = Server()
        self.addCleanup(server.close)
        with mock.patch("context_retrieval.runner.Runner.prepare", autospec=True) as prepare, \
                mock.patch("context_retrieval.jev.JevScorer._accept", autospec=True) as accept:
            def fake(self, r, row, latency, state_tokens, batch, price):
                out = {k: {"score": 1.0, "confidence": 1.0, "probabilities": {}, "tokens": 1, "latency_ms": 1.0} for k, _, _ in batch}
                self.cache.settle(row, "ok", len(batch), 0.0, latency, out.items())
                return out
            accept.side_effect = fake
            server.script = [(200, {}, {})] * 5
            second = self.run_once("key", jev_endpoint=server.url)
        self.assertEqual({c.args[1].instance_id for c in prepare.call_args_list}, {"x__bad"})
        self.assertEqual(second["completed"]["jev"], 1)
        self.assertEqual(second["completed"]["hybrid@200"], 1)
        self.assertEqual(second["hybrid"]["options"][0]["shortlist"], 25)
        # Full Jev only on the predetermined subset; the hybrids still run everywhere.
        third = self.run_once("key", jev_endpoint=server.url, jev_ids=("other",), strategies=("rrf", "hybrid", "jev"))
        self.assertEqual((third["completed"]["jev"], third["completed"]["hybrid@25"]), (0, 1))
        self.assertIs(third["instances"][0]["jev_subset"], False)
        self.assertNotIn("GOLD", json.dumps([b for _, b in server.bodies]))
        self.assertNotIn("gold", json.dumps([b for _, b in server.bodies]).lower())

    def test_inspection_paper_metrics_and_ratio_budgets(self):
        r = self.run_once(ratios=(1, 5))
        changed = r["instances"][0]["changed_tokens"]
        for s in r["strategies"].values():
            context = s["views"]["context"]["budget"]
            if s["kind"] == "ranking":  # diffctx has fixed budgets only
                self.assertLessEqual(context["5x"]["tokens_used"], 5 * changed)
            self.assertLessEqual(context["2000"]["tokens_used"], 2000)  # diffctx too, under the context rule
            self.assertAlmostEqual(sum(s["views"]["context"]["losses"]["2000"]["all"][k]
                                       for k in ("found", "missed_ranking", "missed_discovery")), 1)
            self.assertEqual(set(s["phases"]) >= {"discovery"}, True)
        self.assertEqual(r["strategies"]["diffctx"]["kind"], "selection")
        self.assertGreater(r["strategies"]["diffctx"]["views"]["full"]["budget"]["8000"]["recall"], 0)
        self.assertIn("selection", r["strategies"]["diffctx"]["phases"])
        # Gold files are main.py (patched) and helper.py (annotated); EGO finds both within 8K.
        self.assertEqual(r["strategies"]["ego"]["paper"]["8000"]["file_recall"]["mean"], 1)
        self.assertEqual(set(r["shortlist"]["context"]), {"10", "25", "50", "100", "200", "400"})
        self.assertEqual(r["pairwise"]["recall"]["4000"]["ego|ppr"]["n"], 1)
        x = read_json(self.dir / "work/inspect" / r["fingerprint"] / "x__one.json.gz")
        self.assertEqual([(g["path"], g["given"], g["discovered"]) for g in x["gold"]],
                         [("helper.py", False, True), ("main.py", True, False)])
        self.assertEqual(x["gold"][0]["source"], HELPER.rstrip("\n"))
        ego = x["strategies"]["ego"]
        self.assertEqual(ego["selected"]["2000"]["found"], [True, False])
        self.assertTrue(all(i in x["fragments"] for i in ego["selected"]["2000"]["ids"]))
        # Deleting only the inspection file rebuilds it without scoring again.
        path = self.dir / "work/inspect" / r["fingerprint"] / "x__one.json.gz"
        before = path.read_bytes()
        path.unlink()
        with mock.patch("context_retrieval.scorers.DiffctxScorer.rank", side_effect=AssertionError):
            self.run_once(ratios=(1, 5))
        self.assertEqual(path.read_bytes(), before)

    def test_large_change_is_reviewed_in_units(self):
        origin = self.dir / "origin"
        git(origin, "checkout", "-q", ".")
        for i in range(4):
            (origin / f"part{i}.py").write_text(f"def part{i}():\n    return {i}\n")
        git(origin, "add", "."), git(origin, "commit", "-qm", "parts")
        base = git(origin, "rev-parse", "HEAD").strip()
        for i in range(4):
            lines = "".join(f"    total_{i}_{n} = scale({n})\n" for n in range(30))
            (origin / f"part{i}.py").write_text(f"from helper import scale\n\n\ndef part{i}():\n{lines}    return {i}\n")
        row = pq.read_table(self.data).to_pylist()[0] | {"base_commit": base, "patch": git(origin, "diff")}
        pq.write_table(pa.Table.from_pylist([row]), self.data)
        whole = self.run_once()
        self.assertEqual(whole["instances"][0]["units"], 1)
        small = self.run_once(review_window_tokens=3000, review_reserve_tokens=500, ratios=(1, 5))
        self.assertNotEqual(small["fingerprint"], whole["fingerprint"])
        self.assertGreater(small["instances"][0]["units"], 1)
        for s in ("ego", "ppr", "bm25", "rrf"):
            a, b = (r["strategies"][s]["views"]["context"]["budget"] for r in (whole, small))
            self.assertEqual(a["8000"], b["8000"])  # fixed budgets always treat the change as one
        self.assertEqual(small["strategies"]["bm25"]["views"]["context"]["budget"]["1x"]["recall"], 1)
        x = read_json(self.dir / "work/inspect" / small["fingerprint"] / "x__one.json.gz")
        self.assertEqual(sorted(p for u in x["units"] for p in u["paths"]), [f"part{i}.py" for i in range(4)])

    def test_storage_limit_evicts_idle_clones_only(self):
        cache = RepoCache(self.dir / "repos", max_gb=1e-9, min_free_gb=0)
        idle = self.dir / "repos/idle.git"
        idle.mkdir()
        (idle / "x").write_bytes(b"0" * 9000)
        cache.active.add("busy.git")
        (self.dir / "repos/busy.git").mkdir()
        (self.dir / "repos/busy.git/x").write_bytes(b"0" * 9000)
        with self.assertRaises(StorageLimit):
            cache._enforce()
        self.assertFalse(idle.exists())
        self.assertTrue((self.dir / "repos/busy.git").exists())
        self.assertTrue(issubclass(StorageLimit, RepoError))
