#!/bin/sh
# API entrypoint: WEB_CONCURRENCY uvicorn processes per replica (uvicorn reads
# the variable itself). Python runs one request at a time per process (GIL), so
# a second process lets a replica use a second core for JSON and validation work.
# With more than one process, Prometheus metrics are aggregated across them from
# PROMETHEUS_MULTIPROC_DIR, which must start empty on every container start.
# Scoped to the API process tree: the image also runs migrations, the dispatcher
# and maintenance, which are single-process and use the default registry.
set -eu
export WEB_CONCURRENCY="${WEB_CONCURRENCY:-2}"
export PROMETHEUS_MULTIPROC_DIR="${PROMETHEUS_MULTIPROC_DIR:-/var/tmp/prometheus-api}"
mkdir -p "$PROMETHEUS_MULTIPROC_DIR"
rm -f "$PROMETHEUS_MULTIPROC_DIR"/*
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --no-server-header --timeout-keep-alive 75 "$@"
