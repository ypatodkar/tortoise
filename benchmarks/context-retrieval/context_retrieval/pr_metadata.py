"""Pull request title and description for the developer-intent variants.

ContextBench keeps the issue text (`problem_statement`), not the pull request's own title and
description, so they are fetched from GitHub with the `gh` CLI (its own login; no token is handled
here). Leakage rules:

- The text is taken as it was when the pull request was opened: the original title (before any
  rename) and the original description (the oldest entry of GitHub's edit history). Edits made during
  review, comments, reviews and later commits are never read.
- A pull request is used only if it contains every file the benchmark patch changes, so a wrong
  mapping cannot slip in. Gold annotations and benchmark results are never read.
- Descriptions of bot-authored pull requests are dropped as bot-generated.

Cleaning reuses Tortoise's reviewer_text (CodeRabbit annotations and HTML comments), then removes
checklists, template sections, other bots' summaries, images and empty headings. No LLM is used.
"""

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .dataset import patched_paths
from .jev import estimate

VERSION = 2  # raise when fetching or cleaning changes (2: more template and boilerplate rules)
REPO_ROOT = Path(__file__).resolve().parents[3]
# A copy of the benchmark outside the repository (an EC2 runner) points this at a copy of the file.
PR_TEXT = Path(os.getenv("TORTOISE_PR_TEXT") or REPO_ROOT / "backend" / "review_tools" / "pr_text.py")
QUALITY = ((0, "none"), (1, "short"), (30, "medium"), (150, "detailed"))  # cleaned estimated tokens, before cutting
BATCH = 15


