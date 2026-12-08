# deckview

Live graphical overview of what is loaded on the two decks of a Denon DJ
PRIME 2 (StagelinQ protocol): what is playing, at what (pitch-adjusted) BPM,
how much of the track is left. Built for show technicians (audio/lighting),
viewable from any browser on the show LAN. See SPEC.md for the full spec.

## Run

    uv venv .venv && uv pip install --python .venv/bin/python -r PyStageLinQ/test_requirements.txt
    uv pip install --python .venv/bin/python -e PyStageLinQ
    .venv/bin/python -m app --host 0.0.0.0 --port 8080

The PRIME 2 is autodetected via StagelinQ broadcast (UDP 51337); no IP is
configured. Open http://<host>:8080/ — endpoints: `/` (dashboard),
`/api/state` (JSON snapshot), `/events` (SSE, beat-driven + 1 Hz heartbeat).

## Validate without hardware

    .venv/bin/python tools/stagelinq_sim.py --loop     # fake PRIME 2
    .venv/bin/python tools/harness.py                  # known-data scenario, asserts server JSON (exit != 0 on failure)
    .venv/bin/python tools/capture_screenshots.py      # UI screenshots into shots/

## Tests

    cd PyStageLinQ && ../.venv/bin/python -m pytest     # library unit tests
    .venv/bin/python -m pytest tests/                   # app model + end-to-end JSON contract

## Layout

- `SPEC.md` — ratified spec
- `PyStageLinQ/` — vendored local fork with the fixes (tickets 01–03); nothing upstreamed
- `app/` — the dashboard (stdlib HTTP+SSE, no runtime deps beyond the fork)
- `tools/` — simulator, test harness, screenshot capture
- `prototype/` — early prototype, kept for reference only (gitignored)
