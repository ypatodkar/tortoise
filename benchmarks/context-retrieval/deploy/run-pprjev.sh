#!/usr/bin/env bash
# Re-score the expansion run with PPR + Jev from cached Jev answers (configs/expansion500-pprjev.toml).
# Copies the prepared files and Jev cache from work/ into work-pprjev/ so work/ is never written.
set -euo pipefail
cd "$(dirname "$0")/.."
CONFIG=configs/expansion500-pprjev.toml
WORK=work-pprjev
PY=.venv/bin/python
mkdir -p "$WORK"
for f in contextbench_verified.parquet embeddings.sqlite3 jev-cache.sqlite3; do
  [ -f "$WORK/$f" ] || cp "work/$f" "$WORK/"
done
for d in candidates extra gold; do
  [ -d "$WORK/$d" ] || cp -r "work/$d" "$WORK/"
done
$PY -m context_retrieval prepare --config "$CONFIG" --workdir "$WORK"
$PY -m context_retrieval freeze --config "$CONFIG" --workdir "$WORK"
$PY -m context_retrieval run --config "$CONFIG" --workdir "$WORK"
echo "Report: $WORK/report.md"
