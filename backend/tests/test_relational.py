"""Deterministic graph integration tests using real Tree-sitter facts and Git-style blobs."""

import hashlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from backend.knowledge.structure import analyze
from backend.retrieval.lexical.storage import Scope
from backend.retrieval.relational.service import Busy, RelationalService


class Fixture:
    def __init__(self):
        self.files = {}
        self.blobs = {}
        self.reads = 0

    def put(self, path, text):
        raw = text.encode()
        lang = "Python" if path.endswith(".py") else "JavaScript"
        facts, _, _, chunks = analyze(raw, lang, 1000)
        blob = hashlib.sha256(raw).hexdigest()
        self.blobs[blob] = raw
        self.files[path] = dict(
            path=path,
            language=lang,
            blob=blob,
            facts=facts,
            chunks=[
                dict(
                    **c,
                    chunk_id=hashlib.sha256(f"{path}:{blob}:{i}".encode()).hexdigest(),
                    path=path,
                    description="",
                    keywords=[],
                    language=lang,
                )
                for i, c in enumerate(chunks)
            ],
        )

    def manifest(self, scope):
        return dict(sorted(self.files.items()))

    def facts(self, f):
        return f["facts"]

    def blob(self, repo, oid):
        self.reads += 1
        return self.blobs[oid]


class GraphTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Fixture()
        self.s = RelationalService(self.source, Path(tmp.name))
        self.addCleanup(self.s.executor.shutdown)
        self.scope = Scope(42, "a" * 40, "strategy", "profile", "minimal")

    def build(self):
        return self.s.maintain(self.scope, "refresh")

    def q(self, op, **kw):
        return self.s.execute(self.scope, "query", dict(operation=op, **kw))

    def symbol(self, path, qualified):
        found = [
            n
            for n in self.q("find_symbol", query=qualified, limit=100)["nodes"]
            if n["path"] == path and n["qualified"] == qualified
        ]
        self.assertEqual(len(found), 1, (path, qualified, found))
        return found[0]

    def edges(self, op, node, **kw):
        data = self.q(op, symbol_id=node["id"], **kw)
        byid = {n["id"]: n for n in data["nodes"]}
        return [
            (r["edge"]["evidence"], r["edge"]["status"], byid.get(r["node_id"], {}).get("qualified"))
            for r in data["matches"]
        ]

    def test_starting_symbols_favor_distinct_connected_calls_and_handle_empty_graphs(self):
        self.build()
        self.assertEqual(self.q("starting_symbols")["nodes"], [])
        self.source.put(
            "main.py",
            "def a(): pass\ndef b(): pass\ndef repeated(): a(); a(); a()\ndef entry(): a(); b()\n",
        )
        self.source.put(
            "long.py",
            "def x(): pass\ndef y(): pass\ndef z(): pass\ndef long():\n"
            + "    unknown()\n" * 50
            + "    x(); y(); z()\n",
        )
        self.build()
        self.assertEqual(self.q("starting_symbols", limit=1)["nodes"][0]["qualified"], "entry")
        del self.source.files["long.py"]
        self.source.put("main.py", "def lone(): pass\n")
        self.build()
        self.assertEqual(self.q("starting_symbols", limit=1)["nodes"][0]["qualified"], "lone")

    def test_python_alias_scopes_inheritance_methods_and_locations(self):
        self.source.put("pkg/lib.py", "def run(): return 2\n")
        self.source.put("other.py", "def run(): return 1\n")
        self.source.put(
            "pkg/app.py",
            """from .lib import run as task
import pkg.lib as lib
class Base: pass
class Child(Base):
    def act(self): return self.done()
    def done(self): return task()
def entry():
    def run(): return lib.run()
    return run()
""",
        )
        self.build()
        s = self.symbol("pkg/app.py", "entry")
        self.assertIn(("run", "resolved", "entry.run"), self.edges("get_callees", s))
        nested = self.symbol("pkg/app.py", "entry.run")
        self.assertIn(("lib.run", "resolved", "run"), self.edges("get_callees", nested))
        ref = self.q("get_callees", symbol_id=nested["id"], include_source=True)["nodes"][0]
        self.assertEqual(ref["path"], "pkg/lib.py")
        self.assertIn("return 2", ref["original"])
        self.assertIn("chunk_id", ref["chunk"])
        self.assertIn(
            ("self.done", "inferred", "Child.done"),
            self.edges("get_callees", self.symbol("pkg/app.py", "Child.act")),
        )
        self.assertIn(
            ("Base", "resolved", "Base"),
            self.edges("get_related_context", self.symbol("pkg/app.py", "Child"), types=["INHERITS"]),
        )
        self.assertEqual(len(self.edges("get_callers", self.symbol("other.py", "run"))), 0)
        self.assertTrue(self.edges("get_importers", self.symbol("pkg/lib.py", "<module>")))

    def test_javascript_modules_aliases_and_methods(self):
        self.source.put("lib.cjs", "function run(){}; module.exports={go:run};")
        self.source.put("factory.cjs", "function create(){}; module.exports=create;")
        self.source.put("es.mjs", "export default function go(){}; export function emit(){};")
        self.source.put(
            "use.js",
            """import start, {emit as send} from './es.mjs';
import * as api from './es.mjs';
const {go:work}=require('./lib.cjs'); const make=require('./factory.cjs');
class Service { act(){ return this.stop(); } stop(){} }
function caller(){start();send();api.emit();work();make();const s=new Service();s.act(); mystery.act();}
""",
        )
        self.build()
        edges = self.edges("get_callees", self.symbol("use.js", "caller"))
        for target, name in (
            ("start", "go"),
            ("send", "emit"),
            ("api.emit", "emit"),
            ("work", "run"),
            ("make", "create"),
        ):
            self.assertIn((target, "resolved", name), edges)
        self.assertIn(("s.act", "inferred", "Service.act"), edges)
        self.assertIn(("mystery.act", "unresolved", None), edges)
        self.assertIn(
            ("this.stop", "inferred", "Service.stop"),
            self.edges("get_callees", self.symbol("use.js", "Service.act")),
        )

    def test_incremental_missing_targets_added_removed_and_isolated(self):
        self.source.put("caller.js", "import {run} from './target'; export function go(){run();}")
        self.source.put("other.js", "export function idle(){}")
        self.build()
        go = self.symbol("caller.js", "go")
        self.assertIn(("run", "unresolved", None), self.edges("get_callees", go))
        self.source.put("target.js", "export function run(){}")
        stats = self.build()
        self.assertEqual((stats["extracted_files"], stats["relinked_files"]), (1, 2))
        self.assertIn(("run", "resolved", "run"), self.edges("get_callees", go))
        self.source.put("target.js", "export function renamed(){}")
        self.assertEqual(self.build()["relinked_files"], 2)
        self.assertIn(("run", "unresolved", None), self.edges("get_callees", go))
        del self.source.files["target.js"]
        self.assertEqual(self.build()["removed_files"], 1)
        self.source.reads = 0
        self.assertEqual(self.build()["relinked_files"], 0)
        self.assertEqual(self.source.reads, 0)
        other = replace(self.scope, sha="b" * 40)
        self.assertEqual(self.s.maintain(other, "build")["extracted_files"], 0)
        self.assertIsNone(self.s.status(replace(self.scope, repo=99))["publication"])
        self.s.maintain(self.scope, "delete")
        self.assertTrue(self.s.status(other)["publication"])

    def test_ambiguity_recursion_and_cycles(self):
        self.source.put(
            "a.py",
            "from b import again\ndef f(): return again()\ndef f(): return 2\ndef go(): return f()\ndef recursive():return recursive()",
        )
        self.source.put("b.py", "from a import go\ndef again():return go()")
        self.build()
        go = self.symbol("a.py", "go")
        self.assertIn(("f", "ambiguous", None), self.edges("get_callees", go))
        recursion = self.edges("get_callees", self.symbol("a.py", "recursive"), depth=5)
        self.assertEqual(recursion, [("recursive", "resolved", "recursive")])
        m = self.q("get_imports", symbol_id=self.symbol("a.py", "<module>")["id"], depth=5)
        self.assertTrue(any(x["distance"] == 2 for x in m["matches"]))
        self.assertEqual(len({x["edge"]["id"] for x in m["matches"]}), len(m["matches"]))
        with self.assertRaises(ValueError):
            self.q("get_callees", symbol_id=go["id"], depth=6)
        with self.s.storage.lock(self.scope), self.assertRaises(Busy):
            self.build()

    def test_multi_hop_call_chains_in_both_directions(self):
        self.source.put(
            "chain.py",
            "def a(): b()\ndef b(): c()\ndef c(): d()\ndef d(): e()\ndef e(): f()\ndef f(): pass",
        )
        self.build()
        for op, names, direction in [
            ("get_callees", "abcdef", "outgoing"),
            ("get_callers", "fedcba", "incoming"),
        ]:
            seed = self.symbol("chain.py", names[0])["id"]
            self.assertEqual([n["qualified"] for n in self.q(op, symbol_id=seed)["nodes"]], [names[1]])
            for depth in range(1, 6):
                d = self.q(op, symbol_id=seed, depth=depth, include_source=True)
                self.assertEqual(d["traversal"]["direction"], direction)
                self.assertEqual(d["traversal"]["limited_by"], [])
                self.assertEqual(d["traversal"]["node_count"], depth + 1)
                self.assertEqual(len(d["nodes"]), depth)
                ids = {m["edge"]["id"]: m["edge"] for m in d["matches"]}
                for n in d["nodes"]:
                    self.assertEqual(n["distance"], names.index(n["qualified"]))
                    self.assertEqual(len(n["relationship_path"]), n["distance"])
                    cursor = seed
                    for eid in n["relationship_path"]:
                        edge = ids[eid]
                        origin, target = (
                            (edge["src"], edge["dst"])
                            if direction == "outgoing"
                            else (edge["dst"], edge["src"])
                        )
                        self.assertEqual(cursor, origin)
                        cursor = target
                    self.assertEqual(cursor, n["id"])

    def test_cycle_and_diamond_preserve_shortest_symbol_paths(self):
        self.source.put(
            "cycle.py", "def a(): b(); c()\ndef b(): c(); d()\ndef c(): a(); d()\ndef d(): d()"
        )
        self.build()
        seed = self.symbol("cycle.py", "a")["id"]
        d = self.q("get_callees", symbol_id=seed, depth=5)
        self.assertEqual(len(d["matches"]), 7)
        self.assertEqual(len({m["edge"]["id"] for m in d["matches"]}), 7)
        nodes = {n["qualified"]: n for n in d["nodes"]}
        self.assertEqual({k: v["distance"] for k, v in nodes.items()}, {"a": 0, "b": 1, "c": 1, "d": 2})
        self.assertEqual(nodes["a"]["relationship_path"], [])
        first_path = [
            m["edge"]["id"]
            for m in d["matches"]
            if (m["edge"]["src"], m["edge"]["dst"])
            in [(seed, nodes["b"]["id"]), (nodes["b"]["id"], nodes["d"]["id"])]
        ]
        self.assertEqual(nodes["d"]["relationship_path"], first_path)
        self.assertEqual(d["matches"], self.q("get_callees", symbol_id=seed, depth=5)["matches"])
        self.assertEqual(d["traversal"]["node_count"], 4)

    def test_independent_node_and_edge_limits_include_dangling_sites(self):
        self.source.put("fan.py", "def a(): b(); missing(); c(); b()\ndef b(): a()\ndef c(): pass")
        self.build()
        seed = self.symbol("fan.py", "a")["id"]

        def visit(**kw):
            return self.q("get_callees", symbol_id=seed, depth=5, **kw)

        nodes = visit(max_nodes=2, max_edges=10)
        self.assertEqual(nodes["traversal"]["node_count"], 2)
        self.assertEqual(nodes["traversal"]["limited_by"], ["nodes"])
        self.assertEqual([m["edge"]["evidence"] for m in nodes["matches"]], ["b", "b", "a"])
        dangling = visit(max_nodes=3)
        self.assertTrue(any(m["node_id"] is None for m in dangling["matches"]))
        self.assertEqual(dangling["traversal"]["node_count"], 3)
        edges = visit(max_edges=2, max_nodes=8)
        self.assertEqual(len(edges["matches"]), 2)
        self.assertEqual(edges["traversal"]["limited_by"], ["edges"])
        self.assertEqual(visit(limit=2)["matches"], edges["matches"])
        self.assertEqual(visit(max_edges=5, max_nodes=4)["traversal"]["limited_by"], [])
        self.assertEqual(visit(max_nodes=1)["matches"], [])
        for kwargs in ({"max_nodes": 0}, {"max_edges": False}, {"max_nodes": 102}, {"max_edges": 101}):
            with self.assertRaises(ValueError):
                visit(**kwargs)

    def test_manual_location_judgments_and_empty_dataset(self):
        self.source.put("a.py", "def target():pass\ndef caller():return target()")
        self.build()
        with self.assertRaises(ValueError):
            self.s.execute(self.scope, "evaluate", {})

        def loc(name):
            return {"qualified": name, "path": "a.py"}

        def save(**kw):
            self.s.execute(self.scope, "save_judgment", {"case": kw})

        save(
            label="functions",
            mode="definitions",
            path="a.py",
            kind="function",
            expected=[loc("target"), loc("caller"), loc("missing")],
        )
        save(label="caller label", mode="get_callers", anchor=loc("target"), expected=[loc("caller")])
        edge = self.q("get_callees", symbol_id=self.symbol("a.py", "caller")["id"])["matches"][0]["edge"]
        save(
            label="call site",
            mode="resolution",
            site=dict(edge, source=loc("caller")),
            status="resolved",
            target=loc("target"),
        )
        metrics = self.s.execute(self.scope, "evaluate", {})
        self.assertEqual(metrics["symbols"], dict(precision=1, recall=2 / 3))
        self.assertEqual(metrics["relationships"], dict(precision=1, recall=1))
        self.assertEqual(metrics["resolution_accuracy"], 1)
        self.assertFalse(self.s.execute(replace(self.scope, repo=43), "judgments", {})["cases"])

    def test_reexports_invalidate_transitive_consumers_across_commits(self):
        self.source.put("entry.mjs", "import {x as fun} from './public'; export function main(){fun()}")
        self.source.put("public.js", "export {helper as x} from './impl';")
        self.source.put("impl.js", "export function helper(){}")
        self.source.put("untouched.js", "export function constant(){}")
        original = self.scope
        self.build()
        main = self.symbol("entry.mjs", "main")
        self.assertIn(("fun", "resolved", "helper"), self.edges("get_callees", main))
        self.scope = replace(original, sha="b" * 40)
        self.source.put("impl.js", "export function replacement(){}")
        stats = self.build()
        self.assertEqual((stats["extracted_files"], stats["relinked_files"]), (1, 3))
        self.assertIn(("fun", "unresolved", None), self.edges("get_callees", main))
        self.scope = original
        self.assertIn(("fun", "resolved", "helper"), self.edges("get_callees", main))

    def test_shadowed_dynamic_and_static_dispatch(self):
        self.source.put("dep.js", "export default function fn(){}")
        self.source.put(
            "test.js",
            """class C { static top(){}; method(){ top(); } }
function inspect(require){const x=require('./dep.js');x();}
const obj={objectMethod(){}};
function run(){objectMethod(); C.method(); C.top();const c=new C();c.top();c.method();console.log('hi')}
""",
        )
        self.build()
        rows = self.edges("get_callees", self.symbol("test.js", "run"))
        for name in ("objectMethod", "C.method", "c.top"):
            self.assertIn((name, "unresolved", None), rows)
        self.assertIn(("C.top", "resolved", "C.top"), rows)
        self.assertIn(("c.method", "inferred", "C.method"), rows)
        self.assertIn(("console.log", "external", None), rows)
        self.assertIn(
            ("x", "unresolved", None), self.edges("get_callees", self.symbol("test.js", "inspect"))
        )

    def test_rollback_and_safe_snapshot_http_access(self):
        from unittest.mock import patch
        from backend import app

        self.source.put("f.py", "def f():return 1")
        self.build()
        self.source.put("f.py", "def g():return 2")
        with (
            patch.object(self.source, "blob", side_effect=RuntimeError("sensitive example")),
            self.assertRaises(RuntimeError),
        ):
            self.build()
        status = self.s.status(self.scope)
        self.assertEqual(status["state"], "failed")
        self.assertNotIn("sensitive", status["error"])
        self.assertEqual(self.symbol("f.py", "f")["qualified"], "f")
        client = app.app.test_client()
        url = "/api/repositories/42/relational"
        with patch.object(app, "session", return_value={}):
            self.assertEqual(client.get(url).status_code, 401)
        with patch.object(app, "session", return_value={"token": "test"}):
            self.assertEqual(client.post(url, json={"action": "query"}).status_code, 403)

    def test_block_scope_reexports_and_destructured_parameter_shadowing(self):
        self.source.put("base.mjs", "export function worker(){}")
        self.source.put("api.mjs", "export * from './base.mjs'")
        self.source.put(
            "use.mjs",
            """import {worker} from './api.mjs';
function test({worker}){worker()}
const local={launch(){ worker() }};
function main(){local.launch();const tmp=function privateName(){privateName()};tmp();privateName();}
""",
        )
        self.build()
        self.assertIn(
            ("worker", "unresolved", None), self.edges("get_callees", self.symbol("use.mjs", "test"))
        )
        self.assertIn(
            ("worker", "resolved", "worker"),
            self.edges("get_callees", self.symbol("use.mjs", "local.launch")),
        )
        calls = self.edges("get_callees", self.symbol("use.mjs", "main"))
        self.assertIn(("privateName", "unresolved", None), calls)
        self.assertIn(("tmp", "resolved", "main.tmp"), calls)
        self.assertIn(("local.launch", "resolved", "local.launch"), calls)
