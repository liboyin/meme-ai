#! /bin/bash
# The gates: CI, the main agent and the review procedure run this script and nothing else.
set -euo pipefail
CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
.agents/tools/sync.py --check
.agents/tools/check_docs.py
# uv gives each checkout its own venv, so a gate worktree never tests with the packages of another checkout.
uv run --locked --group dev ruff check .
# The remaining gates do not depend on one another, so make runs them at the same time. It prints the output of
# each gate in one piece, runs the others to the end after a failure, and then fails.
# An inherited option of make, such as -i, could hide a failure.
exec env -u MAKEFLAGS -u GNUMAKEFLAGS make --jobs --keep-going --output-sync=target --no-print-directory --file=- <<'MAKEFILE'
.PHONY: gates types backend lint coverage build
gates: types backend lint coverage build

types:
	uv run --locked --group dev mypy backend

# The project is not an installed package, so the coverage gate finds it through PYTHONPATH.
backend:
	PYTHONPATH="$$PWD" uv run --locked --group dev .agents/tools/check_coverage.py

# make installs the packages only if the folder does not exist.
frontend/node_modules:
	npm ci --prefix frontend

lint: frontend/node_modules
	npm --prefix frontend run lint

coverage: frontend/node_modules
	npm --prefix frontend run test:coverage

build: frontend/node_modules
	npm --prefix frontend run build
MAKEFILE
