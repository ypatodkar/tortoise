"""Tortoise's opt-in, content-free Langfuse instrumentation boundary."""
import hmac
import logging
import math
import os
import re
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from langfuse import Langfuse, propagate_attributes
from langfuse.span_filter import is_langfuse_span
from langfuse.types import MaskOtelSpansResult, OtelSpanPatch
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

log = logging.getLogger(__name__)
_client = None


class Operation(str, Enum):
    REVIEW_JOB = "review.agent.job"
    REVIEW_RUN = "review.agent.run"
    REVIEW_MODEL = "review.agent.model"
    REVIEW_CONTEXT = "review.agent.context"
    TOOL_LEXICAL = "review.tool.lexical_search"
    TOOL_SEMANTIC = "review.tool.semantic_search"
    TOOL_RELATIONAL = "review.tool.relational_search"
    TOOL_FILE = "review.tool.read_file"
    TOOL_DIFF = "review.tool.get_pr_diff"
    TOOL_INVALID = "review.tool.invalid"
    REL_REQUEST = "retrieval.relational.request"
    REL_INDEX = "retrieval.relational.index"
    REL_SYMBOLS = "retrieval.relational.symbols"
    REL_IMPORTS = "retrieval.relational.imports"
    REL_RESOLVE = "retrieval.relational.resolve"
    REL_GRAPH = "retrieval.relational.graph"
    REL_TRAVERSE = "retrieval.relational.traverse"
    SEM_REQUEST = "retrieval.semantic.request"
    SEM_ESTIMATE = "retrieval.semantic.estimate"
    SEM_BUILD = "retrieval.semantic.index"
    SEM_BATCH = "retrieval.semantic.embed"
    SEM_QUERY = "retrieval.semantic.query_embedding"
    SEM_RANK = "retrieval.semantic.rank"
    SEM_EVAL = "retrieval.semantic.evaluate"
    LEX_BUILD = "retrieval.lexical.build"
    LEX_UPDATE = "retrieval.lexical.update"
    LEX_SEARCH = "retrieval.lexical.search"
    LEX_DELETE = "retrieval.lexical.delete"
    LEX_EVALUATE = "retrieval.lexical.evaluate"
    INDEX = "knowledge.index"
    PARSE = "knowledge.parse"
    EXTRACT = "knowledge.extract"
    CHUNK = "knowledge.chunk"
    PREPROCESS = "knowledge.preprocess"
    SUMMARY = "knowledge.summarize"
    CACHE = "knowledge.cache"
    ESTIMATE = "knowledge.estimate"
    INGESTION = "repository.ingestion"
    CLONE = "repository.clone"
    SYNC = "repository.fetch"
    CHECKOUT = "repository.checkout"
    DISCOVERY = "repository.discover_files"
    PERSIST = "repository.persist_metadata"
    LOGIN = "github.auth.start"
    CALLBACK = "github.auth.callback"
    TOKEN = "github.auth.exchange_token"
    IDENTITY = "github.auth.fetch_identity"
    LOGOUT = "github.auth.logout"
    REPOSITORIES = "github.repositories.list"
    PULL_REQUESTS = "github.pull_requests.list"
    COUNT_OPEN = "github.pull_requests.count_open"
    COUNT_CLOSED = "github.pull_requests.count_closed"
    GET = "github.api.get"


TRIGGERS = frozenset({
    "initial_load", "repo_switch", "manual_refresh", "filter_change", "sort_change", "pagination", "retry",
    "unknown", "manual_review",
})


def trace_reference(kind, identifier):
    """Return a stable, domain-separated HMAC. Raw identifiers stay in the backend."""
    key = os.getenv("TORTOISE_TRACE_REF_KEY") or os.getenv("LANGFUSE_SECRET_KEY")
    if not key or kind not in ("user", "repo") or identifier is None:
        return None
    message = f"tortoise/v1/{kind}/{identifier}".encode()
    return kind + "_" + hmac.digest(key.encode(), message, "sha256")[:16].hex()


