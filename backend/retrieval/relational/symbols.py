"""Lower one immutable file into declarations, lexical environments and symbolic requests.

Tree-sitter facts from the structural KB supply declaration names and call targets.
The supplemental syntax walk distinguishes reads from bindings, module aliases and exports.
"""

import ast
import re
from backend.knowledge.structure import GRAMMARS, Parser, FUNCTIONS, CLASSES, digest, location

LANGUAGES = {"Python", "JavaScript"}
VERSION = "relational-v4"
IDENT = re.compile(r"^[^\W\d]\w*$", re.UNICODE)
MEMBER = re.compile(r"^[\w$]+(?:\.[\w$]+)*$")


def literal(node):
    if node is None or node.type != "string":
        return None
    try:
        value = ast.literal_eval(node.text.decode())
        return value if isinstance(value, str) else None
    except (SyntaxError, ValueError):
        return None


def extract(path, language, source, facts):
    py = language == "Python"
    tree = Parser(GRAMMARS[language]).parse(source)
    root = tree.root_node
    known = {(f["start_byte"], f["end_byte"], f["kind"]): f for f in facts}
    declarations = {
        (f["start_byte"], f["end_byte"]): f
        for f in facts
        if f["kind"] in {"function", "class", "component", "method"}
    }
    mod = digest(path, "module")
    records = {}
    environments = {mod: None}
    requests = []
    exports = []
    skipped = set()
    public_names = None

    def text(n):
        return n.text.decode() if n else ""

    def symbol(name, kind, n, owner, env, **extras):
        sid = digest(path, kind, n.start_byte, name)
        parent = records.get(owner)
        qualified = (parent["qualified"] + "." if parent and owner != mod else "") + name
        records[sid] = dict(
            id=sid,
            name=name,
            qualified=qualified,
            kind=kind,
            path=path,
            owner=owner,
            env=env,
            **location(n),
            **extras,
        )
        return sid

    records[mod] = dict(
        id=mod,
        name="<module>",
        qualified="<module>",
        kind="module",
        path=path,
        owner=None,
        env=mod,
        **location(root),
    )

    def ref(kind, owner, env, n, name, **kw):
        if kind != "IMPORTS" and not MEMBER.fullmatch(name) and not kw.get("dynamic"):
            name = "<dynamic expression>"
            kw["dynamic"] = True
        requests.append(dict(type=kind, src=owner, env=env, name=name, **location(n), **kw))

    def imp(n, spec, owner, env, local=None, member=None, prefix="", binding=None, commonjs=False):
        if local:
            alias = symbol(
                local,
                "import",
                binding or n,
                owner,
                env,
                spec=spec,
                member=member,
                prefix=prefix,
                commonjs=commonjs,
            )
            ref("IMPORTS", alias, env, n, spec, spec=spec, member=member, commonjs=commonjs)
        ref("IMPORTS", owner, env, n, spec, spec=spec, member=None, commonjs=commonjs)

    def exp(n, label, target=None, direct=None, spec=None, cjs=None):
        exports.append(dict(label=label, name=target, direct=direct, spec=spec, cjs=cjs, **location(n)))

    def require(n):
        if not n:
            return None
        if n.type == "member_expression":
            base = require(n.child_by_field_name("object"))
            if base and not base[1]:
                return base[0], text(n.child_by_field_name("property"))
        if n.type == "call_expression" and text(n.child_by_field_name("function")) == "require":
            args = n.child_by_field_name("arguments")
            if args and args.named_child_count == 1:
                spec = literal(args.named_children[0])
                if spec is not None:
                    return spec, None
        return None

    def bindings(pattern):
        if pattern is None:
            return
        if pattern.type in {"identifier", "shorthand_property_identifier_pattern"}:
            yield pattern
        elif pattern.type in {
            "rest_pattern",
            "typed_parameter",
            "list_splat_pattern",
            "dictionary_splat_pattern",
            "spread_element",
        }:
            if pattern.named_children:
                yield from bindings(pattern.named_children[0])
        elif pattern.type in {"pair_pattern", "keyword_pattern"}:
            yield from bindings(pattern.child_by_field_name("value"))
        elif pattern.type in {
            "assignment_pattern",
            "object_assignment_pattern",
            "default_parameter",
            "typed_default_parameter",
        }:
            yield from bindings(
                pattern.child_by_field_name("left") or pattern.child_by_field_name("name")
            )
        elif pattern.type in {
            "array_pattern",
            "object_pattern",
            "tuple_pattern",
            "list_pattern",
            "pattern_list",
        }:
            for child in pattern.named_children:
                yield from bindings(child)

    def walk(n, owner, env):
        nonlocal public_names
        t = n.type
        f = n.child_by_field_name
        if n.id in skipped or t in {"string", "comment", "string_fragment", "property_identifier"}:
            return
        if t in FUNCTIONS | CLASSES:
            fact = declarations.get((n.start_byte, n.end_byte), {})
            name = fact.get("name") or text(f("name"))
            if not name:
                name = f"<anonymous@{n.start_byte}>"
            kind = fact.get("kind", "class" if t in CLASSES else "function")
            parent_env = env
            # Python class bodies are not enclosing lexical scopes of their methods.
            if records[owner]["kind"] == "class" and t in FUNCTIONS:
                parent_env = environments[owner]
            internal = None
            local_only = False
            if not py and t in {"function_expression", "generator_function", "class"} and f("name"):
                internal = text(f("name"))
                binding = n.parent
                if binding and binding.type in {"variable_declarator", "pair", "assignment_expression"}:
                    name = text(
                        binding.child_by_field_name("name")
                        or binding.child_by_field_name("key")
                        or binding.child_by_field_name("left")
                    )
                else:
                    local_only = True
            sid = symbol(
                name,
                kind,
                n,
                owner,
                env,
                internal=internal,
                local_only=local_only,
                static=not py and any(c.type == "static" for c in n.children),
            )
            environments[sid] = parent_env
            if f("name"):
                skipped.add(f("name").id)
            bases = f("superclasses") or next(
                (c for c in n.named_children if c.type == "class_heritage"), None
            )
            if bases:
                for base in bases.named_children:
                    ref("INHERITS", sid, env, base, text(base))
                skipped.add(bases.id)
            params = f("parameters") or f("parameter")
            if params:
                skipped.add(params.id)
                children = (
                    params.named_children
                    if params.type in {"formal_parameters", "parameters", "lambda_parameters"}
                    else [params]
                )
                for i, p in enumerate(children):
                    for pn in bindings(p):
                        receiver = (
                            py
                            and kind == "method"
                            and i == 0
                            and n.parent
                            and b"@staticmethod"
                            not in (
                                n.parent.text[: n.start_byte - n.parent.start_byte]
                                if n.parent.type == "decorated_definition"
                                else b""
                            )
                        )
                        symbol(text(pn), "parameter", pn, sid, sid, receiver=owner if receiver else None)
            for child in n.named_children:
                walk(child, sid, sid)
            return
        if not py and t in {"statement_block", "for_statement", "for_in_statement", "catch_clause"}:
            block = digest(path, "block", n.start_byte, n.end_byte)
            environments[block] = env
            env = block
        if py and t in {"import_statement", "import_from_statement"}:
            module = text(f("module_name"))
            for item in n.children_by_field_name("name"):
                original = text(item.child_by_field_name("name") or item)
                alias = text(item.child_by_field_name("alias"))
                if module:
                    imp(item, module, owner, env, alias or original, original, binding=item)
                else:
                    local = alias or original.split(".")[0]
                    imp(
                        item,
                        original,
                        owner,
                        env,
                        local,
                        prefix="" if alias else original[len(local) :].lstrip("."),
                        binding=item,
                    )
            if not n.children_by_field_name("name") and module:
                imp(n, module, owner, env)
                ref("REFERENCES", owner, env, n, "*", dynamic=True)
            return
        if not py and t == "import_statement":
            spec = literal(f("source"))
            if not spec:
                return
            imp(n, spec, owner, env)
            clause = next((c for c in n.named_children if c.type == "import_clause"), None)
            for c in clause.named_children if clause else ():
                if c.type == "identifier":
                    imp(c, spec, owner, env, text(c), "default")
                elif c.type == "namespace_import":
                    imp(c, spec, owner, env, text(c.named_children[-1]))
                elif c.type == "named_imports":
                    for entry in c.named_children:
                        if entry.type == "import_specifier":
                            original = entry.child_by_field_name("name")
                            imp(
                                entry,
                                spec,
                                owner,
                                env,
                                text(entry.child_by_field_name("alias") or original),
                                text(original),
                            )
            return
        if not py and t == "export_statement":
            decl = f("declaration") or f("value")
            spec = literal(f("source"))
            if spec:
                imp(n, spec, owner, env)
            if decl:
                before = set(records)
                walk(decl, owner, env)
                default = any(c.type == "default" for c in n.children)
                added = [
                    s
                    for sid, s in records.items()
                    if sid not in before and s["owner"] == owner and s["kind"] != "parameter"
                ]
                if default and decl.type == "identifier":
                    exp(n, "default", text(decl))
                else:
                    for s in added:
                        exp(n, "default" if default else s["name"], direct=s["id"])
            else:
                for clause in n.named_children:
                    if clause.type == "export_clause":
                        for e in clause.named_children:
                            if e.type == "export_specifier":
                                name = text(e.child_by_field_name("name"))
                                exp(e, text(e.child_by_field_name("alias")) or name, name, spec=spec)
                if any(c.type == "*" for c in n.children):
                    exp(n, "*", "*", spec=spec)
            return
        if t in {"assignment", "variable_declarator", "assignment_expression"}:
            left = f("name") or f("left")
            right = f("value") or f("right")
            lhs = text(left)
            if py and lhs == "__all__" and owner == mod:
                # A computed __all__ does not establish a known public export list.
                public_names = set()
                if (
                    right
                    and right.type in {"list", "tuple"}
                    and all(literal(c) is not None for c in right.named_children)
                ):
                    public_names = {literal(c) for c in right.named_children}
            if (
                not py
                and t == "assignment_expression"
                and (lhs == "module.exports" or lhs.startswith(("exports.", "module.exports.")))
                and owner == mod
            ):
                before = set(records)
                if right:
                    walk(right, owner, env)

                def export_value(label, val):
                    direct = next(
                        (
                            s["id"]
                            for sid, s in records.items()
                            if sid not in before and s["start_byte"] == val.start_byte
                        ),
                        None,
                    )
                    exp(
                        val,
                        label,
                        text(val) if MEMBER.fullmatch(text(val)) else None,
                        direct,
                        cjs=lhs.split(".")[0],
                    )

                if right and right.type == "object" and lhs == "module.exports":
                    for e in right.named_children:
                        if e.type == "pair":
                            export_value(
                                text(e.child_by_field_name("key")), e.child_by_field_name("value")
                            )
                        elif e.type == "shorthand_property_identifier":
                            export_value(text(e), e)
                        elif e.type == "method_definition":
                            export_value(text(e.child_by_field_name("name")), e)
                elif right:
                    export_value("default" if lhs == "module.exports" else lhs.split(".")[-1], right)
                return
            binding = require(right) if not py else None
            if binding and left:
                if left.type == "identifier":
                    imp(n, binding[0], owner, env, lhs, binding[1], binding=left, commonjs=True)
                elif left.type == "object_pattern":
                    for entry in left.named_children:
                        orig = entry.child_by_field_name("key") or entry
                        local = entry.child_by_field_name("value") or entry
                        imp(entry, binding[0], owner, env, text(local), text(orig), commonjs=True)
                return
            if left and left.type == "identifier" and right and right.type not in FUNCTIONS | CLASSES:
                ctor = (
                    right.child_by_field_name("constructor")
                    if right.type == "new_expression"
                    else right.child_by_field_name("function")
                    if py and right.type == "call"
                    else None
                )
                var_env = (
                    owner if not py and n.parent and n.parent.type == "variable_declaration" else env
                )
                var = symbol(lhs, "variable", n, owner, var_env, constructor=text(ctor) or None)
                if not py and right.type == "object":
                    records[var]["members"] = digest(path, "object", right.start_byte)
                    walk(right, var, env)
                    return
            elif left and right and left.type in {"array_pattern", "object_pattern", "pattern_list"}:
                for pn in bindings(left):
                    symbol(text(pn), "variable", pn, owner, env)
            if right:
                walk(right, owner, env)
            return
        if t in {"for_statement", "for_in_statement", "catch_clause"}:
            bound = f("left") or f("parameter")
            for pn in bindings(bound):
                symbol(text(pn), "variable", pn, owner, env)
                skipped.add(pn.id)
        if t in {"call", "call_expression", "new_expression"}:
            target = f("function") or f("constructor")
            name = known.get((n.start_byte, n.end_byte, "call"), {}).get("name") or text(target)
            if require(n):
                imp(n, require(n)[0], owner, env, commonjs=True)
            else:
                ref("CALLS", owner, env, n, name)
            if target and not MEMBER.fullmatch(name):
                walk(target, owner, env)
            args = f("arguments")
            if args:
                walk(args, owner, env)
            return
        if not py and t == "object":
            # Object methods do not introduce names in the surrounding lexical scope.
            obj_env = digest(path, "object", n.start_byte)
            environments[obj_env] = env
            for child in n.named_children:
                walk(child, owner, obj_env if child.type in {"method_definition", "pair"} else env)
            return
        if t in {"attribute", "member_expression"} and MEMBER.fullmatch(text(n)):
            ref("REFERENCES", owner, env, n, text(n))
            return
        if t in {"identifier", "shorthand_property_identifier"}:
            ref("REFERENCES", owner, env, n, text(n))
            return
        for child in n.named_children:
            walk(child, owner, env)

    walk(root, mod, mod)
    if py:
        for s in records.values():
            if (
                s["owner"] == mod
                and s["env"] == mod
                and (
                    s["name"] in public_names
                    if public_names is not None
                    else not s["name"].startswith("_")
                )
            ):
                exp_loc = {k: s[k] for k in ("start_byte", "end_byte", "start_line", "end_line")}
                exports.append(
                    dict(label=s["name"], name=s["name"], direct=s["id"], spec=None, **exp_loc)
                )
    return dict(
        module=mod, nodes=list(records.values()), envs=environments, refs=requests, exports=exports
    )
