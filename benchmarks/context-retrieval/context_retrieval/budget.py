"""Diff-relative context budgets and splitting of large changes into review units.

Pure functions over a unified diff, so the policy can be reused outside the benchmark.
"""

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

MIN_RATIO = 1.0
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
IDENTIFIER = re.compile(r"[A-Za-z_]\w{2,}")
TEST_AFFIX = re.compile(r"^(test|spec)[_-]|[._-]?(tests?|spec)$", re.I)
# Token counts of parts do not add up exactly, and a divided hunk gains context lines.
MARGINS = (0.95, 0.85, 0.7, 0.5)


class CannotSplit(ValueError):
    pass


@dataclass(frozen=True)
class Allocation:
    """Context tokens for one unit. The diff itself is never charged to this budget."""

    ratio: float
    target: int  # ratio x changed-code tokens
    tokens: int  # target, or less when the model window is the tighter limit

    @property
    def limited(self):
        return self.tokens < self.target


def allocate(ratio, changed_tokens, diff_tokens, window, reserve):
    if ratio < MIN_RATIO:
        raise ValueError(f"Context-to-diff ratio must be at least {MIN_RATIO:g}:1")
    target = math.ceil(ratio * changed_tokens)
    return Allocation(ratio, target, max(0, min(target, window - reserve - diff_tokens)))


def fits(changed_tokens, diff_tokens, window, reserve):
    """Whether the diff and its minimum 1:1 context fit in one request."""
    return diff_tokens + math.ceil(MIN_RATIO * changed_tokens) + reserve <= window


@dataclass(frozen=True)
class Piece:
    """Consecutive diff rows of one file, with 0-based positions in both revisions."""

    old_path: str | None
    new_path: str | None
    index: int  # position within the file; -1 for changes without text, such as binaries
    old_start: int = 0
    old_len: int = 0
    new_start: int = 0
    new_len: int = 0
    rows: tuple = field(default=(), repr=False)
    heading: str = field(default="", repr=False)  # the @@ line
    file_heading: str = field(default="", repr=False)  # everything before the first hunk

    @property
    def path(self):
        return self.new_path or self.old_path

    @property
    def changed(self):
        return "\n".join(r[1:] for r in self.rows if r[0] in "+-")


def _piece(old, new, index, old_start, new_start, rows, heading, file_heading):
    return Piece(old, new, index, old_start, sum(r[0] in " -" for r in rows),
                 new_start, sum(r[0] in " +" for r in rows), tuple(rows), heading, file_heading)


