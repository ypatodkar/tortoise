"""Read-only interface to existing structural chunks, optional summaries, and Git."""

import json
from functools import lru_cache
from itertools import groupby

from backend.knowledge.structure import clean


class MissingChunks(ValueError):
    pass


class KnowledgeSource:
    def __init__(self, knowledge):
        self.knowledge = knowledge

    def manifest(self, scope):
        self.knowledge.initialize()
        with self.knowledge.db.catalog.connection() as db:
            db.execute("BEGIN")
            job = db.execute(
                "SELECT status FROM kb_jobs WHERE repo=? AND sha=? AND strategy=?",
                (scope.repo, scope.sha, scope.strategy),
            ).fetchone()
            if not job or job[0] == "indexing":
                raise MissingChunks(
                    "Finish building the structural knowledge base for this snapshot first."
                )
            rows = db.execute(
                """SELECT c.id AS chunk_id,c.file_key,c.start_byte,c.end_byte,c.start_line,c.end_line,
                c.symbol,c.kind,c.content_hash,f.path,f.blob,f.language,s.description AS summary
                FROM kb_files f JOIN kb_chunks c USING(file_key)
                LEFT JOIN kb_context_options x ON x.chunk_id=c.id AND x.selection=?
                LEFT JOIN kb_summaries s ON s.repo=f.repo AND s.content_hash=c.content_hash
                  AND s.context_hash=x.context_hash AND s.profile=? AND s.status='success'
                WHERE f.repo=? AND f.sha=? AND f.strategy=? ORDER BY f.path,c.start_byte,c.id""",
                (scope.selection, scope.profile, scope.repo, scope.sha, scope.strategy),
            )
            result = []
            for key, group in groupby(rows, key=lambda r: r["file_key"]):
                facts = json.loads(
                    db.execute("SELECT facts FROM kb_files WHERE file_key=?", (key,)).fetchone()[0]
                )
                identifiers = [f for f in facts if f["kind"] == "identifier" and f.get("name")]
                for row in group:
                    doc = dict(row)
                    summary = json.loads(doc.pop("summary") or "{}")
                    doc.update(
                        description=summary.get("description", ""),
                        keywords=summary.get("keywords", []),
                        identifiers=list(
                            dict.fromkeys(
                                f["name"]
                                for f in identifiers
                                if row["start_byte"] <= f["start_byte"]
                                and f["end_byte"] <= row["end_byte"]
                            )
                        ),
                    )
                    result.append(doc)
            return result

    def reader(self, scope):
        @lru_cache(maxsize=4)
        def file(blob, key):
            _, comments = self.knowledge.db.file_data(key)
            return self.knowledge.blob(scope.repo, blob), comments

        def read(doc):
            blob, comments = file(doc["blob"], doc["file_key"])
            a, b = doc["start_byte"], doc["end_byte"]
            return blob[a:b].decode(), clean(blob, comments, a, b).decode()

        return read
