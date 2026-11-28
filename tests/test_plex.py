"""Plex database check/repair against a fake Docker daemon on a unix socket.

The fake daemon runs the real repair script locally with /bin/sh, and a small
Python stand-in for "Plex SQLite". A table called corrupt_marker makes the
stand-in report damage; it's left out of dumps, so a rebuilt copy is healthy.
"""
import json
import os
import socketserver
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, unquote, urlparse

import pytest
from fastapi.testclient import TestClient

from app import auth, config, jobs, plex
from app.main import app

FAKE_SQLITE = r'''#!PYTHON
import sqlite3, sys
db, cmds = sys.argv[1], sys.argv[2:]
con = sqlite3.connect(db)
if not cmds:
    con.executescript(sys.stdin.read()); con.commit(); sys.exit(0)
out = sys.stdout
for c in cmds:
    if c.startswith(".output "):
        out = open(c.split(" ", 1)[1].strip("'"), "w")
    elif c == ".dump":
        for line in con.iterdump():
            if "corrupt_marker" not in line:
                out.write(line + "\n")
        out.close()
    elif c.startswith("PRAGMA integrity_check"):
        bad = con.execute("select 1 from sqlite_master where name='corrupt_marker'").fetchone()
        print("*** in database main ***\nPage 5: btreeInitPage() returns error code 11" if bad else "ok")
    else:
        con.executescript(c)
con.commit()
'''

DB = "com.plexapp.plugins.library.db"
BLOBS = "com.plexapp.plugins.library.blobs.db"


class FakeDocker:
    def __init__(self, appdata, sqlite_bin):
        self.appdata, self.sqlite_bin = appdata, sqlite_bin
        self.plex_running = True
        self.calls, self.created = [], []
        self.helpers = {}


def make_handler(d: FakeDocker):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def address_string(self):
            return "unix"

        def _send(self, code, obj=None, raw=None):
            body = raw if raw is not None else (json.dumps(obj).encode() if obj is not None else b"")
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _route(self, method):
            u = urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else None
            parts = [unquote(p) for p in u.path.strip("/").split("/")]
            d.calls.append((method, u.path))
            if parts == ["containers", "json"]:
                return self._send(200, [
                    {"Names": ["/plex"], "Image": "plexinc/pms-docker", "State": "running" if d.plex_running else "exited"},
                    {"Names": ["/sonarr"], "Image": "linuxserver/sonarr", "State": "running"},
                    {"Names": ["/old-helper"], "Image": "x", "State": "exited", "Labels": {plex.HELPER_LABEL: "1"}}])
            if parts == ["containers", "create"]:
                cid = f"helper{len(d.created)}"
                d.created.append(body)
                d.helpers[cid] = {"body": body, "out": b"", "code": None}
                return self._send(201, {"Id": cid})
            if parts[0] != "containers" or len(parts) < 2:
                return self._send(404, {"message": "not found"})
            name, action = parts[1], (parts[2] if len(parts) > 2 else None)
            if name == "plex":
                if action == "json":
                    return self._send(200, {"State": {"Running": d.plex_running}, "Image": "sha256:plex",
                                            "Mounts": [{"Type": "bind", "Source": "/mnt/user/appdata/plex",
                                                        "Destination": d.appdata, "RW": True},
                                                       {"Type": "bind", "Source": "/mnt/user/media",
                                                        "Destination": "/media", "RW": False}]})
                if action == "stop":
                    was = d.plex_running
                    d.plex_running = False
                    return self._send(204 if was else 304)
                if action == "start":
                    d.plex_running = True
                    return self._send(204)
            h = d.helpers.get(name)
            if h:
                if action == "start":
                    b = h["body"]
                    env = dict(os.environ, PLEX_SQLITE=d.sqlite_bin, **dict(e.split("=", 1) for e in b["Env"]))
                    roots = [r for r in b["Cmd"][2:] if os.path.isdir(r)]
                    p = subprocess.run(["/bin/sh", "-c", b["Cmd"][0], b["Cmd"][1], *roots],
                                       env=env, capture_output=True)
                    h["out"], h["code"] = p.stdout + p.stderr, p.returncode
                    return self._send(204)
                if action == "json":
                    return self._send(200, {"State": {"Running": False, "ExitCode": h["code"]}})
                if action == "logs":
                    return self._send(200, raw=h["out"])
                if method == "DELETE":
                    return self._send(204)
            return self._send(404, {"message": f"No such container: {name}"})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_DELETE(self):
            self._route("DELETE")

    return H


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def make_db(path, rows=50, corrupt=False):
    con = sqlite3.connect(path)
    con.execute("create table metadata_items (id integer primary key, title text)")
    con.execute("create index ix_title on metadata_items(title)")
    con.executemany("insert into metadata_items(title) values (?)", [(f"Movie {i}",) for i in range(rows)])
    if corrupt:
        con.execute("create table corrupt_marker (x)")
    con.commit()
    con.close()


