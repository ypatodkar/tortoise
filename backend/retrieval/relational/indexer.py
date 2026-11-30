"""Transactional publication. Unchanged consumers watch successful and missing import candidates."""

import json
import time
from dataclasses import asdict

from backend.knowledge.structure import digest
from observability.tracing import Operation, operation
from . import graph, symbols
from .resolver import Resolver


class KnowledgeFiles:
    def __init__(self, kb):
        self.kb = kb

    def manifest(self, scope):
        self.kb.initialize()
        with self.kb.db.catalog.connection() as db:
            db.execute("BEGIN")
            args = (scope.repo, scope.sha, scope.strategy)
            job = db.execute(
                "SELECT status FROM kb_jobs WHERE repo=? AND sha=? AND strategy=?", args
            ).fetchone()
            if not job or job[0] == "indexing":
                raise ValueError("Finish the structural index for this snapshot first.")
            files = {
                r["path"]: {**dict(r), "chunks": []}
                for r in db.execute(
                    """SELECT path,blob,language,file_key FROM kb_files
                  WHERE repo=? AND sha=? AND strategy=? AND status='parsed' AND language IN ('Python','JavaScript') ORDER BY path""",
                    args,
                )
            }
            rows = db.execute(
                """SELECT c.id AS chunk_id,c.start_byte,c.end_byte,c.start_line,c.end_line,c.kind,c.symbol,c.parent,c.part,
                c.content_hash,f.path,f.language,s.description AS summary FROM kb_chunks c JOIN kb_files f USING(file_key)
                LEFT JOIN kb_context_options x ON x.chunk_id=c.id AND x.selection=?
                LEFT JOIN kb_summaries s ON s.repo=f.repo AND s.content_hash=c.content_hash AND s.context_hash=x.context_hash
                    AND s.profile=? AND s.status='success'
                WHERE f.repo=? AND f.sha=? AND f.strategy=? AND f.status='parsed' AND f.language IN ('Python','JavaScript')
                ORDER BY f.path,c.start_byte,c.end_byte,c.id""",
                (scope.selection, scope.profile, *args),
            )
            for row in rows:
                doc = dict(row)
                summary = json.loads(doc.pop("summary") or "{}")
                files[doc["path"]]["chunks"].append(
                    dict(
                        **doc,
                        description=summary.get("description", ""),
                        keywords=summary.get("keywords", []),
                    )
                )
            return files

    def facts(self, file):
        return self.kb.db.file_data(file["file_key"])[0]

    def blob(self, repo, oid):
        return self.kb.blob(repo, oid)


def linked_chunks(node, chunks):
    matches = [
        c for c in chunks if c["end_byte"] > node["start_byte"] and c["start_byte"] < node["end_byte"]
    ]
    own = [c for c in matches if c["symbol"] == node["qualified"]]
    if own:
        return [c["chunk_id"] for c in own]
    # Variables and imports belong to the smallest containing structural symbol.
    if node["kind"] == "module":
        return []
    enclosing = [c for c in matches if c["start_byte"] <= node["start_byte"] < c["end_byte"]]
    return (
        [min(enclosing, key=lambda c: c["end_byte"] - c["start_byte"])["chunk_id"]] if enclosing else []
    )


