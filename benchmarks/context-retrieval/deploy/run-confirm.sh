#!/usr/bin/env bash
# Confirmation run for PPR + Jev on the 249 held-out changes (configs/confirm249.toml).
# Run from benchmarks/context-retrieval after ./deploy/bootstrap-ubuntu.sh, inside tmux, with
# TYPESAFE_API_KEY in .env. Resumable: run it again after an interruption.
# Optional: S3_URI=s3://bucket/prefix uploads the results at the end.
set -euo pipefail
cd "$(dirname "$0")/.."
CONFIG=configs/confirm249.toml
WORK=work-confirm
PY=.venv/bin/python
mkdir -p "$WORK"
if [ ! -f "$WORK/contextbench_verified.parquet" ]; then
  cp work/contextbench_verified.parquet "$WORK/"
fi
$PY -m context_retrieval prepare --config "$CONFIG" --workdir "$WORK"
$PY -m context_retrieval estimate --config "$CONFIG" --workdir "$WORK" | tail -3
$PY -m context_retrieval freeze --config "$CONFIG" --workdir "$WORK"
$PY -m context_retrieval run --config "$CONFIG" --workdir "$WORK"
if [ -n "${S3_URI:-}" ]; then
  $PY -m context_retrieval upload --config "$CONFIG" --workdir "$WORK" --s3-uri "$S3_URI"
fi
echo "Report: $WORK/report.md"
