#!/usr/bin/env bash
set -euo pipefail
CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

usage() {
  cat <<'EOF'
Usage: scripts/update-all-dependencies.sh [--commit]

Upgrade uv.lock and frontend/package-lock.json to the latest versions that
pyproject.toml and frontend/package.json allow, reinstall dependencies, and run
the gates. If a step fails, the changes stay in the working tree.

A new major version needs an edit of those two files. These commands list them:
  uv tree --group dev --outdated --depth 1
  npm outdated --prefix frontend

Options:
  --commit    Create a git commit for the updated lockfiles if checks pass
  -h, --help  Show this help message
EOF
}

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing required command: $1" >&2
    exit 1
  fi
}

commit_changes=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --commit)
      commit_changes=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
  shift
done

require_cmd git
require_cmd uv
require_cmd npm

if [[ -n "$(git status --porcelain)" ]]; then
  echo "Working tree must be clean before updating dependencies." >&2
  exit 1
fi

echo "Upgrading uv.lock to the latest compatible versions..."
uv lock --upgrade

echo "Syncing backend development dependencies from uv.lock..."
uv sync --locked --group dev

echo "Upgrading frontend/package-lock.json to the latest compatible versions..."
# The flags override the user's npm settings, which could change package.json or skip the lockfile.
npm update --prefix frontend --no-save --package-lock

echo "Running the gates..."
scripts/run-gates.sh

if [[ -z "$(git status --porcelain)" ]]; then
  echo "The gates passed. No dependency changes were produced."
  exit 0
fi

if (( commit_changes )); then
  git add uv.lock frontend/package-lock.json
  git commit -m "chore: updated dependencies on ($(date -u +%Y-%m-%d))"
  echo "Created git commit for updated dependencies."
else
  echo "The gates passed. Review and commit these changes:"
  git status --short
fi
