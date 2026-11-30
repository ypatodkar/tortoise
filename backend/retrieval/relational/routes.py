from flask import Blueprint, jsonify, request
from backend.retrieval.lexical.storage import Scope
from observability.tracing import Operation, operation, trace_reference
from .service import Busy


def routes(service, authorize):
    bp = Blueprint("relational", __name__)

    @bp.route("/api/repositories/<int:repo_id>/relational", methods=["GET", "POST"])
    def relational(repo_id):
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
                return jsonify(service.status(scope))
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            with operation(
                Operation.REL_REQUEST,
                user_ref=identity.get("user_ref"),
                repo_ref=trace_reference("repo", "github/" + cfg.repository_name.casefold()),
            ):
                action = body.get("action")
                if action in ("build", "refresh", "delete"):
                    service.maintain(scope, action, background=True)
                    return jsonify(accepted=True), 202
                return jsonify(service.execute(scope, action, body))
        except Busy as exc:
            return jsonify(error=str(exc)), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    return bp
