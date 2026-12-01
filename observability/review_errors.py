"""Host-owned diagnostic labels. Free-form exceptions require review content consent."""

import re
import traceback
from pathlib import Path

from . import review_capture as capture


MESSAGES = {
    "provider_timeout": "The provider did not respond within the request deadline.",
    "provider_rejected": "The provider rejected the submitted request.",
    "invalid_evidence_id": "A citation did not identify presented source from a successful tool call.",
    "missing_diff_coverage": "The cited same-file diff pages do not cover the assigned changes.",
    "invalid_file_index": "The file index is outside the assigned manifest.",
    "invalid_assessment_text": "The assessment must contain 1 to 1000 characters.",
    "invalid_assessment_schema": "The assessment does not satisfy the file assessment schema.",
    "invalid_report": "The model output does not satisfy the final report schema.",
    "invalid_citation": "The finding lacks a valid citation anchored to a changed line.",
    "missing_assessment": "The final report omitted an assessment for an assigned file.",
    "invalid_arguments": "The tool arguments do not satisfy its schema.",
    "unknown_tool": "The requested tool is outside the review catalog.",
    "index_unavailable": "The requested index is unavailable at the pinned revision.",
    "scope_mismatch": "The result is outside the authorized snapshot.",
    "budget_exhausted": "The requested operation exceeds the available budget.",
    "approval_required": "The embedding request requires authorization.",
    "unsupported_file": "The requested file is not supported for source reading.",
    "source_unavailable": "The pinned source could not be read.",
    "file_too_large": "The source file exceeds the permitted size.",
    "file_not_found": "The file is absent at the selected revision.",
    "directory_unavailable": "The directory is unavailable at the selected revision.",
    "response_limit": "The result exceeds the tool response limit.",
    "range_unavailable": "The requested source range is unavailable.",
    "invalid_offset": "The requested evidence row offset is outside the saved result.",
    "unknown_evidence": "The requested evidence does not identify a successful tool result.",
    "window_too_large": "The requested source window exceeds 24 lines.",
    "row_exceeds_context": "The requested source row exceeds the context window.",
    "busy": "The requested index is busy.",
    "tool_failed": "The pinned tool operation failed.",
    "operation_failed": "An exception interrupted the operation.",
    "review_incomplete": "The worker could not verify a complete final report.",
    "coverage_incomplete": "The presented diff pages do not cover the assigned manifest.",
    "repair_failed": "The report correction did not resolve all validation failures.",
}


def safe_refs(values):
    return [
        v if isinstance(v, str) and re.fullmatch(r"C[1-9][0-9]{0,3}", v) else "[invalid ID]"
        for v in values[:100]
    ]


def exception_details(exc):
    # Keep application frame locations only. Never inspect locals, source lines or headers.
    root = Path(__file__).resolve().parents[1]
    frames = []
    for frame, lineno in traceback.walk_tb(exc.__traceback__):
        path = Path(frame.f_code.co_filename)
        if path.is_relative_to(root):
            relative = path.relative_to(root)
            if relative.parts[0] in {"backend", "observability"} and relative.suffix == ".py":
                frames.append(f"{relative}:{lineno}")
    cls = type(exc)
    kind = (
        cls.__name__
        if cls.__module__.split(".")[0]
        in {"builtins", "openai", "requests", "httpx", "sqlite3", "backend", "pydantic_core"}
        else "ExternalException"
    )
    info = dict(
        exception_type=kind,
        exception_stack=frames[-16:],
        exception_message=f"{kind} raised during review execution.",
    )
    if cls.__module__.startswith("pydantic"):
        fields = {
            "file_index",
            "stage",
            "evidence_ids",
            "assessment",
            "findings",
            "assessments",
            "complete",
            "reason",
            "path",
            "start_line",
            "end_line",
            "issue",
            "severity",
            "impact",
            "revision",
            "suggested_fix",
            "query",
            "limit",
            "line_count",
        }
        info["schema_errors"] = [
            dict(
                condition=e["type"],
                field=[v if type(v) is int or v in fields else "[field]" for v in e["loc"]],
            )
            for e in exc.errors(include_input=False, include_context=False, include_url=False)[:12]
        ]
    if capture.enabled.get():
        # Provider/validation exceptions can serialize request bodies or rejected inputs.
        if cls.__module__ == "builtins" or cls.__module__.startswith("backend."):
            info["exception_message"] = capture.clean(str(exc)[:2000])
    return info
