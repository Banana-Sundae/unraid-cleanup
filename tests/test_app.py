"""End-to-end tests: fake media library + fake Sonarr/Radarr + the real FastAPI app."""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app import auth, config, fsops
from app.main import app

GB = 1024 ** 3
USER, PASSWORD = "admin", "correct horse battery"


# ------------------------------------------------------------------ fake *arr
CALLS = []
PROFILES = [{"id": 1, "name": "HD-1080p"}, {"id": 2, "name": "Ultra-HD"}]
SERIES = [{"id": 7, "title": "Big Show", "year": 2010, "titleSlug": "big-show", "status": "ended", "tvdbId": 4242,
           "qualityProfileId": 2,
           "monitored": True, "path": "/tv/Big Show (2010)",
           "statistics": {"sizeOnDisk": 90 * GB, "episodeFileCount": 2},
           "seasons": [{"seasonNumber": 1, "monitored": True, "statistics": {"sizeOnDisk": 60 * GB}},
                       {"seasonNumber": 2, "monitored": True, "statistics": {"sizeOnDisk": 30 * GB}}]}]
EPFILES = [
    {"id": 100, "seasonNumber": 1, "path": "/tv/Big Show (2010)/Season 01/Big Show (2010) - S01E01 - Pilot [WEBDL-1080p].mkv"},
    {"id": 101, "seasonNumber": 2, "path": "/tv/Big Show (2010)/Season 02/Big Show (2010) - S02E01 [WEBDL-1080p].mkv"},
]


class FakeArr(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        b = json.dumps(obj).encode() if obj is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b)

    def _route(self, method):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        CALLS.append((self.server.name, method, u.path, parse_qs(u.query), body))
        if self.headers.get("X-Api-Key") != "k":
            return self._send({"error": "bad key"}, 401)
        p = u.path
        if p == "/api/v3/system/status":
            return self._send({"appName": self.server.name, "version": "4.0.0"})
        if p == "/api/v3/qualityprofile":
            return self._send(PROFILES)
        if p == "/api/v3/rootfolder":
            if self.server.name == "Sonarr":
                return self._send([{"path": "/tv", "freeSpace": 5 * GB}, {"path": "/data/media/tv-uhd", "freeSpace": 5 * GB}])
            return self._send([{"path": "/movies", "freeSpace": 5 * GB}])
        if self.server.name == "Radarr" and p == "/api/v3/movie":
            return self._send([
                {"id": 1, "title": "Movie", "year": 2020, "titleSlug": "movie-2020", "monitored": True, "tmdbId": 99,
                 "hasFile": True, "sizeOnDisk": 13 * GB, "path": "/movies/Movie (2020)",
                 "movieFile": {"path": "/movies/Movie (2020)/Movie (2020) [Bluray-1080p].mkv"}},
                {"id": 2, "title": "Not On Disk", "path": "/movies/Not On Disk (2001)", "hasFile": False}])
        if self.server.name == "Radarr" and p == "/api/v3/movie/1":
            if method == "PUT":
                return self._send(body)
            return self._send(None if method == "DELETE" else
                              {"id": 1, "title": "Movie", "year": 2020, "tmdbId": 99, "qualityProfileId": 2})
        if p == "/api/v3/series":
            return self._send(SERIES)
        if p == "/api/v3/series/7":
            return self._send(SERIES[0] if method == "GET" else body if method == "PUT" else None)
        if p == "/api/v3/episodefile":
            return self._send(EPFILES)
        if p == "/api/v3/episode":
            return self._send([{"id": 500, "seasonNumber": 1, "episodeNumber": 1},
                               {"id": 501, "seasonNumber": 1, "episodeNumber": 2}])
        if p == "/api/v3/command" and method == "POST":
            return self._send({"id": 1, "name": body.get("name"), "status": "queued"})
        if self.server.name == "Radarr" and p == "/api/v3/movie/editor" and method == "PUT":
            return self._send(None)
        if p in ("/api/v3/episode/monitor", "/api/v3/episodefile/bulk"):
            return self._send(None)
        return self._send({"error": "nope"}, 404)

    def do_GET(self):
        self._route("GET")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def do_POST(self):
        self._route("POST")


@pytest.fixture(scope="module")
def arr_ports():
    ports = {}
    for name in ("Sonarr", "Radarr"):
        srv = HTTPServer(("127.0.0.1", 0), FakeArr)
        srv.name = name
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ports[name] = srv.server_address[1]
    yield ports


# ------------------------------------------------------------------ fixture library
def mk(path, size=1000, age_days=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)  # sparse: no real disk used
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))


def age(path, days):
    t = time.time() - days * 86400
    os.utime(path, (t, t))


