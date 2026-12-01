"""Framework-independent tool catalog and dispatcher. Only JSON arguments cross this boundary."""

import json
import time
from dataclasses import replace
from itertools import islice
from pydantic import ValidationError
from backend.retrieval.lexical.service import NotReady
from backend.retrieval.semantic.provider import Config
from backend.retrieval.semantic.service import Busy, ConsentError
from observability.tracing import Operation, Outcome, operation, trace_reference
from . import schemas
from .source import ToolError, patch_lines

RESPONSE_BYTES = 16_384
TOOLS = {
    "lexical_search": (
        schemas.Lexical,
        Operation.TOOL_LEXICAL,
        "Find ranked code chunks by identifiers or keywords in the selected PR snapshot. Returns chunk IDs, source lines, scores and bounded excerpts.",
    ),
    "semantic_search": (
        schemas.Search,
        Operation.TOOL_SEMANTIC,
        "Find chunks by meaning in the selected semantic index. Cached queries are local. Uncached embeddings require host approval of the exact cost plan.",
    ),
    "relational_search": (
        schemas.Relational,
        Operation.TOOL_RELATIONAL,
        "Find a symbol by name or path, inspect its definition, or traverse references and calls. Use the returned symbol ID in the same revision. Traversals include directed evidence and source locations.",
    ),
    "list_files": (schemas.Directory, Operation.TOOL_DIRECTORY, "List a directory at a pinned revision. Start at the root and use next_offset to continue."),
    "read_file": (
        schemas.FileRead,
        Operation.TOOL_FILE,
        "Read a numbered window of a tracked UTF-8 file at the PR base or head. Returns overlapping indexed chunk IDs when available and a continuation line.",
    ),
    "get_pr_diff": (
        schemas.Diff,
        Operation.TOOL_DIFF,
        "Read one file of the bound PR comparison, from its merge base to its pinned head. Returns unified patch lines with old/new coordinates and a next cursor for additional lines or files.",
    ),
}


def definitions() -> list[dict]:
    """Chat Completions function descriptors. The inner function also describes a generic tool."""
    return [
        {
            "type": "function",
            "function": {"name": name, "description": desc, "parameters": model.model_json_schema()},
        }
        for name, (model, _, desc) in TOOLS.items()
    ]


def size(value):
    return len(json.dumps(value, ensure_ascii=True, allow_nan=False).encode("ascii"))


def excerpt(value, max_chars):
    return {"text": value[:max_chars], "text_truncated": len(value) > max_chars}


def page(meta, rows, *, reserve=0):
    result = dict(ok=True, **meta, items=[], truncated=False)
    used = size(result) + reserve
    for row in rows:
        cost = size(row) + 2
        if used + cost > RESPONSE_BYTES:
            result["truncated"] = True
            if not result["items"]:
                raise ToolError("response_limit", "One result exceeds the tool response size limit.")
            break
        result["items"].append(row)
        used += cost
    return result


def symbol(n):
    return {k: n[k] for k in ("id", "qualified", "kind", "path", "start_line", "end_line")} | {
        "chunk_ids": n["chunk_ids"][:8],
        "chunk_ids_truncated": len(n["chunk_ids"]) > 8,
    }


