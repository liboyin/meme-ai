# Writing tests

This file owns the conventions for the tests of this project. [WORKFLOW.md](../WORKFLOW.md#tests) and [AGENTS.md](../AGENTS.md#tests) own the rules that they apply.

## Layout

- Backend tests live in `backend/tests/`. `test_units.py` tests modules directly, `test_api.py` tests the HTTP API, `test_export.py` tests the export command, `test_prepare_uat.py` tests `scripts/prepare-uat.sh`, and `test_backup_restore.py` tests `scripts/backup.sh` and `scripts/restore.sh`.
- Frontend tests live in `frontend/tests/`, with one file for the app, the components, the hooks, and the entry point.
- This directory holds only this file, because the shared workflow links to it here.
- Test functions follow the order of the functions in the source file.

## Style

- Each Python test function has a one-line docstring that says why the behavior matters.
- Backend tests obtain modules under test through the `load_test_modules` fixture, because the fixture isolates the environment and disables `.env` loading before any test reads the settings.
- Backend tests replace attributes with pytest's `monkeypatch.setattr`.

## Owned state

- The `load_test_modules` fixture sets `DB_PATH` to a file under `tmp_path`, and it replaces the LLM client with a fake.
- Frontend tests replace `fetch`, and `frontend/tests/fakeXhr.js` replaces `XMLHttpRequest`. No test starts a backend.
- Tests that advance time use `vi.useFakeTimers()`, and `afterEach` restores the real timers.