class Outcome(str, Enum):
    OK = "ok"
    FAILED = "failed"
    INVALID_STATE = "invalid_state"
    CANCELLED = "cancelled"
    UNCONFIGURED = "unconfigured"
    UNAUTHORIZED = "unauthorized"
    REJECTED = "rejected"
    UPSTREAM_ERROR = "upstream_error"


_METRICS = ("input_tokens", "output_tokens", "cache_hits", "cache_misses", "estimated_cost_usd",
            "usage_cost_usd", "request_count", "planned_requests", "group_size", "failed_chunks", "failure_rate",
            "latency_ms", "precision", "recall", "mrr", "retry_count", "resolved_count", "unresolved_count")


@dataclass
class Measurement:
    outcome: Outcome = Outcome.OK
    http_status: Optional[int] = None
    item_count: Optional[int] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_hits: Optional[int] = None
    cache_misses: Optional[int] = None
    estimated_cost_usd: Optional[float] = None
    usage_cost_usd: Optional[float] = None
    request_count: Optional[int] = None
    planned_requests: Optional[int] = None
    group_size: Optional[int] = None
    failed_chunks: Optional[int] = None
    failure_rate: Optional[float] = None
    latency_ms: Optional[float] = None
    resolved_count: Optional[int] = None
    unresolved_count: Optional[int] = None
    retry_count: Optional[int] = None
    precision: Optional[float] = None
    recall: Optional[float] = None
    mrr: Optional[float] = None
    configuration: Optional[str] = None
    demo: Optional[bool] = None
    user_ref: Optional[str] = None
    # Generated by the SDK. Only carried across OAuth via the server-side session.
    trace_context: Optional[dict] = None

    def metadata(self):
        values = {"outcome": self.outcome.value}
        if type(self.http_status) is int and 100 <= self.http_status <= 599:
            values["http_status"] = self.http_status
        if type(self.item_count) is int and self.item_count >= 0:
            values["item_count"] = self.item_count
        if type(self.demo) is bool:
            values["demo"] = self.demo
        if self.configuration in ("A", "B", "C", "D", "Full"):
            values["configuration"] = self.configuration
        for key in _METRICS:
            value = getattr(self, key)
            if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                values[key] = value
        return values


_OPERATION_NAMES = frozenset(op.value for op in Operation)
_OUTCOMES = frozenset(outcome.value for outcome in Outcome)


def _export_operation(span):
    # Events, links and the OTel status description cannot be scrubbed with
    # attribute masking. Drop spans containing unstructured data in those fields.
    return (
        is_langfuse_span(span) and span.name in _OPERATION_NAMES
        and not span.events and not span.links
        and (span.status.description is None or span.status.description in _OUTCOMES)
    )


# Keep the export schema closed, including attributes added by ambient OTel baggage.
_EXPORT_ATTRIBUTES = {
    "langfuse.observation.type", "langfuse.observation.level",
    "langfuse.observation.status_message",
    *("langfuse.observation.metadata." + key for key in ("outcome", "http_status", "item_count", "demo", *_METRICS)),
}


def _mask_attributes(*, params):
    patches = {}
    for span_id, span in params.spans.items():
        attrs = span.attributes
        keep = set(_EXPORT_ATTRIBUTES)
        for key in _METRICS:
            attr = "langfuse.observation.metadata." + key
            value = attrs.get(attr)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                keep.discard(attr)
        if attrs.get("langfuse.observation.metadata.configuration") in ("A", "B", "C", "D", "Full"):
            keep.add("langfuse.observation.metadata.configuration")
        metadata = {}
        # Only these validated dimensions may cross the export boundary, even if
        # a caller has attached arbitrary attributes or ambient OTel baggage.
        user_ref = attrs.get("user.id")
        if isinstance(user_ref, str) and re.fullmatch(r"user_[0-9a-f]{32}", user_ref):
            keep.add("user.id")
        repo_ref = attrs.get("langfuse.trace.metadata.repo_ref")
        if isinstance(repo_ref, str) and re.fullmatch(r"repo_[0-9a-f]{32}", repo_ref):
            keep.add("langfuse.trace.metadata.repo_ref")
            metadata["langfuse.observation.metadata.repo_ref"] = repo_ref
        trigger = attrs.get("langfuse.trace.metadata.trigger")
        if isinstance(trigger, str) and trigger in TRIGGERS:
            keep.add("langfuse.trace.metadata.trigger")
            metadata["langfuse.observation.metadata.trigger"] = trigger
        patches[span_id] = OtelSpanPatch(delete_attributes=tuple(attrs.keys() - keep), set_attributes=metadata)
    return MaskOtelSpansResult(span_patches=patches)


