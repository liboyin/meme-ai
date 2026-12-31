# TODO — Open work

This file holds the recommended order, the constraints that several tasks share, the index of open tasks and the index of deferred findings. [README.md](README.md) owns how tasks are recorded, bounded and closed.

## Recommended order

T24 comes first, because it puts the backup and restore steps under test. T5 and T25 are low-priority improvements. T7 waits for its trigger.

## Shared constraints

None.

## Open tasks

- [T5](open/T5.md) — Low. Keep the keyboard focus in the detail modal.
- [T7](open/T7.md) — Low, deferred. Semantic search with local embeddings.
- [T24](open/T24.md) — Medium. Test the backup and restore commands of README.
- [T25](open/T25.md) — Low. Say when the app may load `.env`.

## Deferred findings

- An upload batch that holds only empty parts returns 422 instead of one error for each part, or 413 above the limit. [T9](closed/T9.md#review-and-evidence), finding 5, and [T12](closed/T12.md#accepted-boundary). Trigger: a client depends on that response.
- A PNG that lacks only the checksum after its last chunk is accepted, although the file is incomplete. All its pixels are intact. [T12](closed/T12.md#limitations). Trigger: an accepted picture fails to display.
- Ruff `D` (`D103`) enforces missing docstrings on public functions and Google-style formatting on existing docstrings, but allows omitting a docstring on a private helper. [T20](closed/T20.md#review-and-evidence), finding 1. Trigger: Ruff adds a private-function docstring rule, or a private helper lands without a docstring.
- After a failed load of its details, a reopened meme can be edited from an outdated card, and a save then overwrites newer text. [T15](closed/T15.md#review-and-evidence), finding 6. Trigger: a change to how the dialog handles a failed load, or a report of lost text.
