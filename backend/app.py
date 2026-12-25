"""Tortoise's same-origin API and React application server."""
import base64
import hashlib
import os
import re
import secrets
import sqlite3
import time
from dataclasses import replace
from functools import lru_cache
from threading import Lock
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from dotenv import load_dotenv
from flask import Flask, g, has_request_context, jsonify, redirect, request, send_from_directory

from observability.tracing import Operation, Outcome, configure, operation, trace_reference
from .ingestion.service import Ingestion, Repository
from .knowledge.service import Knowledge
from .knowledge.evaluation import evaluate
from .knowledge.enrichment import Settings
from .retrieval.context_benchmarks import routes as context_benchmark_routes
from .retrieval.lexical.routes import routes as lexical_routes
from .retrieval.lexical.service import LexicalService
from .retrieval.relational.indexer import KnowledgeFiles
from .retrieval.relational.service import RelationalService
from .review_agent.jobs import ReviewJobs
from .review_agent.routes import routes as review_routes
from .review_tools import bind_pull_request
from .retrieval.relational.routes import routes as relational_routes
from .retrieval.lexical.source import KnowledgeSource
from .retrieval.semantic.budget import Budget
from .retrieval.semantic.service import SemanticService
from .retrieval.semantic.routes import routes as semantic_routes
from . import PROJECT_ROOT
from .demo import REPOS, pulls
from .session_store import SessionStore, session_digest
from .gateway import database_path, gateway, revision_statuses

FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
load_dotenv(PROJECT_ROOT / ".env")
configure()
app = Flask(__name__, static_folder=None)
app.config.update(
    GITHUB_WEBHOOK_SECRET=os.getenv("GITHUB_WEBHOOK_SECRET"),
    QUEUE_DB=database_path(),
    MAX_CONTENT_LENGTH=25 * 1024 * 1024,
)
app.register_blueprint(gateway)
ingestion = Ingestion(PROJECT_ROOT / (os.getenv("TORTOISE_INGESTION_DIR") or "instance/knowledge"))
knowledge = Knowledge(ingestion)
ORIGIN = os.getenv("APP_ORIGIN", "http://127.0.0.1:4173").rstrip("/")
CALLBACK = ORIGIN + "/auth/callback"
CLIENT = os.getenv("GITHUB_CLIENT_ID")
SECRET = os.getenv("GITHUB_CLIENT_SECRET")
COOKIE = "tortoise_session"
LEGACY_COOKIE = "branchline_session"
PAGE_SIZE = 6
sessions = SessionStore(PROJECT_ROOT / "instance" / "auth" / "sessions.sqlite3")
lock = Lock()


def session_cookie():
    # Existing browser sessions expire naturally under their original name.
    return request.cookies.get(COOKIE) or request.cookies.get(LEGACY_COOKIE)


def dashboard_request():
    # Older open tabs can still finish their current dashboard actions.
    return request.headers.get("X-Tortoise", request.headers.get("X-Branchline")) == "1"


@lru_cache(maxsize=256)
def repository_grants(session_id_digest):
    # Short-lived repository permission checks can be repeated after restart.
    return {}


def session():
    if "identity" not in g:
        cookie = session_cookie()
        g.identity = sessions.read(cookie)
        if "token" in g.identity:
            g.identity["ingestion_access"] = repository_grants(session_digest(cookie))
    return g.identity


def issue(response, data, ttl):
    sid = sessions.rotate(session_cookie(), data, ttl)
    if LEGACY_COOKIE in request.cookies:
        response.delete_cookie(LEGACY_COOKIE)
    response.set_cookie(COOKIE, sid, max_age=ttl, httponly=True, secure=ORIGIN.startswith("https://"), samesite="Lax")
    return response


class ApiError(Exception):
    def __init__(self, message, status):
        self.message, self.status = message, status


@app.errorhandler(ApiError)
def error(exc):
    return jsonify(error=exc.message), exc.status


@app.after_request
def headers(response):
    if request.path.startswith(("/api/", "/auth/")):
        response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/auth/login")
def login():
    with operation(Operation.LOGIN) as auth:
        if not CLIENT or not SECRET:
            auth.outcome = Outcome.UNCONFIGURED
            return redirect("/?connect=setup")
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {"client_id": CLIENT, "redirect_uri": CALLBACK, "state": state, "code_challenge": challenge,
                  "code_challenge_method": "S256", "scope": os.getenv("GITHUB_SCOPE", "read:user")}
        return issue(redirect("https://github.com/login/oauth/authorize?" + urlencode(params)),
                     {"state": state, "verifier": verifier, "trace_context": auth.trace_context}, 600)


