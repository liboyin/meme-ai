#! /bin/bash
# The gates: CI, the main agent and the review procedure run this script and nothing else.
set -euo pipefail
CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
.agents/tools/sync.py --check
.agents/tools/check_docs.py
# uv gives each checkout its own venv, so a gate worktree never tests with the packages of another checkout.
uv run --locked --group dev ruff check .
uv run --locked --group dev mypy backend
# The project is not an installed package, so the coverage gate finds it through PYTHONPATH.
PYTHONPATH="$PWD" uv run --locked --group dev .agents/tools/check_coverage.py
[ -d frontend/node_modules ] || npm ci --prefix frontend
npm --prefix frontend run lint
npm --prefix frontend run test:coverage
npm --prefix frontend run build
