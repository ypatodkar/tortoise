"""Bind an authorized GitHub PR to its two immutable retrieval scopes."""

from dataclasses import replace
from backend.knowledge.enrichment import Settings
from backend.retrieval.lexical.storage import Scope
from .context import ReviewContext, Revision, object_id
from .source import ReviewSource
from .tools import ReviewTools


def bind_pull_request(
    repo_id,
    number,
    *,
    get_repository,
    github_get,
    knowledge,
    lexical,
    semantic,
    relational,
    approved_embedding_plans=(),
    discover_publications=False,
):
    """Callbacks use the caller's GitHub credentials. Only the returned dispatcher is model-facing."""
    if any(type(i) is not int or not 0 < i < 2**63 for i in (repo_id, number)):
        raise ValueError("Invalid review target.")
    repo = get_repository(repo_id)
    pr = github_get(f"/repos/{repo.name}/pulls/{number}")
    if (
        pr.get("number") != number
        or (pr["base"].get("repo") or {}).get("id") != repo_id
        or repo.id != repo_id
    ):
        raise ValueError("PR does not belong to the requested repository.")

    def revision(side):
        rid = (side.get("repo") or {}).get("id")
        if type(rid) is not int or not 0 < rid < 2**63:
            raise ValueError("The PR revision repository is unavailable.")
        remote = repo if rid == repo_id else get_repository(rid)
        if remote.id != rid:
            raise ValueError("Unexpected repository.")
        sha = object_id(side["sha"])
        # This contents-permission check is also required before serving local indexed data.
        commit = github_get(f"/repos/{remote.name}/git/commits/{sha}")
        if commit.get("sha") != sha:
            raise ValueError("Unexpected commit.")
        settings = replace(
            Settings.load(rid), repository_name=remote.name, project_description=remote.description
        )
        rev = Revision(
            Scope(rid, sha, settings.strategy, settings.profile, settings.context_key),
            remote.name,
            commit["tree"]["sha"],
        )

        if discover_publications:
            from .publications import resolve
            return resolve(rev, lexical, semantic, relational, knowledge)
        return rev

    context = ReviewContext(
        number, revision(pr["base"]), revision(pr["head"]), frozenset(approved_embedding_plans),
        title=(pr.get("title") or "")[:512], description=(pr.get("body") or "")[:8000],
        changed_files=pr.get("changed_files"),
        author_login=(pr.get("user") or {}).get("login") or "",
    )
    return ReviewTools(
        context, lexical, semantic, relational, ReviewSource(context, knowledge, github_get)
    )
