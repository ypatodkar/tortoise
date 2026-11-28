"""Local, byte-addressed syntax facts and structural chunks of immutable Git blobs."""

import bisect
import hashlib
import json
from pathlib import PurePosixPath

import tree_sitter_javascript as js
import tree_sitter_python as py
import tree_sitter_typescript as ts
from tree_sitter import Language, Parser

from observability.tracing import Operation, operation

GRAMMARS = {
    name: Language(factory())
    for name, factory in {
        "Python": py.language,
        "JavaScript": js.language,
        "JSX": js.language,
        "TypeScript": ts.language_typescript,
        "TSX": ts.language_tsx,
    }.items()
}
EXTENSIONS = (
    dict.fromkeys((".js", ".mjs", ".cjs"), "JavaScript")
    | dict.fromkeys((".ts", ".cts", ".mts"), "TypeScript")
    | {
        ".jsx": "JSX",
        ".tsx": "TSX",
        ".py": "Python",
        ".pyi": "Python",
    }
)
EXCLUDED_DIRS = {
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "vendor",
    "coverage",
    "__generated__",
    "generated",
    "datasets",
    "fixtures",
    "third_party",
    ".next",
}
FUNCTIONS = {
    "function_definition",
    "function_declaration",
    "function_expression",
    "generator_function",
    "generator_function_declaration",
    "arrow_function",
    "method_definition",
    "function_signature",
    "method_signature",
    "abstract_method_signature",
    "lambda",
}
CLASSES = {"class_definition", "class_declaration", "abstract_class_declaration", "class"}
IMPORTS = {"import_statement", "import_from_statement", "future_import_statement", "import_alias"}
COMMENTS = {"comment", "html_comment"}


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def classify(file, max_size):
    if file["kind"] != "file" or not isinstance(file["path"], str):
        return None, "non-source entry"
    path = PurePosixPath(file["path"].lower())
    lang = EXTENSIONS.get(path.suffix)
    if not lang:
        return None, "unsupported language"
    if (
        set(path.parts) & EXCLUDED_DIRS
        or path.name.endswith(
            (".min.js", ".bundle.js", ".generated.ts", ".generated.js", "_pb2.py", ".lock.js")
        )
        or ".generated." in path.name
        or path.name.startswith("lockfile.")
    ):
        return lang, "excluded path"
    if file["size_bytes"] > max_size:
        return lang, "file size limit"
    return lang, None


