"""Plex database check and repair, run through the Docker socket.

The steps follow ChuckPa's PlexDBRepair (https://github.com/ChuckPa/PlexDBRepair):
stop Plex, back up the database files, run an integrity check with Plex's own
SQLite build, and for a repair export every table and import it into a fresh
database, check it, reindex it and swap it in. A restore copies a chosen backup
(Plex's own dated copies or this app's), checks it and swaps it in only if healthy.
Plex is started again at the end.

The SQLite commands run in a short-lived helper container made from the Plex
container's own image (that image ships "Plex SQLite", which understands Plex's
custom tokenizers; a stock sqlite3 can damage the database). The helper gets
the Plex appdata mount and no network.
"""
import http.client
import json
import logging
import os
import socket
import threading
import time
import uuid
from urllib.parse import quote, urlencode

log = logging.getLogger("plex")

DOCKER_SOCK = os.environ.get("DOCKER_SOCK", "/var/run/docker.sock")
PLEX_SQLITE = "/usr/lib/plexmediaserver/Plex SQLite"
# The label and the unraid-cleanup-backups/-tmp folder names below are from the app's old
# name. They stay as they are so existing backups and leftover helpers are still found.
HELPER_LABEL = "unraid-cleanup.plexdb-helper"
STOP_TIMEOUT = 90          # seconds Plex gets to shut down cleanly
HELPER_TIMEOUT = 6 * 3600  # a huge library can take a long time to dump and import

_run_lock = threading.Lock()   # one Plex job at a time


class DockerError(Exception):
    pass


# ------------------------------------------------------------------ docker API over the unix socket

class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def _request(method: str, path: str, body=None, timeout: float = 30, ok=(200, 201, 204)):
    if not os.path.exists(DOCKER_SOCK):
        raise DockerError(f"Docker socket not found at {DOCKER_SOCK}. Add it to the container as a path: "
                          "/var/run/docker.sock → /var/run/docker.sock")
    conn = _UnixConnection(DOCKER_SOCK, timeout)
    try:
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
    except PermissionError:
        raise DockerError(f"No permission to use {DOCKER_SOCK}")
    except OSError as e:
        raise DockerError(f"Can't reach Docker at {DOCKER_SOCK}: {e}")
    finally:
        conn.close()
    if resp.status not in ok:
        try:
            msg = json.loads(data).get("message") or data.decode(errors="replace")
        except (ValueError, AttributeError):
            msg = data.decode(errors="replace")
        raise DockerError(f"Docker: {msg.strip() or resp.status}")
    return resp.status, data


def _json(method, path, body=None, **kw):
    _, data = _request(method, path, body, **kw)
    return json.loads(data) if data else None


def _c(name: str) -> str:
    return "/containers/" + quote(name, safe="")


def list_containers() -> list[dict]:
    out = []
    for c in _json("GET", "/containers/json?all=1"):
        if (c.get("Labels") or {}).get(HELPER_LABEL):
            continue
        name = (c.get("Names") or ["?"])[0].lstrip("/")
        image = c.get("Image", "")
        out.append({"name": name, "image": image, "state": c.get("State", ""),
                    "looks_like_plex": "plex" in (name + " " + image).lower()})
    return sorted(out, key=lambda c: (not c["looks_like_plex"], c["name"].lower()))


def inspect(name: str) -> dict:
    try:
        return _json("GET", _c(name) + "/json")
    except DockerError as e:
        if "No such container" in str(e):
            raise DockerError(f"No container called '{name}'. Pick your Plex container again.")
        raise


def is_running(name: str) -> bool:
    return bool(inspect(name)["State"].get("Running"))


def stop(name: str) -> None:
    _request("POST", f"{_c(name)}/stop?t={STOP_TIMEOUT}", timeout=STOP_TIMEOUT + 60, ok=(204, 304))


def start(name: str) -> None:
    _request("POST", f"{_c(name)}/start", timeout=60, ok=(204, 304))


def _mounts(info: dict) -> list[dict]:
    """The Plex container's mounts the helper needs: its /config mount, or all of them if it has none."""
    ms = [m for m in info.get("Mounts") or [] if m.get("Type") in ("bind", "volume")]
    cfg = [m for m in ms if m.get("Destination") == "/config"]
    return cfg or ms


