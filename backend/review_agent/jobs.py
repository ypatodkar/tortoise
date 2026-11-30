"""In-memory, session-owned review tickets for the single-instance dashboard."""

from dataclasses import dataclass
from multiprocessing import get_context
from secrets import token_urlsafe
from threading import Lock, Thread
import time

from observability.tracing import Operation, Outcome, flush, operation, trace_reference
from backend.review_tools import ReviewContext
from .budget import Limits
from .provider import MODEL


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


def work(pipe, context, token, limits, deadline, parent):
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
        run_review(tools, OpenAIReviewer(), limits, deadline, pipe.send, parent=parent)
        flush()
    except Exception:
        pipe.send(dict(status="incomplete", reason="The review worker could not initialize."))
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
                changed_files=ctx.changed_files,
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

    def start(self, ticket, token, user_ref):
        with self.lock:
            if ticket.view["status"] != "prepared":
                return ticket.view.copy()
            if any(t.view["status"] == "running" for t in self.tickets.values()):
                raise JobError(
                    "Another review is running. Try again when it finishes.", 409
                )
            ticket.view = ticket.view | dict(status="running", reason="Starting review")
            ticket.updated = time.monotonic()
            Thread(
                target=self._supervise, args=(ticket, token, user_ref), daemon=True
            ).start()
            return ticket.view.copy()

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
                    ),
                )
                proc.start()
                writer.close()
                while time.monotonic() < deadline:
                    if reader.poll(max(0, deadline - time.monotonic())):
                        update = reader.recv()
                        if update["status"] != "running":
                            final = update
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
                usage = t.view.get("usage", {})
                span.input_tokens = usage.get("input_tokens")
                span.output_tokens = usage.get("output_tokens")
                span.usage_cost_usd = usage.get("cost_usd")
                span.estimated_cost_usd = usage.get("reserved_usd")
                span.latency_ms = t.view["duration"] * 1000
                span.item_count = len(t.view["findings"])
                if final["status"] != "completed":
                    span.outcome = Outcome.FAILED
