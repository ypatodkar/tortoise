"""Derive coverage and citations from actual dispatcher results, independently of the model."""


def diff_pages(calls):
    for call in calls:
        if call["name"] == "get_pr_diff" and call.get("result", {}).get("ok"):
            yield call, call["result"]


def coverage(calls, manifest, expected):
    pages = {
        (r["file_index"], c["arguments"].get("line_offset", 0)): r
        for c, r in diff_pages(calls)
        if "file_index" in r
    }
    visited = set()
    for index, f in enumerate(manifest):
        offset = added = removed = 0
        while (index, offset) in pages:
            page = pages[(index, offset)]
            if not page["patch_available"] or any(
                row["text_truncated"] for row in page["items"]
            ):
                break
            added += sum(r["text"].startswith("+") for r in page["items"])
            removed += sum(r["text"].startswith("-") for r in page["items"])
            cursor = page["next"]
            if cursor is None or cursor["file_index"] != index:
                if added == f["additions"] and removed == f["deletions"]:
                    visited.add(index)
                break
            if cursor["line_offset"] <= offset:
                break
            offset = cursor["line_offset"]
    return sorted(visited), len(visited) == len(manifest) == expected


def ground(finding, calls):
    by_id = {c["id"]: c for c in calls}
    ids = list(dict.fromkeys(finding.evidence_ids))
    if (
        not 1 <= len(ids) <= 8
        or not 0 < finding.start_line <= finding.end_line
        or finding.end_line - finding.start_line > 30
        or any(
            not field.strip() or len(field) > 2000
            for field in (finding.issue, finding.impact, finding.suggested_fix)
        )
    ):
        return None
    citations = []
    anchor = None
    for ref in ids:
        c = by_id.get(ref, {})
        r = c.get("result", {})
        if not r.get("ok") or not r["items"]:
            return None
        citations.append(ref)
        if c["name"] != "get_pr_diff":
            continue
        head = finding.revision == "head"
        if r.get("new_path" if head else "old_path") != finding.path:
            continue
        key = "new_line" if head else "old_line"
        rows = {row[key]: row for row in r["items"] if row[key] is not None}
        lines = range(finding.start_line, finding.end_line + 1)
        if all(n in rows and not rows[n]["text_truncated"] for n in lines) and any(
            rows[n]["text"].startswith("+" if head else "-") for n in lines
        ):
            anchor = dict(
                call_id=ref,
                text="\n".join(rows[n]["text"] for n in lines),
                sha=r["head"]["commit_sha"] if head else r["merge_base_sha"],
            )
    if anchor is not None:
        return dict(
            **finding.model_dump(exclude={"evidence_ids"}),
            evidence_ids=citations,
            source=anchor,
        )
    return None
