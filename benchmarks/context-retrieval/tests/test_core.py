import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from context_retrieval import gold, metrics, report
from context_retrieval.candidates import Candidate
from context_retrieval.config import Config, api_key
from context_retrieval.dataset import GoldSpan, Instance, normalize_path, patch_lines, patched_paths, representative
from context_retrieval.runner import nearest


def frag(path, start, end, tokens=10, **scores):
    return Candidate(path, start, end, "function", None, tokens, "x", False, scores)


class GoldMapping(unittest.TestCase):
    def diff(self, old, new, rename=None):
        with tempfile.TemporaryDirectory() as d:
            run = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                            check=True, capture_output=True, text=True).stdout
            run("init", "-q")
            Path(d, "a.py").write_text("\n".join(old) + "\n")
            run("add", "."), run("commit", "-qm", "1")
            Path(d, "a.py").unlink()
            if new is not None:
                Path(d, rename or "a.py").write_text("\n".join(new) + "\n")
            run("add", "-A"), run("commit", "-qm", "2")
            return gold.parse_changes(run("diff", "-U0", "-M", "HEAD~1", "HEAD"))

    def test_every_surviving_line_maps_to_itself(self):
        old = [f"line {i}" for i in range(1, 41)]
        new = old[:4] + ["ins 1", "ins 2"] + old[4:10] + old[13:20] + ["changed"] + old[21:]
        for rename in (None, "b.py"):
            changes = self.diff(old, new, rename)
            for n, text in enumerate(old, 1):
                s = gold.map_span(GoldSpan("a.py", n, n), changes, 40)
                if text in new:
                    self.assertEqual((s.path, new[s.start - 1], s.start), (rename or "a.py", text, s.end))
                elif n == 21:
                    self.assertEqual(new[s.start - 1], "changed")
                else:
                    self.assertIsNone(s)  # deleted without replacement

    def test_range_grows_with_insertions_and_is_clipped(self):
        old = [f"line {i}" for i in range(1, 21)]
        changes = self.diff(old, old[:5] + ["x", "y"] + old[5:])
        self.assertEqual(gold.map_span(GoldSpan("a.py", 4, 8), changes, 20), GoldSpan("a.py", 4, 10))
        self.assertEqual(gold.map_span(GoldSpan("a.py", 15, 99), changes, 20), GoldSpan("a.py", 17, 22))
        self.assertIsNone(gold.map_span(GoldSpan("a.py", 30, 40), changes, 20))
        self.assertEqual(gold.map_span(GoldSpan("z.py", 3, 4), changes, 9), GoldSpan("z.py", 3, 4))

    def test_deleted_file_has_no_mapping(self):
        self.assertIsNone(gold.map_span(GoldSpan("a.py", 1, 2), self.diff(["a", "b", "c"], None), 3))

    def test_paths_and_annotation_content(self):
        self.assertEqual(normalize_path("/workspace/cli__cli__0.1/git/git.go"), "git/git.go")
        self.assertEqual(normalize_path("./src/a.py"), "src/a.py")
        self.assertEqual(normalize_path(".github/a.yml"), ".github/a.yml")
        self.assertEqual(patched_paths("--- a/x.py\n+++ b/y.py\n--- /dev/null\n"), {"x.py", "y.py"})
        base = "a\n  b = 1\nc"
        self.assertTrue(gold.content_matches(GoldSpan("f", 2, 3, "2\tb = 1\n3\tc"), base))
        self.assertTrue(gold.content_matches(GoldSpan("f", 2, 4, "2\tb = 1\n3\tc\n4"), base + "\n"))
        self.assertFalse(gold.content_matches(GoldSpan("f", 1, 2, "z"), base))


