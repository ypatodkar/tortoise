"""Structural index, per-file checkpoints and a per-repository usage ledger."""

import json

from .structure import digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_jobs (
 repo INTEGER, sha TEXT, strategy TEXT, status TEXT NOT NULL,
 started_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(repo, sha, strategy));
CREATE TABLE IF NOT EXISTS kb_files (
 file_key TEXT PRIMARY KEY, file_id TEXT NOT NULL, repo INTEGER NOT NULL, sha TEXT NOT NULL,
 strategy TEXT NOT NULL, path TEXT NOT NULL, blob TEXT, language TEXT,
 status TEXT NOT NULL, reason TEXT, facts TEXT NOT NULL, comments TEXT NOT NULL,
 UNIQUE(repo, sha, strategy, path));
CREATE TABLE IF NOT EXISTS kb_chunks (
 id TEXT PRIMARY KEY, file_key TEXT NOT NULL REFERENCES kb_files(file_key) ON DELETE CASCADE,
 kind TEXT, symbol TEXT, parent TEXT, part INTEGER,
 start_byte INTEGER, end_byte INTEGER, start_line INTEGER, end_line INTEGER,
 content_hash TEXT NOT NULL, context TEXT NOT NULL, context_hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS kb_chunks_file ON kb_chunks(file_key, start_byte);
CREATE TABLE IF NOT EXISTS kb_summaries (
 repo INTEGER, content_hash TEXT, context_hash TEXT, profile TEXT,
 model TEXT NOT NULL, prompt_version TEXT NOT NULL, status TEXT NOT NULL,
 description TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(repo, content_hash, context_hash, profile));
CREATE TABLE IF NOT EXISTS kb_attempts (
 id INTEGER PRIMARY KEY, repo INTEGER NOT NULL, chunk_id TEXT NOT NULL REFERENCES kb_chunks(id),
 model TEXT NOT NULL, prompt_version TEXT NOT NULL, status TEXT NOT NULL,
 reserved_tokens INTEGER NOT NULL, reserved_cost REAL NOT NULL,
 input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, usage_cost REAL DEFAULT 0,
 started_at TEXT DEFAULT CURRENT_TIMESTAMP, finished_at TEXT);
CREATE INDEX IF NOT EXISTS kb_usage_repo ON kb_attempts(repo);
"""
SELECT = """SELECT c.*, f.repo,f.sha,f.file_id,f.path,f.language,f.blob,f.strategy,
 s.status AS summary_status,s.description,s.model,s.prompt_version,s.updated_at AS summary_updated_at
 FROM kb_files f JOIN kb_chunks c USING(file_key)
 LEFT JOIN kb_summaries s ON s.repo=f.repo AND s.content_hash=c.content_hash
 AND s.context_hash=c.context_hash AND s.profile=?
 WHERE f.repo=? AND f.sha=? AND f.strategy=?"""


class Storage:
    def __init__(self, catalog):
        self.catalog = catalog

    def initialize(self):
        with self.catalog.connection() as db:
            db.executescript(SCHEMA)

    def job(self, scope, status):
        with self.catalog.connection() as db:
            db.execute(
                """INSERT INTO kb_jobs(repo,sha,strategy,status) VALUES(?,?,?,?)
                ON CONFLICT(repo,sha,strategy) DO UPDATE SET status=excluded.status,updated_at=CURRENT_TIMESTAMP""",
                (*scope, status),
            )

    def todo(self, scope):
        with self.catalog.connection() as db:
            return list(
                db.execute(
                    """SELECT r.* FROM repository_files r LEFT JOIN kb_files f
                ON r.repository_id=f.repo AND r.commit_sha=f.sha AND r.path=f.path AND f.strategy=?
                WHERE r.repository_id=? AND r.commit_sha=? AND (f.status IS NULL OR f.status='failed') ORDER BY r.path""",
                    (scope[2], *scope[:2]),
                )
            )

    def save_file(self, scope, file, language, status, reason, analysis):
        facts, comments, imports, chunks = analysis
        repo, sha, strategy = scope
        path = file["path"]
        # Non-UTF-8 names are stored losslessly as BLOBs in both catalogs.
        key_path = path if isinstance(path, str) else {"bytes": path.hex()}
        file_id = digest(repo, key_path)
        key = digest(file_id, sha, strategy)
        with self.catalog.connection() as db:
            db.execute(
                """INSERT INTO kb_files VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(file_key) DO UPDATE SET status=excluded.status,reason=excluded.reason,
              facts=excluded.facts,comments=excluded.comments""",
                (
                    key,
                    file_id,
                    repo,
                    sha,
                    strategy,
                    path,
                    file["blob_hash"],
                    language,
                    status,
                    reason,
                    json.dumps(facts),
                    json.dumps(comments),
                ),
            )
            for chunk in chunks:
                a, b = chunk["start_byte"], chunk["end_byte"]
                context = json.dumps(
                    {
                        "path": path,
                        "language": language,
                        "type": chunk["type"],
                        "symbol": chunk["symbol"],
                        "parent": chunk["parent"],
                        "part": chunk["part"],
                        "imports": [i[:240] for i in imports[:12]],
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
                ident = digest(key, a, b, chunk["type"], chunk["symbol"])
                db.execute(
                    "INSERT OR IGNORE INTO kb_chunks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        ident,
                        key,
                        chunk["type"],
                        chunk["symbol"],
                        chunk["parent"],
                        chunk["part"],
                        a,
                        b,
                        chunk["start_line"],
                        chunk["end_line"],
                        chunk["content_hash"],
                        context,
                        digest(context),
                    ),
                )

    def chunks(self, scope, config, clause="", params=()):
        with self.catalog.connection() as db:
            return [dict(r) for r in db.execute(SELECT + clause, (config.profile, *scope, *params))]

    def file_data(self, key):
        with self.catalog.connection() as db:
            row = db.execute("SELECT facts,comments FROM kb_files WHERE file_key=?", (key,)).fetchone()
        return json.loads(row[0]), json.loads(row[1])

    def preview(self, scope, config):
        with self.catalog.connection() as db:
            counts = dict(
                db.execute(
                    "SELECT status,count(*) FROM kb_files WHERE repo=? AND sha=? AND strategy=? GROUP BY status",
                    scope,
                )
            )
            total = db.execute(
                "SELECT count(*) FROM repository_files WHERE repository_id=? AND commit_sha=?", scope[:2]
            ).fetchone()[0]
            job = db.execute(
                "SELECT status FROM kb_jobs WHERE repo=? AND sha=? AND strategy=?", scope
            ).fetchone()
            usage = db.execute(
                """SELECT coalesce(sum(input_tokens+output_tokens),0),coalesce(sum(usage_cost),0),
                coalesce(sum(reserved_tokens),0),coalesce(sum(reserved_cost),0),
                count(CASE WHEN status NOT IN ('success','running') THEN 1 END) FROM kb_attempts WHERE repo=?""",
                (scope[0],),
            ).fetchone()
            # Only fetch counts and lengths for a preview, never source or descriptions.
            groups = db.execute(
                """SELECT c.content_hash,c.context_hash,c.end_byte-c.start_byte,
                length(CAST(c.context AS BLOB)),s.status,count(*) FROM kb_files f JOIN kb_chunks c USING(file_key)
                LEFT JOIN kb_summaries s ON s.repo=f.repo AND s.content_hash=c.content_hash AND
                s.context_hash=c.context_hash AND s.profile=? WHERE f.repo=? AND f.sha=? AND f.strategy=?
                GROUP BY c.content_hash,c.context_hash,s.status""",
                (config.profile, *scope),
            ).fetchall()
        hits = total_chunks = failed = deferred = inp = out = 0
        for _, __, size, context_bytes, status, count in groups:
            total_chunks += count
            if status == "success":
                hits += count
            else:
                failed += count if status == "failed" else 0
                deferred += count if status == "budget" else 0
                estimate, _, limit = config.estimate(size, context_bytes)
                inp += estimate
                out += limit
        return dict(
            status=job[0] if job else "new",
            files=total,
            parsed=counts.get("parsed", 0),
            skipped=counts.get("skipped", 0),
            parse_failures=counts.get("failed", 0),
            chunks=total_chunks,
            summaries=hits,
            summary_failures=failed,
            budget_deferred=deferred,
            attempt_failures=usage[4],
            used_tokens=usage[0],
            usage_cost=usage[1],
            reserved_tokens=usage[2],
            reserved_cost=usage[3],
            estimated_input=inp,
            estimated_output=out,
            estimated_cost=config.price(inp, out),
            token_budget=config.token_budget,
            cost_budget=config.cost_budget,
            model=config.model,
            prompt_version=config.prompt_version,
            sha=scope[1],
            plan=digest(
                scope,
                config.profile,
                config.cost_budget,
                config.token_budget,
                config.input_price,
                config.output_price,
            ),
        )

    def summary(self, db, row, config, status, description=None):
        db.execute(
            """INSERT INTO kb_summaries(repo,content_hash,context_hash,profile,model,prompt_version,status,description)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(repo,content_hash,context_hash,profile) DO UPDATE SET
            status=excluded.status,description=excluded.description,updated_at=CURRENT_TIMESTAMP""",
            (
                row["repo"],
                row["content_hash"],
                row["context_hash"],
                config.profile,
                config.model,
                config.prompt_version,
                status,
                description,
            ),
        )

    def reserve(self, row, config):
        _, inputs, outputs = config.estimate(
            row["end_byte"] - row["start_byte"], len(row["context"].encode())
        )
        tokens, cost = inputs + outputs, config.price(inputs, outputs)
        with self.catalog.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            spent = db.execute(
                """SELECT coalesce(sum(reserved_tokens+input_tokens+output_tokens),0),
                coalesce(sum(reserved_cost+usage_cost),0) FROM kb_attempts WHERE repo=?""",
                (row["repo"],),
            ).fetchone()
            if spent[0] + tokens > config.token_budget or spent[1] + cost > config.cost_budget:
                self.summary(db, row, config, "budget")
                return None
            self.summary(db, row, config, "running")
            return db.execute(
                """INSERT INTO kb_attempts(repo,chunk_id,model,prompt_version,status,reserved_tokens,reserved_cost)
                VALUES(?,?,?,?,'running',?,?)""",
                (row["repo"], row["id"], config.model, config.prompt_version, tokens, cost),
            ).lastrowid

    def finish(
        self, attempt, row, config, status, usage=None, description=None, uncertain=False, reason=None
    ):
        inputs, outputs = usage or (0, 0)
        with self.catalog.connection() as db:
            db.execute(
                """UPDATE kb_attempts SET status=?,input_tokens=?,output_tokens=?,usage_cost=?,
                reserved_tokens=CASE WHEN ? THEN reserved_tokens ELSE 0 END,
                reserved_cost=CASE WHEN ? THEN reserved_cost ELSE 0 END,finished_at=CURRENT_TIMESTAMP WHERE id=?""",
                (
                    reason or status,
                    inputs,
                    outputs,
                    config.price(inputs, outputs),
                    uncertain,
                    uncertain,
                    attempt,
                ),
            )
            self.summary(db, row, config, status, description)

    def attempts(self, chunk_id):
        with self.catalog.connection() as db:
            return [
                dict(r)
                for r in db.execute(
                    """SELECT status,model,prompt_version,input_tokens,output_tokens,
                    usage_cost,reserved_tokens,started_at,finished_at FROM kb_attempts
                    WHERE chunk_id=? ORDER BY id DESC LIMIT 10""",
                    (chunk_id,),
                )
            ]

    def recover(self, repo):
        # Only run while holding the repository job lock. Keep unresolved spend reserved.
        with self.catalog.connection() as db:
            db.execute(
                "UPDATE kb_attempts SET status='unknown',finished_at=CURRENT_TIMESTAMP WHERE repo=? AND status='running'",
                (repo,),
            )
            db.execute(
                "UPDATE kb_summaries SET status='failed',updated_at=CURRENT_TIMESTAMP WHERE repo=? AND status='running'",
                (repo,),
            )
