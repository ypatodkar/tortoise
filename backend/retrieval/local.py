"""Resolve an operator-selected knowledge snapshot from the local catalog."""

from dataclasses import replace
from backend.knowledge.enrichment import Settings
from .lexical.storage import Scope


def local_scope(ingestion, args):
    repo = ingestion.catalog.get(args.repo)
    if not repo:
        raise ValueError("Unknown local repository.")
    sha = args.sha or repo["commit_sha"]
    cfg = replace(Settings.load(args.repo), repository_name=repo["name"])
    if getattr(args, "mode", None):
        cfg = replace(cfg, mode=args.mode)
    if getattr(args, "context", None):
        cfg = replace(cfg, context_mode=args.context)
    strategy = args.strategy or cfg.strategy
    selection = args.selection
    if selection is None and cfg.context_mode == "additional":
        with ingestion.catalog.connection() as db:
            selections = db.execute(
                """SELECT DISTINCT x.selection FROM kb_contexts x JOIN kb_chunks c
                ON c.id=x.chunk_id JOIN kb_files f USING(file_key) WHERE repo=? AND sha=? AND strategy=?""",
                (args.repo, sha, strategy),
            ).fetchall()
        if len(selections) > 1:
            raise ValueError(
                "Multiple enrichment selections exist. Supply --selection from the playground status API."
            )
        selection = selections[0][0] if selections else cfg.context_key
    return Scope(args.repo, sha, strategy, args.profile or cfg.profile, selection or cfg.context_key)
