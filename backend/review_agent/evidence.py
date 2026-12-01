"""Derive coverage and citations from actual dispatcher results, independently of the model."""


def diff_pages(calls):
    for call in calls:
        if call["name"] == "get_pr_diff" and call.get("result", {}).get("ok"):
            yield call, call["result"]


def coverage(calls, manifest, expected):
    if type(expected) is not int or expected < 0 or not isinstance(manifest, list):
        return [], False
    paths = [f.get("path") for f in manifest]
    if any(not isinstance(path, str) or not path for path in paths) or len(set(paths)) != len(paths):
        return [], False
    if expected == 0:
        empty = any(r.get("files_available") == 0 and r.get("items") == []
                    and "file_index" not in r for _, r in diff_pages(calls))
        return [], not manifest and empty
    pages = {
        (r["file_index"], c["arguments"].get("line_offset", 0)): r
        for c, r in diff_pages(calls)
        if "file_index" in r
    }
    visited = [i for i, file in enumerate(manifest) if not page_gap(pages, i, file)]
    return visited, len(visited) == len(manifest) == expected


def page_gap(pages, index, file):
    """Return the first failed invariant, with source-free expected and actual values."""
    offset = added = removed = 0
    while True:
        page = pages.get((index, offset))
        if page is None:
            return dict(condition="contiguous_page", expected=offset, received="missing")
        if (page.get("new_path") or page.get("old_path")) != file["path"]:
            return dict(condition="manifest_path", expected="assigned_file", received="different_file")
        if page.get("patch_available") is not True:
            return dict(condition="patch_available", expected=True, received=False)
        truncated = sum(bool(row["text_truncated"]) for row in page["items"])
        if truncated:
            return dict(condition="untruncated_rows", expected=0, received=truncated)
        added += sum(r["text"].startswith("+") for r in page["items"])
        removed += sum(r["text"].startswith("-") for r in page["items"])
        cursor = page["next"]
        if cursor is None or cursor["file_index"] != index:
            expected = [file["additions"], file["deletions"]]
            if [added, removed] != expected:
                return dict(condition="added_deleted_counts", expected=expected, received=[added, removed])
            return {}
        next_offset = offset + len(page["items"])
        if next_offset <= offset or cursor["line_offset"] != next_offset:
            return dict(condition="advancing_cursor", expected=next_offset, received=cursor["line_offset"])
        offset = next_offset


def assess_evidence(assessment, calls, manifest, presented_diffs, presented_source):
    """Classify citations inside this review. Only complete local diff pages can prove coverage."""
    index = assessment.get("file_index")
    refs = assessment.get("evidence_ids", [])
    note = assessment.get("assessment")
    pages = [c for c, page in diff_pages(calls)
             if page.get("file_index") == index and c["id"] in presented_diffs]
    expected = [c["id"] for c in pages]
    local, supporting, rejected = [], [], []
    result = dict(diff_evidence_ids=local, supporting_evidence_ids=supporting,
                  rejected_evidence_ids=rejected, expected_diff_ids=expected)
    if type(index) is not int or not 0 <= index < len(manifest):
        return result | dict(code="invalid_file_index", recoverable=True)
    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 1000:
        return result | dict(code="invalid_assessment_text", recoverable=True)
    if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
        return result | dict(code="invalid_assessment_schema", recoverable=True)
    sources = {c["id"] for c in calls if c["id"] in presented_source
               and c["name"] in ("get_pr_diff", "read_file", "lexical_search", "semantic_search",
                                 "relational_search", "list_files")
               and c.get("result", {}).get("ok") and c["result"].get("items") and not c.get("reused")}
    for ref in dict.fromkeys(refs):
        if ref in expected:
            local.append(ref)
        elif ref in sources:
            supporting.append(ref)
        else:
            rejected.append(ref)
    if rejected:
        return result | dict(code="invalid_evidence_id", recoverable=True)
    if assessment.get("stage") == "incomplete":
        return result | dict(code=None, recoverable=False)
    verified, _ = coverage([c for c in pages if c["id"] in local], manifest, len(manifest))
    if assessment.get("stage") != "reviewed" or index not in verified:
        available, _ = coverage(pages, manifest, len(manifest))
        cited = {(index, c["arguments"].get("line_offset", 0)): c["result"] for c in pages if c["id"] in local}
        return result | dict(code="missing_diff_coverage", recoverable=index in available,
                             gap=page_gap(cited, index, manifest[index]))
    return result | dict(code=None, recoverable=False)


INCOMPLETE_RESULT = "The final report or its verified diff coverage is missing or inconsistent."


def checked_result(result, expected):
    """Validate the terminal message on its own, before merging any progress defaults."""
    if result.get("status") != "completed":
        return result
    try:
        inspected = result["inspected"]
        findings = result["findings"]
        receipts = result["presented_diff_ids"]
        if isinstance(findings, list) and isinstance(receipts, list) and receipts:
            shown = [c for c in result["calls"] if c["id"] in receipts]
            verified, complete = coverage(shown, result["manifest"], expected)
            changes = result["changes"]
            accounted = (isinstance(changes, list) and len(changes) == len(result["manifest"])
                         and all(c["file_index"] == i and c["stage"] == "reviewed"
                                 and assess_evidence(c, result["calls"], result["manifest"], receipts,
                                                     result.get("presented_evidence_ids", []))["code"] is None
                                 for i, c in enumerate(changes)))
            if complete and accounted and inspected == verified and all(type(i) is int for i in inspected):
                return result
    except (TypeError, KeyError, AttributeError, IndexError):
        pass
    return result | {"status": "incomplete", "reason": INCOMPLETE_RESULT}


def ground(finding, calls, diagnostics=None):
    by_id = {c["id"]: c for c in calls}
    ids = list(dict.fromkeys(finding.evidence_ids))
    detail = diagnostics if diagnostics is not None else {}
    detail.update(received_start=finding.start_line, received_end=finding.end_line)
    def reject(condition, expected, received):
        detail.update(condition=condition, expected=expected, received=received)
        return None

    if not 1 <= len(ids) <= 8:
        return reject("citation_count", [1, 8], len(ids))
    if not 0 < finding.start_line <= finding.end_line or finding.end_line - finding.start_line > 30:
        return reject("line_range", "positive ordered range of at most 31 lines",
                      [finding.start_line, finding.end_line])
    for field in (finding.issue, finding.impact, finding.suggested_fix):
        if not field.strip() or len(field) > 2000:
            return reject("finding_text_length", [1, 2000], len(field))
    citations = []
    anchor = None
    for ref in ids:
        c = by_id.get(ref, {})
        r = c.get("result", {})
        if not r.get("ok") or not r["items"]:
            return reject("source_receipt", "successful nonempty evidence", "absent_or_empty")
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
    return reject("changed_line_anchor", "cited path, revision and changed line range", "no_matching_anchor")
