"""Replay the captured final assistant message without contacting model or retrieval providers."""

import json
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from backend.review_agent.budget import Limits
from backend.review_agent.evidence import checked_result
from backend.review_agent.worker import run_review
from backend.tests.test_review_agent import ask, context


def recording():
    return json.loads((Path(__file__).parent / "fixtures/pr32_assessment_replay.json").read_text())


def replay(*, alter=None, correction=None, limits=None, consent=False, parent=None):
    fixture = recording()
    message = fixture["final_message"]
    if alter:
        report = json.loads(message["content"])
        alter(report)
        message = dict(role="assistant", content=json.dumps(report))
    calls = fixture["calls"]
    first_page = calls[0]["result"]
    repo = first_page["head"]["repository_id"]
    recorded = {
        c["result"]["revision"]: c["result"]["commit_sha"]
        for c in calls
        if "revision" in c["result"]
    }
    ctx = context()

    def pinned(rev, role):
        return replace(
            rev, name="ypatodkar/find-jobs", scope=replace(rev.scope, repo=repo, sha=recorded[role])
        )

    ctx = replace(
        ctx,
        pr_number=32,
        base=pinned(ctx.base, "base"),
        head=pinned(ctx.head, "head"),
        changed_files=len(fixture["manifest"]),
    )
    tools = Mock(context=ctx)
    tools.source.comparison = (
        first_page["merge_base_sha"],
        [
            dict(filename=f["path"], **{k: f[k] for k in ("status", "additions", "deletions")})
            for f in fixture["manifest"]
        ],
    )
    tools.invoke.side_effect = [c["result"] for c in calls]
    turns = [ask(c["name"], c["arguments"]) for c in calls if c["name"] != "get_pr_diff"]
    model = Mock(side_effect=[*turns, message, *([correction] if correction else [])])
    result = run_review(
        tools,
        model,
        limits or Limits(),
        time.monotonic() + 15,
        lambda _: None,
        capture_content=consent,
        parent=parent,
    )
    return result, model


class AssessmentReplayTests(unittest.TestCase):
    def test_recorded_final_report_with_cross_file_citations(self):
        fixture = recording()
        result, model = replay()
        self.assertEqual(checked_result(result, 5)["status"], "completed")
        self.assertEqual(result["inspected"], list(range(5)))
        self.assertEqual(len(result["findings"]), 2)
        self.assertEqual(model.call_count, 4)
        self.assertEqual(result["changes"][3]["diff_evidence_ids"], ["C4"])
        self.assertEqual(result["changes"][3]["supporting_evidence_ids"], ["C7", "C5"])
        self.assertEqual(set(result["presented_diff_ids"]), set(fixture["presented_diff_ids"]))
        # The terminal boundary independently rechecks the supporting source receipts.
        result["presented_evidence_ids"].remove("C7")
        self.assertEqual(checked_result(result, 5)["status"], "incomplete")

    def test_repair_only_rejected_file_and_preserve_later_files_and_findings(self):
        def invalidate(report):
            report["assessments"][1]["evidence_ids"].append("C99")

        original = json.loads(recording()["final_message"]["content"])
        patch = dict(
            complete=True, findings=[], reason="", assessments=[original["assessments"][1]]
        )
        result, model = replay(
            alter=invalidate, correction=dict(role="assistant", content=json.dumps(patch))
        )
        self.assertEqual(model.call_count, 5)
        self.assertEqual(checked_result(result, 5)["status"], "completed")
        feedback = json.loads(model.call_args.args[0][1]["content"])
        self.assertEqual(feedback["inspected"], [0, 2, 3, 4])
        self.assertEqual(feedback["report_corrections"][0]["rejected_ids"], ["C99"])
        self.assertEqual(len(result["findings"]), 2)

    def test_exhausted_iterations_do_not_authorize_a_repair(self):
        def omit_diff(report):
            report["assessments"][2]["evidence_ids"] = ["C8", "C4"]

        result, model = replay(alter=omit_diff, limits=Limits(iterations=4))
        self.assertEqual(model.call_count, 4)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["inspected"], [0, 1, 3, 4])
        self.assertIn("missing_diff_coverage", result["reason"])

    def test_malformed_assessment_does_not_skip_later_records(self):
        def malformed(report):
            report["assessments"][1]["evidence_ids"] = "C2"

        result, _ = replay(alter=malformed, limits=Limits(iterations=4))
        self.assertEqual(result["inspected"], [0, 2, 3, 4])
        self.assertEqual(len(result["findings"]), 2)

    def test_repeated_rejection_exhausts_single_repair(self):
        def corrupt(report):
            report["assessments"][2]["evidence_ids"].append("C99")

        broken = json.loads(recording()["final_message"]["content"])
        corrupt(broken)
        result, model = replay(
            alter=corrupt, correction=dict(role="assistant", content=json.dumps(broken))
        )
        self.assertEqual((model.call_count, result["status"]), (5, "incomplete"))
        self.assertEqual(result["inspected"], [0, 1, 3, 4])
        self.assertEqual(len(result["findings"]), 2)

    def test_failed_empty_or_unpresented_support_is_rejected(self):
        from backend.review_agent.evidence import assess_evidence

        fixture = recording()
        record = json.loads(fixture["final_message"]["content"])["assessments"][2]
        for update, source in (
            ({}, ["C3"]),
            ({"ok": False}, ["C3", "C8"]),
            ({"items": []}, ["C3", "C8"]),
        ):
            calls = recording()["calls"]
            calls[-1]["result"].update(update)
            result = assess_evidence(record, calls, fixture["manifest"], ["C3"], source)
            self.assertEqual(result["code"], "invalid_evidence_id")
            self.assertEqual(result["rejected_evidence_ids"], ["C8"])
