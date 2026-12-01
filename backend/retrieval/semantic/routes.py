from observability.tracing import Operation, operation, trace_reference
from flask import Blueprint, jsonify, request
from .provider import Config, ProviderError
from .service import Busy, ConsentError
from backend.retrieval.lexical.storage import Scope


def routes(service, authorize):
    bp = Blueprint("semantic", __name__)

    @bp.route("/api/repositories/<int:repo_id>/semantic", methods=["GET", "POST"])
    def semantic(repo_id):
        identity, sha, kb = authorize(repo_id)
        scope = Scope(
            repo_id,
            sha,
            request.args.get("strategy", kb.strategy),
            request.args.get("profile", kb.profile),
            request.args.get("selection", kb.context_key),
        )
        try:
            dims = request.args.get("dimensions")
            cfg = Config.load(request.args.get("model"), int(dims) if dims is not None else None)
            if request.method == "GET":
                return jsonify(service.status(scope, cfg))
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            action = body.get("action")
            with operation(
                Operation.SEM_REQUEST,
                user_ref=identity.get("user_ref"),
                repo_ref=trace_reference("repo", "github/" + kb.repository_name.casefold()),
            ):
                if action == "preview":
                    return jsonify(
                        service.preview(scope, cfg, body.get("kind", "index"), body.get("query"))
                    )
                if action in ("build", "refresh"):
                    service.build(
                        scope, cfg, body.get("plan"), body.get("authorize_" + cfg.provider), background=True
                    )
                    return jsonify(accepted=True), 202
                if action == "delete":
                    service.delete(scope, cfg)
                    return jsonify(deleted=True)
                if action in ("search", "evaluate"):
                    result = service.execute_queries(
                        scope,
                        cfg,
                        "query" if action == "search" else "evaluation",
                        body.get("query"),
                        body.get("k", 10),
                        body.get("plan"),
                        body.get("authorize_" + cfg.provider),
                    )
                    return jsonify(result)
                raise ValueError("Unknown semantic operation.")
        except ConsentError as exc:
            return jsonify(error=str(exc)), 403
        except Busy as exc:
            return jsonify(error=str(exc)), 409
        except ProviderError as exc:
            return jsonify(error=str(exc)), 502
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    return bp
