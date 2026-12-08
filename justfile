# deckview — common tasks. Run `just` to list them.

PY := ".venv/bin/python"
PORT := "8080"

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

# Remove caches and captured screenshots
clean:
    rm -rf shots PyStageLinQ/.pytest_cache .pytest_cache
    find . -name __pycache__ -type d -not -path "./prototype/*" -exec rm -rf {} + 2>/dev/null || true
