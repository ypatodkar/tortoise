"""Structural index, per-file checkpoints and a per-repository usage ledger."""

import json
import math
import sys
from dataclasses import replace

from .context import build_contexts

from .enrichment import estimate, plan_requests
from .structure import digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_repo_limits (
 repo INTEGER PRIMARY KEY, token_budget INTEGER NOT NULL, cost_budget REAL NOT NULL);
CREATE TABLE IF NOT EXISTS kb_contexts (
 chunk_id TEXT NOT NULL REFERENCES kb_chunks(id), selection TEXT NOT NULL, context TEXT NOT NULL,
 context_hash TEXT NOT NULL, PRIMARY KEY(selection,chunk_id));
CREATE VIEW IF NOT EXISTS kb_context_options AS
 SELECT id AS chunk_id,'minimal' AS selection,context,context_hash FROM kb_chunks
 UNION ALL SELECT chunk_id,selection,context,context_hash FROM kb_contexts;
CREATE TABLE IF NOT EXISTS kb_request_metrics (
 attempt INTEGER PRIMARY KEY REFERENCES kb_attempts(id), profile TEXT NOT NULL, selection TEXT NOT NULL, latency_ms REAL);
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
CREATE TABLE IF NOT EXISTS embedding_attempts (
 id INTEGER PRIMARY KEY, repo INTEGER NOT NULL, scope TEXT NOT NULL, purpose TEXT NOT NULL,
 status TEXT NOT NULL, reserved_tokens INTEGER NOT NULL, reserved_cost REAL NOT NULL,
 input_tokens INTEGER DEFAULT 0, usage_cost REAL DEFAULT 0);
CREATE INDEX IF NOT EXISTS embedding_usage_repo ON embedding_attempts(repo,scope);
CREATE VIEW IF NOT EXISTS repository_spend AS
 SELECT repo,input_tokens,output_tokens,usage_cost,reserved_tokens,reserved_cost,status FROM kb_attempts
 UNION ALL SELECT repo,input_tokens,0,usage_cost,reserved_tokens,reserved_cost,
 CASE WHEN status='settled' THEN 'success' ELSE 'running' END FROM embedding_attempts;
CREATE TABLE IF NOT EXISTS kb_attempt_chunks (
 attempt_id INTEGER NOT NULL REFERENCES kb_attempts(id),
 chunk_id TEXT NOT NULL REFERENCES kb_chunks(id), status TEXT NOT NULL,
 PRIMARY KEY(attempt_id,chunk_id));
