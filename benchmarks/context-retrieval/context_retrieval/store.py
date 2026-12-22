"""Incremental results plus a Jev score cache with a persistent spending ledger."""

import gzip
import json
import os
import sqlite3
import threading
import time
from pathlib import Path


class BudgetExceeded(RuntimeError):
    pass


class Database:
    def __init__(self, path, schema):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, timeout=60, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(schema)

    def close(self):
        self.db.close()


class Results(Database):
    def __init__(self, path):
        super().__init__(path, """
            CREATE TABLE IF NOT EXISTS results(
                fingerprint TEXT, instance TEXT, strategy TEXT, data TEXT NOT NULL,
                PRIMARY KEY(fingerprint, instance, strategy));
            CREATE TABLE IF NOT EXISTS failures(
                fingerprint TEXT, instance TEXT, stage TEXT, error TEXT, at REAL,
                PRIMARY KEY(fingerprint, instance, stage));""")

    def save(self, fingerprint, instance, strategy, data):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO results VALUES(?,?,?,?)",
                            (fingerprint, instance, strategy, json.dumps(data)))

    def fail(self, fingerprint, instance, stage, error):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO failures VALUES(?,?,?,?,?)",
                            (fingerprint, instance, stage, str(error)[:500], time.time()))

    def clear_failures(self, fingerprint, instance):
        with self.lock:
            self.db.execute("DELETE FROM failures WHERE fingerprint=? AND instance=?", (fingerprint, instance))

    def done(self, fingerprint, instance):
        with self.lock:
            return {r[0] for r in self.db.execute(
                "SELECT strategy FROM results WHERE fingerprint=? AND instance=?", (fingerprint, instance))}

    def instance(self, fingerprint, instance):
        with self.lock:
            return {s: json.loads(d) for s, d in self.db.execute(
                "SELECT strategy, data FROM results WHERE fingerprint=? AND instance=?", (fingerprint, instance))}

    def load(self, fingerprint):
        with self.lock:
            rows = self.db.execute(
                "SELECT instance, strategy, data FROM results WHERE fingerprint=? ORDER BY instance, strategy",
                (fingerprint,)).fetchall()
            failures = self.db.execute(
                "SELECT instance, stage, error FROM failures WHERE fingerprint=? ORDER BY instance",
                (fingerprint,)).fetchall()
        return [(i, s, json.loads(d)) for i, s, d in rows], [dict(zip(("instance", "stage", "error"), f)) for f in failures]


class JevCache(Database):
    def __init__(self, path):
        super().__init__(path, """
            CREATE TABLE IF NOT EXISTS scores(key TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS requests(
                id INTEGER PRIMARY KEY, at REAL, model TEXT, status TEXT, questions INTEGER,
                input_tokens INTEGER, cost_usd REAL, latency_ms REAL);""")

    def get(self, keys):
        found = {}
        with self.lock:
            for i in range(0, len(keys), 500):
                part = keys[i : i + 500]
                marks = ",".join("?" * len(part))
                found |= {k: json.loads(d) for k, d in
                          self.db.execute(f"SELECT key, data FROM scores WHERE key IN ({marks})", part)}
        return found

    def spent(self):
        with self.lock:
            return self.db.execute("SELECT coalesce(sum(cost_usd), 0) FROM requests").fetchone()[0]

    def usage(self):
        with self.lock:
            row = self.db.execute("""SELECT count(*), coalesce(sum(input_tokens), 0), coalesce(sum(cost_usd), 0),
                coalesce(sum(status != 'ok'), 0) FROM requests""").fetchone()
        return dict(zip(("requests", "input_tokens", "cost_usd", "unsuccessful"), row))

    def reserve(self, model, questions, tokens, cost, limit):
        """Reserve the estimate before sending, so concurrent requests cannot pass the limit."""
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                spent = self.db.execute("SELECT coalesce(sum(cost_usd), 0) FROM requests").fetchone()[0]
                if spent + cost > limit:
                    raise BudgetExceeded(f"Jev limit ${limit:.2f} reached (${spent:.4f} spent or reserved)")
                rowid = self.db.execute(
                    "INSERT INTO requests(at,model,status,questions,input_tokens,cost_usd) VALUES(?,?,?,?,?,?)",
                    (time.time(), model, "reserved", questions, tokens, cost)).lastrowid
                self.db.execute("COMMIT")
                return rowid
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def settle(self, rowid, status, tokens, cost, latency_ms, scores=()):
        """Record usage and scores together, so a paid answer is never lost or bought twice."""
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute("UPDATE requests SET status=?, input_tokens=?, cost_usd=?, latency_ms=? WHERE id=?",
                                (status, tokens, cost, latency_ms, rowid))
                self.db.executemany("INSERT OR REPLACE INTO scores VALUES(?,?)",
                                    [(k, json.dumps(v)) for k, v in scores])
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise


def write_json(path, value):
    """Atomic; compresses when the name ends in .gz."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, indent=None if path.suffix == ".gz" else 1).encode()
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(gzip.compress(data, 6, mtime=0) if path.suffix == ".gz" else data)
    os.replace(temp, path)


def read_json(path):
    data = Path(path).read_bytes()
    return json.loads(gzip.decompress(data) if Path(path).suffix == ".gz" else data)
