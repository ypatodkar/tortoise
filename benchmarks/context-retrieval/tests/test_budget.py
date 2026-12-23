import os
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from context_retrieval import budget
from context_retrieval.repos import RepoCache

count = lambda text: (len(text) + 3) // 4


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          check=True, capture_output=True).stdout


def rows(diff):
    return Counter((p.path, r) for p in budget.parse_pieces(diff) for r in p.rows if r[0] in "+-")


class Allocation(unittest.TestCase):
    def test_budget_scales_with_the_change_and_excludes_the_diff(self):
        for ratio in (1, 2, 3, 5):
            self.assertEqual(budget.allocate(ratio, 3000, 9000, 1_000_000, 0).tokens, ratio * 3000)  # no 8K cap
        self.assertEqual(budget.allocate(1.5, 3, 0, 1000, 0).tokens, 5)
        with self.assertRaises(ValueError):
            budget.allocate(0.5, 100, 100, 1000, 0)

    def test_model_window_is_the_hard_limit(self):
        a = budget.allocate(5, 1000, 1500, 6000, 500)
        self.assertEqual((a.target, a.tokens, a.limited), (5000, 4000, True))
        self.assertEqual(budget.allocate(1, 10, 9000, 6000, 500).tokens, 0)
        self.assertTrue(budget.fits(1000, 1500, 3000, 500))
        self.assertFalse(budget.fits(1001, 1500, 3000, 500))


class Splitting(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = d = Path(temp.name)
        git(d, "init", "-q")
        body = lambda tag, n: [f"{tag} line number {i} with some words" for i in range(n)]
        files = {"src/big.py": body("big", 300), "src/pay.py": body("pay", 30), "tests/test_pay.py": body("check", 30),
                 "docs/old name.md": body("doc", 60), "gone.py": body("gone", 80), "run.sh": ["echo"], "tail.txt": ["a", "b"]}
        for name, lines in files.items():
            (d / name).parent.mkdir(exist_ok=True)
            (d / name).write_text("\n".join(lines) + ("" if name == "tail.txt" else "\n"))
        (d / "pic.bin").write_bytes(b"\0\1\2")
        git(d, "add", "."), git(d, "commit", "-qm", "base")
        self.base = git(d, "rev-parse", "HEAD").decode().strip()
        big = files["src/big.py"]
        # Replace a long run, so one hunk is larger than a unit, plus distant small edits.
        big[50:200] = [f"rewritten {i} compute_total(value)" for i in range(170)]
        big[5], big[-3] = "early edit", "late edit"
        (d / "src/big.py").write_text("\n".join(big) + "\n")
        for name in ("src/pay.py", "tests/test_pay.py"):
            files[name][10:20] = [f"charge_customer(invoice, {i})" for i in range(10)]
            (d / name).write_text("\n".join(files[name]) + "\n")
        git(d, "mv", "docs/old name.md", "docs/new name.md")
        (d / "docs/new name.md").write_text("\n".join(files["docs/old name.md"] + ["added at end"]) + "\n")
        git(d, "rm", "-q", "gone.py")
        (d / "fresh.py").write_text("\n".join(body("fresh", 90)) + "\n")
        (d / "empty.py").write_text("")
        (d / "tail.txt").write_text("a\nb\nc")
        (d / "pic.bin").write_bytes(b"\0\3")
        os.chmod(d / "run.sh", 0o755)
        git(d, "add", "-A"), git(d, "commit", "-qm", "patch")
        self.head = git(d, "rev-parse", "HEAD").decode().strip()
        self.diff = git(d, "diff", "-M", self.base, self.head).decode()

    def test_a_change_that_fits_stays_whole(self):
        units = budget.split(self.diff, 922_000, 20_000, count)
        self.assertEqual(len(units), 1)
        self.assertEqual(rows(self.diff), Counter((p.path, r) for p in units[0].pieces for r in p.rows if r[0] in "+-"))

    def test_units_fit_cover_every_change_once_and_keep_related_files_together(self):
        window, reserve = 2500, 500
        units = budget.split(self.diff, window, reserve, count)
        self.assertGreater(len(units), 3)
        together = [u for u in units if "src/pay.py" in u.paths]
        self.assertEqual(len(together), 1)
        self.assertIn("tests/test_pay.py", together[0].paths)

        cache = RepoCache(self.d.parent / (self.d.name + "-cache"), 1, 0)
        self.addCleanup(lambda: cache.root.rmdir())
        seen, tree = Counter(), git(self.d, "rev-parse", self.head + "^{tree}")
        special = Counter()
        for u in units:
            cache.isolate(self.d, self.base, self.head, u)
            self.assertEqual(git(self.d, "rev-parse", "HEAD^{tree}"), tree)  # always the patched revision
            self.assertEqual(git(self.d, "status", "--porcelain"), b"")
            diff = git(self.d, "diff", "-M", "HEAD~1", "HEAD").decode()
            pieces = budget.parse_pieces(diff)
            self.assertEqual({p.path for p in pieces}, set(u.paths))
            self.assertTrue(budget.fits(count("\n".join(p.changed for p in pieces)), count(diff), window, reserve), u.paths)
            seen += rows(diff)
            special += Counter(p.path for p in pieces if p.index < 0)
        self.assertEqual(seen, rows(self.diff))
        self.assertEqual(special, {"pic.bin": 1, "run.sh": 1, "empty.py": 1})

    def test_many_small_files_count_their_headers(self):
        name = "examples/a_rather_long_directory_name/another_directory/file_number_{}.md"
        diff = "".join(f"diff --git a/{n} b/{n}\nindex 0123456789..abcdef0123 100644\n--- a/{n}\n+++ b/{n}\n"
                       f"@@ -10 +10 @@ some enclosing function name\n-a\n+b\n" for n in map(name.format, range(60)))
        units = budget.split(diff, 1500, 200, count)
        self.assertEqual(sum(len(u.pieces) for u in units), 60)
        for u in units:
            text = "\n".join("\n".join((p.file_heading, p.heading, *p.rows)) for p in u.pieces)
            self.assertTrue(budget.fits(count("\n".join(p.changed for p in u.pieces)), count(text), 1500, 200))

    def test_one_line_larger_than_a_unit_is_reported(self):
        diff = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+" + "z" * 20_000 + "\n"
        with self.assertRaises(budget.CannotSplit):
            budget.split(diff, 2500, 500, count)
