"""Aider repo-map as an independent retrieval system, run once per change while its checkout exists.

Two outputs are kept. The ranking (Aider's definitions, best first) is mapped onto the shared
candidates, so Aider is packed and judged exactly like every other strategy. The native maps (the
files Aider's own map shows at each budget) are judged only on diffctx's file metrics, because a
map shows signatures rather than whole fragments.
"""

import json
import os
import re
import subprocess
from pathlib import Path

from .repos import GIT_ENV

HELPER = Path(__file__).with_name("aider_helper.py")

# diffctx's fair-input rules (benchmarks/baselines/_idents.py at paper-v2).
TOKEN = re.compile(r"[A-Za-z_$][\w$]*")
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
META = ("diff ", "index ", "--- ", "+++ ", "@@", "\\ No newline")
KEYWORDS = frozenset("""if else elif for while do return break continue pass def function func fn lambda class struct
enum interface trait impl import from package use using include require module public private protected internal static
const let var final auto true false null none nil void new this self super int str bool char byte long short float
double try catch except finally throw throws raise in is as with yield async await""".split())
BINARY = frozenset(""".png .jpg .jpeg .gif .webp .bmp .ico .tif .tiff .svg .pdf .zip .tar .gz .tgz .bz2 .xz .7z .rar
.mp3 .mp4 .wav .ogg .webm .mov .avi .woff .woff2 .ttf .otf .eot .so .dylib .dll .exe .o .a .lib .pyc .pyo .class .jar
.war .bin .dat .keystore .p12 .pem .key""".split())
SKIP_DIRS = {".git", "node_modules", "vendor", "target", "build", "dist", ".venv", "venv", "__pycache__"}
DIFF_PATHS = ("--- a/", "+++ b/", "diff --git a/", "rename from ", "rename to ")


class AiderError(RuntimeError):
    pass


def identifiers(diff):
    out = set()

    def emit(tok):
        if len(tok) < 3 or tok.isdigit() or tok.lower() in KEYWORDS:
            return
        out.add(tok.lower())
        for part in CAMEL.split(tok) + tok.split("_"):
            if len(part) >= 3 and part.lower() not in KEYWORDS:
                out.add(part.lower())

    for raw in diff.splitlines():
        if raw.startswith(META):
            continue
        for tok in TOKEN.findall(raw[1:] if raw[:1] in "+- " else raw):
            emit(tok)
    return out


def diff_paths(diff):
    out = set()
    for line in diff.splitlines():
        for prefix in DIFF_PATHS:
            if line.startswith(prefix):
                tail = line[len(prefix):].strip()
                if prefix == "diff --git a/":
                    if " b/" in tail:
                        out.update(x.strip() for x in tail.split(" b/", 1))
                elif tail and tail != "/dev/null":
                    out.add(tail)
    return out


def repository_files(root):
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            full = Path(base) / name
            try:
                if full.suffix.lower() in BINARY or not full.is_file() or full.stat().st_size > 200_000:
                    continue
            except OSError:
                continue
            out.append(str(full))
    return out


def run(tree, diff, budgets, version, timeout):
    """{"ranked": [[path, line]], "maps": {budget: [path]}, "ms": float, "map_ms": {...}}."""
    request = {"repo_root": str(tree), "other_files": repository_files(tree),
               "mentioned_fnames": sorted(diff_paths(diff)), "mentioned_idents": sorted(identifiers(diff)),
               "budgets": [int(b) for b in budgets]}
    env = os.environ | GIT_ENV
    env.pop("TYPESAFE_API_KEY", None)
    try:
        p = subprocess.run(["uv", "tool", "run", "--quiet", "--from", version, "--with", "tiktoken", "python",
                            str(HELPER)], input=json.dumps(request), capture_output=True, text=True,
                           timeout=timeout, env=env, cwd=str(tree))
    except subprocess.TimeoutExpired as exc:
        raise AiderError(f"Aider exceeded {timeout}s") from exc
    try:
        out = json.loads(p.stdout)
    except ValueError as exc:
        raise AiderError(f"Aider exited {p.returncode}: {p.stderr[-300:]}") from exc
    if not out.get("ok"):
        raise AiderError((out.get("error") or "unknown error")[:500])
    root = str(tree).rstrip("/") + "/"
    strip = lambda f: f[len(root):] if f.startswith(root) else f
    return {"ranked": [[strip(p), line] for p, line in out["ranked"]],
            "maps": {b: [strip(f) for f in files] for b, files in out["maps"].items()},
            "ms": out["rank_ms"], "map_ms": out["map_ms"], "files": len(request["other_files"]),
            "mentioned": [len(request["mentioned_fnames"]), len(request["mentioned_idents"])]}


def candidate_order(ranked, candidates):
    """Aider's ranking over the shared candidates: for each ranked definition, the smallest candidate
    that contains its line; a file listed without definitions contributes its candidates in line
    order. Candidates Aider never reaches are left unranked."""
    by_path = {}
    for c in candidates:
        by_path.setdefault(c.path, []).append(c)
    for v in by_path.values():
        v.sort(key=lambda c: (c.start, c.end - c.start))
    out, seen = [], set()
    for path, line in ranked:
        pool = by_path.get(path, [])
        if line is None:
            picks = pool
        else:
            inside = [c for c in pool if c.start <= line <= c.end]
            picks = [min(inside, key=lambda c: (c.end - c.start, c.start))] if inside else []
        for c in picks:
            if c.id not in seen:
                seen.add(c.id)
                out.append(c)
    return out
