"""Build bounded, independent model turns from a lossless host-side evidence record."""

import json
import os
from functools import lru_cache

import tiktoken
from backend.text_model import MODEL

from backend.review_tools.tools import TOOLS
from pydantic import ValidationError

from .windows import identity, share_rows

MAX_EVIDENCE_TOKENS = 50_000


def evidence_limit():
    key = "TORTOISE_REVIEW_EVIDENCE_TOKENS"
    try:
        limit = int(os.environ.get(key, MAX_EVIDENCE_TOKENS))
        if 1 <= limit <= MAX_EVIDENCE_TOKENS:
            return limit
    except ValueError:
        pass
    raise ValueError(f"{key} must be an integer between 1 and {MAX_EVIDENCE_TOKENS}.")


@lru_cache(maxsize=1)
def review_encoding():
    try:
        return tiktoken.encoding_for_model(MODEL)
    except KeyError:
        # The installed tiktoken release has no model mapping for GPT-6.2 Sol.
        return tiktoken.get_encoding("o200k_base")


def token_count(text):
    return len(review_encoding().encode_ordinary(text))


def compact(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def arguments(name, supplied):
    if name not in TOOLS or not isinstance(supplied, dict):
        return supplied
    args = dict(supplied)
    if name.endswith("_search"):
        args.setdefault("revision", "base")
        args.setdefault("limit", 3)
    elif name == "read_file":
        args.setdefault("line_count", 10)
    try:
        return TOOLS[name][0].model_validate(args).model_dump(exclude_none=True)
    except ValidationError:
        return supplied


def excerpt(call, room, offset=0, *, changes_only=False, measure=len):
    result = call["result"]
    if not result.get("ok"):
        return {"error": result.get("error", {}).get("code", "unavailable")}
    meta = {
        k: result[k]
        for k in (
            "revision",
            "path",
            "new_path",
            "old_path",
            "file_index",
            "next",
            "next_start_line",
            "patch_available",
        )
        if k in result
    }
    rows = result.get("items", [])
    if changes_only:
        rows = [r for r in rows if r["text"].startswith(("+", "-"))]
    entry = dict(
        tool=call["name"],
        view="changes" if changes_only else "rows",
        **meta,
        items=[],
        offset=offset,
        omitted=max(0, len(rows) - offset),
    )
    if offset >= len(rows) and offset:
        return {"tool": call["name"], "error": "offset_out_of_range", "row_count": len(rows)}
    for i in range(offset, len(rows)):
        entry["items"].append(rows[i])
        entry["omitted"] -= 1
        if room is not None and measure(compact(entry)) + 40 > room:
            entry["items"].pop()
            entry["omitted"] += 1
            break
    if entry["omitted"]:
        if not entry["items"]:
            return {"tool": call["name"], "error": "row_exceeds_context", "offset": offset}
        entry["next_offset"] = offset + len(entry["items"])
    return entry


def evidence_packet(state):
    limit = evidence_limit()
    calls = {
        c["id"]: c
        for c in state["calls"]
        if c.get("result") and not c.get("reused") and c["name"] in TOOLS
    }
    packet = {}
    focus = state.get("focus")
    offset = max(0, state.get("focus_offset", 0))

    owners = {}

    def entry_for(ref, *, changes_only=False, complete=False):
        call = calls[ref]
        start = offset if ref == focus and not changes_only else 0
        entry = excerpt(call, None, start, changes_only=changes_only)
        if complete and start and entry.get("items"):
            entry["items"].extend(call["result"]["items"][:start])
        return share_rows(entry, call, owners)

    def store_entry(ref, entry):
        packet[ref] = entry
        call = calls[ref]
        if call["name"] == "read_file" and (key := identity(call["result"])):
            for row in entry.get("items", []):
                owners[(*key, row["line"])] = ref

    # Count the complete deduplicated JSON, including evidence IDs and shared-range metadata.
    for ref in calls:
        store_entry(ref, entry_for(ref, complete=True))
    if token_count(compact(packet)) <= limit:
        return packet
    packet.clear()
    owners.clear()

    def include(ref, ceiling, *, changes_only=False):
        if ref in packet or ref not in calls:
            return
        entry = entry_for(ref, changes_only=changes_only)
        if token_count(compact(packet | {ref: entry})) > ceiling:
            room = ceiling - token_count(compact(packet)) - token_count(compact(ref)) - 4
            if room < 1 or changes_only:
                return
            start = offset if ref == focus else 0
            entry = excerpt(calls[ref], room, start, measure=token_count)
            entry = share_rows(entry, calls[ref], owners)
            if token_count(compact(packet | {ref: entry})) > ceiling:
                return
        if changes_only and (entry.get("omitted") or entry.get("error")):
            return
        store_entry(ref, entry)

    # Pin compact changed lines first. Tool traffic cannot evict this part of the packet.
    # Move onto unseen pages when the assignment exceeds its own window.
    shown = set(state.get("presented_diff_ids", []))
    reviewed = set(state.get("inspected", []))
    diffs = [ref for ref, call in calls.items() if call["name"] == "get_pr_diff"]
    for ref in sorted(
        diffs, key=lambda ref: (calls[ref]["result"].get("file_index") in reviewed, ref in shown)
    ):
        include(ref, limit // 2, changes_only=True)
    if focus:
        pinned = packet.pop(focus, None)
        include(focus, limit)
        if pinned and (focus not in packet or packet[focus].get("error") == "row_exceeds_context"):
            packet[focus] = pinned
    for ref in reversed(calls):
        if ref not in diffs:
            include(ref, limit)
    return packet


def messages(state, ctx, system, final_reason):
    packet = evidence_packet(state)
    ledger = [
        dict(
            id=c["id"],
            tool=c["name"],
            ok=c.get("result", {}).get("ok"),
            request=compact(c["arguments"])[:120],
            **({"error": c["result"]["error"]["code"]} if c.get("result", {}).get("error") else {}),
            **(
                {"target": c["result"]["evidence_id"]}
                if c.get("result", {}).get("evidence_id")
                else {}
            ),
            **({"reused": c["reused"]} if c.get("reused") else {}),
        )
        for c in state["calls"]
    ]
    while len(ledger) > 1 and len(compact(ledger)) > 2400:
        ledger.pop(0)
    # All paths remain pageable via get_pr_diff/list_files; no need to replay a large manifest.
    progress = state.get("changes", [])
    changes = []
    for i, file in enumerate(state["manifest"]):
        change = progress[i] if i < len(progress) else {}
        changes.append(
            dict(
                index=i,
                path=file["path"][:250],
                status=file["status"],
                investigation=change.get("stage", "pending"),
                diff_ids=change.get("diff_ids", [])[:12],
            )
        )
    # Keep the handles for the active files visible even in a large comparison.
    current = {entry.get("file_index") for entry in packet.values()}
    changes.sort(key=lambda c: (c["index"] not in current, c["investigation"] == "reviewed"))
    title, description = ctx.prompt_text
    meta = dict(
        title=title,
        description=description,
        base=ctx.base.scope.sha,
        head=ctx.head.scope.sha,
        changed_files=ctx.changed_files,
        changes=changes[:12],
        additional_files=max(0, len(changes) - 12),
        inspected=state["inspected"][:300],
        indexes={role: list(indexes) for role, indexes in state["readiness"].items()},
        recorded_findings=[f["source"]["call_id"] for f in state["findings"]],
        next_step=("Submit the final report from available evidence. " + final_reason)
        if final_reason
        else "Investigate or submit the report.",
    )
    if state.get("repair_feedback"):
        meta["report_corrections"] = state["repair_feedback"]
        meta["next_step"] = ("Correct the rejected entries using the existing evidence. Accepted assessments "
                             "and findings are saved. Return incomplete if the evidence is insufficient.")
    # Keep component boundaries measurable. Earlier assistant output and encrypted reasoning
    # stay out of subsequent requests. The host can refocus any retained evidence by ID.
    return [
        dict(role="system", content=system),
        dict(role="user", content=compact(meta)),
        dict(role="user", content=compact(ledger)),
        dict(role="user", content=compact(packet)),
    ]


def measure_request(payload, budget):
    """Measure serialized component bytes and overlap with the previous submitted turn."""
    from hashlib import sha256

    parts = payload["input"]
    groups = {
        "tool_schema": [compact(payload.get("tools", []))],
        "instructions": [compact(payload["text"])],
        "history": [],
        "evidence": [],
    }
    if len(parts) == 4 and all("content" in p for p in parts):
        groups["instructions"].extend([parts[0]["content"], parts[1]["content"]])
        groups["history"] = [compact(item) for item in json.loads(parts[2]["content"])]
        groups["evidence"] = [
            compact([ref, item]) for ref, item in json.loads(parts[3]["content"]).items()
        ]
    else:
        groups["history"] = [compact(p) for p in parts]
    previous = budget.previous_context
    fingerprints = set()
    repeated = 0
    for group, items in groups.items():
        size = 0
        for item in items:
            data = item.encode()
            key = sha256(data).digest()
            fingerprints.add(key)
            size += len(data)
            if key in previous:
                repeated += len(data)
        budget.metrics[group + "_bytes"] = size
    budget.metrics.update(
        context_bytes=sum(len(compact(i)) for i in parts), repeated_bytes=repeated
    )
    return fingerprints
