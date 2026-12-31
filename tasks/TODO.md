# TODO — Open work

This file holds the recommended order, the constraints that several tasks share, the index of open tasks and the index of deferred findings. [README.md](README.md) owns how tasks are recorded, bounded and closed.

## Recommended order

T14 and T4 come first. T14 removes a secret-leaking command and an unguarded database wipe from the UAT instructions, and T4 protects the only copy of the user's memes. T12, T15, and T16 follow for upload, frontend, and AI-search reliability. T18, T19, T20, T5, and T17 are low-priority improvements, and T17 needs a benchmark before deciding whether to adopt it. T6 and T7 wait for their triggers, though editing `frontend/tests/hooks.test.jsx` in T15 or T18 will fire T6's trigger.

## Shared constraints

None.

## Open tasks

- [T4](open/T4.md) — High. Export and backup of the library.
- [T5](open/T5.md) — Low. Keep the keyboard focus in the detail modal.
- [T6](open/T6.md) — Low, deferred. Merge redundant test permutations.
- [T7](open/T7.md) — Low, deferred. Semantic search with local embeddings.
- [T12](open/T12.md) — Medium. Reject a damaged image cleanly with a single-decode upload pipeline.
- [T14](open/T14.md) — High. Harden UAT setup with a safe script and sync UAT docs.
- [T15](open/T15.md) — Medium. Fix frontend search, polling, modal, and error-handling bugs.
- [T16](open/T16.md) — Medium. Harden AI search error handling and fix backend metadata nits.
- [T17](open/T17.md) — Low. Speed up gates and backend test SQLite commits.
- [T18](open/T18.md) — Low. Shuffle frontend tests, fix spy leak, and tighten frontend config.
- [T19](open/T19.md) — Low. Replace axios with native XMLHttpRequest for upload progress.
- [T20](open/T20.md) — Low. Fix ignore rules, enforce Python docstrings in Ruff, and prune stale docs.

## Deferred findings

None.
