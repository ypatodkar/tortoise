"""Receive GitHub App events and route PR revisions to the local review queue."""
import hashlib
import hmac
import json
import os
import re
import sqlite3
from contextlib import closing
from uuid import UUID

from flask import Blueprint, current_app, jsonify, request

from . import PROJECT_ROOT


gateway = Blueprint("gateway", __name__)
ACTIONS = {"opened", "reopened", "synchronize"}


def database_path():
    configured = os.getenv("TORTOISE_QUEUE_DB") or os.getenv("BRANCHLINE_QUEUE_DB") or "instance/webhooks.sqlite3"
    return PROJECT_ROOT / configured


def initialize(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=3)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS deliveries (
                id INTEGER PRIMARY KEY,
                delivery_id TEXT NOT NULL UNIQUE,
                installation_id INTEGER NOT NULL,
                repository_id INTEGER NOT NULL,
                pr_number INTEGER NOT NULL,
                base_sha TEXT NOT NULL,
                head_sha TEXT NOT NULL,
                action TEXT NOT NULL,
                received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                processed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS pending_deliveries
                ON deliveries(id) WHERE processed_at IS NULL;
            CREATE INDEX IF NOT EXISTS delivery_revision
                ON deliveries(repository_id, pr_number, head_sha, base_sha);
            CREATE TABLE IF NOT EXISTS review_targets (
                installation_id INTEGER NOT NULL,
                repository_id INTEGER NOT NULL,
                pr_number INTEGER NOT NULL,
                base_sha TEXT NOT NULL,
                head_sha TEXT NOT NULL,
                ready_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (installation_id, repository_id, pr_number, base_sha, head_sha)
            );
        """)


def positive_id(value):
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise ValueError("Invalid GitHub identifier")
    return value


def commit_sha(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", value):
        raise ValueError("Invalid commit SHA")
    return value.lower()


@gateway.post("/webhooks/github")
def receive():
    secret = current_app.config.get("GITHUB_WEBHOOK_SECRET")
    if not secret:
        return jsonify(error="Webhook secret is not configured."), 503
    body = request.get_data()
    signature = request.headers.get("X-Hub-Signature-256", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        return jsonify(error="Invalid webhook signature."), 403
    event = request.headers.get("X-GitHub-Event")
    try:
        delivery = str(UUID(request.headers.get("X-GitHub-Delivery", "")))
        payload = json.loads(body)
        if not event or not isinstance(payload, dict):
            raise ValueError()
    except (ValueError, RecursionError):
        return jsonify(error="Invalid delivery headers or JSON object."), 400
    if event == "ping":
        return jsonify(status="pong")
    if event != "pull_request":
        return jsonify(status="ignored")
    action = payload.get("action")
    if not isinstance(action, str) or not action:
        return jsonify(error="Missing pull request action."), 400
    if action not in ACTIONS:
        return jsonify(status="ignored")
    try:
        pr = payload["pull_request"]
        values = (delivery, positive_id(payload["installation"]["id"]),
                  positive_id(payload["repository"]["id"]), positive_id(payload["number"]),
                  commit_sha(pr["base"]["sha"]), commit_sha(pr["head"]["sha"]), action)
    except (KeyError, TypeError, ValueError):
        return jsonify(error="Incomplete GitHub App pull request delivery."), 400

    path = current_app.config["QUEUE_DB"]
    try:
        initialize(path)
        with closing(sqlite3.connect(path, timeout=3)) as db, db:
            added = db.execute("""
                INSERT INTO deliveries
                    (delivery_id, installation_id, repository_id, pr_number, base_sha, head_sha, action)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(delivery_id) DO NOTHING
            """, values).rowcount
    except (sqlite3.Error, OSError):
        current_app.logger.exception("Could not persist webhook delivery")
        return jsonify(error="Queue unavailable. Redeliver this event."), 503
    return (jsonify(status="queued"), 202) if added else (jsonify(status="already_received"), 200)


def process_next(db):
    # Claim, hand off to the review queue, and acknowledge in one transaction.
    # A process crash before commit leaves the delivery available to any worker.
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT id, installation_id, repository_id, pr_number, base_sha, head_sha
            FROM deliveries WHERE processed_at IS NULL ORDER BY id LIMIT 1
        """).fetchone()
        if row is None:
            return False
        db.execute("""
            INSERT INTO review_targets (installation_id, repository_id, pr_number, base_sha, head_sha)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
        """, row[1:])
        db.execute("UPDATE deliveries SET processed_at = CURRENT_TIMESTAMP WHERE id = ?", (row[0],))
    return True


def revision_statuses(path, pulls):
    """Only look up revisions that the authenticated user's GitHub API call returned."""
    if not pulls or not path.is_file():
        return {}
    statuses = {}
    with closing(sqlite3.connect(path, timeout=3)) as db:
        for pr in pulls:
            base = pr["base"]
            row = db.execute("""
                SELECT MAX(processed_at IS NOT NULL) FROM deliveries
                WHERE repository_id = ? AND pr_number = ? AND head_sha = ? AND base_sha = ?
            """, (base["repo"]["id"], pr["number"], pr["head"]["sha"], base["sha"])).fetchone()
            if row[0] is not None:
                statuses[pr["number"]] = "ready" if row[0] else "queued"
    return statuses