@pytest.fixture(scope="module")
def env(tmp_path_factory, arr_ports):
    root = tmp_path_factory.mktemp("data")
    cfgdir = tmp_path_factory.mktemp("config")
    config.CONFIG_DIR = cfgdir
    config.SETTINGS_FILE = cfgdir / "settings.json"
    config.DELETION_LOG = cfgdir / "deletions.log"
    D = lambda *p: str(root.joinpath(*p))  # noqa: E731

    mk(D("torrents/complete/Old.Show.S01.1080p/ep1.mkv"), 5 * GB, 20)
    mk(D("torrents/complete/Old.Show.S01.1080p/ep2.mkv"), 5 * GB, 20)
    mk(D("torrents/complete/old.single.file.mkv"), 2 * GB, 30)
    mk(D("torrents/complete/Active.Download/part.mkv"), 1 * GB, 30)
    mk(D("torrents/complete/Active.Download/new.mkv"), 1 * GB, 1)
    mk(D("torrents/complete/New.Movie.2026/movie.mkv"), 3 * GB, 2)
    mk(D("torrents/complete/Linked.Movie/linked.mkv"), 4 * GB, 40)
    os.makedirs(D("media/movies/Linked Movie (2019)"))
    os.link(D("torrents/complete/Linked.Movie/linked.mkv"),
            D("media/movies/Linked Movie (2019)/Linked Movie (2019) [Bluray-1080p].mkv"))
    # a cross-seed of Old.Show's first episode, hardlinked from a second torrent folder
    os.makedirs(D("torrents/xseed/Old.Show.S01.1080p"))
    os.link(D("torrents/complete/Old.Show.S01.1080p/ep1.mkv"), D("torrents/xseed/Old.Show.S01.1080p/ep1.mkv"))
    # a folder of .torrent files that must not be scanned (not in torrent_dirs)
    mk(D("torrents/torrent-meta/Old.Show.torrent"), 1000, 60)
    for d in ("complete/Old.Show.S01.1080p", "complete/Linked.Movie", "xseed/Old.Show.S01.1080p"):
        age(D("torrents", d), 20)

    mk(D("media/tv/Big Show (2010)/Season 01/Big Show (2010) - S01E01 - Pilot [WEBDL-1080p].mkv"), 60 * GB)
    mk(D("media/tv/Big Show (2010)/Season 01/Big Show (2010) - S01E01 - Pilot [HDTV-720p].mkv"), 20 * GB)
    mk(D("media/tv/Big Show (2010)/Season 02/Big Show (2010) - S02E01 [WEBDL-1080p].mkv"), 30 * GB)
    mk(D("media/tv/Small Show/Season 1/Small.Show.s01e05.720p.mkv"), 1 * GB)
    mk(D("media/tv/Small Show/Season 1/Small.Show.S1E5.sample.mkv"), 1000)
    mk(D("media/tv-uhd/Big Show (2010)/Season 01/Big Show (2010) - S01E01 [WEBDL-2160p].mkv"), 90 * GB)
    mk(D("media/movies/Movie (2020)/Movie (2020) [Bluray-1080p].mkv"), 10 * GB)
    mk(D("media/movies/Movie (2020)/Movie (2020) [WEBDL-720p].mp4"), 3 * GB)
    mk(D("media/movies/Movie (2020)/Featurettes/Making of.mkv"), 1 * GB)
    mk(D("media/movies/Movie (2020)/Movie (2020)-trailer.mkv"), 100)
    mk(D("media/movies/Split (1999)/Split (1999) CD1.avi"), GB)
    mk(D("media/movies/Split (1999)/Split (1999) CD2.avi"), GB)
    mk(D("media/movies-uhd/Movie (2020) {imdb-tt1}/Movie (2020) {imdb-tt1} [Remux-2160p].mkv"), 50 * GB)

    settings = dict(config.DEFAULTS)
    settings.update({
        "torrent_dirs": [D("torrents/complete"), D("torrents/xseed")],
        "tv_dirs": [D("media/tv"), D("media/tv-uhd")],
        "movie_dirs": [D("media/movies"), D("media/movies-uhd")],
        "trash_dir": D(".trash"),
        "sonarr_instances": [{"name": "Sonarr", "url": f"http://127.0.0.1:{arr_ports['Sonarr']}", "api_key": "k",
                              "path_mappings": [{"local": D("media/tv"), "remote": "/tv"}]}],
        "radarr_instances": [{"name": "Radarr", "url": f"http://127.0.0.1:{arr_ports['Radarr']}", "api_key": "k",
                              "path_mappings": [{"local": D("media/movies"), "remote": "/movies"}]}],
    })
    return {"D": D, "settings": settings, "cfgdir": cfgdir}


@pytest.fixture(scope="module")
def client(env):
    """A client that has completed first-run setup and is logged in."""
    c = TestClient(app, follow_redirects=False)
    r = c.post("/api/auth/setup", json={"username": USER, "password": PASSWORD})
    assert r.status_code == 200, r.text
    assert c.put("/api/settings", json=env["settings"]).status_code == 200
    return c


def scan(c, kind, **body):
    jid = c.post(f"/api/scan/{kind}", json=body).json()["job_id"]
    while True:
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] != "running":
            assert j["status"] == "done", j
            return j
        time.sleep(0.05)


# ================================================================== auth
def test_first_run_forces_setup(env):
    assert not auth.is_configured()
    c = TestClient(app, follow_redirects=False)
    assert c.get("/").headers["location"] == "/setup"
    assert c.get("/login").headers["location"] == "/setup"
    assert c.get("/api/settings").status_code == 401
    assert c.get("/setup").status_code == 200
    # weak input rejected
    assert c.post("/api/auth/setup", json={"username": "ab", "password": PASSWORD}).status_code == 400
    assert c.post("/api/auth/setup", json={"username": USER, "password": "short"}).status_code == 400


def test_setup_stores_hash_not_password(client, env):
    stored = (env["cfgdir"] / "auth.json").read_text()
    assert PASSWORD not in stored
    data = json.loads(stored)
    assert data["algo"] == "scrypt" and data["username"] == USER and len(data["salt"]) > 10
    assert oct(os.stat(env["cfgdir"] / "auth.json").st_mode)[-3:] == "600"


def test_setup_cannot_be_rerun(client):
    other = TestClient(app, follow_redirects=False)
    assert other.post("/api/auth/setup", json={"username": "attacker", "password": "x" * 12}).status_code == 409
    assert other.get("/setup").headers["location"] == "/login"


def test_login_logout_and_protection(client):
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/").headers["location"] == "/login"
    assert anon.get("/api/settings").status_code == 401
    assert anon.get("/static/style.css").status_code == 200  # login page assets are public
    assert anon.post("/api/auth/login", json={"username": USER, "password": "nope"}).status_code == 401
    r = anon.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert anon.get("/").status_code == 200
    assert anon.get("/api/auth/state").json()["user"] == USER
    anon.post("/api/auth/logout")
    assert anon.get("/api/settings").status_code == 401