def _bind(m: dict) -> str:
    src = m["Name"] if m.get("Type") == "volume" else m["Source"]
    return f"{src}:{m['Destination']}:{'rw' if m.get('RW', True) else 'ro'}"


def host_path(path: str, mounts: list[dict]) -> str:
    """Turn a path inside the Plex container into the path on the Unraid server."""
    for m in sorted(mounts, key=lambda m: -len(m["Destination"])):
        d = m["Destination"].rstrip("/")
        if m.get("Type") == "bind" and (path == d or path.startswith(d + "/")):
            return m["Source"].rstrip("/") + path[len(d):]
    return path


def run_helper(image: str, mounts: list[dict], env: dict, script: str, on_output) -> int:
    """Run `script` in a throwaway container from `image`. Streams output; returns its exit code."""
    name = f"unraid-tools-plexdb-{uuid.uuid4().hex[:8]}"
    body = {
        "Image": image,
        "Entrypoint": ["/bin/sh", "-c"],
        "Cmd": [script, "plexdb", *[m["Destination"] for m in mounts]],
        "Env": [f"{k}={v}" for k, v in env.items()],
        "User": "0:0",
        "Tty": True,
        "Labels": {HELPER_LABEL: "1"},
        "HostConfig": {"Binds": [_bind(m) for m in mounts], "NetworkMode": "none"},
    }
    cid = _json("POST", "/containers/create?" + urlencode({"name": name}), body)["Id"]
    try:
        _request("POST", f"{_c(cid)}/start")
        deadline = time.time() + HELPER_TIMEOUT
        while True:
            state = inspect(cid)["State"]
            _, out = _request("GET", f"{_c(cid)}/logs?stdout=1&stderr=1")
            on_output(out.decode(errors="replace").replace("\r\n", "\n"))
            if not state.get("Running"):
                return int(state.get("ExitCode", -1))
            if time.time() > deadline:
                raise DockerError("The database job took too long and was stopped")
            time.sleep(1)
    finally:
        try:
            _request("DELETE", f"{_c(cid)}?force=1", ok=(200, 204, 404))
        except DockerError as e:
            log.warning("could not remove helper container %s: %s", name, e)


# ------------------------------------------------------------------ the database script

