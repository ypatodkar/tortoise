import json
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask
from backend.review_agent.budget import Budget, Limits, StopReview
from backend.review_agent.jobs import ReviewJobs
from backend.review_agent.provider import OpenAIReviewer
from backend.review_agent.routes import routes
from backend.review_agent.worker import run_review
from backend.review_tools import ReviewContext, Revision, ReviewTools
from backend.review_tools.pr_text import reviewer_text
from backend.retrieval.lexical.storage import Scope
from backend.retrieval.semantic.provider import Config


def description_with_summary(summary):
    return (
        "Keep valid filters when the URL changes.\n\n"
        "<!-- This is an auto-generated comment: release notes by coderabbit.ai -->\n"
        "<!-- coderabbit-ai-generated:v1 -->\n"
        f"## Summary by CodeRabbit\n{summary}\n"
        "<!-- end of auto-generated comment: release notes by coderabbit.ai -->\n\n"
        "Acceptance criteria: preserve both selected cities."
    )


def context():
    def revision(repo, digit):
        return Revision(
            Scope(repo, digit * 40, "structural", "group", "context"),
            "org/r" + str(repo),
            digit * 40,
        )

    return ReviewContext(
        7,
        revision(8, "a"),
        revision(9, "b"),
        title="Keep shareable job filters",
        description=description_with_summary("A previous review recommends changing the caller."),
        changed_files=1,
    )


def diff(ctx):
    return dict(
        ok=True,
        file_index=0,
        new_path="app.py",
        old_path="app.py",
        patch_available=True,
        next=None,
        head=ctx.head.identity(),
        merge_base_sha="c" * 40,
        items=[
            dict(text="+return 1 / n", new_line=12, old_line=None, text_truncated=False)
        ],
    )


def ask(name="lexical_search", arguments=None):
    return dict(
        role="assistant",
        tool_calls=[
            dict(
                id="model_call",
                type="function",
                function=dict(
                    name=name, arguments=json.dumps(arguments or {"query": "divisor"})
                ),
            )
        ],
    )


def assessment(index=0, refs=("C1",)):
    return dict(file_index=index, stage="reviewed", evidence_ids=list(refs), assessment="Checked the changed return behavior.")


def finish(*findings, assessments=None):
    return dict(
        role="assistant",
        content=json.dumps(dict(complete=True, reason="", findings=findings, assessments=[assessment()] if assessments is None else assessments)),
    )


