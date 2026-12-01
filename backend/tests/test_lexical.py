"""FTS and lifecycle integration tests with authored synthetic source locations."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from backend.retrieval.lexical.evaluation import metrics
from backend.retrieval.lexical.service import Busy, LexicalService, NotReady
from backend.retrieval.lexical.storage import Scope
from backend.retrieval.lexical.tokenizer import words


def document(ident, text, *, symbol="work", description="", keywords=(), path=None, cleaned=None):
    return dict(
        chunk_id=ident,
        path=path or ident + ".py",
        original=text,
        cleaned=text if cleaned is None else cleaned,
        symbol=symbol,
        content_hash=text,
        identifiers=[symbol],
        file_key=ident,
        blob=ident,
        start_byte=0,
        end_byte=len(text.encode()),
        start_line=1,
        end_line=5,
        language="Python",
        kind="function",
        description=description,
        keywords=list(keywords),
    )


class Source:
    def __init__(self, docs):
        self.docs = docs
        self.reads = 0

    def manifest(self, scope):
        return [{k: v for k, v in d.items() if k not in ("original", "cleaned")} for d in self.docs]

    def reader(self, scope):
        def read(doc):
            self.reads += 1
            return next(
                (d["original"], d["cleaned"]) for d in self.docs if d["chunk_id"] == doc["chunk_id"]
            )

        return read


class LexicalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scope = Scope(23, "a" * 40, "strategy", "profile", "minimal")
        self.source = Source(
            [
                document(
                    "account",
                    "createAccountStore validate_user_token createAccountApi.db # ancient",
                    cleaned="createAccountStore validate_user_token createAccountApi.db",
                    description="durable ledger",
                    symbol="createAccountStore",
                    keywords=["billing"],
                ),
                document("other", "create account store and validate user token", symbol="other"),
            ]
        )
        self.s = LexicalService(self.source, Path(tmp.name))
        self.addCleanup(self.s.executor.shutdown)

    def search(self, query, config="D", **kw):
        return self.s.search(self.scope, query, configurations=[config], **kw)[0]["results"]

    def test_tokens_exact_identifiers_and_safe_queries(self):
        self.assertEqual(
            list(words("createAccountStore")), ["createAccountStore", "create", "Account", "Store"]
        )
        self.assertEqual(
            list(words("validate_user_token")), ["validate_user_token", "validate", "user", "token"]
        )
        self.assertIn("db", list(words("createAccountApi.db")))
        self.assertIn("HTTP", list(words("HTTPServer")))
        self.s.maintain(self.scope, "build")
        for tok in ("standard", "code"):
            for q in ("validate_user_token", "createAccountApi.db", "createAccountStore"):
                self.assertEqual(
                    [r["chunk_id"] for r in self.search(q, "A", exact=True, tokenizer=tok)], ["account"]
                )
        self.assertEqual(self.search('""" ()* /-'), [])
        self.search('NEAR(foo) OR path:*) " --')
        with self.assertRaises(ValueError):
            self.search("x", k=-1)
        with self.assertRaises(ValueError):
            self.search("x", weights={"path": float("nan")})

    def test_exact_event_literal_verifies_punctuation_and_boundaries(self):
        self.source.docs = [
            document("literal", 'emit("worker-ready")'),
            document("parts", 'emit("worker ready")'),
            document("prefix", 'emit("myworker-readyNext")'),
        ]
        self.s.maintain(self.scope, "build")
        for tokenizer in ("code", "standard"):
            results = self.search("worker-ready", "A", exact=True, tokenizer=tokenizer)
            self.assertEqual([r["chunk_id"] for r in results], ["literal"])

    def test_independent_fields_corpora_weights_and_ranking(self):
        self.s.maintain(self.scope, "build")
        self.assertEqual(self.search("ancient", "B"), [])
        self.assertEqual(len(self.search("ancient", "A")), 1)
        self.assertEqual(len(self.search("billing", "C")), 1)
        self.assertFalse(self.search("billing", "A"))
        self.assertEqual(self.s.status(self.scope)["publication"]["corpus_counts"]["C"], 1)
        self.source.docs = [
            document("one", "needle", symbol="alpha"),
            document("two", "alpha", symbol="needle"),
        ]
        self.s.maintain(self.scope, "refresh")
        self.assertEqual(
            self.search("needle", weights={"symbol": 20, "identifiers": 0, "cleaned": 1})[0]["chunk_id"],
            "two",
        )
        self.assertEqual(
            self.search("needle", weights={"symbol": 1, "identifiers": 0, "cleaned": 20})[0]["chunk_id"],
            "one",
        )
        baseline = self.search("needle", "B")[0]["score"]
        self.source.docs[0]["description"] = "needle " * 50
        self.s.maintain(self.scope, "refresh")
        self.assertEqual(self.search("needle", "B")[0]["score"], baseline)
        self.assertEqual(self.search("one.py", "Full", exact=True)[0]["path"], "one.py")

    def test_incremental_changes_noop_delete_and_recovery(self):
        self.s.maintain(self.scope, "build")
        self.source.reads = 0
        self.assertEqual(self.s.maintain(self.scope, "refresh")["unchanged"], 2)
        self.assertEqual(self.source.reads, 0)
        self.source.docs.pop()
        self.source.docs[0]["description"] = "reconciles invoices"
        self.source.docs.append(document("new", "delivered"))
        stats = self.s.maintain(self.scope, "refresh")
        self.assertEqual((stats["added"], stats["modified"], stats["deleted"]), (1, 1, 1))
        self.assertEqual(self.search("durable", "C"), [])
        self.assertEqual(self.search("invoices", "C")[0]["chunk_id"], "account")
        self.assertEqual(self.search("other", "D"), [])
        self.source.docs[0]["description"] = "fault"
        with (
            patch.object(self.source, "reader", return_value=lambda _: 1 / 0),
            self.assertRaises(ZeroDivisionError),
        ):
            self.s.maintain(self.scope, "rebuild")
        self.assertEqual(self.s.status(self.scope)["state"], "failed")
        self.assertTrue(self.search("invoices", "C"))
        self.s.storage.job(self.scope, "building")
        with self.s.lock(self.scope), self.assertRaises(Busy):
            self.s.maintain(self.scope, "refresh")
        self.assertEqual(self.s.status(self.scope)["state"], "interrupted")
        self.assertTrue(self.s.maintain(self.scope, "refresh")["modified"])
        self.s.save_benchmark(self.scope, "query", [dict(path="account.py", label=2)])
        self.s.maintain(self.scope, "delete")
        with self.assertRaises(NotReady):
            self.search("fault")
        self.assertEqual(len(self.s.benchmarks(self.scope)), 1)
        self.s.maintain(self.scope, "rebuild")
        self.assertEqual(len(self.search("fault", "C")), 1)

    def test_scope_isolation_including_ranking_statistics(self):
        self.s.maintain(self.scope, "build")
        before = self.search("ledger", "C")[0]
        docs = self.source.docs[:]
        for other in (
            replace(self.scope, repo=24),
            replace(self.scope, sha="b" * 40),
            replace(self.scope, profile="v2"),
            replace(self.scope, strategy="another"),
            replace(self.scope, selection="ctx"),
        ):
            with self.assertRaises(NotReady):
                self.s.search(other, "ledger")
            self.source.docs = [document("test", "other", description="ledger ledger unrelated")]
            self.s.maintain(other, "build")
            self.assertEqual(
                self.s.search(other, "ledger", configurations=["C"])[0]["results"][0]["chunk_id"], "test"
            )
            self.source.docs = docs[:]
            self.assertEqual(self.search("ledger", "C")[0], before)

    def test_location_metrics_overlapping_hits_and_persistence(self):
        targets = [
            dict(path="f", start_line=1, end_line=3, label=3),
            dict(path="f", symbol="another", label=1),
        ]
        hits = [
            dict(path="miss", symbol="x", start_line=1, end_line=2),
            dict(path="f", symbol="x", start_line=1, end_line=3),
            dict(path="f", symbol="another", start_line=2, end_line=4),
            dict(path="f", symbol="another", start_line=5, end_line=7),
        ]
        self.assertEqual(metrics(hits, targets, 3), dict(precision=1 / 3, recall=0.5, mrr=0.5))
        self.assertEqual(metrics(hits, targets, 4), dict(precision=0.5, recall=1, mrr=0.5))
        self.s.maintain(self.scope, "build")
        self.assertEqual(self.s.benchmarks(self.scope), [])
        self.s.save_benchmark(
            self.scope, "billing", [dict(path="account.py", symbol="createAccountStore", label=3)]
        )
        with self.assertRaises(ValueError):
            self.s.save_benchmark(self.scope, "missing", [dict(path="account.py")])
        self.assertEqual(self.s.benchmarks(replace(self.scope, repo=2)), [])
        got = self.s.evaluate(self.scope, k=2)
        self.assertEqual(set(got), set("ABCD"))
        self.assertEqual(got["C"]["recall"], 1)
        self.assertEqual(got["A"]["mrr"], 0)
        self.assertGreaterEqual(got["C"]["latency_ms"], 0)


