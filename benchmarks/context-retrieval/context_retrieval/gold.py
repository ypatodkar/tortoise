"""Map base-commit gold ranges onto the patched revision the candidates come from."""

import re
from dataclasses import dataclass

from .dataset import GoldSpan

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass(frozen=True)
class FileChange:
    new_path: str | None  # None when the patch deletes the file
    hunks: tuple  # (old_start, old_len, new_start, new_len)


def parse_changes(diff):
    """Parse `git diff -U0 -M` into {old_path: FileChange}."""
    changes, old, new, hunks, in_body = {}, None, None, [], False

    def flush():
        if old is not None:
            changes[old] = FileChange(new, tuple(hunks))

    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            flush()
            old = new = None
            hunks, in_body = [], False
            continue
        m = HUNK.match(line)
        if m:
            in_body = True
            a, b, c, d = m.groups()
            hunks.append((int(a), int(b or 1), int(c), int(d or 1)))
        elif not in_body:
            if line.startswith("rename from "):
                old = line[12:]
            elif line.startswith("rename to "):
                new = line[10:]
            elif line.startswith("--- a/"):
                old = line[6:].rstrip("\t")
            elif line.startswith("+++ b/"):
                new = line[6:].rstrip("\t")
    flush()
    return changes


def _map_line(line, hunks, last):
    """New position of an old line; replaced lines map to the edge of their replacement."""
    offset = 0
    for old_start, old_len, new_start, new_len in hunks:
        if old_len == 0:  # pure insertion after old_start
            if line <= old_start:
                break
            offset += new_len
        elif line < old_start:
            break
        elif line < old_start + old_len:
            if new_len == 0:
                # Deleted: collapse towards the inside of the span.
                return new_start if last else new_start + 1
            return new_start + new_len - 1 if last else new_start
        else:
            offset += new_len - old_len
    return line + offset


def map_span(span, changes, base_lines):
    """Return the span at the patched revision, or None if nothing of it survives."""
    start, end = span.start, min(span.end, base_lines)
    if start > end:
        return None
    change = changes.get(span.path)
    if change is None:
        return GoldSpan(span.path, start, end)
    if change.new_path is None:
        return None
    a, b = _map_line(start, change.hunks, False), _map_line(end, change.hunks, True)
    return GoldSpan(change.new_path, a, b) if a <= b else None


def _tokens(text):
    return "".join(re.sub(r"^\s*\d+(?:\t|$)", "", line) for line in text.split("\n")).split()


def content_matches(span, base_text):
    """Whether the annotation's copy of the code agrees with the base revision."""
    actual = "\n".join(base_text.split("\n")[span.start - 1 : span.end])
    return "".join(_tokens(actual)) == "".join(_tokens(span.content))
