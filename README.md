# deckview

Live graphical overview of what is loaded on the two decks of a Denon DJ
PRIME 2 (StagelinQ protocol): what is playing, at what (pitch-adjusted) BPM,
how much of the track is left. Built for show technicians (audio/lighting),
viewable from any browser on the show LAN. See SPEC.md for the full spec.

## Run

Recipes live in the `justfile` (`just` lists them):

    just setup        # create .venv, install fork + test deps
    just dev          # simulator + dashboard together on :8080
    just run          # dashboard only
    just sim          # simulator only
    just test         # library + app tests
    just harness      # known-data scenario, asserts server JSON
    just shots        # UI screenshots into shots/

Or by hand:

    .venv/bin/python -m app --host 0.0.0.0 --port 8080

The PRIME 2 is autodetected via StagelinQ broadcast (UDP 51337); no IP is
configured. Open http://<host>:8080/ — endpoints: `/` (dashboard),
`/api/state` (JSON snapshot), `/events` (SSE, beat-driven + 1 Hz heartbeat).

## Docker (server deployment)

`Dockerfile` + `docker-compose.yml` package the app exactly as tested locally:

    just docker-up                      # build + start locally (host networking, :8080)
    just docker-push                    # build, push and start on the server (10.0.0.55)
    just docker-down                    # stop the local deployment

Images are version-tagged by content: the justfile sets `VERSION` to the last
6 chars of the sha256 over all Python files copied into the image (`app/`,
`tools/`, `PyStageLinQ/`), and builds/deploys use `deckview:$VERSION` (compose
reads it from `DECKVIEW_VERSION`, defaulting to `latest`). Any `.py` change
therefore produces a new tag and a fresh container on `docker compose up -d`.

The container uses **host networking** (Linux): the PRIME 2 announces itself
via UDP broadcast on port 51337, which Docker's bridge NAT cannot deliver into
a container. With host networking the dashboard is on the server's own IP,
port 8080 — no port mapping needed. The image runs as a non-root user and has a
healthcheck against `/api/state`.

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
