"""Line identities and context accounting for immutable, review-scoped source reads."""


def identity(result):
    key = result.get("repository_id"), result.get("commit_sha"), result.get("path")
    return key if all(key) else None


def read_lines(call):
    result = call.get("result", {})
    key = identity(result)
    if call["name"] != "read_file" or not result.get("ok") or not key:
        return set()
    return {(*key, row["line"]) for row in result.get("items", []) if type(row.get("line")) is int}


def overlap(calls, call):
    current = read_lines(call)
    if not current:
        return {}
    prior = set()
    refs = []
    for old in calls:
        if old is call:
            break
        common = current.intersection(read_lines(old))
        if common:
            prior.update(common)
            refs.append(old["id"])
    return dict(overlap_rows=len(prior), new_rows=len(current - prior), overlapping_ids=refs)


def share_rows(entry, call, owners):
    """Reference lines already serialized elsewhere in this same packet."""
    key = identity(call["result"]) if call["name"] == "read_file" else None
    if not key or not entry.get("items"):
        return entry
    rows = []
    ranges = []
    for row in entry["items"]:
        line = row["line"]
        owner = owners.get((*key, line))
        if owner is None:
            rows.append(row)
        elif ranges and ranges[-1]["id"] == owner and ranges[-1]["end_line"] == line - 1:
            ranges[-1]["end_line"] = line
        else:
            ranges.append(dict(id=owner, start_line=line, end_line=line))
    return dict(entry, items=rows, **({"shared_ranges": ranges} if ranges else {}))
