"""The model can choose a revision role, never a repository, SHA, credential or budget."""

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Text = Annotated[str, Field(min_length=1, max_length=512)]
Limit = Annotated[int, Field(ge=1, le=10)]
SymbolID = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SnapshotArgs(Arguments):
    revision: Literal["base", "head"] = Field(
        default="head", description="Pinned PR revision to inspect."
    )


class Search(SnapshotArgs):
    query: Text
    limit: Limit = 5

    @field_validator("query")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Blank query")
        return value.strip()


class Lexical(Search):
    exact: bool = Field(default=False, description="Match a complete identifier, qualified component or punctuation-bearing literal containing a word.")


class Relational(SnapshotArgs):
    operation: Literal[
        "find_symbol",
        "get_definition",
        "get_callers",
        "get_callees",
        "find_references",
        "get_imports",
        "get_importers",
        "get_dependencies",
        "get_dependents",
        "get_related_context",
    ]
    query: Text | None = Field(
        default=None, description="Symbol name or file path for find_symbol only."
    )
    symbol_id: SymbolID | None = Field(
        default=None, description="ID returned by find_symbol in the same revision."
    )
    depth: int = Field(default=1, ge=1, le=5, description="Maximum graph hops in a traversal.")
    limit: Limit = 5

    @model_validator(mode="after")
    def valid_target(self):
        if self.operation == "find_symbol":
            if not self.query or not self.query.strip() or self.symbol_id is not None:
                raise ValueError("find_symbol requires a nonblank query only")
        elif self.symbol_id is None or self.query is not None:
            raise ValueError("Select a symbol ID only")
        if self.operation in ("find_symbol", "get_definition") and self.depth != 1:
            raise ValueError("Depth applies to traversal only")
        return self


class FileRead(SnapshotArgs):
    path: str = Field(
        min_length=1, max_length=1024, description="Exact tracked path relative to the repository root."
    )
    start_line: int = Field(default=1, ge=1, le=2_000_001, description="First line, numbered from 1.")
    line_count: int = Field(default=40, ge=1, le=80)

    @field_validator("path")
    @classmethod
    def relative_path(cls, value):
        parts = value.split("/")
        if (
            len(parts) > 40
            or any(p in ("", ".", "..") or p.lower() == ".git" for p in parts)
            or "\\" in value
            or ":" in parts[0]
            or any(ord(c) < 32 for c in value)
        ):
            raise ValueError("Invalid repository-relative path")
        return value


class Diff(Arguments):
    file_index: int = Field(
        default=0, ge=0, lt=300, description="Zero-based file index from the previous response."
    )
    line_offset: int = Field(
        default=0,
        ge=0,
        le=2_000_000,
        description="Zero-based patch line cursor; use next from the previous page.",
    )


class Directory(SnapshotArgs):
    directory: str = Field(default="", max_length=1024, description="Repository-relative directory. Empty lists the root.")
    offset: int = Field(default=0, ge=0, le=100000)

    @field_validator("directory")
    @classmethod
    def relative_directory(cls, value):
        return FileRead.relative_path(value) if value else ""
