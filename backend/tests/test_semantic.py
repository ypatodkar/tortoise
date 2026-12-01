"""Mock OpenAI at its SDK boundary; exercise real SQLite, tokenizer, budgets and NumPy."""

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import httpx
import numpy as np
from openai import OpenAI
from backend.ingestion.service import Ingestion
from backend.knowledge.service import Knowledge
from backend.knowledge.enrichment import Settings
from backend.retrieval.lexical.service import LexicalService
from backend.retrieval.lexical.storage import Scope
from backend.retrieval.semantic.budget import Budget
from backend.retrieval.semantic.indexer import representation
from backend.retrieval.semantic.provider import Config, Provider, ProviderError, VoyageProvider, count_tokens, validated
from backend.retrieval.semantic.service import SemanticService, ConsentError, Busy
from backend.tests.test_lexical import Source, document


class SemanticTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        ing = Ingestion(root / "ing")
        self.kb = Knowledge(ing)
        self.kb.initialize()
        self.addCleanup(ing.executor.shutdown)
        self.addCleanup(self.kb.jobs.shutdown)
        self.budget = Budget(self.kb)
        settings = patch.object(
            Settings, "load", return_value=Settings(cost_budget=7, token_budget=None)
        )
        settings.start()
        self.addCleanup(settings.stop)
        self.scope = Scope(42, "a" * 40, "strategy", "profile", "minimal")
        self.source = Source(
            [
                document("a", "secret comment\nalpha", cleaned="alpha", symbol="first"),
                document("b", "beta", description="billing", keywords=["invoice"]),
                document("c", "gamma"),
            ]
        )
        self.lex = LexicalService(self.source, root / "lex")
        self.addCleanup(self.lex.executor.shutdown)
        self.provider = Mock()
        self.provider.embed.side_effect = self.answer
        self.factory = Mock(return_value=self.provider)
        self.s = SemanticService(
            self.source, root / "semantic", self.budget, self.lex, self.factory, Mock()
        )
        self.addCleanup(self.s.workers.shutdown)
        self.cfg = replace(Config.load("text-embedding-3-small", dimensions=2), batch_size=2, retries=1)

    @staticmethod
    def answer(cfg, texts, *, input_type="document"):
        entries = [
            NS(index=i, embedding=[0.0, 2.0] if "beta" in t else [3.0, 0.0]) for i, t in enumerate(texts)
        ]
        return NS(
            data=list(reversed(entries)), usage=NS(prompt_tokens=sum(count_tokens(t) for t in texts))
        )

    def build(self, scope=None):
        scope = scope or self.scope
        plan = self.s.preview(scope, self.cfg, "index")
        return self.s.build(scope, self.cfg, plan["plan"], True)

    def run_query(self, q, consent, scope=None):
        scope = scope or self.scope
        plan = self.s.preview(scope, self.cfg, "query", q)
        return self.s.execute_queries(scope, self.cfg, "query", q, 3, plan["plan"], consent)

    def test_representation_and_sdk_transport(self):
        doc = self.source.docs[0]
        inp = representation(doc, doc["cleaned"])
        self.assertEqual(
            set(json.loads(inp)), {"code", "description", "keywords", "symbol", "path", "language"}
        )
        self.assertNotIn("secret comment", inp)
        self.assertEqual(json.loads(inp)["description"], "")

        def respond(req):
            body = json.loads(req.content)
            self.assertEqual(
                (body["input"], body["model"], body["dimensions"]), ([inp, "test"], self.cfg.model, 2)
            )
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"object": "embedding", "index": 1, "embedding": [3, 4]},
                        {"object": "embedding", "index": 0, "embedding": [1, 0]},
                    ],
                    "model": self.cfg.model,
                    "usage": {"prompt_tokens": 5, "total_tokens": 5},
                },
            )

        client = OpenAI(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(respond)))
        self.addCleanup(client.close)
        with (
            patch("backend.retrieval.semantic.provider.OpenAI", return_value=client),
            patch.dict("os.environ", OPENAI_API_KEY="test"),
        ):
            vectors = validated(Provider().embed(self.cfg, [inp, "test"]), 2, 2)
        np.testing.assert_allclose(np.frombuffer(vectors[1], dtype="<f4"), [0.6, 0.8])
        self.assertEqual(len(vectors[0]), 8)

    def test_voyage_build_query_usage_and_legacy_publications(self):
        self.build()
        old_cfg = self.cfg
        self.cfg = Config.load("voyage-code-4", 256)
        self.s.provider_factory = VoyageProvider
        plan = self.s.preview(self.scope, self.cfg, "index")
        self.assertEqual((plan["provider"], plan["cache_misses"]), ("voyage", 3))

        def respond(url, *, headers, json, allow_redirects, timeout):
            self.assertEqual(url, "https://api.voyageai.com/v1/embeddings")
            self.assertEqual(headers["Authorization"], "Bearer synthetic-voyage-key")
            self.assertFalse(allow_redirects)
            self.assertFalse(json["truncation"])
            self.assertEqual((json["model"], json["output_dimension"]), ("voyage-code-4", 256))
            rows = [dict(index=i, embedding=[1.0] * 256) for i in range(len(json["input"]))]
            response = Mock(status_code=200)
            response.json.return_value = dict(model=json["model"], data=rows, usage=dict(total_tokens=17))
            return response

        with (patch.dict("os.environ", VOYAGE_API_KEY="synthetic-voyage-key"),
              patch("backend.retrieval.semantic.provider.requests.post", side_effect=respond) as post):
            self.build()
            self.assertEqual(post.call_args.kwargs["json"]["input_type"], "document")
            query = self.run_query("invoice", True)
            self.assertEqual(post.call_args.kwargs["json"]["input_type"], "query")
            self.assertEqual(query["query_input_tokens"], 17)
            self.assertAlmostEqual(query["query_cost"], 17 * 0.12 / 1_000_000)
            post.reset_mock()
            self.assertTrue(self.run_query("invoice", False)["cache_hit"])
            self.assertEqual(self.build()["requests"], 0)
            post.assert_not_called()
        self.assertEqual(self.s.status(self.scope, old_cfg)["publication"]["chunks"], 3)
        with self.assertRaises(ValueError):
            Config.load("voyage-code-4", 1536)

    def test_voyage_errors_do_not_expose_content(self):
        cfg = Config.load("voyage-code-4", 1024)
        with (patch.dict("os.environ", VOYAGE_API_KEY="secret"),
              patch("backend.retrieval.semantic.provider.requests.post") as post):
            post.return_value = Mock(status_code=429, headers={"retry-after": "5"})
            with self.assertRaises(ProviderError) as caught:
                VoyageProvider().embed(cfg, ["private input"], input_type="query")
            self.assertTrue(caught.exception.retry)
            self.assertEqual(caught.exception.delay, 5)
            post.return_value = Mock(status_code=200)
            post.return_value.json.return_value = {"data": "private input"}
            with self.assertRaises(ProviderError) as caught:
                VoyageProvider().embed(cfg, ["private input"], input_type="query")
            self.assertTrue(caught.exception.uncertain)
            self.assertNotIn("private input", str(caught.exception))

    def test_incremental_cache_ranking_and_snapshot_boundaries(self):
        first = self.build()
        self.assertEqual((first["chunks"], first["requests"]), (3, 2))
        self.assertEqual(self.build()["requests"], 0)
        with self.assertRaises(ConsentError):
            self.run_query("beta", False)
        result = self.run_query("beta", True)
        self.assertEqual(result["results"][0]["chunk_id"], "b")
        self.assertAlmostEqual(result["results"][0]["score"], 1)
        self.assertEqual(self.run_query("beta", False)["query_cost"], 0)
        self.assertTrue(self.run_query("beta", False)["cache_hit"])
        other = replace(self.scope, sha="b" * 40)
        self.assertEqual(self.build(other)["requests"], 0)
        with self.assertRaises(ConsentError):
            self.run_query("beta", False, other)
        self.source.docs[0]["keywords"] = ["new"]
        self.source.docs.pop()
        self.assertEqual(self.build()["cache_misses"], 1)
        self.assertEqual(len(self.run_query("beta", False)["results"]), 2)
        another = replace(self.scope, repo=43)
        self.assertEqual(self.s.preview(another, self.cfg, "index")["cache_hits"], 0)
        self.assertIsNone(self.s.status(self.scope, replace(self.cfg, dimensions=1))["publication"])
        self.s.delete(self.scope, self.cfg)
        self.assertIsNone(self.s.status(self.scope, self.cfg)["publication"])
        self.assertEqual(self.s.status(other, self.cfg)["publication"]["chunks"], 3)
        self.assertGreater(self.s.status(self.scope, self.cfg)["usage"]["index"]["cost"], 0)

    def test_partial_vectors_retried_independently_and_charges_counted(self):
        self.cfg = replace(self.cfg, batch_size=10, retries=0)

        def broken(cfg, texts, *, input_type="document"):
            r = self.answer(cfg, texts)
            r.data.extend([NS(index=0, embedding=[7, 8]), NS(index=6, embedding=[3, 4])])
            r.data[0].embedding = [float("nan")]
            return r

        self.provider.embed.side_effect = broken
        with self.assertRaisesRegex(ValueError, "invalid vectors"):
            self.build()
        state = self.s.status(self.scope, self.cfg)
        self.assertEqual((state["state"], state["done"], state["publication"]), ("failed", 1, None))
        self.assertEqual(state["usage"]["index"]["requests"], 1)
        self.provider.embed.side_effect = self.answer
        self.assertEqual(self.build()["cache_misses"], 2)
        self.assertEqual(len(self.provider.embed.call_args.args[1]), 2)
        self.cfg = replace(self.cfg, retries=1)
        self.source.docs[0]["description"] = "change"
        count = 0

        def transient(cfg, texts, *, input_type="document"):
            nonlocal count
            count += 1
            if count == 1:
                raise ProviderError("test timeout", retry=True, uncertain=True)
            return self.answer(cfg, texts)

        self.provider.embed.side_effect = transient
        self.assertEqual(self.build()["retries"], 1)
        self.assertGreater(self.s.status(self.scope, self.cfg)["usage"]["index"]["reserved"], 0)

    def test_authorization_stale_plan_and_atomic_shared_budget(self):
        plan = self.s.preview(self.scope, self.cfg, "index")
        with self.assertRaises(ConsentError):
            self.s.build(self.scope, self.cfg, plan["plan"], False)
        self.source.docs[0]["description"] = "changed"
        with self.assertRaisesRegex(ValueError, "estimate has changed"):
            self.s.build(self.scope, self.cfg, plan["plan"], True)
        self.factory.assert_not_called()
        with patch.object(Settings, "load", return_value=Settings(cost_budget=0.5, token_budget=None)):
            barrier = Barrier(2)

            def reserve(i):
                barrier.wait()
                try:
                    return self.budget.reserve(42, "test", "index", 10, 0.4)
                except ValueError:
                    return None

            with ThreadPoolExecutor(2) as pool:
                ids = list(pool.map(reserve, range(2)))
            self.assertEqual(sum(x is not None for x in ids), 1)
            self.assertAlmostEqual(self.budget.remaining(42)["available_cost"], 0.1)
            self.assertAlmostEqual(
                self.kb.db.preview(
                    (42, self.scope.sha, self.scope.strategy),
                    Settings(cost_budget=0.5, token_budget=None),
                )["reserved_cost"],
                0.4,
            )
        with self.s.storage.lock(42), self.assertRaises(Busy):
            self.build()

    def test_concurrent_batches_and_benchmark_comparison(self):
        self.cfg = replace(self.cfg, batch_size=1, concurrency=2)
        barrier = Barrier(2)

        def concurrent(cfg, texts, *, input_type="document"):
            if any(x in texts[0] for x in ('"code":"alpha"', '"code":"beta"')):
                barrier.wait(timeout=3)
            return self.answer(cfg, texts)

        self.provider.embed.side_effect = concurrent
        self.build()
        self.provider.embed.side_effect = self.answer
        self.lex.maintain(self.scope, "build")
        self.lex.save_benchmark(self.scope, "beta", [dict(path="b.py", label=2)])
        p = self.s.preview(self.scope, self.cfg, "evaluation")
        with self.assertRaises(ConsentError):
            self.s.execute_queries(self.scope, self.cfg, "evaluation", None, 2, p["plan"], False)
        data = self.s.execute_queries(self.scope, self.cfg, "evaluation", None, 2, p["plan"], True)
        for result in data["methods"].values():
            self.assertEqual((result["mrr"], result["precision"], result["recall"]), (1, 0.5, 1))
            self.assertGreater(result["storage_bytes"], 0)
        self.assertGreater(data["methods"]["Semantic"]["query_cost"], 0)
        self.assertEqual(self.s.preview(self.scope, self.cfg, "evaluation")["requests"], 0)

    def test_web_routes_recheck_repository_permission_and_require_reviewed_consent(self):
        from backend import app
        from backend.retrieval.semantic.routes import routes
        from flask import Flask

        client = app.app.test_client()
        url = "/api/repositories/42/semantic?sha=" + self.scope.sha
        with patch.object(app, "session", return_value={}):
            self.assertEqual(client.get(url).status_code, 401)
        with patch.object(app, "session", return_value={"token": "test"}):
            self.assertEqual(client.post(url, json={"action": "build"}).status_code, 403)
        fixture = Flask(__name__)
        fixture.register_blueprint(
            routes(
                self.s,
                lambda repo: (
                    {},
                    self.scope.sha,
                    NS(
                        strategy="strategy",
                        profile="profile",
                        context_key="minimal",
                        repository_name="synthetic/project",
                    ),
                ),
            )
        )
        browser = fixture.test_client()
        voyage_url = url + "&model=voyage-code-4&dimensions=256"
        voyage = browser.post(voyage_url, json={"action": "preview"}).json
        self.assertEqual(browser.post(voyage_url, json={
            "action": "build", "plan": voyage["plan"], "authorize_openai": True,
        }).status_code, 403)
        self.factory.assert_not_called()
        url += "&model=text-embedding-3-small&dimensions=2"
        preview = browser.post(url, json={"action": "preview"}).json
        self.assertEqual(
            browser.post(url, json={"action": "build", "plan": preview["plan"]}).status_code, 403
        )
        self.factory.assert_not_called()
        self.assertEqual(
            browser.post(
                url, json={"action": "build", "plan": preview["plan"], "authorize_openai": True}
            ).status_code,
            202,
        )
        self.s.workers.shutdown()
        self.assertEqual(browser.get(url).json["publication"]["chunks"], 3)
        self.assertEqual(
            browser.post(url, json={"action": "search", "query": "private", "plan": ""}).status_code, 403
        )
        self.assertEqual(browser.post(url, json={"action": "delete"}).status_code, 200)

    def test_stale_refresh_preserves_last_publication_and_retry_reuses_checkpoints(self):
        self.build()
        self.source.docs[0]["description"] = "addition"
        self.provider.embed.side_effect = ProviderError("Mocked authorization failure.")
        with self.assertRaises(ProviderError):
            self.build()
        self.assertEqual(self.s.status(self.scope, self.cfg)["publication"]["chunks"], 3)
        self.assertEqual(self.s.preview(self.scope, self.cfg, "index")["cache_misses"], 1)
        key = self.s.storage.key(self.scope, self.cfg)
        self.s.storage.job(self.scope.repo, key, "indexing", 2, 3)
        self.assertEqual(self.s.status(self.scope, self.cfg)["state"], "interrupted")
        self.provider.embed.side_effect = self.answer
        self.assertEqual(self.build()["cache_hits"], 2)

    def test_provider_rate_window_is_shared_across_process_instances(self):
        from backend.retrieval.semantic.provider import RateGate

        self.s.storage.status(42, "unused")
        a = RateGate(self.s.storage.root / "rate.sqlite3")
        b = RateGate(a.path)
        cfg = replace(self.cfg, rpm=2, tpm=20)
        with patch("backend.retrieval.semantic.provider.time.time", return_value=100):
            self.assertEqual(a._slot(cfg, 16), 0)
            self.assertEqual(b._slot(cfg, 5), 60)
            self.assertEqual(b._slot(cfg, 3), 0)
            self.assertEqual(a._slot(cfg, 1), 60)
            b.defer(90)
        with patch("backend.retrieval.semantic.provider.time.time", return_value=165):
            self.assertEqual(a._slot(cfg, 20), 25)
        with patch("backend.retrieval.semantic.provider.time.time", return_value=191):
            self.assertEqual(b._slot(cfg, 20), 0)
