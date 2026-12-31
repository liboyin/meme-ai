# Review Profile

This file names the review focus areas and the scratch-copy safety rules of this project. The [review skill](skills/adversarial-review/SKILL.md) tells the reviewer to read it. It is local to this project, and a sync never touches it.

## Focus areas

- Loss of a meme, because the database holds the only copy.
- The analysis queue: claims, stale locks, retries, and the rule that a manual edit wins.
- Upload validation of untrusted images, and work that blocks the event loop.
- Changes to the database schema, against a database of an earlier version.
- The full-text index and its triggers, which must match the stored rows.
- Output of the LLM, which is untrusted: malformed JSON, invented IDs, and duplicate tags.
- Polling and stale responses in the frontend hooks.

## Risk appetite

Classify findings against realistic use of this project:

- A finding is Blocking only if realistic use can corrupt data, break a public contract, weaken security or certify the wrong work.
- A finding that needs an unusual environment outside this project's documented assumptions is at most Non-blocking. The app has one user, on one machine.
- A visible failure that stops clearly and succeeds on a retry after a fix is at most Non-blocking.
- Damage that only a power cut or a failing disk can cause is not a finding ([D13](../DESIGN.md#d13)). A full disk and an interrupted copy still count.

## Scratch-copy safety

- A scratch copy does not isolate settings, services or host data. The safety rules of [AGENTS.md](../AGENTS.md#safety) apply to every scratch run.
- Run Python mutants with [mutate.py](skills/adversarial-review/references/mutate.py). Run frontend mutants by hand, as the [TypeScript guide](languages/typescript.md#mutation-testing) describes.
- The dev container's environment holds the real `OPENAI_*` values. Run the application only with `OPENAI_API_KEY` set to an empty value and `DB_PATH` set to a file in the scratch copy.
- A mutant of the settings, the database module, or the LLM client MUST NOT remove the isolation that `load_test_modules` gives.