@pytest.fixture
def docker(tmp_path, monkeypatch):
    appdata = tmp_path / "plex-config"
    dbdir = appdata / "Library/Application Support/Plex Media Server/Plug-in Support/Databases"
    dbdir.mkdir(parents=True)
    make_db(dbdir / DB)
    make_db(dbdir / BLOBS, rows=5)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "Plex SQLite"
    fake.write_text(FAKE_SQLITE.replace("PYTHON", sys.executable))
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)

    d = FakeDocker(str(appdata), str(fake))
    d.dbdir = dbdir
    sock = str(tmp_path / "docker.sock")
    srv = _Server(sock, make_handler(d))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(plex, "DOCKER_SOCK", sock)
    yield d
    srv.shutdown()
    srv.server_close()


class FakeJob:
    def __init__(self):
        self.result, self.progress = None, ""

    def set_progress(self, m):
        self.progress = m


def rows(path):
    con = sqlite3.connect(path)
    try:
        return con.execute("select count(*) from metadata_items").fetchone()[0]
    finally:
        con.close()


def test_lists_containers_plex_first_and_hides_helpers(docker):
    cs = plex.list_containers()
    assert [c["name"] for c in cs] == ["plex", "sonarr"]
    assert cs[0]["looks_like_plex"] and not cs[1]["looks_like_plex"]


def test_check_healthy_backs_up_and_restarts(docker):
    r = plex.run("plex", "check", FakeJob())
    assert r["outcome"] == "healthy", r["log"]
    assert r["checks"] == {DB: "ok", BLOBS: "ok"}
    assert r["restarted"] is True and docker.plex_running
    # stopped before the helper ran, started after
    actions = [p for m, p in docker.calls if m == "POST"]
    assert actions.index("/containers/plex/stop") < actions.index("/containers/create") < actions.index("/containers/plex/start")
    # backup of both databases, reported as the path on the Unraid server
    bk = r["backup"]
    assert sorted(os.listdir(bk)) == [BLOBS, DB]
    assert r["backup_host"].startswith("/mnt/user/appdata/plex/Library/Application Support/")
    # the helper: Plex's own image, no network, only the appdata mount (not media)
    h = docker.created[0]
    assert h["Image"] == "sha256:plex" and h["HostConfig"]["NetworkMode"] == "none"
    assert h["HostConfig"]["Binds"] == [f"/mnt/user/appdata/plex:{docker.appdata}:rw",
                                        "/mnt/user/media:/media:ro"]
    assert "@@" not in r["log"] and "All databases are OK." in r["log"]


def test_damaged_then_repair(docker):
    os.remove(docker.dbdir / DB)
    make_db(docker.dbdir / DB, rows=50, corrupt=True)

    r = plex.run("plex", "check", FakeJob())
    assert r["outcome"] == "damaged"
    assert r["checks"][DB] == "damaged" and r["checks"][BLOBS] == "ok"
    assert "btreeInitPage" in r["log"]

    r = plex.run("plex", "repair", FakeJob())
    assert r["outcome"] == "repaired", r["log"]
    assert sorted(r["repaired"]) == [BLOBS, DB]
    assert rows(docker.dbdir / DB) == 50          # data kept
    assert rows(os.path.join(r["backup"], DB)) == 50
    assert not (docker.dbdir / "unraid-cleanup-tmp").exists()
    assert docker.plex_running

    assert plex.run("plex", "check", FakeJob())["outcome"] == "healthy"


def test_failed_import_leaves_original_alone(docker):
    os.remove(docker.dbdir / DB)
    make_db(docker.dbdir / DB, corrupt=True)
    before = (docker.dbdir / DB).read_bytes()
    # a stand-in that can export but fails every import
    src = open(docker.sqlite_bin).read().replace("con.executescript(sys.stdin.read())", "sys.exit(1)")
    open(docker.sqlite_bin, "w").write(src)
    r = plex.run("plex", "repair", FakeJob())
    assert r["outcome"] == "failed"
    assert "Import of" in r["log"] and "original database was not changed" in r["log"]
    assert (docker.dbdir / DB).read_bytes() == before
    assert r["restarted"] is True and docker.plex_running


def test_stopped_plex_stays_stopped(docker):
    docker.plex_running = False
    r = plex.run("plex", "check", FakeJob())
    assert r["outcome"] == "healthy"
    assert r["restarted"] is None and not docker.plex_running


def test_unknown_container_is_rejected_before_anything_stops(docker):
    with pytest.raises(plex.DockerError, match="No container called"):
        plex.run("nope", "check", FakeJob())
    assert not any(p.endswith("/stop") for _, p in docker.calls)


# ------------------------------------------------------------------ through the API

