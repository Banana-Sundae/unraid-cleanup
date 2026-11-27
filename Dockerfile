FROM python:3.12-alpine

LABEL org.opencontainers.image.title="unraid-cleanup" \
      org.opencontainers.image.description="Web UI to clean old torrents, duplicate videos and large TV folders (via Sonarr), plus ncdu in the browser"

RUN apk add --no-cache ncdu ttyd tini

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY docker ./docker
RUN chmod +x docker/*.sh

ENV CONFIG_DIR=/config \
    WEB_PORT=8080 \
    NCDU_PORT=7681 \
    NCDU_ROOT=/data \
    PYTHONUNBUFFERED=1

EXPOSE 8080
VOLUME ["/config"]
HEALTHCHECK --interval=60s --timeout=5s CMD wget -qO- http://127.0.0.1:${WEB_PORT}/api/auth/state >/dev/null || exit 1
ENTRYPOINT ["/sbin/tini", "--", "/app/docker/entrypoint.sh"]