def test_forged_cookie_rejected(client):
    c = TestClient(app, follow_redirects=False)
    c.cookies.set(auth.COOKIE, client.cookies.get(auth.COOKIE)[:-4] + "abcd")
    assert c.get("/api/settings").status_code == 401


def test_bruteforce_throttle():
    c = TestClient(app, follow_redirects=False, client=("10.9.9.9", 1234))
    auth._failures.pop("10.9.9.9", None)
    for _ in range(5):
        auth.record_failure("10.9.9.9")
    r = c.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
    assert r.status_code == 429
    auth.clear_failures("10.9.9.9")


def test_change_password_logs_out_other_sessions(client):
    other = TestClient(app, follow_redirects=False)
    assert other.post("/api/auth/login", json={"username": USER, "password": PASSWORD}).status_code == 200
    assert client.post("/api/auth/change", json={"current_password": "wrong", "new_username": USER,
                                                  "new_password": "another-password"}).status_code == 403
    r = client.post("/api/auth/change", json={"current_password": PASSWORD, "new_username": USER,
                                               "new_password": "another-password"})
    assert r.status_code == 200
    assert client.get("/api/settings").status_code == 200       # this session renewed
    assert other.get("/api/settings").status_code == 401        # other session invalidated
    # put it back for the remaining tests
    client.post("/api/auth/change", json={"current_password": "another-password", "new_username": USER,
                                          "new_password": PASSWORD})


# ================================================================== settings / arr
def test_settings_validation(client, env):
    assert client.put("/api/settings", json={**env["settings"], "tv_dirs": ["/"]}).status_code == 400


def test_arr_connection_test(client):
    res = client.post("/api/arr/test").json()
    assert len(res) == 2 and all(r["ok"] for r in res)


# ================================================================== torrents
def test_torrents(client, env):
    D = env["D"]
    j = scan(client, "torrents")
    res = j["result"]
    names = [(os.path.basename(i["folder"]), i["name"]) for i in res["items"]]
    assert names == [("complete", "Old.Show.S01.1080p"), ("xseed", "Old.Show.S01.1080p"),
                     ("complete", "Linked.Movie"), ("complete", "old.single.file.mkv")]
    assert not any("torrent-meta" in i["folder"] for i in res["items"] + res["kept"])
    by = {(os.path.basename(i["folder"]), i["name"]): i for i in res["items"]}
    show, xseed = by[("complete", "Old.Show.S01.1080p")], by[("xseed", "Old.Show.S01.1080p")]
    linked = by[("complete", "Linked.Movie")]
    assert linked["freeable"] == 0 and linked["linked_library"] == 1
    assert show["freeable"] == 5 * GB and show["shared_size"] == 5 * GB      # ep2 is its own; ep1 shared
    assert xseed["freeable"] == 0 and xseed["shared_size"] == 5 * GB
    assert res["summary"]["matched_freeable"] == 12 * GB                     # 5 + 2 + shared 5
    # kept-back list explains why
    kept = {k["name"]: k for k in res["kept"]}
    assert set(kept) == {"Active.Download", "New.Movie.2026"}
    assert kept["Active.Download"]["newest_file"] == "Active.Download/new.mkv"

    # deleting only the download frees just its own episode; the cross-seed then frees the shared one
    d = client.post("/api/delete", json={"job_id": j["id"], "item_ids": [show["id"], "999"]}).json()
    assert [r["ok"] for r in d["results"]] == [True, False] and d["freed_estimate"] == 5 * GB
    d = client.post("/api/delete", json={"job_id": j["id"], "item_ids": [xseed["id"], by[("complete", "old.single.file.mkv")]["id"]]}).json()
    assert all(r["ok"] for r in d["results"]) and d["freed_estimate"] == 7 * GB
    assert not os.path.exists(D("torrents/complete/Old.Show.S01.1080p"))
    assert any(p.endswith("torrents/complete/Old.Show.S01.1080p") for p, _, _ in os.walk(D(".trash")))
    assert "Old.Show.S01.1080p" in (env["cfgdir"] / "deletions.log").read_text()
    # kept items can't be deleted through the API
    assert client.post("/api/delete", json={"job_id": j["id"], "item_ids": [res["kept"][0]["id"]]}).json()["results"][0]["ok"] is False


def test_torrent_folder_selection(client, env):
    D = env["D"]
    only = scan(client, "torrents", folders=[D("torrents/complete")])["result"]
    assert {os.path.basename(i["folder"]) for i in only["items"] + only["kept"]} == {"complete"}
    r = client.post("/api/scan/torrents", json={"folders": [D("torrents/torrent-meta")]}).json()
    job = client.get(f"/api/jobs/{r['job_id']}").json()
    while job["status"] == "running":
        time.sleep(0.05)
        job = client.get(f"/api/jobs/{r['job_id']}").json()
    assert job["status"] == "error" and "selected folders" in job["error"]


def test_empty_settings_give_friendly_errors():
    from app import scanners
    blank = dict(config.DEFAULTS)
    for fn in (lambda: scanners.scan_torrents(blank, print),
               lambda: scanners.scan_duplicates(blank, print, "tv"),
               lambda: scanners.scan_large(blank, print)):
        with pytest.raises(ValueError, match="Settings"):
            fn()


def test_defaults_contain_no_server_paths():
    flat = json.dumps(config.DEFAULTS)
    assert config.DEFAULTS["tv_dirs"] == [] and config.DEFAULTS["torrent_dirs"] == []
    assert "/mnt/" not in flat


