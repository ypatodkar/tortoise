"""Resolve read-only publications after GitHub authorizes an exact repository and commit."""

from dataclasses import asdict, replace
import json

from backend.retrieval.lexical.storage import Scope, connection
from backend.retrieval.semantic.provider import Config


def identities(path, table, selector, scope):
    if not path.is_file():
        return []
    with connection(path, readonly=True) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            return []
        rows = db.execute(
            f"SELECT identity FROM {table} WHERE json_extract(identity,?)=? AND json_extract(identity,?)=? ORDER BY rowid DESC",
            (selector + ".repo", scope.repo, selector + ".sha", scope.sha),
        )
        return [json.loads(row[0]) for row in rows]


def resolve(revision, lexical, semantic, relational, knowledge):
    requested = revision.scope
    selection = {}
    candidates = {requested}

    def choose(name, scopes):
        matches = [
            s for s in scopes if (s.repo, s.sha) == (requested.repo, requested.sha)
        ]
        if matches:
            selection[name] = max(
                matches,
                key=lambda s: (
                    s == requested,
                    s.strategy == requested.strategy,
                    s.selection == requested.selection,
                    s.profile == requested.profile,
                    s.key,
                ),
            )
        candidates.update(matches)

    rel = identities(
        relational.storage.root / f"{requested.repo}.sqlite3",
        "publications",
        "$",
        requested,
    )
    choose("relational_search", [Scope(**item) for item in rel])
    sem = identities(
        semantic.storage.root / f"{requested.repo}.sqlite3",
        "snapshots",
        "$[0]",
        requested,
    )
    configured = Config.load()
    supported = []
    for identity, stored in sem:
        model, dimensions, version = stored
        try:
            cfg = Config.load(model, dimensions)
        except ValueError:
            continue
        if cfg.identity[-1] == version:
            supported.append((Scope(**identity), cfg.identity))
    preferred = [scope for scope, embedding in supported if embedding == configured.identity]
    choose("semantic_search", preferred or [scope for scope, _ in supported])
    embeddings = [
        identity
        for scope, identity in supported
        if scope == selection.get("semantic_search")
    ]
    embedding = (
        max(embeddings, key=lambda e: (e == configured.identity, e))
        if embeddings
        else None
    )
    candidates.update(Scope(**scope) for scope, _ in sem)
    lexical_ids = identities(
        lexical.storage.control, "published_scopes", "$", requested
    )
    candidates.update(Scope(**item) for item in lexical_ids)
    # Older FTS publications have only a scope hash. Reconstruct candidates from
    # actual enrichment records, and require the corresponding FTS publication.
    knowledge.initialize()
    with knowledge.db.catalog.connection() as db:
        rows = db.execute(
            """SELECT DISTINCT f.strategy,m.profile,m.selection FROM kb_files f
            JOIN kb_chunks c USING(file_key) JOIN kb_attempts a ON a.chunk_id=c.id
            JOIN kb_request_metrics m ON m.attempt=a.id WHERE f.repo=? AND f.sha=?""",
            (requested.repo, requested.sha),
        )
        candidates.update(Scope(requested.repo, requested.sha, *row) for row in rows)
    choose(
        "lexical_search",
        [s for s in candidates if lexical.storage.publication(s) is not None],
    )
    return replace(
        revision, publications=tuple(sorted(selection.items())), embedding=embedding
    )


def readiness(ctx):
    return {
        role: {
            name: asdict(scope)
            | (
                {"embedding": ctx.revision(role).embedding}
                if name == "semantic_search"
                else {}
            )
            for name, scope in (ctx.revision(role).publications or ())
        }
        for role in ("base", "head")
    }
