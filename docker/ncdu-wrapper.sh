#!/bin/sh
# Launched by ttyd for each browser session. ttyd passes ?arg=<path> as $1.
# Only a path inside NCDU_ROOT is accepted; anything else falls back to the root.
ROOT="$(realpath -- "${NCDU_ROOT:-/data}")"
TARGET="$ROOT"
if [ -n "$1" ]; then
  REQ="$(realpath -- "$1" 2>/dev/null)"
  case "$REQ/" in
    "$ROOT"/*) TARGET="$REQ" ;;
    *) printf 'Path not allowed (must be inside %s): %s\nOpening %s instead…\n' "$ROOT" "$1" "$ROOT"; sleep 2 ;;
  esac
fi
exec ncdu --color dark "$TARGET"
