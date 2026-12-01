"""Project a session-owned review ticket into a reader-facing report."""

import re

from .evidence import INCOMPLETE_RESULT, checked_result


def pr_summary(description):
    # PR templates commonly start with hidden author instructions.
    plain = re.sub(r"<!--.*?(?:-->|$)", "", description or "", flags=re.S)
    plain = re.sub(r"^#{1,6}\s+[^\n]*$", "", plain, flags=re.M)
    for paragraph in re.split(r"\n\s*\n", plain):
        text = " ".join(paragraph.split())
        if text:
            return text if len(text) <= 320 else text[:319].rsplit(" ", 1)[0] + "…"
    return ""


def diff_context(finding, result):
    key = "new_line" if finding["revision"] == "head" else "old_line"
    rows = result.get("items", [])
    hits = [
        i
        for i, row in enumerate(rows)
        if row.get(key) is not None and finding["start_line"] <= row[key] <= finding["end_line"]
    ]
    if not hits:
        return []
    return [
        {k: row.get(k) for k in ("old_line", "new_line", "text", "text_truncated")}
        | {"affected": i in hits}
        for i, row in enumerate(rows)
        if hits[0] - 2 <= i <= hits[-1] + 2
    ]


def source_evidence(call):
    result = call["result"]
    revision = result.get("revision")
    sha = result.get("commit_sha")
    rows = result["items"]
    if call["name"] == "read_file" and rows:
        yield dict(
            path=result["path"],
            revision=revision,
            sha=sha,
            start=rows[0]["line"],
            end=rows[-1]["line"],
            text="\n".join(r["text"] + ("…" if r.get("text_truncated") else "") for r in rows),
        )
    elif call["name"] == "get_pr_diff":
        for side, key, path, commit in (
            ("head", "new_line", result.get("new_path"), result["head"]["commit_sha"]),
            ("merge base", "old_line", result.get("old_path"), result["merge_base_sha"]),
        ):
            lines = [r for r in rows if r.get(key) is not None]
            if lines:
                yield dict(
                    path=path,
                    revision=side,
                    sha=commit,
                    start=lines[0][key],
                    end=lines[-1][key],
                    text="\n".join(
                        r["text"] + ("…" if r.get("text_truncated") else "") for r in lines
                    ),
                )
    else:
        for row in rows:
            for item in row.get("relationship_path") or [row]:
                if item.get("path"):
                    text = item.get("text") or item.get("evidence") or item.get("qualified") or ""
                    if item.get("text_truncated") or item.get("evidence_truncated"):
                        text += "…"
                    yield dict(
                        path=item["path"],
                        revision=revision,
                        sha=sha,
                        start=item.get("start_line"),
                        end=item.get("end_line"),
                        text=text,
                    )


def report_view(view):
    view = checked_result(view, view.get("changed_files"))
    public = {
        k: view[k]
        for k in (
            "id",
            "status",
            "title",
            "summary",
            "base",
            "head",
            "changed_files",
            "trace_url",
            "trace_pending",
        )
        if k in view
    }
    if view["status"] == "prepared":
        public.update(content_capture_available=view.get("content_capture_available", False), limits=view["limits"], embedding_providers=view["embedding_providers"])
    if view["status"] == "incomplete":
        reason = view.get("reason", "")
        if reason.startswith("OpenAI returned HTTP"):
            reason = "The model provider declined the request before the review could finish."
        public["reason"] = reason
    inspected = set(view.get("inspected") or [])
    manifest = view.get("manifest") or []
    changes = {c["file_index"]: c for c in view.get("changes", []) if isinstance(c, dict) and "file_index" in c}
    files = []
    for i, file in enumerate(manifest):
        change = changes.get(i, {})
        stage = change.get("stage", "pending")
        if view["status"] == "incomplete" and stage != "reviewed":
            stage = "incomplete"
        files.append(dict(**file, inspected=i in inspected and stage == "reviewed",
                          investigation=stage, diff_fetched=change.get("diff_fetched", False),
                          assessment=change.get("assessment", ""), findings=[]))
    calls = {c["id"]: c for c in (view.get("calls") or []) if (c.get("result") or {}).get("ok")}
    for finding in view.get("findings") or []:
        # Use the original diff index to group old-side findings on renamed files.
        anchor_id = finding["source"]["call_id"]
        anchor = calls.get(anchor_id, {}).get("result", {})
        index = anchor.get("file_index")
        if type(index) is not int or not 0 <= index < len(files) or any(ref not in calls for ref in finding["evidence_ids"]):
            public.update(status="incomplete", reason=INCOMPLETE_RESULT)
            continue
        evidence = [
            entry for ref in finding["evidence_ids"] for entry in source_evidence(calls[ref])
        ]
        files[index]["findings"].append(
            {
                **{
                    k: finding[k]
                    for k in (
                        "path",
                        "revision",
                        "start_line",
                        "end_line",
                        "severity",
                        "issue",
                        "impact",
                        "suggested_fix",
                    )
                },
                "sha": finding["source"]["sha"],
                "diff": diff_context(finding, anchor),
                "evidence": evidence,
            }
        )
    return public | {
        "files": files, "inspected_count": sum(f["inspected"] for f in files),
        "review_scope": "static", "test_execution_status": "not_run",
        "coverage_verified": public["status"] == "completed",
        "finding_count": sum(len(f["findings"]) for f in files),
    }
