"""Local operator entry point. Uses the same service as the authorized Flask routes."""

import argparse
import json
import os
from backend.retrieval.local import local_scope

from dotenv import load_dotenv
from backend import PROJECT_ROOT
from backend.ingestion.service import Ingestion
from backend.knowledge.service import Knowledge
from observability.tracing import configure
from .service import LexicalService
from .source import KnowledgeSource
from .storage import CONFIGS


def main():
    parser = argparse.ArgumentParser(description="Manage a local Tortoise lexical snapshot")
    parser.add_argument(
        "action", choices=["build", "refresh", "rebuild", "delete", "status", "search", "evaluate"]
    )
    parser.add_argument("repo", type=int, help="Onboarded GitHub repository ID")
    parser.add_argument("--sha", help="Defaults to the locally synced commit")
    parser.add_argument("--strategy")
    parser.add_argument("--profile")
    parser.add_argument("--selection", help="Knowledge context selection key (or minimal)")
    parser.add_argument("--query", default="")
    parser.add_argument("--corpus", choices=[*CONFIGS, "compare"], default="D")
    parser.add_argument("--tokenizer", choices=["code", "standard"], default="code")
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--exact", action="store_true")
    args = parser.parse_args()
    load_dotenv(PROJECT_ROOT / ".env")
    configure()
    ingestion = Ingestion(PROJECT_ROOT / (os.getenv("TORTOISE_INGESTION_DIR") or "instance/knowledge"))
    kb = Knowledge(ingestion)
    kb.initialize()
    try:
        scope=local_scope(ingestion,args)
    except ValueError as exc:
        parser.error(str(exc))
    service = LexicalService(KnowledgeSource(kb), ingestion.root / "lexical")
    if args.action == "status":
        result = service.status(scope)
    elif args.action == "search":
        result = service.search(
            scope,
            args.query,
            configurations=["A", "B", "C", "D"] if args.corpus == "compare" else [args.corpus],
            tokenizer=args.tokenizer,
            k=args.top_k,
            exact=args.exact,
        )
    elif args.action == "evaluate":
        result = service.evaluate(scope, tokenizer=args.tokenizer, k=args.top_k)
    else:
        result = service.maintain(scope, args.action)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
