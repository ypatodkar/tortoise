import json
import math
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from context_retrieval import local_judge
from context_retrieval.config import Config, load
from context_retrieval.jev import JevError
from context_retrieval.local_judge import LocalJudge, read_answer
from context_retrieval.scorers import build
from context_retrieval.store import JevCache
from tests.test_jev import SECRET_GOLD, candidates


class Llama:
    """Speaks the part of llama-server's OpenAI-compatible API the local judge uses. The answer's digit
    is the candidate's number mod 5, with 80% of the probability; the rest goes to the next digit."""

    def __init__(self, alias="tiny"):
        self.alias, self.bodies, self.script, self.last_prefix = alias, [], [], None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, status, value):
                data = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.reply(200, {"object": "list", "data": [{"id": outer.alias}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.bodies.append(body)
                if outer.script:
                    return self.reply(*outer.script.pop(0))
                user = body["messages"][1]["content"]
                prefix, code = user.split("<candidate>")[0], user.split("<code>\n")[1].split("\n</code>")[0]
                n = int(code.split()[-1]) % 5 if code.split()[-1].isdigit() else 4
                top = [{"token": str(n), "logprob": math.log(0.8)}, {"token": str((n + 1) % 5), "logprob": math.log(0.15)},
                       {"token": "The", "logprob": math.log(0.05)}]
                size = len(user) // 3
                computed = size if prefix != outer.last_prefix else len(user.split("<candidate>")[1]) // 3
                outer.last_prefix = prefix
                self.reply(200, {"choices": [{"message": {"content": str(n)},
                                              "logprobs": {"content": [{"token": str(n), "top_logprobs": top}]}}],
                                 "usage": {"prompt_tokens": size}, "timings": {"prompt_n": computed}})

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1/chat/completions"

    def close(self):
        self.http.shutdown()
        self.http.server_close()


LOCAL = {"judge": "local", "jev_model": "local:tiny", "jev_price_per_mtok": 0, "jev_cost_limit_usd": 0,
         "jev_retries": 1, "jev_concurrency": 1, "strategies": ("ppr", "hybrid", "ppr_jev", "ppr_jev_cut"), "hybrid_shortlists": (4,),
         "cut_thresholds": (1.0,), "cut_protect": (0,)}


class LocalJudgeTest(unittest.TestCase):
    def setUp(self):
        self.server, self.temp = Llama(), tempfile.TemporaryDirectory()
        self.cache = JevCache(Path(self.temp.name) / "cache.sqlite3")
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.cache.close)
        self.addCleanup(self.server.close)

    def judge(self, **kw):
        self.config = Config(**(LOCAL | {"jev_endpoint": self.server.url} | kw))
        return LocalJudge(self.config, self.cache)

    def test_reads_expected_value_from_digit_probabilities(self):
        top = [{"token": "3", "logprob": math.log(0.6)}, {"token": " 2", "logprob": math.log(0.2)},
               {"token": "x", "logprob": math.log(0.2)}]
        score, confidence, probs, mass = read_answer({"choices": [{"logprobs": {"content": [{"top_logprobs": top}]}}]})
        self.assertAlmostEqual(score, (3 * 0.6 + 2 * 0.2) / 0.8)
        self.assertAlmostEqual(confidence, 0.75)
        self.assertAlmostEqual(mass, 0.8)
        self.assertAlmostEqual(sum(probs.values()), 1)
        # No logprobs: the generated digit counts as certain.
        self.assertEqual(read_answer({"choices": [{"message": {"content": "2"}}]})[:3][0], 2.0)
        with self.assertRaises(ValueError):
            read_answer({"choices": [{"message": {"content": "Sure"}}]})

    def test_one_request_per_question_shared_prefix_and_cache(self):
        picks = candidates(6)
        answers = self.judge().score("the diff", picks)
        self.assertEqual(len(self.server.bodies), 6)
        self.assertEqual({k: round(v["score"], 2) for k, v in answers.items()},
                         {c.id: round((0.8 * (i % 5) + 0.15 * ((i + 1) % 5)) / 0.95, 2) for i, c in enumerate(picks)})
        body = self.server.bodies[0]
        self.assertEqual((body["max_tokens"], body["temperature"], body["logprobs"], body["model"]), (1, 0, True, "tiny"))
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        prefixes = {b["messages"][1]["content"].split("<candidate>")[0] for b in self.server.bodies}
        self.assertEqual(len(prefixes), 1)  # everything before the candidate is shared
        self.assertEqual(len({json.dumps(b["messages"][0]) for b in self.server.bodies}), 1)
        self.assertNotIn(SECRET_GOLD, json.dumps(self.server.bodies))
        a = answers[picks[1].id]
        self.assertEqual((a["model"], a["reduced"]), ("local:tiny", False))
        self.assertLess(a["evaluated_tokens"], a["tokens"])  # the fake server reused the diff
        # Asked again: everything comes from the cache.
        self.assertEqual(self.judge().score("the diff", picks), answers)
        self.assertEqual(len(self.server.bodies), 6)
        self.assertEqual(self.cache.spent(), 0)

    def test_keys_differ_from_jev_and_between_models(self):
        from context_retrieval.jev import JevScorer
        pick = candidates(1)
        local = self.judge().plan("d", pick)[2][pick[0].id]
        other = self.judge(jev_model="local:other").plan("d", pick)[2][pick[0].id]
        jev = JevScorer(Config(), self.cache, "k").plan("d", pick)[2][pick[0].id]
        self.assertEqual(len({local, other, jev}), 3)

    def test_wrong_model_is_refused_before_anything_is_stored(self):
        with self.assertRaisesRegex(JevError, "--alias other"):
            self.judge(jev_model="local:other").score("the diff", candidates(2))
        self.assertEqual(self.server.bodies, [])
        self.assertEqual(self.cache.usage()["requests"], 0)

    def test_prompt_too_long_is_retried_once_shorter(self):
        self.server.script.append((400, {"error": {"message": "the request exceeds the available context size"}}))
        answers = self.judge().score("x" * 100_000, candidates(1))
        self.assertTrue(next(iter(answers.values()))["reduced"])
        self.assertLess(len(json.dumps(self.server.bodies[1])), len(json.dumps(self.server.bodies[0])))

    def test_server_errors_raise_after_retries_and_keep_earlier_answers(self):
        judge = self.judge()
        judge.score("the diff", candidates(2))
        self.server.script += [(503, {}), (503, {})]
        with self.assertRaises(JevError):
            judge.score("the diff", candidates(3))
        self.assertEqual(len(self.cache.get([judge.plan("the diff", candidates(3))[2][c.id]
                                              for c in candidates(2)])), 2)

    def test_strategies_run_free_even_with_jev_spending_in_the_cache(self):
        row = self.cache.reserve("jev-1.16.0", 1, 1000, 2.5, 10)
        self.cache.settle(row, "ok", 1000, 2.5, 1)
        judge = self.judge()
        picks = candidates(6)
        runs = {s.name: s.rank("the diff", picks, {"ppr": {"graph_build_ms": 1, "rank_ms": 1},
                                                    "ego": {"graph_build_ms": 1, "rank_ms": 1},
                                                    "bm25": {"graph_build_ms": 1, "rank_ms": 1}})
                for s in build(self.config, judge)}
        self.assertEqual(set(runs), {"ppr", "hybrid@4", "ppr_jev", "ppr_jev_cut@1"})
        self.assertEqual(runs["ppr_jev"].cost_usd, 0)
        self.assertEqual(len(self.server.bodies), 4)  # the shortlist, asked once for all three
        self.assertAlmostEqual(self.cache.spent(), 2.5)

    def test_export_then_import_rebuilds_rankings_without_the_model(self):
        picks = candidates(3)
        answers = self.judge().score("the diff", picks)
        path = Path(self.temp.name) / "answers.jsonl.gz"
        self.assertEqual(local_judge.export(self.cache, "local:tiny", path), 3)
        other = JevCache(Path(self.temp.name) / "other.sqlite3")
        self.addCleanup(other.close)
        self.assertEqual(local_judge.load_answers(other, path), 3)
        self.server.close()
        self.assertEqual(LocalJudge(self.config, other).score("the diff", picks), answers)

    def test_check_passes_against_a_working_server(self):
        logs = []
        self.judge()
        # The fake server scores a fragment whose last word is not a number 4, so "f3" (ends "* 3") is 3
        # and "colour" (ends "'blue'") is 4: the check must flag that the changed code did not win.
        self.assertFalse(local_judge.check(self.config, logs.append))
        self.assertTrue(any("did not score above" in x for x in logs))
        self.assertFalse(any("prompt caching is off" in x for x in logs))

    def test_config(self):
        base = Config(strategies=("ppr", "hybrid", "ppr_jev"))
        local = Config(**(LOCAL | {"strategies": ("ppr", "hybrid", "ppr_jev")}))
        self.assertNotEqual(base.fingerprint(), local.fingerprint())
        self.assertNotEqual(local.fingerprint(), Config(**(LOCAL | {"strategies": ("ppr", "hybrid", "ppr_jev"),
                                                                    "jev_model": "local:b"})).fingerprint())
        for bad in ({"jev_model": "jev-1.16.0"}, {"jev_model": "local:CHOOSE"}, {"jev_price_per_mtok": 0.04},
                    {"judge": "other"}, {"strategies": ("ppr_jev_title",), "pr_metadata_sha256": "x"}):
            with self.assertRaises(ValueError):
                Config(**(LOCAL | bad))
        with self.assertRaises(ValueError):
            Config(jev_model="local:tiny")
        # The Jev runs the local runs are compared with keep their fingerprints.
        root = Path(__file__).resolve().parent.parent / "configs"
        self.assertEqual(load(root / "cut-tune.toml").fingerprint(), "94e6f022669b6fb7")
        self.assertEqual(load(root / "cut-confirm.toml").fingerprint(), "a4f8681da8af1e7b")
        bake, tune = (load(root / f"local-{n}.toml", jev_model="local:m") for n in ("bakeoff", "tune"))
        self.assertEqual(bake.fingerprint(), tune.fingerprint())
        self.assertTrue(set(bake.ids) < set(tune.ids))


if __name__ == "__main__":
    unittest.main()