def github(path, token, *, params=None):
    with operation(Operation.GET) as call:
        headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}
        try:
            resp = requests.get("https://api.github.com" + path,
                                    headers=headers, params=params, timeout=15)
            call.http_status = resp.status_code
            if resp.status_code == 401:
                if has_request_context():
                    sessions.revoke(session_cookie())
                raise ApiError("Your GitHub session has expired. Reconnect your account.", 401)
            if resp.status_code in (403, 429):
                raise ApiError("GitHub limited this request. Check repository access or try again later.", resp.status_code)
            if resp.status_code == 404:
                raise ApiError("This repository is unavailable to your account.", 404)
            resp.raise_for_status()
            return resp.json(), resp.links
        except (requests.RequestException, ValueError):
            raise ApiError("GitHub could not complete this request. Try again.", 502)


@app.route("/auth/callback")
def callback():
    pending = session()
    with operation(Operation.CALLBACK, parent=pending.get("trace_context")) as auth:
        state = request.args.get("state", "")
        if not state or not secrets.compare_digest(state.encode(), pending.get("state", "").encode()):
            auth.outcome = Outcome.INVALID_STATE
            return redirect("/?connect=invalid")
        if not sessions.revoke(session_cookie()):
            auth.outcome = Outcome.INVALID_STATE
            return redirect("/?connect=invalid")
        if request.args.get("error") or not request.args.get("code"):
            auth.outcome = Outcome.CANCELLED
            return redirect("/?connect=cancelled")
        try:
            with operation(Operation.TOKEN) as exchange:
                result = requests.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"},
                                       data={"client_id": CLIENT, "client_secret": SECRET, "code": request.args["code"],
                                             "redirect_uri": CALLBACK, "code_verifier": pending["verifier"]}, timeout=15)
                exchange.http_status = result.status_code
                result.raise_for_status()
                token = result.json()["access_token"]
            with operation(Operation.IDENTITY):
                user, _ = github("/user", token)
        except (KeyError, ValueError, requests.RequestException, ApiError):
            auth.outcome = Outcome.UPSTREAM_ERROR
            return redirect("/?connect=failed")
        auth.user_ref = trace_reference("user", user.get("id"))
        return issue(redirect("/"), {"token": token, "user": user["login"], "github_id": user.get("id"), "user_ref": auth.user_ref}, 8 * 3600)


@app.post("/auth/logout")
def logout():
    with operation(Operation.LOGOUT, user_ref=session().get("user_ref")) as auth:
        if request.headers.get("Origin", ORIGIN) != ORIGIN or not dashboard_request():
            auth.outcome = Outcome.REJECTED
            raise ApiError("Invalid request.", 403)
        sessions.revoke(session_cookie())
        response = jsonify(ok=True)
        response.delete_cookie(COOKIE)
        if LEGACY_COOKIE in request.cookies:
            response.delete_cookie(LEGACY_COOKIE)
        return response


@app.get("/api/session")
def account():
    return jsonify(user=session().get("user"), configured=bool(CLIENT and SECRET))


def access_token():
    token = session().get("token")
    if not token and request.args.get("mode") != "demo":
        raise ApiError("Your session has expired. Reconnect your GitHub account.", 401)
    return token


@app.get("/api/repos")
def repos():
    with operation(Operation.REPOSITORIES, user_ref=session().get("user_ref"),
                   trigger=request.args.get("trigger", "unknown")) as listing:
        token = access_token()
        listing.demo = not token
        if not token:
            listing.item_count = len(REPOS)
            return jsonify(items=REPOS, more=False)
        page = max(1, request.args.get("page", 1, type=int))
        rows, links = github("/user/repos", token, params={"per_page": 100, "page": page, "sort": "pushed"})
        listing.item_count = len(rows)
        return jsonify(items=[{"id": r.get("id"), "name": r["full_name"], "description": r["description"], "private": r["private"]} for r in rows], more="next" in links)


def pull_count(path, token, state):
    # At one item per page, the last page number is the exact count.
    rows, links = github(path, token, params={"state": state, "per_page": 1})
    if "last" in links:
        return int(parse_qs(urlsplit(links["last"]["url"]).query)["page"][0])
    if "next" in links:
        # A connection without a last-page link still has an exact count.
        page, count = 1, 0
        while True:
            batch, links = github(path, token, params={"state": state, "page": page, "per_page": 100})
            count += len(batch)
            if "next" not in links:
                return count
            page += 1
    return len(rows)


