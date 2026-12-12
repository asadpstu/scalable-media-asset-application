# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# upgrade first: the base image lags Debian's security fixes, and the release gate
# refuses any CRITICAL or fixable HIGH finding
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends curl ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 appuser

COPY requirements.txt ./
RUN pip install -r requirements.txt

# --- test image: adds development tooling; source is bind-mounted by compose ---
FROM base AS test
COPY requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY --chown=appuser:appuser . .
USER appuser

# --- production image ---
FROM base AS runtime
COPY --chown=appuser:appuser . .
USER appuser
EXPOSE 8000 9100
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD curl -fsS http://localhost:8000/health/live || exit 1
# Forwarded headers are honoured only from the named proxy hops (uvicorn reads
# FORWARDED_ALLOW_IPS). Never "*": a client could then pick its own address and
# slip past per-IP limits such as login throttling.
ENV FORWARDED_ALLOW_IPS=127.0.0.1
CMD ["/app/serve-api.sh"]