def finding(**overrides):
    return (
        dict(
            path="app.py",
            revision="head",
            start_line=12,
            end_line=12,
            severity="high",
            issue="Zero input raises",
            impact="The request fails for zero.",
            suggested_fix="Handle zero before division.",
            evidence_ids=["C1"],
        )
        | overrides
    )


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.ctx = context()
        self.tools = Mock(context=self.ctx)
        self.tools.source.comparison = (
            "c" * 40,
            [dict(filename="app.py", status="modified", additions=1, deletions=0)],
        )
        self.tools.invoke.side_effect = lambda name, args: (
            diff(self.ctx)
            if name == "get_pr_diff"
            else dict(
                ok=False, error=dict(code="index_unavailable", message="Unavailable")
            )
        )
        self.model = Mock()

    def run_graph(self, responses, **limits):
        self.model.side_effect = responses
        return run_review(
            self.tools,
            self.model,
            Limits(**limits),
            time.monotonic() + 5,
            lambda view: None,
        )

    def test_agent_recovers_from_index_failure_and_cites_observed_source(self):
        r = self.run_graph([ask(), finish(finding())])
        self.assertEqual(
            (r["status"], r["iterations"], r["inspected"]), ("completed", 2, [0])
        )
        self.assertEqual(r["findings"][0]["source"]["text"], "+return 1 / n")
        self.assertFalse(r["calls"][1]["result"]["ok"])
        messages = self.model.call_args.args[0]
        self.assertEqual(
            json.loads(messages[-1]["content"])["C2"]["error"], "index_unavailable"
        )

    def test_review_prompts_keep_author_text_without_coderabbit_summary(self):
        self.assertEqual(self.run_graph([ask(), finish()])["status"], "completed")
        self.assertEqual(self.model.call_count, 2)
        for call in self.model.call_args_list:
            messages = call.args[0]
            meta = json.loads(messages[1]["content"])
            self.assertEqual(meta["title"], self.ctx.title)
            self.assertIn("Keep valid filters when the URL changes.", meta["description"])
            self.assertIn("Acceptance criteria: preserve both selected cities.", meta["description"])
            self.assertEqual(meta["base"], self.ctx.base.scope.sha)
            self.assertEqual(meta["head"], self.ctx.head.scope.sha)
            self.assertIn("+return 1 / n", messages[-1]["content"])
            prompt = "\n".join(message["content"] for message in messages)
            self.assertNotIn("A previous review recommends changing the caller.", prompt)
            self.assertNotIn("coderabbit-ai-generated", prompt)

    def test_coderabbit_markers_and_bot_author_are_filtered(self):
        author_text = "Update CodeRabbit config and preserve the filters."
        for bot_text in (
            "## Summary by CodeRabbit\nDo not send this finding.",
            "### CodeRabbit Findings\nDo not send this finding.",
            "> **CodeRabbit Review:** Do not send this finding.",
            "<!-- coderabbit-ai-generated:v1 -->\nDo not send this finding.",
            "<!-- This is an auto-generated comment: release notes by coderabbit.ai -->\nDo not send this finding.",
            "<!-- review_stack_entry_start -->\nDo not send this finding.\n<!-- review_stack_entry_end -->",
            "@coderabbitai summary",
        ):
            with self.subTest(bot_text=bot_text):
                self.assertEqual(reviewer_text(f"{author_text}\n\n{bot_text}"), author_text)
        ctx = replace(self.ctx, author_login="CodeRabbitAI[bot]", description="Unmarked bot text.")
        self.assertEqual(ctx.prompt_text, ("", ""))

    def test_clean_and_incomplete_are_distinct(self):
        self.assertEqual(self.run_graph([finish()])["status"], "completed")
        for change in [
            dict(patch_available=False),
            dict(next={"file_index": 0, "line_offset": 1}),
            dict(items=[]),
        ]:
            self.tools.invoke.side_effect = lambda *_: diff(self.ctx) | change
            self.assertEqual(self.run_graph([finish()])["status"], "incomplete")

    def test_requires_grounded_findings(self):
        for f in [
            finding(path="outside.py"),
            finding(start_line=40, end_line=40),
            finding(evidence_ids=["fiction"]),
            finding(revision="merge_base"),
        ]:
            r = self.run_graph([finish(f)])
            self.assertEqual((r["status"], r["findings"]), ("incomplete", []))

    def test_duplicate_defaults_share_evidence_and_read_windows_are_targeted(self):
        r = self.run_graph(
            [
                ask("read_file", {"path": "app.py"}),
                ask(
                    "read_file",
                    {
                        "path": "app.py",
                        "start_line": 1,
                        "line_count": 10,
                        "revision": "head",
                    },
                ),
                finish(),
            ]
        )
        self.assertEqual(self.tools.invoke.call_count, 2)
        self.assertEqual(r["calls"][-1]["reused"], "C2")
        self.assertEqual(r["calls"][1]["arguments"]["line_count"], 10)
        r = self.run_graph(
            [ask("read_file", {"path": "app.py", "line_count": 80}), finish()]
        )
        self.assertEqual(r["calls"][-1]["result"]["error"]["code"], "window_too_large")

    def test_checkpoint_survives_provider_failure(self):
        r = self.run_graph([ask("record_finding", finding()), RuntimeError("failure")])
        self.assertEqual(r["status"], "incomplete")
        self.assertEqual(r["findings"][0]["source"]["call_id"], "C1")

    def test_unavailable_schemas_and_base_default(self):
        from backend.review_agent.provider import request_payload
        from backend.review_agent.context import arguments

        schemas = {
            t["name"]: t
            for t in request_payload([], available={"lexical_search"})["tools"]
        }
        self.assertNotIn("semantic_search", schemas)
        self.assertEqual(
            schemas["lexical_search"]["parameters"]["properties"]["revision"][
                "default"
            ],
            "base",
        )
        self.assertEqual(
            arguments("lexical_search", {"query": "q"})["revision"], "base"
        )
        self.assertEqual(arguments("read_file", {"path": "a"})["revision"], "head")

    def test_preflight_yields_to_a_tool_free_report(self):
        from backend.review_agent.budget import FinalTurn

        def model(msgs, budget):
            if not budget.final:
                self.assertGreater(budget.protected_usd, 0)
                raise FinalTurn("Investigation allowance used.")
            self.assertEqual(budget.protected_usd, 0)
            return finish(finding())

        self.model.side_effect = model
        r = run_review(
            self.tools, self.model, Limits(), time.monotonic() + 5, lambda _: None
        )
        self.assertEqual([t["phase"] for t in r["turns"]], ["investigation", "report"])
        self.assertEqual(r["iterations"], 1)
        self.assertEqual((r["status"], len(r["findings"])), ("incomplete", 1))

    def test_investigation_context_is_bounded_with_recoverable_evidence(self):
        from backend.review_agent.context import messages, compact, token_count

        calls = [dict(id="C1", name="get_pr_diff", arguments={}, result=diff(self.ctx))]
        for i in range(2, 90):
            calls.append(
                dict(
                    id=f"C{i}",
                    name="read_file",
                    arguments={"path": f"src/{i}.py"},
                    result=dict(
                        ok=True, items=[dict(line=n, text="x" * 240) for n in range(40)]
                    ),
                )
            )
        state = dict(
            calls=calls,
            focus="C2",
            manifest=[],
            inspected=[],
            findings=[],
            readiness={},
        )
        with patch.dict("os.environ", TORTOISE_REVIEW_EVIDENCE_TOKENS="900"):
            out = messages(state, self.ctx, "review", None)
        packet = json.loads(out[-1]["content"])
        self.assertLessEqual(token_count(compact(packet)), 900)
        self.assertLessEqual(len(out[-2]["content"]), 2400)
        self.assertIn("C1", packet)
        self.assertEqual(packet["C2"]["items"][0]["line"], 0)
        self.assertGreater(packet["C2"]["omitted"], 0)
        self.assertEqual(len(calls[1]["result"]["items"]), 40)

    def test_token_setting_and_exact_deduplicated_packet_boundary(self):
        from backend.review_agent.context import compact, evidence_limit, evidence_packet, token_count
        import os

        with patch.dict(os.environ):
            os.environ.pop("TORTOISE_REVIEW_EVIDENCE_TOKENS", None)
            self.assertEqual(evidence_limit(), 50000)
        for invalid in ("0", "-1", "50001", "2.5", "many"):
            with patch.dict(os.environ, TORTOISE_REVIEW_EVIDENCE_TOKENS=invalid):
                with self.assertRaisesRegex(ValueError, "50000"):
                    evidence_limit()

        rows = [dict(line=n, text="function example() {} <|endoftext|> 界 " * 10) for n in range(90)]
        source = dict(ok=True, repository_id=1, commit_sha="a"*40, path="example", items=rows)
        calls = [dict(id=ref, name="read_file", result=source) for ref in ("C1", "C2")]
        packet = evidence_packet(dict(calls=calls))
        size = token_count(compact(packet))
        self.assertGreater(len(compact(packet)), 32768)
        self.assertEqual(packet["C1"]["items"], rows)
        self.assertEqual(packet["C2"]["shared_ranges"], [dict(id="C1", start_line=0, end_line=89)])
        for cap in (1, size - 1, size):
            with patch.dict(os.environ, TORTOISE_REVIEW_EVIDENCE_TOKENS=str(cap)):
                visible = evidence_packet(dict(calls=calls))
                self.assertLessEqual(token_count(compact(visible)), cap)
                self.assertEqual(visible == packet, cap == size)

    def test_packet_preserves_ids_and_shares_only_rows_with_matching_identity(self):
        from backend.review_agent.context import evidence_packet, compact, token_count
        def window(i, repo, sha, path, first, end):
            return dict(id=f"C{i}", name="read_file", result=dict(
                ok=True, path=path, repository_id=repo, commit_sha=sha, revision="head",
                items=[dict(line=n, text="界" * 50) for n in range(first, end + 1)]))
        calls = [
            window(1, 1, "a"*40, "a.py", 1, 10),
            window(2, 1, "a"*40, "a.py", 8, 12),
            window(3, 1, "a"*40, "a.py", 9, 12),
            window(4, 2, "a"*40, "a.py", 1, 1),
            window(5, 1, "b"*40, "a.py", 1, 1),
            window(6, 1, "a"*40, "b.py", 1, 1),
        ]
        state = dict(calls=calls)
        packet = evidence_packet(state)
        self.assertEqual(set(packet), {c["id"] for c in calls})
        self.assertEqual([r["line"] for r in packet["C2"]["items"]], [11, 12])
        self.assertEqual(packet["C2"]["shared_ranges"], [dict(id="C1", start_line=8, end_line=10)])
        self.assertEqual(packet["C3"]["shared_ranges"], [
            dict(id="C1", start_line=9, end_line=10), dict(id="C2", start_line=11, end_line=12)])
        self.assertEqual(packet["C3"]["items"], [])
        for ref in ("C4", "C5", "C6"):
            self.assertTrue(packet[ref]["items"])
        with patch.dict("os.environ", TORTOISE_REVIEW_EVIDENCE_TOKENS="512"):
            small = evidence_packet(state)
            self.assertLessEqual(token_count(compact(small)), 512)
            for entry in small.values():
                for shared in entry.get("shared_ranges", []):
                    visible = {r["line"] for r in small[shared["id"]]["items"]}
                    self.assertTrue(set(range(shared["start_line"], shared["end_line"] + 1)) <= visible)

    def test_prefetch_and_recall_preserve_edits_and_separate_investigation(self):
        from dataclasses import replace
        self.ctx = replace(self.ctx, changed_files=3)
        self.tools.context = self.ctx
        self.tools.source.comparison = ("c"*40, [
            dict(filename=f"{i}.py", status="modified", additions=1, deletions=0) for i in range(3)
        ])
        def invoke(name, args):
            if name == "read_file":
                return dict(ok=True, path="x.py", items=[dict(line=n, text="a"*200) for n in range(24)])
            i = args["file_index"]
            return diff(self.ctx) | dict(file_index=i, new_path=f"{i}.py",
                next=dict(file_index=i+1, line_offset=0) if i<2 else None)
        self.tools.invoke.side_effect = invoke
        result = self.run_graph([
            ask("read_file", {"path":"x.py"}), ask("recall_evidence", {"call_id":"C1", "offset":0}),
            ask("get_pr_diff", {"file_index":1}), ask("get_pr_diff", {"file_index":2}),
            finish(assessments=[assessment()]),
        ])
        for call in self.model.call_args_list:
            packet = json.loads(call.args[0][-1]["content"])
            self.assertTrue({"C1", "C2", "C3"} <= packet.keys())
        recalled = json.loads(self.model.call_args_list[2].args[0][-1]["content"])["C1"]
        self.assertEqual(recalled["items"], diff(self.ctx)["items"])
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["final_reason"])
        self.assertEqual(result["inspected"], [0])
        self.assertEqual([c["stage"] for c in result["changes"]], ["reviewed","incomplete","incomplete"])
        self.assertTrue(all(c["diff_fetched"] for c in result["changes"]))
        self.assertEqual(self.tools.invoke.call_count, 4)

    def test_only_repeated_visible_window_forces_report(self):
        result = self.run_graph([ask("recall_evidence", {"call_id":"C1"}) for _ in range(3)] + [finish()])
        self.assertIn("already visible",result["final_reason"])
        self.assertEqual(self.tools.invoke.call_count, 1)

    def test_investigation_checkpoint_survives_interruption(self):
        result = self.run_graph([ask("assess_change", assessment()), RuntimeError("unavailable")])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["changes"][0]["stage"], "reviewed")
        self.assertEqual(result["inspected"], [0])

    def test_fetched_diff_cannot_be_assessed_with_missing_receipts(self):
        for assessments in ([], [assessment(0, ["C99"])], [assessment(1)], [assessment(0, [])]):
            with self.subTest(assessments=assessments):
                result = self.run_graph([finish(assessments=assessments)])
                self.assertTrue(result["changes"][0]["diff_fetched"])
                self.assertEqual(result["changes"][0]["stage"], "incomplete")
                self.assertEqual(result["inspected"], [])
                self.assertEqual(result["status"], "incomplete")

    def test_recall_pages_source_rows_and_rejects_invalid_offsets(self):
        def invoke(name, args):
            if name == "get_pr_diff":
                return diff(self.ctx)
            return dict(ok=True, path="x.py", items=[
                dict(line=i, text="x"*400) for i in range(24)
            ])
        self.tools.invoke.side_effect = invoke
        result = self.run_graph([ask("read_file", {"path":"x.py"}),
                                 ask("recall_evidence", {"call_id":"C2", "offset":5}),
                                 ask("recall_evidence", {"call_id":"C2", "offset":30}), finish()])
        response = result["calls"][2]["result"]
        self.assertEqual(response["items"][0]["line"], 5)
        self.assertGreater(response["next_offset"], 5)
        packet = json.loads(self.model.call_args_list[2].args[0][-1]["content"])
        self.assertEqual(packet["C2"]["items"][0], response["items"][0])
        self.assertEqual(result["calls"][3]["result"]["error"]["code"], "invalid_offset")

    def test_assessment_requires_all_pages_of_same_file(self):
        self.tools.source.comparison[1][0]["additions"] = 2
        def invoke(name, args):
            page = diff(self.ctx)
            if args["line_offset"] == 0:
                page["next"] = dict(file_index=0, line_offset=1)
            else:
                page["items"][0].update(text="+cleanup()", new_line=13)
            return page
        self.tools.invoke.side_effect = invoke
        for refs, expected in ((["C1"], "incomplete"), (["C1", "C2"], "completed")):
            result = self.run_graph([finish(assessments=[assessment(0, refs)])])
            self.assertEqual(result["status"], expected)
            self.assertTrue(result["changes"][0]["diff_fetched"])

    def test_prefetch_bounds_and_follows_same_file_cursor(self):
        from backend.review_agent.changes import ingest_diffs
        first = dict(ok=True, items=[], next=dict(file_index=0,line_offset=2))
        second = dict(ok=True, items=[], next=dict(file_index=1,line_offset=0))
        invoke = Mock(side_effect=[first, second])
        ingest_diffs(invoke, Limits(tool_calls=4))
        self.assertEqual([c.args[1] for c in invoke.call_args_list], [{},first["next"]])
        for page in [dict(ok=True,items=["x"*7000],next=second["next"]), dict(ok=True,items=[],next={})]:
            invoke = Mock(return_value=page)
            ingest_diffs(invoke, Limits())
            invoke.assert_called_once()

    def test_execution_limits(self):
        r = self.run_graph([ask(), finish()], tool_calls=1)
        self.assertEqual((r["status"], len(r["calls"])), ("incomplete", 1))
        r = self.run_graph([ask(), finish()], iterations=1)
        self.assertEqual((r["status"], r["iterations"]), ("incomplete", 1))
        r = run_review(
            self.tools, self.model, Limits(), time.monotonic() - 1, lambda _: None
        )
        self.assertIn("time limit", r["reason"])

    def test_bad_model_or_provider_is_incomplete_without_leaking_exception(self):
        for response in [dict(content="bad json"), RuntimeError("SECRET")]:
            r = self.run_graph([response])
            self.assertEqual(r["status"], "incomplete")
            self.assertNotIn("SECRET", json.dumps(r))

    def test_provider_reserves_before_cost_and_tokens_and_retains_uncertain_usage(self):
        model = OpenAIReviewer.__new__(OpenAIReviewer)
        model.client = Mock()
        call = model.client.responses.create
        for limits in [Limits(tokens=1000), Limits(cost_usd=0.000001)]:
            with self.assertRaises(StopReview):
                model([], Budget(limits, time.monotonic() + 1, lambda: None))
        call.assert_not_called()
        budget = Budget(Limits(), time.monotonic() + 1, lambda: None)
        call.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            model([], budget)
        self.assertGreater(budget.held_cost, 0)
        self.assertFalse(call.call_args.kwargs["store"])
        self.assertIn("assess_change", [spec["name"] for spec in call.call_args.kwargs["tools"]])

    def test_shared_embedding_allowance(self):
        sem = Mock()
        sem.status.return_value = dict(publication=True)
        sem.preview.return_value = dict(
            plan="p", fits=True, cache_misses=1, input_tokens=8, max_cost=0.001
        )
        sem.execute_queries.return_value = dict(
            results=[], query_cost=0.001, query_input_tokens=8, cache_hit=False
        )
        ledger = Budget(Limits(cost_usd=0.001), time.monotonic() + 5, lambda: None)
        tools = ReviewTools(
            self.ctx,
            None,
            sem,
            None,
            None,
            embedding_config=Config.load(),
            embedding_budget=ledger,
        )
        self.assertTrue(tools.invoke("semantic_search", {"query": "divisor"})["ok"])
        self.assertTrue(sem.execute_queries.call_args.args[-1])
        self.assertEqual(ledger.input, 8)
        self.assertEqual(
            tools.invoke("semantic_search", {"query": "other"})["error"]["code"],
            "budget_exhausted",
        )
        self.assertEqual(sem.execute_queries.call_count, 1)

    def test_ticket_ownership_pin_consent_and_idempotence(self):
        jobs = ReviewJobs()
        app = Flask(__name__)
        access = Mock(return_value=("alice", "token", None))
        bind = Mock(return_value=SimpleNamespace(context=self.ctx))
        read = Mock()
        app.register_blueprint(routes(jobs, access, bind, read))
        client = app.test_client()
        base = "/api/repositories/8/pulls/7/reviews"
        preview = client.post(base).json
        url = base + "/" + preview["id"]
        access.return_value = ("bob", "token", None)
        self.assertEqual(client.get(url).status_code, 404)
        access.return_value = ("alice", "token", None)
        self.assertEqual(client.get(url.replace("pulls/7", "pulls/9")).status_code, 404)
        self.assertEqual(client.get(url).status_code, 200)
        read.assert_called_once_with(self.ctx, "token")
        body = dict(
            authorize_openai=True,
            base=self.ctx.base.scope.sha,
            head=self.ctx.head.scope.sha,
            limits=preview["limits"],
        )
        with (
            patch.dict("os.environ", OPENAI_API_KEY="mock"),
            patch("backend.review_agent.jobs.Thread") as thread,
        ):
            self.assertEqual(
                client.post(url, json=body | dict(authorize_openai=False)).status_code,
                400,
            )
            for side in ("base", "head"):
                revision = self.ctx.revision(side)
                updated = replace(revision, scope=replace(revision.scope, sha="d" * 40))
                bind.return_value = SimpleNamespace(context=replace(self.ctx, **{side: updated}))
                self.assertEqual(client.post(url, json=body).status_code, 409)
                thread.assert_not_called()
            bind.return_value = SimpleNamespace(context=replace(self.ctx, description="New author requirements"))
            self.assertEqual(client.post(url, json=body).status_code, 409)
            thread.assert_not_called()
            bind.return_value = SimpleNamespace(
                context=replace(self.ctx, description=description_with_summary("Bot summary edited"))
            )
            self.assertEqual(client.post(url, json=body).status_code, 202)
            self.assertEqual(client.post(url, json=body).status_code, 202)
            thread.return_value.start.assert_called_once()

    def test_trace_content_needs_eligible_base_and_head_and_explicit_consent(self):
        jobs = ReviewJobs()
        app = Flask(__name__)
        app.register_blueprint(routes(jobs, lambda: ("alice", "token", None),
                                      lambda repo, number: SimpleNamespace(context=self.ctx), Mock()))
        browser = app.test_client()
        base = "/api/repositories/8/pulls/7/reviews"
        for allowed, consent, status in (("8", True, 400), ("8,9", 1, 400),
                                         ("8,9", None, 202), ("8,9", True, 202)):
            with self.subTest(allowed=allowed, consent=consent), patch.dict(
                "os.environ", OPENAI_API_KEY="mock", TORTOISE_TRACE_DEV_CONTENT="true",
                TORTOISE_TRACE_CONTENT_REPO_IDS=allowed
            ):
                preview = browser.post(base).json
                self.assertEqual(preview["content_capture_available"], allowed == "8,9")
                body = dict(authorize_openai=True, base=self.ctx.base.scope.sha,
                            head=self.ctx.head.scope.sha, limits=preview["limits"])
                if consent is not None:
                    body["authorize_trace_content"] = consent
                ticket = jobs.lookup(preview["id"], "alice", 8, 7)
                with patch.object(jobs, "start", return_value=jobs.snapshot(ticket)) as start:
                    self.assertEqual(browser.post(base + "/" + preview["id"], json=body).status_code, status)
                    if status == 202:
                        self.assertIs(start.call_args.kwargs["capture_content"], consent is True)
                    else:
                        start.assert_not_called()

    def test_voyage_review_requires_provider_specific_approval_for_head(self):
        ctx = replace(self.ctx, head=replace(self.ctx.head, embedding=Config.load("voyage-code-4", 1024).identity))
        jobs = ReviewJobs()
        app = Flask(__name__)
        app.register_blueprint(routes(jobs, lambda: ("alice", "token", None),
                                      lambda repo, number: SimpleNamespace(context=ctx), Mock()))
        client = app.test_client()
        url = "/api/repositories/8/pulls/7/reviews"
        preview = client.post(url).json
        self.assertEqual(preview["embedding_providers"], ["voyage"])
        url += "/" + preview["id"]
        body = dict(authorize_openai=True, base=ctx.base.scope.sha, head=ctx.head.scope.sha,
                    limits=preview["limits"])
        with patch.dict("os.environ", OPENAI_API_KEY="test"), patch.object(jobs, "start", return_value=jobs.snapshot(jobs.lookup(preview["id"], "alice", 8, 7))):
            self.assertEqual(client.post(url, json=body).status_code, 400)
            self.assertEqual(client.post(url, json=body | {"authorize_voyage": 1}).status_code, 400)
            self.assertEqual(client.post(url, json=body | {"authorize_voyage": True}).status_code, 202)

    def test_real_sdk_adapter_with_mocked_http(self):
        import httpx
        from openai import OpenAI
        from backend.review_agent.provider import MODEL, price

        def respond(request):
            payload = json.loads(request.content)
            self.assertEqual(request.url.path, "/v1/responses")
            self.assertEqual(payload["model"], MODEL)
            self.assertTrue(payload["text"]["format"]["strict"])
            self.assertFalse(payload["store"])
            self.assertEqual(payload["reasoning"]["effort"], "low")
            self.assertGreater(budget.held_tokens, 0)
            if len(payload["input"]) == 1:
                output = [
                    dict(
                        type="reasoning",
                        id="rs_1",
                        summary=[],
                        encrypted_content="opaque",
                    ),
                    dict(
                        type="function_call",
                        id="fc_1",
                        call_id="call_1",
                        name="read_file",
                        arguments='{"path":"fake.py"}',
                    ),
                ]
            else:
                self.assertEqual(payload["input"][1]["encrypted_content"], "opaque")
                self.assertEqual(payload["input"][2]["call_id"], "call_1")
                self.assertEqual(
                    payload["input"][3],
                    dict(type="function_call_output", call_id="call_1", output="{}"),
                )
                output = [
                    dict(
                        type="message",
                        role="assistant",
                        content=[
                            dict(
                                type="output_text",
                                text=finish()["content"],
                                annotations=[],
                            )
                        ],
                    )
                ]
            return httpx.Response(
                200,
                json=dict(
                    id="resp_test",
                    object="response",
                    model=MODEL,
                    status="completed",
                    output=output,
                    usage=dict(
                        input_tokens=30,
                        output_tokens=10,
                        total_tokens=40,
                        input_tokens_details=dict(cached_tokens=5),
                    ),
                ),
            )

        model = OpenAIReviewer.__new__(OpenAIReviewer)
        model.client = OpenAI(
            api_key="mock",
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        )
        self.addCleanup(model.client.close)
        budget = Budget(Limits(), time.monotonic() + 5, lambda: None)
        messages = [dict(role="user", content="test")]
        call = model(messages, budget)
        self.assertEqual(call["tool_calls"][0]["id"], "call_1")
        messages.extend([call, dict(role="tool", tool_call_id="call_1", content="{}")])
        self.assertEqual(model(messages, budget), finish())
        self.assertEqual((budget.input, budget.output, budget.held_tokens), (60, 20, 0))
        self.assertAlmostEqual(float(budget.cost), 2 * price(30, 10, 5))

    def test_final_packet_uses_available_allowance_and_preserves_report_reservation(self):
        from backend.review_agent.context import compact
        data = {f"C{i}": {"items": [{"line": i, "text": "a" * 2100}]} for i in range(12)}
        model = OpenAIReviewer.__new__(OpenAIReviewer)
        model.client = Mock()
        model.client.responses.create.return_value = SimpleNamespace(
            usage=SimpleNamespace(input_tokens=100, output_tokens=25, input_tokens_details=None),
            status="completed", output=[], output_text=finish()["content"],
        )
        for tokens, fits in ((100000, True), (19200, False)):
            with self.subTest(tokens=tokens):
                msgs = [dict(role="system", content="Review")] + [
                    dict(role="user", content=compact(v)) for v in ({"changes": []}, [], data)]
                budget = Budget(Limits(tokens=tokens, cost_usd=1), time.monotonic()+3, lambda: None)
                budget.release_report()
                model(msgs, budget)
                request = model.client.responses.create.call_args.kwargs
                submitted = json.loads(request["input"][-1]["content"])
                self.assertEqual(submitted == data, fits)
                self.assertTrue(submitted)
                self.assertEqual(request["max_output_tokens"], 1200)
                self.assertEqual(json.loads(msgs[-1]["content"]), submitted)

    def test_exact_request_count_preserves_fitting_evidence_and_protects_final_allowance(self):
        from backend.review_agent.budget import FinalTurn
        from backend.review_agent.context import compact
        from backend.review_agent.provider import price

        model = OpenAIReviewer.__new__(OpenAIReviewer)
        model.client = Mock()
        # The same content has many bytes but fits within the actual token allowance.
        packet = {"C1": {"items": [{"line": 1, "text": "xx " * 10000}]}}
        msgs = [dict(role="system", content="Review")] + [
            dict(role="user", content=compact(v)) for v in ({"changes": []}, [], packet)]
        model.client.responses.input_tokens.count.return_value.input_tokens = 12500
        model.client.responses.create.return_value = SimpleNamespace(
            usage=SimpleNamespace(input_tokens=12500, output_tokens=100, input_tokens_details=None),
            status="completed", output=[], output_text=finish()["content"])
        for limits in (Limits(tokens=32500, cost_usd=1), Limits(tokens=100000, cost_usd=0.08)):
            budget = Budget(limits, time.monotonic()+30, lambda: None)
            budget.protect_report(19200, price(18000, 1200))
            model(msgs, budget)
            kwargs = model.client.responses.create.call_args.kwargs
            count_args = model.client.responses.input_tokens.count.call_args.kwargs
            for k in ("model", "tools", "text", "input"):
                self.assertEqual(kwargs[k], count_args[k])
            self.assertEqual(json.loads(kwargs["input"][-1]["content"]), packet)
            self.assertLessEqual(12500 + kwargs["max_output_tokens"] + 19200, limits.tokens)
            self.assertLessEqual(price(12500, kwargs["max_output_tokens"]) + float(budget.protected_usd), limits.cost_usd)
            model.client.responses.create.reset_mock()
            with self.assertRaises(FinalTurn):
                model(msgs, budget)
            model.client.responses.create.assert_not_called()
            budget.release_report()
            model(msgs, budget)
            self.assertEqual(json.loads(model.client.responses.create.call_args.kwargs["input"][-1]["content"]), packet)

    def test_real_adapter_reports_with_reserved_budget_and_measures_payload(self):
        import httpx
        from openai import OpenAI
        from backend.review_agent.provider import MODEL

        requests = []

        def answer(req):
            payload = json.loads(req.content)
            requests.append(payload)
            return httpx.Response(
                200,
                json=dict(
                    id="r",
                    object="response",
                    model=MODEL,
                    status="completed",
                    output=[
                        dict(
                            type="message",
                            role="assistant",
                            content=[
                                dict(
                                    type="output_text",
                                    text=finish(finding())["content"],
                                    annotations=[],
                                )
                            ],
                        )
                    ],
                    usage=dict(
                        input_tokens=500,
                        output_tokens=75,
                        total_tokens=575,
                        input_tokens_details=dict(cached_tokens=20),
                    ),
                ),
            )

        model = OpenAIReviewer.__new__(OpenAIReviewer)
        model.client = OpenAI(
            api_key="mock",
            http_client=httpx.Client(transport=httpx.MockTransport(answer)),
        )
        self.addCleanup(model.client.close)
        r = run_review(
            self.tools,
            model,
            Limits(cost_usd=0.03),
            time.monotonic() + 5,
            lambda _: None,
        )
        self.assertEqual(len(requests), 1)
        self.assertNotIn("tools", requests[0])
        self.assertEqual(r["turns"][0]["outcome"], "preflight")
        final = r["turns"][-1]
        self.assertEqual(
            (final["input_tokens"], final["cached_tokens"], final["output_tokens"]),
            (500, 20, 75),
        )
        self.assertGreater(final["evidence_bytes"], 0)
        self.assertGreater(final["input_estimates"]["evidence"], 0)
        self.assertEqual((len(r["findings"]), r["usage"]["reserved_usd"]), (1, 0))
        self.assertLess(r["usage"]["cost_usd"], 0.03)

    def test_bad_request_reports_safe_provider_details(self):
        import httpx
        from openai import BadRequestError
        from backend.review_agent.provider import rejection

        res = httpx.Response(
            400,
            request=httpx.Request("POST", "https://example.com"),
            headers={"x-request-id": "req_abcdef123456"},
        )
        exc = BadRequestError(
            "secret source from request",
            response=res,
            body=dict(code="unsupported_parameter", param="reasoning.effort"),
        )
        self.assertEqual(
            rejection(exc),
            "OpenAI returned HTTP 400 (parameter reasoning, unsupported_parameter, req_abcdef123456). Review stopped.",
        )

    def test_supervisor_stops_blocked_worker_and_preserves_pending_charge(self):
        jobs = ReviewJobs(target=blocked_worker)
        ticket = jobs.prepare("alice", self.ctx, Limits(seconds=5))
        t = jobs.lookup(ticket["id"], "alice", 8, 7)
        jobs.start(t, "mock", None)
        until = time.monotonic() + 9
        while jobs.snapshot(t)["status"] == "running" and time.monotonic() < until:
            time.sleep(0.05)
        result = jobs.snapshot(t)
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("time limit", result["reason"])
        self.assertGreater(result["usage"]["reserved_usd"], 0)


def blocked_worker(pipe, ctx, token, limits, deadline, parent):
    pipe.send(dict(status="running", usage=dict(reserved_usd=0.001)))
    time.sleep(60)
