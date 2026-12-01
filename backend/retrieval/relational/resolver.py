"""Conservative lexical lookup and repository-local module resolution."""

import builtins
import posixpath
from collections import defaultdict
from .symbols import MEMBER

NO = ("unresolved", None)
AMB = ("ambiguous", None)
EXT = ("external", None)


def exact(node):
    return "resolved", node


class Resolver:
    def __init__(self, files):
        self.files = files
        self.symbols = {}
        self.bindings = defaultdict(list)
        self.exports = defaultdict(list)
        self.envs = {}
        for path, ir in files.items():
            self.envs.update(ir["envs"])
            for s in ir["nodes"]:
                self.symbols[s["id"]] = s
                if s["kind"] != "module" and not s.get("local_only"):
                    self.bindings[s["env"], s["name"]].append(s)
                if s.get("internal"):
                    self.bindings[s["id"], s["internal"]].append(s)
            for e in ir["exports"]:
                self.exports[path, e["label"]].append(e)
        self.watched = set()

    def module(self, path, spec):
        if not spec:
            return NO
        if path.endswith((".py", ".pyi")):
            dots = len(spec) - len(spec.lstrip("."))
            tail = spec[dots:].replace(".", "/")
            roots = (
                [posixpath.join(posixpath.dirname(path), *([".."] * (dots - 1)), tail)]
                if dots
                else [tail, "src/" + tail]
            )
            candidates = [
                posixpath.normpath(root) + suffix
                for root in roots
                for suffix in (".py", "/__init__.py", ".pyi", "/__init__.pyi")
            ]
            if dots and not tail:
                candidates = [posixpath.normpath(posixpath.join(roots[0], "__init__.py"))]
            external = not dots
        else:
            if not spec.startswith(("./", "../")):
                return EXT
            root = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
            candidates = (
                [root]
                if posixpath.splitext(root)[1]
                else [root + s for s in (".js", ".cjs", ".mjs", "/index.js", "/index.cjs", "/index.mjs")]
            )
            external = False
        self.watched.update(candidates)
        found = {c for c in candidates if c in self.files}
        if len(found) > 1:
            return AMB
        if found:
            return exact(self.files[found.pop()]["module"])
        return EXT if external else NO

    def imported(self, path, spec, member, seen):
        status, mod = self.module(path, spec)
        if member and path.endswith((".py", ".pyi")):
            if mod:
                target = self.exported(self.symbols[mod]["path"], member, seen, private=True)
                if target != NO:
                    return target
            if status == "ambiguous":
                return AMB
            child = self.module(path, spec + ("" if spec.endswith(".") else ".") + member)
            return NO if mod and child == EXT else child
        if not mod or not member:
            return status, mod
        return self.exported(self.symbols[mod]["path"], member, seen)

    def exported(self, path, name, seen, private=False):
        self.watched.add(path)
        marker = (path, name)
        if marker in seen or len(seen) > 40:
            return NO
        seen = seen | {marker}
        entries = self.exports.get(marker, [])
        if not entries:
            stars = self.exports.get((path, "*"), []) if name not in ("default", "*") else []
            if stars:
                results = {self.imported(path, e["spec"], name, seen) for e in stars if e.get("spec")}
                candidates = {pair for pair in results if pair != NO}
                if len(candidates) > 1:
                    return AMB
                if candidates:
                    return candidates.pop()
            if private:
                return self.lookup(self.files[path]["module"], name, seen)
            return NO
        if len(entries) != 1:
            return AMB
        e = entries[0]
        if e.get("cjs") and self.binding(self.files[path]["module"], e["cjs"]):
            return NO
        if e.get("direct"):
            s = self.symbols[e["direct"]]
            if s["kind"] == "import":
                return self.imported(path, s["spec"], s.get("member"), seen)
            return exact(s["id"])
        if name == "*" and e.get("spec"):
            return self.module(path, e["spec"])
        if e.get("spec"):
            return self.imported(path, e["spec"], e["name"], seen)
        if e["name"]:
            return self.lookup(self.files[path]["module"], e["name"], seen)
        return NO

    def owning_node(self, env):
        while env not in self.symbols:
            env = self.envs[env]
        return env

    def binding(self, env, name):
        while env:
            choices = self.bindings.get((env, name))
            if choices:
                return choices
            env = self.envs.get(env)
        return []

    def lookup(self, env, expression, seen=frozenset(), *, call=False):
        if not expression or not MEMBER.fullmatch(expression) or len(seen) > 40:
            return NO
        head, *parts = expression.split(".")
        choices = self.binding(env, head)
        inferred = False
        instance = False
        js = not self.symbols[self.owning_node(env)]["path"].endswith((".py", ".pyi"))
        if head == "this" and not choices:
            cursor = env
            while cursor and cursor not in self.symbols:
                cursor = self.envs.get(cursor)
            owner = self.symbols.get(cursor, {})
            if (
                owner.get("kind") != "method"
                or self.symbols.get(owner["owner"], {}).get("kind") != "class"
            ):
                return NO
            node = owner["owner"]
            inferred = True
            instance = not owner.get("static")
        else:
            if len(choices) > 1:
                return AMB
            if not choices:
                builtin = (
                    head
                    in {
                        "console",
                        "Math",
                        "JSON",
                        "Promise",
                        "Array",
                        "Object",
                        "Number",
                        "String",
                        "Date",
                        "Error",
                        "Set",
                        "Map",
                        "process",
                        "Buffer",
                        "fetch",
                        "setTimeout",
                        "setInterval",
                    }
                    if js
                    else head in vars(builtins)
                )
                return EXT if builtin else NO
            s = choices[0]
            node = s["id"]
            if s["kind"] == "import":
                if s.get("commonjs") and self.binding(s["env"], "require"):
                    return NO
                status, node = self.imported(s["path"], s["spec"], s.get("member"), seen)
                if not node:
                    return status, None
                prefix = s.get("prefix", "").split(".") if s.get("prefix") else []
                if parts[: len(prefix)] != prefix:
                    return NO
                parts = parts[len(prefix) :]
                if call and not parts and self.symbols[node]["kind"] == "module" and s.get("commonjs"):
                    path = self.symbols[node]["path"]
                    if not any(e.get("cjs") for e in self.exports.get((path, "default"), [])):
                        return NO
                    status, node = self.exported(path, "default", seen)
                    if not node:
                        return status, None
            elif parts and s.get("receiver"):
                node = s["receiver"]
                inferred = True
            elif parts and s.get("constructor"):
                marker = ("constructor", node)
                if marker in seen:
                    return NO
                status, node = self.lookup(s["env"], s["constructor"], seen | {marker})
                if not node or self.symbols[node]["kind"] != "class":
                    return AMB if status == "ambiguous" else NO
                inferred = True
                instance = True
        for part in parts:
            s = self.symbols[node]
            if s["kind"] == "module":
                status, node = self.exported(
                    s["path"], part, seen, private=s["path"].endswith((".py", ".pyi"))
                )
                if not node:
                    return status, None
            elif s.get("members"):
                choices = self.bindings.get((s["members"], part), [])
                if len(choices) != 1:
                    return AMB if choices else NO
                node = choices[0]["id"]
            elif s["kind"] == "class":
                choices = self.bindings.get((node, part), [])
                if js:
                    choices = [
                        c for c in choices if c["kind"] != "method" or c.get("static", False) != instance
                    ]
                if len(choices) != 1:
                    return AMB if choices else NO
                node = choices[0]["id"]
            else:
                return NO
        if call and self.symbols[node]["kind"] not in {"function", "method", "class", "component"}:
            return NO
        return ("inferred" if inferred else "resolved"), node

    def reference(self, path, r):
        if r.get("dynamic") or (r.get("commonjs") and self.binding(r["env"], "require")):
            return NO
        if r["type"] == "IMPORTS":
            return self.imported(path, r["spec"], r.get("member"), frozenset())
        status, target = self.lookup(r["env"], r["name"], call=r["type"] == "CALLS")
        if r["type"] == "INHERITS" and target and self.symbols[target]["kind"] != "class":
            return NO
        return status, target