class ApiKey(unittest.TestCase):
    def test_environment_wins_over_env_files(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("context_retrieval.config.ROOT", Path(d, "a/b")):
            Path(d, "a/b").mkdir(parents=True)
            with mock.patch.dict(os.environ):
                os.environ.pop("TYPESAFE_API_KEY", None)
                self.assertEqual(api_key(), "")
                Path(d, ".env").write_text("TYPESAFE_API_KEY=repository\n")
                self.assertEqual(api_key(), "repository")
                Path(d, "a/b/.env").write_text('OTHER=1\nTYPESAFE_API_KEY="local"\n')
                self.assertEqual(api_key(), "local")
                os.environ["TYPESAFE_API_KEY"] = " shell "
                self.assertEqual(api_key(), "shell")


class Metrics(unittest.TestCase):
    def setUp(self):
        self.gold = [GoldSpan("mod.py", 1, 10), GoldSpan("far.py", 1, 10)]
        self.a, self.b, self.c = frag("mod.py", 1, 10), frag("far.py", 1, 5, 30), frag("other.py", 1, 10)
        self.all = [self.a, self.b, self.c]
        self.j = metrics.Judgments(self.gold, self.all, {"mod.py"}, 0.5)

    def test_ranking_values(self):
        m = metrics.ranking([self.c, self.a, self.b], self.j, (1, 2, 5))
        self.assertEqual((m["recall@1"], m["recall@2"], m["recall@5"]), (0, 0.5, 1))
        self.assertEqual(m["outside_recall@2"], 0)
        self.assertEqual(m["precision@5"], 0.4)
        self.assertEqual((m["mrr"], m["file_mrr"]), (0.5, 0.5))
        self.assertAlmostEqual(m["line_recall@5"], 0.75)
        self.assertAlmostEqual(m["ndcg@5"], (1 / 1.58496 + 0.5) / (1 + 1 / 1.58496), 4)
        self.assertEqual(metrics.ranking([self.a, self.b, self.c], self.j, (2,))["ndcg@2"], 1)
        self.assertEqual(metrics.ranking([], self.j, (5,))["recall@5"], 0)

    def test_context_already_in_changed_fragments_is_not_scored(self):
        j = metrics.Judgments(self.gold, [self.b, self.c], {"mod.py"}, 0.5, known=[self.a])
        self.assertEqual((j.files, j.relevant), ({"far.py"}, {self.b.id}))
        self.assertFalse(metrics.Judgments(self.gold[:1], [self.b], set(), 0.5, known=[self.a]).spans)

    def test_large_unrelated_overlap_is_not_relevant(self):
        big = frag("far.py", 8, 200)
        self.assertNotIn(big.id, metrics.Judgments(self.gold, [big], set(), 0.5).relevant)

    def test_budget_is_never_exceeded_and_skips_redundant_code(self):
        inner, dup = frag("far.py", 2, 4, 5), frag("huge.py", 1, 9, 1000)
        chosen, used = metrics.pack([self.b, inner, dup, self.a], 45)
        self.assertEqual((chosen, used), ([self.b, self.a], 40))
        self.assertEqual(metrics.measure([self.b, self.c], self.j)["token_precision"], 0.75)
        self.assertEqual(metrics.pack([self.a, self.b], 45, metrics.lines_of([self.a])), ([self.b], 30))

    def test_scopes_judge_one_selection_against_part_of_the_gold(self):
        m = metrics.measure([self.a, self.c], self.j)
        self.assertEqual((m["recall"], m["inside_recall"], m["outside_recall"]), (0.5, 1, 0))
        self.assertEqual((m["token_precision"], m["inside_token_precision"], m["outside_token_precision"]), (0.5, 1, 0))
        self.assertIsNone(metrics.measure([self.a], self.j)["outside_token_precision"])
        r = metrics.ranking([self.c, self.b, self.a], self.j, (3,))
        self.assertAlmostEqual(r["outside_ndcg@3"], 1 / 1.58496, 4)  # true rank 2, not rank within the scope
        self.assertEqual((r["inside_precision@3"], r["outside_precision@3"]), (1, 0.5))
        only = metrics.Judgments(self.gold[:1], self.all, {"mod.py"}, 0.5)
        self.assertIsNone(metrics.ranking([self.a], only, (3,))["outside_ndcg@3"])

    def test_losses_separate_discovery_from_ranking(self):
        gold = self.gold + [GoldSpan("lost.py", 1, 5), GoldSpan("far.py", 20, 25)]
        pool = [self.a, self.b, self.c, frag("far.py", 20, 25)]
        j = metrics.Judgments(gold, pool, {"mod.py"}, 0.5)
        x = report.losses([metrics.measure([self.b, self.c], j)], [j.discovery(pool)])
        self.assertEqual([x["all"][k] for k in ("found", "missed_ranking", "missed_discovery")], [0.25, 0.5, 0.25])
        self.assertEqual(x["inside"]["missed_ranking"], 1)
        self.assertAlmostEqual(x["outside"]["missed_discovery"], 1 / 3)
        self.assertEqual(nearest([self.c, self.b, self.a], j.spans, 0.5), [3, 2, None, None])

    def test_config_rejects_bad_settings(self):
        for bad in ({"strategies": ["nope"]}, {"workers": 0}, {"jev_diff_tokens": 29_000}, {"ratios": [0.5]},
                    {"hybrid_shortlists": []}, {"hybrid_shortlists": [0]}, {"review_window_tokens": 20_500}):
            with self.assertRaises(ValueError):
                Config(**bad)
        self.assertEqual(Config(instances=3).fingerprint(), Config(instances=500, workers=4).fingerprint())
        # Which instances get full Jev does not change any stored result.
        self.assertEqual(Config().fingerprint(), Config(jev_ids=("abc",)).fingerprint())
        c = Config(strategies=("ego", "hybrid", "jev"), hybrid_shortlists=(50, 25), jev_ids=("abc",))
        self.assertEqual(c.names(), ["ego", "hybrid@25", "hybrid@50", "jev"])
        self.assertEqual((c.runs_jev("x__abc"), c.runs_jev("x__abd"), Config().runs_jev("x__abd")), (True, False, True))
        self.assertEqual(list(Config().policies("context")), ["2000", "4000", "8000"])

    def test_paper_metrics_match_diffctx(self):
        # Gold files: the patch file plus annotated files. Any line overlap is a fragment hit.
        chosen = [frag("a.py", 1, 10), frag("b.py", 5, 6), frag("noise.py", 1, 3)]
        m = metrics.paper(chosen, ["a.py", "b.py", "c.py"], ["a.py"], [["b.py", 6, 9], ["c.py", 1, 2]])
        self.assertAlmostEqual(m["file_recall"], 2 / 3)
        self.assertAlmostEqual(m["file_precision"], 2 / 3)
        self.assertAlmostEqual(m["nontrivial_file_recall"], 1 / 2)
        self.assertAlmostEqual(m["fragment_recall"], 1 / 2)
        self.assertAlmostEqual(m["fragment_precision"], 1 / 3)
        # b.py: 1 of 2 selected lines is gold, 1 of 4 gold lines selected; c.py: nothing.
        self.assertAlmostEqual(m["line_f1"], (2 * 0.5 * 0.25 / 0.75) / 2)

    def test_representative_subset_spans_languages_and_sizes(self):
        def row(i, language, lines):
            return Instance(f"x__{i}", str(i), "o/r", "", language, "", "".join(f"+l{n}\n" for n in range(lines)))
        rows = [row(i, "python", i + 1) for i in range(20)] + [row(20 + i, "go", 5) for i in range(5)] + [row(30, "c", 9)]
        chosen = representative(rows, 6)
        self.assertEqual(chosen, representative(list(reversed(rows)), 6))  # order of input does not matter
        self.assertEqual(sorted(r.language for r in chosen), ["c", "go", "python", "python", "python", "python"])
        sizes = sorted(patch_lines(r.patch) for r in chosen if r.language == "python")
        self.assertEqual(sizes, [3, 8, 13, 18])  # one from each quarter of the size range
        self.assertEqual(patch_lines("--- a/x\n+++ b/x\n-old\n+new\n context\n"), 2)