@app.get("/api/repos/<owner>/<name>/pulls")
def dashboard(owner, name):
    identity = session()
    source = "demo" if not identity.get("token") and request.args.get("mode") == "demo" else "github"
    repo_ref = trace_reference("repo", f"{source}/{owner.casefold()}/{name.casefold()}")
    with operation(Operation.PULL_REQUESTS, user_ref=identity.get("user_ref"), repo_ref=repo_ref,
                   trigger=request.args.get("trigger", "unknown")) as listing:
        return list_pull_requests(owner, name, listing)


def list_pull_requests(owner, name, listing):
    token = access_token()
    listing.demo = not token
    state, sort = request.args.get("state", "all"), request.args.get("sort", "updated")
    cursor = request.args.get("cursor") or None
    if state not in ("all", "open", "closed") or sort not in ("updated", "newest", "oldest"):
        raise ApiError("Unknown list filter.", 400)
    if not token:
        if owner + "/" + name not in [r["name"] for r in REPOS]:
            raise ApiError("Sample repository not found.", 404)
        rows = pulls(owner + "/" + name)
        opened = sum(r["state"] == "open" for r in rows)
        counts = {"open": opened, "closed": len(rows) - opened}
        items = [r for r in rows if state == "all" or (r["state"] == "open") == (state == "open")]
        if sort == "oldest":
            items.reverse()
        if cursor and (not cursor.isascii() or not cursor.isdigit() or len(cursor) > 8):
            raise ApiError("Invalid page.", 400)
        start = int(cursor or 0)
        end = start + PAGE_SIZE
        listing.item_count = len(items[start:end])
        return jsonify(items=items[start:end], counts=counts, total=len(items), next=str(end) if end < len(items) else None)
    if cursor and (not cursor.isascii() or not cursor.isdigit() or len(cursor) > 8 or int(cursor) < 1):
        raise ApiError("Invalid page.", 400)
    page = int(cursor or 1)
    path = f"/repos/{owner}/{name}/pulls"
    rows, links = github(path, token, params={"state": state, "sort": "updated" if sort == "updated" else "created",
                         "direction": "asc" if sort == "oldest" else "desc", "page": page, "per_page": PAGE_SIZE})
    counts = {}
    for state_name, count_operation in (("open", Operation.COUNT_OPEN), ("closed", Operation.COUNT_CLOSED)):
        with operation(count_operation) as count:
            counts[state_name] = pull_count(path, token, state_name)
            count.item_count = counts[state_name]
    try:
        review_status = revision_statuses(app.config["QUEUE_DB"], rows)
    except sqlite3.Error:
        app.logger.exception("Could not read webhook queue status")
        review_status = {}
    items = []
    for row in rows:
        author = row["user"] or {}
        items.append({"number": row["number"], "title": row["title"], "review_status": review_status.get(row["number"]),
                      "state": "merged" if row["merged_at"] else row["state"], "url": row["html_url"],
                      "updated": row["updated_at"], "author": author.get("login", "ghost"),
                      "avatar": author.get("avatar_url"), "label": row["labels"][0]["name"] if row["labels"] else None})
    total = sum(counts.values()) if state == "all" else counts[state]
    listing.item_count = len(items)
    return jsonify(items=items, counts=counts, total=total, next=str(page + 1) if "next" in links else None)


def ingestion_repository(repo_id, token):
    data, _ = github(f"/repositories/{repo_id}", token)
    if not isinstance(data, dict):
        raise ApiError("GitHub returned incomplete repository details.", 502)
    name, branch = data.get("full_name"), data.get("default_branch")
    if (type(data.get("id")) is not int or data["id"] != repo_id
            or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", name)
            or name.split("/")[1] in {".", ".."} or not isinstance(branch, str) or not branch):
        raise ApiError("GitHub returned incomplete repository details.", 502)
    description = data.get("description")
    return Repository(repo_id, name, branch, f"https://github.com/{name}.git", description if isinstance(description, str) else "")


@app.route("/api/repositories/<int:repo_id>/ingestion", methods=["GET", "POST"])
def repository_ingestion(repo_id):
    identity = session()
    token = identity.get("token")
    if not token:
        raise ApiError("Connect GitHub to enable Tortoise.", 401)
    if repo_id < 1 or repo_id > 2**63 - 1:
        raise ApiError("Invalid repository ID.", 400)
    starting = request.method == "POST"
    if starting and not dashboard_request():
        raise ApiError("Invalid request.", 403)
    # Recheck permissions on every mutation and periodically during polling.
    # Cached grants stay inside the user's server-side session.
    with lock:
        expires = identity.get("ingestion_access", {}).get(repo_id, 0)
    if starting or expires <= time.monotonic():
        repo = ingestion_repository(repo_id, token)
        with lock:
            identity.setdefault("ingestion_access", {})[repo_id] = time.monotonic() + 30
        if starting:
            ingestion.start(repo, token, user_ref=identity.get("user_ref"),
                            repo_ref=trace_reference("repo", "github/" + repo.name.casefold()))
            return jsonify(status="queued"), 202
    row = ingestion.status(repo_id)
    if not row:
        return jsonify(status="disabled")
    return jsonify({key: row[key] for key in (
        "status", "default_branch", "commit_sha", "last_synced_at", "file_count", "received_percent", "error",
    )})


