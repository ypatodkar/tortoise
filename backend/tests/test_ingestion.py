"""Exercise onboarding with real, isolated Git remotes and a temporary SQLite catalog."""
import base64
import os
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

from backend import app
from backend.ingestion import git
from backend.ingestion.service import ACTIVE, Ingestion, Repository

TOKEN = "SENSITIVE_fixture_token"
SOURCE = b"print('SENSITIVE_source_fixture')\n"


def fixture_git(directory, *args):
    env = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
         "-c", f"core.hooksPath={os.devnull}", *args], cwd=directory, env=env,
        stderr=subprocess.PIPE,
    ).decode().strip()


class IngestionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.service = Ingestion(self.root / "knowledge")
        self.addCleanup(self.service.executor.shutdown)
        client = patch("observability.tracing._client", None)
        client.start()
        self.addCleanup(client.stop)

    def repo(self, repo_id=11, content=SOURCE):
        source = self.root / f"origin-{repo_id}"
        source.mkdir()
        fixture_git(source, "init", "-b", "trunk")
        if content is not None:
            (source / "main.py").write_bytes(content)
            self.commit(source)
        return Repository(repo_id, f"org/repo-{repo_id}", "trunk", source.as_uri()), source

    def commit(self, source):
        fixture_git(source, "add", "-A")
        fixture_git(source, "commit", "-m", "fixture")
        return fixture_git(source, "rev-parse", "HEAD")

    def finish(self, repo):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            row = self.service.status(repo.id)
            if row and row["status"] not in ACTIVE:
                # Publication precedes releasing the job lock. Allow the next
                # test action to submit a distinct job immediately after success.
                lock = self.service._lock(repo.id)
                with lock.acquire(timeout=5):
                    return row
            time.sleep(0.015)
        self.fail("Background ingestion did not finish")

    def sync(self, repo):
        self.service.start(repo, TOKEN)
        return self.finish(repo)

    def files(self, repo, sha):
        with self.service.catalog.connection() as db:
            return {r["path"]: dict(r) for r in db.execute(
                "SELECT * FROM repository_files WHERE repository_id=? AND commit_sha=?", (repo.id, sha)
            )}

    def test_clone_default_branch_and_catalog_only_metadata(self):
        repo, source = self.repo()
        unusual = "hello\tworld\n.js"
        (source / unusual).write_text("const answer = 42;")
        (source / "unread").symlink_to(self.root / "outside")
        sha = self.commit(source)
        (source / "untracked").write_text("local only")
        row = self.sync(repo)
        self.assertEqual((row["status"], row["github_id"], row["name"], row["default_branch"], row["commit_sha"]),
                         ("ready", repo.id, repo.name, "trunk", sha))
        self.assertTrue(row["last_synced_at"])
        self.assertEqual((Path(row["clone_path"]) / "main.py").read_bytes(), SOURCE)
        self.assertEqual(row["file_count"], 3)
        files = self.files(repo, sha)
        self.assertEqual(set(files), {"main.py", unusual, "unread"})
        self.assertEqual(files[unusual]["language"], "JavaScript")
        self.assertEqual(files["unread"]["kind"], "symlink")
        self.assertEqual(files["main.py"]["language"], "Python")
        self.assertEqual(files["main.py"]["size_bytes"], len(SOURCE))
        self.assertEqual(files["main.py"]["blob_hash"], fixture_git(source, "rev-parse", "HEAD:main.py"))
        config = (self.service.root / str(repo.id) / "repository.git/config").read_bytes()
        with self.service.catalog.connection() as db:
            persisted = "\n".join(db.iterdump()).encode() + config
        for secret in (SOURCE.strip(), TOKEN.encode(), base64.b64encode(("x-access-token:" + TOKEN).encode())):
            self.assertNotIn(secret, persisted)

    def test_repeated_onboarding_reuses_clone_and_syncs_changed_default_branch(self):
        repo, source = self.repo()
        with patch.object(git, "clone", wraps=git.clone) as clone:
            first = self.sync(repo)
            second = self.sync(repo)
            self.assertEqual(first["clone_path"], second["clone_path"])
            fixture_git(source, "switch", "-c", "release")
            (source / "main.py").unlink()
            (source / "main.rs").write_text("fn main() {}")
            sha = self.commit(source)
            renamed = replace(repo, name="new-owner/new-name", default_branch="release")
            latest = self.sync(renamed)
            clone.assert_called_once()
        self.assertEqual((latest["commit_sha"], latest["default_branch"], latest["name"]), (sha, "release", renamed.name))
        self.assertEqual(set(self.files(repo, sha)), {"main.rs"})
        self.assertEqual(set(self.files(repo, first["commit_sha"])), {"main.py"})
        self.assertTrue((Path(latest["clone_path"]) / "main.rs").is_file())
        self.assertFalse(Path(first["clone_path"]).exists())

    def test_failed_clone_retries_and_failed_fetch_preserves_good_revision(self):
        repo, _ = self.repo()
        missing = replace(repo, remote=(self.root / "missing").as_uri())
        bad = self.sync(missing)
        self.assertEqual(bad["status"], "failed")
        self.assertIsNone(bad["last_synced_at"])
        self.assertFalse((self.service.root / str(repo.id) / "clone.partial").exists())
        good = self.sync(repo)
        self.assertEqual(good["status"], "ready")
        bad = self.sync(missing)
        self.assertEqual(bad["status"], "failed")
        self.assertNotIn(TOKEN, bad["error"])
        for field in ("commit_sha", "clone_path", "file_count", "last_synced_at"):
            self.assertEqual(bad[field], good[field])
        self.assertEqual((Path(bad["clone_path"]) / "main.py").read_bytes(), SOURCE)

    def test_failed_metadata_transaction_preserves_previous_checkout_and_inventory(self):
        repo, source = self.repo()
        first = self.sync(repo)
        (source / "new.py").write_bytes(SOURCE)
        failed_sha = self.commit(source)
        with self.service.catalog.connection() as db:
            db.execute("""CREATE TRIGGER simulate_write_failure BEFORE UPDATE OF commit_sha ON repositories
                          BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
        failed = self.sync(repo)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["commit_sha"], first["commit_sha"])
        self.assertTrue(Path(first["clone_path"]).is_dir())
        self.assertFalse(self.files(repo, failed_sha))
        with self.service.catalog.connection() as db:
            db.execute("DROP TRIGGER simulate_write_failure")
        self.assertEqual(self.sync(repo)["commit_sha"], failed_sha)

    def test_two_selected_repositories_keep_separate_clones_and_file_records(self):
        first, _ = self.repo(15, b"first")
        second, _ = self.repo(16, b"second")
        self.service.start(first, TOKEN)
        self.service.start(second, TOKEN)
        a, b = self.finish(first), self.finish(second)
        self.assertEqual((a["status"], b["status"]), ("ready", "ready"))
        for repo, row, content in ((first, a, b"first"), (second, b, b"second")):
            self.assertTrue(Path(row["clone_path"]).is_relative_to(self.service.root / str(repo.id)))
            self.assertEqual((Path(row["clone_path"]) / "main.py").read_bytes(), content)
        self.assertNotEqual(self.files(first, a["commit_sha"])["main.py"]["blob_hash"],
                            self.files(second, b["commit_sha"])["main.py"]["blob_hash"])
        self.assertFalse(self.files(first, b["commit_sha"]))

    def test_concurrent_enable_acknowledges_and_deduplicates_across_workers(self):
        repo, _ = self.repo()
        other = Ingestion(self.service.root)
        self.addCleanup(other.executor.shutdown)
        entered, release = Event(), Event()
        clone = git.clone

        def paused_clone(*args, progress):
            progress(37)
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            clone(*args, progress=progress)

        browser = app.app.test_client()
        endpoint = f"/api/repositories/{repo.id}/ingestion"
        with patch.object(app, "ingestion", self.service), patch.object(app, "session", return_value={"token": TOKEN}), \
             patch.object(app, "ingestion_repository", return_value=repo), patch.object(git, "clone", side_effect=paused_clone) as calls:
            try:
                self.assertEqual(browser.get(endpoint).json["status"], "disabled")
                response = browser.post(endpoint, headers={"X-Tortoise": "1"})
                self.assertEqual(response.status_code, 202)
                self.assertTrue(entered.wait(3))
                status = browser.get(endpoint).json
                self.assertEqual((status["status"], status["received_percent"]), ("cloning", 37))
                other.start(repo, TOKEN)
                self.service.start(repo, TOKEN)
            finally:
                release.set()
            self.assertEqual(self.finish(repo)["status"], "ready")
            self.assertNotIn("clone_path", browser.get(endpoint).json)
            calls.assert_called_once()

    def test_empty_repository_can_sync_its_first_commit(self):
        repo, source = self.repo(content=None)
        empty = self.sync(repo)
        self.assertEqual(empty["status"], "empty")
        self.assertIsNone(empty["commit_sha"])
        (source / "main.py").write_bytes(SOURCE)
        sha = self.commit(source)
        self.assertEqual(self.sync(repo)["commit_sha"], sha)

    def test_access_checks_precede_catalog_access(self):
        client = app.app.test_client()
        endpoint = "/api/repositories/42/ingestion"
        with patch.object(app, "ingestion", self.service):
            self.assertEqual(client.get(endpoint).status_code, 401)
            with patch.object(app, "session", return_value={"token": TOKEN}), \
                 patch.object(app, "github", side_effect=app.ApiError("Unavailable", 404)):
                self.assertEqual(client.post(endpoint).status_code, 403)
                self.assertEqual(client.get(endpoint).status_code, 404)
                self.assertEqual(client.post(endpoint, headers={"X-Tortoise": "1"}).status_code, 404)
            self.assertFalse(self.service.root.exists())

    def test_another_account_cannot_read_an_onboarded_private_repository(self):
        repo, _ = self.repo()
        self.assertEqual(self.sync(repo)["status"], "ready")
        client = app.app.test_client()
        owner = {"token": TOKEN}
        fields = {"id": repo.id, "full_name": repo.name, "default_branch": repo.default_branch}
        endpoint = f"/api/repositories/{repo.id}/ingestion"
        with patch.object(app, "ingestion", self.service):
            with patch.object(app, "session", return_value=owner), patch.object(app, "github", return_value=(fields, {})):
                self.assertEqual(client.get(endpoint).json["status"], "ready")
            with patch.object(app, "session", return_value={"token": "different-account"}), \
                 patch.object(app, "github", side_effect=app.ApiError("Unavailable", 404)):
                denied = client.get(endpoint)
                self.assertEqual(denied.status_code, 404)
                self.assertNotIn("commit_sha", denied.json)

    def test_git_progress_exposes_only_local_receiving_percentages(self):
        values = []
        messages = b"remote: SENSITIVE_origin 80%\rReceiving objects:  25% (1/4)\rReceiving objects: 100% (4/4)\n"
        result = git.transfer([sys.executable, "-c", f"import os; os.write(2, {messages!r})"],
                              self.root, {}, values.append)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(values, [25, 100])

    def test_transport_uses_host_scoped_ephemeral_authentication(self):
        fields = {"id": 11, "full_name": "organization/project", "default_branch": "trunk",
                  "clone_url": f"https://{TOKEN}@elsewhere.invalid/redirect"}
        with patch.object(app, "github", return_value=(fields, {})):
            repo = app.ingestion_repository(11, TOKEN)
        self.assertEqual(repo.remote, "https://github.com/organization/project.git")
        with patch.object(git.subprocess, "run") as run:
            git.git("fetch", "origin", cwd=self.root, token=TOKEN, check=False)
        self.assertNotIn(TOKEN, str(run.call_args.args))
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.https://github.com/.extraHeader")
        self.assertEqual(base64.b64decode(env["GIT_CONFIG_VALUE_0"].split()[-1]).decode(), "x-access-token:" + TOKEN)

    def test_interrupted_job_becomes_retryable(self):
        repo, _ = self.repo()
        self.service.initialize()
        self.service.catalog.enqueue(repo)
        self.assertEqual(self.service.status(repo.id)["status"], "failed")
        self.assertEqual(self.sync(repo)["status"], "ready")