def synchronize(store, source, scope):
    start = time.perf_counter()
    manifest = source.manifest(scope)
    key = scope.key
    with store.open(scope, True) as db:
        # Seed a new snapshot inside the same transaction; only verified unchanged memberships survive.
        if not db.execute("SELECT 1 FROM publications WHERE scope=?", (key,)).fetchone():
            prior = db.execute(
                "SELECT scope FROM publications WHERE json_extract(identity,'$.strategy')=? ORDER BY rowid DESC LIMIT 1",
                (scope.strategy,),
            ).fetchone()
            if prior:
                for table, columns in (
                    ("r_files", "path,blob,version,chunks_hash"),
                    ("r_nodes", "id,path,name,qualified,kind,data"),
                    (
                        "r_edges",
                        "id,path,src,dst,type,status,evidence,start_byte,end_byte,start_line,end_line",
                    ),
                    ("r_chunks", "id,path,data"),
                    ("watches", "owner,candidate"),
                ):
                    db.execute(
                        f"INSERT INTO {table} SELECT ?,{columns} FROM {table} WHERE scope=?",
                        (key, prior[0]),
                    )
        previous = {r["path"]: r for r in db.execute("SELECT * FROM files")}
        removed = set(previous) - manifest.keys()
        changed = set(removed)
        irs = {}
        extracted = 0
        with operation(Operation.REL_SYMBOLS) as span:
            for i, (path, file) in enumerate(manifest.items(), 1):
                blob = file["blob"]
                row = db.execute(
                    "SELECT ir FROM artifacts WHERE path=? AND blob=? AND version=?",
                    (path, blob, symbols.VERSION),
                ).fetchone()
                if row:
                    ir = json.loads(row[0])
                else:
                    ir = symbols.extract(
                        path, file["language"], source.blob(scope.repo, blob), source.facts(file)
                    )
                    db.execute(
                        "INSERT INTO artifacts VALUES(?,?,?,?)",
                        (path, blob, symbols.VERSION, json.dumps(ir)),
                    )
                    extracted += 1
                irs[path] = ir
                signature = digest(file["chunks"])
                old = previous.get(path)
                if old and (old["version"], old["blob"], old["chunks_hash"]) == (
                    symbols.VERSION,
                    blob,
                    signature,
                ):
                    continue
                if not old or (old["version"], old["blob"]) != (symbols.VERSION, blob):
                    changed.add(path)
                db.execute(
                    "INSERT OR REPLACE INTO r_files VALUES(?,?,?,?,?)",
                    (key, path, blob, symbols.VERSION, signature),
                )
                for t in ("r_nodes", "r_chunks"):
                    db.execute(f"DELETE FROM {t} WHERE scope=? AND path=?", (key, path))
                owners = {s["id"]: s["qualified"] for s in ir["nodes"]}
                for s in ir["nodes"]:
                    data = dict(
                        **s,
                        lexical_scope=owners.get(s["owner"], "<module>"),
                        chunk_ids=linked_chunks(s, file["chunks"]),
                    )
                    db.execute(
                        "INSERT INTO r_nodes VALUES(?,?,?,?,?,?,?)",
                        (key, s["id"], path, s["name"], s["qualified"], s["kind"], json.dumps(data)),
                    )
                db.executemany(
                    "INSERT INTO r_chunks VALUES(?,?,?,?)",
                    ((key, c["chunk_id"], path, json.dumps(c)) for c in file["chunks"]),
                )
                if i % 12 == 0:
                    store.job(scope, "indexing", i, len(manifest))
            span.item_count = extracted
        for path in removed:
            for t in ("r_nodes", "r_files", "r_chunks"):
                db.execute(f"DELETE FROM {t} WHERE scope=? AND path=?", (key, path))
        affected = set(changed)
        for path in changed:
            affected.update(
                r[0]
                for r in db.execute(
                    "SELECT owner FROM watches WHERE scope=? AND candidate=?", (key, path)
                )
            )
        resolver = Resolver(irs)
        with operation(Operation.REL_GRAPH) as span, operation(Operation.REL_RESOLVE) as resolution:
            for path in sorted(affected):
                db.execute("DELETE FROM r_edges WHERE scope=? AND path=?", (key, path))
                db.execute("DELETE FROM watches WHERE scope=? AND owner=?", (key, path))
                if path not in irs:
                    continue
                resolver.watched = set()
                db.executemany(
                    "INSERT OR IGNORE INTO r_edges VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    ((key, *e) for e in graph.construct(path, irs[path], resolver)),
                )
                db.executemany(
                    "INSERT INTO watches VALUES(?,?,?)", ((key, path, w) for w in resolver.watched)
                )
            counts = dict(db.execute("SELECT type,count(*) FROM edges GROUP BY type"))
            refs = dict(
                db.execute(
                    "SELECT status,count(*) FROM edges WHERE type NOT IN ('CONTAINS','DEFINES') GROUP BY status"
                )
            )
            resolution.resolved_count = refs.get("resolved", 0)
            resolution.unresolved_count = refs.get("unresolved", 0)
            span.item_count = sum(counts.values())
        payload = db.execute("""SELECT
            (SELECT coalesce(sum(length(CAST(data AS BLOB))),0) FROM nodes) +
            (SELECT coalesce(sum(length(CAST(data AS BLOB))),0) FROM chunks) +
            (SELECT coalesce(sum(length(id)+length(path)+length(src)+coalesce(length(dst),0)+
                    length(type)+length(status)+length(CAST(evidence AS BLOB))+32),0) FROM edges) +
            (SELECT coalesce(sum(length(CAST(a.ir AS BLOB))),0) FROM files f JOIN artifacts a USING(path,blob,version))
            """).fetchone()[0]
        stats = dict(
            payload_bytes=payload,
            files=len(manifest),
            symbols=db.execute("SELECT count(*) FROM nodes").fetchone()[0],
            references=sum(refs.values()),
            relationships={k: counts.get(k, 0) for k in graph.TYPES},
            resolutions={k: refs.get(k, 0) for k in graph.STATUSES},
            duration_ms=(time.perf_counter() - start) * 1000,
            extracted_files=extracted,
            relinked_files=len(affected - removed),
            removed_files=len(removed),
            updated_at=time.time(),
        )
        db.execute(
            "INSERT OR REPLACE INTO publications VALUES(?,?,?)",
            (key, json.dumps(asdict(scope)), json.dumps(stats)),
        )
        store.prune(db)
    return stats