def test_old_single_torrent_dir_is_migrated(client, env):
    original = config.SETTINGS_FILE.read_text()
    old = json.loads(original)
    old.pop("torrent_dirs")
    old["torrent_dir"] = env["D"]("torrents/complete")
    config.SETTINGS_FILE.write_text(json.dumps(old))
    try:
        assert config.load()["torrent_dirs"] == [env["D"]("torrents/complete")]
        assert "torrent_dir" not in json.loads(config.SETTINGS_FILE.read_text())
    finally:
        config.SETTINGS_FILE.write_text(original)


def test_torrent_folder_cannot_overlap_library(client, env):
    got = client.get("/api/settings").json()
    r = client.put("/api/settings", json={**got, "torrent_dirs": [env["D"]("media")]})
    assert r.status_code == 400 and "overlaps" in r.json()["detail"]


# ================================================================== duplicates
def test_tv_duplicates(client):
    res = scan(client, "dupes_tv")["result"]
    assert [g["label"] for g in res["groups"]] == ["Big Show (2010) — S01E01"]
    files = {f["name"]: f for f in res["items"]}
    keep = files["Big Show (2010) - S01E01 - Pilot [WEBDL-1080p].mkv"]
    stray = files["Big Show (2010) - S01E01 - Pilot [HDTV-720p].mkv"]
    assert keep["best"] and keep["tracked"] is True and stray["tracked"] is False
    cross = scan(client, "dupes_tv", cross_library=True)["result"]
    assert len(cross["groups"]) == 1 and len(cross["groups"][0]["file_ids"]) == 3


def test_movie_duplicates(client, env):
    j = scan(client, "dupes_movies")
    res = j["result"]
    groups = {g["label"]: g for g in res["groups"]}
    assert set(groups) == {"Movie (2020)", "Split (1999)"}
    assert len(groups["Movie (2020)"]["file_ids"]) == 2
    assert groups["Split (1999)"]["multipart"]
    files = {f["name"]: f for f in res["items"]}
    assert files["Movie (2020) [Bluray-1080p].mkv"]["tracked"] is True
    assert files["Movie (2020) [WEBDL-720p].mp4"]["tracked"] is False
    cross = scan(client, "dupes_movies", cross_library=True)["result"]
    assert {g["label"]: len(g["file_ids"]) for g in cross["groups"]}["Movie (2020)"] == 3

    victim = files["Movie (2020) [WEBDL-720p].mp4"]["id"]
    d = client.post("/api/delete", json={"job_id": j["id"], "item_ids": [victim]}).json()
    assert d["results"][0]["ok"]
    assert not os.path.exists(env["D"]("media/movies/Movie (2020)/Movie (2020) [WEBDL-720p].mp4"))


def test_delete_guards(client, env):
    D = env["D"]
    for path in (D("torrents/complete/New.Movie.2026"), D("media/movies/../../torrents"), D("media/movies")):
        with pytest.raises(PermissionError):
            fsops.remove_path(path, [D("media/movies")], {})
    large_job = scan(client, "large")
    assert client.post("/api/delete", json={"job_id": large_job["id"], "item_ids": ["0"]}).status_code == 400


# ================================================================== large TV + Sonarr actions
def test_large_folders_across_tv_and_movies(client):
    res = scan(client, "large", min_gb=40)["result"]
    groups = {(g["media"], g["title"]): g for g in res["items"]}
    show = groups[("tv", "Big Show")]
    # HD and 4K folders of the same show are one group; the 4K copy listed first
    libs = [os.path.basename(v["library"]) for v in show["versions"]]
    assert libs == ["tv-uhd", "tv"] and show["has_4k"] and show["has_hd"]
    assert show["size"] == sum(v["size"] for v in show["versions"])
    uhd, hd = show["versions"]
    assert uhd["is_4k"] and not hd["is_4k"]
    assert hd["arr"]["kind"] == "sonarr" and hd["arr"]["id"] == 7 and hd["arr"]["link"].endswith("/series/big-show")
    assert hd["arr"]["ext_id"] == 4242 and hd["arr"]["quality_profile_id"] == 2
    assert uhd["arr"] is None              # 4K copy must never be matched to the HD Sonarr
    assert hd["seasons"] and uhd["seasons"]
    # the movie: 4K folder name has an {imdb} tag but still groups with the HD folder
    movie = next(g for g in res["items"] if g["media"] == "movies" and "Movie (2020)" in [v["name"] for v in g["versions"]])
    names = sorted(v["name"] for v in movie["versions"])
    assert names == ["Movie (2020)", "Movie (2020) {imdb-tt1}"]
    radarr = next(v for v in movie["versions"] if v["arr"])
    assert radarr["arr"]["kind"] == "radarr" and radarr["arr"]["id"] == 1 and radarr["arr"]["link"].endswith("/movie/movie-2020")
    assert all(v["seasons"] == [] for v in movie["versions"])
    assert res["summary"]["sonarr"]["ok"] and res["summary"]["radarr"]["ok"]
    assert [g["size"] for g in res["items"]] == sorted((g["size"] for g in res["items"]), reverse=True)
    ids = [v["id"] for g in res["items"] for v in g["versions"]]
    assert len(ids) == len(set(ids))

    # threshold applies to the group total: a small HD copy still shows next to its big 4K copy
    hd_only = hd["size"]
    small = scan(client, "large", min_gb=(hd_only / GB) + 1, media=["tv"])["result"]
    assert any(len(g["versions"]) == 2 for g in small["items"])
    assert {g["media"] for g in scan(client, "large", min_gb=1, media=["movies"])["result"]["items"]} == {"movies"}

    CALLS.clear()
    r = client.post("/api/radarr/delete-movie", json={"instance": "Radarr", "movie_id": 1,
                                                       "delete_files": True, "add_exclusion": True})
    _, m, p, q, _ = CALLS[0]
    assert r.status_code == 200 and m == "DELETE" and p == "/api/v3/movie/1"
    assert q == {"deleteFiles": ["true"], "addImportExclusion": ["true"]}
    assert client.post("/api/radarr/delete-movie", json={"instance": "Nope", "movie_id": 1}).status_code == 502


