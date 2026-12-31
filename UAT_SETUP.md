# UAT Environment Setup — Meme Organiser

Prepare the dev container with these steps before you run a scenario of [UAT_PLAN.md](UAT_PLAN.md).

The scenarios delete memes. The backend and the worker MUST therefore use a disposable database, never the `memes.db` in the project root.

## 1. Install Chromium

Do this step once for each container. `@playwright/mcp` ships without a browser:

```bash
npx playwright install chromium --with-deps
```

## 2. Start the services

Choose a disposable database. Its file name must match `meme_uat*.db`. Use the same `DB_PATH` value for the backend, the worker, and the script in step 3.

Lane B needs no API key. Lane A calls the real LLM provider, which costs money and needs the user's authorization. For Lane B, set `OPENAI_API_KEY` to an empty value, as below. For Lane A, leave out `OPENAI_API_KEY=`, so that both processes use the key of the container.

Start each command in its own terminal, from the root of the repository:

```bash
# Backend
OPENAI_API_KEY= DB_PATH=/tmp/meme_uat.db uv run uvicorn backend.main:app

# Worker, without which every analysis stays pending
OPENAI_API_KEY= DB_PATH=/tmp/meme_uat.db uv run python -m backend.app.worker

# Frontend
npm --prefix frontend run dev
```

If one of the ports is in use, stop and ask the user. That process can be the user's own app with the real library.

## 3. Check the stack and empty the database

```bash
DB_PATH=/tmp/meme_uat.db scripts/prepare-uat.sh
```

The script does the following:

1. It refuses a database that is not disposable.
2. It checks the worker, Chromium, the backend, and the frontend. It also checks that the backend and the frontend use the database in `DB_PATH`.
3. It deletes every meme from that database.
4. It prints the lane, and the command that links Chromium for the Playwright MCP server if the link is missing.

If the script fails, fix the part that its message names, and run it again. Do not delete memes by hand.

If the services listen elsewhere, set `UAT_BACKEND_URL` and `UAT_FRONTEND_URL`. Their defaults are `http://localhost:8000` and `http://localhost:5173`.

| Lane | Scenarios skipped |
|------|------------------|
| A (key present) | none |
| B (key absent) | AI-01…AI-03, AN-01, AN-03, DM-01, FS-01, FS-04, FS-05 |

## 4. Smoke test

Navigate the Playwright browser to `http://localhost:5173`, and take a snapshot. The heading "Your meme vault is empty" is visible.

## Checklist

- [ ] Chromium installed, and linked if the script asks for it
- [ ] Backend, worker, and frontend running, with one disposable `DB_PATH`
- [ ] `scripts/prepare-uat.sh` succeeded and printed the lane
- [ ] `assets/` fixtures verified (8 files, see §3 of `UAT_PLAN.md`)
