# Meme Organiser

Meme Organiser is a local-first meme library built with FastAPI, React, Vite, and SQLite. Images are stored directly in SQLite as BLOBs, fuzzy search runs fully offline, and AI search only needs network access for the configured OpenAI-compatible multimodal provider.

## Architecture

- `backend/` contains the FastAPI app, SQLite repository, database initialisation, image validation, perceptual hashing, the OpenAI-compatible LLM client, and a standalone analysis worker.
- `frontend/` contains the React/Vite app for upload, browsing, sorting, metadata editing, fuzzy search, and AI-assisted search.
- Runtime configuration comes from environment variables or `.env`; `DB_PATH` selects the SQLite database path and the `OPENAI_*` variables configure the multimodal provider.
- The Vite dev server proxies `/api/...` to FastAPI, so the frontend can use the same API paths in development that it expects in production-style routing.

## Dataflow

1. The user uploads up to 100 PNG, JPEG, or WEBP files (max 2 MB each) through the frontend.
2. FastAPI validates file size, detected image type, and animation status off the event loop, then stores accepted image bytes in SQLite with `sha256`, perceptual hash, a downscaled WEBP thumbnail, upload time, and pending analysis status.
3. A separate worker process claims a batch of pending rows from SQLite, asks the configured multimodal LLM for searchable metadata concurrently, then stores the description, references, use cases, and tags. If the LLM is unavailable or fails, the meme remains usable with an error status; a meme that repeatedly crashes the worker is abandoned after a few attempts.
4. SQLite FTS5 indexes completed searchable fields. Fuzzy search queries FTS5 directly; AI search first gathers a fuzzy shortlist and then asks the LLM to re-rank candidates.
5. The gallery renders cached thumbnails while the detail view serves the original; both are served with long-lived `Cache-Control`/`ETag` headers so repeated browsing does not re-fetch image bytes.
6. The frontend polls pending analysis state so newly uploaded or recovered memes appear as their metadata becomes available.

## Design Decisions

- Images live in SQLite BLOBs to keep the app local-first and avoid coordinating a separate object store. A ~320 px WEBP thumbnail is generated at upload time and stored alongside the original so browsing thousands of memes stays light.
- Exact duplicate uploads are rejected by `sha256`; perceptual hashes are stored for comparison and sorting, but visually similar memes are allowed.
- Pending rows in SQLite are the durable analysis queue. The API process stays responsive while a separate worker handles LLM calls, and abandoned worker locks can be reclaimed.
- Manual metadata edits mark a meme as analysed and take precedence over late worker analysis results.
- `uv` intentionally has no default dependency groups, keeping production installs minimal unless `--group dev` is requested.
- The data layer is raw `sqlite3` with FTS5 virtual tables, triggers, and `json_each`. An early requirement asked for a query-builder/Repository split to keep a future PostgreSQL migration feasible; that portability goal was **dropped** for v1 in favour of SQLite-native full-text search. Re-targeting PostgreSQL would mean replacing the FTS5 layer, not just swapping a driver.

## Limitations

- **pHash sort is lexicographic.** The gallery can order by perceptual hash, but this is a hex-string sort: it only weakly correlates with visual similarity and is not a true nearest-neighbour ordering.
- **AI search inherits fuzzy-search recall.** AI search re-ranks the FTS5 shortlist, so a purely semantic query with zero token overlap against any meme's text yields an empty shortlist and therefore no results. Lifting this ceiling would require a separate embeddings index.

## Prerequisites

- Python 3.13+
- Node.js 24+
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

The frontend uses the Vite proxy, so the browser talks to `/api/...` directly during development.

The devcontainer starts with `.env` loaded through Docker's `--env-file` option. Rebuild or reopen the container after changing `.env` so the container receives the updated environment variables.

## Run With Docker Compose

For a production-style deployment, `docker-compose.yml` builds three services from the multi-stage `Dockerfile.backend` and `Dockerfile.frontend` images:

- `backend` — the FastAPI app (Uvicorn on port 8000, published only on `127.0.0.1` for debugging).
- `worker` — the standalone analysis worker, sharing the database volume with the backend.
- `frontend` — nginx serving the built React app on port **80** and reverse-proxying `/api/` to the backend.

```bash
cp .env.example .env   # set OPENAI_API_KEY for AI features
docker compose up --build
```

Then open `http://localhost` (port 80). Notes:

- The SQLite database is stored in the named volume `meme_data` (mounted at `/data`), so memes persist across restarts. `DB_PATH=/data/memes.db` is set for both backend and worker.
- nginx allows uploads up to 250 MB (`client_max_body_size`) to cover a full 100-file × 2 MB batch; the browser talks to the same origin, so no CORS is involved in this deployment.
- All services use `restart: unless-stopped`, and the worker and frontend wait for the backend's healthcheck, so a crashed worker is restarted automatically.

## Tests And Linting

Backend:

```bash
uv run --group dev pytest backend
uv run --group dev mypy
uv run --group dev ruff check backend
```

Backend coverage is enforced by `pytest` and fails below 80%.

Frontend:

```bash
cd frontend
npm run test
npm run test:coverage
npm run lint
```

Frontend coverage is enforced by `npm run test:coverage` and fails below the configured thresholds.

## Search Modes

Fuzzy search uses SQLite FTS5 with BM25 ranking. It is fast, local, and great when the text you type overlaps with filenames, descriptions, references, use cases, or tags.

AI search first gathers a fuzzy shortlist, then asks the configured multimodal LLM to score those candidates in chunks of 15. It is slower, but it helps when the best meme is semantically related even if the wording does not match.

## Notes

- If `OPENAI_API_KEY` is missing, the backend still starts, uploads still work, and LLM-dependent features return a `503` response with the required `llm_unavailable` body.
- Image fixtures under `assets/` cover valid uploads and validation failures for quick manual testing.

## License

Copyright (C) 2026 Libo Yin. Meme Organiser is licensed under the [GNU Affero General Public License v3.0 or later](LICENSE) (`AGPL-3.0-or-later`).

You may use, modify, and redistribute the software, but any distributed **or network-accessible** modified version must make its complete corresponding source available to users under the same license. Because Meme Organiser is intended to be served over a network, anyone hosting a modified copy should expose a link to the corresponding source (AGPLv3 §13); the canonical source lives at <https://github.com/liboyin/meme-ai>.