@pytest.fixture
def client(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    monkeypatch.setattr(config, "SETTINGS_FILE", cfg / "settings.json")
    monkeypatch.setattr(config, "DELETION_LOG", cfg / "deletions.log")
    auth._cache.update(mtime=None, data=None)
    c = TestClient(app, follow_redirects=False)
    assert c.post("/api/auth/setup", json={"username": "admin", "password": "correct horse battery"}).status_code == 200
    yield c
    auth._cache.update(mtime=None, data=None)


def test_api_without_docker_socket(client, monkeypatch, tmp_path):
    monkeypatch.setattr(plex, "DOCKER_SOCK", str(tmp_path / "missing.sock"))
    r = client.get("/api/plex/containers")
    assert r.status_code == 502 and "docker.sock" in r.json()["detail"]
    assert client.post("/api/plex/check").status_code == 400   # no container chosen


def test_api_check_flow(client, docker):
    r = client.get("/api/plex/containers").json()
    assert r["selected"] == "" and r["containers"][0]["name"] == "plex"
    assert client.put("/api/plex/container", json={"name": "missing"}).status_code == 502
    assert client.put("/api/plex/container", json={"name": "plex"}).status_code == 200
    assert client.get("/api/plex/containers").json()["selected"] == "plex"
    assert client.post("/api/plex/explode").status_code == 404

    jid = client.post("/api/plex/check").json()["job_id"]
    for _ in range(200):
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    assert j["status"] == "done" and j["result"]["outcome"] == "healthy"
    assert jobs.latest("plex").id == jid
    assert "plex: check on plex: healthy" in config.DELETION_LOG.read_text()


# ------------------------------------------------------------------ backups and restore

def test_lists_plex_and_app_backups_without_stopping_plex(docker):
    make_db(docker.dbdir / f"{DB}-2026-11-20", rows=40)
    make_db(docker.dbdir / f"{BLOBS}-2026-11-20", rows=4)
    os.utime(docker.dbdir / f"{DB}-2026-11-20", (1, 1))
    r = plex.list_backups("plex")
    assert [(b["kind"], b["id"], b["source"]) for b in r["backups"]] == [("plex", "2026-11-20", "Plex")]
    assert r["backups"][0]["size"] > 0
    assert r["folder"].startswith("/mnt/user/appdata/plex/") and r["folder"].endswith("/Databases")
    assert not any(p.endswith(("/stop", "/start")) for _, p in docker.calls if "plex" in p)

    bk = plex.run("plex", "check", FakeJob())["backup"]
    kinds = [(b["kind"], b["id"]) for b in plex.list_backups("plex")["backups"]]
    assert kinds == [("app", os.path.basename(bk)), ("plex", "2026-11-20")]   # newest first


def test_restore_plex_backup(docker):
    make_db(docker.dbdir / f"{DB}-2026-11-20", rows=40)
    make_db(docker.dbdir / f"{BLOBS}-2026-11-20", rows=4)
    (docker.dbdir / f"{DB}-wal").write_bytes(b"stale wal")   # must not be applied to the restored copy
    r = plex.run("plex", "restore", FakeJob(), {"kind": "plex", "id": "2026-11-20"})
    assert r["outcome"] == "restored", r["log"]
    assert sorted(r["restored"]) == [BLOBS, DB]
    assert rows(docker.dbdir / DB) == 40 and rows(docker.dbdir / BLOBS) == 4
    assert not (docker.dbdir / f"{DB}-wal").exists()
    assert rows(os.path.join(r["backup"], DB)) == 50           # what was there before is kept
    assert (docker.dbdir / f"{DB}-2026-11-20").exists()         # Plex's backup itself is untouched
    assert r["restarted"] is True and docker.plex_running

    # and the app's own backup of the pre-restore database can be restored back
    app_id = os.path.basename(r["backup"])
    r = plex.run("plex", "restore", FakeJob(), {"kind": "app", "id": app_id})
    assert r["outcome"] == "restored", r["log"]
    assert rows(docker.dbdir / DB) == 50


def test_damaged_backup_is_not_restored(docker):
    make_db(docker.dbdir / f"{DB}-2026-11-20", corrupt=True)
    before = (docker.dbdir / DB).read_bytes()
    r = plex.run("plex", "restore", FakeJob(), {"kind": "plex", "id": "2026-11-20"})
    assert r["outcome"] == "failed" and "damaged, so it wasn't restored" in r["log"]
    assert (docker.dbdir / DB).read_bytes() == before
    assert docker.plex_running


def test_api_restore_only_listed_backups(client, docker):
    make_db(docker.dbdir / f"{DB}-2026-11-20", rows=40)
    assert client.put("/api/plex/container", json={"name": "plex"}).status_code == 200
    b = client.get("/api/plex/backups").json()["backups"]
    assert [x["id"] for x in b] == ["2026-11-20"]
    for bad in ({"kind": "plex", "id": "2026-11-21"}, {"kind": "app", "id": "../../etc"},
                {"kind": "plex", "id": "2026-11-20/../x"}):
        assert client.post("/api/plex/restore", json=bad).status_code == 404
    jid = client.post("/api/plex/restore", json={"kind": "plex", "id": "2026-11-20"}).json()["job_id"]
    for _ in range(200):
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    assert j["result"]["outcome"] == "restored"
    assert "restore of plex backup 2026-11-20 on plex: restored" in config.DELETION_LOG.read_text()
