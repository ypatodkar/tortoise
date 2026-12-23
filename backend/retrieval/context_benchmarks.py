"""Read-only access to the offline context-retrieval benchmark's results."""

import gzip
import json
import re
from pathlib import Path

from flask import Blueprint, jsonify

NAME = re.compile(r"[A-Za-z0-9_][\w.-]*")


def routes(directory, authorize=lambda: None, confirmation=None, rescore=None):
    """Two optional runs are served beside the main report: `confirmation`, the workdir of the
    held-out confirmation run (default: the sibling `work-confirm`), and `rescore`, the workdir of
    the main run re-scored with added strategies from cached answers (default: `work-pprjev`)."""
    bp = Blueprint("context_benchmarks", __name__)
    root = Path(directory)
    extra = Path(confirmation) if confirmation else root.parent / "work-confirm"
    again = Path(rescore) if rescore else root.parent / "work-pprjev"

    def optional(path):
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    def unreadable():
        return jsonify(error="The benchmark results could not be read. Generate the report again."), 500

    @bp.get("/api/benchmarks/context-retrieval")
    def context_retrieval():
        authorize()
        try:
            report = json.loads((root / "report.json").read_text())
        except FileNotFoundError:
            return jsonify(report=None)
        except (OSError, ValueError):
            return unreadable()
        try:
            return jsonify(report=report, confirmation=optional(extra / "report.json"),
                           rescore=optional(again / "report.json"))
        except (OSError, ValueError):
            return unreadable()

    @bp.get("/api/benchmarks/context-retrieval/<run>/<instance>")
    def inspect(run, instance):
        authorize()
        if not NAME.fullmatch(run) or not NAME.fullmatch(instance):
            return jsonify(error="This change is not in the benchmark results."), 404
        found = [d / "inspect" / run / f"{instance}.json.gz" for d in (root, extra, again)]
        path = next((p for p in found if p.is_file()), None)
        if path is None:
            return jsonify(error="This change is not in the benchmark results."), 404
        try:
            return jsonify(instance=json.loads(gzip.decompress(path.read_bytes())))
        except (OSError, EOFError, ValueError):
            return unreadable()

    return bp
