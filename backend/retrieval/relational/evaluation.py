"""Human-authored, commit-bound ground truth using source locations instead of graph IDs."""

import json
import time
from .graph import TYPES, STATUSES
from .retriever import OPERATIONS

MODES = ("definitions", "get_callers", "get_callees", "get_dependencies", "resolution")


def string(v, limit=1024):
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise ValueError("Supply a nonempty label or source location.")
    return v.strip()


def loc(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a symbol location.")
    result = dict(path=string(data.get("path")), qualified=string(data.get("qualified")))
    line = data.get("start_line")
    if line is not None:
        if type(line) is not int or line < 1:
            raise ValueError("Invalid source line.")
        result["start_line"] = line
    return result


def save(db, sha, case):
    if not isinstance(case, dict):
        raise ValueError("Expected a judgment.")
    label = string(case.get("label"), 200)
    mode = case.get("mode")
    if mode not in MODES:
        raise ValueError("Unknown judgment type.")
    data = dict(label=label, mode=mode)
    if mode == "resolution":
        site = case.get("site")
        if (
            not isinstance(site, dict)
            or site.get("type") not in TYPES[2:]
            or type(site.get("start_byte")) is not int
            or site["start_byte"] < 0
        ):
            raise ValueError("Select an exact reference site.")
        data["site"] = dict(
            path=string(site.get("path")),
            type=site["type"],
            start_byte=site["start_byte"],
            evidence=string(site.get("evidence")),
            source=loc(site.get("source")),
        )
        status = case.get("status")
        if status not in STATUSES:
            raise ValueError("Choose the expected resolution.")
        data.update(
            status=status, target=loc(case.get("target")) if status in ("resolved", "inferred") else None
        )
    else:
        if mode == "definitions":
            data["path"] = string(case.get("path"))
            data["kind"] = string(case.get("kind", "function"))
            if data["kind"] not in (
                "function",
                "class",
                "method",
                "variable",
                "import",
                "parameter",
                "module",
                "component",
            ):
                raise ValueError("Unknown definition type.")
        else:
            data["anchor"] = loc(case.get("anchor"))
        targets = case.get("expected")
        if not isinstance(targets, list) or len(targets) > 500:
            raise ValueError("Supply the complete expected set of symbols.")
        data["expected"] = [loc(t) for t in targets]
        if len(set(map(lambda x: json.dumps(x, sort_keys=True), data["expected"]))) != len(targets):
            raise ValueError("Duplicate expected location.")
    db.execute("INSERT OR REPLACE INTO judgments VALUES(?,?,?)", (sha, label, json.dumps(data)))


def cases(db, sha):
    return [
        json.loads(r[0])
        for r in db.execute("SELECT data FROM judgments WHERE sha=? ORDER BY label", (sha,))
    ]


def matches(actual, expected):
    return all(actual.get(k) == v for k, v in expected.items())


def nodes_at(db, loc):
    return [
        s
        for (raw,) in db.execute(
            "SELECT data FROM nodes WHERE path=? AND qualified=?", (loc["path"], loc["qualified"])
        )
        if matches(s := json.loads(raw), loc)
    ]


def evaluate(db, sha):
    labels = cases(db, sha)
    if not labels:
        raise ValueError("Save a manually labeled graph case before evaluation.")
    counts = {k: [0, 0, 0] for k in ("symbols", "relationships")}
    correct = total = 0
    details = []
    elapsed = 0
    for c in labels:
        start = time.perf_counter()
        mode = c["mode"]
        valid = True
        if mode == "resolution":
            site = c["site"]
            anchors = nodes_at(db, site["source"])
            rows = (
                []
                if len(anchors) != 1
                else db.execute(
                    """SELECT e.status,n.data FROM edges e LEFT JOIN nodes n ON n.id=e.dst
                WHERE e.path=? AND e.type=? AND e.start_byte=? AND e.evidence=? AND e.src=?""",
                    (site["path"], site["type"], site["start_byte"], site["evidence"], anchors[0]["id"]),
                ).fetchall()
            )
            ok = (
                len(rows) == 1
                and rows[0][0] == c["status"]
                and (not c["target"] or rows[0][1] and matches(json.loads(rows[0][1]), c["target"]))
            )
            correct += int(bool(ok))
            total += 1
            details.append(dict(label=c["label"], correct=bool(ok)))
        else:
            if mode == "definitions":
                found = [
                    json.loads(r[0])
                    for r in db.execute(
                        "SELECT data FROM nodes WHERE path=? AND kind=?", (c["path"], c["kind"])
                    )
                ]
            else:
                anchors = nodes_at(db, c["anchor"])
                valid = len(anchors) == 1
                direction, types = OPERATIONS[mode]
                col, other = ("src", "dst") if direction == "outgoing" else ("dst", "src")
                found = (
                    []
                    if not valid
                    else [
                        json.loads(r[0])
                        for r in db.execute(
                            f"""SELECT n.data FROM nodes n WHERE id IN
                    (SELECT {other} FROM edges WHERE {col}=? AND type IN ({",".join("?" for _ in types)}))""",
                            (anchors[0]["id"], *types),
                        )
                    ]
                )
            unmatched = list(found)
            hits = 0
            for expected in sorted(c["expected"], key=len, reverse=True):
                i = next((i for i, s in enumerate(unmatched) if matches(s, expected)), None)
                if i is not None:
                    hits += 1
                    unmatched.pop(i)
            group = counts["symbols" if mode == "definitions" else "relationships"]
            for i, n in enumerate((hits, len(found), len(c["expected"]))):
                group[i] += n
            details.append(
                dict(
                    label=c["label"],
                    matched=hits,
                    returned=len(found),
                    expected=len(c["expected"]),
                    unique_anchor=valid,
                )
            )
        elapsed += (time.perf_counter() - start) * 1000
    statuses = dict(
        db.execute(
            "SELECT status,count(*) FROM edges WHERE type NOT IN ('DEFINES','CONTAINS') GROUP BY status"
        )
    )
    denom = sum(statuses.values())
    return dict(
        **{
            k: dict(precision=h / a if a else None, recall=h / b if b else None)
            for k, (h, a, b) in counts.items()
        },
        resolution_accuracy=correct / total if total else None,
        resolution_coverage=(statuses.get("resolved", 0) + statuses.get("inferred", 0)) / denom
        if denom
        else None,
        latency_ms=elapsed / len(labels),
        cases=details,
    )
