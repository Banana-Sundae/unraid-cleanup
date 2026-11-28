"""App database health: find the SQLite databases in appdata and report on them.

Read only. Every database is opened with SQLite's mode=ro (and query_only on), so
nothing is ever written. When the appdata mount itself is read-only, databases in WAL
mode can't be opened normally; they are then read as an immutable snapshot, which is
fine for sizes but can show stale or inconsistent results while the app is writing.
"""
import json
import os
import sqlite3
import time
from urllib.parse import quote

from . import config, hostinfo

EXTS = (".db", ".sqlite", ".sqlite3", ".db3")
HEADER = b"SQLite format 3\x00"
# Huge folders that never hold app databases (Plex metadata alone is millions of files)
SKIP_DIRS = {"Cache", "Metadata", "Media", "Crash Reports", "Logs", "Codecs", "Drivers", "Updates",
             "transcode", "Transcode", "node_modules", ".git", "__pycache__", "MediaCover", "cache"}
MAX_DEPTH = 8
QUICK_CHECK_MAX = 1024 ** 3      # quick_check during a scan only for databases up to 1 GB
HISTORY_POINTS = 120


def appdata_dir(cfg: dict) -> str:
    return (cfg.get("appdata_path") or os.environ.get("APPDATA_ROOT")
            or os.path.join(hostinfo.mnt_dir(), "user", "appdata"))


def history_file():
    return config.CONFIG_DIR / "db_history.json"


