"""Tortoise's opt-in, content-free Langfuse instrumentation boundary."""
import json
import hmac
import logging
import math
import os
import re
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
from urllib.parse import urlsplit

from langfuse import Langfuse, propagate_attributes
from langfuse.span_filter import is_langfuse_span
from langfuse.types import MaskOtelSpansResult, OtelSpanPatch
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from . import review_capture as capture
from . import review_errors

log = logging.getLogger(__name__)
_client = None


class Operation(str, Enum):
    REVIEW_JOB = "review.agent.job"
    REVIEW_RUN = "review.agent.run"
    REVIEW_MODEL = "review.agent.model"
    REVIEW_ACTION = "review.agent.tool_call"
    REVIEW_INDEXES = "review.agent.indexes"
    REVIEW_ASSEMBLY = "review.agent.assemble_context"
    REVIEW_VALIDATION = "review.agent.validate_source_anchor"
    REVIEW_ASSESSMENT = "review.agent.validate_file_assessment"
    REVIEW_TOOL_RECOVERY = "review.agent.tool_recovery"
    REVIEW_TERMINAL = "review.agent.validate_terminal_result"
    REVIEW_REPORT = "review.agent.validate_report"
    REVIEW_REPAIR = "review.agent.repair_outcome"
    REVIEW_COVERAGE = "review.agent.verify_diff_coverage"
    REVIEW_DECISION = "review.agent.decision"
    REVIEW_CONTEXT = "review.agent.context"
    TOOL_LEXICAL = "review.tool.lexical_search"
    TOOL_SEMANTIC = "review.tool.semantic_search"
    TOOL_RELATIONAL = "review.tool.relational_search"
    TOOL_DIRECTORY = "review.tool.list_files"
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


_METRICS = ("lexical_available", "semantic_available", "relational_available", "reserved_tokens", "reserved_usd", "report_reserved_usd", "report_reserved_tokens",
            "instruction_tokens_estimate", "schema_tokens_estimate", "history_tokens_estimate",
            "evidence_tokens_estimate", "repeated_tokens_estimate", "repeated_bytes","cached_tokens","context_bytes","tool_schema_bytes","evidence_bytes","history_bytes","redundant_calls","available_indexes","input_tokens", "output_tokens", "cache_hits", "cache_misses", "estimated_cost_usd",
            "usage_cost_usd", "request_count", "planned_requests", "group_size", "failed_chunks", "failure_rate",
            "latency_ms", "precision", "recall", "mrr", "retry_count", "resolved_count", "unresolved_count")


@dataclass
class Measurement:
    tool_name: Optional[str] = None
    phase: Optional[str] = None
    revision_role: Optional[str] = None
    lexical_available: Optional[int] = None
    semantic_available: Optional[int] = None
    relational_available: Optional[int] = None
    reserved_tokens: Optional[int] = None
    reserved_usd: Optional[float] = None
    report_reserved_tokens: Optional[int] = None
    report_reserved_usd: Optional[float] = None
    instruction_tokens_estimate: Optional[int] = None
    schema_tokens_estimate: Optional[int] = None
    history_tokens_estimate: Optional[int] = None
    evidence_tokens_estimate: Optional[int] = None
    repeated_tokens_estimate: Optional[int] = None
    outcome: Outcome = Outcome.OK
    http_status: Optional[int] = None
    item_count: Optional[int] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    repeated_bytes: Optional[int] = None
    cached_tokens: Optional[int] = None
    context_bytes: Optional[int] = None
    tool_schema_bytes: Optional[int] = None
    evidence_bytes: Optional[int] = None
    history_bytes: Optional[int] = None
    redundant_calls: Optional[int] = None
    available_indexes: Optional[int] = None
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

    details: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)
    model: Optional[str] = None
    parameters: Optional[dict] = None

    def failure(self, code, *, recoverable=False):
        if code not in review_errors.MESSAGES:
            code = "operation_failed"
        message = review_errors.MESSAGES[code]
        self.outcome = Outcome.REJECTED if recoverable else Outcome.FAILED
        self.details.update(error_code=code, failed_condition=message, recoverable=recoverable)
        self.details.setdefault("recovery_action", "return_failure" if recoverable else "end_operation")
        self.details.setdefault("recovery_outcome", "deferred_to_caller" if recoverable else "failed")
        self.fields["status_message"] = message

    def exception(self, exc):
        if self.trace_context and "exception_type" not in self.details:
            try:
                self.details.update(review_errors.exception_details(exc))
            except Exception:
                log.warning("Could not sanitize exception details.")

    def content(self, key, value):
        if capture.enabled.get() and self.trace_context and key in ("input", "output"):
            try:
                self.fields[key] = json.dumps(capture.clean(value), ensure_ascii=False)
            except Exception:
                log.warning("Omitted an unreadable review observation field.")

    def native_fields(self, kind):
        fields = self.fields.copy()
        for key, value in self.details.items():
            fields["metadata." + key] = value if type(value) in (str, int, float, bool) else json.dumps(value)
        if self.model:
            fields["model.name"] = self.model
        if self.parameters:
            fields["model.parameters"] = json.dumps(self.parameters)
        if kind in ("generation", "embedding") and self.input_tokens is not None:
            cached = min(self.cached_tokens or 0, self.input_tokens)
            usage = dict(input=self.input_tokens - cached, output=self.output_tokens or 0,
                         total=self.input_tokens + (self.output_tokens or 0))
            if cached:
                usage["cache_read_input_tokens"] = cached
            fields["usage_details"] = json.dumps(usage)
            if self.usage_cost_usd is not None:
                fields["cost_details"] = json.dumps({"total": self.usage_cost_usd})
        return {capture.PREFIX + k: v for k, v in fields.items()}

    def metadata(self):
        values = {"outcome": self.outcome.value}
        if type(self.http_status) is int and 100 <= self.http_status <= 599:
            values["http_status"] = self.http_status
        if type(self.item_count) is int and self.item_count >= 0:
            values["item_count"] = self.item_count
        if type(self.demo) is bool:
            values["demo"] = self.demo
        for key, allowed in _REVIEW_LABELS.items():
            if getattr(self, key, None) in allowed:
                values[key] = getattr(self, key)
        if self.configuration in ("A", "B", "C", "D", "Full"):
            values["configuration"] = self.configuration
        for key in _METRICS:
            value = getattr(self, key)
            if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                values[key] = value
        return values


