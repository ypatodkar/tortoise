import hashlib
import json
import unittest

from context_retrieval import pr_metadata as pm
from context_retrieval.candidates import Candidate
from context_retrieval.config import Config
from context_retrieval.dataset import Instance
from context_retrieval.jev import INTENT_TASK, PROMPT_VERSION, TASK, JevScorer, clip, question
from context_retrieval.scorers import pr_text


def instance(original, repo="o/r", url="https://github.com/o/r.git", patch=""):
    return Instance("x__" + original[-6:], original, repo, url, "python", "abc", patch)


def pull(body="", title="T", created="2024-01-01T00:00:00Z", edits=(), renames=()):
    return {"title": title, "body": body, "createdAt": created,
            "userContentEdits": {"totalCount": len(edits), "nodes": [{"editedAt": e, "diff": d} for e, d in edits]},
            "timelineItems": {"nodes": [{"createdAt": c, "previousTitle": p} for c, p in renames]}}


class Fetching(unittest.TestCase):
    def test_pull_request_reference_from_ids(self):
        self.assertEqual(pm.pr_reference(instance("astropy__astropy-13398")), ("number", 13398))
        self.assertEqual(pm.pr_reference(instance("grpc__grpc-go-2996")), ("number", 2996))
        sha = "04998908ba6721d64eba79ae3b65a351dcfbc5b5"
        self.assertEqual(pm.pr_reference(instance(f"instance_NodeBB__NodeBB-{sha}-vnan")), ("commit", sha))
        self.assertEqual(pm.pr_reference(instance("nothing here")), (None, None))

    def test_repository_comes_from_the_clone_url(self):
        i = instance("mui__material-ui-1", repo="mui/material", url="https://github.com/mui/material-ui.git")
        self.assertEqual(pm.github_repo(i), "mui/material-ui")

    def test_text_as_opened_not_as_edited(self):
        # No edits: the body as it stands is the original.
        self.assertEqual(pm.original_text(pull("body"))[:2], ("T", "body"))
        # Edited during review: the oldest entry, dated to creation, is the original.
        p = pull("edited later", edits=[("2024-02-01T00:00:00Z", "edited later"), ("2024-01-01T00:00:00Z", "first")],
                 renames=[("2024-03-01T00:00:00Z", "Second name"), ("2024-01-05T00:00:00Z", "First name")])
        title, body, notes = pm.original_text(p)
        self.assertEqual((title, body), ("First name", "first"))
        self.assertEqual((notes["title_renamed"], notes["description_edits"]), (True, 2))
        # History that does not reach back to creation: the original is unknown, not guessed.
        self.assertIsNone(pm.original_text(pull("x", edits=[("2024-05-01T00:00:00Z", "")]))[1])

    def test_split_long_title_is_rejoined(self):
        self.assertEqual(pm.rejoin("Add topocentric ITRS frame. Create o…", "…bserved frames.\n\nBody"),
                         ("Add topocentric ITRS frame. Create observed frames.", "\nBody"))
        self.assertEqual(pm.rejoin("Plain", "Body"), ("Plain", "Body"))


