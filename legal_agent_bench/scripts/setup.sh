#!/usr/bin/env bash
# Set up legal_agent_bench: vendor harvey-labs (pinned), create the uv env, and
# check host prerequisites (pandoc; podman is optional with --no-sandbox).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE"

HARVEY_REPO="https://github.com/harveyai/harvey-labs"
HARVEY_PIN="38936c4f07aa20c84b79abff7b4ad82d1f5902a9"
VENDOR_DIR="vendor/harvey-labs"

echo "== Vendoring harvey-labs (pinned ${HARVEY_PIN:0:10}) =="
if [ ! -d "$VENDOR_DIR/.git" ]; then
  mkdir -p vendor
  git clone "$HARVEY_REPO" "$VENDOR_DIR"
fi
git -C "$VENDOR_DIR" fetch --depth 1 origin "$HARVEY_PIN" 2>/dev/null || git -C "$VENDOR_DIR" fetch origin
git -C "$VENDOR_DIR" checkout -q "$HARVEY_PIN" 2>/dev/null || \
  echo "  (could not pin to $HARVEY_PIN; using current checkout $(git -C "$VENDOR_DIR" rev-parse --short HEAD))"

echo "== Creating uv env (Python 3.13) =="
uv venv --python 3.13
uv sync

echo "== Checking host prerequisites =="
if command -v pandoc >/dev/null 2>&1; then
  echo "  pandoc: $(pandoc --version | head -1)"
else
  echo "  pandoc: MISSING — required for .docx read + judge scoring."
  echo "          macOS: brew install pandoc   |   linux: apt-get install pandoc"
fi
if command -v podman >/dev/null 2>&1; then
  echo "  podman: $(podman --version)"
else
  echo "  podman: not installed — runs require --no-sandbox (host mode)."
fi

echo
echo "Done. Set HF_TOKEN + ANTHROPIC_API_KEY in ../.env, then:"
echo "  uv run python run_task.py --task real-estate/extract-psa-key-terms/scenario-01 --no-sandbox"
