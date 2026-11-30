"""Repository-local artifact cache and snapshot-isolated SQLite node/edge indexes."""

import json
from pathlib import Path
from threading import Lock
from contextlib import contextmanager
from filelock import FileLock
from backend.retrieval.lexical.storage import connection

SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts(path TEXT,blob TEXT,version TEXT,ir TEXT,PRIMARY KEY(path,blob,version));
CREATE TABLE IF NOT EXISTS r_files(scope TEXT,path TEXT,blob TEXT,version TEXT,chunks_hash TEXT,PRIMARY KEY(scope,path));
CREATE INDEX IF NOT EXISTS file_artifact ON r_files(path,blob,version);
CREATE TABLE IF NOT EXISTS r_nodes(scope TEXT,id TEXT,path TEXT,name TEXT,qualified TEXT,kind TEXT,data TEXT,PRIMARY KEY(scope,id));
CREATE INDEX IF NOT EXISTS names ON r_nodes(scope,name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS node_file ON r_nodes(scope,path);
CREATE TABLE IF NOT EXISTS r_edges(scope TEXT,id TEXT,path TEXT,src TEXT,dst TEXT,type TEXT,status TEXT,evidence TEXT,
 start_byte INTEGER,end_byte INTEGER,start_line INTEGER,end_line INTEGER,PRIMARY KEY(scope,id));
CREATE INDEX IF NOT EXISTS outgoing ON r_edges(scope,src,type);
CREATE INDEX IF NOT EXISTS incoming ON r_edges(scope,dst,type);
CREATE INDEX IF NOT EXISTS evidence_file ON r_edges(scope,path);
CREATE TABLE IF NOT EXISTS watches(scope TEXT,owner TEXT,candidate TEXT,PRIMARY KEY(scope,owner,candidate));
CREATE INDEX IF NOT EXISTS affected ON watches(scope,candidate);
CREATE TABLE IF NOT EXISTS r_chunks(scope TEXT,id TEXT,path TEXT,data TEXT,PRIMARY KEY(scope,id));
CREATE INDEX IF NOT EXISTS chunks_file ON r_chunks(scope,path);
CREATE TABLE IF NOT EXISTS publications(scope TEXT PRIMARY KEY,identity TEXT,stats TEXT);
CREATE TABLE IF NOT EXISTS judgments(sha TEXT,label TEXT,data TEXT,PRIMARY KEY(sha,label));
"""


class Storage:
    def __init__(self, root):
        self.root = Path(root)
        self.initialized = set()
        self.mutex = Lock()

    def path(self, scope):
        if type(scope.repo) is not int or not 0 < scope.repo < 2**63:
            raise ValueError("Invalid repository ID.")
        return self.root / f"{scope.repo}.sqlite3"

    def initialize(self, scope):
        path = self.path(scope)
        with self.mutex:
            if path in self.initialized:
                return
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with connection(path) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA)
            with connection(self.root / "jobs.sqlite3") as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS jobs(scope TEXT PRIMARY KEY,state TEXT,done INTEGER,total INTEGER,error TEXT)"
                )
            self.initialized.add(path)

    @contextmanager
    def open(self, scope, write=False):
        self.initialize(scope)
        with connection(self.path(scope), readonly=not write) as db:
            for table in ("nodes", "edges", "chunks", "files"):
                db.execute(
                    f"CREATE TEMP VIEW {table} AS SELECT * FROM r_{table} WHERE scope='{scope.key}'"
                )
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def lock(self, scope):
        self.initialize(scope)
        return FileLock(str(self.path(scope)) + ".lock", timeout=0, thread_local=False)

    def job(self, scope, state, done=0, total=0, error=None):
        with connection(self.root / "jobs.sqlite3") as db:
            db.execute(
                "INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?)", (scope.key, state, done, total, error)
            )

    def status(self, scope):
        with self.open(scope) as db:
            row = db.execute("SELECT stats FROM publications WHERE scope=?", (scope.key,)).fetchone()
            size = (
                db.execute("PRAGMA page_count").fetchone()[0]
                * db.execute("PRAGMA page_size").fetchone()[0]
            )
        with connection(self.root / "jobs.sqlite3", readonly=True) as db:
            job = db.execute(
                "SELECT state,done,total,error FROM jobs WHERE scope=?", (scope.key,)
            ).fetchone()
        return dict(
            **(dict(job) if job else dict(state="absent", done=0, total=0, error=None)),
            publication=json.loads(row[0]) if row else None,
            repository_bytes=size,
        )

    def prune(self, db):
        db.execute("""DELETE FROM artifacts WHERE NOT EXISTS (SELECT 1 FROM r_files f
                   WHERE f.path=artifacts.path AND f.blob=artifacts.blob AND f.version=artifacts.version)""")

    def delete(self, scope):
        with self.open(scope, True) as db:
            for t in ("r_files", "r_nodes", "r_edges", "r_chunks", "watches", "publications"):
                db.execute(f"DELETE FROM {t} WHERE scope=?", (scope.key,))
            self.prune(db)
            db.commit()
            db.execute("VACUUM")
        self.job(scope, "absent")