# Runs inside the helper as root. "$@" are the folders to search for the database.
# Lines starting with @@ are read by the app; everything else is shown as the log.
SCRIPT = r'''
SQLITE="${PLEX_SQLITE:-/usr/lib/plexmediaserver/Plex SQLite}"
[ -x "$SQLITE" ] || [ ! -x "/app/bin/Plex SQLite" ] || SQLITE="/app/bin/Plex SQLite"   # hotio's image
MAIN_NAME=com.plexapp.plugins.library.db
BLOBS_NAME=com.plexapp.plugins.library.blobs.db

if [ ! -x "$SQLITE" ]; then
  echo "ERROR: Plex SQLite was not found at $SQLITE. Is this a Plex Media Server container?"
  exit 10
fi

MAIN=""
for root in "$@"; do
  MAIN=$(find "$root" -maxdepth 7 -type f -name "$MAIN_NAME" -path "*/Plug-in Support/Databases/*" 2>/dev/null | head -n 1)
  [ -n "$MAIN" ] && break
done
if [ -z "$MAIN" ]; then
  echo "ERROR: Couldn't find $MAIN_NAME in the Plex container's appdata ($*)."
  exit 11
fi
DBDIR=$(dirname "$MAIN")
cd "$DBDIR" || exit 12
echo "@@DBDIR $DBDIR"
echo "Database folder: $DBDIR"

# ---- list backups: Plex's own dated copies, and the ones this app made
if [ "$MODE" = list ]; then
  for f in "$MAIN_NAME"-????-??-??; do
    [ -f "$f" ] || continue
    d=${f#"$MAIN_NAME"-}
    size=$(stat -c %s "$f")
    [ -f "$BLOBS_NAME-$d" ] && size=$((size + $(stat -c %s "$BLOBS_NAME-$d")))
    echo "@@ITEM plex $d $size $(stat -c %Y "$f")"
  done
  for dir in unraid-cleanup-backups/*/; do
    [ -f "$dir$MAIN_NAME" ] || continue
    echo "@@ITEM app $(basename "$dir") $(du -sb "$dir" | cut -f1) $(stat -c %Y "$dir")"
  done
  exit 0
fi

OWNER=$(stat -c %u:%g "$MAIN_NAME")
BK="$DBDIR/unraid-cleanup-backups/$STAMP"
n=2; while [ -e "$BK" ]; do BK="$DBDIR/unraid-cleanup-backups/${STAMP}_$n"; n=$((n + 1)); done   # never overwrite one
TMPD="$DBDIR/unraid-cleanup-tmp"

# Anything this script creates must end up owned by Plex's user, not root
restore_owner() {
  chown "$OWNER" "$MAIN_NAME"* "$BLOBS_NAME"* 2>/dev/null
  [ -d "$DBDIR/unraid-cleanup-backups" ] && chown -R "$OWNER" "$DBDIR/unraid-cleanup-backups" 2>/dev/null
  rm -rf "$TMPD"
}
trap restore_owner EXIT

DBS="$MAIN_NAME"
[ -f "$BLOBS_NAME" ] && DBS="$DBS $BLOBS_NAME"

# ---- room for a backup, an export and a new copy
need=0
for f in "$MAIN_NAME"* "$BLOBS_NAME"*; do
  [ -f "$f" ] && need=$((need + $(stat -c %s "$f")))
done
avail=$(( $(df -Pk . | awk 'NR==2 {print $4}') * 1024 ))
if [ "$MODE" = repair ]; then need=$((need * 3)); fi
if [ "$MODE" = restore ]; then need=$((need * 2)); fi
if [ "$avail" -lt "$need" ]; then
  echo "ERROR: Not enough free space next to the database: need about $((need / 1048576)) MB, have $((avail / 1048576)) MB."
  exit 13
fi

# ---- backup
echo
echo "Backing up the database files to $BK"
mkdir -p "$BK" || exit 14
for f in "$MAIN_NAME"* "$BLOBS_NAME"*; do
  [ -f "$f" ] || continue
  if ! cp -p "$f" "$BK/"; then echo "ERROR: Backup of $f failed, nothing was changed."; exit 14; fi
done
echo "@@BACKUP $BK"
echo "Backup done."

check() {  # $1 = database file; prints OK or the first problems
  r=$("$SQLITE" "$1" "PRAGMA integrity_check(20);" 2>&1)
  if [ "$r" = "ok" ]; then
    echo "  ${1##*/}: OK"
    return 0
  fi
  echo "  ${1##*/}: DAMAGED"
  echo "$r" | head -n 20 | sed 's/^/    /'
  return 1
}

# ---- restore a backup: copy it aside, make sure it's healthy, then swap it in
if [ "$MODE" = restore ]; then
  case "$RESTORE_KIND" in
    plex) src_main="$MAIN_NAME-$RESTORE_ID"; src_blobs="$BLOBS_NAME-$RESTORE_ID" ;;
    app)  src_main="unraid-cleanup-backups/$RESTORE_ID/$MAIN_NAME"; src_blobs="unraid-cleanup-backups/$RESTORE_ID/$BLOBS_NAME" ;;
    *)    echo "ERROR: Unknown kind of backup."; exit 30 ;;
  esac
  if [ ! -f "$src_main" ]; then echo "ERROR: Backup $src_main not found. Nothing was changed."; exit 30; fi
  echo
  echo "Restoring backup $RESTORE_ID"
  rm -rf "$TMPD"; mkdir -p "$TMPD" || exit 15
  RDBS="$MAIN_NAME"
  [ -f "$src_blobs" ] && RDBS="$RDBS $BLOBS_NAME"
  for db in $RDBS; do
    if [ "$db" = "$MAIN_NAME" ]; then src="$src_main"; else src="$src_blobs"; fi
    cp -p "$src" "$TMPD/$db" || { echo "ERROR: Couldn't copy $src. Nothing was changed."; exit 31; }
    for x in -wal -shm; do [ -f "$src$x" ] && cp -p "$src$x" "$TMPD/$db$x"; done
  done
  [ -f "$src_blobs" ] || echo "  This backup has no blobs database; the current one is kept."
  echo "Checking the backup"
  for db in $RDBS; do
    "$SQLITE" "$TMPD/$db" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 && rm -f "$TMPD/$db-wal" "$TMPD/$db-shm"
    if ! check "$TMPD/$db"; then
      echo "ERROR: The backup's $db is damaged, so it wasn't restored. Nothing was changed."
      exit 32
    fi
  done
  echo
  echo "Swapping in the backup"
  for db in $RDBS; do
    rm -f "$db-wal" "$db-shm"
    mv -f "$TMPD/$db" "$db" || { echo "ERROR: Couldn't replace $db. Your previous copy is in $BK."; exit 33; }
    [ -f "$TMPD/$db-wal" ] && mv -f "$TMPD/$db-wal" "$db-wal"
    echo "@@RESTORED $db"
  done
  echo "Restore complete."
  exit 0
fi

# ---- integrity check
echo
echo "Checking database integrity"
bad=0
for db in $DBS; do
  if check "$db"; then echo "@@CHECK $db ok"; else echo "@@CHECK $db damaged"; bad=1; fi
done

if [ "$MODE" != repair ]; then
  echo
  if [ $bad = 0 ]; then echo "All databases are OK."; else echo "Damage found. Run Repair to fix it."; fi
  exit 0
fi

# ---- repair: export and import each database into a fresh file, then swap them in together
rm -rf "$TMPD"; mkdir -p "$TMPD" || exit 15
for db in $DBS; do
  echo
  echo "Repairing $db"
  echo "  Exporting…"
  if ! "$SQLITE" "$db" ".output '$TMPD/$db.sql'" ".dump"; then
    echo "ERROR: Export of $db failed. The original database was not changed."
    exit 20
  fi
  echo "  Importing into a fresh database…"
  if ! "$SQLITE" "$TMPD/$db" < "$TMPD/$db.sql" > "$TMPD/$db.import.log" 2>&1; then
    head -n 20 "$TMPD/$db.import.log" | sed 's/^/    /'
    echo "ERROR: Import of $db failed. The original database was not changed."
    echo "Plex also keeps its own daily backups ($db-YYYY-MM-DD) in the database folder."
    exit 21
  fi
  rm -f "$TMPD/$db.sql"
  echo "  Checking the new copy…"
  if ! check "$TMPD/$db"; then
    echo "ERROR: The rebuilt $db is not healthy. The original database was not changed."
    exit 22
  fi
  echo "  Reindexing…"
  if ! "$SQLITE" "$TMPD/$db" "REINDEX;"; then
    echo "ERROR: Reindex of $db failed. The original database was not changed."
    exit 23
  fi
done

echo
echo "Swapping in the repaired databases"
for db in $DBS; do
  rm -f "$db-wal" "$db-shm"
  mv -f "$TMPD/$db" "$db" || { echo "ERROR: Couldn't replace $db. Restore it from $BK."; exit 24; }
  chmod --reference="$BK/$db" "$db" 2>/dev/null
  echo "@@REPAIRED $db"
done
echo "Repair complete."
exit 0
'''


