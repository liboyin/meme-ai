#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/.." && pwd)"

cd "${repo_root}"
install -d -m 700 "${GH_CONFIG_DIR}" "${CLAUDE_CONFIG_DIR}" "${CODEX_HOME}"

uv sync --locked --group dev
npm ci --prefix frontend

# This runs last, so that a failed download hides no other step.
scripts/install-agent-clis.sh
