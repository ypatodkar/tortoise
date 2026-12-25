"""Aider repo-map, run inside an isolated `uv tool` environment with aider-chat installed.

Not imported by the benchmark: the runner starts it with
`uv tool run --from aider-chat==<version> --with tiktoken python aider_helper.py`
and exchanges one JSON request and one JSON response over stdin and stdout.

The protocol follows diffctx's "fair-input" Aider baseline (benchmarks/baselines/aider_baseline.py
and aider_subprocess.py at the paper-v2 tag, Apache-2.0): Aider sees every repository file, the
paths visible in the diff as mentioned files, and identifiers extracted from the diff as mentioned
identifiers. Nothing else, and never gold.

request:  {"repo_root", "other_files", "mentioned_fnames", "mentioned_idents", "budgets"}
response: {"ok", "ranked": [[path, line or null]], "maps": {budget: [path]}, "rank_ms", "map_ms", "error"}
"""

import contextlib
import json
import re
import shutil
import sys
import tempfile
import time
import traceback

CODE_FILE = re.compile(
    r"\.(py|pyi|js|jsx|ts|tsx|java|kt|go|rs|c|cc|cpp|cxx|h|hpp|hxx|rb|cs|php|swift|m|mm|sh|bash|zsh|yaml|yml|"
    r"json|toml|ini|md|html|htm|css|scss|sass|less|sql|proto|graphql|gql|lua|r|jl|ex|exs|erl|elm|clj|cljs|hs|"
    r"ml|mli|fs|fsi|dart|vue|svelte)$", re.IGNORECASE)


class Tokens:
    """Stands in for Aider's model so it needs no LLM library. o200k, counted exactly."""

    def __init__(self):
        import tiktoken
        self.enc = tiktoken.get_encoding("o200k_base")

    def token_count(self, text):
        return len(self.enc.encode(text, disallowed_special=())) if text else 0


class Quiet:
    def read_text(self, fname, silent=False):
        try:
            with open(fname, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None

    def tool_output(self, *a, **k):
        pass

    tool_warning = tool_error = tool_output


def files_in_map(text):
    """Map lines that name a file: unindented, ending in ':', with a path separator or code extension."""
    out = []
    for line in (text or "").splitlines():
        if not line or line[0] in " \t|#" or not line.rstrip().endswith(":"):
            continue
        name = line.rstrip()[:-1].strip()
        if name and not any(ch in name for ch in " (<{") and ("/" in name or CODE_FILE.search(name)):
            out.append(name)
    return out


def handle(req):
    with contextlib.redirect_stdout(sys.stderr):  # keep Aider's console output out of the reply
        return compute(req)


def compute(req):
    from aider.repomap import RepoMap
    from aider.special import filter_important_files

    cache = tempfile.mkdtemp(prefix="aider-bench-")
    try:
        rm = RepoMap(map_tokens=max(req["budgets"]), root=req["repo_root"], main_model=Tokens(), io=Quiet(),
                     verbose=False)
        try:  # a fresh tag cache per change, so revisions of one repository never mix
            rm.TAGS_CACHE_DIR = cache
            rm.load_tags_cache()
        except Exception:
            pass
        mentioned = (set(req["mentioned_fnames"]), set(req["mentioned_idents"]))
        start = time.perf_counter()
        ranked = rm.get_ranked_tags([], req["other_files"], *mentioned)
        rank_ms = (time.perf_counter() - start) * 1000
        # The maps below reuse this ranking instead of recomputing it for each budget.
        rm.get_ranked_tags = lambda *a, **k: ranked
        maps, map_ms = {}, {}
        for budget in req["budgets"]:
            start = time.perf_counter()
            text = rm.get_ranked_tags_map_uncached([], req["other_files"], budget, *mentioned) or ""
            map_ms[str(budget)] = (time.perf_counter() - start) * 1000
            maps[str(budget)] = files_in_map(text)
        # As in Aider's own map, important files (README, setup files and the like) come first.
        names = {tag[0] for tag in ranked}
        important = [(f,) for f in filter_important_files(sorted({rm.get_rel_fname(f) for f in req["other_files"]}))
                     if f not in names]
        out = []
        for tag in important + list(ranked):
            # Definitions carry a 0-based line; files without definitions come as 1-tuples.
            out.append([tag[0], tag[2] + 1] if len(tag) > 2 and isinstance(tag[2], int) else [tag[0], None])
        return {"ok": True, "ranked": out, "maps": maps, "rank_ms": rank_ms, "map_ms": map_ms, "error": None}
    except Exception as exc:
        return {"ok": False, "ranked": [], "maps": {}, "rank_ms": 0, "map_ms": {},
                "error": f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-1500:]}"}
    finally:
        shutil.rmtree(cache, ignore_errors=True)


if __name__ == "__main__":
    sys.stdout.write(json.dumps(handle(json.loads(sys.stdin.read()))))
