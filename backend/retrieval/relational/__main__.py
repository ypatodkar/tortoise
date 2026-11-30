"""Local operator interface for inspecting and testing a snapshot graph."""

import argparse
import json
import os
from dotenv import load_dotenv
from backend import PROJECT_ROOT
from backend.ingestion.service import Ingestion
from backend.knowledge.service import Knowledge
from backend.retrieval.local import local_scope
from observability.tracing import configure
from .indexer import KnowledgeFiles
from .service import RelationalService


def main():
    p = argparse.ArgumentParser(description="Tortoise relational retrieval")
    p.add_argument(
        "action",
        choices=[
            "build",
            "refresh",
            "status",
            "delete",
            "query",
            "judgments",
            "save_judgment",
            "evaluate",
        ],
    )
    p.add_argument("repo", type=int)
    for k in ("sha", "profile", "selection", "strategy"):
        p.add_argument("--" + k)
    p.add_argument(
        "--body",
        default="{}",
        help="JSON object containing operation and query options or a labeled case",
    )
    args = p.parse_args()
    load_dotenv(PROJECT_ROOT / ".env")
    configure()
    ing = Ingestion(PROJECT_ROOT / (os.getenv("TORTOISE_INGESTION_DIR") or "instance/knowledge"))
    kb = Knowledge(ing)
    kb.initialize()
    s = RelationalService(KnowledgeFiles(kb), ing.root / "relational")
    try:
        scope = local_scope(ing, args)
        if args.action == "status":
            result = s.status(scope)
        elif args.action in ("build", "refresh", "delete"):
            result = s.maintain(scope, args.action)
        else:
            body = json.loads(args.body)
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            result = s.execute(scope, args.action, body)
    except ValueError as exc:
        p.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
