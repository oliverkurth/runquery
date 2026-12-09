# syntax=docker/dockerfile:1
#
# runquery: search your Strava activities.
#
# Build:  docker compose build   (runs the test suite; fails if a test fails)
# Run:    docker compose up -d   (see compose.yaml and README.md)

ARG PYTHON_IMAGE=python:3.12-slim

FROM ${PYTHON_IMAGE} AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install -r /tmp/requirements.txt


# Runs the test suite against the exact runtime dependencies. Only a marker
# file reaches the final image, which makes the final stage depend on the
# tests. (The tests of the page scripts need Node.js, and are skipped here.)
FROM build AS test

COPY requirements-dev.txt /tmp/requirements-dev.txt
RUN /opt/venv/bin/pip install -r /tmp/requirements-dev.txt

WORKDIR /src
COPY pytest.ini ./
COPY runquery/ runquery/
COPY tests/ tests/
RUN /opt/venv/bin/python -m pytest -q -p no:cacheprovider \
 && touch /tests-passed


FROM ${PYTHON_IMAGE}

# INSTANCE_DIR holds everything the app keeps: sessions, the activities
# fetched from Strava, and the generated secret key.
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    INSTANCE_DIR=/data \
    PORT=8080 \
    PROXY_COUNT=1

# Unprivileged user. /data is owned by it, so a fresh named volume
# inherits that ownership.
RUN useradd --system --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin runquery \
 && mkdir /data \
 && chown runquery:runquery /data \
 && chmod 700 /data

COPY --from=build /opt/venv /opt/venv
COPY --from=test /tests-passed /app/.tests-passed

WORKDIR /app
COPY docker-entrypoint.sh ./
COPY runquery/ runquery/

USER runquery
VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=1m --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, sys, urllib.request; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["/app/docker-entrypoint.sh"]
