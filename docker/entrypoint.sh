#!/bin/sh
set -e
mkdir -p "${CONFIG_DIR:-/config}"
exec uvicorn app.main:app --host 0.0.0.0 --port "${WEB_PORT:-8080}" --no-access-log --proxy-headers