def test_large_tv_and_sonarr_actions(client):
    CALLS.clear()
    r = client.post("/api/sonarr/delete-season", json={"instance": "Sonarr", "series_id": 7, "season_number": 1})
    assert r.json()["deleted_files"] == 1
    put = next(b for _, m, p, _, b in CALLS if m == "PUT" and p == "/api/v3/series/7")
    bulk = next(b for _, m, p, _, b in CALLS if p == "/api/v3/episodefile/bulk")
    assert put["seasons"][0]["monitored"] is False and put["seasons"][1]["monitored"] is True
    assert bulk == {"episodeFileIds": [100]}

    CALLS.clear()
    r = client.post("/api/sonarr/delete-series", json={"instance": "Sonarr", "series_id": 7,
                                                        "delete_files": True, "add_exclusion": True})
    _, m, p, q, _ = CALLS[0]
    assert r.status_code == 200 and m == "DELETE" and p == "/api/v3/series/7"
    assert q == {"deleteFiles": ["true"], "addImportListExclusion": ["true"]}
    assert client.post("/api/sonarr/delete-series", json={"instance": "Nope", "series_id": 7}).status_code == 502


# ================================================================== settings UI backend
def test_api_keys_are_masked_and_kept(client, env):
    got = client.get("/api/settings").json()
    key = got["sonarr_instances"][0]["api_key"]
    assert key.startswith(config.MASK) and "k" not in key.replace(config.MASK, "")[:-1]
    # re-saving the masked settings must keep the real key
    r = client.put("/api/settings", json=got)
    assert r.status_code == 200 and "settings" in r.json()
    assert config.load()["sonarr_instances"][0]["api_key"] == "k"
    assert all(x["ok"] for x in client.post("/api/arr/test").json())


def test_instances_get_ids_and_require_key(client, env):
    got = client.get("/api/settings").json()
    assert got["sonarr_instances"][0]["id"]
    bad = json.loads(json.dumps(got))
    bad["radarr_instances"].append({"id": "new1", "name": "Radarr 4K", "url": "http://x:7878", "api_key": ""})
    assert "API key" in client.put("/api/settings", json=bad).json()["detail"]
    bad["radarr_instances"][-1].update(api_key="abc", url="x:7878")
    assert "http" in client.put("/api/settings", json=bad).json()["detail"]
    dup = json.loads(json.dumps(got))
    dup["sonarr_instances"].append({**dup["sonarr_instances"][0], "id": "other", "api_key": "zz"})
    assert "both called" in client.put("/api/settings", json=dup).json()["detail"]


def test_settings_normalise_and_trash_rules(client, env):
    D = env["D"]
    got = client.get("/api/settings").json()
    s = {**got, "video_extensions": ["MKV", " .mp4", "mkv"], "tv_dirs": got["tv_dirs"] + [got["tv_dirs"][0] + "/"]}
    stored = client.put("/api/settings", json=s).json()["settings"]
    assert stored["video_extensions"] == [".mkv", ".mp4"]
    assert stored["tv_dirs"] == got["tv_dirs"]
    r = client.put("/api/settings", json={**got, "trash_dir": D("torrents/complete/.trash")})
    assert r.status_code == 400 and "inside" in r.json()["detail"]
    r = client.put("/api/settings", json={**got, "movie_dirs": got["movie_dirs"] + [got["tv_dirs"][0]]})
    assert r.status_code == 400
    warn = client.put("/api/settings", json={**got, "tv_dirs": got["tv_dirs"] + ["/nope/missing"]}).json()["warnings"]
    assert any("/nope/missing" in w for w in warn)
    client.put("/api/settings", json=got)


def test_folder_browser_stays_inside_root(client, env, monkeypatch):
    import app.main as main
    root = os.path.realpath(env["D"]("media"))
    monkeypatch.setattr(main, "BROWSE_ROOT", root)
    r = client.get("/api/fs/dirs").json()
    assert r["path"] == root and r["parent"] is None and "tv" in r["dirs"]
    r = client.get("/api/fs/dirs", params={"path": root + "/tv"}).json()
    assert r["parent"] == root and "Big Show (2010)" in r["dirs"]
    for escape in ("/", root + "/../..", env["D"]("torrents")):
        assert client.get("/api/fs/dirs", params={"path": escape}).json()["path"] == root
    assert client.get("/api/fs/dirs", params={"path": root + "/missing"}).status_code == 404
    assert TestClient(app).get("/api/fs/dirs").status_code == 401


def test_probe_suggests_local_folders(client, env, arr_ports):
    D = env["D"]
    sonarr_url = f"http://127.0.0.1:{arr_ports['Sonarr']}"
    r = client.post("/api/arr/probe", json={"kind": "sonarr", "url": sonarr_url, "api_key": "k"}).json()
    assert r["app"] == "Sonarr"
    sug = {f["remote"]: f["suggested_local"] for f in r["root_folders"]}
    assert sug["/tv"] == D("media/tv")                    # non-4K flavour
    assert sug["/data/media/tv-uhd"] == D("media/tv-uhd")   # matching path tail
    r4k = client.post("/api/arr/probe", json={"kind": "sonarr", "url": sonarr_url, "api_key": "k", "is_4k": True}).json()
    assert {f["remote"]: f["suggested_local"] for f in r4k["root_folders"]}["/tv"] == D("media/tv-uhd")
    # masked key + id resolves to the stored key
    inst = client.get("/api/settings").json()["sonarr_instances"][0]
    r = client.post("/api/arr/probe", json={"kind": "sonarr", "url": sonarr_url, "api_key": inst["api_key"], "id": inst["id"]})
    assert r.status_code == 200
    # wrong app / wrong key / no key
    wrong = client.post("/api/arr/probe", json={"kind": "radarr", "url": sonarr_url, "api_key": "k"})
    assert wrong.status_code == 502 and "not Radarr" in wrong.json()["detail"]
    assert client.post("/api/arr/probe", json={"kind": "sonarr", "url": sonarr_url, "api_key": "bad"}).status_code == 502
    assert client.post("/api/arr/probe", json={"kind": "sonarr", "url": sonarr_url, "api_key": ""}).status_code == 400