def _parse(output: str) -> dict:
    res = {"checks": {}, "repaired": [], "restored": [], "items": [], "backup": None, "db_dir": None}
    for line in output.splitlines():
        parts = line.strip().split(" ", 2)
        tag = parts[0]
        if tag == "@@CHECK" and len(parts) == 3:
            res["checks"][parts[1]] = parts[2]
        elif tag == "@@REPAIRED" and len(parts) >= 2:
            res["repaired"].append(parts[1])
        elif tag == "@@RESTORED" and len(parts) >= 2:
            res["restored"].append(parts[1])
        elif tag == "@@ITEM":
            f = line.strip().split()
            if len(f) == 5 and f[3].isdigit() and f[4].isdigit():
                res["items"].append({"kind": f[1], "id": f[2], "size": int(f[3]), "mtime": int(f[4])})
        elif tag == "@@BACKUP":
            res["backup"] = line.strip()[len("@@BACKUP "):]
        elif tag == "@@DBDIR":
            res["db_dir"] = line.strip()[len("@@DBDIR "):]
    return res


def visible_log(output: str) -> str:
    return "\n".join(l for l in output.split("\n") if not l.startswith("@@"))


# ------------------------------------------------------------------ the job

def list_backups(container: str) -> dict:
    """Backups next to the Plex database. Plex keeps running: only the backup files are read."""
    if not container:
        raise DockerError("Choose your Plex container first")
    if not _run_lock.acquire(blocking=False):
        raise DockerError("A Plex database job is running; try again when it has finished")
    try:
        info = inspect(container)
        mounts = _mounts(info)
        out = ""

        def on_output(text):
            nonlocal out
            out = text

        code = run_helper(info["Image"], mounts, {"MODE": "list"}, SCRIPT, on_output)
        if code != 0:
            raise DockerError(visible_log(out).strip().splitlines()[-1] if out.strip() else f"exit code {code}")
        p = _parse(out)
        items = sorted(p["items"], key=lambda i: -i["mtime"])
        for i in items:
            i["source"] = "Plex" if i["kind"] == "plex" else "This app"
        return {"backups": items, "folder": host_path(p["db_dir"], mounts) if p["db_dir"] else None}
    finally:
        _run_lock.release()