CREATE INDEX IF NOT EXISTS kb_attempt_members ON kb_attempt_chunks(chunk_id,attempt_id);
INSERT OR IGNORE INTO kb_attempt_chunks SELECT id,chunk_id,status FROM kb_attempts;
"""
CHUNK_FROM = """ FROM kb_files f JOIN kb_chunks c USING(file_key)
 JOIN kb_context_options x ON x.chunk_id=c.id AND x.selection=?
 LEFT JOIN kb_summaries s ON s.repo=f.repo AND s.content_hash=c.content_hash
 AND s.context_hash=x.context_hash AND s.profile=?
 WHERE f.repo=? AND f.sha=? AND f.strategy=?"""


SELECT = (
    """SELECT c.id,c.file_key,c.kind,c.symbol,c.parent,c.part,c.start_byte,c.end_byte,c.start_line,c.end_line,
 c.content_hash,x.context,x.context_hash,f.repo,f.sha,f.file_id,f.path,f.language,f.blob,f.strategy,
 s.status AS summary_status,s.description,s.model,s.prompt_version,s.updated_at AS summary_updated_at"""
    + CHUNK_FROM
)


def reservation(rows, config):
    _, inputs, outputs = estimate(rows, config)
    return inputs + outputs, config.price(inputs, outputs)


class Storage:
    def __init__(self, catalog, blob):
        self.catalog = catalog
        self.blob = blob

    def initialize(self):
        with self.catalog.connection() as db:
            db.executescript(SCHEMA)

    def prepare_context(self, scope, config):
        if config.context_mode == "minimal":
            return
        with self.catalog.connection() as db:
            files = db.execute("""SELECT DISTINCT f.file_key,f.blob FROM kb_files f JOIN kb_chunks c USING(file_key)
                LEFT JOIN kb_contexts x ON x.chunk_id=c.id AND x.selection=?
                WHERE f.repo=? AND f.sha=? AND f.strategy=? AND x.chunk_id IS NULL""",
                (config.context_key, *scope)).fetchall()
        for file in files:
            with self.catalog.connection() as db:
                rows = db.execute("SELECT id,start_byte,end_byte,context FROM kb_chunks WHERE file_key=?",
                                  (file["file_key"],)).fetchall()
                facts = json.loads(db.execute("SELECT facts FROM kb_files WHERE file_key=?", (file["file_key"],)).fetchone()[0])
            source = self.blob(scope[0], file["blob"])
            contexts = list(build_contexts(rows, facts, source, config))
            with self.catalog.connection() as db:
                db.executemany("INSERT OR IGNORE INTO kb_contexts VALUES(?,?,?,?)",
                               ((ident, config.context_key, context, fingerprint) for ident, context, fingerprint in contexts))

    def limits(self, repo, config, db):
        row = db.execute("SELECT token_budget,cost_budget FROM kb_repo_limits WHERE repo=?", (repo,)).fetchone()
        if row:
            # -1 encodes an explicit unlimited override in the existing NOT NULL ledger settings.
            tokens = None if row[0] == -1 or config.token_budget is None else max(row[0], config.token_budget)
            return replace(config, token_budget=tokens, cost_budget=max(row[1], config.cost_budget))
        return config

    def increase_limits(self, repo, config, tokens, cost):
        if ((tokens is not None and (type(tokens) is not int or not 0 <= tokens < 2**63)) or type(cost) not in (int, float)
                or not 0 <= cost <= sys.float_info.max or not math.isfinite(cost)):
            raise ValueError("Enter valid token and dollar limits.")
        with self.catalog.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.limits(repo, config, db)
            if (tokens is not None and (current.token_budget is None or tokens < current.token_budget)) or cost < current.cost_budget:
                raise ValueError("Limits can only increase. Refresh to see the current limits.")
            db.execute("INSERT OR REPLACE INTO kb_repo_limits VALUES(?,?,?)", (repo, -1 if tokens is None else tokens, cost))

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
            return [dict(r) for r in db.execute(SELECT + clause, (config.context_key, config.profile, *scope, *params))]

    def chunk_page(self, scope, config, query, summarized, offset):
        # Both the count and page use the same revision, strategy and model profile.
        where = ""
        params = [config.context_key, config.profile, *scope]
        if query:
            where += " AND (instr(lower(f.path), lower(?)) OR instr(lower(c.symbol), lower(?)))"
            params.extend((query, query))
        if summarized:
            where += " AND s.status='success'"
        with self.catalog.connection() as db:
            base = CHUNK_FROM + where
            total = db.execute("SELECT count(*)" + base, params).fetchone()[0]
            rows = db.execute(
                """SELECT c.id,f.path,c.symbol,c.kind,c.part,c.start_line,c.end_line,
                s.status AS summary_status"""
                + base
                + " ORDER BY f.path,c.start_byte,c.id LIMIT 25 OFFSET ?",
                (*params, offset),
            )
            return total, [dict(row) for row in rows]

    def last_failure(self, scope, config):
        with self.catalog.connection() as db:
            row = db.execute(
                """SELECT m.status FROM kb_attempts a JOIN kb_attempt_chunks m ON m.attempt_id=a.id
                LEFT JOIN kb_request_metrics t ON t.attempt=a.id
                JOIN kb_chunks c ON c.id=m.chunk_id JOIN kb_files f USING(file_key)
                JOIN kb_context_options x ON x.chunk_id=c.id AND x.selection=?
                JOIN kb_summaries s ON s.repo=f.repo AND s.content_hash=c.content_hash
                    AND s.context_hash=x.context_hash AND s.profile=?
                WHERE f.repo=? AND f.sha=? AND f.strategy=? AND s.status='failed'
                    AND (t.profile=? AND t.selection=? OR t.profile IS NULL AND ?='minimal')
                    AND a.model=? AND a.prompt_version=? AND m.status NOT IN ('running','success')
                ORDER BY a.id DESC LIMIT 1""",
                (config.context_key, config.profile, *scope, config.profile, config.context_key, config.context_mode, config.model, config.prompt_version),
            ).fetchone()
        return row[0] if row else None

    def file_data(self, key):
        with self.catalog.connection() as db:
            row = db.execute("SELECT facts,comments FROM kb_files WHERE file_key=?", (key,)).fetchone()
        return json.loads(row[0]), json.loads(row[1])

    def preview(self, scope, config):
        self.prepare_context(scope, config)
        with self.catalog.connection() as db:
            config = self.limits(scope[0], config, db)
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
                (SELECT count(*) FROM kb_attempts WHERE repo=? AND status NOT IN ('success','running'))
                FROM repository_spend WHERE repo=?""",
                (scope[0],scope[0]),
            ).fetchone()
            rows = db.execute(
                "SELECT c.id,c.file_key,x.context,c.content_hash,x.context_hash,c.start_byte,c.end_byte,s.description,"
                "s.status AS summary_status" + CHUNK_FROM + " ORDER BY f.path,c.start_byte,c.id",
                (config.context_key, config.profile, *scope),
            ).fetchall()
        groups, oversized = plan_requests(rows, config)
        inp = out = 0
        for group in groups:
            inputs, _, outputs = estimate(group, config)
            inp += inputs
            out += outputs
        available_tokens = None if config.token_budget is None else max(0, config.token_budget - usage[0] - usage[2])
        available_cost = max(0, config.cost_budget - usage[1] - usage[3])
        # Workers split groups down to singletons. Every singleton has the same output
        # allowance, so the one with least input is cheapest in both tokens and dollars.
        smallest = min((reservation([row], config) for group in groups for row in group), default=None)
        shortfalls = []
        if smallest:
            tokens, cost = smallest
            if available_tokens is not None and tokens > available_tokens:
                shortfalls.append(f"{tokens:,} tokens ({available_tokens:,} available)")
            if cost > available_cost:
                shortfalls.append(f"${cost:.6f} (${available_cost:.6f} available)")
        block_reason = "The smallest pending request needs " + " and ".join(shortfalls) + "." if shortfalls else None
        return dict(
            status=job[0] if job else "new",
            files=total,
            parsed=counts.get("parsed", 0),
            skipped=counts.get("skipped", 0),
            parse_failures=counts.get("failed", 0),
            chunks=len(rows),
            summaries=sum(row["summary_status"] == "success" for row in rows),
            summary_failures=sum(row["summary_status"] == "failed" for row in rows),
            budget_deferred=sum(row["summary_status"] == "budget" for row in rows),
            estimated_requests=len(groups),
            planned_chunks=sum(map(len, groups)),
            oversized_chunks=len(oversized),
            enrichment_mode=config.mode,
            context_mode=config.context_mode,
            available_tokens=available_tokens,
            available_cost=available_cost,
            budget_block_reason=block_reason,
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
                config.profile, config.context_key,
                config.cost_budget,
                config.token_budget,
                config.group_size, config.group_input_tokens, config.group_output_tokens, config.retries,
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

    def reserve(self, rows, config):
        tokens, cost = reservation(rows, config)
        anchor = rows[0]
        with self.catalog.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            spent = db.execute(
                """SELECT coalesce(sum(reserved_tokens+input_tokens+output_tokens),0),
                coalesce(sum(reserved_cost+usage_cost),0) FROM repository_spend WHERE repo=?""",
                (anchor["repo"],),
            ).fetchone()
            if (config.token_budget is not None and spent[0] + tokens > config.token_budget) or spent[1] + cost > config.cost_budget:
                if len(rows) == 1:
                    self.summary(db, anchor, config, "budget")
                return None
            attempt = db.execute(
                """INSERT INTO kb_attempts(repo,chunk_id,model,prompt_version,status,reserved_tokens,reserved_cost)
                VALUES(?,?,?,?,'running',?,?)""",
                (anchor["repo"], anchor["id"], config.model, config.prompt_version, tokens, cost),
            ).lastrowid

            db.execute("INSERT INTO kb_request_metrics(attempt,profile,selection) VALUES(?,?,?)", (attempt, config.profile, config.context_key))
            for row in rows:
                self.summary(db, row, config, "running")
                db.execute("INSERT INTO kb_attempt_chunks VALUES(?,?,'running')", (attempt, row["id"]))
            return attempt

    def finish(self, attempt, rows, config, valid, status, usage, *, uncertain=False, latency_ms=None):
        # Settle the provider charge once and checkpoint all independently validated chunks.
        inputs, outputs = usage or (0, 0)
        with self.catalog.connection() as db:
            db.execute(
                """UPDATE kb_attempts SET status=?,input_tokens=?,output_tokens=?,usage_cost=?,
                reserved_tokens=CASE WHEN ? THEN reserved_tokens ELSE 0 END,
                reserved_cost=CASE WHEN ? THEN reserved_cost ELSE 0 END,finished_at=CURRENT_TIMESTAMP WHERE id=?""",
                (
                    status,
                    inputs,
                    outputs,
                    config.price(inputs, outputs),
                    uncertain,
                    uncertain,
                    attempt,
                ),
            )
            db.execute("UPDATE kb_request_metrics SET latency_ms=? WHERE attempt=?", (latency_ms, attempt))
            for row in rows:
                description = valid.get(row["id"])
                member_status = "success" if description is not None else status
                db.execute("UPDATE kb_attempt_chunks SET status=? WHERE attempt_id=? AND chunk_id=?",
                           (member_status, attempt, row["id"]))
                self.summary(db, row, config, "success" if description is not None else "failed", description)

    def attempts(self, chunk_id, config=None):
        with self.catalog.connection() as db:
            where = "WHERE m.chunk_id=?"
            params = [chunk_id]
            if config:
                where += """ AND a.model=? AND a.prompt_version=? AND
                    ((t.profile=? AND t.selection=?) OR (t.profile IS NULL AND ?='minimal'))"""
                params.extend((config.model, config.prompt_version, config.profile, config.context_key, config.context_mode))
            return [
                dict(r)
                for r in db.execute(
                    """SELECT m.status,model,prompt_version,input_tokens,output_tokens,
                    usage_cost,reserved_tokens,started_at,finished_at FROM kb_attempts a JOIN kb_attempt_chunks m ON m.attempt_id=a.id
                    LEFT JOIN kb_request_metrics t ON t.attempt=a.id """ + where + " ORDER BY a.id DESC LIMIT 10",
                    params,
                )
            ]

    def recover(self, repo):
        # Only run while holding the repository job lock. Keep unresolved spend reserved.
        with self.catalog.connection() as db:
            db.execute(
                "UPDATE kb_attempt_chunks SET status='unknown' WHERE status='running' AND attempt_id IN "
                "(SELECT id FROM kb_attempts WHERE repo=? AND status='running')", (repo,)
            )
            db.execute(
                "UPDATE kb_attempts SET status='unknown',finished_at=CURRENT_TIMESTAMP WHERE repo=? AND status='running'",
                (repo,),
            )
            db.execute(
                "UPDATE kb_summaries SET status='failed',updated_at=CURRENT_TIMESTAMP WHERE repo=? AND status='running'",
                (repo,),
            )
