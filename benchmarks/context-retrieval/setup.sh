#!/usr/bin/env bash
# Builds the pinned, patched diffctx and downloads ContextBench Verified.
set -euo pipefail
cd "$(dirname "$0")"
WORK="${CONTEXT_BENCH_DIR:-$PWD/work}"
[ -x .venv/bin/python ] && PYTHON=.venv/bin/python
PYTHON="${PYTHON:-python3}"
DIFFCTX_SHA=8e976cfab7f5821ab58e1dd0ad3fc00f2beece3c  # tag paper-v2
DATASET_SHA=1436c28a8eb95496da4ea69ad458b9f8a8eb7d61
DATASET_SHA256=e9dcfd504cbfb849ac815a79040c793d0d92f94eecc9b5a4ee3e1445a2f8a791

"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python 3.11+ is required (set PYTHON=...)" >&2; exit 1; }
command -v cargo >/dev/null || { echo "Rust is required: https://rustup.rs" >&2; exit 1; }
mkdir -p "$WORK"
[ -x .venv/bin/python ] || "$PYTHON" -m venv .venv
.venv/bin/python -m pip install --quiet --requirement requirements.txt
# Local embedding model and statistics; Aider needs `uv` (https://docs.astral.sh/uv/) on PATH.
[ "${SKIP_LOCAL_MODELS:-0}" = 1 ] || .venv/bin/python -m pip install --quiet --requirement requirements-local.txt
command -v uv >/dev/null || echo "Note: uv is not installed, so the aider strategy will fail. https://docs.astral.sh/uv/" >&2

DATASET="$WORK/contextbench_verified.parquet"
checksum() { .venv/bin/python -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }
if [ ! -f "$DATASET" ]; then
  curl -fsSL --retry 3 -o "$DATASET.tmp" "https://raw.githubusercontent.com/EuniAI/ContextBench/$DATASET_SHA/data/contextbench_verified.parquet"
  mv "$DATASET.tmp" "$DATASET"
fi
[ "$(checksum "$DATASET")" = "$DATASET_SHA256" ] || { echo "Dataset checksum mismatch: $DATASET" >&2; exit 1; }

STAMP="$DIFFCTX_SHA $(checksum diffctx/export-rankings.patch)"
if [ "$(cat .venv/diffctx.stamp 2>/dev/null)" != "$STAMP" ]; then
  BUILD="$(mktemp -d)"
  trap 'rm -rf "$BUILD"' EXIT
  git -C "$BUILD" init --quiet
  git -C "$BUILD" fetch --quiet --depth 1 https://github.com/nikolay-e/diffctx.git "$DIFFCTX_SHA"
  git -C "$BUILD" checkout --quiet FETCH_HEAD
  git -C "$BUILD" apply "$PWD/diffctx/export-rankings.patch"
  # Unwinding turns a native panic into a Python error for that instance only.
  export CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8 CARGO_PROFILE_RELEASE_PANIC=unwind
  VIRTUAL_ENV="$PWD/.venv" PATH="$PWD/.venv/bin:$PATH" maturin build --release \
    --interpreter .venv/bin/python --manifest-path "$BUILD/diffctx/Cargo.toml" --out "$BUILD/wheels"
  .venv/bin/python -m pip install --quiet --force-reinstall --no-deps "$BUILD"/wheels/*.whl
  rm -rf "$BUILD"
  echo "$STAMP" > .venv/diffctx.stamp
fi
.venv/bin/python -I -c 'from diffctx import _diffctx; _diffctx.export_rankings'
echo "Ready. Try: .venv/bin/python -m context_retrieval run --config configs/smoke.toml"