def run(container: str, mode: str, job, restore: dict | None = None) -> dict:
    """Stop Plex; check, repair or restore the database; start Plex again."""
    if mode not in ("check", "repair", "restore"):
        raise ValueError("mode must be check, repair or restore")
    if mode == "restore" and not (restore and restore.get("kind") in ("plex", "app") and restore.get("id")):
        raise ValueError("restore needs a backup")
    if not container:
        raise DockerError("Choose your Plex container first")
    if not _run_lock.acquire(blocking=False):
        raise DockerError("A Plex database job is already running")
    try:
        return _run(container, mode, job, restore)
    finally:
        _run_lock.release()


def _run(container: str, mode: str, job, restore: dict | None = None) -> dict:
    lines: list[str] = []
    result = {"mode": mode, "container": container, "log": "", "outcome": None,
              "checks": {}, "repaired": [], "restored": [], "restore_from": restore, "backup": None, "backup_host": None, "restarted": None}
    job.result = result

    def say(msg: str):
        lines.append(msg)
        result["log"] = "\n".join(lines)

    info = inspect(container)
    mounts = _mounts(info)
    if not mounts:
        raise DockerError(f"'{container}' has no appdata folder mounted, so there's no database to check")
    was_running = bool(info["State"].get("Running"))

    if was_running:
        job.set_progress("stopping Plex…")
        say(f"Stopping {container}…")
        stop(container)
        for _ in range(30):
            if not is_running(container):
                break
            time.sleep(1)
        else:
            raise DockerError(f"{container} didn't stop, nothing was changed")
        say(f"{container} stopped.")
    else:
        say(f"{container} is already stopped; it will be left stopped afterwards.")

    head = "\n".join(lines)
    output = ""
    try:
        job.set_progress({"check": "checking the database…", "repair": "repairing the database…",
                          "restore": "restoring the backup…"}[mode])

        def on_output(text):
            nonlocal output
            output = text
            result["log"] = head + "\n" + visible_log(text)

        env = {"MODE": mode, "STAMP": time.strftime("%Y-%m-%d_%H%M%S")}
        if restore:
            env.update(RESTORE_KIND=restore["kind"], RESTORE_ID=restore["id"])
        code = run_helper(info["Image"], mounts, env, SCRIPT, on_output)
        parsed = _parse(output)
        result.update(checks=parsed["checks"], repaired=parsed["repaired"], restored=parsed["restored"],
                      backup=parsed["backup"])
        if parsed["backup"]:
            result["backup_host"] = host_path(parsed["backup"], mounts)
        lines[:] = [head, visible_log(output).rstrip()]
        if code != 0:
            result["outcome"] = "failed"
            say(f"\nThe database job stopped with an error (code {code}).")
        elif mode == "repair":
            result["outcome"] = "repaired"
        elif mode == "restore":
            result["outcome"] = "restored"
        else:
            result["outcome"] = "healthy" if all(v == "ok" for v in parsed["checks"].values()) else "damaged"
    except Exception as e:
        result["outcome"] = "failed"
        say(f"\nERROR: {e}")
        log.exception("plex %s failed", mode)
    finally:
        if was_running:
            job.set_progress("starting Plex…")
            try:
                start(container)
                result["restarted"] = True
                say(f"\n{container} started again.")
            except Exception as e:
                result["restarted"] = False
                say(f"\nERROR: couldn't start {container} again: {e}. Start it from the Docker tab.")
        result["log"] = "\n".join(lines)
    return result