def nodes(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


def location(node):
    return dict(
        start_byte=node.start_byte,
        end_byte=node.end_byte,
        start_line=node.start_point.row + 1,
        end_line=node.end_point.row + (1 if node.end_point.column else 0),
    )


def clean(source, comments, start, end):
    # Keep all JS line terminators (including Unicode separators) for ASI.
    result = bytearray(source[start:end])
    for left, right in comments:
        if left >= end:
            break
        a, b = max(start, left), min(end, right)
        if a < b:
            masked = "".join(
                ch if ch in "\t\r\n\u2028\u2029" else " " * len(ch.encode()) for ch in source[a:b].decode()
            )
            result[a - start : b - start] = masked.encode()
    return bytes(result)


def split_ranges(source, start, end, limit, boundaries, lines):
    while end - start > limit:
        ceiling = start + limit
        # Prefer the end of a statement, then a physical line, then a UTF-8 boundary.
        cut = ceiling
        for points in (boundaries, lines):
            idx = bisect.bisect_right(points, ceiling) - 1
            if idx >= 0 and points[idx] > start + limit // 3:
                cut = points[idx]
                break
        while source[cut] & 0xC0 == 0x80:
            cut -= 1
        yield start, cut
        start = cut
    if start < end:
        yield start, end


def declaration(node, owner, language, source, text, facts, symbols, top_ranges):
    kind, parent, field = node.type, node.parent, node.child_by_field_name
    name = field("name")
    wrapper = node
    binding = parent
    # React.memo and forwardRef bind the inner callback to the exported variable.
    while binding and binding.type == "arguments" and binding.parent.type == "call_expression":
        callee = binding.parent.child_by_field_name("function")
        if not callee or text(callee).split(".")[-1] not in {"memo", "forwardRef"}:
            break
        wrapper = binding.parent
        binding = wrapper.parent
    if (
        name is None
        and binding
        and binding.type
        in {
            "variable_declarator",
            "pair",
            "assignment_expression",
            "assignment",
            "public_field_definition",
            "field_definition",
        }
    ):
        name = next(
            (
                binding.child_by_field_name(k)
                for k in ("name", "key", "left", "property")
                if binding.child_by_field_name(k)
            ),
            None,
        )
        wrapper = binding
    label = text(name) if name else None
    if not label and binding and binding.type == "export_statement":
        label = "default"
    if not label:
        facts.append(
            {
                **location(node),
                "kind": "class" if kind in CLASSES else "function",
                "name": None,
                "owner": owner["symbol"] if owner else None,
            }
        )
        return owner
    while wrapper.parent and wrapper.parent.type in {
        "export_statement",
        "decorated_definition",
        "lexical_declaration",
        "variable_declaration",
    }:
        if wrapper.parent.type.endswith("declaration") and len(wrapper.parent.named_children) > 1:
            break
        wrapper = wrapper.parent
    qualified = owner["symbol"] + "." + label if owner else label
    if kind in CLASSES:
        category = "class"
    elif kind in {"method_definition", "method_signature", "abstract_method_signature"} or (
        owner and owner["type"] == "class" and kind == "function_definition"
    ):
        category = "method"
    elif (
        language != "Python"
        and (label[:1].isupper() or label == "default")
        and any(n.type.startswith("jsx_") for n in nodes(node))
    ):
        category = "component"
    else:
        category = "function"
    enclosing = dict(
        type=category,
        symbol=qualified,
        parent=owner["symbol"] if owner else None,
        **location(wrapper),
    )
    # Include adjacent declaration comments in the original view and prompt.
    previous = wrapper.prev_named_sibling
    while (
        previous and previous.type in COMMENTS and previous.end_point.row + 1 >= enclosing["start_line"] - 1
    ):
        if previous.parent != wrapper.parent or source[previous.end_byte : enclosing["start_byte"]].strip():
            break
        enclosing["start_byte"] = previous.start_byte
        enclosing["start_line"] = previous.start_point.row + 1
        previous = previous.prev_named_sibling
    if wrapper.parent and wrapper.parent.type in {"module", "program"}:
        top_ranges.add((enclosing["start_byte"], wrapper.end_byte))
    symbols.append(enclosing)
    facts.append({**location(node), "kind": category, "name": label, "owner": enclosing["parent"]})
    return enclosing


def extract_facts(node, enclosing, language, text, facts, comments, imports):
    kind, parent, field = node.type, node.parent, node.child_by_field_name
    fact = value = None
    if kind in COMMENTS:
        comment = text(node)
        if (
            (node.start_byte == 0 and comment.startswith("#!"))
            or comment.startswith(("# type:", "// @ts-", "/// <reference ", "/* @jsx", "/** @jsx"))
            or (
                language == "Python"
                and node.start_point.row < 2
                and ("coding:" in comment or "coding=" in comment)
            )
        ):
            fact = "directive"
        else:
            comments.append((node.start_byte, node.end_byte))
    elif kind in IMPORTS:
        fact, value = "import", text(node)
        imports.append(value)
    elif kind in {"call", "call_expression", "new_expression"}:
        target = field("function") or field("constructor")
        if target:
            fact, value = "call", text(target)
    elif kind in {
        "identifier",
        "property_identifier",
        "type_identifier",
        "shorthand_property_identifier",
    }:
        fact, value = "identifier", text(node)
    elif kind in {"parameters", "formal_parameters", "lambda_parameters"}:
        for param in node.named_children:
            if param.type not in COMMENTS:
                facts.append(
                    {
                        **location(param),
                        "kind": "parameter",
                        "name": text(param),
                        "owner": enclosing["symbol"] if enclosing else None,
                    }
                )
    if parent and parent.child_by_field_name("parameter") == node:
        facts.append(
            {
                **location(node),
                "kind": "parameter",
                "name": text(node),
                "owner": enclosing["symbol"] if enclosing else None,
            }
        )
    if kind == "call_expression" and fact == "call" and value in {"require", "import"}:
        args = field("arguments")
        if args and args.named_child_count and args.named_children[0].type == "string":
            facts.append(
                {
                    **location(node),
                    "kind": "import",
                    "name": text(args.named_children[0]),
                    "owner": enclosing["symbol"] if enclosing else None,
                }
            )
            imports.append(text(args.named_children[0]))
    if (
        language == "Python"
        and kind == "expression_statement"
        and node.named_child_count
        and node.named_children[0].type in {"string", "concatenated_string"}
        and parent
        and parent.type in {"module", "block"}
        and (parent.type == "module" or parent.parent.type in {"function_definition", "class_definition"})
        and next((n for n in parent.named_children if n.type != "comment"), None) == node
    ):
        prefixes = [text(n).lower().rstrip("\x22\x27") for n in nodes(node) if n.type == "string_start"]
        if all(prefix in {"", "r", "u"} for prefix in prefixes):
            fact, value = "docstring", None
    if fact:
        facts.append(
            {
                **location(node),
                "kind": fact,
                "name": value,
                "owner": enclosing["symbol"] if enclosing else None,
            }
        )


def analyze(source, language, max_bytes):
    """Return syntax facts once per file; original and cleaned text are reconstructed on demand."""
    if max_bytes < 16:
        raise ValueError("chunk limit too small")
    source.decode("utf-8")  # Reject unsupported encodings without changing offsets.
    if b"\0" in source:
        raise ValueError("binary")
    with operation(Operation.PARSE):
        root = Parser(GRAMMARS[language]).parse(source).root_node
        if root.has_error:
            raise ValueError("invalid syntax")
    facts, comments, symbols, boundaries = [], [], [], set()
    imports = []
    lines = [0] + [i + 1 for i, b in enumerate(source) if b == 10]

    def text(node):
        return source[node.start_byte : node.end_byte].decode()

    with operation(Operation.EXTRACT):
        top_ranges = set()
        stack = [(root, None)]
        while stack:
            node, owner = stack.pop()
            kind = node.type
            parent = node.parent
            enclosing = owner
            if kind in FUNCTIONS | CLASSES:
                enclosing = declaration(node, owner, language, source, text, facts, symbols, top_ranges)
            extract_facts(node, enclosing, language, text, facts, comments, imports)
            if parent and parent.type in {"module", "program", "block", "statement_block", "class_body"}:
                boundaries.add(node.end_byte)
            stack.extend((child, enclosing) for child in reversed(node.named_children))

    with operation(Operation.CHUNK) as measured:
        ranges = list(symbols)
        # Cover module-level statements between outer declarations (including anonymous callbacks).
        cursor = 0
        for start, end in sorted(top_ranges):
            if cursor < start:
                ranges.append(
                    dict(start_byte=cursor, end_byte=start, symbol="<module>", parent=None, type="module")
                )
            cursor = end
        if cursor < len(source):
            ranges.append(
                dict(start_byte=cursor, end_byte=len(source), symbol="<module>", parent=None, type="module")
            )
        chunks = []
        points = sorted(boundaries)
        with operation(Operation.PREPROCESS):
            for item in ranges:
                for part, (a, b) in enumerate(
                    split_ranges(source, item["start_byte"], item["end_byte"], max_bytes, points, lines), 1
                ):
                    if not clean(source, comments, a, b).strip():
                        continue
                    chunks.append(
                        {
                            **item,
                            "start_byte": a,
                            "end_byte": b,
                            "part": part,
                            "start_line": bisect.bisect_right(lines, a),
                            "end_line": bisect.bisect_right(lines, b - 1),
                            "content_hash": hashlib.sha256(source[a:b]).hexdigest(),
                        }
                    )
        measured.item_count = len(chunks)
    return facts, comments, imports, chunks
