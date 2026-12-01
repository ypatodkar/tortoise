"""Server-owned authorization boundary. Bind only scopes derived from an authorized PR."""

import re
from dataclasses import dataclass
from backend.retrieval.lexical.storage import Scope


def object_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", value):
        raise ValueError("Invalid Git object ID.")
    return value


@dataclass(frozen=True)
class Revision:
    scope: Scope
    name: str
    tree: str
    publications: tuple[tuple[str, Scope], ...] | None = None

    embedding: tuple[str, int, str] | None = None

    def __post_init__(self):
        object_id(self.scope.sha)
        object_id(self.tree)
        if type(self.scope.repo) is not int or not 0 < self.scope.repo < 2**63:
            raise ValueError("Invalid repository identity.")
        if not re.fullmatch(r"[\w-]+/[\w.-]+", self.name, re.ASCII) or self.name.split("/")[1] in (
            ".",
            "..",
        ):
            raise ValueError("Invalid repository name.")

    def identity(self):
        return {"repository_id": self.scope.repo, "commit_sha": self.scope.sha}


@dataclass(frozen=True)
class ReviewContext:
    pr_number: int
    base: Revision
    head: Revision
    approved_embedding_plans: frozenset[str] = frozenset()

    title: str = ""
    description: str = ""
    changed_files: int | None = None

    def __post_init__(self):
        if type(self.pr_number) is not int or self.pr_number < 1:
            raise ValueError("Invalid PR number.")
        object.__setattr__(self, "approved_embedding_plans", frozenset(self.approved_embedding_plans))

    def revision(self, role):
        return {"base": self.base, "head": self.head}[role]
