"""Read-only access to the offline context-retrieval benchmark's results."""

import gzip
import json
import re
from pathlib import Path

from flask import Blueprint, jsonify

NAME = re.compile(r"[A-Za-z0-9_][\w.-]*")


def routes(directory, authorize=lambda: None):
    bp = Blueprint("context_benchmarks", __name__)
    root = Path(directory)

    def unreadable():
        return jsonify(error="The benchmark results could not be read. Generate the report again."), 500

    @bp.get("/api/benchmarks/context-retrieval")
    def context_retrieval():
        authorize()
        try:
            return jsonify(report=json.loads((root / "report.json").read_text()))
        except FileNotFoundError:
            return jsonify(report=None)
        except (OSError, ValueError):
            return unreadable()

    @bp.get("/api/benchmarks/context-retrieval/<run>/<instance>")
    def inspect(run, instance):
        authorize()
        if not NAME.fullmatch(run) or not NAME.fullmatch(instance):
            return jsonify(error="This change is not in the benchmark results."), 404
        try:
            data = gzip.decompress((root / "inspect" / run / f"{instance}.json.gz").read_bytes())
            return jsonify(instance=json.loads(data))
        except FileNotFoundError:
            return jsonify(error="This change is not in the benchmark results."), 404
        except (OSError, EOFError, ValueError):
            return unreadable()

    return bp
