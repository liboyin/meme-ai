# Meme Organiser

Meme Organiser is a local-first meme library built with FastAPI, React, Vite, and SQLite. Images are stored directly in SQLite as BLOBs, fuzzy search runs fully offline, and AI search only needs network access for the configured OpenAI-compatible multimodal provider.

[DESIGN.md](DESIGN.md) owns the requirements, the architecture, the dataflow, and the design decisions.

## Limitations

- **pHash sort is lexicographic.** The gallery can order by perceptual hash, but this sorts the hash as text. It only weakly correlates with visual similarity and is not a true nearest-neighbour ordering.
- **AI search inherits fuzzy-search recall.** AI search re-ranks the FTS5 shortlist, so a purely semantic query with zero token overlap against any meme's text yields an empty shortlist and therefore no results. Lifting this ceiling would require a separate embeddings index.

## Prerequisites

- Python 3.15+
- Node.js 26+
- GNU `make`, to run all checks with `scripts/run-gates.sh`
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/)

## Setup

1. Copy the env template:

```bash
cp .env.example .env
```

2. Install backend dependencies with `uv`:

```bash
# Development (includes pytest, mypy, ruff, ipython):
uv sync --group dev

# Production (runtime dependencies only):
uv sync
```

`default-groups = []` is set intentionally so a bare `uv sync` produces a minimal production install. The `--group dev` flag is always required to run tests or linting.

3. Install frontend dependencies:

```bash
cd frontend
npm install
cd ..
```

## Run The App

Start the FastAPI server from the repo root:

```bash
uv run uvicorn backend.main:app --reload
```

In a second terminal, start the analysis worker:

```bash
uv run python -m backend.app.worker
```

In a third terminal, start the Vite frontend:

```bash
cd frontend
npm run dev
```

Then open `http://localhost:5173` in your browser.

The frontend uses the Vite proxy, so the browser talks to `/api/...` directly during development. Set `VITE_API_PROXY_TARGET` (default `http://127.0.0.1:8000`) to point the proxy at another backend URL.

The devcontainer starts with `.env` loaded through Docker's `--env-file` option. Rebuild or reopen the container after changing `.env` so the container receives the updated environment variables.

## Run With Docker Compose

For a production-style deployment, `docker-compose.yml` builds three services from the multi-stage `Dockerfile.backend` and `Dockerfile.frontend` images:

- `backend` — the FastAPI app (Uvicorn on port 8000, published only on `127.0.0.1` for debugging).
- `worker` — the standalone analysis worker, sharing the database volume with the backend.
- `frontend` — nginx serving the built React app on port **80** and reverse-proxying `/api/` to the backend.

```bash
cp .env.example .env   # optional; set OPENAI_API_KEY for AI features
docker compose up --build
```

Then open `http://localhost` (port 80). Notes:

- The `.env` file is optional (`required: false` in `docker-compose.yml`, which requires Docker Compose 2.24.0 or later), so offline browsing, uploads, and fuzzy search start even without `.env`.

- The SQLite database is stored in the named volume `meme_data` (mounted at `/data`), so memes persist across restarts. `DB_PATH=/data/memes.db` is set for both backend and worker.
- nginx allows uploads up to 250 MB (`client_max_body_size`) to cover a full 100-file × 2 MB batch. The browser talks to the same origin, so no CORS is involved in this deployment.
- All services use `restart: unless-stopped`, and the worker and frontend wait for the backend's healthcheck, so a crashed worker is restarted automatically.

## Back Up And Restore

The database holds the only copy of your images. This command exports the library that `DB_PATH` names to a new folder, while the app keeps running:

```bash
uv run python -m backend.app.export ~/meme-backup
```

The folder holds these parts:

- `images/`: every original image, named after its ID.
- `metadata.json`: the metadata of every meme, with its image file and its `sha256`. The export writes this file last, so a folder without it is incomplete.
- `memes.db`: a snapshot of the database, from which you restore.

To restore, stop the backend and the worker, and put the snapshot in place of the database. Set `db` to the database that the app uses, which is the value of `DB_PATH` in the environment or in `.env`. The default is `memes.db`:

```bash
(
  set -e
  db=memes.db
  mkdir replaced
  for file in "$db" "$db-wal" "$db-shm"; do
    if [ -e "$file" ]; then mv "$file" replaced/; fi
  done
  cp ~/meme-backup/memes.db "$db"
)
```

The steps move the current database to `replaced/`, if there is one. SQLite keeps recent changes in the `-wal` and `-shm` files. They move too, because SQLite could otherwise apply old changes to the restored file and damage it. Delete `replaced/` once the app shows your library again. If `replaced/` exists before you start, the steps stop and change nothing.

With Docker Compose, export inside the container and stream the result into a new folder:

```bash
(
  set -e -o pipefail
  mkdir meme-backup
  docker compose exec -T backend sh -ec '
    temporary=$(mktemp -d)
    trap "rm -r $temporary" EXIT
    python -m backend.app.export "$temporary/export" >&2
    mv "$temporary/export/metadata.json" "$temporary/export/metadata.json.partial"
    tar -C "$temporary/export" -cf - images memes.db metadata.json.partial
  ' | tar -C meme-backup -xf -
  mv meme-backup/metadata.json.partial meme-backup/metadata.json
)
```

`metadata.json` gets its name only after the whole transfer succeeds, so a folder without it is incomplete here too. If `mkdir` fails, `meme-backup` can hold an earlier backup. Keep it, and use another name.

To restore into the volume, stream the snapshot into a container, which may lack the permission to read your files. The steps move the current database only after SQLite has checked the snapshot, and the services start only if the restore succeeds:

```bash
(
  set -e
  docker compose stop backend worker
  docker compose run --rm --no-deps -T backend sh -ec '
    db=/data/memes.db
    temporary=$(mktemp -d /data/restore.XXXXXX)
    trap "rm -r $temporary" EXIT
    cat > "$temporary/memes.db"
    python -c "import os, sqlite3
db = sqlite3.connect(\"$temporary/memes.db\")
db.execute(\"SELECT id FROM memes\")
[page_size] = db.execute(\"PRAGMA page_size\").fetchone()
assert os.path.getsize(\"$temporary/memes.db\") % page_size == 0, \"The snapshot is cut.\"
assert db.execute(\"PRAGMA quick_check\").fetchone() == (\"ok\",), \"The snapshot is damaged.\""
    mkdir /data/replaced
    for file in "$db" "$db-wal" "$db-shm"; do
      if [ -e "$file" ]; then mv "$file" /data/replaced/; fi
    done
    mv "$temporary/memes.db" "$db"
  ' < meme-backup/memes.db
  docker compose up -d
)
```

Once the app shows your library again, delete the old files with `docker compose exec backend rm -r /data/replaced`.

## Tests And Linting

One command runs every check, and CI runs the same command:

```bash
scripts/run-gates.sh
```

It checks the shared workflow files and the documentation. It then runs Ruff, mypy, and pytest for the backend, and ESLint, Vitest, and the production build for the frontend. Each source file and the project must reach 90% on every coverage metric.

During development, run a single check:

```bash
uv run --group dev pytest
uv run --group dev mypy backend
npm --prefix frontend run test
```

`scripts/update-all-dependencies.sh` moves the Python and npm packages to the latest versions that `pyproject.toml` and `frontend/package.json` allow, and runs the gates. Use this script rather than running the synced `scripts/update-dependencies.sh` directly, because `default-groups = []` causes bare `uv sync --locked` to remove development tools from `.venv`. [tests/README.md](tests/README.md) describes how to write tests.

## Dev Container

The dev container installs the GitHub CLI, Claude Code, Codex, and Antigravity CLI. The volumes `meme-ai_dev_persist` and `meme-ai_dev_gemini` keep their logins and sessions across rebuilds. Sign in to the GitHub CLI once:

```bash
gh auth login --git-protocol ssh --skip-ssh-key
```

Git in the container uses the SSH agent of the host, which VS Code forwards. The container never holds your key files. Before you open the container, check on the host that `ssh-add -l` lists your key, and add it with `ssh-add` if it does not.

## Search Modes

Fuzzy search uses SQLite FTS5 with BM25 ranking. It is fast, local, and great when the text you type overlaps with filenames, descriptions, references, use cases, or tags.

AI search first gathers a fuzzy shortlist, then asks the configured multimodal LLM to score those candidates in chunks of 15. It is slower, but it helps when the best meme is semantically related even if the wording does not match.

## Notes

- If `OPENAI_API_KEY` is missing, the backend still starts, uploads still work, and LLM-dependent features return a `503` response with the required `llm_unavailable` body.
- If the LLM provider fails for a whole AI search, the search shows an error (HTTP 502 with the code `llm_failed`). The log of the backend names the cause.
- Image fixtures under `assets/` cover valid uploads and validation failures for quick manual testing.

## License

Copyright (C) 2026 Libo Yin. Meme Organiser is licensed under the [GNU Affero General Public License v3.0 or later](LICENSE) (`AGPL-3.0-or-later`).

You may use, modify, and redistribute the software, but any distributed **or network-accessible** modified version must make its complete corresponding source available to users under the same license. Because Meme Organiser is intended to be served over a network, anyone hosting a modified copy should expose a link to the corresponding source (AGPLv3 §13). The canonical source lives at <https://github.com/liboyin/meme-ai>.
