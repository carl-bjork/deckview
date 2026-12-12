# deckview — dashboard for the Denon DJ PRIME 2 (StagelinQ).
# Stdlib-only app + the vendored PyStageLinQ fork; no other runtime deps.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Image version (content hash from the justfile) and build timestamp,
# passed via --build-arg. Baked into the image so the running container
# always knows its own tag and when it was built.
ARG DECKVIEW_VERSION=dev
ARG DECKVIEW_BUILD_DATE=unknown
ENV DECKVIEW_VERSION=${DECKVIEW_VERSION} \
    DECKVIEW_BUILD_DATE=${DECKVIEW_BUILD_DATE}

WORKDIR /deckview

# Install the vendored PyStageLinQ fork first so this layer is cached
# independently of app code changes. Pins psutil via its pyproject.
COPY PyStageLinQ/ ./PyStageLinQ/
RUN pip install --no-cache-dir ./PyStageLinQ

COPY app/ ./app/
COPY tools/ ./tools/

# Run as non-root; both ports used (8080/tcp, 51337/udp) are unprivileged.
RUN useradd --create-home --uid 10001 deckview \
    && chown -R deckview:deckview /deckview
USER deckview

# 8080/tcp is the dashboard (HTTP + SSE). StagelinQ discovery arrives as UDP
# broadcast on 51337, which requires host networking — see docker-compose.yml.
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/state', timeout=3)" || exit 1

CMD ["python", "-m", "app", "--host", "0.0.0.0", "--port", "8080"]
