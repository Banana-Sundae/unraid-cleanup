"""Server tools: health, app databases, cache and mover, alerts (all read-only)."""
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from app import alerts, config, dbhealth, hostinfo
from app.main import app

USER, PASSWORD = "admin", "correct horse battery"
MB = 1024 ** 2

VAR_INI = '''version="7.0.1"
mdState="STARTED"
mdNumDisabled="0"
mdNumInvalid="0"
mdNumMissing="0"
mdResync="0"
mdResyncPos="0"
mdResyncSize="0"
sbSynced="1764000000"
sbSynced2="1764030000"
sbSyncErrs="3"
shareMoverSchedule="40 3 * * *"
'''

DISKS_INI = '''["parity"]
name="parity"
device="sdb"
id="WDC_PARITY"
status="DISK_OK"
temp="*"
numErrors="0"
type="Parity"
size="11718885324"
["disk1"]
name="disk1"
device="sdc"
id="WDC_ONE"
status="DISK_OK"
temp="38"
numErrors="0"
type="Data"
size="11718885324"
fsType="xfs"
fsSize="11718885324"
fsFree="1171888532"
["disk2"]
name="disk2"
device="sdd"
id="WDC_TWO"
status="DISK_OK"
temp="55"
numErrors="4"
type="Data"
size="11718885324"
["disk3"]
name="disk3"
device=""
status="DISK_NP"
type="Data"
["cache"]
name="cache"
device="nvme0n1"
status="DISK_OK"
temp="41"
numErrors="0"
type="Cache"
'''

SHARES_INI = '''["appdata"]
name="appdata"
useCache="only"
cachePool="cache"
["downloads"]
name="downloads"
useCache="yes"
cachePool="cache"
["media"]
name="media"
useCache="no"
cachePool=""
'''


