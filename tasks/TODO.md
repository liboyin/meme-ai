# TODO — Open work

This file holds the recommended order, the constraints that several tasks share, the index of open tasks and the index of deferred findings. [README.md](README.md) owns how tasks are recorded, bounded and closed.

## Recommended order

T15 and T24 come first. T15 makes the frontend reliable, and T24 puts the backup and restore steps under test. T17 follows, because faster gates shorten every later review, but it needs a benchmark before deciding whether to adopt it. T19, T5, and T25 are low-priority improvements. T6 and T7 wait for their triggers, though editing `frontend/tests/hooks.test.jsx` in T15 will fire T6's trigger.

## Shared constraints

None.

## Open tasks

- [T5](open/T5.md) — Low. Keep the keyboard focus in the detail modal.
- [T6](open/T6.md) — Low, deferred. Merge redundant test permutations.
- [T7](open/T7.md) — Low, deferred. Semantic search with local embeddings.
- [T15](open/T15.md) — Medium. Fix frontend search, polling, modal, and error-handling bugs.
- [T17](open/T17.md) — Medium. Speed up gates and backend test SQLite commits.
- [T19](open/T19.md) — Low. Replace axios with native XMLHttpRequest for upload progress.
- [T24](open/T24.md) — Medium. Move the Docker backup and the restore steps into tested scripts.
- [T25](open/T25.md) — Low. Say when the app may load `.env`.

## Deferred findings

- An upload batch that holds only empty parts returns 422 instead of one error for each part, or 413 above the limit. [T9](closed/T9.md#review-and-evidence), finding 5, and [T12](closed/T12.md#accepted-boundary). Trigger: a client depends on that response.
- A PNG that lacks only the checksum after its last chunk is accepted, although the file is incomplete. All its pixels are intact. [T12](closed/T12.md#limitations). Trigger: an accepted picture fails to display.
- Ruff `D` (`D103`) enforces missing docstrings on public functions and Google-style formatting on existing docstrings, but allows omitting a docstring on a private helper. [T20](closed/T20.md#review-and-evidence), finding 1. Trigger: Ruff adds a private-function docstring rule, or a private helper lands without a docstring.