def reviewer_text():
    """Tortoise's PR text cleaner, loaded from its file so the backend package is not imported."""
    spec = importlib.util.spec_from_file_location("tortoise_pr_text", PR_TEXT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.reviewer_text


# -- Which pull request is this change? ---------------------------------------------------------

def pr_reference(instance):
    """("number", n) from SWE-bench style ids (owner__repo-1234), ("commit", sha) from SWE-bench Pro
    ids, which carry the fix commit, or (None, None)."""
    if m := re.fullmatch(r"[^_]+(?:_[^_]+)*__[\w.-]+?-(\d+)", instance.original_inst_id):
        return "number", int(m.group(1))
    if m := re.search(r"-([0-9a-f]{40})(?:-|$)", instance.original_inst_id):
        return "commit", m.group(1)
    return None, None


def github_repo(instance):
    """owner/name on GitHub. The dataset's `repo` is sometimes abbreviated (mui/material for
    mui/material-ui); `repo_url`, which the benchmark clones, is not."""
    m = re.match(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", instance.repo_url)
    return m.group(1) if m else instance.repo


def gh_json(args, attempts=4):
    for attempt in range(attempts):
        r = subprocess.run(["gh", *args], capture_output=True, text=True)
        if r.returncode == 0:
            return json.loads(r.stdout)
        if attempt == attempts - 1 or "rate limit" not in r.stderr.lower() and "502" not in r.stderr:
            raise RuntimeError(r.stderr.strip()[:300])
        time.sleep(30 * (attempt + 1))


def pr_for_commit(repo, sha):
    """The merged pull request that contains `sha`, if exactly one does."""
    pulls = gh_json(["api", f"repos/{repo}/commits/{sha}/pulls"])
    merged = [p for p in pulls if p.get("merged_at")]
    exact = [p for p in merged if p.get("merge_commit_sha") == sha]
    chosen = exact or merged
    return chosen[0]["number"] if len(chosen) == 1 else None


FIELDS = """
fragment F on PullRequest {
  number title body createdAt merged author { login __typename }
  userContentEdits(first: 100) { totalCount nodes { editedAt diff } }
  timelineItems(first: 100, itemTypes: [RENAMED_TITLE_EVENT]) {
    nodes { ... on RenamedTitleEvent { createdAt previousTitle } } }
  files(first: 100) { totalCount nodes { path } }
}"""


def fetch(requests):
    """{alias: pull request data or None} for [(alias, repo, number)], in batched GraphQL queries."""
    out = {}
    for i in range(0, len(requests), BATCH):
        part = requests[i:i + BATCH]
        body = " ".join(
            f'{alias}: repository(owner: "{repo.split("/")[0]}", name: "{repo.split("/")[1]}") '
            f"{{ pullRequest(number: {number}) {{ ...F }} }}"
            for alias, repo, number in part)
        try:
            data = gh_json(["api", "graphql", "-f", f"query=query {{ {body} }}{FIELDS}"])["data"]
        except RuntimeError:
            # One missing pull request fails the whole query; ask for each alone.
            data = {}
            for alias, repo, number in part:
                try:
                    data |= fetch_one(alias, repo, number)
                except RuntimeError:
                    data[alias] = None
        for alias, _, _ in part:
            out[alias] = ((data.get(alias) or {}) or {}).get("pullRequest")
    return out


def fetch_one(alias, repo, number):
    owner, name = repo.split("/")
    query = f'query {{ {alias}: repository(owner: "{owner}", name: "{name}") {{ pullRequest(number: {number}) {{ ...F }} }} }}{FIELDS}'
    return gh_json(["api", "graphql", "-f", f"query={query}"])["data"]


def original_text(pr):
    """(title, description, notes) as they were when the pull request was opened, or a None field
    when that cannot be established."""
    renames = sorted((n for n in pr["timelineItems"]["nodes"] if n), key=lambda n: n["createdAt"])
    title = renames[0]["previousTitle"] if renames else pr["title"]
    edits = pr["userContentEdits"]
    notes = {"title_renamed": bool(renames), "description_edits": edits["totalCount"]}
    if not edits["totalCount"]:
        return title, pr["body"] or "", notes
    if edits["totalCount"] > len(edits["nodes"]):
        return title, None, notes | {"why": "edit history longer than fetched"}
    first = min(edits["nodes"], key=lambda n: n["editedAt"])
    # The oldest entry is the text as created: GitHub dates it to the pull request's creation.
    if first["editedAt"] != pr["createdAt"] or first["diff"] is None:
        return title, None, notes | {"why": "original description not in the edit history"}
    return title, first["diff"], notes


def rejoin(title, description):
    """GitHub cuts a long title with "…" and starts the description with "…" and the rest of it."""
    if title and description and title.endswith("…") and description.lstrip().startswith("…"):
        first, _, rest = description.lstrip()[1:].partition("\n")
        return title[:-1] + first.rstrip(), rest
    return title, description


# -- Cleaning -------------------------------------------------------------------------------------

CHECKBOX = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[[ xX]\]")
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>", re.IGNORECASE)
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$|^\s*\*\*([^*]{2,80})\*\*:?\s*$")
TEMPLATE_SECTION = re.compile(
    r"check\s*-?\s*list|before (?:you )?submit|type of (?:change|pr)|contributor|code of conduct|"
    r"license agreement|\bcla\b|pr template|reviewer(?:s)? notes? template|who can review|issue type",
    re.IGNORECASE)
BOT_SECTION = re.compile(
    r"summary by (?:sourcery|copilot|coderabbit|ellipsis|codium|qodo)|copilot (?:summary|walkthrough)|"
    r"(?:generated|written) by (?:copilot|sourcery|ellipsis|coderabbit|qodo)",
    re.IGNORECASE)
BOT_LINE = re.compile(
    r"this (?:description|summary|pr description) was (?:created|generated) by|"
    r"generated with \[?claude code|🤖 generated with|auto-generated (?:summary|description)",
    re.IGNORECASE)
TEMPLATE_LINE = re.compile(
    r"^\s*(?:>\s*)?(?:please (?:describe|explain|provide|fill|read|make sure|check|include|delete|remove|add)|"
    r"thank you for (?:your contribution|contributing|submitting)|thanks for (?:your contribution|contributing)|"
    r"describe your changes|what does this pr do\??\s*$|fixes # ?\(issue\)|closes # ?\(issue\)|"
    r"(?:fixes|closes|resolves|refs?)\s*#\s*$|no entry\s*$|"
    r"(?:\*\*)?important(?:\*\*)?:? prs? without the template|anyone in the community is free to review|"
    r"(?:\*\*)?_?is this ready for review)|"
    r"codebase is currently being rewritten|please ensure the base branch is",
    re.IGNORECASE)
MENTIONS_ONLY = re.compile(r"^\s*(?:cc:?\s*)?(?:@[\w./-]+[\s,]*)+$", re.IGNORECASE)
EMPTY_FENCE = re.compile(r"^[ \t]*```[^\n`]*\n(?:[ \t]*\n)*[ \t]*```[ \t]*$", re.MULTILINE)
TEMPLATE_DETAILS = re.compile(r"<details[^>]*>\s*<summary>\s*template\s*</summary>.*?(?:</details>|\Z)",
                              re.IGNORECASE | re.DOTALL)


def heading(line):
    m = HEADING.match(line)
    if not m:
        return None
    return (len(m.group(1)) if m.group(1) else 7), (m.group(2) or m.group(3) or "").strip()


def clean(text, bot_author=False, reviewer=None):
    """A description with tool output, templates and boilerplate removed."""
    if not text or bot_author:
        return ""
    text = (reviewer or reviewer_text())(text.replace("\r\n", "\n"))
    text = EMPTY_FENCE.sub("", TEMPLATE_DETAILS.sub("", text))
    out, skip = [], None  # skip: level of a template or bot section being dropped
    for line in text.split("\n"):
        h = heading(line)
        if h:
            if skip is not None and h[0] <= skip:
                skip = None
            if skip is None and (TEMPLATE_SECTION.search(h[1]) or BOT_SECTION.search(h[1])):
                skip = h[0]
                continue
        if skip is not None:
            continue
        if BOT_SECTION.search(line) and not h:
            break  # an unheaded bot summary runs to the end
        if CHECKBOX.match(line) or BOT_LINE.search(line) or TEMPLATE_LINE.search(line) or MENTIONS_ONLY.match(line):
            continue
        out.append(IMAGE.sub("", line).rstrip())
    # Drop headings left with nothing under them before the next heading of the same or higher level.
    kept = []
    for i, line in enumerate(out):
        h = heading(line)
        if h:
            body = []
            for later in out[i + 1:]:
                lh = heading(later)
                if lh and lh[0] <= h[0]:
                    break
                body.append(later)
            if not any(x.strip() and not heading(x) for x in body):
                continue
        kept.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def cut(text, tokens):
    """At most `tokens` estimated tokens (the estimate Jev requests are sized with), ending at a
    line or word boundary."""
    if estimate(text) <= tokens:
        return text, False
    raw = text.encode()[: tokens * 3 - 6].decode(errors="ignore")
    end = max(raw.rfind("\n"), raw.rfind(" "))
    return (raw[:end] if end > len(raw) // 2 else raw).rstrip() + " […]", True


def quality(tokens):
    return [name for floor, name in QUALITY if tokens >= floor][-1]


# -- Building the file ----------------------------------------------------------------------------

def build(instances, tokens, log=print):
    """{instance_id: record} for every instance. Usable records have status "ok" and a title."""
    reviewer = reviewer_text()
    records, wanted = {}, []
    for n, i in enumerate(instances):
        kind, ref = pr_reference(i)
        base = {"instance_id": i.instance_id, "repo": i.repo, "original_inst_id": i.original_inst_id, "pr": None}
        if kind == "commit":
            try:
                ref = pr_for_commit(github_repo(i), ref)
            except RuntimeError as exc:
                records[i.instance_id] = base | {"status": "error", "why": str(exc)}
                continue
            if ref is None:
                records[i.instance_id] = base | {"status": "no_pr", "why": "fix commit is in no single merged PR"}
                continue
        elif kind is None:
            records[i.instance_id] = base | {"status": "no_pr", "why": "no PR number or commit in the id"}
            continue
        records[i.instance_id] = base | {"pr": ref, "pr_from": "commit" if kind == "commit" else "id"}
        wanted.append((f"p{n}", i, ref))
    log(f"Fetching {len(wanted)} pull requests")
    found = fetch([(alias, github_repo(i), ref) for alias, i, ref in wanted])
    for alias, i, ref in wanted:
        r = records[i.instance_id]
        pr = found.get(alias)
        if not pr:
            r |= {"status": "not_found"}
            continue
        files = {x["path"] for x in pr["files"]["nodes"]}
        patch = patched_paths(i.patch) - {"/dev/null"}
        complete = pr["files"]["totalCount"] <= len(files)
        if (patch - files) if complete else not (patch & files):
            r |= {"status": "mismatch", "why": "the PR does not contain every file the patch changes"}
            continue
        title, raw, notes = original_text(pr)
        title, raw = rejoin(title, raw)
        bot = (pr["author"] or {}).get("__typename") == "Bot"
        cleaned = clean(raw, bot, reviewer) if raw is not None else ""
        text, truncated = cut(cleaned, tokens)
        r |= {"status": "ok" if (title or "").strip() else "no_title", "title": (title or "").strip(),
              "description": text, "description_raw": raw, "description_tokens": estimate(cleaned) if cleaned else 0,
              "description_truncated": truncated,
              "quality": "unknown" if raw is None else quality(estimate(cleaned) if cleaned else 0),
              "author_bot": bot, "created_at": pr["createdAt"], "merged": pr["merged"], **notes}
    return records


def reclean(records, tokens):
    """Clean every fetched original description again with the current rules, from the raw text kept
    in each record; nothing is fetched. Titles, status and history notes are unchanged."""
    reviewer = reviewer_text()
    out = {}
    for key, r in records.items():
        r = dict(r)
        if r.get("status") in ("ok", "no_title") and r.get("description_raw") is not None:
            cleaned = clean(r["description_raw"], r.get("author_bot", False), reviewer)
            text, truncated = cut(cleaned, tokens)
            n = estimate(cleaned) if cleaned else 0
            r |= {"description": text, "description_tokens": n, "description_truncated": truncated,
                  "quality": quality(n)}
        out[key] = r
    return out


def write(path, records, tokens):
    payload = {"version": VERSION, "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "description_tokens": tokens, "records": records}
    data = json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False).encode()
    Path(path).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def load(path, sha256):
    """Records, after checking the file is the one the config pins."""
    data = Path(path).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise ValueError(f"{path} has SHA-256 {digest[:12]}…, but the config pins {sha256[:12]}…")
    return json.loads(data)["records"]


def usable(record):
    return bool(record) and record.get("status") == "ok" and bool(record.get("title"))
