"""Per-review content consent and a closed, authenticated handoff to the async exporter."""

import hashlib
import hmac
import json
import os
import re
import secrets
from contextlib import contextmanager
from contextvars import ContextVar

enabled = ContextVar("review_capture", default=False)
_credentials = ContextVar("review_credentials", default=())
active = ContextVar("review_observation", default=None)
_KEY = secrets.token_bytes(32)
ENVELOPE = "tortoise.review.fields"
SIGNATURE = "tortoise.review.signature"
PREFIX = "langfuse.observation."
MASK = "[REDACTED]"
SENSITIVE = re.compile(
    r"(?i)password|passwd|secret|credential|api[_-]?key|authorization|cookie|private[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|client[_-]?token|session[_-]?(?:id|token)|(?:^|[_-])token$"
)
FILE = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|\.npmrc|\.netrc|\.pypirc|id_(?:rsa|ed25519)|credentials(?:\..*)?|[^/]+\.(?:pem|p12|pfx|key))$"
)
TOKEN = re.compile(
    r"(?i)(?:sk-|pk-lf-|gh[pousr]_|github_pat_|xox[baprs]-|AIza|(?:AKIA|ASIA)(?=[A-Z0-9]{16}))[^\s\"'\\,;)]+|eyJ[\w-]+\.[\w-]+\.[\w-]+|[A-Za-z0-9/+_=-]{40,}"
)
CREDENTIAL_LINE = re.compile(
    r"(?i)(?:password|passwd|secret|credential|api[_-]?key|token|cookie|authorization|private[_-]?key)\s*[\"']?\s*[:=]|\b(?:Bearer|Basic)\s+[\w+/=-]+|-----[^\n]*PRIVATE KEY|://[^\s/@]+:[^\s/@]+@|[?&](?:signature|sig|key|code)="
)


def available(ctx):
    allowed = {s.strip() for s in os.getenv("TORTOISE_TRACE_CONTENT_REPO_IDS", "").split(",")}
    return os.getenv("TORTOISE_TRACE_DEV_CONTENT", "").lower() == "true" and all(
        str(r.scope.repo) in allowed for r in (ctx.base, ctx.head)
    )


@contextmanager
def permission(ctx, approved):
    key = enabled.set(approved is True and available(ctx))
    try:
        yield
    finally:
        enabled.reset(key)


@contextmanager
def protect_credentials(*values):
    key = _credentials.set(tuple(v for v in values if isinstance(v, str) and v))
    try:
        yield
    finally:
        _credentials.reset(key)


def _clean(value, known, depth=0):
    if depth > 25:
        return "[omitted]"
    if isinstance(value, dict):
        if any(
            FILE.search(str(value.get(k, ""))) for k in ("path", "filename", "old_path", "new_path")
        ):
            return MASK
        result = {}
        for k, v in value.items():
            if k in (
                "response_items",
                "encrypted_content",
                "reasoning",
                "embedding",
                "embeddings",
                "vector",
                "vectors",
                "json_fragment",
            ):
                continue
            key = _text(str(k), known)
            if SENSITIVE.search(str(k)):
                result[key] = MASK
            elif (
                k in ("sha", "commit_sha", "merge_base_sha", "chunk_id")
                and isinstance(v, str)
                and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", v)
                and v not in known
            ):
                result[key] = v
            elif k == "chunk_ids" and isinstance(v, list):
                result[key] = [
                    _clean({"chunk_id": item}, known, depth + 1)["chunk_id"] for item in v
                ]
            else:
                result[key] = _clean(v, known, depth + 1)
        return result
    if isinstance(value, (tuple, list)):
        if len(value) > 16 and all(isinstance(v, (float, int)) for v in value):
            return "[numeric array omitted]"
        # Unified diffs can put the name and value of a credential in different rows.
        if any(
            isinstance(row, dict)
            and isinstance(row.get("text"), str)
            and CREDENTIAL_LINE.search(row["text"])
            for row in value
        ):
            return MASK
        return [_clean(v, known, depth + 1) for v in value]
    if isinstance(value, str):
        # The Responses API carries JSON-encoded evidence, tool arguments and reports as text.
        if value.lstrip().startswith(("{", "[")):
            try:
                return json.dumps(_clean(json.loads(value), known, depth + 1), ensure_ascii=False)
            except (ValueError, RecursionError):
                pass
        return _text(value, known)
    return value if value is None or type(value) in (bool, int, float) else "[omitted]"