def may_increase_budget(identity, token):
    admins = os.getenv("TORTOISE_KB_BUDGET_ADMIN_IDS", "").split(",")
    allowed = {value.strip() for value in admins if value.strip().isdigit()}
    if not allowed:
        return False
    # Older signed-in sessions predate storage of the immutable GitHub account ID.
    grants = identity.setdefault("ingestion_access", {})
    account = identity.get("github_id") or grants.get("github_id")
    if account is None:
        user, _ = github("/user", token)
        account = user.get("id")
        if type(account) is int:
            grants["github_id"] = account
    return type(account) is int and str(account) in allowed


def knowledge_access(repo_id, historical=False):
    identity = session()
    token = identity.get("token")
    if not token:
        raise ApiError("Connect GitHub to inspect source.", 401)
    if not 0 < repo_id < 2**63:
        raise ApiError("Invalid repository ID.", 400)
    starting = request.method == "POST"
    if starting and (not dashboard_request() or request.headers.get("Origin", ORIGIN) != ORIGIN):
        raise ApiError("Invalid request.", 403)
    repo = ingestion.status(repo_id)
    if not repo or not repo["commit_sha"]:
        raise ApiError("Sync this repository first.", 409)
    sha = repo["commit_sha"]
    if historical:
        sha = request.args.get("sha", sha)
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise ApiError("Invalid commit SHA.", 400)
    grant = ("contents", repo_id, sha)
    with lock:
        expires, name, description = identity.get("ingestion_access", {}).get(grant, (0, "", ""))
    if starting or expires <= time.monotonic():
        remote = ingestion_repository(repo_id, token)
        github(f"/repos/{remote.name}/git/commits/{sha}", token)
        with lock:
            name, description = remote.name, remote.description
            identity.setdefault("ingestion_access", {})[grant] = (time.monotonic() + 30, name, description)
    try:
        config = replace(Settings.load(repo_id), repository_name=name, project_description=description)
    except (TypeError, ValueError, AttributeError):
        raise ApiError("Check the knowledge base settings and model pricing on the server.", 503)
    mode = request.args.get("mode", config.mode)
    context_mode = request.args.get("context", config.context_mode)
    if mode not in ("individual", "grouped") or context_mode not in ("minimal", "additional"):
        raise ApiError("Unknown enrichment experiment.", 400)
    config = replace(config, mode=mode, context_mode=context_mode)
    return identity, sha, config


lexical = LexicalService(KnowledgeSource(knowledge), ingestion.root / "lexical")
app.register_blueprint(lexical_routes(lexical, lambda repo_id: knowledge_access(repo_id, historical=True)))
semantic = SemanticService(KnowledgeSource(knowledge), ingestion.root / "semantic", Budget(knowledge), lexical)
app.register_blueprint(semantic_routes(semantic, lambda repo_id: knowledge_access(repo_id, historical=True)))
relational = RelationalService(KnowledgeFiles(knowledge), ingestion.root / "relational")
app.register_blueprint(relational_routes(relational, lambda repo_id: knowledge_access(repo_id, historical=True)))
# Results of the offline benchmark on public open-source repositories. Anyone can view them.
app.register_blueprint(context_benchmark_routes(
    PROJECT_ROOT / (os.getenv("TORTOISE_CONTEXT_BENCH_DIR") or "benchmarks/context-retrieval/work")))


def review_tools_for_pr(repo_id, number, *, approved_embedding_plans=()):
    """Create a short-lived tool set for the signed-in caller. This is a server-side API."""
    token = session().get("token")
    if not token:
        raise ApiError("Connect GitHub to inspect source.", 401)
    return bind_pull_request(
        repo_id, number, get_repository=lambda rid: ingestion_repository(rid, token),
        github_get=lambda path, **kwargs: github(path, token, **kwargs)[0],
        knowledge=knowledge, lexical=lexical, semantic=semantic, relational=relational,
        approved_embedding_plans=approved_embedding_plans, discover_publications=True,
    )





