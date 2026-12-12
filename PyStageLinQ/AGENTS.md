# AGENTS.md — PyStageLinQ (vendored fork)

This directory is a **local, vendored fork** of upstream PyStageLinQ with the
BeatInfo implementation branch merged and the deckview fixes (tickets 01–03)
applied. Nothing is upstreamed.

- Fixes and changes go **here, in the library**, each with a real unit test in
  this repo's own test suite (`tests/unit`, run via `just test-lib`). Never
  work around library defects with runtime monkeypatches in `app/`.
- The dashboard (`../app/`) consumes this fork as an installed package
  (`pip install -e PyStageLinQ`); it must not import from `../prototype/`.
- Keep the fork self-contained: no new runtime dependencies for the app beyond
  what this library already requires.