def make_client(*, public_key, secret_key, base_url, span_exporter=None):
    return Langfuse(
        public_key=public_key, secret_key=secret_key, base_url=base_url,
        tracer_provider=TracerProvider(resource=Resource({"service.name": "tortoise"})),
        should_export_span=_export_operation,
        mask_otel_spans=_mask_attributes, span_exporter=span_exporter,
    )


def configure():
    global _client
    os.environ.setdefault("LANGFUSE_OBSERVE_DECORATOR_IO_CAPTURE_ENABLED", "false")
    if os.getenv("LANGFUSE_TRACING_ENABLED", "").lower() != "true" or _client is not None:
        return
    public_key, secret_key = os.getenv("LANGFUSE_PUBLIC_KEY"), os.getenv("LANGFUSE_SECRET_KEY")
    if not public_key or not secret_key:
        log.warning("Langfuse tracing needs both project keys.")
        return
    try:
        _client = make_client(public_key=public_key, secret_key=secret_key,
                              base_url=os.getenv("LANGFUSE_BASE_URL") or None)
    except Exception:
        log.warning("Langfuse initialization failed. Continuing without tracing.")


def flush():
    """Drain observations before a short-lived review process exits."""
    if _client is not None:
        try:
            _client.flush()
        except Exception:
            log.warning("Could not flush the tracing buffer.")


@contextmanager
def operation(name: Operation, *, parent=None, user_ref=None, repo_ref=None, trigger=None):
    """Time one operation without capturing its arguments, return value or exception text."""
    measurement = Measurement()
    if _client is None:
        yield measurement
        return

    stack = ExitStack()
    try:
        span = stack.enter_context(_client.start_as_current_observation(
            name=name.value, as_type="span", trace_context=parent,
        ))
        dimensions = {}
        if trigger is not None:
            dimensions["trigger"] = trigger if trigger in TRIGGERS else "unknown"
        if repo_ref:
            dimensions["repo_ref"] = repo_ref
        if user_ref or dimensions:
            stack.enter_context(propagate_attributes(user_id=user_ref, metadata=dimensions))
        measurement.trace_context = {"trace_id": span.trace_id, "parent_span_id": span.id}
    except Exception:
        stack.close()
        log.warning("Could not start Langfuse observation.")
        yield measurement
        return

    try:
        yield measurement
    except BaseException as error:
        status = getattr(error, "status", None)
        if measurement.http_status is None and type(status) is int:
            measurement.http_status = status
        if measurement.outcome == Outcome.OK:
            measurement.outcome = Outcome.UNAUTHORIZED if status == 401 else Outcome.FAILED
        raise
    finally:
        # Exit the SDK context normally even on an application error. OTel's default
        # exception event includes arbitrary messages, URLs and stack traces.
        try:
            # The OAuth callback first learns the authenticated identity during its execution.
            if measurement.user_ref:
                stack.enter_context(propagate_attributes(user_id=measurement.user_ref))
            ok = measurement.outcome == Outcome.OK
            level = "DEFAULT" if ok else "ERROR"
            if measurement.outcome == Outcome.CANCELLED:
                level = "WARNING"
            metadata = measurement.metadata()
            span.update(metadata=metadata, level=level,
                        status_message=measurement.outcome.value)
            # The SDK stringifies float metadata. Preserve numeric types for costs and rates
            # so the export boundary can keep rejecting arbitrary strings on metric keys.
            active_span = trace.get_current_span()
            for key, value in metadata.items():
                if type(value) is float:
                    active_span.set_attribute("langfuse.observation.metadata." + key, value)
            if ok:
                active_span.set_status(trace.StatusCode.OK)
        except Exception:
            log.warning("Could not update Langfuse observation.")
        finally:
            try:
                stack.close()
            except Exception:
                log.warning("Could not finish Langfuse observation.")
