This file owns the working principles of this project and the standards that every change must meet.

- All agents MUST read [WORKFLOW.md](WORKFLOW.md), and follow it, this file and the user's explicit instructions.
- Platform instructions with a higher priority prevail.
- The capitalized requirement words, such as MUST and MAY, have the meanings that BCP 14 (RFC 2119 and RFC 8174) defines.

# This Project

## Environment

Development happens in the dev container that `.devcontainer/` defines. If an agent does not run in a Docker container, it MUST stop and confirm with the user before it continues.

## Documents

[DESIGN.md](DESIGN.md) owns the product requirements, the architecture and the user's accepted decisions. These documents own further subjects:

- [UAT_SETUP.md](UAT_SETUP.md) and [UAT_PLAN.md](UAT_PLAN.md): how the user acceptance tests are prepared and run.
- [REQUIREMENTS.md](REQUIREMENTS.md): the original build prompt. It is history, and it authorizes no change.

## Public interfaces

- The HTTP API under `/api`, including its status codes and error bodies.
- The settings `DB_PATH` and `OPENAI_*`, from the environment or `.env`.
- The schema of the SQLite database. An existing database MUST stay readable after an upgrade.
- The command line of the worker, `python -m backend.app.worker`.
- The command line of the export, `python -m backend.app.export`, and the layout of the folder that it writes.
- The command lines of `scripts/backup.sh` and `scripts/restore.sh`.
- The Docker Compose deployment: its services, its ports and the volume `meme_data`.

## Implementation

- Implement only what was asked. Do not add features or unrelated refactors.
- Code SHOULD use current features of its languages, libraries and frameworks.

## Gates

`scripts/run-gates.sh` differs from the default script in three ways:

- It runs the Python gates through `uv run --locked --group dev`, because uv installs no development tools by default ([D5](DESIGN.md#d5)).
- It adds the frontend's lint, coverage and build.
- It runs the gates after Ruff at the same time through GNU `make`, which prints the output of each gate in one piece.

The coverage threshold is the default 90% in both languages.

## Tests

- No test reaches an LLM provider or any other network service.
- No test opens `memes.db` in the project root. Each test sets `DB_PATH` to its own temporary directory.
- These invariants have a high impact and need mutation evidence:
  - A stored image is never lost or changed, except by an explicit delete.
  - A late analysis never overwrites a manual edit.
  - Two workers never own the same queue row, and a failed claim releases its transaction.
  - Upload validation rejects oversized files, decompression bombs, and types other than PNG, JPEG, and WEBP.

## Review

Every formal review uses Codex. The harness of the current conversation decides how the reviewer starts:

- Under Codex, the main agent starts the reviewer as a Codex subagent.
- Under any other harness, `dispatch.py` runs the Codex CLI without its sandbox, in the dev container. The user accepted that on 30 December 2026.

## Safety

- `memes.db` in the project root and the Docker volume `meme_data` hold the user's memes, and they are the only copy. No development run or test run reads or writes them without the user's explicit authorization.
- The user acceptance tests delete every meme in the database that the running backend uses. Before a run, point `DB_PATH` at a disposable database, or obtain the user's authorization.
- A call to a real LLM provider costs money and needs the user's authorization.
- An agent never opens a `.env` file, and it never prints a value from it or the environment of the container, because both hold the API key.
- In a run with a real LLM provider that the user authorized, the app itself MAY load the API key from `.env`.
