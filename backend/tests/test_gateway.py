import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend import app
from backend.gateway import process_next

SECRET = "test-only"
BASE = "a" * 40
HEAD = "b" * 40


def event(action="opened", head=HEAD):
    return {"action": action, "installation": {"id": 31}, "repository": {"id": 42}, "number": 7,
            "pull_request": {"base": {"sha": BASE}, "head": {"sha": head}}}


class GatewayTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "queue.sqlite3"
        config = patch.dict(app.app.config, QUEUE_DB=self.path, GITHUB_WEBHOOK_SECRET=SECRET)
        config.start()
        self.addCleanup(config.stop)

    def post(self, payload, *, kind="pull_request", delivery=None, key=SECRET):
        body = json.dumps(payload).encode()
        signature = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
        return app.app.test_client().post("/webhooks/github", data=body, content_type="application/json",
            headers={"X-GitHub-Event": kind, "X-GitHub-Delivery": delivery or str(uuid4()),
                     "X-Hub-Signature-256": "sha256=" + signature})

    def test_rejection_and_event_selection(self):
        self.assertEqual(self.post(event(), key="wrong").status_code, 403)
        self.assertEqual(self.post(event(), delivery="bad").status_code, 400)
        self.assertEqual(self.post(event(head="invalid")).status_code, 400)
        self.assertEqual(self.post({"action": "opened"}).status_code, 400)
        self.assertEqual(self.post({"zen": "hello"}, kind="ping").json["status"], "pong")
        self.assertEqual(self.post(event("closed")).json["status"], "ignored")
        for kind in ("push", "issue_comment", "pull_request_review", "pull_request_review_comment"):
            self.assertEqual(self.post({}, kind=kind).json["status"], "ignored")
        with patch.dict(app.app.config, GITHUB_WEBHOOK_SECRET=None):
            self.assertEqual(self.post(event()).status_code, 503)
        self.assertFalse(self.path.exists())

    def test_concurrent_redelivery_and_distinct_commits(self):
        delivery = str(uuid4())
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: self.post(event(), delivery=delivery).status_code, range(8)))
        self.assertEqual(sorted(responses), [200] * 7 + [202])
        self.post(event("reopened"))
        self.post(event("synchronize", "c" * 40))

        def drain(_):
            with closing(sqlite3.connect(self.path)) as db:
                while process_next(db):
                    pass

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(drain, range(2)))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM deliveries WHERE processed_at IS NOT NULL").fetchone(), (3,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_targets").fetchone(), (2,))

    def test_interrupted_handoff_is_retryable(self):
        self.post(event())
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER simulate_failure BEFORE UPDATE ON deliveries
                           BEGIN SELECT RAISE(ABORT, 'simulated interruption'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                process_next(db)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_targets").fetchone(), (0,))
            db.execute("DROP TRIGGER simulate_failure")
            self.assertTrue(process_next(db))
            self.assertFalse(process_next(db))

    def test_dashboard_matches_authorized_current_revision(self):
        self.post(event())
        c = app.app.test_client()
        url = "/api/repos/owner/repo/pulls"
        self.assertEqual(c.get(url).status_code, 401)
        row = {"number": 7, "title": "PR", "state": "open", "merged_at": None, "user": None, "labels": [],
               "html_url": "https://github.com/owner/repo/pull/7", "updated_at": "2026-01-01T00:00:00Z",
               "base": {"sha": BASE, "repo": {"id": 42}}, "head": {"sha": HEAD}}
        with patch.object(app, "access_token", return_value="test"), patch.object(app, "github", return_value=([row], {})):
            self.assertEqual(c.get(url).json["items"][0]["review_status"], "queued")
            with closing(sqlite3.connect(self.path)) as db:
                process_next(db)
            self.assertEqual(c.get(url).json["items"][0]["review_status"], "ready")
            row["head"]["sha"] = "c" * 40
            self.assertIsNone(c.get(url).json["items"][0]["review_status"])
            row["head"]["sha"] = HEAD
            row["base"]["repo"]["id"] = 43
            self.assertIsNone(c.get(url).json["items"][0]["review_status"])


if __name__ == "__main__":
    unittest.main()
