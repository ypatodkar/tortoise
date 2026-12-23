import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from context_retrieval.candidates import Candidate
from context_retrieval.config import Config
from context_retrieval.jev import RUBRIC, JevError, JevScorer
from context_retrieval.scorers import build
from context_retrieval.store import BudgetExceeded, JevCache

SECRET_GOLD = "GOLD-ANNOTATION"


class Server:
    """Speaks the documented /v1/systemone contract over real HTTP."""

    def __init__(self):
        self.bodies, self.script, self.max_questions = [], [], 999
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.bodies.append((dict(self.headers), body))
                status, reply, headers = 200, None, {}
                if outer.script:
                    status, reply, headers = outer.script.pop(0)
                elif len(body["questions"]) > outer.max_questions:
                    status, reply = 400, {"detail": "max_tokens_exceeded"}
                if status == 200 and reply is None:
                    answers = {}
                    for name, q in body["questions"].items():
                        n = int(q["instructions"]["candidate"]["source_code"].split()[-1])
                        answers[name] = {"type": "score", "score": n % 5, "confidence": 0.9, "legend": {},
                                         "probabilities": {str(n % 5): 1.0}}
                    reply = {"model": body["model"], "answers": answers, "usage": {"input_tokens": 1000, "output_tokens": 9}}
                data = json.dumps(reply).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1/systemone"

    def close(self):
        self.http.shutdown()
        self.http.server_close()


def candidates(n):
    return [Candidate(f"f{i}.py", 1, 5, "function", f"fn{i}", 10, f"body {i}", False,
                      {"ego": 1 / (i + 1), "ppr": 1 / (i + 1), "bm25": 1 / (i + 1)}) for i in range(n)]


class Jev(unittest.TestCase):
    def setUp(self):
        self.server, self.temp = Server(), tempfile.TemporaryDirectory()
        self.cache = JevCache(Path(self.temp.name) / "cache.sqlite3")
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.cache.close)
        self.addCleanup(self.server.close)

    def scorer(self, **kw):
        kw = {"jev_requests_per_second": 1000, "jev_tokens_per_second": 1e9, "jev_questions_per_request": 4} | kw
        kw.setdefault("strategies", ("ego", "ppr", "bm25", "diffctx", "rrf", "hybrid", "jev"))
        self.config = Config(jev_endpoint=self.server.url, **kw)
        return JevScorer(self.config, self.cache, "test-key")

    def test_request_contract_and_no_gold(self):
        self.scorer().score("the diff", candidates(5))
        self.assertEqual(sorted(len(b["questions"]) for _, b in self.server.bodies), [1, 4])
        headers, body = self.server.bodies[0]
        self.assertEqual(headers["Authorization"], "Bearer test-key")
        self.assertEqual(set(body), {"model", "state", "questions"})
        self.assertEqual(body["state"], {"diff": "the diff"})
        q = body["questions"]["c0"]
        self.assertEqual((q["type"], q["criteria"], len(RUBRIC)), ("score", RUBRIC, 5))
        self.assertEqual(set(q["instructions"]["candidate"]), {"file_path", "symbol", "fragment_type", "source_code"})

    def test_resume_buys_nothing_twice(self):
        first = self.scorer().score("d", candidates(9))
        sent, spent = len(self.server.bodies), self.cache.spent()
        self.assertEqual(self.scorer().score("d", candidates(9)), first)
        self.assertEqual((len(self.server.bodies), self.cache.spent()), (sent, spent))
        self.scorer().score("d", candidates(10))
        self.assertEqual(len(self.server.bodies), sent + 1)
        self.scorer().score("other diff", candidates(1))
        self.assertEqual(len(self.server.bodies), sent + 2)
        self.assertAlmostEqual(sum(v["tokens"] for v in first.values()), 1000 * sent)

    def test_retry_then_success_only_bills_success(self):
        self.server.script = [(429, {}, {"retry-after": "0.05"}), (529, {}, {"retry-after": "0.05"})]
        self.assertEqual(len(self.scorer().score("d", candidates(2))), 2)
        self.assertEqual(self.cache.usage()["unsuccessful"], 2)
        self.assertAlmostEqual(self.cache.spent(), 1000 * 0.042 / 1e6)

    def test_permanent_errors_do_not_retry(self):
        self.server.script = [(401, {"detail": "bad key"}, {})]
        with self.assertRaisesRegex(JevError, "401"):
            self.scorer().score("d", candidates(1))
        self.assertEqual(len(self.server.bodies), 1)

    def test_oversized_request_is_split(self):
        self.server.max_questions = 1
        self.assertEqual(len(self.scorer().score("d", candidates(4))), 4)

    def test_spending_limit_stops_before_sending_and_resumes(self):
        with self.assertRaises(BudgetExceeded):
            self.scorer(jev_cost_limit_usd=0).score("d", candidates(8))
        self.assertEqual(self.server.bodies, [])
        with self.assertRaises(BudgetExceeded):
            self.scorer(jev_cost_limit_usd=1.2e-4, jev_concurrency=1).score("d" * 3000, candidates(12))
        partial = len(self.server.bodies)
        self.assertGreater(partial, 0)
        self.assertLessEqual(self.cache.spent(), 1.2e-4)
        self.scorer().score("d" * 3000, candidates(12))
        self.assertEqual(len(self.server.bodies), 3)

    def test_strategies_share_scores_and_rank(self):
        jev = self.scorer(hybrid_shortlists=(3,))
        items = candidates(6)
        timings = {n: {"graph_build_ms": 1, "rank_ms": 1} for n in ("ego", "ppr", "bm25")}
        ranks = {s.name: s.rank("d", items, timings) for s in build(self.config, jev)}
        self.assertEqual(set(ranks), {"ego", "ppr", "bm25", "rrf", "jev", "hybrid@3"})
        self.assertEqual([c.symbol for c, _ in ranks["jev"].ranked][0], "fn4")
        self.assertEqual([c.symbol for c, _ in ranks["hybrid@3"].ranked], ["fn2", "fn1", "fn0", "fn3", "fn4", "fn5"])
        self.assertLess(ranks["hybrid@3"].tokens, ranks["jev"].tokens)
        # Usage is attributed per answer, so a cached shortlist still reports its own cost.
        api = ranks["hybrid@3"].detail["api"]
        self.assertEqual((api["questions"], api["fresh_questions"]), (3, 3))  # the hybrid runs first
        self.assertEqual(ranks["jev"].detail["api"]["fresh_questions"], 3)  # full Jev sends only the rest
        self.assertEqual(set(ranks["hybrid@3"].detail["phases"]), {"graph_build", "rank", "fusion", "jev_api"})
        self.assertEqual(len(self.server.bodies), 2)  # the hybrid reused Jev's answers
        self.assertEqual({s.name for s in build(self.config)}, {"ego", "ppr", "bm25", "rrf"})
