#! /bin/bash
# Check that the stack is ready for the user acceptance tests, then empty its disposable database.
# UAT_SETUP.md describes how to start the stack. The script never reads the API key or .env.
set -euo pipefail
CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# The UAT documents use the default ports. The variables exist for the tests of this script.
backend_url="${UAT_BACKEND_URL:-http://localhost:8000}"
frontend_url="${UAT_FRONTEND_URL:-http://localhost:5173}"

fail() {
  echo "prepare-uat: $1" >&2
  exit 1
}

# The tests delete every meme, so only a database that is named for them qualifies. The name is checked
# after links are resolved, and -ef also recognizes a hard link to the user's library.
[ -n "${DB_PATH:-}" ] || fail "set DB_PATH to a disposable database, such as /tmp/meme_uat.db"
db="$(realpath -m -- "$DB_PATH")"
if [[ "$(basename -- "$db")" != meme_uat*.db ]] || [ "$db" -ef memes.db ]; then
  fail "refusing $db: a disposable database is a file named meme_uat*.db that does not link to memes.db"
fi
[ -f "$db" ] || fail "$db does not exist: start the backend with this DB_PATH first"

# Each worker's environment is only searched for DB_PATH, and nothing of it is printed.
worker_ready() {
  local pid
  for pid in $(pgrep -f '^[^ ]*python[0-9.]* -m backend\.app\.worker'); do
    grep -qzFx -- "DB_PATH=$DB_PATH" "/proc/$pid/environ" 2>/dev/null && return 0
  done
  return 1
}
worker_ready || fail "no worker runs with DB_PATH=$DB_PATH: start python -m backend.app.worker with the same value"

browsers="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}"
chromium="$(find "$browsers" -path '*/chromium-*/chrome-linux*/chrome' 2>/dev/null | sort -V | tail -n 1)" || true
[ -n "$chromium" ] || fail "no Chromium in $browsers: run npx playwright install chromium --with-deps"

python3 - "$db" "$backend_url" "$frontend_url" <<'PYTHON'
import secrets
import sqlite3
import sys
import urllib.error
import urllib.request

db_path, backend_url, frontend_url = sys.argv[1:]


def fail(message):
    sys.exit(f"prepare-uat: {message}")


def call(url, body=None):
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except OSError as error:
        fail(f"no answer from {url}: {error}")


db = sqlite3.connect(db_path)
# A probe row in the file shows whether the running services use this database. The status "done" keeps
# the worker away from it.
token = secrets.token_hex(32)
with db:
    probe_id = db.execute(
        "INSERT INTO memes (filename, mime_type, sha256, phash, image_data, uploaded_at, analysis_status)"
        " VALUES ('uat-probe', 'image/png', ?, '', x'', '', 'done')",
        (token,),
    ).lastrowid
try:
    for service, url in (("backend", backend_url), ("frontend", frontend_url)):
        _, answer = call(f"{url}/api/memes/{probe_id}")
        if token.encode() not in answer:
            fail(f"the {service} at {url} does not use {db_path}")
finally:
    with db:
        db.execute("DELETE FROM memes WHERE id = ?", (probe_id,))

# An empty query matches no meme, so the backend answers without a call to the LLM provider.
status, _ = call(f"{backend_url}/api/search/llm", b'{"query": ""}')
if status not in (200, 503):
    fail(f"the backend answered an AI search with status {status}")

# This deletes from the file and not through the API, so it cannot reach any other database.
with db:
    deleted = db.execute("DELETE FROM memes").rowcount
db.close()
print(f"The stack is ready. Deleted {deleted} memes from {db_path}.")
if status == 200:
    print("Lane A: the backend has an API key. The run calls the real LLM provider and costs money.")
else:
    print("Lane B: the backend has no API key.")
PYTHON

echo "Chromium: $chromium"
if ! [ /opt/google/chrome/chrome -ef "$chromium" ]; then
  echo "The Playwright MCP server looks for Chrome in /opt/google/chrome. To link Chromium there, run:"
  echo "  sudo mkdir -p /opt/google/chrome && sudo ln -sf '$chromium' /opt/google/chrome/chrome"
fi
