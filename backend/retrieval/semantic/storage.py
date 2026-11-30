"""Repository-isolated vector cache and atomically published snapshot memberships."""

import json
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from filelock import FileLock
from backend.retrieval.lexical.storage import connection
from .provider import digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS vectors (hash TEXT PRIMARY KEY, value BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS owners (scope TEXT, hash TEXT, PRIMARY KEY(scope,hash));
CREATE INDEX IF NOT EXISTS owners_hash ON owners(hash);
CREATE TABLE IF NOT EXISTS docs(scope TEXT, chunk TEXT, hash TEXT, metadata TEXT, PRIMARY KEY(scope,chunk));
CREATE TABLE IF NOT EXISTS snapshots(scope TEXT PRIMARY KEY, identity TEXT, stats TEXT);
CREATE TABLE IF NOT EXISTS jobs(scope TEXT PRIMARY KEY, state TEXT, done INTEGER, total INTEGER,error TEXT);
"""


class Storage:
    def __init__(self, root):
        self.root = Path(root)
        self._lock = Lock()
        self._initialized = set()

    def db(self, repo):
        if type(repo) is not int or not 0 < repo < 2**63:
            raise ValueError("Invalid repository.")
        path = self.root / f"{repo}.sqlite3"
        with self._lock:
            if repo not in self._initialized:
                self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
                with connection(path) as db:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.executescript(SCHEMA)
                self._initialized.add(repo)
        return connection(path)

    def lock(self, repo):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return FileLock(self.root / f"{repo}.lock", timeout=0, thread_local=False)

    @staticmethod
    def key(scope, config):
        return digest((asdict(scope), config.identity))

    def cached(self, repo, keys):
        found = set()
        keys = list(keys)
        with self.db(repo) as db:
            for i in range(0, len(keys), 500):
                group = keys[i : i + 500]
                found.update(
                    r[0]
                    for r in db.execute(
                        "SELECT hash FROM vectors WHERE hash IN (" + ",".join("?" for _ in group) + ")",
                        group,
                    )
                )
        return found

    def save(self, repo, key, vectors):
        with self.db(repo) as db:
            db.executemany("INSERT OR IGNORE INTO vectors VALUES(?,?)", vectors.items())
            db.executemany("INSERT OR IGNORE INTO owners VALUES(?,?)", ((key, h) for h in vectors))

    def vector(self, repo, h):
        with self.db(repo) as db:
            return db.execute("SELECT value FROM vectors WHERE hash=?", (h,)).fetchone()[0]

    def job(self, repo, key, state, done=0, total=0, error=None):
        with self.db(repo) as db:
            db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?)", (key, state, done, total, error))

    def status(self, repo, key):
        with self.db(repo) as db:
            db.execute("BEGIN")
            job = db.execute("SELECT state,done,total,error FROM jobs WHERE scope=?", (key,)).fetchone()
            pub = db.execute("SELECT stats FROM snapshots WHERE scope=?", (key,)).fetchone()
            size = db.execute(
                """SELECT coalesce(sum(length(value)),0) FROM vectors WHERE hash IN
                (SELECT hash FROM docs WHERE scope=?)""",
                (key,),
            ).fetchone()[0]
            metadata_bytes = db.execute(
                "SELECT coalesce(sum(length(CAST(metadata AS BLOB))+length(chunk)+length(hash)),0) FROM docs WHERE scope=?",
                (key,),
            ).fetchone()[0]
            disk_bytes = (
                db.execute("PRAGMA page_count").fetchone()[0]
                * db.execute("PRAGMA page_size").fetchone()[0]
            )
        return dict(
            payload_bytes=size + metadata_bytes,
            repository_db_bytes=disk_bytes,
            **(dict(job) if job else dict(state="absent", done=0, total=0, error=None)),
            publication=json.loads(pub[0]) if pub else None,
            vector_bytes=size,
        )

    def publish(self, scope, cfg, documents, stats):
        key = self.key(scope, cfg)
        with self.db(scope.repo) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TEMP TABLE incoming(chunk TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO incoming VALUES(?)", ((d["chunk_id"],) for d, _ in documents))
            db.execute(
                "DELETE FROM docs WHERE scope=? AND chunk NOT IN (SELECT chunk FROM incoming)", (key,)
            )
            db.executemany(
                """INSERT INTO docs VALUES(?,?,?,?) ON CONFLICT(scope,chunk) DO UPDATE SET
                hash=excluded.hash,metadata=excluded.metadata
                WHERE docs.hash!=excluded.hash OR docs.metadata!=excluded.metadata""",
                ((key, doc["chunk_id"], h, json.dumps(doc)) for doc, h in documents),
            )
            db.execute(
                """DELETE FROM owners WHERE scope=? AND hash NOT IN
                (SELECT hash FROM docs WHERE scope=?)""",
                (key, key),
            )
            db.execute("INSERT OR IGNORE INTO owners SELECT scope,hash FROM docs WHERE scope=?", (key,))
            db.execute(
                "DELETE FROM vectors WHERE NOT EXISTS (SELECT 1 FROM owners WHERE owners.hash=vectors.hash)"
            )
            db.execute(
                "INSERT OR REPLACE INTO snapshots VALUES(?,?,?)",
                (key, json.dumps([asdict(scope), cfg.identity]), json.dumps(stats)),
            )
            db.execute(
                "INSERT OR REPLACE INTO jobs VALUES(?,?,?, ?,NULL)",
                (key, "ready", len(documents), len(documents)),
            )

    def delete(self, repo, key):
        with self.db(repo) as db:
            for table in ("docs", "snapshots", "jobs"):
                db.execute(f"DELETE FROM {table} WHERE scope=?", (key,))
            db.execute("DELETE FROM owners WHERE scope IN (?,?)", (key, key + "/query"))
            db.execute(
                "DELETE FROM vectors WHERE NOT EXISTS (SELECT 1 FROM owners WHERE owners.hash=vectors.hash)"
            )
            db.commit()
            db.execute("VACUUM")
