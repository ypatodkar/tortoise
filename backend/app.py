"""Branchline's same-origin API and React application server."""
import base64
import hashlib
import os
import secrets
import sqlite3
import time
from threading import Lock
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, request, send_from_directory

from observability.tracing import Operation, Outcome, configure, operation
from . import PROJECT_ROOT
from .demo import REPOS, pulls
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
ORIGIN = os.getenv("APP_ORIGIN", "http://127.0.0.1:4173").rstrip("/")
CALLBACK = ORIGIN + "/auth/callback"
CLIENT = os.getenv("GITHUB_CLIENT_ID")
SECRET = os.getenv("GITHUB_CLIENT_SECRET")
COOKIE = "branchline_session"
PAGE_SIZE = 6
sessions = {}
lock = Lock()


def session():
    sid = request.cookies.get(COOKIE, "")
    with lock:
        now = time.time()
        for key in [k for k, v in sessions.items() if v["expires"] <= now]:
            sessions.pop(key, None)
        return sessions.get(sid, {})


def issue(response, data, ttl):
    sid = secrets.token_urlsafe(32)
    session()  # Expire abandoned sessions on new connections as well as reads.
    with lock:
        sessions.pop(request.cookies.get(COOKIE, ""), None)
        sessions[sid] = {**data, "expires": time.time() + ttl}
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
        with lock:
            if sessions.pop(request.cookies.get(COOKIE), None) is None:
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
        return issue(redirect("/"), {"token": token, "user": user["login"]}, 8 * 3600)


@app.post("/auth/logout")
def logout():
    with operation(Operation.LOGOUT) as auth:
        if request.headers.get("Origin", ORIGIN) != ORIGIN or request.headers.get("X-Branchline") != "1":
            auth.outcome = Outcome.REJECTED
            raise ApiError("Invalid request.", 403)
        with lock:
            sessions.pop(request.cookies.get(COOKIE), None)
        response = jsonify(ok=True)
        response.delete_cookie(COOKIE)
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
    with operation(Operation.REPOSITORIES) as listing:
        token = access_token()
        listing.demo = not token
        if not token:
            listing.item_count = len(REPOS)
            return jsonify(items=REPOS, more=False)
        page = max(1, request.args.get("page", 1, type=int))
        rows, links = github("/user/repos", token, params={"per_page": 100, "page": page, "sort": "pushed"})
        listing.item_count = len(rows)
        return jsonify(items=[{"name": r["full_name"], "description": r["description"], "private": r["private"]} for r in rows], more="next" in links)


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
    with operation(Operation.PULL_REQUESTS) as listing:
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


@app.route("/")
def index():
    return send_from_directory(FRONTEND_DIST, "index.html")


@app.route("/assets/<path:name>")
def assets(name):
    return send_from_directory(FRONTEND_DIST / "assets", name)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "4173")))
