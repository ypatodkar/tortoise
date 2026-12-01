"""Verify the real Langfuse export boundary with synthetic GitHub responses."""
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from backend import app
from backend.ingestion import git
from backend.ingestion.service import Repository, Ingestion
from observability import tracing as obs


def response(data, status=200):
    return Mock(status_code=status, links={}, json=Mock(return_value=data))


class ObservabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exporter = InMemorySpanExporter()
        with patch.dict(os.environ, LANGFUSE_TRACING_ENABLED="true"):
            cls.sdk = obs.make_client(public_key="pk-lf-test-observability", secret_key="sk-lf-test-observability",
                                      base_url="http://127.0.0.1:1", span_exporter=cls.exporter)
        cls.addClassCleanup(cls.sdk.shutdown)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = patch.object(app, "sessions", app.SessionStore(Path(temp.name) / "sessions.sqlite3"))
        store.start()
        self.addCleanup(store.stop)
        ref_key = patch.dict(os.environ, TORTOISE_TRACE_REF_KEY="synthetic-observability-test-key")
        ref_key.start()
        self.addCleanup(ref_key.stop)
        self.exporter.clear()
        client_patch = patch.object(obs, "_client", self.sdk)
        client_patch.start()
        self.addCleanup(client_patch.stop)
        self.browser = app.app.test_client()

    def spans(self, *other_secrets):
        self.sdk.flush()
        spans = self.exporter.get_finished_spans()
        self.assertTrue(spans)
        for span in spans:
            self.assertGreaterEqual(span.end_time, span.start_time)
            self.assertFalse(span.events)
            serialized = span.to_json()
            for text in ("SENSITIVE_", "langfuse.observation.input", "langfuse.observation.output", *other_secrets):
                self.assertNotIn(text, serialized)
        return {s.name: s for s in spans}

    def assert_child(self, child, parent):
        self.assertEqual(child.parent.span_id, parent.context.span_id)
        self.assertEqual(child.context.trace_id, parent.context.trace_id)

    def test_review_graph_exports_nested_content_free_spans(self):
        import time
        from backend.review_agent.worker import run_review
        from backend.review_agent.budget import Limits
        from backend.tests.test_review_agent import context, diff, finish

        ctx = context()
        tools = Mock(context=ctx)
        tools.source.comparison = ("c"*40, [dict(filename="app.py", status="added", additions=1, deletions=0)])
        tools.invoke.return_value = diff(ctx)
        with obs.operation(obs.Operation.REVIEW_JOB) as job:
            result = run_review(tools, Mock(return_value=finish()), Limits(), time.monotonic()+5,
                                lambda progress: None, parent=job.trace_context)
        self.assertEqual(result["status"], "completed")
        spans = self.spans(ctx.description, "app.py", "return 1 / n")
        self.assert_child(spans["review.agent.run"], spans["review.agent.job"])
        self.assert_child(spans["review.agent.model"], spans["review.agent.run"])
        self.assert_child(spans["review.agent.context"], spans["review.agent.run"])
        action = spans["review.agent.tool_call"]
        self.assert_child(action, spans["review.agent.context"])
        prefix = "langfuse.observation.metadata."
        self.assertEqual(action.attributes[prefix + "tool_name"], "get_pr_diff")
        self.assertEqual(action.attributes[prefix + "redundant_calls"], 0)
        self.assertEqual(spans["review.agent.model"].attributes[prefix + "phase"], "investigation")

    def test_file_evaluator_explains_rejection_and_correction_after_export(self):
        import json
        from backend.tests.test_assessment_replay import recording, replay

        def corrupt(report):
            report["assessments"][2]["evidence_ids"] += ["C99", "SENSITIVE_FAKE_ID"]
        correct = json.loads(recording()["final_message"]["content"])["assessments"][2]
        correction = dict(role="assistant", content=json.dumps(dict(assessments=[correct],
                          complete=True, findings=[], reason="")))
        result, _ = replay(alter=corrupt, correction=correction)
        self.assertEqual(result["status"], "completed")
        self.spans()
        rows = self.exporter.get_finished_spans()
        validators = [s for s in rows if s.name == obs.Operation.REVIEW_ASSESSMENT.value]
        self.assertEqual(len(validators), 6)
        p = "langfuse.observation."
        m = p+"metadata."
        bad, = [s for s in validators if s.attributes.get(m+"error_code")]
        a = bad.attributes
        self.assertEqual((a[p+"type"], a[p+"level"]), ("evaluator","WARNING"))
        self.assertIn("citation", a[p+"status_message"])
        self.assertEqual((a[m+"file_index"],a[m+"iteration"],a[m+"error_code"]), (2,4,"invalid_evidence_id"))
        self.assertEqual(json.loads(a[m+"expected_diff_ids"]), ["C3"])
        self.assertEqual(json.loads(a[m+"accepted_evidence_ids"]), ["C3","C8"])
        self.assertEqual(json.loads(a[m+"rejected_evidence_ids"]), ["C99","[invalid ID]"])
        self.assertEqual(a[m+"recoverable"], True)
        repair, = [s for s in rows if s.name == obs.Operation.REVIEW_REPAIR.value]
        self.assertEqual(repair.attributes[m+"recovery_outcome"], "completed")

    def test_exception_diagnostics_keep_credentials_out_of_frames_and_messages(self):
        from backend.tests.test_review_agent import context
        from observability import review_capture as capture
        import json
        for consent in (False, True):
            with patch.dict(os.environ, TORTOISE_TRACE_DEV_CONTENT="true", TORTOISE_TRACE_CONTENT_REPO_IDS="8,9", OPENAI_API_KEY="SENSITIVE_KEY"):
                with capture.permission(context(), consent), self.assertRaises(ValueError):
                    with obs.operation(obs.Operation.REVIEW_ACTION):
                        raise ValueError("Rejected SENSITIVE_KEY")
        self.sdk.flush()
        rows = self.exporter.get_finished_spans()
        self.assertEqual(len(rows), 2)
        m = "langfuse.observation.metadata."
        for r in rows:
            self.assertNotIn("SENSITIVE_KEY", r.to_json())
            self.assertEqual(r.attributes[m+"exception_type"], "ValueError")
            self.assertTrue(json.loads(r.attributes[m+"exception_stack"]))
            self.assertEqual(r.attributes["langfuse.observation.level"], "ERROR")
        self.assertNotIn("Rejected", rows[0].attributes[m+"exception_message"])
        self.assertIn("[REDACTED]", rows[1].attributes[m+"exception_message"])

    def test_native_review_fields_are_authorized_before_export(self):
        import json
        from observability import review_capture as capture
        from backend.tests.test_review_agent import context
        ctx = context()
        prom = "Inspect the public pagination function"
        prefix = "langfuse.observation."
        with patch.dict(os.environ, TORTOISE_TRACE_DEV_CONTENT="true", TORTOISE_TRACE_CONTENT_REPO_IDS="8,9",
                        OPENAI_API_KEY="synthetic-secret-value"):
            with capture.permission(ctx, True), obs.operation(obs.Operation.REVIEW_MODEL) as span:
                capture.model_request(dict(model="test-model", input=[dict(role="user",content=prom),
                     dict(type="reasoning",encrypted_content="HIDDEN_THOUGHT")],
                     service_tier="default", reasoning={"effort":"low"}, tools=[]), 100)
                span.input_tokens, span.cached_tokens, span.output_tokens = 15, 5, 2
                span.usage_cost_usd = .01
                span.content("output", {"role":"assistant","content":"synthetic-secret-value",
                                         "vector":[12345.678]*32,"cookie":"confidential"})
                trace.get_current_span().set_attribute(prefix+"input","forged-input")
            for repos, consent in (("8",True), ("8,9",False)):
                with patch.dict(os.environ,TORTOISE_TRACE_CONTENT_REPO_IDS=repos), capture.permission(ctx,consent):
                    with obs.operation(obs.Operation.REVIEW_MODEL) as span:
                        span.content("input",prom)
            self.sdk.flush()
        rows = self.exporter.get_finished_spans()
        self.assertEqual(len(rows),3)
        a = rows[0].attributes
        self.assertEqual(a[prefix+"type"],"generation")
        self.assertEqual(json.loads(a[prefix+"usage_details"]),dict(input=10,cache_read_input_tokens=5,output=2,total=17))
        self.assertEqual(json.loads(a[prefix+"input"]),[{"role":"user","content":prom}])
        self.assertEqual(json.loads(a[prefix+"cost_details"]),{"total":.01})
        for text in ("synthetic-secret-value","HIDDEN_THOUGHT","12345.678","confidential","forged-input",capture.ENVELOPE):
            self.assertNotIn(text,rows[0].to_json())
        for r in rows[1:]:
            self.assertNotIn(prefix+"input",r.attributes)

    def test_review_content_scrubs_nested_credentials_and_key_material(self):
        import json
        from observability.review_capture import clean
        raw = [{"content":json.dumps({"path":"src/file.py","items":[{"text":"password = 'sensitive-value'"}]})},
               {"path":"config/.env.production","text":"another-sensitive-value"},
               {"authorization":"secret","text":"https://john:private@host.test"}]
        output = json.dumps(clean(raw))
        for secret in ("sensitive-value","john:private","config/.env.production"):
            self.assertNotIn(secret, output)
        self.assertNotIn("MATERIAL",str(clean({"items":[{"text":"-----BEGIN PRIVATE KEY-----"},{"text":"MATERIAL"}]})))
        self.assertNotIn("multiline-value", str(clean({"items": [
            {"text": "+const password ="}, {"text": "+  'multiline-value'"}
        ]})))

    def test_visible_response_survives_an_incomplete_provider_turn(self):
        import json
        from types import SimpleNamespace
        from observability import review_capture as capture
        from backend.tests.test_review_agent import context

        response = SimpleNamespace(output_text="Partial report", output=[
            SimpleNamespace(type="reasoning", summary="hidden"),
            SimpleNamespace(type="function_call", call_id="call_example", name="read_file", arguments="{}")
        ])
        with patch.dict(os.environ, TORTOISE_TRACE_DEV_CONTENT="true", TORTOISE_TRACE_CONTENT_REPO_IDS="8,9"):
            with capture.permission(context(), True), obs.operation(obs.Operation.REVIEW_MODEL) as span:
                capture.model_response(response)
                span.outcome = obs.Outcome.FAILED
        self.sdk.flush()
        row, = self.exporter.get_finished_spans()
        output = json.loads(row.attributes["langfuse.observation.output"])
        self.assertEqual(output["content"], "Partial report")
        self.assertEqual(output["tool_calls"][0]["id"], "call_example")
        self.assertNotIn("hidden", row.to_json())

    def test_semantic_batches_export_numeric_metrics_without_inputs_or_vectors(self):
        import json
        from types import SimpleNamespace
        from backend.retrieval.semantic.indexer import generate, Item
        from backend.retrieval.semantic.provider import Config
        from backend.retrieval.lexical.storage import Scope

        response = SimpleNamespace(data=[SimpleNamespace(index=0, embedding=[.123456, .765432])],
                                   usage=SimpleNamespace(prompt_tokens=6))
        provider = Mock()
        provider.embed.return_value = response
        with obs.operation(obs.Operation.SEM_BUILD):
            generate(Mock(), Mock(), provider, Mock(), Scope(1, "a"*40, "test", "test", "minimal"),
                     "SENSITIVE_hash", Config.load("text-embedding-3-small", dimensions=2), [[Item("key","SENSITIVE_code",6)]], "index")
        spans = self.spans("0.123456","0.765432")
        batch = spans["retrieval.semantic.embed"]
        self.assert_child(batch, spans["retrieval.semantic.index"])
        self.assertEqual(batch.attributes["langfuse.observation.type"], "embedding")
        self.assertEqual(batch.attributes["langfuse.observation.model.name"], "text-embedding-3-small")
        self.assertEqual(json.loads(batch.attributes["langfuse.observation.usage_details"])["input"], 6)
        self.assertEqual(batch.attributes["langfuse.observation.metadata.input_tokens"],6)
        self.assertEqual(batch.attributes["langfuse.observation.metadata.group_size"],1)
        self.assertIn("langfuse.observation.metadata.usage_cost_usd",batch.attributes)

    def test_authorized_retrievers_export_scores_and_traversed_edges(self):
        import json
        from backend.tests.test_review_tools import ToolTests, HEAD
        from observability.review_capture import permission

        fixture = ToolTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.graph_source.put("a.py", "def entry(): helper()\ndef helper(): return 2\n")
        fixture.rel.maintain(fixture.ctx.head.scope, "build")
        fixture.sem.status.return_value = {"publication": {"chunks": 1}}
        fixture.sem.preview.return_value = dict(plan="cached", cache_misses=0)
        fixture.sem.execute_queries.return_value = dict(cache_hit=True, results=[
            dict(repo=11, sha=HEAD, chunk_id="example", path="a.py", start_line=2,
                 end_line=2, symbol="helper", original="return 2", score=0.8)
        ])
        with patch.dict(os.environ, TORTOISE_TRACE_DEV_CONTENT="true", TORTOISE_TRACE_CONTENT_REPO_IDS="10,11"), permission(fixture.ctx, True):
            with obs.operation(obs.Operation.REVIEW_ACTION):
                node = fixture.invoke("relational_search", operation="find_symbol", query="entry")["items"][0]
                self.assertTrue(fixture.invoke("relational_search", operation="get_callees", symbol_id=node["id"], depth=2)["ok"])
                self.assertTrue(fixture.invoke("semantic_search", query="helper")["ok"])
        self.sdk.flush()
        rows = {s.name: s for s in self.exporter.get_finished_spans()}
        prefix = "langfuse.observation."
        semantic = rows["review.tool.semantic_search"]
        graph = rows["review.tool.relational_search"]
        for span in (semantic, graph):
            self.assertEqual(span.attributes[prefix+"type"], "retriever")
            self.assert_child(span, rows["review.agent.tool_call"])
        self.assertEqual(json.loads(semantic.attributes[prefix+"input"])["query"], "helper")
        hit = json.loads(semantic.attributes[prefix+"output"])["items"][0]
        self.assertEqual((hit["chunk_id"], hit["score"]), ("example", 0.8))
        self.assertEqual(semantic.attributes[prefix+"metadata.cache_hits"], 1)
        self.assertEqual(json.loads(graph.attributes[prefix+"input"])["depth"], 2)
        path = json.loads(graph.attributes[prefix+"output"])["items"][0]["relationship_path"]
        self.assertEqual(path[0]["evidence"], "helper")

    def test_lexical_spans_exclude_queries_source_and_benchmark_labels(self):
        from backend.retrieval.lexical.service import LexicalService
        from backend.retrieval.lexical.storage import Scope
        from backend.tests.test_lexical import Source, document

        scope = Scope(23, "a" * 40, "strategy", "profile", "minimal")
        doc = document("SENSITIVE_id", "SENSITIVE_code", description="SENSITIVE_summary")
        with tempfile.TemporaryDirectory() as root:
            source = Source([doc])
            service = LexicalService(source, Path(root))
            self.addCleanup(service.executor.shutdown)
            service.maintain(scope, "build")
            service.save_benchmark(scope, "SENSITIVE_code", [dict(path=doc["path"], label=2)])
            service.evaluate(scope)
            repo_ref = obs.trace_reference("repo", "github/SENSITIVE_repo")
            service.search(scope, "SENSITIVE_code", configurations=["A"], repo_ref=repo_ref)
            with patch.object(source, "manifest", side_effect=RuntimeError("SENSITIVE_error")), self.assertRaises(RuntimeError):
                service.maintain(scope, "refresh")
            spans = self.spans(root)
            prefix = "langfuse.observation.metadata."
            search = spans["retrieval.lexical.search"]
            self.assertEqual(search.attributes["langfuse.trace.metadata.repo_ref"], repo_ref)
            self.assertEqual(search.attributes[prefix+"configuration"], "A")
            self.assertGreaterEqual(search.attributes[prefix+"latency_ms"], 0)
            self.assertEqual(spans["retrieval.lexical.build"].attributes[prefix+"item_count"], 1)
            self.assertIn(prefix+"mrr", spans["retrieval.lexical.evaluate"].attributes)
            self.assertEqual(spans["retrieval.lexical.update"].status.status_code, trace.StatusCode.ERROR)

    def test_oauth_across_redirect_and_safe_identity(self):
        with patch.object(app, "CLIENT", "SENSITIVE_client"), patch.object(app, "SECRET", "SENSITIVE_secret"):
            login = self.browser.get("/auth/login")
            state = parse_qs(urlsplit(login.location).query)["state"][0]
            with patch.object(app.requests, "post", return_value=response({"access_token": "SENSITIVE_token"})), \
                 patch.object(app.requests, "get", return_value=response({"id": 12345, "login": "SENSITIVE_user"})):
                result = self.browser.get("/auth/callback", query_string={"state": state, "code": "SENSITIVE_code"})
            self.assertEqual(result.location, "/")
            self.assertEqual(self.browser.get("/api/session").json["user"], "SENSITIVE_user")
            self.browser.post("/auth/logout", headers={"X-Tortoise": "1"})
        s = self.spans(state)
        self.assert_child(s["github.auth.callback"], s["github.auth.start"])
        self.assert_child(s["github.auth.exchange_token"], s["github.auth.callback"])
        self.assert_child(s["github.auth.fetch_identity"], s["github.auth.callback"])
        self.assert_child(s["github.api.get"], s["github.auth.fetch_identity"])
        user_ref = obs.trace_reference("user", 12345)
        self.assertEqual(s["github.auth.callback"].attributes["user.id"], user_ref)
        self.assertEqual(s["github.auth.logout"].attributes["user.id"], user_ref)
        self.assertEqual(s["github.auth.callback"].status.status_code, trace.StatusCode.OK)

    def test_caught_oauth_errors_and_invalid_state(self):
        self.browser.get("/auth/callback?state=SENSITIVE_state")
        s = self.spans()
        self.assertEqual(s["github.auth.callback"].status.description, "invalid_state")
        with patch.object(app, "CLIENT", "SENSITIVE_id"), patch.object(app, "SECRET", "SENSITIVE_secret"):
            login = self.browser.get("/auth/login")
            state = parse_qs(urlsplit(login.location).query)["state"][0]
            with patch.object(app.requests, "post", side_effect=requests.Timeout("SENSITIVE_exception")):
                result = self.browser.get("/auth/callback", query_string={"state": state, "code": "SENSITIVE_code"})
        self.assertIn("failed", result.location)
        s = self.spans(state)
        self.assertEqual(s["github.auth.callback"].status.description, "upstream_error")
        self.assertEqual(s["github.auth.exchange_token"].status.status_code, trace.StatusCode.ERROR)

    def test_repository_and_pr_operations(self):
        repo = {"full_name": "SENSITIVE_owner/SENSITIVE_repo", "private": True, "description": "SENSITIVE_description"}
        pr = {"number": 1, "title": "SENSITIVE_title", "state": "open", "merged_at": None, "labels": [],
              "html_url": "SENSITIVE_url", "updated_at": "", "user": {"login": "SENSITIVE_author"},
              "head": {"sha": "SENSITIVE_sha"}, "base": {"repo": {"id": 12}, "sha": "SENSITIVE_base"},
              "patch": "SENSITIVE_source_code"}
        answers = [response([repo]), response([pr]), response([pr]), response([])]
        with patch.object(app, "access_token", return_value="SENSITIVE_token"), \
             patch.object(app.requests, "get", side_effect=answers):
            self.assertEqual(self.browser.get("/api/repos").json["items"][0]["name"], repo["full_name"])
            self.assertEqual(self.browser.get("/api/repos/SENSITIVE_owner/SENSITIVE_repo/pulls").json["counts"],
                             {"closed": 0, "open": 1})
        s = self.spans()
        parents = {}
        for span in self.exporter.get_finished_spans():
            if span.name == "github.api.get":
                parents[span.parent.span_id] = span
        for name in ("github.repositories.list", "github.pull_requests.list",
                     "github.pull_requests.count_open", "github.pull_requests.count_closed"):
            self.assert_child(parents[s[name].context.span_id], s[name])
        self.assert_child(s["github.pull_requests.count_closed"], s["github.pull_requests.list"])
        self.assertEqual(s["github.repositories.list"].attributes["langfuse.observation.metadata.item_count"], 1)

    def test_ingestion_clone_and_fetch_spans_preserve_privacy(self):
        repo = Repository(31, "SENSITIVE_owner/project", "trunk", "SENSITIVE_origin")
        with tempfile.TemporaryDirectory() as root:
            service = Ingestion(root)
            store = Path(root) / str(repo.id) / "repository.git"
            checkout = store.parent / "checkouts" / ("1" * 40)
            user_ref = obs.trace_reference("user", 12345)
            repo_ref = obs.trace_reference("repo", "github/" + repo.name)
            with patch.object(git, "clone", side_effect=lambda *_, **kwargs: store.mkdir()), \
                 patch.object(git, "revision", return_value=checkout.name), \
                 patch.object(git, "checkout", side_effect=lambda *_: checkout.mkdir()), \
                 patch.object(git, "inventory", return_value=[
                     ("SENSITIVE_file.py", "file", "Python", 10, "2" * 40, None)
                 ]):
                service.start(repo, "SENSITIVE_token", user_ref=user_ref, repo_ref=repo_ref)
                service.executor.shutdown(wait=True)
            spans = self.spans(root)
            parent = spans["repository.ingestion"]
            for name in ("repository.clone", "repository.checkout", "repository.discover_files", "repository.persist_metadata"):
                self.assert_child(spans[name], parent)
                self.assertEqual(spans[name].attributes["langfuse.trace.metadata.repo_ref"], repo_ref)
            self.assertEqual(parent.attributes["user.id"], user_ref)
            self.assertEqual(spans["repository.discover_files"].attributes["langfuse.observation.metadata.item_count"], 1)

            self.exporter.clear()
            restarted = Ingestion(root)
            with patch.object(git, "revision", side_effect=git.GitError("SENSITIVE_git_error")):
                restarted.start(repo, "SENSITIVE_token", user_ref=user_ref, repo_ref=repo_ref)
                restarted.executor.shutdown(wait=True)
            spans = self.spans(root)
            self.assert_child(spans["repository.fetch"], spans["repository.ingestion"])
            for span in spans.values():
                self.assertEqual(span.status.status_code, trace.StatusCode.ERROR)

    def test_filterable_requests_and_private_identifiers(self):
        first_ref = obs.trace_reference("user", 12345)
        second_ref = obs.trace_reference("user", 54321)
        self.assertNotEqual(first_ref, second_ref)
        paths = [
            ("SENSITIVE_owner/Alpha", "initial_load", first_ref),
            ("SENSITIVE_owner/Beta", "repo_switch", first_ref),
            ("sensitive_OWNER/BETA", "manual_refresh", second_ref),
            ("sensitive_OWNER/BETA", "SENSITIVE_unknown_trigger", None),
        ]
        refs = []
        for repo, trigger, actor in paths:
            self.exporter.clear()
            with patch.object(app, "session", return_value={"token": "SENSITIVE_token", "user_ref": actor}), \
                 patch.object(app.requests, "get", return_value=response([])):
                r = self.browser.get(f"/api/repos/{repo}/pulls", query_string={"trigger": trigger})
                self.assertEqual(r.status_code, 200)
            self.spans()
            expected = "unknown" if trigger.startswith("SENSITIVE_") else trigger
            ref = obs.trace_reference("repo", "github/" + repo.casefold())
            refs.append(ref)
            for span in self.exporter.get_finished_spans():
                attrs = span.attributes
                self.assertEqual(attrs.get("user.id"), actor)
                for prefix in ("langfuse.trace.metadata.", "langfuse.observation.metadata."):
                    self.assertEqual(attrs[prefix + "trigger"], expected)
                    self.assertEqual(attrs[prefix + "repo_ref"], ref)
        self.assertNotEqual(refs[0], refs[1])
        self.assertEqual(refs[1:], [refs[1]] * 3)

    def test_telemetry_preserves_errors_without_exporting_text(self):
        with patch.object(app, "access_token", return_value="SENSITIVE_token"), \
             patch.object(app.requests, "get", side_effect=requests.ConnectionError("SENSITIVE_headers_and_url")):
            self.assertEqual(self.browser.get("/api/repos").status_code, 502)
        s = self.spans()
        self.assertEqual(s["github.api.get"].status.status_code, trace.StatusCode.ERROR)
        self.assertEqual(s["github.repositories.list"].attributes["langfuse.observation.metadata.http_status"], 502)

    def test_knowledge_spans_export_only_counts_and_costs(self):
        from backend.knowledge.structure import analyze
        with obs.operation(obs.Operation.INDEX):
            analyze(b'# SENSITIVE_comment\ndef SENSITIVE_name(): return "SENSITIVE_text"\n', "Python", 500)
            with obs.operation(obs.Operation.SUMMARY) as span:
                span.input_tokens, span.output_tokens, span.usage_cost_usd = 25, 10, 0.0001
                span.group_size, span.request_count, span.failed_chunks, span.failure_rate = 8, 1, 2, 0.25
            with obs.operation(obs.Operation.CACHE) as cache:
                cache.cache_hits, cache.cache_misses = 2, 1
                trace.get_current_span().set_attribute("langfuse.observation.metadata.input_tokens", "SENSITIVE_secret")
        spans = self.spans()
        for name in ("knowledge.parse","knowledge.extract","knowledge.chunk","knowledge.summarize","knowledge.cache"):
            self.assert_child(spans[name],spans["knowledge.index"])
        self.assert_child(spans["knowledge.preprocess"],spans["knowledge.chunk"])
        self.assertEqual(spans["knowledge.summarize"].attributes["langfuse.observation.metadata.input_tokens"],25)
        for key, value in {"group_size": 8, "request_count": 1, "failed_chunks": 2, "failure_rate": 0.25,
                           "usage_cost_usd": 0.0001}.items():
            self.assertEqual(spans["knowledge.summarize"].attributes["langfuse.observation.metadata." + key], value)
        self.assertEqual(spans["knowledge.cache"].attributes["langfuse.observation.metadata.cache_hits"],2)

    def test_relational_trace_contains_counts_and_latency_without_code_or_symbol_names(self):
        from backend.tests.test_relational import Fixture
        from backend.retrieval.lexical.storage import Scope
        from backend.retrieval.relational.service import RelationalService

        scope = Scope(37, "a" * 40, "strategy", "profile", "minimal")
        source = Fixture()
        source.put("SENSITIVE_module.py", "def SENSITIVE_helper(): pass\ndef SENSITIVE_entry(): return SENSITIVE_helper()\n")
        with tempfile.TemporaryDirectory() as root:
            service = RelationalService(source, Path(root))
            try:
                service.maintain(scope, "build")
                found = service.execute(scope, "query", {"query": "SENSITIVE_entry"})
                service.execute(scope, "query", {"operation": "get_callees", "symbol_id": found["nodes"][0]["id"]})
                spans = self.spans()
                for name in ("symbols", "imports", "resolve", "graph", "index", "traverse"):
                    self.assertIn("retrieval.relational." + name, spans)
                self.assert_child(spans["retrieval.relational.resolve"], spans["retrieval.relational.graph"])
                self.assertGreater(spans["retrieval.relational.resolve"].attributes["langfuse.observation.metadata.resolved_count"], 0)
                self.assertIn("langfuse.observation.metadata.latency_ms", spans["retrieval.relational.traverse"].attributes)
                with self.assertRaises(ValueError):
                    service.execute(scope, "query", {"operation": "SENSITIVE_invalid"})
                self.assertEqual(self.spans()["retrieval.relational.traverse"].status.status_code, trace.StatusCode.ERROR)
            finally:
                service.executor.shutdown()

    def test_review_tools_export_latency_and_outcome_without_arguments_or_source(self):
        from backend.review_tools import ReviewContext, Revision, ReviewTools
        from backend.retrieval.lexical.storage import Scope
        from backend.retrieval.lexical.service import LexicalService
        from backend.tests.test_lexical import Source, document

        rev = Revision(Scope(24, "a"*40, "strategy", "profile", "minimal"), "SENSITIVE_owner/repo", "f"*40)
        with tempfile.TemporaryDirectory() as root:
            lexical = LexicalService(Source([document("SENSITIVE_chunk", "SENSITIVE_code")]), Path(root))
            try:
                lexical.maintain(rev.scope, "build")
                source = Mock()
                source.read.side_effect = RuntimeError("SENSITIVE_credentials")
                tools = ReviewTools(ReviewContext(1, rev, rev), lexical, Mock(), Mock(), source)
                self.assertTrue(tools.invoke("lexical_search", {"query":"SENSITIVE_code"})["ok"])
                self.assertFalse(tools.invoke("read_file", {"path":"SENSITIVE_path.py"})["ok"])
            finally:
                lexical.executor.shutdown()
        spans = self.spans(rev.scope.sha, rev.tree)
        search = spans["review.tool.lexical_search"]
        self.assert_child(spans["retrieval.lexical.search"], search)
        self.assertEqual(search.attributes["langfuse.observation.metadata.item_count"], 1)
        self.assertIn("langfuse.observation.metadata.latency_ms", search.attributes)
        self.assertEqual(spans["review.tool.read_file"].status.status_code, trace.StatusCode.ERROR)

    def test_export_filter_and_attribute_mask(self):
        with obs.operation(obs.Operation.GET):
            span = trace.get_current_span()
            span.set_attribute("user.id", "SENSITIVE_user")
            span.set_attribute("langfuse.trace.metadata.repo_ref", "SENSITIVE_repo")
            span.set_attribute("langfuse.trace.metadata.trigger", "SENSITIVE_label")
            span.set_attribute("langfuse.observation.input", "SENSITIVE_inputs")
            span.set_attribute("langfuse.observation.output", "SENSITIVE_source_code")
            span.set_attribute("langfuse.observation.metadata.unexpected", "SENSITIVE_secret")
            with self.sdk.start_as_current_observation(name="unrelated", input="SENSITIVE_request"):
                pass
        with obs.operation(obs.Operation.COUNT_OPEN):
            trace.get_current_span().add_event("unexpected", {"value": "SENSITIVE_source_code"})
        self.assertEqual(set(self.spans()), {"github.api.get"})

    def test_disabled_and_sdk_start_failure(self):
        with patch.object(obs, "_client", None), patch.dict(os.environ, LANGFUSE_TRACING_ENABLED="false"), \
             patch.object(obs, "make_client") as factory:
            obs.configure()
            self.assertEqual(self.browser.get("/api/repos?mode=demo").status_code, 200)
            factory.assert_not_called()
        with patch.object(self.sdk, "start_as_current_observation", side_effect=RuntimeError("test")):
            with self.assertLogs(obs.log, "WARNING"):
                self.assertEqual(self.browser.get("/api/repos?mode=demo").status_code, 200)
        self.sdk.flush()
        self.assertFalse(self.exporter.get_finished_spans())
