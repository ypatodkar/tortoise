"""Single LangGraph review, with a bounded model context and a lossless evidence ledger."""

from copy import copy
import json
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import ValidationError
from observability.tracing import Operation, Outcome, operation, trace_reference, decision
from observability.review_capture import permission
from observability.review_errors import safe_refs
from backend.review_tools.tools import TOOLS
from backend.review_tools.publications import readiness
from backend.review_tools.source import ToolError
from .budget import Budget, FinalTurn, StopReview
from .changes import ingest_diffs
from .context import arguments, evidence_limit, excerpt, messages, token_count
from .windows import overlap
from .evidence import assess_evidence, coverage, ground
from .provider import ChangeAssessment, Finding, Report, SYSTEM, price


class State(TypedDict):
    messages: list
    manifest: list
    presented_evidence_ids: list
    repair_feedback: list
    presented_diff_ids: list
    inspected: list
    changes: list
    calls: list
    usage: dict
    iterations: int
    findings: list
    status: str
    reason: str
    readiness: dict
    focus_offset: int
    turns: list
    focus: str
    final_reason: str


def run_review(tools, model, limits, deadline, publish, user_ref=None, parent=None, *, capture_content=False):
    tools = copy(tools)
    tools.compact_diff = True
    tools.source_windows = {}
    ctx = tools.context
    start = time.monotonic()
    state = State(
        messages=[],
        manifest=[],
        changes=[],
        presented_diff_ids=[],
        presented_evidence_ids=[],
        repair_feedback=[],
        inspected=[],
        calls=[],
        usage={},
        iterations=0,
        findings=[],
        status="running",
        reason="Loading pinned changes",
        readiness=readiness(ctx),
        turns=[],
        focus="",
        final_reason="",
    )
    seen = {}
    shown_diff = set()
    last_packet = {}
    stalled_window = None

    shown_source = set()
    repair_attempted = False
    rejected_findings = 0
    accepted_before_repair = 0
    failed_tool = None

    def tool_recovery(action, outcome):
        nonlocal failed_tool
        if failed_tool is not None:
            with operation(Operation.REVIEW_TOOL_RECOVERY) as recovery:
                recovery.details.update(failed_tool, iteration=state["iterations"],
                                        recovery_action=action, recovery_outcome=outcome)
            failed_tool = None

    def assess(raw):
        with operation(Operation.REVIEW_ASSESSMENT) as span:
            span.details.update(iteration=state["iterations"], repair_attempt=repair_attempted)
            try:
                record = ChangeAssessment.model_validate(raw)
            except ValidationError as exc:
                span.exception(exc)
                span.failure("invalid_assessment_schema", recoverable=True)
                span.content("input", raw)
                return dict(code="invalid_assessment_schema", recoverable=True)
            data = record.model_dump()
            result = assess_evidence(data, state["calls"], state["manifest"], shown_diff, shown_source)
            code = result["code"]
            span.details.update(file_index=record.file_index,
                                received_evidence_ids=safe_refs(record.evidence_ids),
                                expected_diff_ids=safe_refs(result["expected_diff_ids"]),
                                accepted_evidence_ids=safe_refs(result["diff_evidence_ids"] + result["supporting_evidence_ids"]),
                                rejected_evidence_ids=safe_refs(result["rejected_evidence_ids"]),
                                diff_evidence_ids=safe_refs(result["diff_evidence_ids"]),
                                supporting_evidence_ids=safe_refs(result["supporting_evidence_ids"]))
            if result.get("gap"):
                span.details.update(result["gap"])
            elif code == "invalid_file_index":
                span.details.update(expected=[0, len(state["manifest"])-1], received=record.file_index)
            elif code == "invalid_assessment_text":
                span.details.update(expected=[1, 1000], received=len(record.assessment.strip()))
            span.content("input", data)
            if code:
                span.failure(code, recoverable=result["recoverable"])
                span.details["recovery_action"] = "correct_assessment" if result["recoverable"] else "finish_incomplete"
                return dict(code=code, file_index=record.file_index, recoverable=result["recoverable"],
                            expected_diff_ids=safe_refs(result["expected_diff_ids"]),
                            rejected_ids=safe_refs(result["rejected_evidence_ids"]))
            change = state["changes"][record.file_index]
            # A correction can omit an already accepted file or repeat it.
            if not (repair_attempted and change["stage"] == "reviewed"):
                change.update(data, diff_evidence_ids=result["diff_evidence_ids"],
                              supporting_evidence_ids=result["supporting_evidence_ids"])
            state["inspected"] = [c["file_index"] for c in state["changes"] if c["stage"] == "reviewed"]
            return None

    def notify():
        state["usage"] = budget.snapshot()
        publish(
            {k: v for k, v in state.items() if k != "messages"}
            | {"duration": time.monotonic() - start}
        )

    budget = Budget(limits, deadline, notify)
    tools.embedding_budget = budget
    if ctx.base.publications is not None and ctx.head.publications is not None:
        budget.tools_available = set(state["readiness"]["base"]) | set(
            state["readiness"]["head"]
        )
    # Keep capacity for one tool-free report. Investigation and query embeddings cannot spend this allowance.
    budget.protect_report(
        min(19200, limits.tokens), min(price(18000, 1200), limits.cost_usd)
    )
    report_time = min(12, max(0, deadline - start) * 0.15)
    budget.report_seconds = report_time

    def save(raw):
        with operation(Operation.REVIEW_VALIDATION) as span:
            span.details["iteration"] = state["iterations"]
            try:
                finding = Finding.model_validate(raw)
                diagnostic = {}
                verified = ground(finding, state["calls"], diagnostic)
                observed = {c["id"] for c in state["calls"] if c.get("result", {}).get("ok") and c["result"].get("items")}
                span.details.update(diagnostic, accepted_evidence_ids=safe_refs([r for r in finding.evidence_ids if r in observed]),
                                    rejected_evidence_ids=safe_refs([r for r in finding.evidence_ids if r not in observed]))
                span.details.update(received_evidence_ids=safe_refs(finding.evidence_ids))
            except ValidationError as exc:
                span.exception(exc)
                verified = None
            span.content("input", raw)
            span.content("output", verified or {"reason": "invalid source anchor"})
            span.details.update(anchor_accepted=bool(verified), bug_correctness_evaluated=False)
            if not verified:
                span.failure("invalid_citation", recoverable=True)
        if verified and verified not in state["findings"]:
            state["findings"].append(verified)
        return bool(verified)

    def invoke(name, supplied, provider_id=None):
        nonlocal failed_tool
        with operation(Operation.REVIEW_ACTION) as span:
            span.details["iteration"] = state["iterations"]
            span.tool_name = name if name in {*TOOLS, "recall_evidence", "record_finding", "assess_change"} else "unknown"
            result = invoke_tool(name, supplied)
            call = state["calls"][-1]
            span.details.update(evidence_id=call["id"], truncated=bool(result.get("truncated")))
            span.details.update(overlap(state["calls"], call))
            if call.get("reused"):
                span.details["reused_evidence_id"] = call["reused"]
            invalid = result.get("error", {}).get("code") in ("invalid_arguments", "unknown_tool")
            span.content("input", dict(tool_call_id=provider_id, evidence_id=call["id"],
                                       arguments=None if invalid else call["arguments"]))
            span.details["arguments_rejected"] = invalid
            span.content("output", result)
            span.revision_role = result.get("revision") or (call["arguments"].get("revision") if isinstance(call["arguments"], dict) else None)
            span.redundant_calls = int("reused" in call)
            span.item_count = len(result.get("items", []))
            tool_recovery("next_tool_call", "succeeded" if result["ok"] else "failed")
            if not result["ok"]:
                failed_tool = dict(failed_call_id=call["id"], failed_iteration=state["iterations"])
                span.failure(result["error"]["code"], recoverable=result["error"]["code"] not in {"budget_exhausted", "scope_mismatch"})
            return result

    def invoke_tool(name, supplied):
        budget.remaining_time()
        if len(state["calls"]) >= limits.tool_calls:
            raise FinalTurn("Tool call limit reached.")
        args = arguments(name, supplied)
        ref = "C" + str(len(state["calls"]) + 1)
        key = (name, json.dumps(args, sort_keys=True))
        call = dict(
            id=ref,
            name=name
            if name in {*TOOLS, "recall_evidence", "record_finding", "assess_change"}
            else "unknown",
            arguments=args,
        )
        state["calls"].append(call)
        state["reason"] = "Reading context"
        notify()
        state["focus_offset"] = -1
        if key in seen:
            call["reused"] = seen[key]
            state["focus"] = seen[key]
            original = next(c["result"] for c in state["calls"] if c["id"] == seen[key])
            result = (
                dict(ok=True, items=[])
                if original["ok"]
                else dict(ok=False, error=original["error"])
            ) | {"evidence_id": seen[key]}
        elif name == "recall_evidence":
            target = args.get("call_id") if isinstance(args, dict) else None
            if any(
                c["id"] == target
                and c["name"] in TOOLS
                and c.get("result", {}).get("ok")
                and not c.get("reused")
                for c in state["calls"]
            ):
                offset = args.get("offset", 0)
                source_call = next(c for c in state["calls"] if c["id"] == target)
                original = source_call["result"]
                if type(offset) is not int or not 0 <= offset <= 30000 or (offset and offset >= len(original["items"])):
                    result = dict(ok=False, error=dict(code="invalid_offset", message="Use a valid row offset."))
                else:
                    state["focus"] = target
                    state["focus_offset"] = offset
                    window = excerpt(source_call, 2500, offset)
                    if "error" in window:
                        result = dict(ok=False, error=dict(code=window["error"], message="Use a targeted source read for this row."))
                    else:
                        result = dict(ok=True, evidence_id=target, row_count=len(original["items"]), **window)
            else:
                result = dict(
                    ok=False,
                    error=dict(
                        code="unknown_evidence",
                        message="Select a successful evidence ID.",
                    ),
                )
        elif name == "assess_change":
            error = assess(args)
            result = (dict(ok=True, items=[]) if error is None else dict(ok=False, error=error | {
                "message": "Correct the assessment using the expected file diff pages."}))
        elif name == "record_finding":
            verified = save(args)
            result = (
                dict(ok=True, items=[])
                if verified
                else dict(
                    ok=False,
                    error=dict(
                        code="invalid_citation", message="Cite observed changed lines."
                    ),
                )
            )
        elif (
            name == "read_file"
            and isinstance(args, dict)
            and type(args.get("line_count")) is int
            and args["line_count"] > 24
        ):
            result = dict(
                ok=False,
                error=dict(
                    code="window_too_large",
                    message="Read at most 24 lines around the relevant location.",
                ),
            )
        else:
            result = tools.invoke(name, args)
        call["result"] = result
        if (
            name in TOOLS
            and key not in seen
            and result.get("error", {}).get("code") not in ("busy", "tool_failed")
        ):
            seen[key] = ref
            state["focus"] = ref

        if name == "get_pr_diff" and result.get("ok") and not call.get("reused"):
            index = result.get("file_index")
            if type(index) is int and 0 <= index < len(state["changes"]):
                state["changes"][index]["diff_ids"].append(ref)
            fetched, _ = coverage(state["calls"], state["manifest"], ctx.changed_files)
            for i in fetched:
                state["changes"][i]["diff_fetched"] = True
        notify()
        return result

    def llm(_):
        nonlocal repair_attempted, rejected_findings, accepted_before_repair
        left = budget.remaining_time()
        if state["iterations"] >= limits.iterations:
            raise StopReview("Model iteration limit reached.")
        if not state["final_reason"]:
            if state["iterations"] + 1 >= limits.iterations:
                state["final_reason"] = "Last model turn."
            elif len(state["calls"]) >= limits.tool_calls:
                state["final_reason"] = "Tool call limit reached."
            elif left <= report_time:
                state["final_reason"] = "Execution deadline approaching."
        if state["final_reason"]:
            budget.release_report()
        with operation(Operation.REVIEW_ASSEMBLY) as assembly:
            prompt = messages(state, ctx, SYSTEM, "Correct the rejected report entries." if repair_attempted else state["final_reason"])
            packet = json.loads(prompt[-1]["content"])
            assembly.details.update(packet_limit_tokens=evidence_limit(),
                                    packet_tokens=token_count(prompt[-1]["content"]), iteration=state["iterations"] + 1, included=list(packet),
                                    omitted=[c["id"] for c in state["calls"] if c["id"] not in packet],
                                    remaining_tokens=max(0, limits.tokens-budget.input-budget.output-budget.held_tokens),
                                    remaining_usd=max(0.0, limits.cost_usd-float(budget.cost+budget.held_cost)))
            assembly.evidence_bytes = len(prompt[-1]["content"].encode())
            assembly.content("output", packet)
        state["reason"] = (
            "Writing final report" if budget.final else "Investigating changes"
        )
        turn = {
            "phase": "report" if budget.final else "investigation",
            "submitted": False,
            "cached_tokens": 0,
        }
        budget.metrics = turn
        state["turns"].append(turn)
        notify()
        before = budget.snapshot()
        clock = time.monotonic()
        with operation(Operation.REVIEW_MODEL) as span:
            try:
                span.details["iteration"] = state["iterations"] + 1
                message = model(prompt, budget)
                span.content("output", {"role": "assistant", "content": message.get("content"),
                                        **({"tool_calls": message["tool_calls"]} if "tool_calls" in message else {})})
            except FinalTurn as exc:
                span.outcome = Outcome.REJECTED
                if budget.final:
                    raise
                state["final_reason"] = str(exc)
                state["messages"] = []
                if turn["submitted"]:
                    state["iterations"] += 1
                turn["outcome"] = "unconfirmed" if turn["submitted"] else "preflight"
                return dict(state)
            except Exception:
                turn["outcome"] = "failed"
                raise
            finally:
                turn.update(
                    input_tokens=budget.input - before["input_tokens"],
                    output_tokens=budget.output - before["output_tokens"],
                    cost_usd=float(budget.cost) - before["cost_usd"],
                    latency_ms=(time.monotonic() - clock) * 1000,
                )
                span.input_tokens, span.output_tokens = (
                    turn["input_tokens"],
                    turn["output_tokens"],
                )
                span.usage_cost_usd, span.latency_ms = (
                    turn["cost_usd"],
                    turn["latency_ms"],
                )
                span.request_count = int(turn["submitted"])
                span.phase = turn["phase"]
                span.reserved_tokens, span.reserved_usd = budget.held_tokens, float(budget.held_cost)
                span.report_reserved_tokens = budget.protected_tokens
                span.report_reserved_usd = float(budget.protected_usd)
                estimates = turn.get("input_estimates", {})
                span.instruction_tokens_estimate = estimates.get("instructions")
                span.schema_tokens_estimate = estimates.get("tool_schema")
                span.history_tokens_estimate = estimates.get("history")
                span.evidence_tokens_estimate = estimates.get("evidence")
                span.repeated_tokens_estimate = estimates.get("repeated")
                for key in (
                    "cached_tokens",
                    "context_bytes",
                    "history_bytes",
                    "repeated_bytes",
                    "evidence_bytes",
                    "tool_schema_bytes",
                ):
                    setattr(span, key, turn.get(key, 0))
        packet = json.loads(prompt[-1]["content"])
        last_packet.clear()
        last_packet.update(packet)
        shown_source.update(ref for ref, entry in packet.items() if entry.get("items") or entry.get("shared_ranges"))
        state["presented_evidence_ids"] = sorted(shown_source)
        for ref, entry in packet.items():
            if (
                entry.get("tool") == "get_pr_diff"
                and entry.get("offset") == 0
                and entry.get("omitted") == 0
            ):
                shown_diff.add(ref)
        presented = [c for c in state["calls"] if c["id"] in shown_diff]
        with operation(Operation.REVIEW_COVERAGE) as evaluation:
            delivered, complete = coverage(presented, state["manifest"], ctx.changed_files)
            state["presented_diff_ids"] = sorted(shown_diff)
            for entry in packet.values():
                index = entry.get("file_index")
                if type(index) is not int or not 0 <= index < len(state["changes"]) or not entry.get("items"):
                    continue
                change = state["changes"][index]
                if change["stage"] == "pending":
                    change["stage"] = "investigating"
            evaluation.details.update(coverage_complete=complete, presented_files=len(delivered),
                                      fetched_files=sum(c["diff_fetched"] for c in state["changes"]),
                                      inspected_files=len(state["inspected"]))
            evaluation.content("output", {"manifest": state["manifest"], "inspected": state["inspected"]})
        turn["outcome"] = "ok"
        state["iterations"] += 1
        state["messages"] = [message]
        if message.get("tool_calls"):
            if budget.final:
                raise StopReview(
                    state["final_reason"] + " The final turn requested more tools."
                )
            return dict(state)
        problems = []
        with operation(Operation.REVIEW_REPORT) as validation:
            validation.details.update(iteration=state["iterations"], repair_attempt=repair_attempted)
            try:
                payload = json.loads(message.get("content") or "")
                if not isinstance(payload, dict) or not all(isinstance(payload.get(k), list)
                                                          for k in ("findings", "assessments")):
                    raise ValueError("Invalid report envelope.")
                report = Report.model_validate(payload | dict(findings=[], assessments=[]))
            except (ValueError, TypeError) as exc:
                report = None
                validation.exception(exc)
                problems.append(dict(code="invalid_report", recoverable=True))
            if report is not None:
                for finding in payload["findings"]:
                    if not save(finding):
                        problems.append(dict(code="invalid_citation", recoverable=True))
                if repair_attempted and len(state["findings"]) - accepted_before_repair < rejected_findings:
                    problems.append(dict(code="invalid_citation", recoverable=False))
                for record in payload["assessments"]:
                    error = assess(record)
                    if error:
                        problems.append(error)
                addressed = {p.get("file_index") for p in problems}
                for c in state["changes"]:
                    if report.complete and c["stage"] == "investigating" and c["file_index"] not in addressed:
                        problems.append(dict(code="missing_assessment", file_index=c["file_index"],
                                             recoverable=complete, expected_diff_ids=c["diff_ids"]))
            if not complete and not problems:
                validation.failure("coverage_incomplete")
                validation.details.update(expected_files=ctx.changed_files, presented_files=len(delivered))
            if problems:
                can_retry = (not repair_attempted and not state["final_reason"] and complete
                             and all(p["recoverable"] for p in problems)
                             and (report is None or report.complete)
                             and state["iterations"] < limits.iterations and time.monotonic() < deadline
                             and not budget.blocked and budget.cost + budget.held_cost < limits.cost_usd
                             and budget.input + budget.output + budget.held_tokens < limits.tokens)
                validation.failure(problems[0]["code"], recoverable=can_retry)
                validation.details.update(recovery_action="repair_report" if can_retry else "finish_incomplete",
                                          rejected_entries=len(problems))
                if can_retry:
                    rejected_findings = sum(p["code"] == "invalid_citation" for p in problems)
                    accepted_before_repair = len(state["findings"])
                    repair_attempted = True
                    state["repair_feedback"] = problems[:12]
                    state["messages"] = []
                    budget.release_report()
                    return dict(state)
        reasons = []
        if problems:
            reasons.append("Report validation failed (" + ", ".join(dict.fromkeys(p["code"] for p in problems)) + ").")
        if any(c["stage"] != "reviewed" for c in state["changes"]):
            reasons.append("Some assigned changes have no completed investigation assessment.")
        if not complete:
            reasons.append(
                "Some changed lines or files were unavailable or uninspected."
            )
        if report is not None and not report.complete:
            reasons.append(
                report.reason[:500] or "The model reported insufficient evidence."
            )
        if state["final_reason"] and (
            reasons or state["final_reason"] != "Last model turn."
        ):
            reasons.insert(0, state["final_reason"])
        state.update(
            status="incomplete" if reasons else "completed", reason=" ".join(reasons)
        )
        return dict(state)

    def execute(_):
        nonlocal stalled_window
        for c in state["messages"][-1]["tool_calls"]:
            try:
                args = json.loads(c["function"]["arguments"])
            except (TypeError, ValueError):
                args = None
            try:
                invoke(c["function"]["name"], args, c.get("id"))
            except FinalTurn as exc:
                state["final_reason"] = str(exc)
            if budget.blocked:
                state["final_reason"] = budget.blocked
            call = state["calls"][-1]
            target = call.get("reused") or (
                call["result"].get("evidence_id") if call["name"] == "recall_evidence" else None)
            entry = last_packet.get(target, {})
            offset = max(0, state.get("focus_offset", 0))
            already_visible = target and (entry.get("view") == "rows" and entry.get("offset") == offset
                                         or "error" in entry)
            window = (target, offset) if already_visible else None
            if window and window == stalled_window:
                state["final_reason"] = "The investigation repeated an already visible evidence window."
            stalled_window = window
            if state["final_reason"]:
                decision("limit_reached", state["final_reason"])
                break
        return dict(state)

    def route(s):
        if s["status"] != "running":
            return END
        action = "execute_tools" if s["messages"] else "request_final_report" if s["final_reason"] else "request_model"
        decision(action, s["final_reason"] if action == "request_final_report" else "")
        return "tools" if s["messages"] else "llm"

    with permission(ctx, capture_content), operation(
        Operation.REVIEW_RUN,
        parent=parent,
        user_ref=user_ref,
        repo_ref=trace_reference("repo", "github/" + ctx.base.name.casefold()),
    ) as trace:
        try:
            budget.remaining_time()
            with operation(Operation.REVIEW_CONTEXT):
                for role, indexes in state["readiness"].items():
                    if ctx.revision(role).publications is not None:
                        with operation(Operation.REVIEW_INDEXES) as span:
                            span.revision_role = role
                            span.lexical_available = int("lexical_search" in indexes)
                            span.semantic_available = int("semantic_search" in indexes)
                            span.relational_available = int("relational_search" in indexes)
                _, files = tools.source.comparison
                state["manifest"] = [
                    dict(
                        path=f["filename"],
                        status=f["status"],
                        additions=f.get("additions"),
                        deletions=f.get("deletions"),
                    )
                    for f in files
                ]
                state["changes"] = [dict(file_index=i, stage="pending", diff_fetched=False, diff_ids=[])
                                    for i in range(len(files))]
                ingest_diffs(invoke, limits)
                state["focus"] = ""
            graph = StateGraph(State)
            graph.add_node("llm", llm)
            graph.add_node("tools", execute)
            graph.add_edge(START, "llm")
            graph.add_conditional_edges(
                "llm", route, {"tools": "tools", "llm": "llm", END: END}
            )
            graph.add_edge("tools", "llm")
            with tracing_context(enabled=False):
                graph.compile().invoke(
                    state, {"recursion_limit": 2 * limits.iterations + 5}
                )
        except (StopReview, ToolError) as exc:
            trace.exception(exc)
            trace.failure(getattr(exc, "error", {}).get("code", "review_incomplete"))
            state.update(status="incomplete", reason=str(exc))
        except Exception as exc:
            trace.exception(exc)
            trace.failure("operation_failed")
            state.update(
                status="incomplete", reason="A provider or review operation failed."
            )
        for change in state["changes"]:
            if change["stage"] != "reviewed":
                change["stage"] = "incomplete"
        tool_recovery("finish_report", state["status"])
        if repair_attempted:
            with operation(Operation.REVIEW_REPAIR) as repair:
                repair.details.update(iteration=state["iterations"], recovery_action="repair_report",
                                      initial_errors=[p["code"] for p in state["repair_feedback"]],
                                      recovery_outcome=state["status"], accepted_files=state["inspected"])
                if state["status"] != "completed":
                    repair.failure("repair_failed")
        decision(state["status"], state["reason"])
        trace.content("input", dict(pr=ctx.pr_number, repository=ctx.base.name, base=ctx.base.identity(), head=ctx.head.identity()))
        trace.content("output", {k: state[k] for k in ("status", "reason", "findings", "inspected", "changes", "final_reason")})
        budget.release_report()
        trace.details.update(review_scope="static", test_execution_status="not_run")
        trace.request_count = sum(t["submitted"] for t in state["turns"])
        trace.item_count = len(state["calls"])
        trace.input_tokens, trace.output_tokens = budget.input, budget.output
        trace.usage_cost_usd, trace.latency_ms = (
            float(budget.cost),
            (time.monotonic() - start) * 1000,
        )
        trace.redundant_calls = sum("reused" in c for c in state["calls"])
        trace.available_indexes = sum(map(len, state["readiness"].values()))
        executed = [c for c in state["calls"] if not c.get("reused")]
        trace.failure_rate = sum(
            not c.get("result", {}).get("ok") for c in executed
        ) / max(len(executed), 1)
        if state["status"] != "completed":
            if "error_code" not in trace.details:
                trace.failure("review_incomplete")
        notify()
    return {k: v for k, v in state.items() if k != "messages"}
