#!/bin/sh
set -e
mkdir -p "${CONFIG_DIR:-/config}"

# ncdu web terminal. Bound to the container's loopback only — it is reached
# through the web app's /ncdu/ proxy, which requires login.
TTYD_OPTS="-i lo -W -a -b /ncdu -p ${NCDU_PORT:-7681} -t titleFixed=ncdu -t fontSize=14 -t disableLeaveAlert=true"
( while true; do ttyd $TTYD_OPTS /app/docker/ncdu-wrapper.sh; echo "ttyd exited, restarting in 3s"; sleep 3; done ) &

exec uvicorn app.main:app --host 0.0.0.0 --port "${WEB_PORT:-8080}" --no-access-log --proxy-headers
