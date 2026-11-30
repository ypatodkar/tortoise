"""Evidenced edges and bounded, deterministic breadth-first traversal."""

from collections import deque
from backend.knowledge.structure import digest
from observability.tracing import Operation, operation

TYPES = ("DEFINES", "CONTAINS", "IMPORTS", "EXPORTS", "REFERENCES", "CALLS", "INHERITS")
STATUSES = ("resolved", "inferred", "ambiguous", "external", "unresolved")
LOC = ("start_byte", "end_byte", "start_line", "end_line")


def edge(path, source, target, kind, status, evidence, loc):
    return (
        digest(path, source, target, kind, status, evidence, loc["start_byte"], loc["end_byte"]),
        path,
        source,
        target,
        kind,
        status,
        evidence[:512],
        *(loc[k] for k in LOC),
    )


def construct(path, ir, resolver):
    for s in ir["nodes"]:
        if s["owner"]:
            yield edge(path, s["owner"], s["id"], "CONTAINS", "resolved", s["name"], s)
            yield edge(path, s["owner"], s["id"], "DEFINES", "resolved", s["name"], s)
    with operation(Operation.REL_IMPORTS) as span:
        imports = [r for r in ir["refs"] if r["type"] == "IMPORTS"]
        span.item_count = len(imports)
        for r in imports:
            status, target = resolver.reference(path, r)
            yield edge(path, r["src"], target, "IMPORTS", status, r["name"], r)
    for e in ir["exports"]:
        status, target = resolver.exported(path, e["label"], frozenset())
        yield edge(path, ir["module"], target, "EXPORTS", status, e["label"], e)
    for r in ir["refs"]:
        if r["type"] == "IMPORTS":
            continue
        status, target = resolver.reference(path, r)
        yield edge(path, r["src"], target, r["type"], status, r["name"], r)


def traverse(db, seed, direction, types, statuses, depth, max_nodes, max_edges):
    """Return evidence edges and one shortest discovery path per symbol in traversal order."""
    frontier = deque([seed])
    paths = {seed: []}
    emitted = set()
    matches = []
    limits_hit = set()
    node_count = 1  # The seed and each unresolved use-site placeholder occupy a map node.
    columns = {"incoming": ["dst"], "outgoing": ["src"], "both": ["src", "dst"]}[direction]
    while frontier:
        node = frontier.popleft()
        for col in columns:
            other = "dst" if col == "src" else "src"
            sql = f"""SELECT * FROM edges WHERE {col}=? AND type IN ({",".join("?" for _ in types)})
                AND status IN ({",".join("?" for _ in statuses)})"""
            order = " ORDER BY path,start_byte,type,id"
            params = (node, *types, *statuses)
            rows = db.execute(sql + order, params)
            for row in rows:
                if row["id"] in emitted:
                    continue
                endpoint = row[other]
                if node_count == max_nodes and endpoint not in paths:
                    limits_hit.add("nodes")
                    # Continue with edges between admitted symbols, including cycles. Skip
                    # the remaining excluded neighbors within SQLite on high-fanout nodes.
                    allowed = ",".join("?" for _ in paths)
                    rows.execute(sql + f" AND {other} IN ({allowed})" + order, (*params, *paths))
                    continue
                if len(matches) == max_edges:
                    limits_hit.add("edges")
                    return matches, paths, node_count, limits_hit
                emitted.add(row["id"])
                steps = [*paths[node], row["id"]]
                if endpoint not in paths:
                    node_count += 1
                    if endpoint is not None:
                        paths[endpoint] = steps
                        if len(steps) < depth:
                            frontier.append(endpoint)
                matches.append(
                    dict(edge=dict(row), node_id=endpoint, distance=len(steps), relationship_path=steps)
                )
    return matches, paths, node_count, limits_hit