def parse_pieces(diff):
    """One piece per hunk of `git diff -M`, or one per file that has no text hunks."""
    pieces, lines, i = [], diff.split("\n"), 0
    while i < len(lines):
        if not lines[i].startswith("diff --git "):
            i += 1
            continue
        header, first = lines[i], i
        file_heading = None
        old = new = None
        named_old = named_new = False
        i += 1
        start = len(pieces)
        while i < len(lines) and not lines[i].startswith("diff --git "):
            line = lines[i]
            m = HUNK.match(line)
            if m:
                file_heading = file_heading or "\n".join(lines[first:i])
                a, b, c, d = int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1)
                rows, seen_old, seen_new = [], 0, 0
                heading = line
                i += 1
                while seen_old < b or seen_new < d:
                    row = lines[i] or " "
                    if row[0] != "\\":
                        rows.append(row)
                        seen_old += row[0] in " -"
                        seen_new += row[0] in " +"
                    i += 1
                # With length zero Git names the line before the position.
                pieces.append(_piece(old, new, len(pieces) - start, a - (b > 0), c - (d > 0), rows, heading, file_heading))
                continue
            if line.startswith(("--- ", "rename from ")):
                named_old, value = True, line.split(" ", 2 if line.startswith("rename") else 1)[-1].rstrip("\t")
                old = None if value == "/dev/null" else value.removeprefix("a/") if line[0] == "-" else value
            elif line.startswith(("+++ ", "rename to ")):
                named_new, value = True, line.split(" ", 2 if line.startswith("rename") else 1)[-1].rstrip("\t")
                new = None if value == "/dev/null" else value.removeprefix("b/") if line[0] == "+" else value
            elif line.startswith("new file mode"):
                named_old = True
            elif line.startswith("deleted file mode"):
                named_new = True
            i += 1
        if len(pieces) == start:
            # Binary, mode-only, empty and pure-rename changes. Both header names are equal unless renamed.
            body = header[len("diff --git ") :]
            name = body[2 : (len(body) - 1) // 2]
            old = old if named_old else name
            new = new if named_new else name
            pieces.append(Piece(old, new, -1, file_heading="\n".join(lines[first:i])))
    return pieces


@dataclass(frozen=True)
class Unit:
    pieces: tuple

    @property
    def paths(self):
        return tuple(sorted({p.path for p in self.pieces}))


def _divide(piece, capacity, cost):
    """Cut an oversized hunk between rows; every row stays in exactly one part."""
    parts, rows, old, new = [], [], piece.old_start, piece.new_start
    used = 0
    for row in piece.rows:
        size = cost([row])
        if size > capacity:
            raise CannotSplit(f"One changed line of {piece.path} needs {size} tokens; {capacity} are available")
        if rows and used + size > capacity:
            parts.append((old, new, rows))
            old += sum(r[0] in " -" for r in rows)
            new += sum(r[0] in " +" for r in rows)
            rows, used = [], 0
        rows.append(row)
        used += size
    parts.append((old, new, rows))
    return [_piece(piece.old_path, piece.new_path, piece.index, o, n, r, piece.heading, piece.file_heading)
            for o, n, r in parts]


def _affinity(files):
    """Pairwise relatedness: shared rare identifiers, a test and its subject, nearby folders."""
    words = {p: set(IDENTIFIER.findall("\n".join(x.changed for x in ps))) for p, ps in files.items()}
    frequency = Counter(w for ws in words.values() for w in ws)
    norm = {p: sum(1 / frequency[w] for w in ws) or 1 for p, ws in words.items()}
    subject = {p: TEST_AFFIX.sub("", p.rsplit("/", 1)[-1].split(".")[0]).lower() for p in files}
    paths = sorted(files)
    for i, a in enumerate(paths):
        for b in paths[i + 1 :]:
            shared = sum(1 / frequency[w] for w in words[a] & words[b]) / min(norm[a], norm[b])
            pair = bool(subject[a]) and subject[a] == subject[b]
            fa, fb = a.split("/")[:-1], b.split("/")[:-1]
            common = next((n for n, (x, y) in enumerate(zip(fa, fb)) if x != y), min(len(fa), len(fb)))
            folder = common / max(len(fa), len(fb), 1) if fa or fb else 1.0
            yield shared + pair + 0.25 * folder, a, b


def split(diff, window, reserve, count, margin=MARGINS[0]):
    """Group a change into units that each fit with 1:1 context. One unit if it already fits.

    Files are joined most-related first while they fit; a file is divided between hunks, and
    a hunk between lines, only when it cannot fit alone.
    """
    pieces = parse_pieces(diff)
    if fits(count("\n".join(p.changed for p in pieces)), count(diff), window, reserve):
        return [Unit(tuple(pieces))]
    capacity = int((window - reserve) * margin)

    def cost(rows):
        # The rows as shown, plus minimum context for the changed ones.
        return count("\n".join(rows)) + 1 + math.ceil(MIN_RATIO * count("\n".join(r[1:] for r in rows if r[0] in "+-")))

    files = defaultdict(list)
    for p in pieces:
        files[p.path].append(p)
    header = lambda path: count(files[path][0].file_heading) + 1
    full = lambda p: cost(p.rows) + count(p.heading) + 1
    groups, size = {}, {}  # group id -> [pieces]
    whole = {}
    for path, ps in files.items():
        room = capacity - header(path)
        total = sum(map(full, ps))
        if total <= room:
            groups[path], size[path], whole[path] = ps, total + header(path), path
            continue
        part, used, n = [], 0, 0
        for p in (q for x in ps for q in (_divide(x, room - count(x.heading) - 1, cost) if full(x) > room else [x])):
            c = full(p)
            if part and used + c > room:
                groups[path, n], size[path, n] = part, used + header(path)
                part, used, n = [], 0, n + 1
            part.append(p)
            used += c
        groups[path, n], size[path, n] = part, used + header(path)
        whole[path] = path, n  # the last, smallest part can still take related files

    def find(path):
        g = whole[path]
        while g not in groups:
            g = parent[g]
        return g

    parent = {}
    for _, a, b in sorted(_affinity(files), key=lambda x: (-x[0], x[1], x[2])):
        ga, gb = find(a), find(b)
        if ga != gb and size[ga] + size[gb] <= capacity:
            groups[ga] = groups[ga] + groups.pop(gb)
            size[ga] += size.pop(gb)
            parent[gb] = ga
    return [Unit(tuple(g)) for g in groups.values()]


def revert(pieces, old, new):
    """One file's content with `pieces` undone and every other change kept, as bytes."""
    split_lines = lambda data: re.findall(rb"[^\n]*\n|[^\n]+$", data)
    before, after, out, at = split_lines(old), split_lines(new), [], 0
    for p in sorted(pieces, key=lambda p: (p.new_start, p.old_start)):
        out += after[at : p.new_start] + before[p.old_start : p.old_start + p.old_len]
        at = p.new_start + p.new_len
    out += after[at:]
    return b"".join(x if x.endswith(b"\n") or i == len(out) - 1 else x + b"\n" for i, x in enumerate(out))