def review_access():
    identity = session()
    if not identity.get("token"):
        raise ApiError("Connect GitHub to review a pull request.", 401)
    if request.method == "POST" and (not dashboard_request() or request.headers.get("Origin", ORIGIN) != ORIGIN):
        raise ApiError("Invalid request.", 403)
    return session_digest(session_cookie()), identity["token"], identity.get("user_ref")


def review_read_access(context, token):
    grants = session()["ingestion_access"]
    for rev in (context.base, context.head):
        key = ("review", rev.scope.repo, rev.scope.sha)
        if grants.get(key, 0) <= time.monotonic():
            github(f"/repos/{rev.name}/git/commits/{rev.scope.sha}", token)
            grants[key] = time.monotonic() + 30


app.register_blueprint(review_routes(ReviewJobs(), review_access, review_tools_for_pr, review_read_access))


@app.route("/api/repositories/<int:repo_id>/knowledge", methods=["GET", "POST"])
def repository_knowledge(repo_id):
    identity, sha, config = knowledge_access(repo_id)
    token = identity["token"]
    starting = request.method == "POST"
    scope = repo_id, sha, config.strategy
    knowledge.initialize()
    with knowledge.db.catalog.connection() as db:
        config = knowledge.db.limits(repo_id, config, db)
    if starting:
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or body.get("sha") != sha:
            raise ApiError("The synced revision changed. Reopen the knowledge base.", 409)
        action = body.get("action")
        if action == "increase_budget":
            if not may_increase_budget(identity, token):
                raise ApiError("Budget administrator access required.", 403)
            if "token_budget" not in body:
                raise ApiError("Specify the token limit or explicitly select unlimited.", 400)
            try:
                knowledge.db.increase_limits(repo_id, config, body.get("token_budget"), body.get("cost_budget"))
            except ValueError as exc:
                raise ApiError(str(exc), 400)
            return jsonify(updated=True)
        if action not in ("preview", "enrich"):
            raise ApiError("Unknown knowledge base action.", 400)
        authorized = body.get("authorize_openai_source") is True
        if action == "enrich":
            if not authorized:
                raise ApiError("Authorize sending this revision's source to OpenAI first.", 403)
            preview = knowledge.preview(scope, config)
            if preview["status"] in ("indexing", "enriching"):
                raise ApiError("A knowledge base job is already running for this repository.", 409)
            if (
                preview["status"] not in ("ready", "partial", "interrupted", "failed")
                or preview["files"] != preview["parsed"] + preview["skipped"] + preview["parse_failures"]
            ):
                raise ApiError("Build the local index for this revision before generating summaries.", 409)
            if body.get("plan") != preview["plan"]:
                return jsonify(
                    code="stale_estimate",
                    error="The reviewed estimate is out of date. Refresh the dashboard and review the current estimate.",
                ), 409
            if preview["budget_block_reason"]:
                raise ApiError(preview["budget_block_reason"], 409)
            if not (os.getenv("OPENAI_API_KEY") or "").strip():
                raise ApiError("Configure OPENAI_API_KEY on the server first.", 503)
        if not knowledge.start(
            scope,
            config,
            action,
            authorized=authorized,
            user_ref=identity.get("user_ref"),
            repo_ref=trace_reference("repo", "github/" + config.repository_name.casefold()),
        ):
            raise ApiError("A knowledge base job is already running for this repository.", 409)
        return jsonify(accepted=True), 202
    if request.args.get("sha", sha) != sha:
        raise ApiError("The synced revision changed. Reopen the knowledge base.", 409)
    if request.args.get("evaluation") == "1":
        return jsonify(evaluate(knowledge.db, scope, config))
    if "chunk" in request.args:
        detail = knowledge.detail(scope, config, request.args["chunk"])
        if not detail:
            raise ApiError("Chunk unavailable for this revision.", 404)
        return jsonify(detail)
    offset = max(0, min(request.args.get("offset", 0, type=int), 2**31))
    result = knowledge.preview(scope, config)
    if result["summary_failures"]:
        result["last_failure"] = knowledge.db.last_failure(scope, config)
    result["can_increase_budget"] = may_increase_budget(identity, token)
    result["provider_configured"] = bool((os.getenv("OPENAI_API_KEY") or "").strip())
    result["matching_chunks"], result["items"] = knowledge.db.chunk_page(
        scope, config, request.args.get("q", "").strip()[:200],
        request.args.get("summarized") == "1", offset,
    )
    return jsonify(result)


@app.route("/")
@app.route("/context-retrieval")
@app.route("/context-retrieval/<path:_>")
def index(_=None):
    return send_from_directory(FRONTEND_DIST, "index.html")


@app.route("/assets/<path:name>")
def assets(name):
    return send_from_directory(FRONTEND_DIST / "assets", name)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "4173")))
