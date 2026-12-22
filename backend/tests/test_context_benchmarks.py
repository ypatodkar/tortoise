import gzip
import json
import tempfile
import unittest
from pathlib import Path

from flask import Flask

from backend.retrieval.context_benchmarks import routes


class ContextBenchmarkRouteTests(unittest.TestCase):
    def test_requires_authorization_and_reports_missing_invalid_and_present(self):
        with tempfile.TemporaryDirectory() as d:
            allowed = [False]

            def authorize():
                if not allowed[0]:
                    raise PermissionError

            app = Flask(__name__)
            app.register_error_handler(PermissionError, lambda e: ("denied", 401))
            app.register_blueprint(routes(d, authorize))
            get = lambda: app.test_client().get("/api/benchmarks/context-retrieval")
            path = Path(d) / "report.json"
            path.write_text(json.dumps({"schema": 1}))
            self.assertEqual(get().status_code, 401)
            allowed[0] = True
            self.assertEqual(get().json, {"report": {"schema": 1}})
            path.write_text("{")
            self.assertEqual(get().status_code, 500)
            path.unlink()
            self.assertEqual(get().json, {"report": None})

            one = lambda run, name: app.test_client().get(f"/api/benchmarks/context-retrieval/{run}/{name}")
            folder = Path(d) / "inspect" / "abc"
            folder.mkdir(parents=True)
            (folder / "x__one-1.json.gz").write_bytes(gzip.compress(b'{"id": "x"}'))
            (folder / "bad.json.gz").write_bytes(b"{")
            (Path(d) / "secret.json.gz").write_bytes(gzip.compress(b"{}"))
            self.assertEqual(one("abc", "x__one-1").json, {"instance": {"id": "x"}})
            self.assertEqual(one("abc", "missing").status_code, 404)
            self.assertEqual(one("abc", "bad").status_code, 500)
            for run, name in ((".", "secret"), ("..", "secret"), ("abc", "..%2f..%2fsecret")):
                self.assertEqual(one(run, name).status_code, 404)
            allowed[0] = False
            self.assertEqual(one("abc", "x__one-1").status_code, 401)

    def test_results_are_public_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            app = Flask(__name__)
            app.register_blueprint(routes(d))
            (Path(d) / "report.json").write_text(json.dumps({"schema": 2}))
            self.assertEqual(app.test_client().get("/api/benchmarks/context-retrieval").json, {"report": {"schema": 2}})
