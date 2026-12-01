"""Snapshot-isolated FTS postings, document manifest, and durable job/benchmark records."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager, closing
from dataclasses import dataclass, asdict
from pathlib import Path

from .tokenizer import TOKENIZERS

FIELDS = ("path", "symbol", "identifiers", "original", "cleaned", "description", "keywords")
CONFIGS = {
    "A": ("original",),
    "B": ("cleaned",),
    "C": ("description", "keywords"),
    "D": ("cleaned", "identifiers", "symbol", "description", "keywords"),
    "Full": FIELDS,
}
DEFAULT_WEIGHTS = dict(zip(FIELDS, (2, 5, 2, 1, 1, 3, 3)))


@dataclass(frozen=True)
class Scope:
    repo: int
    sha: str
    strategy: str
    profile: str
    selection: str

    @property
    def key(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


def table(config, tokenizer):
    if config not in CONFIGS or tokenizer not in TOKENIZERS:
        raise ValueError("Unknown retrieval configuration or tokenizer.")
    return f"fts_{config}_{tokenizer}"


@contextmanager
def connection(path, *, readonly=False):
    target = path.resolve().as_uri() + "?mode=ro" if readonly else path
    with closing(sqlite3.connect(target, uri=readonly, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        yield db


class Storage:
    def __init__(self, root):
        self.root = Path(root)
        self.control = self.root / "catalog.sqlite3"

    def initialize(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with connection(self.control) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS published_scopes(scope TEXT PRIMARY KEY, identity TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                scope TEXT PRIMARY KEY, state TEXT, processed INTEGER, total INTEGER, error TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS benchmarks (
                id INTEGER PRIMARY KEY, repo INTEGER, sha TEXT, query TEXT, targets TEXT,
                UNIQUE(repo,sha,query))""")

    def path(self, scope):
        return self.root / (scope.key + ".sqlite3")

    def job(self, scope, state, done=0, total=0, error=None):
        with connection(self.control) as db:
            if state == "ready":
                db.execute("INSERT OR REPLACE INTO published_scopes VALUES (?,?)", (scope.key, json.dumps(asdict(scope))))
            elif state == "absent":
                db.execute("DELETE FROM published_scopes WHERE scope=?", (scope.key,))
            db.execute(
                "INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?)", (scope.key, state, done, total, error)
            )

    def state(self, scope):
        with connection(self.control, readonly=True) as db:
            row = db.execute(
                "SELECT state,processed,total,error FROM jobs WHERE scope=?", (scope.key,)
            ).fetchone()
        return dict(row) if row else dict(state="absent", processed=0, total=0, error=None)

    @staticmethod
    def schema(db):
        db.execute(
            "CREATE TABLE IF NOT EXISTS docs (id INTEGER PRIMARY KEY, chunk_id TEXT UNIQUE, fingerprint TEXT, data TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS publication (id INTEGER PRIMARY KEY CHECK(id=1), stats TEXT)"
        )
        for config, fields in CONFIGS.items():
            for tokenizer in TOKENIZERS:
                name = table(config, tokenizer)
                spec = "unicode61 tokenchars ''._''" if tokenizer == "code" else "unicode61"
                db.execute(
                    f"CREATE VIRTUAL TABLE IF NOT EXISTS {name} USING fts5({','.join(fields)}, "
                    f"tokenize='{spec}',content='',contentless_delete=1)"
                )

    def publication(self, scope):
        path = self.path(scope)
        if not path.exists():
            return None
        with connection(path, readonly=True) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='publication'").fetchone():
                return None
            row = db.execute("SELECT stats FROM publication WHERE id=1").fetchone()
            examples = []
            if row:
                paths = set()
                for entry in db.execute("""
                    SELECT json_extract(data,'$.symbol') AS symbol, json_extract(data,'$.path') AS path
                    FROM docs WHERE json_extract(data,'$.kind') IN ('function','method','class','component')
                    ORDER BY id LIMIT 200"""):
                    if entry["symbol"] and entry["path"] not in paths:
                        examples.append(dict(entry))
                        paths.add(entry["path"])
                        if len(examples) == 3:
                            break
        if row:
            result = json.loads(row[0])
            result["examples"] = examples
            result["size_bytes"] = path.stat().st_size
            try:
                result["size_bytes"] += Path(str(path) + "-wal").stat().st_size
            except FileNotFoundError:
                pass
            return result
        return None
