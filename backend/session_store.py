"""Server-side sessions shared by dashboard processes on the same host."""
import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager

from cryptography.fernet import Fernet, InvalidToken


def session_digest(cookie):
    # Token-safe base64 of a random 32-byte Fernet key.
    if cookie and re.fullmatch(r"[A-Za-z0-9_-]{43}=", cookie):
        return hashlib.sha256(cookie.encode("ascii")).digest()
    return None


class SessionStore:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                digest BLOB PRIMARY KEY, expires REAL NOT NULL, payload BLOB NOT NULL
            ) WITHOUT ROWID""")
            yield db

    def rotate(self, previous, data, ttl):
        # Only the browser holds the key for this row. The database contains
        # an indexed hash of it and an authenticated, encrypted payload.
        key = Fernet.generate_key()
        cookie = key.decode("ascii")
        payload = Fernet(key).encrypt(json.dumps(data).encode())
        now = time.time()
        with self.connection() as db:
            db.execute("DELETE FROM sessions WHERE expires <= ? OR digest = ?", (now, session_digest(previous)))
            db.execute("INSERT INTO sessions (digest, expires, payload) VALUES (?, ?, ?)",
                       (session_digest(cookie), now + ttl, payload))
        return cookie

    def read(self, cookie):
        digest = session_digest(cookie)
        if digest is None:
            return {}
        with self.connection() as db:
            row = db.execute("SELECT payload FROM sessions WHERE digest=? AND expires>?",
                             (digest, time.time())).fetchone()
        if row is None:
            return {}
        try:
            return json.loads(Fernet(cookie.encode("ascii")).decrypt(row[0]))
        except InvalidToken:
            return {}

    def revoke(self, cookie):
        """Delete a live session. A pending OAuth session can be consumed exactly once."""
        digest = session_digest(cookie)
        if digest is None:
            return False
        with self.connection() as db:
            return db.execute("DELETE FROM sessions WHERE digest=? AND expires>?",
                              (digest, time.time())).rowcount == 1