def test_old_settings_without_ids_keep_their_keys(client, env):
    """Settings saved by the first version have instances without ids."""
    original = config.SETTINGS_FILE.read_text()
    old = json.loads(original)
    for k in config.INSTANCE_KEYS:
        for inst in old[k]:
            inst.pop("id", None)
            inst.pop("is_4k", None)
    config.SETTINGS_FILE.write_text(json.dumps(old))
    try:
        first = client.get("/api/settings").json()
        second = client.get("/api/settings").json()
        assert first["sonarr_instances"][0]["id"] == second["sonarr_instances"][0]["id"]
        assert client.put("/api/settings", json=second).status_code == 200
        assert config.load()["sonarr_instances"][0]["api_key"] == "k"
    finally:
        config.SETTINGS_FILE.write_text(original)


def test_age_ignores_folder_timestamps(tmp_path):
    """A folder touched today (file renamed/removed inside) but holding old files is still old."""
    item = tmp_path / "Some.Torrent"
    mk(str(item / "a.mkv"), 1000, 30)
    mk(str(item / "sub" / "b.nfo"), 10, 40)
    os.utime(item, None)          # folder itself modified just now
    os.utime(item / "sub", None)
    st = fsops.tree_stats(str(item))
    assert (time.time() - st["newest_mtime"]) / 86400 > 29
    assert st["newest_path"].endswith("a.mkv")
    empty = tmp_path / "Empty"
    empty.mkdir()
    assert fsops.tree_stats(str(empty))["newest_mtime"] > time.time() - 60


# ================================================================== duplicate follow-ups in Sonarr/Radarr
def test_dupe_delete_rescans_and_unmonitors(client):
    j = scan(client, "dupes_tv")
    g = next(g for g in j["result"]["groups"] if g["label"].endswith("S01E01"))
    assert g["arr_targets"] == [{"kind": "sonarr", "instance": "Sonarr", "id": 7, "title": "Big Show", "is_4k": False}]
    assert (g["season"], g["episode"]) == (1, 1)
    files = {f["id"]: f for f in j["result"]["items"]}
    stray = next(files[i] for i in g["file_ids"] if files[i]["tracked"] is False)
    assert stray["arr"]["id"] == 7

    CALLS.clear()
    r = client.post("/api/delete", json={"job_id": j["id"], "item_ids": [stray["id"]],
                                         "rescan": True, "unmonitor": True}).json()
    assert r["results"][0]["ok"] and all(x["ok"] for x in r["arr_results"]) and len(r["arr_results"]) == 2
    calls = [(m, path, b) for _, m, path, _, b in CALLS]
    assert ("PUT", "/api/v3/episode/monitor", {"episodeIds": [500], "monitored": False}) in calls
    assert ("POST", "/api/v3/command", {"name": "RescanSeries", "seriesId": 7}) in calls
    assert client.get(f"/api/jobs/{j['id']}").json()["result"]["groups"][int(g["id"])]["unmonitored"] is True

    # a plain delete (no options) changes nothing in Sonarr
    mk(os.path.join(os.path.dirname(stray["path"]), "Big Show (2010) - S01E01 - Pilot [SDTV-480p].mkv"), GB)
    j2 = scan(client, "dupes_tv")
    g2 = next(g for g in j2["result"]["groups"] if g["label"].endswith("S01E01"))
    sd = next(f for f in j2["result"]["items"] if f["id"] in g2["file_ids"] and "480p" in f["name"])
    CALLS.clear()
    r = client.post("/api/delete", json={"job_id": j2["id"], "item_ids": [sd["id"]]}).json()
    assert r["results"][0]["ok"] and r["arr_results"] == [] and CALLS == []


def test_dupe_group_unmonitor_movie(client, env):
    mk(env["D"]("media/movies/Movie (2020)/Movie (2020) [WEBDL-480p].mkv"), GB)
    j = scan(client, "dupes_movies")
    g = next(g for g in j["result"]["groups"] if g["label"] == "Movie (2020)")
    assert g["arr_targets"][0]["kind"] == "radarr" and g["arr_targets"][0]["id"] == 1
    CALLS.clear()
    r = client.post("/api/dupes/unmonitor", json={"job_id": j["id"], "group_ids": [g["id"]]}).json()
    assert r["arr_results"][0]["ok"]
    assert ("PUT", "/api/v3/movie/editor", {"movieIds": [1], "monitored": False}) in [(m, p, b) for _, m, p, _, b in CALLS]
    # files untouched by unmonitor
    assert os.path.exists(env["D"]("media/movies/Movie (2020)/Movie (2020) [WEBDL-480p].mkv"))


