"""Local operator entry point. Paid operations require an explicit reviewed plan."""

import argparse
import json
import os
from dotenv import load_dotenv
from backend import PROJECT_ROOT
from backend.ingestion.service import Ingestion
from backend.knowledge.service import Knowledge
from backend.retrieval.local import local_scope
from backend.retrieval.lexical.service import LexicalService
from backend.retrieval.lexical.source import KnowledgeSource
from observability.tracing import configure
from .service import SemanticService
from .provider import Config
from .budget import Budget


def main():
    p = argparse.ArgumentParser(description="Manage a local Tortoise semantic index")
    p.add_argument(
        "action", choices=["status", "preview", "build", "refresh", "delete", "search", "evaluate"]
    )
    p.add_argument("repo", type=int)
    for arg in ("sha", "strategy", "profile", "selection", "model", "query", "plan"):
        p.add_argument("--" + arg)
    p.add_argument("--mode", choices=["individual", "grouped"])
    p.add_argument("--context", choices=["minimal", "additional"])
    p.add_argument("--kind", choices=["index", "query", "evaluation"], default="index")
    p.add_argument("--dimensions", type=int)
    p.add_argument("--top-k", type=int, default=10)
    p.add_argument("--authorize-openai", action="store_true")
    p.add_argument("--authorize-voyage", action="store_true")
    args = p.parse_args()
    load_dotenv(PROJECT_ROOT / ".env")
    configure()
    ing = Ingestion(PROJECT_ROOT / (os.getenv("TORTOISE_INGESTION_DIR") or "instance/knowledge"))
    kb = Knowledge(ing)
    kb.initialize()
    source = KnowledgeSource(kb)
    service = SemanticService(
        source, ing.root / "semantic", Budget(kb), LexicalService(source, ing.root / "lexical")
    )
    try:
        scope = local_scope(ing, args)
        cfg = Config.load(args.model, args.dimensions)
        authorized = getattr(args, "authorize_" + cfg.provider)
        if args.action == "status":
            result = service.status(scope, cfg)
        elif args.action == "preview":
            result = service.preview(scope, cfg, args.kind, args.query)
        elif args.action == "delete":
            result = service.delete(scope, cfg)
        elif args.action in ("build", "refresh"):
            result = service.build(scope, cfg, args.plan, authorized)
        else:
            result = service.execute_queries(
                scope,
                cfg,
                "query" if args.action == "search" else "evaluation",
                args.query,
                args.top_k,
                args.plan,
                authorized,
            )
    except (ValueError, RuntimeError) as exc:
        p.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
