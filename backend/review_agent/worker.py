"""A single review with injected tools, model and progress sink. No Flask or queue dependency."""

from copy import copy
import json
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import ValidationError
from observability.tracing import Operation, Outcome, operation, trace_reference
from backend.review_tools.tools import TOOLS
from backend.review_tools.source import ToolError
from .budget import Budget, StopReview
from .evidence import coverage, ground
from .provider import Report, SYSTEM


class State(TypedDict):
    messages: list
    manifest: list
    inspected: list
    calls: list
    usage: dict
    iterations: int
    findings: list
    status: str
    reason: str


def run_review(tools, model, limits, deadline, publish, user_ref=None, parent=None):
    ctx = tools.context
    start = time.monotonic()
    state = State(
        messages=[],
        manifest=[],
        inspected=[],
        calls=[],
        usage={},
        iterations=0,
        findings=[],
        status="running",
        reason="Loading pinned changes",
    )

    def notify():
        state["usage"] = budget.snapshot()
        publish(
            {k: v for k, v in state.items() if k != "messages"}
            | {"duration": time.monotonic() - start}
        )

    budget = Budget(limits, deadline, notify)
    # Keep the temporary spending authority off the caller’s dispatcher.
    tools = copy(tools)
    tools.embedding_budget = budget

    def invoke(name, args):
        budget.remaining_time()
        if len(state["calls"]) >= limits.tool_calls:
            raise StopReview("Tool call limit reached.")
        ref = "C" + str(len(state["calls"]) + 1)
        call = dict(id=ref, name=name if name in TOOLS else "unknown", arguments=args)
        state["calls"].append(call)
        state["reason"] = "Reading context"
        notify()
        result = tools.invoke(name, args)
        call["result"] = result
        state["inspected"] = coverage(
            state["calls"], state["manifest"], ctx.changed_files
        )[0]
        notify()
        return dict(call_id=ref, **result)

    def llm(s):
        budget.remaining_time()
        if s["iterations"] >= limits.iterations:
            raise StopReview("Model iteration limit reached.")
        state["iterations"] += 1
        state["reason"] = "Investigating changes"
        notify()
        with operation(Operation.REVIEW_MODEL) as span:
            before = budget.snapshot()
            message = model(s["messages"], budget)
            span.input_tokens = budget.input - before["input_tokens"]
            span.output_tokens = budget.output - before["output_tokens"]
            span.usage_cost_usd = float(budget.cost) - before["cost_usd"]
            span.request_count = 1
        budget.remaining_time()
        state["messages"].append(message)
        if not message.get("tool_calls"):
            try:
                report = Report.model_validate_json(message.get("content") or "")
            except ValidationError:
                raise StopReview(
                    "The model returned an invalid review report."
                ) from None
            grounded = [ground(f, s["calls"]) for f in report.findings]
            state["findings"] = [f for f in grounded if f]
            _, complete = coverage(s["calls"], s["manifest"], ctx.changed_files)
            reasons = []
            if not complete:
                reasons.append(
                    "Some changed lines or files were unavailable or uninspected."
                )
            if None in grounded:
                reasons.append(
                    "A finding could not be verified against the inspected diff."
                )
            if not report.complete:
                reasons.append(
                    report.reason[:500] or "The model reported insufficient evidence."
                )
            state.update(
                status="incomplete" if reasons else "completed",
                reason=" ".join(reasons),
            )
        return dict(state)

    def execute(s):
        for call in s["messages"][-1]["tool_calls"]:
            fn = call["function"]
            try:
                args = json.loads(fn["arguments"])
            except (TypeError, ValueError):
                args = None
            result = invoke(fn["name"], args)
            state["messages"].append(
                dict(role="tool", tool_call_id=call["id"], content=json.dumps(result))
            )
            if budget.blocked:
                raise StopReview(budget.blocked)
        return dict(state)

    def next_node(s):
        return "tools" if s["status"] == "running" else END

    with operation(
        Operation.REVIEW_RUN,
        parent=parent,
        user_ref=user_ref,
        repo_ref=trace_reference("repo", "github/" + ctx.base.name.casefold()),
    ) as trace:
        try:
            budget.remaining_time()
            with operation(Operation.REVIEW_CONTEXT):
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
                first = invoke("get_pr_diff", {})
                if not first["ok"]:
                    raise StopReview("The pinned diff could not be read.")
                pr = dict(
                    title=ctx.title,
                    description=ctx.description,
                    base=ctx.base.identity(),
                    head=ctx.head.identity(),
                    files=state["manifest"],
                    changed_files=ctx.changed_files,
                    first_diff=first,
                )
                state["messages"] = [
                    dict(role="system", content=SYSTEM),
                    dict(role="user", content=json.dumps(pr)),
                ]
            graph = StateGraph(State)
            graph.add_node("llm", llm)
            graph.add_node("tools", execute)
            graph.add_edge(START, "llm")
            graph.add_conditional_edges("llm", next_node, {"tools": "tools", END: END})
            graph.add_edge("tools", "llm")
            with tracing_context(enabled=False):
                graph.compile().invoke(
                    state, {"recursion_limit": 2 * limits.iterations + 3}
                )
        except (StopReview, ToolError) as exc:
            state.update(status="incomplete", reason=str(exc))
        except Exception:
            state.update(
                status="incomplete", reason="A provider or review operation failed."
            )
        trace.request_count, trace.item_count = state["iterations"], len(state["calls"])
        trace.input_tokens, trace.output_tokens = budget.input, budget.output
        trace.usage_cost_usd, trace.latency_ms = (
            float(budget.cost),
            (time.monotonic() - start) * 1000,
        )
        if state["status"] != "completed":
            trace.outcome = Outcome.FAILED
        notify()
    return {k: v for k, v in state.items() if k != "messages"}