# ================================================================== disk usage browser
def test_disk_usage_tree(client, env, monkeypatch):
    import app.main as main
    D = env["D"]
    root = os.path.realpath(D(""))
    monkeypatch.setattr(main, "BROWSE_ROOT", root)
    mk(D("torrents/complete/tree-del.mkv"), 3 * GB, 30)
    mk(D("other/not-allowed.bin"), GB)

    assert client.post("/api/scan/tree", json={"path": "/"}).status_code == 400
    j = scan(client, "tree", path=root)
    assert "_tree" not in j["result"]                       # whole tree never sent to the browser
    top = client.get(f"/api/tree/{j['id']}", params={"path": root}).json()
    names = [e["name"] for e in top["entries"]]
    assert names[0] == "media" and top["parent"] is None
    assert [e["size"] for e in top["entries"]] == sorted((e["size"] for e in top["entries"]), reverse=True)
    assert top["size"] == sum(e["size"] for e in top["entries"])

    # hardlinked torrent + library copy counted once in the total
    linked = os.path.getsize(D("torrents/complete/Linked.Movie/linked.mkv"))
    on_disk = 0
    seen = set()
    for dp, _, fs in os.walk(root):
        for f in fs:
            st = os.lstat(os.path.join(dp, f))
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                on_disk += st.st_size
    assert top["size"] == on_disk and linked > 0

    # top-level folders that contain configured roots are protected; unrelated folders are deletable
    top_by_name = {e["name"]: e for e in top["entries"]}
    assert top_by_name["media"]["deletable"] is False and "Contains" in top_by_name["media"]["protected_reason"]
    assert top_by_name["torrents"]["deletable"] is False
    assert top_by_name["other"]["deletable"] is True
    assert client.post("/api/tree/delete", json={"job_id": j["id"], "path": top_by_name["media"]["path"]}).status_code == 403
    assert client.post("/api/tree/delete", json={"job_id": j["id"], "path": root}).status_code == 403

    # configured library/torrent root folders themselves are protected
    media_sub = client.get(f"/api/tree/{j['id']}", params={"path": os.path.join(root, "media")}).json()
    tv_entry = next(e for e in media_sub["entries"] if e["name"] == "tv")
    assert tv_entry["deletable"] is False and "Configured" in tv_entry["protected_reason"]
    assert client.post("/api/tree/delete", json={"job_id": j["id"], "path": tv_entry["path"]}).status_code == 403

    sub = client.get(f"/api/tree/{j['id']}", params={"path": os.path.join(root, "torrents/complete")}).json()
    item = next(e for e in sub["entries"] if e["name"] == "tree-del.mkv")
    assert item["type"] == "file" and item["deletable"] and sub["parent"] == os.path.join(root, "torrents")
    other = client.get(f"/api/tree/{j['id']}", params={"path": os.path.join(root, "other")}).json()
    assert other["entries"][0]["deletable"] is True
    assert client.get(f"/api/tree/{j['id']}", params={"path": "/etc"}).status_code == 404

    r = client.post("/api/tree/delete", json={"job_id": j["id"], "path": item["path"]}).json()
    assert r["ok"] and r["freed"] == 3 * GB and "moved to" in r["detail"]
    after = client.get(f"/api/tree/{j['id']}", params={"path": root}).json()
    assert after["size"] == top["size"] - 3 * GB
    assert not os.path.exists(D("torrents/complete/tree-del.mkv"))

    # deleting an entire folder outside configured libraries (still inside DATA_ROOT) works too
    r_dir = client.post("/api/tree/delete", json={"job_id": j["id"], "path": top_by_name["other"]["path"]}).json()
    assert r_dir["ok"] and r_dir["freed"] == GB and "moved to" in r_dir["detail"]
    assert not os.path.exists(D("other"))
    after_dir = client.get(f"/api/tree/{j['id']}", params={"path": root}).json()
    assert after_dir["size"] == top["size"] - 4 * GB

    # a second scan frees the first tree from memory
    j2 = scan(client, "tree", path=root)
    assert client.get(f"/api/tree/{j['id']}").status_code == 404
    assert client.get(f"/api/tree/{j2['id']}").status_code == 200


# ================================================================== same item in other instances (HD + 4K pair)
def test_counterparts_in_other_instances(client, arr_ports):
    got = client.get("/api/settings").json()
    extra = json.loads(json.dumps(got))
    extra["sonarr_instances"].append({"id": "s4k", "name": "Sonarr 4K", "is_4k": True, "api_key": "k",
                                      "url": f"http://127.0.0.1:{arr_ports['Sonarr']}", "path_mappings": []})
    extra["radarr_instances"].append({"id": "r4k", "name": "Radarr 4K", "is_4k": True, "api_key": "k",
                                      "url": f"http://127.0.0.1:{arr_ports['Radarr']}", "path_mappings": []})
    assert client.put("/api/settings", json=extra).status_code == 200
    try:
        r = client.get("/api/arr/counterparts", params={"kind": "sonarr", "instance": "Sonarr", "id": 7}).json()
        assert [(m["instance"], m["id"], m["is_4k"]) for m in r["matches"]] == [("Sonarr 4K", 7, True)]
        assert r["errors"] == []
        # and back the other way, from the 4K instance
        r = client.get("/api/arr/counterparts", params={"kind": "sonarr", "instance": "Sonarr 4K", "id": 7}).json()
        assert [m["instance"] for m in r["matches"]] == ["Sonarr"]
        r = client.get("/api/arr/counterparts", params={"kind": "radarr", "instance": "Radarr", "id": 1}).json()
        assert [(m["instance"], m["id"]) for m in r["matches"]] == [("Radarr 4K", 1)]
        assert client.get("/api/arr/counterparts", params={"kind": "sonarr", "instance": "Nope", "id": 7}).status_code == 502
        assert client.get("/api/arr/counterparts", params={"kind": "lidarr", "instance": "x", "id": 1}).status_code == 400
    finally:
        client.put("/api/settings", json=got)


