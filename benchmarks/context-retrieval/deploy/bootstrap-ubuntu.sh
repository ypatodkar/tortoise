#!/usr/bin/env bash
# Prepares an existing Ubuntu 24.04 instance. Creates no AWS resources.
set -euo pipefail
cd "$(dirname "$0")/.."
sudo apt-get update -q
sudo apt-get install -yq build-essential curl git python3-venv tmux unzip
if ! command -v cargo >/dev/null && [ ! -x "$HOME/.cargo/bin/cargo" ]; then
  curl --proto '=https' --tlsv1.2 -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal
fi
export PATH="$HOME/.cargo/bin:$PATH"
if ! command -v aws >/dev/null; then
  TEMP="$(mktemp -d)"
  curl -fsSL -o "$TEMP/aws.zip" "https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip"
  unzip -q "$TEMP/aws.zip" -d "$TEMP"
  sudo "$TEMP/aws/install"
  rm -rf "$TEMP"
fi
./setup.sh
