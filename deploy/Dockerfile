# syntax=docker/dockerfile:1.7

# Muster runs as two processes from one image: the API (which serves the plugs and the
# console) and the worker. Both are non-root, read-only-friendly and carry no build
# toolchain into the final layer.

# The demo screens: static files, so the runtime image needs no Node.
FROM node:22-slim AS web
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build


FROM python:3.12-slim AS build

# UV_HTTP_TIMEOUT: the 30s default is not enough for the larger wheels on a slow or
# contended network, and a build that fails on a transient download wastes everyone's
# time.
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_LINK_MODE=copy \
    UV_HTTP_TIMEOUT=180

# No compiler: every runtime dependency ships a manylinux wheel for CPython 3.12, and
# installing build-essential cost ~90 seconds and 336 MB in the build stage for nothing.
# If a future dependency needs to compile, add it back deliberately rather than by
# default -- and say which dependency, so the next person can remove it again.
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

WORKDIR /build
COPY pyproject.toml uv.lock README.md ./
COPY src ./src

# A virtual environment rather than a system install: it copies cleanly into the runtime
# layer and keeps the image free of pip metadata. The sync is --locked, so the image is
# built from the same resolution CI tested -- an image built from a different one is a
# different product. uvicorn[standard] already brings uvloop and httptools.
# UV_PROJECT_ENVIRONMENT, not VIRTUAL_ENV: `uv sync` manages the project's own
# environment and would otherwise build one at /build/.venv, which the runtime stage
# never copies -- an image that builds cleanly and then cannot find its own package.
RUN UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --locked --no-dev --no-editable --no-cache


FROM python:3.12-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MUSTER_LOG_JSON=true

# The distribution's security updates, applied at build time. The python:slim base
# image lags them, and leaving it alone shipped nine HIGH findings in libc, OpenSSL and
# zstd -- none of them ours, all of them in the image a customer runs. Rebuilding
# regularly is the point: a dependency becomes vulnerable long after it is merged.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends curl \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 muster \
 && useradd --system --uid 10001 --gid muster --home /app muster

WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY migrations ./migrations
COPY scripts ./scripts
COPY --from=web /web/out ./web/out

USER 10001:10001
EXPOSE 8080

# Readiness means the journal is writable. If it is not, Muster fails closed and this
# probe fails with it -- which is the behaviour an orchestrator should see.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8080/readyz || exit 1

# `start` applies pending migrations, then serves: right for hosts that run one command
# per service. Compose and Helm run migrations as their own step and pass `serve`.
ENTRYPOINT ["muster"]
CMD ["start"]
