# Writing tests

This file owns the conventions for the tests of this project. [WORKFLOW.md](../WORKFLOW.md#tests) and [AGENTS.md](../AGENTS.md#tests) own the rules that they apply.

## Layout

- Backend tests live in `backend/tests/`. `test_units.py` tests modules directly, and `test_api.py` tests the HTTP API.
- Frontend tests live in `frontend/tests/`, with one file for the app, the components, the hooks, and the entry point.
- This directory holds only this file, because the shared workflow links to it here.
- Test functions follow the order of the functions in the source file.

## Style

- Each Python test function has a one-line docstring that says why the behavior matters.
- A new backend test imports the module under test as `import my_module as testee`. It calls `testee.function_name`, and it replaces attributes with `patch.object(testee, 'attribute', ...)`.
- A test of code that reads the settings uses the `load_test_modules` fixture instead, because the fixture isolates the environment first.

## Owned state

- The `load_test_modules` fixture sets `DB_PATH` to a file under `tmp_path`, and it replaces the LLM client with a fake.
- Frontend tests replace `fetch` and `axios`. No test starts a backend.
- Tests that advance time use `vi.useFakeTimers()`, and `afterEach` restores the real timers.
