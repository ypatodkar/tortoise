"""In-memory, session-owned review tickets for the single-instance dashboard."""

from dataclasses import dataclass
from multiprocessing import get_context
from secrets import token_urlsafe
from threading import Lock, Thread
import time

from observability.review_capture import available, permission, protect_credentials
from observability.tracing import Operation, Outcome, decision, flush, operation, trace_reference, trace_url
from backend.retrieval.semantic.provider import Config
from backend.review_tools import ReviewContext
from backend.review_tools.publications import readiness
from .budget import Limits
from .evidence import checked_result
from .provider import MODEL
from .presentation import pr_summary


class JobError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


@dataclass
class Ticket:
    owner: bytes
    context: ReviewContext
    limits: Limits
    updated: float
    view: dict
    capture_content: bool = False


def work(pipe, context, token, limits, deadline, parent, capture_content=False):
    try:
        from backend.app import github, knowledge, lexical, semantic, relational
        from backend.review_tools import ReviewTools
        from backend.review_tools.source import ReviewSource
        from .provider import OpenAIReviewer
        from .worker import run_review

        tools = ReviewTools(
            context,
            lexical,
            semantic,
            relational,
            ReviewSource(context, knowledge, lambda p, **kw: github(p, token, **kw)[0]),
        )
        with protect_credentials(token):
            run_review(tools, OpenAIReviewer(), limits, deadline, pipe.send, parent=parent, capture_content=capture_content)
        flush()
    except Exception:
        pipe.send(
            dict(status="incomplete", reason="The review worker could not initialize.")
        )
    finally:
        pipe.close()


