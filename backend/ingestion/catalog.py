"""SQLite catalog of repositories and immutable, commit-scoped file metadata."""
import sqlite3
from contextlib import closing, contextmanager


class Catalog:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=8)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    def initialize(self):
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS repositories (
                    github_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    default_branch TEXT NOT NULL,
                    clone_path TEXT,
                    commit_sha TEXT,
                    status TEXT NOT NULL,
                    last_synced_at TEXT,
                    received_percent INTEGER,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT
                );
                CREATE TABLE IF NOT EXISTS repository_files (
                    repository_id INTEGER NOT NULL REFERENCES repositories(github_id),
                    commit_sha TEXT NOT NULL,
                    path TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    language TEXT,
                    size_bytes INTEGER,
                    blob_hash TEXT,
                    submodule_commit TEXT,
                    PRIMARY KEY (repository_id, commit_sha, path)
                ) WITHOUT ROWID;
            """)

    def get(self, repo_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM repositories WHERE github_id=?", (repo_id,)).fetchone()
        return dict(row) if row else None

    def enqueue(self, repo):
        with self.connection() as db:
            db.execute("""
                INSERT INTO repositories (github_id, name, default_branch, status)
                VALUES (?, ?, ?, 'queued') ON CONFLICT(github_id) DO UPDATE SET
                name=excluded.name, status='queued', received_percent=NULL, error=NULL
            """, (repo.id, repo.name, repo.default_branch))

    def receiving(self, repo_id, percent):
        try:
            with self.connection() as db:
                db.execute("UPDATE repositories SET received_percent=? WHERE github_id=?", (percent, repo_id))
        except sqlite3.Error:
            pass  # A transient progress write can be skipped while Git is transferring.

    def stage(self, repo_id, status, error=None):
        with self.connection() as db:
            db.execute("UPDATE repositories SET status=?, error=?, received_percent=NULL WHERE github_id=?", (status, error, repo_id))

    def publish(self, repo, path, sha, files):
        with self.connection() as db:
            if files is not None:
                db.executemany("""
                    INSERT OR REPLACE INTO repository_files
                    (repository_id, commit_sha, path, kind, language, size_bytes, blob_hash, submodule_commit)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, ((repo.id, sha, *file) for file in files))
            db.execute("""
                UPDATE repositories SET name=?, default_branch=?, clone_path=?, commit_sha=?,
                    status=?, received_percent=NULL, last_synced_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'), error=NULL,
                    file_count=(SELECT count(*) FROM repository_files WHERE repository_id=? AND commit_sha=?)
                WHERE github_id=?
            """, (repo.name, repo.default_branch, str(path), sha, "ready" if sha else "empty", repo.id, sha, repo.id))
