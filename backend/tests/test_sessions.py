"""Check persistence, rotation, expiration, and revocation through the dashboard."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from backend import app
from backend.session_store import SessionStore


class SessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "auth" / "sessions.sqlite3"
        self.store = SessionStore(self.path)
        for replacement in (patch.object(app, "sessions", self.store), patch.object(app, "CLIENT", "fixture"),
                            patch.object(app, "SECRET", "fixture"), patch("observability.tracing._client", None)):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.browser = app.app.test_client()

    def test_sign_in_survives_a_new_dashboard_process_and_sign_out_revokes_it(self):
        redirect = self.browser.get("/auth/login")
        state = parse_qs(urlsplit(redirect.location).query)["state"][0]
        pending_cookie = self.browser.get_cookie(app.COOKIE).value
        token = "SENSITIVE_github_access_token"
        with patch.object(app.requests, "post", return_value=Mock(json=lambda: {"access_token": token})), \
             patch.object(app, "github", return_value=({"id": 7, "login": "signed-in-fixture"}, {})):
            result = self.browser.get("/auth/callback", query_string={"state": state, "code": "fixture"})
        self.assertEqual(result.location, "/")
        self.assertFalse(self.store.read(pending_cookie))
        cookie = self.browser.get_cookie(app.COOKIE).value
        self.assertNotIn(token, result.headers["Set-Cookie"])
        for value in (token, cookie, "signed-in-fixture"):
            self.assertNotIn(value.encode(), self.path.read_bytes())
        # Boot another interpreter with only the database and browser cookie.
        script = """
import sys
from pathlib import Path
from backend import app
app.sessions = app.SessionStore(Path(sys.argv[1]))
browser = app.app.test_client()
browser.set_cookie(app.COOKIE, sys.stdin.read())
print(browser.get('/api/session').json['user'])
assert browser.post('/auth/logout', headers={'X-Tortoise':'1'}).json['ok']
"""
        name = subprocess.check_output(
            [sys.executable, "-c", script, str(self.path)], input=cookie, text=True,
            env={**os.environ, "LANGFUSE_TRACING_ENABLED": "false"},
        ).strip()
        self.assertEqual(name, "signed-in-fixture")
        self.assertIsNone(self.browser.get("/api/session").json["user"])

    def test_existing_browser_stays_signed_in_after_rebrand(self):
        cookie = self.store.rotate(None, {"user": "fixture", "token": "fixture"}, 300)
        self.browser.set_cookie(app.LEGACY_COOKIE, cookie)
        self.assertEqual(self.browser.get("/api/session").json["user"], "fixture")
        self.assertTrue(self.browser.post("/auth/logout", headers={"X-Tortoise": "1"}).json["ok"])
        self.assertIsNone(self.browser.get_cookie(app.LEGACY_COOKIE))
        self.assertFalse(self.store.read(cookie))
        self.browser.get("/auth/login")
        self.assertIsNotNone(self.browser.get_cookie(app.COOKIE))
        self.assertIsNone(self.browser.get_cookie(app.LEGACY_COOKIE))

    def test_expiry_applies_after_reopening_and_old_cookies_are_anonymous(self):
        with patch("backend.session_store.time.time", return_value=100):
            cookie = self.store.rotate(None, {"token": "fixture"}, 60)
        again = SessionStore(self.path)
        with patch("backend.session_store.time.time", return_value=159):
            self.assertEqual(again.read(cookie)["token"], "fixture")
        with patch("backend.session_store.time.time", return_value=160):
            self.assertFalse(again.read(cookie))
            self.assertFalse(again.revoke(cookie))
        self.browser.set_cookie(app.COOKIE, "old-in-memory-cookie")
        self.assertIsNone(self.browser.get("/api/session").json["user"])

    def test_revoked_github_token_invalidates_the_local_session(self):
        cookie = self.store.rotate(None, {"user": "fixture", "token": "invalid"}, 300)
        self.browser.set_cookie(app.COOKIE, cookie)
        with patch.object(app.requests, "get", return_value=Mock(status_code=401)):
            self.assertEqual(self.browser.get("/api/repos").status_code, 401)
        self.assertIsNone(self.browser.get("/api/session").json["user"])

    def test_pending_login_is_single_use_across_store_instances(self):
        second = SessionStore(self.path)
        cookie = self.store.rotate(None, {"state": "fixture"}, 600)
        self.assertTrue(second.revoke(cookie))
        self.assertFalse(self.store.revoke(cookie))