class LexicalAccessTests(unittest.TestCase):
    def test_access_requires_session_origin_and_permission_for_requested_commit(self):
        from types import SimpleNamespace
        from backend import app

        client = app.app.test_client()
        historical = "b" * 40
        url = f"/api/repositories/23/lexical?sha={historical}"
        headers = {"X-Tortoise": "1"}
        with patch.object(app, "session", return_value={}):
            self.assertEqual(client.get(url).status_code, 401)
        with (
            patch.object(app, "session", return_value={"token": "local-test"}),
            patch.object(app.ingestion, "status", return_value={"commit_sha": "a" * 40}),
            patch.object(
                app,
                "ingestion_repository",
                return_value=SimpleNamespace(name="test/fixture", description=""),
            ),
            patch.object(app, "github") as grant,
            patch.object(app.lexical, "search", return_value=[]) as search,
        ):
            body = {"action": "search", "query": "words"}
            self.assertEqual(client.post(url, json=body).status_code, 403)
            self.assertEqual(
                client.post(
                    url, json=body, headers={**headers, "Origin": "https://example.net"}
                ).status_code,
                403,
            )
            grant.assert_not_called()
            self.assertEqual(client.post(url, json=body, headers=headers).status_code, 200)
            grant.assert_called_once_with(f"/repos/test/fixture/git/commits/{historical}", "local-test")
            self.assertEqual(search.call_args.args[0].sha, historical)
            grant.side_effect = app.ApiError("Access denied.", 403)
            self.assertEqual(client.post(url, json=body, headers=headers).status_code, 403)
            search.assert_called_once()