def _text(text, known):
    for secret in known:
        if secret in text:
            text = text.replace(secret, MASK)
    if "PRIVATE KEY-----" in text:
        return MASK
    if "\n" in text and CREDENTIAL_LINE.search(text):
        return MASK
    return "\n".join(
        MASK if CREDENTIAL_LINE.search(line) else TOKEN.sub(MASK, line) for line in text.split("\n")
    )


def clean(value):
    known = [
        *_credentials.get(),
        *(v for k, v in os.environ.items() if SENSITIVE.search(k) and len(v) >= 4),
    ]
    # Keys split across diff/source rows must be withheld together.
    serialized = json.dumps(value, ensure_ascii=False)
    if "PRIVATE KEY-----" in serialized or len(serialized) > 256_000:
        return "[sensitive or oversized observation omitted]"
    return _clean(value, known)


def _signature(span_id, data):
    return hmac.new(_KEY, f"{span_id}:{data}".encode(), hashlib.sha256).hexdigest()


def seal(span, fields):
    if fields:
        data = json.dumps(fields, ensure_ascii=False, allow_nan=False)
        span.set_attribute(ENVELOPE, data)
        span.set_attribute(SIGNATURE, _signature(span.get_span_context().span_id, data))


def approved_fields(span_id, attrs):
    data = attrs.get(ENVELOPE)
    sig = attrs.get(SIGNATURE)
    if (
        isinstance(data, str)
        and isinstance(sig, str)
        and hmac.compare_digest(sig, _signature(span_id, data))
    ):
        return json.loads(data)
    return {}


def model_request(payload, output_limit):
    obs = active.get()
    if obs is not None and obs.trace_context:
        obs.model = payload["model"]
        obs.parameters = dict(
            service_tier=payload["service_tier"],
            reasoning_effort=payload["reasoning"]["effort"],
            max_output_tokens=output_limit,
            store=False,
        )
        obs.details["available_tools"] = [t["name"] for t in payload.get("tools", [])]
        obs.details["tool_choice"] = "auto" if payload.get("tools") else "none"
        if "parallel_tool_calls" in payload:
            obs.parameters["parallel_tool_calls"] = payload["parallel_tool_calls"]
        obs.parameters["response_format"] = "json_schema"
        # Record the post-trimming packet that actually reached the provider.
        if payload["input"] and payload["input"][-1].get("role") == "user":
            try:
                packet = json.loads(payload["input"][-1]["content"])
                if isinstance(packet, dict):
                    obs.details["submitted_evidence_ids"] = [
                        k for k in packet if re.fullmatch(r"C[0-9]+", k)
                    ]
            except (KeyError, TypeError, ValueError, RecursionError):
                pass
        if enabled.get():
            messages = []
            for item in payload["input"]:
                if item.get("role") in ("system", "user", "assistant", "tool"):
                    messages.append(item)
                elif item.get("type") == "function_call_output":
                    messages.append(
                        dict(
                            role="tool",
                            tool_call_id=item.get("call_id"),
                            content=item.get("output"),
                        )
                    )
                elif item.get("type") == "function_call":
                    messages.append(
                        dict(
                            role="assistant",
                            tool_calls=[
                                {
                                    "id": item.get("call_id"),
                                    "type": "function",
                                    "function": {
                                        "name": item.get("name"),
                                        "arguments": item.get("arguments"),
                                    },
                                }
                            ],
                        )
                    )
            obs.content("input", messages)


def model_response(response):
    """Retain visible partial outputs even when the provider or report validator rejects a turn."""
    obs = active.get()
    if not (obs and obs.trace_context and enabled.get()):
        return
    try:
        calls = [
            dict(
                id=item.call_id,
                type="function",
                function=dict(name=item.name, arguments=item.arguments),
            )
            for item in response.output
            if item.type == "function_call"
        ]
        message = dict(role="assistant", content=response.output_text or None)
        if calls:
            message["tool_calls"] = calls
        obs.content("output", message)
    except Exception:
        # An unreadable provider response must not affect review execution.
        return
