"""ContextBench Verified. Gold is loaded separately so it cannot reach a scorer."""

import hashlib
import json
import re
from dataclasses import dataclass, field

import pyarrow.parquet as pq

PUBLIC = ["instance_id", "original_inst_id", "repo", "repo_url", "language", "base_commit", "patch"]


@dataclass(frozen=True)
class Instance:
    instance_id: str
    original_inst_id: str
    repo: str
    repo_url: str
    language: str
    base_commit: str
    patch: str = field(repr=False)


@dataclass(frozen=True)
class GoldSpan:
    """An inclusive line range at the instance's base commit."""

    path: str
    start: int
    end: int
    content: str = field(default="", repr=False)


def normalize_path(path):
    # Annotations mix repo-relative and container paths.
    path = re.sub(r"^/workspace/[^/]+/", "", path.replace("\\", "/"))
    path = re.sub(r"^/testbed/", "", path)
    return re.sub(r"^(\./|/)+", "", path)


def patched_paths(patch):
    return {
        m.strip()
        for m in re.findall(r"^(?:--- a/|\+\+\+ b/|rename from |rename to )(.+?)\t?$", patch, re.M)
    }


def load_gold(parquet, instance_id):
    table = pq.read_table(parquet, columns=["gold_context"], filters=[("instance_id", "=", instance_id)])
    spans = {}
    for g in json.loads(table.column(0)[0].as_py()):
        if not g.get("file") or g.get("start_line") is None:
            continue
        key = (normalize_path(g["file"]), max(1, g["start_line"]), max(1, g["end_line"]))
        spans.setdefault(key, GoldSpan(*key, g.get("content") or ""))
    return list(spans.values())


def select(parquet, config):
    """Seeded hash order: a 50-instance sample is always a prefix of the 500-instance run."""
    rows = [Instance(**r) for r in pq.read_table(parquet, columns=PUBLIC).to_pylist()]
    if config.ids:
        chosen = [r for r in rows if any(r.instance_id == i or r.instance_id.endswith("__" + i) for i in config.ids)]
        if len(chosen) != len(config.ids):
            raise ValueError(f"Matched {len(chosen)} of {len(config.ids)} requested instance ids")
        return chosen
    rows = [
        r for r in rows
        if (not config.languages or r.language in config.languages)
        and (not config.repositories or r.repo in config.repositories)
    ]
    if config.require_outside_gold:
        gold = dict(zip(*(c.to_pylist() for c in pq.read_table(parquet, columns=["instance_id", "gold_context"]).columns)))
        rows = [
            r for r in rows
            if {normalize_path(g["file"]) for g in json.loads(gold[r.instance_id])} - patched_paths(r.patch)
        ]
    rows.sort(key=lambda r: hashlib.sha256(f"{config.seed}:{r.instance_id}".encode()).digest())
    return rows[: config.instances]


def patch_lines(patch):
    """Added plus removed lines: a size measure available before any preparation."""
    return sum(1 for line in patch.splitlines()
               if line[:1] in "+-" and not line.startswith(("+++ ", "--- ")))


def allocate(rows, n):
    """({language: rows}, {language: slots}): slots in proportion to each language's share, by
    largest remainder, with at least one per language while slots last."""
    by = {}
    for r in rows:
        by.setdefault(r.language, []).append(r)
    languages = sorted(by, key=lambda x: (-len(by[x]), x))
    share = {x: n * len(by[x]) / len(rows) for x in languages}
    slots = {x: min(len(by[x]), max(1, int(share[x]))) for x in languages}
    while sum(slots.values()) > n:
        x = max((x for x in languages if slots[x] > 1), key=lambda x: (slots[x] - share[x], x))
        slots[x] -= 1
    while sum(slots.values()) < n:
        x = max((x for x in languages if slots[x] < len(by[x])), key=lambda x: (share[x] - slots[x], x))
        slots[x] += 1
    return {x: by[x] for x in languages}, slots


def stratified(rows, n, seed):
    """`n` instances by stratified systematic sampling: slots per language in proportion; within a
    language, instances ordered by repository, then patch size, then a seeded hash, and taken at
    even intervals from a seeded offset. Repositories are covered in proportion to their size and
    small to large changes appear within each. Public fields only: never gold, never results."""
    n = min(n, len(rows))
    by, slots = allocate(rows, n)
    chosen = []
    for x, group in by.items():
        k = slots[x]
        group = sorted(group, key=lambda r: (r.repo, patch_lines(r.patch),
                                             hashlib.sha256(f"{seed}:{r.instance_id}".encode()).digest()))
        step = len(group) / k
        offset = int.from_bytes(hashlib.sha256(f"{seed}:{x}".encode()).digest()[:8], "big") / 2**64 * step
        chosen += [group[min(len(group) - 1, int(offset + i * step))] for i in range(k)]
    return chosen


def representative(rows, n):
    """`n` instances spread across languages in proportion, and across patch sizes within each
    language. Uses only public fields, never gold, so the choice cannot favour a strategy."""
    by, slots = allocate(rows, n)
    languages = list(by)
    chosen = []
    for x in languages:
        group = sorted(by[x], key=lambda r: (patch_lines(r.patch), r.instance_id))
        k = slots[x]
        # Midpoints of k equal size bands: small, medium and large changes all appear.
        chosen += [group[min(len(group) - 1, int((i + 0.5) * len(group) / k))] for i in range(k)]
    return chosen
