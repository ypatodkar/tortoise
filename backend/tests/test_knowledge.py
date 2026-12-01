"""Structural knowledge tests use synthetic Git blobs and a local OpenAI transport."""

import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from threading import Barrier
from unittest.mock import Mock, patch

import httpx
from openai import OpenAI

from backend import app
from backend.ingestion.service import Ingestion, Repository
from backend.knowledge.enrichment import Description, Provider, Settings, estimate, plan_requests
from backend.knowledge.service import Knowledge
from backend.knowledge.evaluation import evaluate
from backend.knowledge.context import shared_header
from backend.knowledge.structure import analyze, clean
from backend.tests.test_ingestion import fixture_git

SOURCE = b'# Original developer comment\ndef total(amount):\n    """Keep the docstring."""\n    return charge(amount) # add fee\n'
SUMMARY = {"description": "Delegates the supplied amount to the charging routine.", "keywords": ["billing"]}
CONFIG = Settings(context_mode="minimal", rpm=100000, concurrency=2, retries=1)


class StructureTests(unittest.TestCase):
    def test_python_hierarchy_locations_docstrings_and_fallback(self):
        source = (
            'import math\nclass Price:\n    def calc(self, x):\n        """# Important"""\n'
            "        def inner(y): return math.ceil(y)\n        return inner(x)  # note\n"
        ).encode()
        facts, comments, _, chunks = analyze(source, "Python", 70)
        self.assertTrue(
            any(c["symbol"] == "Price.calc.inner" and c["parent"] == "Price.calc" for c in chunks)
        )
        self.assertTrue(any(c["type"] == "method" and c["part"] > 1 for c in chunks))
        for c in chunks:
            piece = source[c["start_byte"] : c["end_byte"]]
            self.assertLessEqual(len(piece), 70)
            self.assertEqual(hashlib.sha256(piece).hexdigest(), c["content_hash"])
        cleaned = clean(source, comments, 0, len(source))
        self.assertIn(b'"""# Important"""', cleaned)
        self.assertNotIn(b"# note", cleaned)
        self.assertEqual(len(cleaned), len(source))
        self.assertTrue(
            {"import", "class", "method", "function", "identifier", "parameter", "call", "docstring"}
            <= {f["kind"] for f in facts}
        )
        call = next(f for f in facts if f["kind"] == "call" and f["name"] == "math.ceil")
        self.assertEqual(source[call["start_byte"] : call["end_byte"]], b"math.ceil(y)")
        self.assertEqual(call["start_line"], 5)

    def test_frontend_grammars_and_byte_preserving_comments(self):
        for lang, src, kind in [
            ("JavaScript", 'export const apply = x => call("/* KEEP */", x);', "function"),
            ("TypeScript", "export function apply(x: number): number { return x; }", "function"),
            ("JSX", "export const Card = p => <div>{/* remove é */}{p.x}</div>;", "component"),
            ("TSX", "export const Card = (p: P) => <div>{p.x}</div>;", "component"),
        ]:
            with self.subTest(lang=lang):
                source = ("/* header */\n" + src).encode()
                facts, comments, _, chunks = analyze(source, lang, 500)
                self.assertTrue(any(c["type"] == kind for c in chunks))
                self.assertTrue(any(f["kind"] == "parameter" for f in facts))
                transformed = clean(source, comments, 0, len(source))
                self.assertNotIn(b"header", transformed)
                self.assertEqual(len(transformed), len(source))
                if lang == "JavaScript":
                    self.assertIn(b"/* KEEP */", transformed)
                self.assertEqual(chunks[0]["start_byte"], 0)

    def test_wrapped_component_and_dynamic_import(self):
        src = b'const Card = React.memo((p) => <b>{p.text}</b>); const thing = require("other");'
        facts, _, imports, chunks = analyze(src, "JSX", 500)
        self.assertTrue(any(c["symbol"] == "Card" and c["type"] == "component" for c in chunks))
        self.assertIn('"other"', imports)
        self.assertTrue(any(f["kind"] == "import" for f in facts))

    def test_module_code_and_unicode_oversized_literal(self):
        src = ('const label="' + "猫" * 128 + '";\nconsume(label);\n').encode()
        _, _, _, chunks = analyze(src, "JavaScript", 75)
        self.assertEqual({c["type"] for c in chunks}, {"module"})
        self.assertEqual(b"".join(src[c["start_byte"] : c["end_byte"]] for c in chunks), src)
        for c in chunks:
            src[c["start_byte"] : c["end_byte"]].decode()


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.origin = self.root / "origin"
        self.origin.mkdir()
        fixture_git(self.origin, "init", "-b", "main")
        (self.origin / "price.py").write_bytes(SOURCE)
        (self.origin / "bad.js").write_text("const = ;")
        (self.origin / "data.csv").write_text("a,b")
        (self.origin / "compiled.js").write_text("// @generated\nconst x=3")
        (self.origin / "blob.js").write_bytes(b"\0binary")
        self.repo = Repository(92, "org/project", "main", self.origin.as_uri())
        self.ing = Ingestion(self.root / "knowledge")
        self.ing.initialize()
        self.addCleanup(self.ing.executor.shutdown)
        self.provider = Mock()
        self.provider.return_value.generate.side_effect = self.answer
        self.k = Knowledge(self.ing, self.provider)
        self.k.initialize()
        self.addCleanup(self.k.jobs.shutdown)
        client = patch("observability.tracing._client", None)
        client.start()
        self.addCleanup(client.stop)
        self.sync()

    @staticmethod
    def response(items):
        return SimpleNamespace(status="completed", usage=SimpleNamespace(input_tokens=40, output_tokens=20),
                               output_text=json.dumps({"results": items}))

    def answer(self, config, rows, sources):
        return self.response([{"chunk_id": row["id"], **SUMMARY} for row in rows])

    def add_functions(self, count):
        (self.origin / "price.py").write_text("".join(
            f"def item_{i}(x):\n    return x + {i}\n\n" for i in range(count)
        ))
        self.sync()

    def sync(self):
        fixture_git(self.origin, "add", "-A")
        fixture_git(self.origin, "commit", "-m", "fixture")
        self.ing.catalog.enqueue(self.repo)
        self.ing._sync(self.repo, None)
        self.scope = (self.repo.id, self.ing.catalog.get(self.repo.id)["commit_sha"], CONFIG.strategy)

    def run_job(self, action="preview", cfg=CONFIG):
        self.assertTrue(self.k.start(self.scope, cfg, action, authorized=action == "enrich"))
        with self.k.lock(self.repo.id).acquire(timeout=10):
            pass
        return self.k.preview(self.scope, cfg)

    def test_lexical_adapter_reads_persisted_chunks_without_reenrichment(self):
        from backend.retrieval.lexical.source import KnowledgeSource
        from backend.retrieval.lexical.service import LexicalService
        from backend.retrieval.lexical.storage import Scope, connection

        self.run_job()
        scope = Scope(*self.scope, CONFIG.profile, CONFIG.context_key)
        service = LexicalService(KnowledgeSource(self.k), self.root / "lexical")
        self.addCleanup(service.executor.shutdown)
        self.assertEqual(service.maintain(scope, "build")["corpus_counts"]["C"], 0)
        alternate = replace(scope, selection="additional-context-not-prepared")
        self.assertEqual(service.maintain(alternate, "build")["chunks"], 1)
        hit = service.search(scope, "charge", configurations=["B"])[0]["results"][0]
        self.assertIn("return charge(amount) # add fee", hit["original"])
        self.assertIn("charge", hit["identifiers"])
        self.assertEqual(service.search(scope, "fee", configurations=["B"])[0]["results"], [])
        with connection(service.storage.path(scope), readonly=True) as db:
            self.assertIsNone(db.execute("SELECT original FROM fts_A_code").fetchone()[0])
            self.assertNotIn("return charge(", db.execute("SELECT data FROM docs").fetchone()[0])
        row = self.k.db.chunks(self.scope, CONFIG)[0]
        with self.ing.catalog.connection() as db:
            self.k.db.summary(db, row, CONFIG, "success", json.dumps(SUMMARY))
        self.assertEqual(service.maintain(scope, "refresh")["modified"], 1)
        hits = service.search(scope, "billing", configurations=["C"])[0]["results"]
        self.assertEqual([r["chunk_id"] for r in hits], [row["id"]])
        self.provider.assert_not_called()

    def test_persistent_preview_detail_and_checkpoint(self):
        stats = self.run_job()
        self.assertEqual(
            (stats["files"], stats["parsed"], stats["skipped"], stats["parse_failures"], stats["chunks"]),
            (5, 1, 3, 1, 1),
        )
        self.assertGreater(stats["estimated_cost"], 0)
        self.provider.assert_not_called()
        row = self.k.db.chunks(self.scope, CONFIG)[0]
        reopened = Knowledge(self.ing)
        self.addCleanup(reopened.jobs.shutdown)
        detail = reopened.detail(self.scope, CONFIG, row["id"])
        self.assertIn("Original developer comment", detail["original"])
        self.assertNotIn("Original developer comment", detail["cleaned"])
        self.assertIn("Keep the docstring", detail["cleaned"])
        self.assertEqual(detail["content_hash"], hashlib.sha256(detail["original"].encode()).hexdigest())
        self.assertEqual([r["path"] for r in self.k.db.todo(self.scope)], ["bad.js"])
        with self.ing.catalog.connection() as db:
            self.assertNotIn("Original developer comment", "\n".join(db.iterdump()))
        self.assertIsNone(self.k.detail((93, *self.scope[1:]), CONFIG, row["id"]))

    def test_cache_reuse_across_commits_and_invalidation(self):
        self.run_job()
        stats = self.run_job("enrich")
        self.assertEqual((stats["used_tokens"], stats["summaries"]), (60, 1))
        self.assertEqual(stats["estimated_cost"], 0)
        call = self.provider.return_value.generate
        self.assertIn("Original developer comment", call.call_args.args[2][0])
        self.assertEqual(self.k.db.chunks(self.scope, CONFIG)[0]["summary_status"], "success")
        (self.origin / "data.csv").write_text("irrelevant change")
        self.sync()
        self.assertEqual(self.run_job()["summaries"], 1)
        self.run_job("enrich")
        call.assert_called_once()
        self.assertEqual(
            self.k.preview(self.scope, replace(CONFIG, prompt_version="experiment"))["summaries"], 0
        )
        self.assertEqual(self.k.preview(self.scope, replace(CONFIG, model="another"))["summaries"], 0)
        (self.origin / "price.py").write_bytes(b"import tax\n\n" + SOURCE)
        self.sync()
        self.assertEqual(self.run_job()["summaries"], 0)
        self.run_job("enrich")
        (self.origin / "price.py").write_bytes(b"import tax\n\n" + SOURCE.replace(b"add fee", b"updated fee"))
        self.sync()
        self.assertEqual(self.run_job()["summaries"], 1)  # unchanged module import

    def test_compact_metadata_cleans_redundant_keywords(self):
        result = Description(
            description=" Drops duplicate deliveries. ",
            keywords=[" event   deduplication ", "Event Deduplication", "", "idempotency"],
        )
        self.assertEqual(
            result.model_dump(),
            {
                "description": "Drops duplicate deliveries.",
                "keywords": ["event deduplication", "idempotency"],
            },
        )

    def test_reenriches_existing_chunks_with_new_contract_without_parsing(self):
        self.run_job()
        row = self.k.db.chunks(self.scope, CONFIG)[0]
        legacy = replace(CONFIG, prompt_version="v1")
        with self.ing.catalog.connection() as db:
            self.k.db.summary(db, row, legacy, "success", json.dumps({**SUMMARY, "purpose": "old field"}))
        self.assertEqual(self.k.preview(self.scope, legacy)["summaries"], 1)
        self.assertEqual(self.k.preview(self.scope, CONFIG)["summaries"], 0)
        with patch.object(self.k, "index_file", side_effect=AssertionError("Unexpected reparse")):
            self.assertEqual(self.run_job("enrich")["summaries"], 1)
            self.assertEqual(self.run_job("enrich")["summaries"], 1)
        self.provider.return_value.generate.assert_called_once()
        self.assertEqual(self.k.detail(self.scope, CONFIG, row["id"])["description"], SUMMARY)

    def test_budget_authorization_and_indeterminate_attempt_resume(self):
        self.run_job()
        with self.assertRaises(ValueError):
            self.k.start(self.scope, CONFIG, "enrich")
        self.assertEqual(self.run_job("enrich", replace(CONFIG, token_budget=0))["status"], "partial")
        self.provider.return_value.generate.assert_not_called()
        row = self.k.db.chunks(self.scope, CONFIG)[0]
        attempt = self.k.db.reserve([row], CONFIG)
        self.assertIsNotNone(attempt)
        self.k.db.job(self.scope, "enriching")
        interrupted = self.k.preview(self.scope, CONFIG)
        self.assertEqual(interrupted["status"], "interrupted")
        self.assertGreater(interrupted["reserved_tokens"], 0)
        self.assertEqual(self.run_job("enrich")["summaries"], 1)
        self.assertEqual(self.run_job("enrich")["used_tokens"], 60)

    def test_concurrent_reservations_enforce_cost_budget(self):
        self.run_job()
        row = self.k.db.chunks(self.scope, CONFIG)[0]
        _, bound, output = estimate([row], CONFIG)
        cfg = replace(CONFIG, cost_budget=CONFIG.price(bound, output) * 1.2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(lambda _: self.k.db.reserve([row], cfg), range(2)))
        self.assertEqual(sum(attempt is not None for attempt in attempts), 1)
        self.assertLessEqual(self.k.preview(self.scope, cfg)["reserved_cost"], cfg.cost_budget)

    def test_invalid_structured_output_records_usage_and_can_resume(self):
        self.run_job()
        generate = self.provider.return_value.generate
        generate.side_effect = lambda *_: self.response([{"purpose": "old field"}])
        failed = self.run_job("enrich")
        self.assertEqual((failed["summary_failures"], failed["used_tokens"]), (1, 120))
        row = self.k.db.chunks(self.scope, CONFIG)[0]
        self.assertEqual(
            self.k.detail(self.scope, CONFIG, row["id"])["attempts"][0]["status"], "invalid_output"
        )
        generate.side_effect = self.answer
        self.assertEqual(self.run_job("enrich")["summaries"], 1)
        self.assertEqual(self.run_job("enrich")["used_tokens"], 180)
        self.assertEqual(generate.call_count, 3)

    def test_file_grouping_shared_estimate_and_baseline(self):
        (self.origin / "other.py").write_bytes(SOURCE)
        self.add_functions(14)
        grouped = self.run_job()
        baseline = replace(CONFIG, mode="individual")
        single = self.k.preview(self.scope, baseline)
        self.assertEqual((grouped["estimated_requests"], single["estimated_requests"]), (3, 15))
        self.assertLess(grouped["estimated_input"], single["estimated_input"])
        self.assertLess(grouped["estimated_cost"], single["estimated_cost"])
        self.assertEqual(self.run_job("enrich")["summaries"], 15)
        calls = self.provider.return_value.generate.call_args_list
        self.assertEqual(sorted(len(c.args[1]) for c in calls), [1, 7, 7])
        self.assertTrue(all(len({r["file_key"] for r in c.args[1]}) == 1 for c in calls))
        self.assertEqual(self.run_job("enrich", replace(CONFIG, group_size=5))["estimated_requests"], 0)
        self.assertEqual(len(calls), 3)
        baseline_done = self.run_job("enrich", baseline)
        self.assertEqual(baseline_done["used_tokens"], (3 + 15) * 60)
        self.assertTrue(all(len(c.args[1]) == 1 for c in calls[3:]))

    def test_partial_duplicate_and_unknown_ids_retry_only_invalid_members(self):
        self.add_functions(6)
        self.run_job()
        generate = self.provider.return_value.generate
        first_ids = []
        def partial(config, rows, sources):
            if first_ids:
                return self.answer(config, rows, sources)
            first_ids.extend(r["id"] for r in rows)
            items = [{"chunk_id": i, **SUMMARY} for i in reversed(first_ids[:4])]
            items.extend([items[0], {"chunk_id": first_ids[4], "description": "bad"},
                          {"chunk_id": "unexpected", **SUMMARY}])
            return self.response(items)
        generate.side_effect = partial
        stats = self.run_job("enrich")
        self.assertEqual([r["id"] for r in generate.call_args.args[1]], first_ids[3:])
        self.assertEqual((stats["summaries"], stats["used_tokens"], stats["attempt_failures"]), (6, 120, 1))
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(len(self.k.db.attempts(first_ids[0])), 1)
        self.assertEqual([a["status"] for a in self.k.db.attempts(first_ids[-1])], ["success", "partial_output"])
        self.run_job("enrich")
        self.assertEqual(generate.call_count, 2)

    def test_partial_group_resumes_after_retry_exhaustion(self):
        self.add_functions(5)
        self.run_job()
        generate = self.provider.return_value.generate
        generate.side_effect = lambda c, rows, s: self.answer(c, rows[:2], s)
        partial = self.run_job("enrich", replace(CONFIG, retries=0))
        self.assertEqual((partial["summaries"], partial["summary_failures"], partial["used_tokens"]), (2, 3, 60))
        missing = {row["id"] for row in generate.call_args.args[1][2:]}
        generate.side_effect = self.answer
        self.assertEqual(self.run_job("enrich")["summaries"], 5)
        self.assertEqual({row["id"] for row in generate.call_args.args[1]}, missing)

    def test_truncated_response_retries_only_unfinished_entries(self):
        self.add_functions(3)
        self.run_job()
        generate = self.provider.return_value.generate
        def truncated(config, rows, sources):
            reply = self.answer(config, rows, sources)
            if len(rows) == 3:
                reply.status = "incomplete"
                reply.output_text = reply.output_text.rsplit('"keywords"', 1)[0]
            return reply
        generate.side_effect = truncated
        self.assertEqual(self.run_job("enrich")["summaries"], 3)
        first, retry = generate.call_args_list
        self.assertEqual(retry.args[1], first.args[1][-1:])

    def test_remaining_repository_budget_can_fund_a_smaller_group(self):
        self.add_functions(6)
        self.run_job()
        rows = self.k.db.chunks(self.scope, CONFIG)
        _, bound, output = estimate(rows[:1], CONFIG)
        # Keep unknown usage reserved so only one chunk can be afforded across subdivisions.
        def unmetered(config, rows, sources):
            response = self.answer(config, rows, sources)
            response.usage = None
            return response
        self.provider.return_value.generate.side_effect = unmetered
        stats = self.run_job("enrich", replace(CONFIG, token_budget=bound + output + 5))
        self.assertEqual((stats["summaries"], stats["budget_deferred"]), (1, 5))
        self.assertLessEqual(stats["reserved_tokens"], stats["token_budget"])
        self.provider.return_value.generate.assert_called_once()

    def test_group_limits_and_oversized_chunks(self):
        self.add_functions(6)
        self.run_job()
        rows = self.k.db.chunks(self.scope, CONFIG, " ORDER BY c.start_byte")
        for cfg in (replace(CONFIG, group_input_tokens=estimate(rows[:2], CONFIG)[1]),
                    replace(CONFIG, group_output_tokens=2 * CONFIG.output_limit)):
            groups, oversized = plan_requests(rows, cfg)
            self.assertFalse(oversized)
            self.assertEqual(sum(map(len, groups)), 6)
            self.assertLessEqual(max(map(len, groups)), 2)
        tiny = replace(CONFIG, group_input_tokens=16)
        stats = self.run_job("enrich", tiny)
        self.assertEqual((stats["oversized_chunks"], stats["estimated_requests"], stats["used_tokens"]), (6, 0, 0))
        self.provider.return_value.generate.assert_not_called()

    def test_additional_context_wire_cache_and_independent_experiments(self):
        code = """import decimal
import random
RATE = 3
def fee(x):
    return x * RATE
class Account:
    def charge(self, x):
        # round bill
        return decimal.Decimal(fee(x))
def unrelated():
    return 42
"""
        file = self.origin / "price.py"
        file.write_text(code)
        self.sync()
        cfg = replace(CONFIG, context_mode="additional", repository_name=self.repo.name, project_description="Invoice service")
        with patch.object(self.k, "index_file", wraps=self.k.index_file) as index:
            self.run_job("preview", cfg)
            index.reset_mock()
            rows = self.k.db.chunks(self.scope, cfg)
            charge = next(r for r in rows if r["symbol"] == "Account.charge")
            fee = next(r for r in rows if r["symbol"] == "fee")
            blob = code.encode()
            group = [dict(charge, request_header=shared_header([charge, fee], blob)), fee]
            provider = Provider.__new__(Provider)
            provider.client = Mock()
            sources = [blob[r["start_byte"]:r["end_byte"]].decode() for r in group]
            provider.generate(cfg, group, sources)
            parts = provider.client.responses.create.call_args.kwargs["input"][0]["content"]
            shared = json.loads(parts[0]["text"])
            self.assertEqual((shared["repository"], shared["project_description"], shared["path"], shared["language"]),
                             ("org/project", "Invoice service", "price.py", "Python"))
            self.assertEqual(len(shared_header(group).encode()), len(parts[0]["text"].encode()))
            chunk, original = parts[1]["text"].split("\n", 1)
            self.assertIn("# round bill", original)
            selected = [shared["context_by_id"][k][1] for k in json.loads(chunk)["relevant_context_ids"]]
            self.assertTrue({"import decimal", "class Account:"}.issubset(selected))
            self.assertTrue(any("return x * RATE" in part for part in selected))
            self.assertNotIn("import random", str(shared))
            self.assertIn("RATE = 3", str(shared))
            self.assertNotIn("repository", chunk)
            self.assertEqual(self.run_job("enrich", cfg)["summaries"], len(rows))
            for other in (replace(cfg, mode="individual"), CONFIG, replace(CONFIG, mode="individual")):
                self.assertEqual(self.k.preview(self.scope, other)["summaries"], 0)
            self.assertEqual(self.k.preview(self.scope, replace(cfg, project_description="Shipping"))["summaries"], 0)
            index.assert_not_called()
        file.write_text(code.replace("return x * RATE", "return x + RATE"))
        self.sync()
        self.run_job("preview", cfg)
        changed = {r["symbol"]: r for r in self.k.db.chunks(self.scope, cfg)}
        self.assertEqual(charge["content_hash"], changed["Account.charge"]["content_hash"])
        self.assertNotEqual(charge["context_hash"], changed["Account.charge"]["context_hash"])
        self.assertIsNone(changed["Account.charge"]["summary_status"])
        self.assertEqual(changed["unrelated"]["summary_status"], "success")

    def test_parallel_groups_and_local_evaluation(self):
        self.add_functions(10)
        cfg = replace(CONFIG, group_size=5)
        self.run_job("preview", cfg)
        rendezvous = Barrier(2)
        def parallel(config, rows, sources):
            rendezvous.wait(timeout=4)
            return self.answer(config, rows, sources)
        self.provider.return_value.generate.side_effect = parallel
        self.assertEqual(self.run_job("enrich", cfg)["summaries"], 10)
        stats = evaluate(self.k.db, self.scope, cfg)
        self.assertEqual((stats["measured_requests"], stats["metered_chunks"]), (2, 10))
        self.assertAlmostEqual(stats["avg_cost_usd"], cfg.price(80, 40)/10)
        self.assertGreater(stats["avg_latency_ms"], 0)
        self.assertEqual(stats["description_chars"]["median"], len(SUMMARY["description"]))
        self.assertEqual(stats["overlapping_bytes"], 0)
        self.assertGreater(stats["summary_source_ratio"], 0)
        self.assertLessEqual(stats["covered_bytes"], stats["parsed_bytes"])
        self.assertEqual(stats, evaluate(self.k.db, self.scope, cfg))
        other = evaluate(self.k.db, self.scope, replace(cfg, mode="individual"))
        self.assertIsNone(other["avg_cost_usd"])
        self.assertIsNone(other["summary_source_ratio"])

    def test_nested_overlap_and_duplicate_source(self):
        code = "class C:\n    def run(self): return 1\n"
        (self.origin / "price.py").write_text(code)
        (self.origin / "same.py").write_text(code)
        self.sync()
        self.run_job()
        stats = evaluate(self.k.db, self.scope, CONFIG)
        self.assertEqual(stats["duplicate_chunks"], 2)
        self.assertGreater(stats["overlapping_bytes"], 0)
        self.assertEqual(stats["covered_bytes"], 2 * len(code.rstrip()))

    def test_only_authorized_budget_increase_keeps_history_and_requires_new_consent(self):
        self.run_job()
        before = self.run_job("enrich")
        identity = {"token": "test", "github_id": 123}
        client, url = app.app.test_client(), "/api/repositories/92/knowledge"
        headers = {"X-Tortoise": "1"}
        body = {"action": "increase_budget", "sha": self.scope[1], "token_budget": 123456, "cost_budget": 2}
        with (patch.object(app, "session", return_value=identity), patch.object(app, "knowledge", self.k),
              patch.object(app, "ingestion", self.ing), patch.object(app, "ingestion_repository", return_value=self.repo),
              patch.object(app, "github", return_value=({}, {})), patch.object(app.Settings, "load", return_value=CONFIG),
              patch.dict("os.environ", TORTOISE_KB_BUDGET_ADMIN_IDS="321")):
            self.assertEqual(client.post(url, json=body, headers=headers).status_code, 403)
            with patch.dict("os.environ", TORTOISE_KB_BUDGET_ADMIN_IDS="123"):
                self.assertEqual(client.post(url, json=body, headers=headers).status_code, 200)
                after = client.get(url).json
                self.assertEqual((after["summaries"], after["used_tokens"], after["available_tokens"]),
                                 (1, before["used_tokens"], 123456 - before["used_tokens"]))
                self.assertNotEqual(before["plan"], after["plan"])
                self.assertEqual(client.post(url, json=dict(body, cost_budget=0), headers=headers).status_code, 400)
                self.assertEqual(client.post(url, json=dict(body, action="enrich"), headers=headers).status_code, 403)
                self.assertEqual(client.get(url + "?evaluation=1").json["measured_requests"], 1)
        self.provider.return_value.generate.assert_called_once()

    def test_resume_accepts_fresh_estimate_after_removing_token_limit(self):
        self.add_functions(3)
        self.run_job()
        rows = self.k.db.chunks(self.scope, CONFIG)
        with self.ing.catalog.connection() as db:
            self.k.db.summary(db, rows[0], CONFIG, "success", json.dumps(SUMMARY))
        url = "/api/repositories/92/knowledge"
        client = app.app.test_client()
        headers = {"X-Tortoise": "1"}
        with (patch.object(app, "session", return_value={"token": "test"}),
              patch.object(app, "knowledge", self.k), patch.object(app, "ingestion", self.ing),
              patch.object(app, "ingestion_repository", return_value=self.repo),
              patch.object(app, "github", return_value=({}, {})),
              patch.object(app.Settings, "load", return_value=CONFIG),
              patch.dict("os.environ", OPENAI_API_KEY="test")):
            old = client.get(url).json
            self.k.db.increase_limits(self.repo.id, CONFIG, None, 7)
            body = dict(action="enrich", sha=self.scope[1], plan=old["plan"], authorize_openai_source=True)
            stale = client.post(url, headers=headers, json=body)
            self.assertEqual((stale.status_code, stale.json["code"]), (409, "stale_estimate"))
            self.provider.assert_not_called()
            fresh = client.get(url).json
            self.assertIsNone(fresh["token_budget"])
            self.assertEqual((fresh["planned_chunks"], fresh["summaries"]), (2, 1))
            response = client.post(url, headers=headers, json=dict(body, plan=fresh["plan"]))
            self.assertEqual(response.status_code, 202)
            with self.k.lock(self.repo.id).acquire(timeout=10):
                pass
            self.assertEqual(client.get(url).json["summaries"], 3)
            self.assertEqual({r["id"] for c in self.provider.return_value.generate.call_args_list for r in c.args[1]},
                             {r["id"] for r in rows[1:]})

    def test_unlimited_tokens_preserves_dollar_reservations(self):
        self.run_job()
        cfg = replace(CONFIG, token_budget=0, cost_budget=0)
        self.k.db.increase_limits(self.repo.id, cfg, None, 0)
        with self.ing.catalog.connection() as db:
            settings = self.k.db.limits(self.repo.id, cfg, db)
        preview = self.k.preview(self.scope, settings)
        self.assertIsNone(preview["available_tokens"])
        self.assertIn("$", preview["budget_block_reason"])
        row = self.k.db.chunks(self.scope, settings)[0]
        self.assertIsNone(self.k.db.reserve([row], settings))
        self.k.db.increase_limits(self.repo.id, settings, None, 7)
        with self.ing.catalog.connection() as db:
            settings = self.k.db.limits(self.repo.id, cfg, db)
        self.assertEqual(self.run_job("enrich", settings)["summaries"], 1)

    def test_retry_output_cap_is_reserved_for_truncated_singleton(self):
        from backend.knowledge.enrichment import output_allowance
        self.run_job()
        limits = []
        def truncate_once(config, rows, sources):
            limits.append(output_allowance(rows, config))
            reply = self.answer(config, rows, sources)
            if len(limits) == 1:
                reply.status = "incomplete"
                reply.incomplete_details = SimpleNamespace(reason="max_output_tokens")
                reply.output_text = ""
            return reply
        self.provider.return_value.generate.side_effect = truncate_once
        self.assertEqual(self.run_job("enrich")["summaries"], 1)
        self.assertEqual(limits, [CONFIG.output_limit, 2 * CONFIG.output_limit])

    def test_official_sdk_transient_retry_and_structured_output(self):
        statuses = [429, 200]

        def handle(request):
            payload = json.loads(request.content)
            self.assertFalse(payload["store"])
            self.assertTrue(payload["text"]["format"]["strict"])
            schema = payload["text"]["format"]["schema"]
            self.assertEqual(set(schema["required"]), {"results"})
            self.assertEqual(set(schema["$defs"]["ChunkResult"]["required"]), {"chunk_id", "description", "keywords"})
            header = json.loads(payload["input"][0]["content"][1]["text"].splitlines()[0])
            self.assertFalse(schema["additionalProperties"])
            self.assertIn("Original developer comment", payload["input"][0]["content"][1]["text"])
            if statuses.pop(0) == 429:
                return httpx.Response(429, json={"error": {"message": "retry"}})
            return httpx.Response(
                200,
                json={
                    "id": "resp_test",
                    "object": "response",
                    "created_at": 1,
                    "model": CONFIG.model,
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "id": "test",
                            "status": "completed",
                            "content": [
                                {"type": "output_text", "text": json.dumps({"results": [{"chunk_id": header["chunk_id"], **SUMMARY}]}), "annotations": []}
                            ],
                        }
                    ],
                    "usage": {"input_tokens": 15, "output_tokens": 10, "total_tokens": 25},
                },
            )

        provider = Provider.__new__(Provider)
        provider.client = OpenAI(
            api_key="fixture", http_client=httpx.Client(transport=httpx.MockTransport(handle)), max_retries=0
        )
        self.k.provider = lambda: provider
        self.run_job()
        stats = self.run_job("enrich")
        self.assertEqual((stats["summaries"], stats["used_tokens"], stats["attempt_failures"]), (1, 25, 1))
        self.assertEqual(statuses, [])

    def test_generation_reports_unfunded_request_before_queueing(self):
        self.run_job()
        client = app.app.test_client()
        url = "/api/repositories/92/knowledge"
        with (patch.object(app, "session", return_value={"token": "test"}),
              patch.object(app, "knowledge", self.k), patch.object(app, "ingestion", self.ing),
              patch.object(app, "ingestion_repository", return_value=self.repo),
              patch.object(app, "github", return_value=({}, {})), patch.object(self.k, "start") as start):
            for cfg, unit in [(replace(CONFIG, token_budget=246), "246 available"),
                              (replace(CONFIG, cost_budget=0), "$0.000000 available")]:
                with self.subTest(unit=unit), patch.object(app.Settings, "load", return_value=cfg):
                    preview = client.get(url).json
                    self.assertIn(unit, preview["budget_block_reason"])
                    response = client.post(url, headers={"X-Tortoise": "1"}, json={
                        "action": "enrich", "sha": self.scope[1], "plan": preview["plan"],
                        "authorize_openai_source": True,
                    })
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(response.json["error"], preview["budget_block_reason"])
            start.assert_not_called()
            with patch.object(app.Settings, "load", return_value=CONFIG):
                self.assertIsNone(client.get(url).json["budget_block_reason"])

    def test_api_scopes_inspection_and_requires_revision_specific_consent(self):
        stats = self.run_job()
        client = app.app.test_client()
        url = "/api/repositories/92/knowledge"
        self.assertEqual(client.get(url).status_code, 401)
        with (
            patch.object(app, "session", return_value={"token": "test"}),
            patch.object(app, "knowledge", self.k),
            patch.object(app, "ingestion", self.ing),
            patch.object(app, "ingestion_repository", return_value=self.repo),
            patch.object(app, "github", side_effect=app.ApiError("Denied", 403)),
        ):
            self.assertEqual(client.get(url).status_code, 403)
        with (
            patch.object(app, "session", return_value={"token": "test"}),
            patch.object(app, "knowledge", self.k),
            patch.object(app, "ingestion", self.ing),
            patch.object(app, "ingestion_repository", return_value=self.repo),
            patch.object(app, "github", return_value=({}, {})),
            patch.object(app.Settings, "load", return_value=CONFIG),
        ):
            with patch.dict("os.environ", OPENAI_API_KEY=""):
                state = client.get(url).json
                self.assertFalse(state["provider_configured"])
            with patch.dict("os.environ", OPENAI_API_KEY="local-test-key"):
                state = client.get(url).json
                self.assertIs(state["provider_configured"], True)
                self.assertNotIn("local-test-key", str(state))
            self.assertEqual(client.get(url, query_string={"q": "PRICE.PY"}).json["matching_chunks"], 1)
            self.assertEqual(client.get(url, query_string={"q": "unmatched"}).json["items"], [])
            self.assertEqual(client.get(url, query_string={"summarized": "1"}).json["matching_chunks"], 0)
            self.assertEqual(state["chunks"], 1)
            self.assertIn("original", client.get(url, query_string={"chunk": state["items"][0]["id"]}).json)
            body = {"action": "enrich", "sha": self.scope[1], "plan": stats["plan"]}
            self.assertEqual(client.post(url, json=body).status_code, 403)
            headers = {"X-Tortoise": "1"}
            self.assertEqual(client.post(url, json=body, headers=headers).status_code, 403)
            body.update(authorize_openai_source=True, plan="stale")
            self.assertEqual(client.post(url, json=body, headers=headers).status_code, 409)
            self.provider.assert_not_called()
