# Design

This file owns the product requirements, the architecture, the product contracts, the design rationale, and the user's accepted decisions.

[REQUIREMENTS.md](REQUIREMENTS.md) is the original build prompt, kept as history. This file replaces it wherever the two differ.

## 1. Requirements

Meme Organiser helps one person with thousands of memes find the right one for a situation.

- **Local first.** The app runs on the user's machine. Everything except the LLM calls works offline.
- **Single user.** There is no authentication, no sharing, and no support for several users.
- **Upload.** One request takes up to 100 PNG, JPEG, or WEBP files of at most 2 MB each. Animated images are rejected. One bad file in a batch does not stop the others.
- **Search.** Fuzzy search is fast and local. AI search re-ranks the fuzzy results for a query in natural language.
- **Metadata.** An LLM describes each meme. The user can edit every searchable field, and the user's edit wins over the LLM.
- **Without an API key,** upload, browsing, editing, and fuzzy search still work. A feature that needs the LLM returns HTTP 503 with the code `llm_unavailable`.
- **If the LLM provider fails** for the whole of an AI search, the response is HTTP 502 with the code `llm_failed`. If it fails for a part, the search returns the memes that it ranked.

## 2. Architecture

- `backend/` contains the FastAPI app, the SQLite repository, database initialisation, image validation, perceptual hashing, the client for OpenAI-compatible LLMs, a standalone analysis worker, and a command that exports the library.
- `frontend/` contains the React app, built with Vite, for upload, browsing, sorting, metadata editing, fuzzy search, and AI search.
- Runtime configuration comes from environment variables or `.env`. `DB_PATH` selects the SQLite database, and the `OPENAI_*` variables configure the LLM provider.
- In development, the Vite server proxies `/api/` to FastAPI. In the Docker Compose deployment, nginx serves the built frontend and proxies the same paths.

### Dataflow

1. The user uploads files through the frontend.
2. FastAPI validates the size, the detected image type, and the animation status off the event loop. It stores the image bytes with their `sha256`, a perceptual hash, a WEBP thumbnail, the upload time, and the status `pending`.
3. A separate worker process claims a batch of pending rows, asks the LLM for searchable metadata concurrently, and stores the result. If the LLM is unavailable or fails, the meme stays usable with the status `error`. After a few attempts, the worker abandons a meme that repeatedly crashes it.
4. SQLite FTS5 indexes the searchable fields of each analysed meme. Fuzzy search queries FTS5 directly. AI search takes a fuzzy shortlist and asks the LLM to rank it.
5. The gallery shows thumbnails, and the detail view shows the original. Both carry long-lived `Cache-Control` and `ETag` headers, so repeated browsing does not fetch the bytes again.
6. The frontend polls the analysis status, so new metadata appears without a reload.

## 3. Decisions

README.md recorded D1 to D6 before this file existed.

<a id="d1"></a>**D1: images live in SQLite.** BLOBs keep the app local and avoid a separate object store. A WEBP thumbnail of at most 320 px is created at upload, so that browsing thousands of memes stays light.

<a id="d2"></a>**D2: only exact duplicates are rejected.** The `sha256` identifies them. Perceptual hashes serve comparison and sorting, and visually similar memes are allowed.

<a id="d3"></a>**D3: pending rows are the analysis queue.** The queue survives a restart, and the API stays responsive while the worker calls the LLM. Another worker can reclaim an abandoned lock.

<a id="d4"></a>**D4: a manual edit wins.** It marks the meme as analysed, so a late result of the worker does not overwrite it.

<a id="d5"></a>**D5: uv has no default dependency group.** A bare `uv sync` gives a minimal production install, and the tests and linters need `--group dev`.

<a id="d6"></a>**D6: the data layer is specific to SQLite.** It uses `sqlite3` with FTS5 virtual tables, triggers, and `json_each`. The build prompt asked for a query builder that keeps a move to PostgreSQL feasible. Version 1 dropped that goal for native full-text search, so such a move means replacing the FTS5 layer.

<a id="d7"></a>**D7: the project follows agent-workflow-common.** On 30 December 2026, the user adopted release `v5.10.1` with these choices ([T2](tasks/closed/T2.md)):

- The Python project is named `backend`, after its package. The product keeps the name Meme Organiser.
- Coverage is 90% for each metric, for each file and for the project. It was 80% before.
- Codex reviews run without the Codex sandbox in the dev container.
- PLAN.md and ISSUES.md gave way to `tasks/`, and the design sections of README.md moved here.

<a id="d8"></a>**D8: the dev container installs the agent CLIs, and volumes keep their state.** On 30 December 2026, the user asked for Claude Code, Codex, and Antigravity CLI ([T3](tasks/closed/T3.md)). The volume `meme-ai_dev_persist` also keeps the login of the GitHub CLI, and `meme-ai_dev_gemini` keeps the state of Antigravity CLI.

<a id="d9"></a>**D9: the dev container uses a forwarded SSH agent.** On 30 December 2026, the user chose this over the mount of `~/.ssh` ([T3](tasks/closed/T3.md)). The key files stay on the host. While the editor is connected, a process in the container can still sign with the key. The image holds the host keys of GitHub, because the mount had also supplied `known_hosts`.

<a id="d10"></a>**D10: a backup is a folder with the images, one metadata file, and a database snapshot.** On 31 December 2026, the user chose this over an import command ([T4](tasks/closed/T4.md)). The snapshot restores the whole library by a file copy, so no import code is needed, at the cost of about twice the disk space. The images and `metadata.json` stay readable without the app. `metadata.json` is written last, so its presence marks a complete export.

<a id="d11"></a>**D11: a failed AI search is an error, not an empty result.** On 31 December 2026, the user chose HTTP 502 with the code `llm_failed` for a search in which the LLM provider gives no usable ranking ([T16](tasks/closed/T16.md)). An empty result had told the user that no meme matches. The status 503 stays reserved for a missing API key.

<a id="d12"></a>**D12: the default LLM model is `gpt-6-luna`.** On 31 December 2026, the user chose it over `gpt-4o` ([T23](tasks/closed/T23.md)). It accepts images and structured outputs through the Chat Completions API, which the app uses. The app sends no reasoning effort. The default of the model is medium, which the user wants, and another provider could reject the parameter.

<a id="d13"></a>**D13: the user accepts damage from a power cut or a failing disk.** On 31 December 2026, the user accepted this risk for the library and its backups. New code and new instructions need no protection against it. A full disk and an interrupted copy are ordinary failures, and they must still never leave an incomplete backup that looks complete.

<a id="d14"></a>**D14: a meme cannot be edited until its details have loaded.** On 31 December 2026, the user chose this for a load that fails ([T26](tasks/closed/T26.md)). The gallery card can show older text, and a draft of that text would overwrite newer text. The dialog therefore blocks the edit and offers "Try again". The user accepted that such a meme cannot be edited until a load succeeds.

<a id="d15"></a>**D15: two scripts back up and restore the library.** On 31 December 2026, the user chose `scripts/backup.sh` and `scripts/restore.sh` over shell blocks in README ([T28](tasks/closed/T28.md)). This reverses an earlier decision of the same day ([T24](tasks/closed/T24.md#origin-and-boundary)), because the restore block had become too complex to read before use. Both scripts serve the local app and, with `--docker`, the Docker Compose deployment. The restore still copies the snapshot into place, as [D10](#d10) describes, but only after a check that the snapshot is complete.