def _is_sqlite(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(16) == HEADER
    except OSError:
        return False


def find_databases(root: str, progress=lambda m: None) -> list[dict]:
    if not os.path.isdir(root):
        raise FileNotFoundError(f"Appdata folder not found: {root} (see Settings › Server tools)")
    root = os.path.normpath(root)
    found = []
    for d, subdirs, files in os.walk(root):
        depth = d[len(root):].count(os.sep)
        subdirs[:] = [s for s in subdirs if s not in SKIP_DIRS and depth < MAX_DEPTH]
        progress(f"looking in {d[len(root):] or '/'}")
        for f in files:
            if not f.lower().endswith(EXTS):
                continue
            p = os.path.join(d, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size < 512 or not _is_sqlite(p):
                continue
            wal = 0
            try:
                wal = os.stat(p + "-wal").st_size
            except OSError:
                pass
            rel = os.path.relpath(p, root)
            found.append({"path": p, "rel": rel, "app": rel.split(os.sep)[0], "name": f,
                          "size": st.st_size, "wal_size": wal, "mtime": st.st_mtime})
    found.sort(key=lambda x: x["size"] + x["wal_size"], reverse=True)
    return found


def _connect(path: str) -> tuple[sqlite3.Connection, bool]:
    """Open read-only. Returns (connection, snapshot) where snapshot means immutable mode."""
    base = "file:" + quote(path) + "?mode=ro"
    for uri, snap in ((base, False), (base + "&immutable=1", True)):
        try:
            con = sqlite3.connect(uri, uri=True, timeout=2, check_same_thread=False)
            con.execute("PRAGMA query_only=1")
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
            return con, snap
        except sqlite3.Error:
            continue
    raise sqlite3.OperationalError("cannot open the database read-only")


def inspect(path: str, integrity: str | None = "quick") -> dict:
    """Pages, free space, biggest tables and an integrity check, all read-only."""
    out = {"error": None, "snapshot": False, "integrity": None, "tables": [], "free_bytes": None,
           "journal_mode": None}
    try:
        con, out["snapshot"] = _connect(path)
    except sqlite3.Error as e:
        out["error"] = str(e)
        return out
    try:
        page_size = con.execute("PRAGMA page_size").fetchone()[0]
        out["free_bytes"] = con.execute("PRAGMA freelist_count").fetchone()[0] * page_size
        out["journal_mode"] = con.execute("PRAGMA journal_mode").fetchone()[0]
        try:
            rows = con.execute("SELECT name, SUM(pgsize) FROM dbstat GROUP BY name "
                               "ORDER BY 2 DESC LIMIT 6").fetchall()
            out["tables"] = [{"name": n, "size": s} for n, s in rows]
        except sqlite3.Error:
            names = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            counts = []
            for n in names[:60]:
                try:
                    counts.append({"name": n, "rows": con.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0]})
                except sqlite3.Error:
                    pass
            out["tables"] = sorted(counts, key=lambda t: t["rows"], reverse=True)[:6]
        if integrity:
            pragma = "quick_check" if integrity == "quick" else "integrity_check"
            res = [r[0] for r in con.execute(f"PRAGMA {pragma}(20)")]
            out["integrity"] = {"kind": integrity, "ok": res == ["ok"], "messages": res[:20]}
    except sqlite3.Error as e:
        out["error"] = str(e)
    finally:
        con.close()
    return out


# ---------------------------------------------------------------- size history

def _load_history() -> dict:
    try:
        return json.loads(history_file().read_text())
    except (OSError, ValueError):
        return {}


def record_sizes(dbs: list[dict], now: float | None = None) -> dict:
    """Store one size point per database per day; returns the updated history."""
    now = now or time.time()
    hist = _load_history()
    day = int(now // 86400)
    for db in dbs:
        pts = hist.setdefault(db["path"], [])
        size = db["size"] + db["wal_size"]
        if pts and int(pts[-1][0] // 86400) == day:
            pts[-1] = [now, size]
        else:
            pts.append([now, size])
        del pts[:-HISTORY_POINTS]
    try:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = history_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(hist))
        tmp.replace(history_file())
    except OSError:
        pass
    return hist


def growth(points: list, days: int = 7, now: float | None = None) -> dict | None:
    """Change in size over about `days` days: the oldest point inside the window vs the newest."""
    now = now or time.time()
    if len(points) < 2:
        return None
    window = [p for p in points if p[0] >= now - days * 86400]
    first = window[0] if window and window[0] is not points[-1] else points[-2]
    span = (points[-1][0] - first[0]) / 86400
    if span < 0.5:
        return None
    return {"bytes": points[-1][1] - first[1], "days": round(span, 1)}


# ---------------------------------------------------------------- hints

def hints(db: dict) -> list[str]:
    out = []
    app, name = db["app"].lower(), db["name"].lower()
    free = db.get("free_bytes") or 0
    total = db["size"] or 1
    if free > 100 * 1024 ** 2 and free / total > 0.2:
        out.append(f"About {free / 1024 ** 3:.1f} GB is free space inside the file. A VACUUM, with the app "
                   "stopped and a backup taken, would give it back.")
    if db["wal_size"] > max(256 * 1024 ** 2, total):
        out.append("The write-ahead log is bigger than the database. It usually shrinks when the app "
                   "restarts or checkpoints.")
    if "autobrr" in app:
        out.append("autobrr keeps every release it sees. Deleting old releases in autobrr's release "
                   "settings is the usual way to shrink it.")
    if name == "logs.db" and any(a in app for a in ("sonarr", "radarr", "lidarr", "readarr", "prowlarr", "whisparr")):
        out.append("This is the log database. Clearing the log events from the app's System pages shrinks it.")
    if "plex" in app and "library" in name:
        out.append("Plex's library database: use the Plex database tools to check or repair it.")
    if db.get("integrity") and not db["integrity"]["ok"]:
        out.append("The integrity check found problems. Stop the app and restore from a backup or "
                   "repair the file before it gets worse.")
    return out


# ---------------------------------------------------------------- jobs

def scan(cfg: dict, progress) -> dict:
    root = appdata_dir(cfg)
    dbs = find_databases(root, progress)
    hist = record_sizes(dbs)
    for i, db in enumerate(dbs, 1):
        progress(f"checking {i}/{len(dbs)}: {db['rel']}")
        big = db["size"] > QUICK_CHECK_MAX
        db.update(inspect(db["path"], None if big else "quick"))
        db["integrity_skipped"] = big
        db["growth_7d"] = growth(hist.get(db["path"], []))
        db["hints"] = hints(db)
        db["id"] = str(i)
    apps = {}
    for db in dbs:
        a = apps.setdefault(db["app"], {"app": db["app"], "size": 0, "count": 0})
        a["size"] += db["size"] + db["wal_size"]
        a["count"] += 1
    return {
        "root": root, "databases": dbs, "apps": sorted(apps.values(), key=lambda a: a["size"], reverse=True),
        "total": sum(d["size"] + d["wal_size"] for d in dbs),
        "problems": sum(1 for d in dbs if d.get("integrity") and not d["integrity"]["ok"]),
        "scanned_at": time.time(),
    }


def sizes_only(cfg: dict) -> list[dict]:
    """Cheap version for scheduled checks: find and stat, record history, no SQLite opened."""
    dbs = find_databases(appdata_dir(cfg))
    hist = record_sizes(dbs)
    for db in dbs:
        db["growth_7d"] = growth(hist.get(db["path"], []))
    return dbs