class ReviewJobs:
    def __init__(self, target=work):
        self.lock = Lock()
        self.tickets = {}
        self.target = target

    def prepare(self, owner, ctx, limits):
        now = time.monotonic()
        with self.lock:
            self.tickets = {
                k: t
                for k, t in self.tickets.items()
                if t.view["status"] == "running" or now - t.updated < 3600
            }
            if len(self.tickets) >= 128:
                raise JobError("Review capacity is full. Try again later.", 429)
            key = token_urlsafe(24)
            view = dict(
                id=key,
                status="prepared",
                model=MODEL,
                limits=limits.model_dump(),
                base=ctx.base.identity(),
                head=ctx.head.identity(),
                title=ctx.title,
                summary=pr_summary(ctx.description),
                changed_files=ctx.changed_files,
                readiness=readiness(ctx),
                content_capture_available=available(ctx),
                embedding_providers=sorted({
                    Config.load(*rev.embedding[:2]).provider
                    for rev in (ctx.base, ctx.head) if rev.embedding
                }),
                calls=[],
                findings=[],
                inspected=[],
                duration=0,
            )
            self.tickets[key] = Ticket(owner, ctx, limits, now, view)
            return view.copy()

    def lookup(self, key, owner, repo, number):
        with self.lock:
            t = self.tickets.get(key)
            if (
                not t
                or t.owner != owner
                or t.context.base.scope.repo != repo
                or t.context.pr_number != number
                or time.monotonic() - t.updated >= 3600
            ):
                raise JobError("Review unavailable or expired.", 404)
            return t

    def snapshot(self, ticket):
        with self.lock:
            view = ticket.view.copy()
            if view["status"] == "running":
                view["duration"] = time.monotonic() - ticket.updated
            return view

    def start(self, ticket, token, user_ref, *, capture_content=False):
        with self.lock:
            if ticket.view["status"] != "prepared":
                return ticket.view.copy()
            if any(t.view["status"] == "running" for t in self.tickets.values()):
                raise JobError(
                    "Another review is running. Try again when it finishes.", 409
                )
            ticket.view = ticket.view | dict(status="running", reason="Starting review")
            ticket.capture_content = capture_content is True and available(ticket.context)
            ticket.updated = time.monotonic()
            Thread(
                target=self._supervise, args=(ticket, token, user_ref), daemon=True
            ).start()
            return ticket.view.copy()

    def _attach_trace(self, ticket, context):
        url = trace_url(context)
        with self.lock:
            ticket.view = ticket.view | {"trace_pending": False}
            if url:
                ticket.view["trace_url"] = url

    def _supervise(self, t, token, user_ref):
        mp = get_context("spawn")
        reader, writer = mp.Pipe(duplex=False)
        start = time.monotonic()
        deadline = start + t.limits.seconds
        final = dict(
            status="incomplete", reason="Review worker stopped before completion."
        )
        proc = None
        with operation(
            Operation.REVIEW_JOB,
            user_ref=user_ref,
            trigger="manual_review",
            repo_ref=trace_reference(
                "repo", "github/" + t.context.base.name.casefold()
            ),
        ) as span:
            try:
                proc = mp.Process(
                    target=self.target,
                    daemon=True,
                    args=(
                        writer,
                        t.context,
                        token,
                        t.limits,
                        deadline,
                        span.trace_context,
                        *((True,) if t.capture_content else ()),
                    ),
                )
                proc.start()
                if span.trace_context:
                    # Project lookup may involve I/O. Keep it off the review deadline path.
                    with self.lock:
                        t.view = t.view | {"trace_pending": True}
                    Thread(target=self._attach_trace, args=(t, span.trace_context), daemon=True).start()
                writer.close()
                while time.monotonic() < deadline:
                    if reader.poll(max(0, deadline - time.monotonic())):
                        update = reader.recv()
                        if update["status"] != "running":
                            with operation(Operation.REVIEW_TERMINAL) as gate:
                                final = checked_result(update, t.context.changed_files)
                                gate.details.update(expected_files=t.context.changed_files,
                                                    received_files=len(update.get("manifest") or []),
                                                    received_assessments=len(update.get("changes") or []))
                                if final["status"] != update["status"]:
                                    gate.failure("review_incomplete")
                                    gate.details.update(condition="terminal_coverage_receipts",
                                                        expected="verified_completed_report", received="inconsistent_result")

                            break
                        with self.lock:
                            t.view = t.view | update
                else:
                    final["reason"] = "Execution time limit reached."
            except (EOFError, OSError, RuntimeError):
                pass
            finally:
                reader.close()
                writer.close()
                if proc is not None and proc.pid:
                    proc.join(timeout=min(5, max(0, deadline - time.monotonic())))
                    if proc.is_alive():
                        proc.terminate()
                        proc.join(timeout=1)
                        if proc.is_alive():
                            proc.kill()
                            proc.join()
                    proc.close()
                with self.lock:
                    t.updated = time.monotonic()
                    t.view = t.view | final | dict(duration=t.updated - start)
                    if "usage" in t.view:
                        t.view["usage"] = t.view["usage"] | dict(
                            final_reserved_tokens=0, final_reserved_usd=0
                        )
                    for turn in t.view.get("turns", []):
                        turn.setdefault("outcome", "interrupted")
                usage = t.view.get("usage", {})
                # The supervisor owns the verdict even when the child times out
                # before flushing or returns a result that fails coverage checks.
                with protect_credentials(token), permission(t.context, t.capture_content):
                    span.content("output", {k: t.view.get(k) for k in
                                            ("status", "reason", "inspected", "findings")})
                decision(final["status"], final.get("reason", ""))
                span.input_tokens = usage.get("input_tokens")
                span.output_tokens = usage.get("output_tokens")
                span.usage_cost_usd = usage.get("cost_usd")
                span.estimated_cost_usd = usage.get("reserved_usd")
                span.reserved_tokens = usage.get("reserved_tokens")
                span.reserved_usd = usage.get("reserved_usd")
                span.latency_ms = t.view["duration"] * 1000
                span.item_count = len(t.view["findings"])
                if final["status"] != "completed":
                    span.failure("review_incomplete")