def mkdb(path, rows=200, wal=False, blob=2000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE release (id INTEGER PRIMARY KEY, name TEXT, data BLOB)")
    con.execute("CREATE TABLE small (id INTEGER PRIMARY KEY)")
    con.executemany("INSERT INTO release (name, data) VALUES (?, ?)",
                    [(f"r{i}", b"x" * blob) for i in range(rows)])
    con.commit()
    con.close()


def mk(path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)


class Hook(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.server.got.append((self.path, dict(self.headers), self.rfile.read(n)))
        self.send_response(200)
        self.end_headers()


@pytest.fixture(scope="module")
def hook():
    srv = HTTPServer(("127.0.0.1", 0), Hook)
    srv.got = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture(scope="module")
def host(tmp_path_factory):
    base = tmp_path_factory.mktemp("host")
    cfgdir = tmp_path_factory.mktemp("config-server")
    config.CONFIG_DIR = cfgdir
    config.SETTINGS_FILE = cfgdir / "settings.json"
    config.DELETION_LOG = cfgdir / "deletions.log"

    em = base / "emhttp"
    em.mkdir()
    (em / "var.ini").write_text(VAR_INI)
    (em / "disks.ini").write_text(DISKS_INI)
    (em / "shares.ini").write_text(SHARES_INI)

    mnt = base / "mnt"
    for d in ("user", "user0", "disk1", "disks"):
        (mnt / d).mkdir(parents=True)
    mk(str(mnt / "cache/downloads/Big.Torrent/file.mkv"), 300 * MB)
    mk(str(mnt / "cache/downloads/small.bin"), 1 * MB)
    mk(str(mnt / "cache/media/stray.mkv"), 50 * MB)
    mk(str(mnt / "cache/notashare/x.bin"), 2 * MB)

    appdata = mnt / "user/appdata"
    mkdb(str(appdata / "autobrr/autobrr.db"), rows=3000, wal=True)
    con = sqlite3.connect(str(appdata / "autobrr/autobrr.db"))
    con.execute("DELETE FROM release WHERE id > 100")   # leaves free pages inside the file
    con.commit()
    con.close()
    mkdb(str(appdata / "sonarr/logs.db"), rows=50)
    mkdb(str(appdata / "plex/Library/Cache/ignored.db"), rows=5)   # inside a skipped folder
    os.makedirs(appdata / "broken")
    with open(appdata / "broken/app.db", "wb") as f:              # SQLite header, garbage after it
        f.write(b"SQLite format 3\x00" + os.urandom(4096))
    (appdata / "sonarr/config.xml").write_text("<Config/>")

    os.environ["HOST_EMHTTP"] = str(em)
    os.environ["HOST_MNT"] = str(mnt)
    os.environ["APPDATA_ROOT"] = str(appdata)
    yield {"em": em, "mnt": mnt, "appdata": appdata}
    for k in ("HOST_EMHTTP", "HOST_MNT", "APPDATA_ROOT"):
        os.environ.pop(k, None)


@pytest.fixture(scope="module")
def client(host):
    c = TestClient(app, follow_redirects=False)
    assert c.post("/api/auth/setup", json={"username": USER, "password": PASSWORD}).status_code == 200
    return c


def scan(c, kind, **body):
    jid = c.post(f"/api/scan/{kind}", json=body).json()["job_id"]
    for _ in range(400):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] != "running":
            assert j["status"] == "done", j
            return j
        time.sleep(0.05)
    raise AssertionError("scan timed out")


# ------------------------------------------------------------------ host info

def test_parse_ini_handles_sections_and_quotes():
    ini = hostinfo.parse_ini('top="1"\n["disk1"]\nname="disk1"\ntemp=*\n')
    assert ini[""]["top"] == "1"
    assert ini["disk1"] == {"name": "disk1", "temp": "*"}


def test_health_endpoint(client):
    h = client.get("/api/server/health").json()
    assert h["available"] == {"emhttp": True, "mnt": True}
    a = h["array"]
    assert a["state"] == "STARTED" and a["parity_last_errors"] == 3 and a["parity_last"] == 1764030000
    names = [d["name"] for d in h["disks"]]
    assert names == ["parity", "disk1", "disk2", "cache"]         # empty slot dropped, parity first
    disks = {d["name"]: d for d in h["disks"]}
    assert disks["parity"]["spun_down"] and disks["parity"]["temp_c"] is None
    assert disks["disk2"]["errors"] == 4 and disks["disk2"]["temp_c"] == 55
    assert disks["disk1"]["fs_free"] == 1171888532 * 1024
    assert [p["name"] for p in h["pools"]] == ["cache"]


def test_health_without_mounts(client, host, monkeypatch):
    monkeypatch.setenv("HOST_EMHTTP", str(host["em"] / "nope"))
    monkeypatch.setenv("HOST_MNT", str(host["mnt"] / "nope"))
    h = client.get("/api/server/health").json()
    assert h["available"] == {"emhttp": False, "mnt": False}
    assert h["array"] is None and h["disks"] is None and h["pools"] == []


def test_describe_cron():
    assert hostinfo.describe_cron("40 3 * * *") == "daily at 03:40"
    assert hostinfo.describe_cron("0 4 * * 0") == "every Sunday at 04:00"
    assert hostinfo.describe_cron("0 4 1 * *") == "monthly on day 1 at 04:00"
    assert hostinfo.describe_cron("*/5 * * * *") == "*/5 * * * *"


def test_cache_scan(client):
    j = scan(client, "cache", pool="cache")
    r = j["result"]
    by = {s["share"]: s for s in r["shares"]}
    assert list(by)[:2] == ["downloads", "media"]                  # biggest first
    assert by["downloads"]["mover"] == "moves" and by["downloads"]["size"] == 301 * MB
    assert by["downloads"]["top"][0]["name"] == "Big.Torrent"
    assert by["media"]["mover"] == "stray"                        # array-only share with files on the pool
    assert by["notashare"]["mover"] == "unknown"
    assert r["will_move"] == 301 * MB
    assert r["mover_schedule"] == "daily at 03:40"
    assert "_tree" not in r


def test_cache_scan_rejects_bad_pool(client):
    for bad in ("../etc", "user", ""):
        jid = client.post("/api/scan/cache", json={"pool": bad}).json()["job_id"]
        for _ in range(100):
            j = client.get(f"/api/jobs/{jid}").json()
            if j["status"] != "running":
                break
            time.sleep(0.02)
        assert j["status"] == "error"


# ------------------------------------------------------------------ app databases

def test_database_scan(client, host):
    before = {p: os.path.getmtime(p) for p in map(str, host["appdata"].rglob("*.db"))}
    r = scan(client, "databases")["result"]
    rels = [d["rel"] for d in r["databases"]]
    assert "plex/Library/Cache/ignored.db" not in rels
    assert set(rels) == {"autobrr/autobrr.db", "sonarr/logs.db", "broken/app.db"}
    by = {d["rel"]: d for d in r["databases"]}
    ab = by["autobrr/autobrr.db"]
    assert ab["integrity"]["ok"] and ab["free_bytes"] > 0
    assert ab["tables"] and ab["tables"][0]["name"] == "release"
    assert any("autobrr" in h for h in ab["hints"])
    assert any("log database" in h for h in by["sonarr/logs.db"]["hints"])
    broken = by["broken/app.db"]
    assert broken["error"] or not broken["integrity"]["ok"]
    assert r["apps"][0]["app"] == "autobrr"
    # read-only: nothing was modified
    assert before == {p: os.path.getmtime(p) for p in before}
    assert (config.CONFIG_DIR / "db_history.json").exists()


def test_full_check_only_by_id(client):
    j = scan(client, "databases")
    db = next(d for d in j["result"]["databases"] if d["rel"] == "sonarr/logs.db")
    res = client.post("/api/db/check", json={"job_id": j["id"], "id": db["id"]})
    assert res.status_code == 200
    jid = res.json()["job_id"]
    for _ in range(200):
        c = client.get(f"/api/jobs/{jid}").json()
        if c["status"] != "running":
            break
        time.sleep(0.02)
    assert c["status"] == "done" and c["result"]["integrity"] == {"kind": "full", "ok": True, "messages": ["ok"]}
    assert client.post("/api/db/check", json={"job_id": j["id"], "id": "999"}).status_code == 404
    assert client.post("/api/db/check", json={"job_id": "nope", "id": "1"}).status_code == 404


def test_growth_and_history(tmp_path):
    day = 86400
    now = 100 * day
    pts = [[now - 10 * day, 100], [now - 6 * day, 200], [now - 1 * day, 260], [now, 500]]
    g = dbhealth.growth(pts, now=now)
    assert g == {"bytes": 300, "days": 6.0}
    assert dbhealth.growth([[now, 1]], now=now) is None
    # one point per day: a second scan the same day replaces the point
    dbs = [{"path": "/x.db", "size": 10, "wal_size": 0}]
    dbhealth.record_sizes(dbs, now=now)
    dbs[0]["size"] = 20
    hist = dbhealth.record_sizes(dbs, now=now + 60)
    assert hist["/x.db"][-1][1] == 20 and len([p for p in hist["/x.db"] if p[0] >= now]) == 1


def test_readonly_wal_database_opens_as_snapshot(tmp_path):
    p = str(tmp_path / "ro" / "wal.db")
    mkdb(p, rows=10, wal=True)
    os.chmod(tmp_path / "ro", 0o555)
    os.chmod(p, 0o444)
    try:
        res = dbhealth.inspect(p)
        assert res["error"] is None and res["integrity"]["ok"]
    finally:
        os.chmod(tmp_path / "ro", 0o755)


# ------------------------------------------------------------------ alerts

def test_alert_settings_masked_and_validated(client, hook):
    url = f"http://127.0.0.1:{hook.server_address[1]}/topic"
    s = client.get("/api/settings").json()
    s.update(alert_webhook_url=url, alert_webhook_kind="ntfy", alert_db_gb=0.0001, alert_disk_temp_c=50)
    r = client.put("/api/settings", json=s)
    assert r.status_code == 200, r.text
    masked = r.json()["settings"]["alert_webhook_url"]
    assert masked.startswith(config.MASK) and url not in masked
    # sending the masked value back keeps the stored URL
    s2 = r.json()["settings"]
    assert client.put("/api/settings", json=s2).status_code == 200
    assert config.load()["alert_webhook_url"] == url
    bad = dict(s2, alert_webhook_kind="carrier-pigeon")
    assert client.put("/api/settings", json=bad).status_code == 400
    bad = dict(s2, alert_pool_pct=-1)
    assert client.put("/api/settings", json=bad).status_code == 400


def test_alerts_run_notifies_once(client, hook):
    hook.got.clear()
    s = client.post("/api/alerts/run").json()
    keys = set(s["active"])
    assert "disk:disk2:errors" in keys and "disk:disk2:temp" in keys and "array:parity" in keys
    assert "db:autobrr/autobrr.db:size" in keys
    assert len(hook.got) == 1
    path, headers, body = hook.got[0]
    assert path == "/topic" and "new alert" in headers["Title"] and b"disk2" in body
    # same problems on the next run: no second notification
    s = client.post("/api/alerts/run").json()
    assert s["new"] == [] and len(hook.got) == 1
    # a fixed problem is logged as cleared
    cfg = config.load()
    cfg["alert_disk_temp_c"] = 0
    alerts.run(cfg)
    st = client.get("/api/alerts").json()
    assert "disk:disk2:temp" not in st["active"]
    assert any(x["event"] == "cleared" and "disk2" in x["title"] for x in st["log"])


def test_alerts_test_notification(client, hook):
    hook.got.clear()
    assert client.post("/api/alerts/test").status_code == 200
    assert len(hook.got) == 1


def test_discord_and_json_payloads(hook):
    url = f"http://127.0.0.1:{hook.server_address[1]}/h"
    hook.got.clear()
    alerts.send({"alert_webhook_url": url, "alert_webhook_kind": "discord"}, "T", "B")
    alerts.send({"alert_webhook_url": url, "alert_webhook_kind": "json"}, "T", "B")
    assert json.loads(hook.got[0][2]) == {"content": "**T**\nB"}
    assert json.loads(hook.got[1][2]) == {"title": "T", "message": "B"}
    with pytest.raises(ValueError):
        alerts.send({"alert_webhook_url": "", "alert_webhook_kind": "json"}, "T", "B")


def test_new_pages_need_login(host):
    anon = TestClient(app, follow_redirects=False)
    for path in ("/api/server/health", "/api/alerts", "/api/server/pools"):
        assert anon.get(path).status_code == 401


def test_folder_picker_host_root(client, host):
    r = client.get("/api/fs/dirs", params={"root": "host", "path": str(host["mnt"] / "user")}).json()
    assert r["root"] == os.path.realpath(host["mnt"]) and r["dirs"] == ["appdata"]
    # never outside the host root
    r = client.get("/api/fs/dirs", params={"root": "host", "path": "/etc"}).json()
    assert r["path"] == os.path.realpath(host["mnt"])
    r = client.get("/api/fs/dirs", params={"root": "host", "path": str(host["mnt"] / ".." / "emhttp")}).json()
    assert r["path"] == os.path.realpath(host["mnt"])


def test_folder_picker_host_root_missing(client, host, monkeypatch):
    monkeypatch.setenv("HOST_MNT", str(host["mnt"] / "nope"))
    assert client.get("/api/fs/dirs", params={"root": "host"}).status_code == 404
