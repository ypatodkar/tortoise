"""Verify the real Langfuse export boundary with synthetic GitHub responses."""
import os
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from backend import app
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

    def test_oauth_across_redirect_and_safe_identity(self):
        with patch.object(app, "CLIENT", "SENSITIVE_client"), patch.object(app, "SECRET", "SENSITIVE_secret"):
            login = self.browser.get("/auth/login")
            state = parse_qs(urlsplit(login.location).query)["state"][0]
            with patch.object(app.requests, "post", return_value=response({"access_token": "SENSITIVE_token"})), \
                 patch.object(app.requests, "get", return_value=response({"login": "SENSITIVE_user"})):
                result = self.browser.get("/auth/callback", query_string={"state": state, "code": "SENSITIVE_code"})
            self.assertEqual(result.location, "/")
            self.assertEqual(self.browser.get("/api/session").json["user"], "SENSITIVE_user")
            self.browser.post("/auth/logout", headers={"X-Branchline": "1"})
        s = self.spans(state)
        self.assert_child(s["github.auth.callback"], s["github.auth.start"])
        self.assert_child(s["github.auth.exchange_token"], s["github.auth.callback"])
        self.assert_child(s["github.auth.fetch_identity"], s["github.auth.callback"])
        self.assert_child(s["github.api.get"], s["github.auth.fetch_identity"])
        self.assertIn("github.auth.logout", s)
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

    def test_telemetry_preserves_errors_without_exporting_text(self):
        with patch.object(app, "access_token", return_value="SENSITIVE_token"), \
             patch.object(app.requests, "get", side_effect=requests.ConnectionError("SENSITIVE_headers_and_url")):
            self.assertEqual(self.browser.get("/api/repos").status_code, 502)
        s = self.spans()
        self.assertEqual(s["github.api.get"].status.status_code, trace.StatusCode.ERROR)
        self.assertEqual(s["github.repositories.list"].attributes["langfuse.observation.metadata.http_status"], 502)

    def test_export_filter_and_attribute_mask(self):
        with obs.operation(obs.Operation.GET):
            span = trace.get_current_span()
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
