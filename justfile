# deckview — common tasks. Run `just` to list them.

PY := ".venv/bin/python"
PORT := "8080"
SERVER := "10.0.0.55"
SERVER_DIR := "~/deckview"

# Image version tag: last 6 chars of the sha256 over every file the app
# depends on — all of app/ (Python AND static HTML/JS), tools/, the vendored
# PyStageLinQ/ fork, plus Dockerfile and docker-compose.yml — excluding VCS
# and cache dirs. Lazy: resolved fresh each time it is used, so any change
# to a shipped file produces a new tag.
VERSION := `({ find app tools PyStageLinQ -type f -not -path '*/.git/*' -not -path '*/__pycache__/*' -not -path '*/.pytest_cache/*' -print0; printf 'Dockerfile\0docker-compose.yml\0'; } | LC_ALL=C sort -z | xargs -r -0 sha256sum | sha256sum | cut -c1-6)`

# List recipes
default:
    @just --list

# Create venv and install the vendored PyStageLinQ fork + test deps
setup:
    uv venv .venv
    uv pip install --python .venv/bin/python -r PyStageLinQ/test_requirements.txt
    uv pip install --python .venv/bin/python -e PyStageLinQ

# Run the dashboard (default 0.0.0.0:8080)
run port=PORT:
    {{PY}} -m app --host 0.0.0.0 --port {{port}}

# Run the PRIME 2 simulator (fake device for local validation)
sim *args="--loop":
    {{PY}} tools/stagelinq_sim.py {{args}}

# Run simulator + dashboard together (Ctrl-C stops both)
dev port=PORT:
    #!/usr/bin/env bash
    trap 'kill 0' EXIT
    just sim &
    sleep 1
    just run {{port}}

# Known-data scenario: sim + dashboard, assert server JSON (exit != 0 on failure)
harness:
    {{PY}} tools/harness.py

# All tests: library unit tests + app model/e2e tests
test:
    cd PyStageLinQ && ../{{PY}} -m pytest -q
    {{PY}} -m pytest tests/ -q

# Library unit tests only
test-lib:
    cd PyStageLinQ && ../{{PY}} -m pytest -q

# App tests only (model math + end-to-end JSON contract)
test-app:
    {{PY}} -m pytest tests/ -q

# Capture UI screenshots (laptop + iPad, all states) into shots/
shots:
    {{PY}} tools/capture_screenshots.py

# Build and start the dashboard in Docker (host networking, port 8080)
docker-up:
    DECKVIEW_VERSION={{VERSION}} DECKVIEW_BUILD_DATE=`date -u +%Y-%m-%dT%H:%M:%SZ` docker compose up -d --build

# Docker with the fake PRIME 2 simulator as well (profile "sim")
docker-dev:
    DECKVIEW_VERSION={{VERSION}} DECKVIEW_BUILD_DATE=`date -u +%Y-%m-%dT%H:%M:%SZ` docker compose --profile sim up -d --build

# Stop the Docker deployment
docker-down:
    docker compose down

# Build the image tagged with the content hash (deckview:{{VERSION}});
# the hash and a UTC build timestamp are baked in for the footer display
docker-build:
    docker build --build-arg DECKVIEW_VERSION={{VERSION}} --build-arg DECKVIEW_BUILD_DATE=`date -u +%Y-%m-%dT%H:%M:%SZ` -t deckview:{{VERSION}} .

# Push the versioned image + compose file to the server (default 10.0.0.55),
# then (re)start it there under the same version tag.
# Uses your ssh config/keys for {{server}}.
docker-push server=SERVER:
    #!/usr/bin/env bash
    set -euo pipefail
    V="{{VERSION}}"   # resolved locally; passed to the server as a literal
    B="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    docker build --build-arg DECKVIEW_VERSION="$V" --build-arg DECKVIEW_BUILD_DATE="$B" -t "deckview:$V" .
    ssh {{server}} "mkdir -p {{SERVER_DIR}}"
    docker save "deckview:$V" | ssh {{server}} "docker load"
    scp docker-compose.yml {{server}}:{{SERVER_DIR}}/docker-compose.yml
    ssh {{server}} "cd {{SERVER_DIR}} && DECKVIEW_VERSION=$V docker compose up -d"
    echo "Deployed deckview:$V to {{server}} (http://{{server}}:8080/)"

# Remove caches and captured screenshots
clean:
    rm -rf shots PyStageLinQ/.pytest_cache .pytest_cache
    find . -name __pycache__ -type d -not -path "./prototype/*" -exec rm -rf {} + 2>/dev/null || true
