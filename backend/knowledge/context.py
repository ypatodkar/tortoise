"""Build bounded, chunk-specific references from existing syntax facts and immutable Git blobs."""

import hashlib
import json
import re
from bisect import bisect_left

from .structure import digest


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def clipped(text, limit):
    return text.encode()[:limit].decode(errors="ignore")


def build_contexts(rows, facts, source, config):
    imports = [f for f in facts if f["kind"] == "import"]
    declarations = [
        f for f in facts if f["kind"] in {"class", "function", "method", "component"} and f["name"]
    ]
    identifiers = sorted((f["start_byte"], f["name"]) for f in facts if f["kind"] == "identifier")
    bindings = []
    for f in facts:
        if f["kind"] != "identifier":
            continue
        a, b = f["start_byte"], f["end_byte"]
        line = source.rfind(b"\n", 0, a) + 1
        prefix = source[line:a].strip()
        if prefix not in (
            b"",
            b"const",
            b"let",
            b"var",
            b"export const",
            b"export let",
            b"type",
            b"export type",
        ):
            continue
        if re.match(rb"[ \t]*(?::[^=\n]+)?=(?!=|>)", source[b : b + 128]):
            eol = source.find(b"\n", b)
            bindings.append(dict(f, start_byte=line, end_byte=eol if eol >= 0 else len(source)))
    declarations.extend(bindings)
    positions = [pos for pos, _ in identifiers]
    for row in rows:
        context = json.loads(row["context"])
        start, end = row["start_byte"], row["end_byte"]
        names = {name for _, name in identifiers[bisect_left(positions, start) : bisect_left(positions, end)]}
        candidates = []
        for f in declarations:
            a, b = f["start_byte"], f["end_byte"]
            parent = ".".join(filter(None, (f["owner"], f["name"]))) == context["parent"]
            if parent and a < start:
                # A parent's header is relevant; sibling method bodies are independent.
                newline = source.find(b"\n", a, start)
                candidates.append((0, a, newline if newline >= 0 else start))
            elif (
                f["name"] in names
                and (b <= start or a >= end)
                and (not f["owner"] or context["symbol"].startswith(f["owner"] + "."))
            ):
                candidates.append((2, a, b))
        for f in imports:
            a, b = f["start_byte"], f["end_byte"]
            if start <= a and b <= end:
                continue
            if f["name"].startswith(('"', "'")):
                # CommonJS facts point to require(...); include the local binding.
                a = source.rfind(b"\n", 0, a) + 1
            terms = set(re.findall(r"[^\W\d]\w*", source[a:b].decode()))
            if names & terms:
                candidates.append((1, a, b))
        refs = {}
        dependency_hashes = []
        remaining = config.context_bytes
        for priority, a, b in sorted(candidates, key=lambda x: (x[0], abs(start - x[1]), x[1])):
            excerpt = source[a : min(b, a + min(384, remaining))].decode(errors="ignore").strip()
            if not excerpt or remaining < 32:
                continue
            kind = ("parent", "import", "declaration")[priority]
            key = digest(kind, excerpt)[:20]
            if key in refs:
                continue
            # Store only blob coordinates and lengths. Source is reconstructed for an authorized call.
            piece = source[a : min(b, a + min(384, remaining))].decode(errors="ignore")
            refs[key] = [kind, a, a + len(piece.encode()), len(compact(excerpt).encode()) - 2]
            if priority == 2:
                dependency_hashes.append(hashlib.sha256(source[a:b]).hexdigest())
            remaining -= len(piece.encode()) + len(key) + 24
        context.pop("imports")
        context.update(
            repository=config.repository_name,
            project_description=clipped(config.project_description, config.context_bytes),
            references=refs,
        )
        # Coordinates can move across commits. Only the selected semantic inputs determine reuse.
        identity = dict(context, references=list(refs))
        yield row["id"], compact(context), digest(identity, dependency_hashes)


def shared_header(rows, blob=None):
    context = json.loads(rows[0]["context"])
    result = {k: context[k] for k in ("path", "language")}
    if "references" not in context:
        return compact(dict(result, imports=context["imports"]))
    result.update(repository=context["repository"], project_description=context["project_description"])
    evidence = {}
    for row in rows:
        for key, (kind, a, b, size) in json.loads(row["context"])["references"].items():
            if key not in evidence:
                # The placeholder has exactly the escaped UTF-8 byte length used in the request.
                excerpt = " " * size if blob is None else blob[a:b].decode().strip()
                evidence[key] = [kind, excerpt]
    result["context_by_id"] = evidence
    return compact(result)