class ReviewTools:
    def __init__(self, context, lexical, semantic, relational, source, *, embedding_config=None, embedding_budget=None):
        self.context = context
        self.lexical, self.semantic, self.relational = lexical, semantic, relational
        self.source = source
        self.embedding_budget = embedding_budget
        self.compact_diff = False
        self.source_windows = None  # Enabled only on the worker-owned dispatcher copy.
        self.embedding_config = embedding_config

    def invoke(self, name: str, arguments: dict) -> dict:
        """Return a JSON-compatible success or a sanitized, structured error."""
        spec = TOOLS.get(name) if isinstance(name, str) else None
        repo_ref = trace_reference("repo", "github/" + self.context.base.name.casefold())
        with operation(spec[1] if spec else Operation.TOOL_INVALID, repo_ref=repo_ref) as span:
            start = time.perf_counter()
            try:
                if spec is None:
                    raise ToolError("unknown_tool", "Unknown review tool.")
                if (name.endswith("_search") and self.context.base.publications is not None
                        and isinstance(arguments,dict)):
                    arguments={"revision":"base",**arguments}
                try:
                    args = spec[0].model_validate(arguments)
                except ValidationError as exc:
                    span.exception(exc)
                    raise ToolError(
                        "invalid_arguments", "Arguments do not match this tool's schema."
                    ) from None
                span.content("input", args.model_dump(exclude_none=True))
                if name == "get_pr_diff":
                    result = self._diff(args)
                else:
                    rev = self.context.revision(args.revision)
                    if name.endswith("_search") and rev.publications is not None:
                        scope = dict(rev.publications).get(name)
                        if scope is None:
                            raise ToolError("index_unavailable", "No compatible publication for this pinned revision.")
                        if (scope.repo, scope.sha) != (rev.scope.repo, rev.scope.sha):
                            raise ToolError("scope_mismatch", "Publication is outside the pinned revision.")
                        rev = replace(rev, scope=scope)
                    meta = dict(revision=args.revision, **rev.identity())
                    if name == "list_files":
                        rows,total,partial = self.source.directory(rev,args.directory,args.offset)
                        result = page(dict(**meta, directory=args.directory),rows)
                        end = args.offset + len(result["items"])
                        result.update(next_offset=end if end < total else None, tree_truncated=partial)
                    elif name == "read_file":
                        result = self._read(rev, args, meta)
                    elif name == "relational_search":
                        result = self._graph(rev, args, meta)
                    else:
                        result = self._search(name, rev, args, meta, span)
                if size(result) > RESPONSE_BYTES:
                    raise ToolError("response_limit", "Response exceeds the tool size limit.")
                span.content("output", result)
                span.item_count = len(result["items"])
                return result
            except ToolError as exc:
                span.exception(exc)
                error = exc.error
            except ConsentError as exc:
                span.exception(exc)
                error = dict(
                    code="approval_required", message="The semantic query needs a current approved plan."
                )
            except NotReady as exc:
                span.exception(exc)
                error = dict(
                    code="index_unavailable", message="No lexical index is published for this revision."
                )
            except Busy as exc:
                span.exception(exc)
                error = dict(code="busy", message="The index is busy. Retry this tool call.")
            except Exception as exc:
                span.exception(exc)
                error = dict(
                    code="tool_failed",
                    message="Unable to complete this operation for the pinned snapshot.",
                )
            finally:
                span.latency_ms = (time.perf_counter() - start) * 1000
            span.failure(error["code"], recoverable=error["code"] not in {"budget_exhausted", "scope_mismatch"})
            span.content("output", dict(ok=False, error=error))
            return dict(ok=False, error=error)

    def _search(self, name, rev, args, meta, span):
        if name == "lexical_search":
            run = self.lexical.search(rev.scope, args.query, k=args.limit, exact=args.exact)[0]
        else:
            cfg = self.embedding_config or Config.load()
            if rev.embedding:
                cfg=replace(cfg,model=rev.embedding[0],dimensions=rev.embedding[1])
            span.model = cfg.model
            if self.embedding_budget is not None:
                cfg = replace(cfg, retries=0)
            if not self.semantic.status(rev.scope, cfg)["publication"]:
                raise ToolError("index_unavailable", "No semantic index is published for this revision.")
            plan = self.semantic.preview(rev.scope, cfg, "query", args.query)
            approved = plan["plan"] in self.context.approved_embedding_plans
            reservation = None
            if plan["cache_misses"] and self.embedding_budget is not None and plan["fits"]:
                reservation = self.embedding_budget.reserve(
                    plan["input_tokens"] * (1 + cfg.retries), plan["max_cost"]
                )
                approved = True
            if plan["cache_misses"] and not approved:
                raise ToolError(
                    "approval_required",
                    "Host approval is required for this query embedding.",
                    plan=plan["plan"],
                    max_cost_usd=plan["max_cost"],
                )
            run = self.semantic.execute_queries(
                rev.scope, cfg, "query", args.query, args.limit, plan["plan"], approved
            )

            if isinstance(run.get("cache_hit"), bool):
                span.cache_hits = int(run["cache_hit"])
            if reservation is not None and (run["cache_hit"] or run["query_input_tokens"] > 0):
                self.embedding_budget.settle(reservation, run["query_input_tokens"], 0, run["query_cost"])

        def hits():
            for h in run["results"]:
                if (h["repo"], h["sha"]) != (rev.scope.repo, rev.scope.sha):
                    raise ToolError(
                        "scope_mismatch", "Search returned a result outside the bound snapshot."
                    )
                yield {
                    k: h[k] for k in ("chunk_id", "path", "start_line", "end_line", "symbol", "score")
                } | excerpt(h["original"], 180)

        result = page(meta, hits())
        result["truncated"] |= any(r["text_truncated"] for r in result["items"])
        return result

    def _graph(self, rev, args, meta):
        if not self.relational.status(rev.scope)["publication"]:
            raise ToolError("index_unavailable", "No relational index is published for this revision.")
        body = args.model_dump(exclude_none=True, exclude={"revision"})
        d = self.relational.execute(rev.scope, "query", body)
        if (d["repo"], d["sha"]) != (rev.scope.repo, rev.scope.sha):
            raise ToolError("scope_mismatch", "Graph returned a result outside the bound snapshot.")
        if args.operation == "find_symbol":
            return page(meta, map(symbol, d["nodes"]))
        if args.operation == "get_definition":
            n = d["definition"]
            result = page(meta, [symbol(n) | excerpt(n["original"], 1400)])
            result["truncated"] = result["items"][0]["text_truncated"] or n.get("truncated", False)
            return result
        nodes = {n["id"]: n for n in [d["selected"], *d["nodes"]]}
        by_edge = {m["edge"]["id"]: m["edge"] for m in d["matches"]}

        def edge(e):
            return {
                k: e[k]
                for k in (
                    "id",
                    "src",
                    "dst",
                    "type",
                    "status",
                    "path",
                    "start_line",
                    "end_line",
                    "start_byte",
                    "end_byte",
                )
            } | {"evidence": e["evidence"][:160], "evidence_truncated": len(e["evidence"]) > 160}

        def matches():
            for m in d["matches"]:
                yield dict(
                    target=symbol(nodes[m["node_id"]]) if m["node_id"] else None,
                    distance=m["distance"],
                    relationship_path=[edge(by_edge[i]) for i in m["relationship_path"]],
                )

        return page(
            dict(**meta, selected=symbol(d["selected"]), limited_by=d["traversal"]["limited_by"]),
            matches(),
        )

    def _read(self, rev, args, meta):
        key = (rev.scope.repo, rev.scope.sha, args.path)
        total, saved = (self.source_windows or {}).get(key, (None, {}))
        first = args.start_line
        end = first + args.line_count
        if total is None or any(n not in saved for n in range(first, min(end, total + 1))):
            raw = self.source.read(rev, args.path)
            try:
                if b"\0" in raw:
                    raise ValueError()
                lines = raw.decode("utf-8").split("\n") if raw else []
                if lines and lines[-1] == "":
                    lines.pop()
            except ValueError:
                raise ToolError("unsupported_file", "Only UTF-8 text files can be read.") from None
            total = len(lines)
            for n in range(first, min(end, total + 1)):
                if n not in saved:
                    saved[n] = dict(line=n, **excerpt(lines[n-1].removesuffix("\r"), 600))
            if self.source_windows is not None:
                self.source_windows[key] = total, saved
        if first > max(1, total):
            raise ToolError("range_unavailable", "Start line is beyond the end of this file.")
        rows = (saved[n] for n in range(first, min(end, total + 1)))
        result = page(dict(**meta, path=args.path), rows, reserve=1800)
        last = first + len(result["items"]) - 1
        result.update(
            self.source.chunks(rev, args.path, range(first, last + 1))
            if last >= first
            else dict(chunk_ids=[], chunk_ids_truncated=False)
        )
        result["next_start_line"] = last + 1 if last < total else None
        result["truncated"] |= bool(result["next_start_line"]) or any(
            r["text_truncated"] for r in result["items"]
        )
        return result

    def _diff(self, args):
        ctx = self.context
        ancestor, files = self.source.comparison
        meta = dict(
            pr_number=ctx.pr_number,
            base=ctx.base.identity(),
            head=ctx.head.identity(),
            merge_base_sha=ancestor,
            files_available=len(files),
            file_list_may_be_incomplete=len(files) >= 300,
        )
        if not files and args.file_index == args.line_offset == 0:
            return dict(**page(meta, []), next=None)
        if args.file_index >= len(files):
            raise ToolError("range_unavailable", "File index is outside the available comparison.")
        f = files[args.file_index]
        patch = f.get("patch")
        old = f.get("previous_filename", f["filename"]) if f["status"] != "added" else None
        new = f["filename"] if f["status"] != "removed" else None
        meta.update(
            file_index=args.file_index,
            old_path=old,
            new_path=new,
            status=f["status"],
            patch_available=patch is not None,
        )
        window = list(islice(patch_lines(patch), args.line_offset, args.line_offset + 31))
        if args.line_offset and not window:
            raise ToolError("range_unavailable", "Patch cursor is beyond the available patch.")
        rows = ({**r, **excerpt(r["text"], 500)} for r in window[:30])
        if self.compact_diff:
            # Keep a complete review page small enough for the next evidence packet.
            bounded = []
            used = 0
            for row in rows:
                while size(row) > 1500 and row["text"]:
                    row["text"] = row["text"][:len(row["text"]) // 2]
                    row["text_truncated"] = True
                used += size(row) + 2
                if used > 1800:
                    break
                bounded.append(row)
            rows = bounded
        result = page(meta, rows, reserve=3200)
        count = len(result["items"])
        cursor = None
        if len(window) > count:
            cursor = dict(file_index=args.file_index, line_offset=args.line_offset + count)
        elif args.file_index + 1 < len(files):
            cursor = dict(file_index=args.file_index + 1, line_offset=0)
        result["next"] = cursor
        for side, key, path, rev in (
            ("old", "old_line", old, ctx.base),
            ("new", "new_line", new, ctx.head),
        ):
            coords = [r[key] for r in result["items"] if r[key] is not None]
            # Old line coordinates belong to the merge base, which can differ from the approved base tip.
            result[side + "_chunks"] = (
                self.source.chunks(rev, path, coords)
                if coords and path and (side == "new" or ancestor == rev.scope.sha)
                else dict(chunk_ids=[], chunk_ids_truncated=False)
            )
        result["truncated"] |= (
            bool(cursor)
            or meta["file_list_may_be_incomplete"]
            or any(r["text_truncated"] for r in result["items"])
        )
        return result
