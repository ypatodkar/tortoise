"""Exercise the public function catalog/dispatcher with isolated indexes and pinned GitHub responses."""

import base64
import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from backend.ingestion.service import Ingestion, Repository
from backend.knowledge.service import Knowledge
from backend.retrieval.lexical.service import LexicalService
from backend.retrieval.relational.service import RelationalService
from backend.review_tools import bind_pull_request, definitions
from backend.review_tools.tools import RESPONSE_BYTES
from backend.tests.test_lexical import Source, document
from backend.tests.test_relational import Fixture

BASE, HEAD, ANCESTOR = "a" * 40, "b" * 40, "c" * 40
BASE_TREE, HEAD_TREE = "1" * 40, "2" * 40


class ToolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.kb = Knowledge(Ingestion(root / "kb"))
        self.lex_source = Source([])
        self.lex = LexicalService(self.lex_source, root / "lex")
        self.addCleanup(self.kb.jobs.shutdown)
        self.addCleanup(self.kb.ingestion.executor.shutdown)
        self.graph_source = Fixture()
        self.rel = RelationalService(self.graph_source, root / "rel")
        self.addCleanup(self.lex.executor.shutdown)
        self.addCleanup(self.rel.executor.shutdown)
        self.base = Repository(10, "org/target", "main", "", "base")
        self.head = Repository(11, "other/fork", "feature", "", "head")
        self.repos = Mock(side_effect={10: self.base, 11: self.head}.__getitem__)
        self.pr = {
            "number": 3,
            "base": {"sha": BASE, "repo": {"id": 10}},
            "head": {"sha": HEAD, "repo": {"id": 11}},
        }
        self.sem = Mock()
        self.files = [
            dict(
                filename="new.py",
                previous_filename="old.py",
                status="renamed",
                patch="@@ -3,2 +5,2 @@\n old\n-was\n+now",
            ),
            dict(filename="binary.png", status="added"),
        ]
        self.contents = {BASE_TREE: b"base only\n", HEAD_TREE: b"head only\nline 2\n"}
        self.github = Mock(side_effect=self.gh)
        self.tools = self.bind()
        self.ctx = self.tools.context

    def bind(self, approved=()):
        return bind_pull_request(
            10,
            3,
            get_repository=self.repos,
            github_get=self.github,
            knowledge=self.kb,
            lexical=self.lex,
            semantic=self.sem,
            relational=self.rel,
            approved_embedding_plans=approved,
        )

    def gh(self, path, **kwargs):
        if path == "/repos/org/target/pulls/3":
            return self.pr
        for rev, repo, tree, blob in [
            (BASE, self.base, BASE_TREE, "3" * 40),
            (HEAD, self.head, HEAD_TREE, "4" * 40),
        ]:
            prefix = "/repos/" + repo.name + "/git/"
            if path == prefix + "commits/" + rev:
                return {"sha": rev, "tree": {"sha": tree}}
            if path == prefix + "trees/" + tree:
                return {
                    "sha": tree,
                    "tree": [
                        dict(
                            path="a.py",
                            type="blob",
                            mode="100644",
                            sha=blob,
                            size=len(self.contents[tree]),
                        ),
                        dict(path="link", type="blob", mode="120000", sha=blob, size=1),
                    ],
                }
            if path == prefix + "blobs/" + blob:
                return {
                    "sha": blob,
                    "encoding": "base64",
                    "content": base64.b64encode(self.contents[tree]).decode(),
                }
        if path == f"/repos/org/target/compare/org:{BASE}...other:{HEAD}":
            return {
                "base_commit": {"sha": BASE},
                "merge_base_commit": {"sha": ANCESTOR},
                "files": self.files,
            }
        raise AssertionError("Unexpected GitHub access")

    def invoke(self, name, **kw):
        result = self.tools.invoke(name, kw)
        self.assertLessEqual(len(json.dumps(result).encode()), RESPONSE_BYTES)
        return result

    def test_review_resolves_existing_publications_across_model_changes(self):
        from backend.review_tools.publications import resolve, readiness
        from backend.retrieval.semantic.storage import Storage as SemanticStorage
        from backend.retrieval.semantic.provider import Config

        original=self.ctx.base.scope
        self.lex_source.docs.append(document("needle","needle"))
        self.lex.maintain(original,"build")
        self.graph_source.put("a.py","def entry(): return 1")
        self.rel.maintain(original,"build")
        self.sem.storage=SemanticStorage(self.lex.storage.root.parent/"semantic")
        legacy = Config.load("text-embedding-3-small", 1536)
        self.sem.storage.publish(original, legacy, [], {"chunks": 0})
        # Simulate a pre-catalog lexical index with only its original hash on disk.
        from backend.retrieval.lexical.storage import connection
        with connection(self.lex.storage.control) as db:
            db.execute("DELETE FROM published_scopes")
        requested=replace(self.ctx.base,scope=replace(original,profile="new-model",selection="new-context"))
        base=resolve(requested,self.lex,self.sem,self.rel,self.kb)
        self.assertEqual(base.embedding, legacy.identity)
        voyage = Config.load("voyage-code-4", 1024)
        self.sem.storage.publish(original, voyage, [], {"chunks": 0})
        with patch.dict("os.environ", TORTOISE_EMBED_MODEL=voyage.model, TORTOISE_EMBED_DIMENSIONS="1024"):
            self.assertEqual(resolve(requested,self.lex,self.sem,self.rel,self.kb).embedding, voyage.identity)
        self.assertEqual(dict(base.publications),{n:original for n in ("lexical_search","relational_search","semantic_search")})
        other=replace(self.ctx.head,scope=replace(self.ctx.head.scope,sha=original.sha))
        self.assertFalse(resolve(other,self.lex,self.sem,self.rel,self.kb).publications)
        head=resolve(self.ctx.head,self.lex,self.sem,self.rel,self.kb)
        ctx=replace(self.ctx,base=base,head=head)
        self.assertFalse(readiness(ctx)["head"])
        self.tools.context=ctx
        self.assertEqual(self.invoke("lexical_search",query="needle")["items"][0]["chunk_id"],"needle")
        self.assertEqual(self.invoke("relational_search",revision="head",operation="find_symbol",query="entry")["error"]["code"],"index_unavailable")

    def test_overlapping_reads_reuse_only_pinned_source_rows(self):
        self.tools.source_windows = {}
        self.contents[HEAD_TREE] = b"one\ntwo\nthree\n"
        with patch.object(self.tools.source, "read", wraps=self.tools.source.read) as read:
            def lines(role, start, count):
                result = self.invoke("read_file", path="a.py", revision=role, start_line=start, line_count=count)
                self.assertTrue(result["ok"])
                return [r["text"] for r in result["items"]]
            self.assertEqual(lines("head", 1, 2), ["one", "two"])
            self.assertEqual(lines("head", 2, 1), ["two"])
            self.assertEqual(read.call_count, 1)
            self.assertEqual(lines("head", 2, 2), ["two", "three"])
            self.assertEqual(lines("head", 1, 3), ["one", "two", "three"])
            self.assertEqual(lines("base", 1, 1), ["base only"])
            self.assertEqual(read.call_count, 3)

    def test_directory_listing_is_pinned_and_excludes_links(self):
        for role in ("base","head"):
            result=self.invoke("list_files",revision=role)
            self.assertTrue(result["ok"])
            self.assertEqual(result["items"],[dict(path="a.py",kind="file")])
            self.assertIsNone(result["next_offset"])
        self.assertEqual(self.invoke("list_files",directory="../outside")["error"]["code"],"invalid_arguments")

    def test_descriptors_and_strict_validation(self):
        specs = {x["function"]["name"]: x["function"] for x in definitions()}
        self.assertEqual(
            set(specs),
            {"lexical_search", "semantic_search", "relational_search", "read_file", "get_pr_diff", "list_files"},
        )
        for name, spec in specs.items():
            self.assertTrue(spec["description"])
            self.assertFalse(spec["parameters"]["additionalProperties"])
            for key in ("repository_id", "sha", "pr_number", "authorize_openai", "token"):
                self.assertEqual(
                    self.invoke(name, **{key: "unsafe"})["error"]["code"], "invalid_arguments"
                )
        for args in ({"query": " "}, {"query": "x", "limit": True}, {"query": "x", "revision": "main"}):
            self.assertEqual(self.invoke("lexical_search", **args)["error"]["code"], "invalid_arguments")
        for path in ("../a.py", "/etc/passwd", ".git/config", "a/../b", r"C:\secret"):
            self.assertEqual(self.invoke("read_file", path=path)["error"]["code"], "invalid_arguments")
        for args in (
            {"operation": "delete"},
            {"operation": "get_callers"},
            {"operation": "find_symbol", "query": "a", "depth": 6},
        ):
            self.assertEqual(
                self.invoke("relational_search", **args)["error"]["code"], "invalid_arguments"
            )
        self.assertEqual(self.invoke("SENSITIVE_name")["error"]["code"], "unknown_tool")

    def test_authorization_is_required_for_both_repos_and_commits(self):
        self.assertEqual([c.args[0] for c in self.repos.call_args_list], [10, 11])
        self.github.assert_any_call("/repos/other/fork/git/commits/" + HEAD)
        self.github.assert_any_call("/repos/org/target/git/commits/" + BASE)
        self.repos.side_effect = (
            lambda rid: self.base if rid == 10 else (_ for _ in ()).throw(PermissionError())
        )
        with self.assertRaises(PermissionError):
            self.bind()
        self.pr["base"]["repo"]["id"] = 99
        with self.assertRaises(ValueError):
            self.bind()

    def test_lexical_real_index_scope_selection(self):
        for role, rev in (("base", self.ctx.base), ("head", self.ctx.head)):
            self.lex_source.docs.append(document(role, "needle " + role, path="same.py"))
            # Only publish the right chunk under this scope.
            source = self.lex.source
            self.lex.source = Source([source.docs[-1]])
            self.lex.maintain(rev.scope, "build")
            self.lex.source = source
        for role, rev in (("base", self.ctx.base), ("head", self.ctx.head)):
            got = self.invoke("lexical_search", revision=role, query="needle")
            self.assertEqual((got["repository_id"], got["commit_sha"]), (rev.scope.repo, rev.scope.sha))
            self.assertEqual(
                [(r["path"], r["chunk_id"], r["text"]) for r in got["items"]],
                [("same.py", role, "needle " + role)],
            )
        self.lex.maintain(self.ctx.head.scope, "delete")
        self.assertEqual(
            self.invoke("lexical_search", query="needle")["error"]["code"], "index_unavailable"
        )

    def test_graph_exposes_ids_locations_and_evidence(self):
        self.graph_source.put("a.py", "def entry(): helper()\ndef helper(): return 2\n")
        self.rel.maintain(self.ctx.head.scope, "build")
        node = self.invoke("relational_search", operation="find_symbol", query="entry")["items"][0]
        self.assertTrue(node["chunk_ids"])
        graph = self.invoke("relational_search", operation="get_callees", symbol_id=node["id"])
        hit = graph["items"][0]
        self.assertEqual(hit["target"]["qualified"], "helper")
        edge = hit["relationship_path"][0]
        self.assertEqual(
            (edge["type"], edge["status"], edge["path"], edge["start_line"]),
            ("CALLS", "resolved", "a.py", 1),
        )
        self.assertEqual(edge["evidence"], "helper")
        self.assertEqual(
            self.invoke(
                "relational_search", operation="get_definition", revision="base", symbol_id=node["id"]
            )["error"]["code"],
            "index_unavailable",
        )

    def test_semantic_cache_and_reviewed_plan_authorization(self):
        plan = dict(plan="plan", cache_misses=1, max_cost=0.01)
        self.sem.status.return_value = {"publication": {"chunks": 1}}
        self.sem.preview.return_value = plan
        self.sem.execute_queries.return_value = {
            "results": [
                dict(
                    repo=11,
                    sha=HEAD,
                    chunk_id="h",
                    path="a.py",
                    start_line=1,
                    end_line=2,
                    symbol="f",
                    original="a",
                    score=0.8,
                )
            ]
        }
        out = self.invoke("semantic_search", query="needle")
        self.assertEqual(out["error"]["code"], "approval_required")
        self.sem.execute_queries.assert_not_called()
        self.tools = self.bind(["plan"])
        self.assertTrue(self.invoke("semantic_search", query="needle")["ok"])
        self.assertEqual(self.sem.execute_queries.call_args.args[-2:], ("plan", True))
        self.tools = self.bind()
        plan["cache_misses"] = 0
        self.sem.execute_queries.return_value["results"][0].update(repo=10, sha=BASE)
        self.assertTrue(self.invoke("semantic_search", query="needle", revision="base")["ok"])
        self.assertEqual(self.sem.execute_queries.call_args.args[0], self.ctx.base.scope)
        self.assertFalse(self.sem.execute_queries.call_args.args[-1])

    def test_read_file_revision_isolation_and_pinned_tree(self):
        for role in ("base", "head"):
            d = self.invoke("read_file", path="a.py", revision=role, line_count=1)
            self.assertEqual(d["items"][0]["text"], role + " only")
            self.assertEqual(d["next_start_line"], 2 if role == "head" else None)
        self.assertEqual(self.invoke("read_file", path="link")["error"]["code"], "unsupported_file")
        self.assertEqual(self.invoke("read_file", path="absent")["error"]["code"], "file_not_found")
        self.assertEqual(
            self.invoke("read_file", path="a.py", start_line=20)["error"]["code"], "range_unavailable"
        )
        self.contents[HEAD_TREE] = b"binary\0data"
        self.assertEqual(self.invoke("read_file", path="a.py")["error"]["code"], "unsupported_file")

    def test_local_file_and_chunks_are_isolated_by_both_repo_and_commit(self):
        from backend.knowledge.structure import analyze

        self.kb.initialize()
        catalog = self.kb.ingestion.catalog
        for repo in (self.base, self.head):
            catalog.enqueue(repo)
            store = self.kb.ingestion.root / str(repo.id) / "repository.git"
            store.mkdir(parents=True)
            subprocess.run(["git", "init", "--bare", "--quiet", str(store)], check=True)
            for sha in (BASE, HEAD):
                text = f"def function_{repo.id}_{sha[0]}(): return 1\n".encode()
                blob = (
                    subprocess.run(
                        ["git", "hash-object", "-w", "--stdin"],
                        cwd=store,
                        input=text,
                        capture_output=True,
                        check=True,
                    )
                    .stdout.decode()
                    .strip()
                )
                catalog.publish(repo, store, sha, [("a.py", "file", "Python", len(text), blob, None)])
                self.kb.db.save_file(
                    (repo.id, sha, self.ctx.head.scope.strategy),
                    dict(path="a.py", blob_hash=blob),
                    "Python",
                    "parsed",
                    None,
                    analyze(text, "Python", 1000),
                )
        self.github.reset_mock()
        base = self.invoke("read_file", path="a.py", revision="base")
        head = self.invoke("read_file", path="a.py", revision="head")
        self.assertIn("function_10_a", base["items"][0]["text"])
        self.assertIn("function_11_b", head["items"][0]["text"])
        self.assertTrue(head["chunk_ids"] and base["chunk_ids"])
        self.assertTrue(set(head["chunk_ids"]).isdisjoint(base["chunk_ids"]))
        self.github.assert_not_called()

    def test_real_semantic_query_with_local_test_vectors(self):
        from backend.retrieval.semantic.budget import Budget
        from backend.retrieval.semantic.provider import Config
        from backend.retrieval.semantic.service import SemanticService
        from backend.tests.test_semantic import SemanticTests
        from backend.knowledge.enrichment import Settings

        self.kb.initialize()
        cfg = Config.load("text-embedding-3-small", dimensions=2)
        provider = Mock()
        provider.embed.side_effect = SemanticTests.answer
        semantic = SemanticService(
            Source([document("id", "beta", path="fork.py")]),
            self.kb.ingestion.root / "semantic",
            Budget(self.kb),
            self.lex,
            lambda: provider,
            Mock(),
        )
        self.addCleanup(semantic.workers.shutdown)
        self.tools.semantic = semantic
        self.tools.embedding_config = cfg
        with patch.object(Settings, "load", return_value=Settings(cost_budget=7, token_budget=None)):
            plan = semantic.preview(self.ctx.head.scope, cfg, "index")
            semantic.build(self.ctx.head.scope, cfg, plan["plan"], True)
            provider.embed.reset_mock()
            needed = self.invoke("semantic_search", query="beta")["error"]
            provider.embed.assert_not_called()
            self.tools.context = replace(self.ctx, approved_embedding_plans=frozenset([needed["plan"]]))
            result = self.invoke("semantic_search", query="beta")
            self.assertEqual(result["items"][0]["chunk_id"], "id")
            provider.embed.assert_called_once()
            self.tools.context = self.ctx
            self.assertEqual(self.invoke("semantic_search", query="beta")["items"], result["items"])
            provider.embed.assert_called_once()
            self.assertEqual(
                self.invoke("semantic_search", query="beta", revision="base")["error"]["code"],
                "index_unavailable",
            )

    def test_diff_is_immutable_and_old_coordinates_use_merge_base(self):
        self.pr["head"]["sha"] = "f" * 40
        result = self.invoke("get_pr_diff")
        self.assertEqual(result["merge_base_sha"], ANCESTOR)
        self.assertEqual(result["head"]["commit_sha"], HEAD)
        self.assertEqual(result["old_path"], "old.py")
        self.assertEqual(
            [(r["old_line"], r["new_line"]) for r in result["items"]],
            [(None, None), (3, 5), (4, None), (None, 6)],
        )
        self.assertEqual(result["next"], {"file_index": 1, "line_offset": 0})
        self.assertFalse(self.invoke("get_pr_diff", **result["next"])["patch_available"])
        self.assertEqual(self.invoke("get_pr_diff", file_index=2)["error"]["code"], "range_unavailable")

    def test_limits_safe_failures_and_cursor_progress(self):
        self.contents[HEAD_TREE] = (("🚀" * 700 + "\n") * 80).encode()
        d = self.invoke("read_file", path="a.py", line_count=80)
        self.assertTrue(d["truncated"])
        self.assertTrue(d["items"][-1]["text_truncated"])
        self.assertEqual(d["next_start_line"], len(d["items"]) + 1)
        self.files[0]["patch"] = "@@ -0,0 +1,80 @@\n" + ("\n".join("+" + "🚀" * 600 for _ in range(80)))
        diff = self.invoke("get_pr_diff")
        self.assertEqual(diff["next"]["line_offset"], len(diff["items"]))
        self.assertEqual(
            self.invoke("get_pr_diff", **diff["next"])["items"][0]["new_line"], len(diff["items"])
        )
        self.github.side_effect = RuntimeError("SENSITIVE_token_and_source")
        err = self.invoke("read_file", path="a.py")
        self.assertFalse(err["ok"])
        self.assertNotIn("SENSITIVE", json.dumps(err))
