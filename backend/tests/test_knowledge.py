"""Structural knowledge tests use synthetic Git blobs and a local OpenAI transport."""

import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from openai import OpenAI

from backend import app
from backend.ingestion.service import Ingestion, Repository
from backend.knowledge.enrichment import Provider, Settings
from backend.knowledge.service import Knowledge
from backend.knowledge.structure import analyze, clean
from backend.tests.test_ingestion import fixture_git

SOURCE = b'# Original developer comment\ndef total(amount):\n    """Keep the docstring."""\n    return charge(amount) # add fee\n'
SUMMARY = dict(
    description="Computes the total.",
    purpose=None,
    behavior=["Delegates calculation."],
    inputs=["Amount"],
    outputs=["Computed total"],
    side_effects=[],
    keywords=["total"],
)
CONFIG = Settings(rpm=100000, concurrency=2, retries=1)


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
        self.provider.return_value.generate.return_value = SimpleNamespace(
            status="completed",
            usage=SimpleNamespace(input_tokens=40, output_tokens=20),
            output_text=json.dumps(SUMMARY),
        )
        self.k = Knowledge(self.ing, self.provider)
        self.k.initialize()
        self.addCleanup(self.k.jobs.shutdown)
        client = patch("observability.tracing._client", None)
        client.start()
        self.addCleanup(client.stop)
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
        self.assertIn("Original developer comment", call.call_args.args[2])
        self.assertEqual(self.k.db.chunks(self.scope, CONFIG)[0]["summary_status"], "success")
        (self.origin / "data.csv").write_text("irrelevant change")
        self.sync()
        self.assertEqual(self.run_job()["summaries"], 1)
        self.run_job("enrich")
        call.assert_called_once()
        self.assertEqual(self.k.preview(self.scope, replace(CONFIG, prompt_version="v2"))["summaries"], 0)
        self.assertEqual(self.k.preview(self.scope, replace(CONFIG, model="another"))["summaries"], 0)
        (self.origin / "price.py").write_bytes(b"import tax\n\n" + SOURCE)
        self.sync()
        self.assertEqual(self.run_job()["summaries"], 0)
        self.run_job("enrich")
        (self.origin / "price.py").write_bytes(b"import tax\n\n" + SOURCE.replace(b"add fee", b"updated fee"))
        self.sync()
        self.assertEqual(self.run_job()["summaries"], 1)  # unchanged module import

    def test_budget_authorization_and_indeterminate_attempt_resume(self):
        self.run_job()
        with self.assertRaises(ValueError):
            self.k.start(self.scope, CONFIG, "enrich")
        self.assertEqual(self.run_job("enrich", replace(CONFIG, token_budget=0))["status"], "partial")
        self.provider.return_value.generate.assert_not_called()
        row = self.k.db.chunks(self.scope, CONFIG)[0]
        attempt = self.k.db.reserve(row, CONFIG)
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
        _, bound, output = CONFIG.estimate(row["end_byte"] - row["start_byte"], len(row["context"].encode()))
        cfg = replace(CONFIG, cost_budget=CONFIG.price(bound, output) * 1.2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(lambda _: self.k.db.reserve(row, cfg), range(2)))
        self.assertEqual(sum(attempt is not None for attempt in attempts), 1)
        self.assertLessEqual(self.k.preview(self.scope, cfg)["reserved_cost"], cfg.cost_budget)

    def test_invalid_structured_output_records_usage_and_can_resume(self):
        self.run_job()
        generate = self.provider.return_value.generate
        good = generate.return_value
        generate.return_value = SimpleNamespace(
            status="completed", usage=good.usage, output_text='{"bad":true}'
        )
        failed = self.run_job("enrich")
        self.assertEqual((failed["summary_failures"], failed["used_tokens"]), (1, 60))
        row = self.k.db.chunks(self.scope, CONFIG)[0]
        self.assertEqual(
            self.k.detail(self.scope, CONFIG, row["id"])["attempts"][0]["status"], "invalid_output"
        )
        generate.return_value = good
        self.assertEqual(self.run_job("enrich")["summaries"], 1)
        self.assertEqual(self.run_job("enrich")["used_tokens"], 120)
        self.assertEqual(generate.call_count, 2)

    def test_official_sdk_transient_retry_and_structured_output(self):
        statuses = [429, 200]

        def handle(request):
            payload = json.loads(request.content)
            self.assertFalse(payload["store"])
            self.assertTrue(payload["text"]["format"]["strict"])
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
                                {"type": "output_text", "text": json.dumps(SUMMARY), "annotations": []}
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
            state = client.get(url).json
            self.assertEqual(state["chunks"], 1)
            self.assertIn("original", client.get(url, query_string={"chunk": state["items"][0]["id"]}).json)
            body = {"action": "enrich", "sha": self.scope[1], "plan": stats["plan"]}
            self.assertEqual(client.post(url, json=body).status_code, 403)
            headers = {"X-Tortoise": "1"}
            self.assertEqual(client.post(url, json=body, headers=headers).status_code, 403)
            body.update(authorize_openai_source=True, plan="stale")
            self.assertEqual(client.post(url, json=body, headers=headers).status_code, 409)
            self.provider.assert_not_called()
