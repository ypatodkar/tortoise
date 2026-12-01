import json
import unittest
from unittest.mock import Mock, patch

from backend.review_agent.evidence import ground, checked_result
from backend.review_agent.presentation import pr_summary, report_view
from backend.review_agent.provider import Finding
from backend.tests.test_review_agent import assessment, context, diff, finding
from observability import tracing


def completed_result():
    return dict(status="completed", changed_files=1, findings=[], inspected=[0],
                manifest=[dict(path="app.py", additions=1, deletions=0)],
                calls=[dict(id="C1", name="get_pr_diff", arguments={}, result=diff(context()))],
                presented_diff_ids=["C1"], changes=[assessment() | {"diff_fetched": True}])


class ReviewPresentationTests(unittest.TestCase):
    def test_clean_verdict_requires_explicit_results_and_verified_coverage(self):
        from copy import deepcopy
        valid = completed_result()
        self.assertTrue(report_view(valid)["coverage_verified"])
        self.assertEqual(report_view(valid)["test_execution_status"], "not_run")
        incomplete = report_view(valid | {"inspected": []})
        self.assertEqual((incomplete["status"], incomplete["test_execution_status"]), ("incomplete", "not_run"))
        for key in ("calls", "inspected", "manifest", "presented_diff_ids", "findings", "changes"):
            with self.subTest(missing=key):
                missing = {k: v for k, v in valid.items() if k != key}
                self.assertEqual(checked_result(missing, 1)["status"], "incomplete")
                self.assertFalse(report_view(missing)["coverage_verified"])
        for change in (dict(manifest=[]), dict(inspected=[]), dict(inspected=[1]),
                       dict(changed_files=2), dict(presented_diff_ids=["C2"])):
            self.assertEqual(report_view(valid | change)["status"], "incomplete")
        for patch in (dict(patch_available=False), dict(items=[]), dict(new_path="different.py"),
                      dict(next={"file_index": 0, "line_offset": 1})):
            bad = deepcopy(valid)
            bad["calls"][0]["result"].update(patch)
            self.assertEqual(report_view(bad)["status"], "incomplete")
        self.assertEqual(checked_result({"status": "completed"}, 1)["status"], "incomplete")

    def test_empty_pr_requires_explicit_empty_comparison(self):
        empty = completed_result() | dict(changed_files=0, inspected=[], manifest=[], changes=[])
        empty["calls"][0]["result"] = dict(ok=True, files_available=0, items=[])
        self.assertTrue(report_view(empty)["coverage_verified"])
        self.assertFalse(report_view(empty | {"calls": []})["coverage_verified"])

    def test_rename_uses_diff_index_and_original_revision_coordinates(self):
        change = diff(context()) | {
            "old_path": "old.py",
            "new_path": "new.py",
            "items": [
                dict(text=" if ready:", new_line=4, old_line=3, text_truncated=False),
                dict(text="-    return old", new_line=None, old_line=4, text_truncated=False),
                dict(text="+    return new", new_line=5, old_line=None, text_truncated=False),
            ],
        }
        calls = [
            dict(id="C1", name="get_pr_diff", result=change),
            dict(
                id="C2",
                name="read_file",
                arguments={"secret": "private query"},
                result=dict(
                    ok=True,
                    revision="base",
                    commit_sha="a" * 40,
                    path="caller.py",
                    items=[dict(line=11, text="call()", text_truncated=False)],
                ),
            ),
            dict(
                id="C3", name="read_file", result=dict(ok=True, items=[dict(text="uncited secret")])
            ),
        ]
        verified = ground(
            Finding(
                **finding(
                    path="old.py",
                    revision="merge_base",
                    start_line=4,
                    end_line=4,
                    evidence_ids=["C1", "C2"],
                )
            ),
            calls,
        )
        view = report_view(
            dict(
                status="incomplete",
                calls=calls,
                usage={"reserved_tokens": 52},
                turns=[{"context_bytes": 250}],
                findings=[verified],
                inspected=[],
                manifest=[dict(path="new.py", status="renamed")],
                changed_files=2,
            )
        )
        self.assertEqual(view["inspected_count"], 0)
        file = view["files"][0]
        self.assertEqual(file["path"], "new.py")
        self.assertFalse(file["inspected"])
        result = file["findings"][0]
        self.assertEqual(result["path"], "old.py")
        self.assertEqual([r["affected"] for r in result["diff"]], [False, True, False])
        self.assertEqual(
            result["evidence"][-1],
            dict(path="caller.py", revision="base", sha="a" * 40, start=11, end=11, text="call()"),
        )
        for sensitive in (
            "uncited secret",
            "private query",
            "context_bytes",
            "reserved_tokens",
            "C1",
        ):
            self.assertNotIn(sensitive, json.dumps(view))

    def test_summary_and_incomplete_state(self):
        self.assertEqual(
            pr_summary("<!-- instructions -->\n## Summary\nFix pagination.\n\nMore"),
            "Fix pagination.",
        )
        view = report_view(
            dict(status="incomplete", reason="OpenAI returned HTTP 400 (req_secret).")
        )
        self.assertNotIn("req_secret", view["reason"])
        self.assertEqual(view["status"], "incomplete")
        self.assertNotIn("trace_url", view)

    def test_trace_can_arrive_after_the_final_report(self):
        from backend.review_agent.jobs import ReviewJobs
        from backend.review_agent.budget import Limits

        jobs = ReviewJobs()
        ticket_id = jobs.prepare("owner", context(), Limits())["id"]
        ticket = jobs.lookup(ticket_id, "owner", 8, 7)
        ticket.view.update(completed_result(), trace_pending=True)
        link = "https://example.test/project/p/traces/a"
        self.assertTrue(report_view(jobs.snapshot(ticket))["trace_pending"])
        with patch("backend.review_agent.jobs.trace_url", return_value=link):
            jobs._attach_trace(ticket, {"trace_id": "a" * 32})
        report = report_view(jobs.snapshot(ticket))
        self.assertEqual(report["trace_url"], link)
        self.assertFalse(report["trace_pending"])
        self.assertEqual(report["status"], "completed")

    def test_trace_url_is_private_optional_and_scoped_to_job(self):
        context = dict(trace_id="a" * 32)
        client = Mock()
        link = "https://example.test/project/p/traces/" + context["trace_id"]
        client.get_trace_url.return_value = link
        with patch.object(tracing, "_client", client):
            self.assertEqual(tracing.trace_url(context), link)
            client.get_trace_url.assert_called_once_with(trace_id=context["trace_id"])
            client.get_trace_url.return_value = "javascript:alert(1)"
            self.assertIsNone(tracing.trace_url(context))
            client.get_trace_url.side_effect = RuntimeError()
            self.assertIsNone(tracing.trace_url(context))
            self.assertIsNone(tracing.trace_url(None))
        with patch.object(tracing, "_client", None):
            self.assertIsNone(tracing.trace_url(context))
