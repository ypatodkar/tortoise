"""Symbol search, definition inspection and graph-neighborhood queries."""

import json
import time
from .graph import TYPES, STATUSES, traverse
from observability.tracing import Operation, operation

OPERATIONS = {
    "find_references": ("incoming", ("REFERENCES", "CALLS", "INHERITS")),
    "get_callers": ("incoming", ("CALLS",)),
    "get_callees": ("outgoing", ("CALLS",)),
    "get_imports": ("outgoing", ("IMPORTS",)),
    "get_importers": ("incoming", ("IMPORTS",)),
    "get_dependencies": ("outgoing", ("IMPORTS", "CALLS", "REFERENCES", "INHERITS")),
    "get_dependents": ("incoming", ("IMPORTS", "CALLS", "REFERENCES", "INHERITS")),
    "get_related_context": ("both", TYPES),
}


def bounded(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be between {low} and {high}.")
    return value


def filters(values, allowed):
    if (
        not isinstance(values, (list, tuple))
        or not values
        or any(not isinstance(x, str) or x not in allowed for x in values)
    ):
        raise ValueError("Unknown or empty graph filter.")
    return tuple(dict.fromkeys(values))


def ident(v):
    if not isinstance(v, str) or len(v) != 64:
        raise ValueError("Invalid graph identifier.")
    return v


def node(db, sid):
    row = db.execute("SELECT data FROM nodes WHERE id=?", (ident(sid),)).fetchone()
    if not row:
        raise ValueError("Symbol not found in this snapshot.")
    return json.loads(row[0])


class Reader:
    def __init__(self, db, source, scope):
        self.db, self.source, self.scope = db, source, scope
        self.blobs = {}

    def excerpt(self, path, start, end):
        if path not in self.blobs:
            oid = self.db.execute("SELECT blob FROM files WHERE path=?", (path,)).fetchone()[0]
            self.blobs[path] = self.source.blob(self.scope.repo, oid)
        return self.blobs[path][start:end].decode("utf-8", errors="replace")

    def chunk(self, cid):
        if not isinstance(cid, str) or len(cid) > 256:
            raise ValueError("Invalid chunk identifier.")
        row = self.db.execute("SELECT data FROM chunks WHERE id=?", (cid,)).fetchone()
        if not row:
            raise ValueError("Chunk not found in this snapshot.")
        c = json.loads(row[0])
        return dict(**c, original=self.excerpt(c["path"], c["start_byte"], c["end_byte"]))

    def definition(self, s):
        end = min(s["end_byte"], s["start_byte"] + 16000)
        return dict(
            **s,
            original=self.excerpt(s["path"], s["start_byte"], end),
            truncated=end < s["end_byte"],
            chunk=self.chunk(s["chunk_ids"][0]) if s["chunk_ids"] else None,
        )


def query(db, source, scope, body):
    with operation(Operation.REL_TRAVERSE) as span:
        start = time.perf_counter()
        op = body.get("operation", "find_symbol")
        limit = bounded(body.get("limit", 20), 1, 100, "Result limit")
        read = Reader(db, source, scope)
        if op == "starting_symbols":
            # Rank the same 50 sites the initial map can display. Large functions may only
            # reach local targets beyond that window, producing a dead-end first view.
            rows = db.execute(
                """WITH sites AS (
                       SELECT src,dst,row_number() OVER (
                           PARTITION BY src ORDER BY path,start_byte,id
                       ) AS position FROM edges WHERE type='CALLS'
                   ), calls AS (
                       SELECT src,count(DISTINCT dst) AS targets FROM sites
                       WHERE position<=50 AND dst IS NOT NULL AND src<>dst GROUP BY src
                   )
                   SELECT n.data FROM nodes n LEFT JOIN calls c ON c.src=n.id
                   ORDER BY coalesce(c.targets,0) DESC,
                     n.kind IN ('function','class','method','component') DESC,
                     n.kind='module' DESC,n.path,n.qualified,n.id LIMIT ?""",
                (limit,),
            )
            result = dict(nodes=[json.loads(row[0]) for row in rows])
        elif op == "find_symbol":
            q = body.get("query", "")
            if not isinstance(q, str) or len(q) > 512:
                raise ValueError("Enter a symbol or path of up to 512 characters.")
            pattern = "%" + q.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
            rows = db.execute(
                """SELECT data FROM nodes WHERE qualified LIKE ? ESCAPE '!' OR path LIKE ? ESCAPE '!'
                 ORDER BY (path=? AND kind='module') DESC, (name=? COLLATE NOCASE) DESC, (qualified=? COLLATE NOCASE) DESC,
                    kind IN ('function','class','method') DESC,path,qualified,id LIMIT ?""",
                (pattern, pattern, q, q, q, limit),
            )
            result = dict(nodes=[json.loads(r[0]) for r in rows])
        elif op == "get_evidence":
            row = db.execute("SELECT * FROM edges WHERE id=?", (ident(body.get("edge_id")),)).fetchone()
            if not row:
                raise ValueError("Relationship not found in this snapshot.")
            result = dict(
                edge=dict(row),
                original=read.excerpt(
                    row["path"], row["start_byte"], min(row["end_byte"], row["start_byte"] + 4000)
                ),
                truncated=row["end_byte"] - row["start_byte"] > 4000,
            )
        elif op == "get_chunk":
            result = dict(chunk=read.chunk(body.get("chunk_id")))
        elif op == "get_definition":
            result = dict(definition=read.definition(node(db, body.get("symbol_id"))))
        elif isinstance(op, str) and op in OPERATIONS:
            s = node(db, body.get("symbol_id"))
            direction, types = OPERATIONS[op]
            direction = body.get("direction", direction)
            if direction not in ("incoming", "outgoing", "both"):
                raise ValueError("Invalid traversal direction.")
            types = filters(body.get("types", types), TYPES)
            statuses = filters(body.get("statuses", STATUSES), STATUSES)
            depth = bounded(body.get("depth", 1), 1, 5, "Depth")
            max_edges = bounded(body.get("max_edges", limit), 1, 100, "Edge limit")
            max_nodes = bounded(body.get("max_nodes", max_edges + 1), 1, 101, "Node limit")
            edges, paths, node_count, limits_hit = traverse(
                db, s["id"], direction, types, statuses, depth, max_nodes, max_edges
            )
            ids = {m["node_id"] for m in edges if m["node_id"]}
            nodes = [
                dict(node(db, i), distance=len(paths[i]), relationship_path=paths[i])
                for i in sorted(ids)
            ]
            result = dict(
                selected=dict(s, distance=0, relationship_path=[]),
                matches=edges,
                nodes=nodes,
                traversal=dict(
                    depth=depth,
                    direction=direction,
                    max_nodes=max_nodes,
                    max_edges=max_edges,
                    node_count=node_count,
                    edge_count=len(edges),
                    limited_by=sorted(limits_hit),
                ),
            )
            if body.get("include_source") is True:
                result["nodes"] = [read.definition(n) for n in result["nodes"]]
        else:
            raise ValueError("Unknown relational operation.")
        span.latency_ms = (time.perf_counter() - start) * 1000
        span.item_count = len(result.get("matches", result.get("nodes", [1])))
        return dict(**result, latency_ms=span.latency_ms, repo=scope.repo, sha=scope.sha)
