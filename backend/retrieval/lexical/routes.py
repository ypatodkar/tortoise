from dataclasses import asdict

from flask import Blueprint, jsonify, request

from observability.tracing import trace_reference
from .service import Busy, NotReady
from .storage import Scope


def routes(service, authorize):
    bp = Blueprint("lexical", __name__)

    @bp.route("/api/repositories/<int:repo_id>/lexical", methods=["GET", "POST"])
    def lexical(repo_id):
        # Every endpoint, including search and benchmarks, enforces the same live commit grant.
        identity, sha, cfg = authorize(repo_id)
        scope = Scope(
            repo_id,
            sha,
            request.args.get("strategy", cfg.strategy),
            request.args.get("profile", cfg.profile),
            request.args.get("selection", cfg.context_key),
        )
        try:
            if request.method == "GET":
                if request.args.get("view") == "benchmarks":
                    return jsonify(benchmarks=service.benchmarks(scope))
                return jsonify(scope=asdict(scope), **service.status(scope))
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            action = body.get("action")
            refs = dict(
                user_ref=identity.get("user_ref"),
                repo_ref=trace_reference("repo", "github/" + cfg.repository_name.casefold()),
            )
            if action in ("build", "rebuild", "refresh", "delete"):
                service.maintain(scope, action, background=True, **refs)
                return jsonify(accepted=True), 202
            if action == "search":
                return jsonify(
                    runs=service.search(
                        scope,
                        body.get("query"),
                        configurations=body.get("configurations", ["D"]),
                        tokenizer=body.get("tokenizer", "code"),
                        k=body.get("k", 10),
                        weights=body.get("weights"),
                        exact=body.get("exact", False),
                        **refs,
                    )
                )
            if action == "save_benchmark":
                service.save_benchmark(scope, body.get("query"), body.get("targets"))
                return jsonify(saved=True)
            if action == "evaluate":
                return jsonify(
                    metrics=service.evaluate(
                        scope,
                        tokenizer=body.get("tokenizer", "code"),
                        k=body.get("k", 10),
                        weights=body.get("weights"),
                        **refs,
                    )
                )
            raise ValueError("Unknown lexical operation.")
        except (Busy, NotReady) as exc:
            return jsonify(error=str(exc)), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    return bp