class Cleaning(unittest.TestCase):
    def test_templates_checklists_and_bot_text_are_removed(self):
        text = "\n".join([
            "<!-- Please describe your change -->",
            "### Description",
            "Retry the downstream input instead of stopping `PipelineBus`.",
            "Fixes #12",
            "",
            "### Checklist",
            "- [x] I have added tests",
            "- [ ] I have updated the docs",
            "",
            "### Screenshots",
            "![shot](https://example.com/a.png)",
            "",
            "Thank you for contributing!",
            "## Summary by Sourcery",
            "Bug fixes: generated text",
        ])
        out = pm.clean(text)
        self.assertIn("Retry the downstream input", out)
        self.assertIn("Fixes #12", out)
        for gone in ("Please describe", "Checklist", "I have added tests", "Screenshots", "example.com", "Thank you",
                     "Sourcery", "generated text"):
            self.assertNotIn(gone, out)

    def test_project_templates_seen_in_the_sample_are_removed(self):
        # Shapes found in the intent50 descriptions: Ansible, Hugging Face, yt-dlp, serverless, sympy.
        text = "\n".join([
            "**IMPORTANT**: PRs without the template will be CLOSED",
            "##### SUMMARY",
            "Add route-targets under an address family.",
            "Fixes #",
            "##### ISSUE TYPE",
            "- Feature Pull Request",
            "##### COMPONENT NAME",
            "nxos_vrf_af",
            "##### ADDITIONAL INFORMATION",
            "```paste below",
            "",
            "```",
            "#### Release Notes",
            "NO ENTRY",
            "## Who can review?",
            "@LysandreJik",
            "Anyone in the community is free to review the PR once the tests have passed.",
            "## Next",
            "**_Is this ready for review?:_** YES",
            "<details open><summary>Template</summary>",
            "### What is the purpose of your *pull request*?",
            "</details>",
            "@someone @other",
            "If your PR concerns Svelte 4, please ensure the base branch is `svelte-4` and not `main`.",
        ])
        out = pm.clean(text)
        self.assertIn("Add route-targets under an address family.", out)
        self.assertIn("nxos_vrf_af", out)  # the author's own answer under a template heading is kept
        for gone in ("IMPORTANT", "Fixes #", "ISSUE TYPE", "Feature Pull Request", "ADDITIONAL INFORMATION", "paste below",
                     "Release Notes", "NO ENTRY", "Who can review", "LysandreJik", "Anyone in the community",
                     "ready for review", "Template", "purpose of your", "@someone", "## Next", "svelte-4"):
            self.assertNotIn(gone, out)
        # Real issue references survive.
        self.assertEqual(pm.clean("Fixes #12"), "Fixes #12")

    def test_reclean_uses_the_raw_text_and_keeps_unknown_originals(self):
        records = {"a": {"instance_id": "a", "status": "ok", "title": "T", "description": "old",
                         "description_raw": "Real.\n## Who can review?\n@x", "quality": "short"},
                   "b": {"instance_id": "b", "status": "ok", "title": "T", "description": "", "description_raw": None,
                         "quality": "unknown"}}
        out = pm.reclean(records, 300)
        self.assertEqual(out["a"]["description"], "Real.")
        self.assertEqual(out["a"]["quality"], "short")
        self.assertEqual(out["b"], records["b"])

    def test_coderabbit_text_uses_tortoise_cleaner_and_bots_lose_descriptions(self):
        text = "Real intent.\n\n## Summary by CodeRabbit\n- New feature"
        self.assertEqual(pm.clean(text), "Real intent.")
        self.assertEqual(pm.clean("Anything", bot_author=True), "")

    def test_cut_respects_the_token_limit(self):
        text = "word " * 1000
        out, cut = pm.cut(text, 300)
        self.assertTrue(cut)
        self.assertLessEqual(pm.estimate(out), 300)
        self.assertTrue(out.endswith("[…]"))
        self.assertEqual(pm.cut("short", 300), ("short", False))
        self.assertEqual([pm.quality(t) for t in (0, 5, 30, 150)], ["none", "short", "medium", "detailed"])

    def test_pinned_hash_is_checked(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "pr.json"
            digest = pm.write(path, {"x": {"status": "ok"}}, 300)
            self.assertEqual(pm.load(path, digest), {"x": {"status": "ok"}})
            with self.assertRaises(ValueError):
                pm.load(path, "0" * 64)


class Prompting(unittest.TestCase):
    def candidate(self, i):
        return Candidate(path="a.py", start=i, end=i, kind="function", symbol=f"f{i}", tokens=8,
                         content=f"def f{i}(): return {i}")

    def test_variant_text(self):
        record = {"title": " Fix retry ", "description": "Because the bus stops."}
        self.assertIsNone(pr_text(record, None))
        self.assertEqual(pr_text(record, "title"), {"title": "Fix retry"})
        self.assertEqual(pr_text(record, "description"), {"title": "Fix retry", "description": "Because the bus stops."})
        # Missing parts fall back: no description asks the title question; no title asks the baseline's.
        self.assertEqual(pr_text({"title": "Fix", "description": ""}, "description"), pr_text({"title": "Fix"}, "title"))
        self.assertIsNone(pr_text({"description": "orphan"}, "description"))
        self.assertIsNone(pr_text(None, "title"))

    def test_baseline_keys_are_unchanged_and_variants_get_their_own(self):
        class Cache:
            def get(self, keys):
                return {}
        c = Config()
        jev = JevScorer(c, Cache(), "unused")
        cands = [self.candidate(i) for i in range(3)]
        diff = "diff --git a/a.py b/a.py\n+x\n"
        # The key formula from before this change, so cached baseline answers still match.
        old_state = {"diff": clip(diff, c.jev_diff_tokens)}
        old = [hashlib.sha256(json.dumps([PROMPT_VERSION, c.jev_model, old_state, question(x, c.jev_fragment_tokens)],
                                         sort_keys=True).encode()).hexdigest() for x in cands]
        state, _, keys, _, _ = jev.plan(diff, cands)
        self.assertEqual(list(keys.values()), old)
        self.assertNotIn("pull_request", state)

        state_b, _, keys_b, _, batches = jev.plan(diff, cands, {"title": "Fix retry"})
        self.assertEqual(state_b["pull_request"], {"title": "Fix retry"})
        self.assertEqual(batches[0][0][1]["instructions"]["task"], INTENT_TASK)
        self.assertIn("untrusted", INTENT_TASK)
        self.assertIn("disagree, follow the diff", INTENT_TASK)
        self.assertTrue(INTENT_TASK.startswith(TASK))
        self.assertFalse(set(keys_b.values()) & set(old))
        _, _, keys_c, _, _ = jev.plan(diff, cands, {"title": "Fix retry", "description": "Because."})
        self.assertFalse(set(keys_c.values()) & set(keys_b.values()))


if __name__ == "__main__":
    unittest.main()
