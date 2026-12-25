"""Authenticated control plane. The model never sees a session, token or review ticket."""

import os
from flask import Blueprint, jsonify, request
from pydantic import ValidationError
from .budget import Limits
from .jobs import JobError
from .presentation import report_view


def routes(jobs, access, bind, authorize_read):
    bp = Blueprint("pr_reviews", __name__)
    path = "/api/repositories/<int:repo>/pulls/<int:number>/reviews"

    @bp.errorhandler(JobError)
    def error(exc):
        return jsonify(error=str(exc)), exc.status

    def current_context(repo, number):
        try:
            return bind(repo, number).context
        except (KeyError, TypeError, ValueError):
            raise JobError(
                "The selected PR revisions could not be verified.", 409
            ) from None

    @bp.post(path)
    def prepare(repo, number):
        owner, _, _ = access()
        try:
            limits = Limits.configured()
        except ValidationError:
            raise JobError(
                "Check the review limits configured on the server.", 503
            ) from None
        ctx = current_context(repo, number)
        return jsonify(report_view(jobs.prepare(owner, ctx, limits))), 201

    @bp.route(path + "/<key>", methods=["GET", "POST"])
    def ticket(repo, number, key):
        owner, token, user_ref = access()
        t = jobs.lookup(key, owner, repo, number)
        if request.method == "GET":
            authorize_read(t.context, token)
            return jsonify(report_view(jobs.snapshot(t)))
        body = request.get_json(silent=True)
        expected = dict(
            authorize_openai=True,
            base=t.context.base.scope.sha,
            head=t.context.head.scope.sha,
            limits=t.limits.model_dump(),
        )
        capture_content = isinstance(body, dict) and body.get("authorize_trace_content") is True
        if capture_content and t.view.get("content_capture_available"):
            expected["authorize_trace_content"] = True
        uses_voyage = "voyage" in t.view["embedding_providers"]
        if uses_voyage:
            expected["authorize_voyage"] = True
        if (
            not isinstance(body, dict)
            or (uses_voyage and body.get("authorize_voyage") is not True)
            or body != expected
            or body.get("authorize_openai") is not True
        ):
            raise JobError(
                "Authorize this revision and the displayed limits first.", 400
            )
        if t.view["status"] == "prepared":
            if not (os.getenv("OPENAI_API_KEY") or "").strip():
                raise JobError("Configure OPENAI_API_KEY on the server first.", 503)
            fresh = current_context(repo, number)
            if fresh != t.context or fresh.prompt_text != t.context.prompt_text:
                raise JobError(
                    "The PR changed. Prepare a new review before approving it.", 409
                )
        else:
            authorize_read(t.context, token)
        return jsonify(report_view(jobs.start(t, token, user_ref, capture_content=capture_content))), 202

    return bp
