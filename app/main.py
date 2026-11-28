import asyncio
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from . import alerts, arr, auth, config, dbhealth, fsops, hostinfo, jobs, plex, scanners, tree

app = FastAPI(title="Unraid Cleanup", docs_url=None, redoc_url=None, openapi_url=None)
STATIC = Path(__file__).parent / "static"

# Reachable without a session (the login/setup pages and what they need)
PUBLIC = {"/login", "/setup", "/api/auth/state", "/api/auth/login", "/api/auth/setup",
          "/static/style.css", "/static/auth.js", "/static/icon.png", "/favicon.ico"}


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    is_api = path.startswith("/api/")
    if path not in PUBLIC:
        if not auth.is_configured():
            if is_api:
                return JSONResponse({"detail": "setup required"}, status_code=401)
            return RedirectResponse("/setup", status_code=303)
        if not auth.check_session(request.cookies.get(auth.COOKIE)):
            if is_api:
                return JSONResponse({"detail": "not logged in"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


# ---------------------------------------------------------------- auth

class Credentials(BaseModel):
    username: str
    password: str


class PasswordChange(BaseModel):
    current_password: str
    new_username: str
    new_password: str


def _login_response(body: dict) -> JSONResponse:
    resp = JSONResponse(body)
    resp.set_cookie(auth.COOKIE, auth.make_session(), max_age=auth.SESSION_SECONDS,
                    httponly=True, samesite="strict", path="/")
    return resp


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


@app.get("/login")
@app.get("/setup")
def auth_page(request: Request):
    configured = auth.is_configured()
    wants_setup = request.url.path == "/setup"
    if configured and wants_setup:
        return RedirectResponse("/login", status_code=303)
    if not configured and not wants_setup:
        return RedirectResponse("/setup", status_code=303)
    if configured and auth.check_session(request.cookies.get(auth.COOKIE)):
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC / "auth.html")


@app.get("/api/auth/state")
def auth_state(request: Request):
    return {"configured": auth.is_configured(),
            "user": auth.check_session(request.cookies.get(auth.COOKIE))}


@app.post("/api/auth/setup")
async def auth_setup(body: Credentials):
    try:
        await run_in_threadpool(auth.setup, body.username.strip(), body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except PermissionError as e:
        raise HTTPException(409, str(e))
    fsops.log(f"auth: account '{body.username.strip()}' created")
    return _login_response({"ok": True})


@app.post("/api/auth/login")
async def auth_login(body: Credentials, request: Request):
    ip = _client_ip(request)
    wait = auth.throttle_check(ip)
    if wait:
        raise HTTPException(429, f"Too many failed attempts. Try again in {int(wait) + 1}s.")
    if not await run_in_threadpool(auth.verify, body.username.strip(), body.password):
        auth.record_failure(ip)
        await asyncio.sleep(1)
        fsops.log(f"auth: failed login for '{body.username.strip()}' from {ip}")
        raise HTTPException(401, "Wrong username or password")
    auth.clear_failures(ip)
    return _login_response({"ok": True})


@app.post("/api/auth/logout")
def auth_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.post("/api/auth/change")
async def auth_change(body: PasswordChange):
    try:
        await run_in_threadpool(auth.change_password, body.current_password,
                                body.new_username.strip(), body.new_password)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    fsops.log("auth: credentials changed")
    return _login_response({"ok": True})  # old sessions are now invalid; renew this one


# ---------------------------------------------------------------- settings

def _arr_call(fn):
    try:
        return fn()
    except arr.ArrError as e:
        raise HTTPException(502, str(e))


@app.get("/api/settings")
def get_settings():
    return config.masked(config.load())


@app.put("/api/settings")
def put_settings(body: dict):
    try:
        stored, warnings = config.save(body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"settings": config.masked(stored), "warnings": warnings}


@app.post("/api/arr/test")
def test_arr():
    return arr.test_all(config.load())


class ProbeReq(BaseModel):
    kind: str
    url: str
    api_key: str = ""
    id: str | None = None
    is_4k: bool = False


@app.post("/api/arr/probe")
def probe_arr(req: ProbeReq):
    """Test a Sonarr/Radarr connection from the edit form (before it is saved)."""
    if req.kind not in ("sonarr", "radarr"):
        raise HTTPException(400, "kind must be sonarr or radarr")
    url = req.url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "URL must start with http:// or https://")
    key = config.resolve_key(req.kind, req.id, req.api_key.strip())
    if not key:
        raise HTTPException(400, "Enter the API key")
    return _arr_call(lambda: arr.probe(req.kind, url, key, req.is_4k, config.load()))


# DATA_ROOT: the folder the app may browse. NCDU_ROOT is the old name, still honoured.
DATA_ROOT = os.environ.get("DATA_ROOT") or os.environ.get("NCDU_ROOT") or "/data"
BROWSE_ROOT = os.path.realpath(os.environ.get("BROWSE_ROOT") or DATA_ROOT)


@app.get("/api/fs/dirs")
def list_dirs(path: str = "", root: str = "data"):
    """Folder picker: subfolders of `path`, never outside its root.

    root=data (default) is BROWSE_ROOT; root=host is Unraid's /mnt as mounted read-only
    for the server tools (used to pick the appdata folder)."""
    base = os.path.realpath(hostinfo.mnt_dir()) if root == "host" else BROWSE_ROOT
    if root == "host" and not os.path.isdir(base):
        raise HTTPException(404, "Unraid's /mnt isn't mounted (add the Unraid /mnt path to the container)")
    target = os.path.realpath(path or base)
    if not (target == base or target.startswith(base.rstrip("/") + "/")):
        target = base
    if not os.path.isdir(target):
        raise HTTPException(404, f"Folder not found: {target}")
    try:
        names = sorted((e.name for e in os.scandir(target)
                        if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")), key=str.lower)
    except PermissionError:
        raise HTTPException(403, f"No permission to read {target}")
    return {"path": target, "root": base,
            "parent": None if target == base else os.path.dirname(target),
            "dirs": names[:2000]}


@app.get("/api/info")
def info():
    cfg = config.load()
    return {
        "data_root": DATA_ROOT,
        "browse_root": BROWSE_ROOT,
        "disk_usage_path": cfg["disk_usage_path"] or DATA_ROOT,
        "trash_dir": cfg["trash_dir"],
        "host": hostinfo.available(),
        "appdata_dir": dbhealth.appdata_dir(cfg),
    }


# ---------------------------------------------------------------- scans

class ScanReq(BaseModel):
    max_age_days: float | None = None
    min_gb: float | None = None
    cross_library: bool = False
    folders: list[str] | None = None
    media: list[str] | None = None
    path: str | None = None
    pool: str | None = None


SCANS = {
    "torrents": lambda cfg, p, r: scanners.scan_torrents(cfg, p, r.max_age_days, r.folders),
    "dupes_tv": lambda cfg, p, r: scanners.scan_duplicates(cfg, p, "tv", r.cross_library),
    "dupes_movies": lambda cfg, p, r: scanners.scan_duplicates(cfg, p, "movies", r.cross_library),
    "large": lambda cfg, p, r: scanners.scan_large(cfg, p, r.min_gb, r.media),
    "tree": lambda cfg, p, r: tree.scan_tree(r.path, p),
    "databases": lambda cfg, p, r: dbhealth.scan(cfg, p),
    "cache": lambda cfg, p, r: hostinfo.cache_scan(r.pool or "", p, tree.scan_tree),
}


@app.post("/api/scan/{kind}")
def start_scan(kind: str, req: ScanReq):
    if kind not in SCANS:
        raise HTTPException(404, "unknown scan")
    if kind == "tree":
        req.path = _inside_browse_root(req.path or config.load()["disk_usage_path"] or BROWSE_ROOT)
        for old in jobs.all_of("tree"):   # one tree in memory at a time
            if isinstance(old.result, dict):
                old.result.pop("_tree", None)
    cfg = config.load()
    job = jobs.start(kind, req.model_dump(), lambda progress: SCANS[kind](cfg, progress, req))
    return {"job_id": job.id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found (the container may have restarted — rescan)")
    return job.to_dict()


@app.get("/api/jobs/latest/{kind}")
def latest_job(kind: str):
    job = jobs.latest(kind)
    return job.to_dict() if job else None


# ---------------------------------------------------------------- filesystem deletes

class DeleteReq(BaseModel):
    job_id: str
    item_ids: list[str]
    rescan: bool = False      # duplicates: rescan the series/movie in Sonarr/Radarr afterwards
    unmonitor: bool = False   # duplicates: unmonitor the episode/movie so it isn't grabbed again


class UnmonitorReq(BaseModel):
    job_id: str
    group_ids: list[str]


def _arr_followups(cfg: dict, groups: list[dict], rescan: bool, unmonitor: bool) -> list[dict]:
    """Rescan and/or unmonitor in every Sonarr/Radarr instance that manages these duplicate groups."""
    out, done = [], set()
    for g in groups:
        for t in g.get("arr_targets", []):
            try:
                inst = arr.find_instance(cfg, t["kind"], t["instance"])
            except arr.ArrError as e:
                out.append({"ok": False, "detail": str(e)})
                continue
            label = f"{t['instance']}: {t.get('title') or t['id']}"
            if unmonitor:
                key = ("unmon", t["instance"], t["id"], g.get("season"), g.get("episode"))
                if key not in done:
                    done.add(key)
                    try:
                        what = arr.unmonitor(inst, t["kind"], t["id"], g.get("season"), g.get("episode"))
                        fsops.log(f"{t['kind']}[{t['instance']}] {t.get('title')}: {what}")
                        out.append({"ok": True, "detail": f"{label} — {what}"})
                    except arr.ArrError as e:
                        out.append({"ok": False, "detail": str(e)})
            if rescan and ("rescan", t["instance"], t["id"]) not in done:
                done.add(("rescan", t["instance"], t["id"]))
                try:
                    arr.rescan(inst, t["kind"], t["id"])
                    out.append({"ok": True, "detail": f"{label} — rescan started"})
                except arr.ArrError as e:
                    out.append({"ok": False, "detail": str(e)})
    return out


@app.post("/api/dupes/unmonitor")
def dupes_unmonitor(req: UnmonitorReq):
    job = jobs.get(req.job_id)
    if not job or job.status != "done" or job.kind not in ("dupes_tv", "dupes_movies"):
        raise HTTPException(404, "duplicate scan not found — rescan")
    wanted = set(req.group_ids)
    groups = [g for g in job.result["groups"] if g["id"] in wanted]
    results = _arr_followups(config.load(), groups, rescan=False, unmonitor=True)
    with job.lock:
        for g in groups:
            if any(r["ok"] for r in results):
                g["unmonitored"] = True
    return {"arr_results": results}


DELETABLE_ROOTS = {
    "torrents": lambda cfg: cfg["torrent_dirs"],
    "dupes_tv": lambda cfg: cfg["tv_dirs"],
    "dupes_movies": lambda cfg: cfg["movie_dirs"],
}


@app.post("/api/delete")
def delete_items(req: DeleteReq):
    """Delete items by id from a finished scan — the browser never sends raw paths."""
    job = jobs.get(req.job_id)
    if not job or job.status != "done":
        raise HTTPException(404, "scan not found or not finished — rescan")
    if job.kind not in DELETABLE_ROOTS:
        raise HTTPException(400, "this scan type cannot delete files directly")
    cfg = config.load()
    roots = DELETABLE_ROOTS[job.kind](cfg)
    by_id = {it["id"]: it for it in job.result["items"]}

    results, freed = [], 0
    already = {k for k, it in by_id.items() if it.get("deleted")}
    with job.lock:
        for item_id in req.item_ids:
            it = by_id.get(item_id)
            if not it:
                results.append({"id": item_id, "ok": False, "detail": "unknown item"})
                continue
            if it.get("deleted"):
                results.append({"id": item_id, "ok": True, "detail": "already deleted"})
                continue
            try:
                action = fsops.remove_path(it["path"], roots, cfg)
                it["deleted"] = True
                if job.kind != "torrents":
                    freed += it["size"] if it.get("nlink", 1) <= 1 else 0
                results.append({"id": item_id, "ok": True, "detail": action})
            except Exception as e:
                results.append({"id": item_id, "ok": False, "detail": str(e)})
    if job.kind == "torrents":
        # include hardlinks shared with other torrent items (e.g. a download and its cross-seed)
        now_gone = {k for k, it in by_id.items() if it.get("deleted")}
        freed = scanners.freed_by(job.result, now_gone) - scanners.freed_by(job.result, already)

    arr_results = []
    if job.kind in ("dupes_tv", "dupes_movies") and (req.rescan or req.unmonitor):
        deleted_now = {r["id"] for r in results if r["ok"] and r["detail"] != "already deleted"}
        groups = [g for g in job.result["groups"] if deleted_now & set(g["file_ids"])]
        arr_results = _arr_followups(cfg, groups, req.rescan, req.unmonitor)
        if req.unmonitor:
            with job.lock:
                for g in groups:
                    g["unmonitored"] = True
    return {"results": results, "freed_estimate": freed, "arr_results": arr_results}


# ---------------------------------------------------------------- Sonarr actions

class SeriesDeleteReq(BaseModel):
    instance: str
    series_id: int
    delete_files: bool = True
    add_exclusion: bool = False


class MovieDeleteReq(BaseModel):
    instance: str
    movie_id: int
    delete_files: bool = True
    add_exclusion: bool = False


class SeasonDeleteReq(BaseModel):
    instance: str
    series_id: int
    season_number: int
    unmonitor: bool = True


@app.post("/api/sonarr/delete-series")
def sonarr_delete_series(req: SeriesDeleteReq):
    inst = _arr_call(lambda: arr.find_instance(config.load(), "sonarr", req.instance))
    _arr_call(lambda: arr.sonarr_delete_series(inst, req.series_id, req.delete_files, req.add_exclusion))
    fsops.log(f"sonarr[{req.instance}] deleted series id={req.series_id} files={req.delete_files} "
              f"exclusion={req.add_exclusion}")
    return {"ok": True}


@app.post("/api/sonarr/delete-season")
def sonarr_delete_season(req: SeasonDeleteReq):
    inst = _arr_call(lambda: arr.find_instance(config.load(), "sonarr", req.instance))
    n = _arr_call(lambda: arr.sonarr_delete_season(inst, req.series_id, req.season_number, req.unmonitor))
    fsops.log(f"sonarr[{req.instance}] series id={req.series_id} season {req.season_number}: "
              f"deleted {n} episode files, unmonitor={req.unmonitor}")
    return {"ok": True, "deleted_files": n}


# ---------------------------------------------------------------- static UI

# ---------------------------------------------------------------- Plex database

def _docker(fn):
    try:
        return fn()
    except plex.DockerError as e:
        raise HTTPException(502, str(e))


@app.get("/api/plex/containers")
def plex_containers():
    return {"containers": _docker(plex.list_containers), "selected": config.load()["plex_container"]}


class PlexContainerReq(BaseModel):
    name: str


@app.put("/api/plex/container")
def plex_set_container(req: PlexContainerReq):
    name = req.name.strip()
    if name:
        _docker(lambda: plex.inspect(name))
    cfg = config.masked(config.load())
    cfg["plex_container"] = name
    config.save(cfg)
    return {"selected": name}


def _plex_container() -> str:
    container = config.load()["plex_container"]
    if not container:
        raise HTTPException(400, "Choose your Plex container first")
    running = jobs.latest("plex")
    if running and running.status == "running":
        raise HTTPException(409, "A Plex database job is already running")
    return container


@app.get("/api/plex/backups")
def plex_backups():
    container = _plex_container()
    return _docker(lambda: plex.list_backups(container))


class PlexRestoreReq(BaseModel):
    kind: str
    id: str


def _start_plex_job(container: str, mode: str, restore: dict | None = None):
    def work(j):
        r = plex.run(container, mode, j, restore)
        what = f"{mode} of {restore['kind']} backup {restore['id']}" if restore else mode
        fsops.log(f"plex: {what} on {container}: {r['outcome']}"
                  + (f", backup in {r['backup_host']}" if r.get("backup_host") else ""))
        return r

    job = jobs.start("plex", {"mode": mode, "container": container, "restore": restore}, work, pass_job=True)
    return {"job_id": job.id}


@app.post("/api/plex/restore")
def plex_restore(req: PlexRestoreReq):
    container = _plex_container()
    # Only a backup that's actually there, by its exact name (this also rules out paths)
    found = _docker(lambda: plex.list_backups(container))["backups"]
    if not any(b["kind"] == req.kind and b["id"] == req.id for b in found):
        raise HTTPException(404, "That backup is no longer there. Reload the list.")
    return _start_plex_job(container, "restore", {"kind": req.kind, "id": req.id})


@app.post("/api/plex/{mode}")
def plex_run(mode: str):
    if mode not in ("check", "repair"):
        raise HTTPException(404, "unknown action")
    container = _plex_container()
    _docker(lambda: plex.inspect(container))   # fail fast, before anything is stopped
    return _start_plex_job(container, mode)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC / "icon.png", media_type="image/png")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.post("/api/radarr/delete-movie")
def radarr_delete_movie(req: MovieDeleteReq):
    inst = _arr_call(lambda: arr.find_instance(config.load(), "radarr", req.instance))
    _arr_call(lambda: arr.radarr_delete_movie(inst, req.movie_id, req.delete_files, req.add_exclusion))
    fsops.log(f"radarr[{req.instance}] deleted movie id={req.movie_id} files={req.delete_files} "
              f"exclusion={req.add_exclusion}")
    return {"ok": True}


# ---------------------------------------------------------------- disk usage tree

def _inside_browse_root(path: str) -> str:
    real = os.path.realpath(path)
    if not (real == BROWSE_ROOT or real.startswith(BROWSE_ROOT.rstrip("/") + "/")):
        raise HTTPException(400, f"Folder must be inside {BROWSE_ROOT}")
    if not os.path.isdir(real):
        raise HTTPException(404, f"Folder not found: {real}")
    return real


def _tree_job(job_id: str):
    job = jobs.get(job_id)
    if not job or job.kind != "tree" or job.status != "done" or "_tree" not in (job.result or {}):
        raise HTTPException(404, "Disk usage scan not found — scan again")
    return job


def _deletable_roots(cfg: dict) -> list[str]:
    return cfg["torrent_dirs"] + cfg["tv_dirs"] + cfg["movie_dirs"] + ([cfg["trash_dir"]] if cfg["trash_dir"] else [])


def _tree_delete_block(path: str, cfg: dict) -> str | None:
    """Return a reason why `path` can't be deleted from Disk usage, or None if allowed."""
    if not fsops.is_within(path, [BROWSE_ROOT]):
        return "Outside the data folder"
    rp = fsops._resolved(path).rstrip("/")
    for r in _deletable_roots(cfg):
        rr = os.path.realpath(r).rstrip("/")
        if not rr:
            continue
        if rp == rr:
            return "Configured library, torrent or trash folder"
        if rr.startswith(rp + "/"):
            return "Contains a configured library, torrent or trash folder"
    return None


@app.get("/api/tree/{job_id}")
def tree_listing(job_id: str, path: str = ""):
    job = _tree_job(job_id)
    try:
        out = tree.listing(job.result, path)
    except KeyError:
        raise HTTPException(404, "That folder isn't part of this scan")
    cfg = config.load()
    for e in out["entries"]:
        reason = _tree_delete_block(e["path"], cfg)
        e["deletable"] = reason is None
        if reason:
            e["protected_reason"] = reason
    out["scanned_at"] = job.result["scanned_at"]
    return out


class TreeDeleteReq(BaseModel):
    job_id: str
    path: str


def _tree_delete_one(job, cfg: dict, path: str) -> dict:
    path = os.path.normpath(path)
    nodes = job.result["_tree"]
    parent = nodes.get(os.path.dirname(path))
    if path in nodes:
        size, files = nodes[path]["size"], nodes[path]["files"]
    elif parent and any(t[1] == os.path.basename(path) for t in parent["top"]):
        size = next(t[0] for t in parent["top"] if t[1] == os.path.basename(path))
        files = 1
    else:
        raise HTTPException(404, "That item isn't part of this scan")
    reason = _tree_delete_block(path, cfg)
    if reason:
        raise HTTPException(403, f"Protected folder: {reason}")
    trash = cfg["trash_dir"]
    in_trash = bool(trash) and fsops.is_within(path, [trash])
    try:
        # Items already in the trash folder are deleted for good, not moved into it again.
        action = fsops.remove_path(path, [BROWSE_ROOT], {**cfg, "trash_dir": ""} if in_trash else cfg)
    except Exception as e:
        raise HTTPException(400, str(e))
    with job.lock:
        tree.remove_from_tree(job.result, path, size, files)
    return {"ok": True, "detail": action, "freed": size}


@app.post("/api/tree/delete")
def tree_delete(req: TreeDeleteReq):
    return _tree_delete_one(_tree_job(req.job_id), config.load(), req.path)


class TreeDeleteManyReq(BaseModel):
    job_id: str
    paths: list[str]


@app.post("/api/tree/delete-many")
def tree_delete_many(req: TreeDeleteManyReq):
    job = _tree_job(req.job_id)
    cfg = config.load()
    results, freed = [], 0
    for p in req.paths:
        try:
            r = _tree_delete_one(job, cfg, p)
            freed += r["freed"]
            results.append({"path": p, **r})
        except HTTPException as e:
            results.append({"path": p, "ok": False, "detail": e.detail, "freed": 0})
    return {"results": results, "freed": freed}


@app.get("/api/arr/counterparts")
def arr_counterparts(kind: str, instance: str, id: int):
    """The same show/movie in your other Sonarr/Radarr instances (for 'delete there too')."""
    if kind not in ("sonarr", "radarr"):
        raise HTTPException(400, "kind must be sonarr or radarr")
    return _arr_call(lambda: arr.counterparts(config.load(), kind, instance, id))



@app.get("/api/arr/profiles")
def arr_profiles(kind: str, id: str):
    """Quality profiles of a saved instance (for its settings)."""
    if kind not in ("sonarr", "radarr"):
        raise HTTPException(400, "kind must be sonarr or radarr")
    inst = next((i for i in config.load()[f"{kind}_instances"] if i["id"] == id), None)
    if not inst:
        raise HTTPException(404, "instance not found — save it first")
    return _arr_call(lambda: arr.quality_profiles(inst))


class ProfileReq(BaseModel):
    kind: str
    instance: str
    id: int
    profile_id: int


@app.post("/api/arr/set-profile")
def arr_set_profile(req: ProfileReq):
    if req.kind not in ("sonarr", "radarr"):
        raise HTTPException(400, "kind must be sonarr or radarr")
    inst = _arr_call(lambda: arr.find_instance(config.load(), req.kind, req.instance))
    what = _arr_call(lambda: arr.set_quality_profile(inst, req.kind, req.id, req.profile_id))
    fsops.log(f"{req.kind}[{req.instance}] id={req.id}: {what}")
    return {"ok": True, "detail": what}


# ---------------------------------------------------------------- server tools (read only)

@app.on_event("startup")
def _start_scheduler():
    if os.environ.get("DISABLE_SCHEDULER") != "1":
        alerts.start_scheduler()


@app.get("/api/server/health")
def server_health():
    return {
        "available": hostinfo.available(),
        "array": hostinfo.array_state(),
        "disks": hostinfo.disks(),
        "pools": hostinfo.pools(),
        "alerts": alerts.load_state()["active"],
    }


@app.get("/api/server/pools")
def server_pools():
    return hostinfo.pools()


class DbCheckReq(BaseModel):
    job_id: str
    id: str


@app.post("/api/db/check")
def db_full_check(req: DbCheckReq):
    """Full integrity_check of one database from a finished scan (never a path from the browser)."""
    job = jobs.get(req.job_id)
    if not job or job.kind != "databases" or job.status != "done":
        raise HTTPException(404, "database scan not found — scan again")
    db = next((d for d in job.result["databases"] if d["id"] == req.id), None)
    if not db:
        raise HTTPException(404, "unknown database")

    def run(progress):
        progress(f"checking {db['rel']}")
        res = dbhealth.inspect(db["path"], "full")
        with job.lock:
            db.update({k: res[k] for k in ("integrity", "error", "snapshot")})
            db["integrity_skipped"] = False
            db["hints"] = dbhealth.hints(db)
        return {"id": db["id"], "rel": db["rel"], **res}

    return {"job_id": jobs.start("db_check", {"id": req.id, "rel": db["rel"]}, run).id}


@app.get("/api/alerts")
def alerts_state():
    return alerts.load_state()


@app.post("/api/alerts/run")
async def alerts_run():
    return await run_in_threadpool(alerts.run)


@app.post("/api/alerts/test")
async def alerts_test():
    try:
        await run_in_threadpool(alerts.send, config.load(), "Unraid tools: test notification",
                                "If you can read this, alerts will reach you.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}