# ================================================================== quality profile switch after removing 4K
def test_profiles_and_switch(client, arr_ports):
    got = client.get("/api/settings").json()
    sid = got["sonarr_instances"][0]["id"]
    assert client.get("/api/arr/profiles", params={"kind": "sonarr", "id": sid}).json() == [
        {"id": 1, "name": "HD-1080p"}, {"id": 2, "name": "Ultra-HD"}]
    assert client.get("/api/arr/profiles", params={"kind": "sonarr", "id": "missing"}).status_code == 404
    probe = client.post("/api/arr/probe", json={"kind": "sonarr", "url": f"http://127.0.0.1:{arr_ports['Sonarr']}", "api_key": "k"}).json()
    assert [p["name"] for p in probe["profiles"]] == ["HD-1080p", "Ultra-HD"]

    # save 4K-removal settings on the HD instance, add a 4K instance pointing at the same fake
    cfg = json.loads(json.dumps(got))
    cfg["sonarr_instances"][0].update(uhd_profile_ids=["2"], fallback_profile_id="1")
    cfg["sonarr_instances"].append({"id": "s4k", "name": "Sonarr 4K", "is_4k": True, "api_key": "k",
                                    "url": f"http://127.0.0.1:{arr_ports['Sonarr']}", "path_mappings": []})
    stored = client.put("/api/settings", json=cfg).json()["settings"]
    assert stored["sonarr_instances"][0]["uhd_profile_ids"] == [2]
    assert stored["sonarr_instances"][0]["fallback_profile_id"] == 1
    try:
        # deleting from the 4K instance: the HD copy is on Ultra-HD (a 4K profile) with fallback HD-1080p
        m = client.get("/api/arr/counterparts", params={"kind": "sonarr", "instance": "Sonarr 4K", "id": 7}).json()["matches"][0]
        assert (m["instance"], m["profile_name"], m["profile_is_4k"], m["fallback_profile_id"]) == ("Sonarr", "Ultra-HD", True, 1)
        CALLS.clear()
        r = client.post("/api/arr/set-profile", json={"kind": "sonarr", "instance": "Sonarr", "id": 7, "profile_id": 1}).json()
        assert r["ok"] and r["detail"] == "profile Ultra-HD → HD-1080p"
        put = next(b for _, meth, path, _, b in CALLS if meth == "PUT" and path == "/api/v3/series/7")
        assert put["qualityProfileId"] == 1 and put["title"] == "Big Show"      # full series sent back
        assert client.post("/api/arr/set-profile", json={"kind": "sonarr", "instance": "Sonarr", "id": 7,
                                                         "profile_id": 99}).status_code == 502
        # Radarr too
        r = client.post("/api/arr/set-profile", json={"kind": "radarr", "instance": "Radarr", "id": 1, "profile_id": 1}).json()
        assert r["detail"] == "profile Ultra-HD → HD-1080p"
    finally:
        client.put("/api/settings", json=got)


def test_4k_profile_detection_by_name():
    from app import arr
    inst = {"uhd_profile_ids": []}
    assert arr.is_4k_profile(inst, {"id": 5, "name": "Ultra-HD"}) is True    # Sonarr's default 4K profile
    assert arr.is_4k_profile(inst, {"id": 5, "name": "HD-1080p"}) is False
    assert arr.is_4k_profile(inst, {"id": 5, "name": "UHD Remux"}) is True
    assert arr.is_4k_profile(inst, {"id": 5, "name": "2160p"}) is True
    assert arr.is_4k_profile({"uhd_profile_ids": [5]}, {"id": 5, "name": "Anything"}) is True


# ================================================================== ncdu removed; disk usage bulk delete
def test_no_terminal_routes(client):
    assert client.get("/ncdu/").status_code == 404
    assert client.get("/ncdu/ws").status_code == 404
    import app.main as main
    assert not any("ncdu" in getattr(r, "path", "") for r in main.app.routes)


def test_old_ncdu_setting_is_migrated(client, env):
    original = config.SETTINGS_FILE.read_text()
    old = json.loads(original)
    old.pop("disk_usage_path", None)
    old["ncdu_default_path"] = env["D"]("media")
    config.SETTINGS_FILE.write_text(json.dumps(old))
    try:
        assert config.load()["disk_usage_path"] == env["D"]("media")
        assert "ncdu_default_path" not in json.loads(config.SETTINGS_FILE.read_text())
        assert client.get("/api/info").json()["disk_usage_path"] == env["D"]("media")
    finally:
        config.SETTINGS_FILE.write_text(original)


def test_disk_usage_delete_many(client, env, monkeypatch):
    import app.main as main
    D = env["D"]
    root = os.path.realpath(D(""))
    monkeypatch.setattr(main, "BROWSE_ROOT", root)
    mk(D("torrents/complete/bulk-a.mkv"), 2 * GB, 30)
    mk(D("torrents/complete/bulk-dir/x.mkv"), 3 * GB, 30)
    mk(D("other/bulk-other-dir/y.mkv"), GB)
    j = scan(client, "tree", path=root)
    before = client.get(f"/api/tree/{j['id']}", params={"path": root}).json()["size"]
    paths = [os.path.join(root, "torrents/complete/bulk-a.mkv"), os.path.join(root, "torrents/complete/bulk-dir"),
             os.path.join(root, "other/bulk-other-dir"), os.path.join(root, "media/tv"),
             os.path.join(root, "torrents/complete/missing.mkv")]
    r = client.post("/api/tree/delete-many", json={"job_id": j["id"], "paths": paths}).json()
    ok = {os.path.basename(x["path"]): x["ok"] for x in r["results"]}
    assert ok == {"bulk-a.mkv": True, "bulk-dir": True, "bulk-other-dir": True, "tv": False, "missing.mkv": False}
    assert r["freed"] == 6 * GB
    assert not os.path.exists(D("torrents/complete/bulk-a.mkv")) and not os.path.exists(D("torrents/complete/bulk-dir"))
    assert not os.path.exists(D("other/bulk-other-dir"))
    assert os.path.exists(D("media/tv"))
    after = client.get(f"/api/tree/{j['id']}", params={"path": root}).json()["size"]
    assert after == before - 6 * GB
