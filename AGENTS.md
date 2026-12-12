# AGENTS.md — deckview

Written for AI coding agents working in this repo (human contributors should get
the same picture). deckview is a live, browser-based overview of the two decks
of a Denon DJ PRIME 2 (StagelinQ protocol) for show technicians on the show
LAN. One-page reference; the details live in `README.md` (run/deploy) and
`SPEC.md` (ratified behavior + UI rules).

## Commands

Recipes live in the `justfile` — run `just` to list them. Do not duplicate or
reimplement them here; use them as-is (`just setup`, `just dev`, `just test`,
`just harness`, `just docker-up`, …).

- Before considering any change done, run `just test` **and** `just harness`;
  both must pass.
- `just harness` is the known-data JSON contract against the simulator — treat
  it as the primary regression gate.

## Boundaries

- `PyStageLinQ/` is a **vendored fork** of the upstream library (BeatInfo branch
  merged, fixes tickets 01–03). See `PyStageLinQ/AGENTS.md`.
- `prototype/` is gitignored, reference-only. Never build on it or copy code
  from it; the production app shares no code with it.

## Standards

- **No new runtime dependencies.** The app runs on the Python stdlib plus the
  vendored fork only (SPEC.md D2). Test/sim tooling deps go through the
  existing `test_requirements.txt` flow.
- **SPEC.md is the source of truth** for behavior and UI design. Link to it,
  don't duplicate it.
- **Tests assert external behavior only** — the `/api/state` JSON contract and
  the `/events` SSE stream via the harness — never implementation details.
- **English** for all docs, comments, and commit messages.

## Commits

- Commit each feature or fix as its own commit on the current branch — don't
  batch several changes into one commit. Use a short imperative subject
  matching the existing history (e.g. "Add waveform reload button"), with the
  generated-by trailer the agent tooling appends.

## Safety

- `just docker-push` deploys to the **shared show server `10.0.0.55`** — confirm
  with the operator before running it or anything else that touches that
  server.
- Never push to any remote without explicit approval in the session.