_REVIEW_LABELS = {
    "tool_name": ("read_file", "get_pr_diff", "lexical_search", "semantic_search",
                  "relational_search", "list_files", "record_finding", "recall_evidence", "assess_change", "unknown"),
    "decision": ("execute_tools", "request_model", "request_final_report", "completed", "incomplete", "limit_reached"),
    "decision_reason": ("tool_selection", "report_received", "coverage_gap", "invalid_evidence",
                        "repeat_request", "model_limit", "tool_limit", "time_limit",
                        "budget_limit", "provider_error", "invalid_report", "other"),
    "phase": ("investigation", "report"),
    "revision_role": ("base", "head"),
}
_TYPES = {
    Operation.REVIEW_JOB: "chain", Operation.REVIEW_RUN: "agent",
    Operation.REVIEW_MODEL: "generation", Operation.REVIEW_ACTION: "tool",
    Operation.REVIEW_CONTEXT: "chain", Operation.REVIEW_ASSEMBLY: "chain",
    Operation.REVIEW_ASSESSMENT: "evaluator", Operation.REVIEW_REPORT: "evaluator",
    Operation.REVIEW_TOOL_RECOVERY: "evaluator", Operation.REVIEW_TERMINAL: "evaluator",
    Operation.REVIEW_REPAIR: "evaluator", Operation.REVIEW_VALIDATION: "evaluator", Operation.REVIEW_COVERAGE: "evaluator",
    Operation.TOOL_LEXICAL: "retriever", Operation.TOOL_SEMANTIC: "retriever",
    Operation.TOOL_RELATIONAL: "retriever", Operation.SEM_BATCH: "embedding",
}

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
        for key, choices in (
            ("type", {"span", "event", "agent", "generation", "tool", "retriever", "embedding", "chain", "evaluator"}),
            ("level", {"DEBUG", "DEFAULT", "WARNING", "ERROR"}),
            ("status_message", _OUTCOMES), ("metadata.outcome", _OUTCOMES),
        ):
            if attrs.get(capture.PREFIX + key) not in choices:
                keep.discard(capture.PREFIX + key)
        for key, lower, upper in (("http_status", 100, 599), ("item_count", 0, None)):
            attr = capture.PREFIX + "metadata." + key
            value = attrs.get(attr)
            if type(value) is not int or value < lower or (upper is not None and value > upper):
                keep.discard(attr)
        if type(attrs.get(capture.PREFIX + "metadata.demo")) is not bool:
            keep.discard(capture.PREFIX + "metadata.demo")
        for key in _METRICS:
            attr = "langfuse.observation.metadata." + key
            value = attrs.get(attr)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                keep.discard(attr)
        for key, allowed in _REVIEW_LABELS.items():
            attr = "langfuse.observation.metadata." + key
            if attrs.get(attr) in allowed:
                keep.add(attr)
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
        metadata.update(capture.approved_fields(int(span.span_id, 16), attrs))
        # Budget preflight can yield to the final turn without invoking the provider.
        if span.name == Operation.REVIEW_MODEL.value and attrs.get("langfuse.observation.metadata.request_count") == 0:
            metadata["langfuse.observation.type"] = "chain"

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


