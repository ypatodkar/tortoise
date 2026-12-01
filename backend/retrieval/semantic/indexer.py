"""Prepare immutable, versioned inputs and checkpoint independent batch successes."""

import hashlib
import json
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from threading import Lock

from observability.tracing import Operation, Outcome, operation
from .provider import ProviderError, digest, validated


@dataclass(frozen=True)
class Item:
    hash: str
    text: str
    tokens: int


def representation(doc, cleaned):
    return json.dumps(
        dict(
            path=doc["path"],
            language=doc["language"],
            symbol=doc["symbol"],
            description=doc.get("description") or "",
            keywords=doc.get("keywords") or [],
            code=cleaned,
        ),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def prepare(source, scope, cfg):
    read = source.reader(scope)
    docs, items = [], {}
    for doc in source.manifest(scope):
        _, cleaned = read(doc)
        text = representation(doc, cleaned)
        input_hash = hashlib.sha256(text.encode()).hexdigest()
        key = digest((cfg.identity, input_hash))
        docs.append(({**doc, "input_hash": input_hash}, key))
        if key not in items:
            items[key] = Item(key, text, cfg.estimate_tokens(text))
    return docs, items


def batches(items, cfg):
    group = []
    tokens = 0
    voyage = cfg.provider == "voyage"
    limit = min(cfg.batch_tokens, cfg.tpm, 32000 if voyage else 300000)
    batch_size = min(cfg.batch_size, 1000) if voyage else cfg.batch_size
    for item in items:
        if not 0 < item.tokens <= min(32000 if voyage else 8191, limit):
            raise ValueError(
                "An input exceeds the per-input or configured request token limit. Review batch tokens and TPM."
            )
        if group and (len(group) >= batch_size or tokens + item.tokens > limit):
            yield group
            group, tokens = [], 0
        group.append(item)
        tokens += item.tokens
    if group:
        yield group


def generate(storage, budget, provider, gate, scope, key, cfg, groups, purpose, progress=lambda n: None):
    """Each retry reserves separately. Unknown provider charges remain reserved."""
    totals = dict(requests=0, input_tokens=0, cost=0.0, retries=0)
    mutex = Lock()

    def send(group):
        pending = group
        for retry in range(cfg.retries + 1):
            tokens = sum(item.tokens for item in pending)
            gate.wait(cfg, tokens)
            with operation(Operation.SEM_BATCH) as span:
                span.model = cfg.model
                span.parameters = {"dimensions": cfg.dimensions, "input_type": "document" if purpose == "index" else "query"}
                span.content("input", [i.text for i in pending])
                span.group_size = len(pending)
                span.request_count = 1
                span.retry_count = int(retry > 0)
                span.estimated_cost_usd = cfg.cost(tokens)
                attempt = budget.reserve(scope.repo, key, purpose, tokens, cfg.cost(tokens))
                with mutex:
                    totals["requests"] += 1
                    totals["retries"] += int(retry > 0)
                try:
                    response = provider.embed(cfg, [item.text for item in pending],
                                              input_type="document" if purpose == "index" else "query")
                except ProviderError as exc:
                    budget.settle(attempt, 0, 0, uncertain=exc.uncertain)
                    span.outcome = Outcome.UPSTREAM_ERROR
                    if exc.delay:
                        gate.defer(exc.delay)
                    if retry == cfg.retries or not exc.retry:
                        raise
                    gate.defer(2**retry)
                    continue
                usage = getattr(getattr(response, "usage", None), "prompt_tokens", None)
                known = type(usage) is int and usage > 0
                cost = cfg.cost(usage) if known else 0.0
                good = validated(response, len(pending), cfg.dimensions)
                owner = key if purpose == "index" else key + "/query"
                try:
                    storage.save(scope.repo, owner, {pending[i].hash: v for i, v in good.items()})
                finally:
                    budget.settle(attempt, usage if known else 0, cost, uncertain=not known)
                with mutex:
                    totals["input_tokens"] += usage if known else 0
                    totals["cost"] += cost
                    progress(len(good))
                span.input_tokens = usage if known else 0
                span.usage_cost_usd = cost
                span.failed_chunks = len(pending) - len(good)
                pending = [item for i, item in enumerate(pending) if i not in good]
                if not pending:
                    return
                span.outcome = Outcome.FAILED
        raise ValueError(
            "The embedding provider returned missing or invalid vectors. Review a refresh to retry unfinished inputs."
        )

    # Keep at most one batch per worker in flight so a failure stops further paid submissions.
    with ThreadPoolExecutor(max_workers=cfg.concurrency) as pool:
        queue = iter(groups)
        running = {
            pool.submit(copy_context().run, send, g) for _, g in zip(range(cfg.concurrency), queue)
        }
        while running:
            done = next(as_completed(running))
            running.remove(done)
            done.result()
            group = next(queue, None)
            if group:
                running.add(pool.submit(copy_context().run, send, group))
    return totals
