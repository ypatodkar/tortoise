"""Read cataloged Git blobs first and fall back to authenticated, commit-pinned GitHub data."""

import base64
import re
from functools import cached_property
from .context import object_id

MAX_FILE_BYTES = 2_000_000


class ToolError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.error = dict(code=code, message=message, **details)


class ReviewSource:
    def __init__(self, context, knowledge, github_get):
        self.context, self.kb, self.get = context, knowledge, github_get

    def chunks(self, rev, path, lines):
        self.kb.initialize()
        s = rev.scope
        # A patch window may cross hunks that are thousands of lines apart.
        ranges = []
        for line in sorted(set(lines)):
            if ranges and line == ranges[-1][1] + 1:
                ranges[-1][1] = line
            else:
                ranges.append([line, line])
        overlap = " OR ".join("(c.end_line>=? AND c.start_line<=?)" for _ in ranges)
        with self.kb.db.catalog.connection() as db:
            rows = db.execute(
                f"""SELECT c.id FROM kb_files f JOIN kb_chunks c USING(file_key)
                WHERE f.repo=? AND f.sha=? AND f.strategy=? AND f.path=?
                  AND ({overlap}) ORDER BY c.start_line,c.id LIMIT 17""",
                (s.repo, s.sha, s.strategy, path, *(v for pair in ranges for v in pair)),
            ).fetchall()
        return dict(chunk_ids=[r[0] for r in rows[:16]], chunk_ids_truncated=len(rows) > 16)

    def directory(self, rev, directory, offset):
        # Walk exact tree entries from the authorized commit, including for fork heads.
        tree = rev.tree
        root = f"/repos/{rev.name}/git/trees/"
        for part in [*(directory.split("/") if directory else ()), None]:
            data = self.get(root + tree)
            if data["sha"] != tree:
                raise ValueError("Unexpected tree")
            if part is None:
                break
            entry = next((e for e in data["tree"] if e["path"] == part and e["type"] == "tree"), None)
            if not entry:
                raise ToolError("directory_unavailable", "Directory is absent or unavailable at this revision.")
            tree = object_id(entry["sha"])
        entries = sorted((e for e in data["tree"] if e["mode"] in ("040000","100644","100755")),
                         key=lambda e:e["path"])
        prefix = directory + "/" if directory else ""
        return [dict(path=prefix+e["path"],kind="directory" if e["type"]=="tree" else "file")
                for e in entries[offset:offset+20]],len(entries),bool(data.get("truncated"))

    def read(self, rev, path):
        self.kb.initialize()
        with self.kb.db.catalog.connection() as db:
            row = db.execute(
                """SELECT kind,size_bytes,blob_hash FROM repository_files
                WHERE repository_id=? AND commit_sha=? AND path=?""",
                (rev.scope.repo, rev.scope.sha, path),
            ).fetchone()
        if row:
            kind, size, oid = row
            self._check_file(kind == "file", size)
            return self.kb.blob(rev.scope.repo, object_id(oid))
        # A PR head or fork need not have a local structural index. Walk immutable trees
        # by exact entry name; symlinks, submodules and pathspec expansion are never followed.
        root = f"/repos/{rev.name}/git"
        tree = rev.tree
        parts = path.split("/")
        for index, part in enumerate(parts):
            data = self.get(f"{root}/trees/{tree}")
            if data["sha"] != tree:
                raise ValueError("Unexpected tree")
            entry = next((e for e in data["tree"] if e["path"] == part), None)
            if not entry:
                if data.get("truncated"):
                    raise ToolError("source_unavailable", "GitHub returned an incomplete tree.")
                raise ToolError("file_not_found", "File is absent at the selected revision.")
            oid = object_id(entry["sha"])
            if index == len(parts) - 1:
                self._check_file(
                    entry["mode"] in ("100644", "100755") and entry["type"] == "blob", entry.get("size")
                )
                blob = self.get(f"{root}/blobs/{oid}")
                if blob["sha"] != oid or blob["encoding"] != "base64":
                    raise ValueError("Unexpected blob")
                raw = base64.b64decode("".join(blob["content"].split()), validate=True)
                if len(raw) != entry["size"]:
                    raise ValueError("Incomplete blob")
                return raw
            if entry["type"] != "tree":
                raise ToolError("file_not_found", "Path does not lead to a tracked file.")
            tree = oid

    @staticmethod
    def _check_file(regular, size):
        if not regular:
            raise ToolError("unsupported_file", "Only regular text files can be read.")
        if type(size) is not int or not 0 <= size <= MAX_FILE_BYTES:
            raise ToolError("file_too_large", "File exceeds the 2 MB read limit.")

    @cached_property
    def comparison(self):
        a, b = self.context.base, self.context.head
        base, head = a.scope.sha, b.scope.sha
        if a.scope.repo != b.scope.repo:
            base = a.name.split("/")[0] + ":" + base
            head = b.name.split("/")[0] + ":" + head
        result = self.get(f"/repos/{a.name}/compare/{base}...{head}", params={"page": 1, "per_page": 1})
        if result["base_commit"]["sha"] != a.scope.sha:
            raise ValueError("Unexpected comparison base")
        return object_id(result["merge_base_commit"]["sha"]), result["files"]


HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def patch_lines(patch):
    old = new = None
    for line in patch.split("\n") if patch else ():
        header = HUNK.match(line)
        if header:
            old, new = map(int, header.groups())
        left = old if not header and line.startswith((" ", "-")) else None
        right = new if not header and line.startswith((" ", "+")) else None
        yield dict(text=line, old_line=left, new_line=right)
        if left is not None:
            old += 1
        if right is not None:
            new += 1