def trace_url(context):
    """Resolve a private project URL using the recording client and its configured host."""
    if not _client or not context:
        return None
    try:
        url = _client.get_trace_url(trace_id=context["trace_id"])
        if url:
            parts = urlsplit(url)
            if parts.scheme in ("http", "https") and parts.hostname and not (parts.username or parts.password):
                return url
    except Exception:
        log.warning("Could not resolve the Langfuse review link.")
    return None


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
            name=name.value, as_type=_TYPES.get(name, "span"), trace_context=parent,
        ))
        dimensions = {}
        if trigger is not None:
            dimensions["trigger"] = trigger if trigger in TRIGGERS else "unknown"
        if repo_ref:
            dimensions["repo_ref"] = repo_ref
        if user_ref or dimensions:
            stack.enter_context(propagate_attributes(user_id=user_ref, metadata=dimensions))
        enclosing = capture.active.get()
        if enclosing is not None:
            for dimension in ("iteration", "file_index"):
                if dimension in enclosing.details:
                    measurement.details[dimension] = enclosing.details[dimension]
        key = capture.active.set(measurement)
        stack.callback(capture.active.reset, key)
        measurement.trace_context = {"trace_id": span.trace_id, "parent_span_id": span.id}
    except Exception:
        stack.close()
        log.warning("Could not start Langfuse observation.")
        yield measurement
        return

    try:
        yield measurement
    except BaseException as error:
        if name.value.startswith(("review.", "retrieval.")):
            measurement.exception(error)
            if "error_code" not in measurement.details:
                measurement.failure(getattr(error, "error", {}).get("code", "operation_failed")
                                    if isinstance(getattr(error, "error", {}), dict) else "operation_failed")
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
            if measurement.outcome == Outcome.CANCELLED or measurement.details.get("recoverable"):
                level = "WARNING"
            metadata = measurement.metadata()
            span.update(metadata=metadata, level=level,
                        status_message=measurement.outcome.value)
            # The SDK stringifies float metadata. Preserve numeric types for costs and rates
            # so the export boundary can keep rejecting arbitrary strings on metric keys.
            active_span = trace.get_current_span()
            capture.seal(active_span, measurement.native_fields(_TYPES.get(name)))
            for key, value in metadata.items():
                if type(value) is float:
                    active_span.set_attribute("langfuse.observation.metadata." + key, value)
            if ok:
                active_span.set_status(trace.StatusCode.OK)
            elif "error_code" in measurement.details:
                active_span.set_status(trace.Status(trace.StatusCode.ERROR, measurement.outcome.value))
        except Exception:
            log.warning("Could not update Langfuse observation.")
        finally:
            try:
                stack.close()
            except Exception:
                log.warning("Could not finish Langfuse observation.")


def decision(action, reason=""):
    if _client is None or action not in _REVIEW_LABELS["decision"]:
        return
    try:
        metadata = {"decision": action}
        # Reasons may contain model-authored text. Export a bounded category here.
        if reason:
            categories = (
                ("uninspected", "coverage_gap"), ("pinned diff", "coverage_gap"),
                ("evidence_id", "invalid_evidence"), ("verified against", "invalid_evidence"), ("repeated", "repeat_request"),
                ("tool call limit", "tool_limit"), ("model turn", "model_limit"),
                ("iteration limit", "model_limit"), ("time", "time_limit"),
                ("deadline", "time_limit"), ("allowance", "budget_limit"),
                ("budget", "budget_limit"), ("provider", "provider_error"),
                ("openai", "provider_error"), ("invalid review report", "invalid_report"),
            )
            metadata["decision_reason"] = next((category for prefix, category in categories
                                                if prefix in reason.lower()), "other")
        elif action == "execute_tools":
            metadata["decision_reason"] = "tool_selection"
        elif action == "completed":
            metadata["decision_reason"] = "report_received"
        _client.create_event(name=Operation.REVIEW_DECISION.value, metadata=metadata)
    except Exception:
        log.warning("Could not record review routing decision.")
