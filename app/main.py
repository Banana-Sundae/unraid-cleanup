import asyncio
import os
from pathlib import Path

import httpx
import websockets
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from . import arr, auth, config, fsops, jobs, scanners, tree

app = FastAPI(title="Unraid Cleanup", docs_url=None, redoc_url=None, openapi_url=None)
STATIC = Path(__file__).parent / "static"
TTYD = f"127.0.0.1:{os.environ.get('NCDU_PORT', '7681')}"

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


# ---------------------------------------------------------------- ncdu (ttyd) proxy
# ttyd listens only on 127.0.0.1 inside the container; the only way in is through
# these routes, which sit behind the login above.

_HOP = {"content-encoding", "content-length", "transfer-encoding", "connection"}


@app.get("/ncdu/{path:path}")
async def ncdu_http(path: str, request: Request):
    url = f"http://{TTYD}/ncdu/{path}"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(url, params=request.query_params)
    except httpx.HTTPError:
        return Response("ncdu terminal (ttyd) is not running", status_code=502)
    headers = {k: v for k, v in r.headers.items() if k.lower() not in _HOP}
    return Response(r.content, status_code=r.status_code, headers=headers)


@app.websocket("/ncdu/ws")
async def ncdu_ws(ws: WebSocket):
    if not auth.check_session(ws.cookies.get(auth.COOKIE)):
        await ws.close(code=4401)
        return
    query = ws.url.query
    try:
        upstream = await websockets.connect(
            f"ws://{TTYD}/ncdu/ws" + (f"?{query}" if query else ""),
            subprotocols=["tty"], max_size=None, ping_interval=None)
    except Exception:
        await ws.close(code=1011)
        return
    await ws.accept(subprotocol="tty")

    async def client_to_upstream():
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes") if msg.get("bytes") is not None else msg.get("text")
            if data is not None:
                await upstream.send(data)

    async def upstream_to_client():
        async for data in upstream:
            if isinstance(data, bytes):
                await ws.send_bytes(data)
            else:
                await ws.send_text(data)

    tasks = [asyncio.create_task(client_to_upstream()), asyncio.create_task(upstream_to_client())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await upstream.close()
        try:
            await ws.close()
        except RuntimeError:
            pass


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


DATA_ROOT = os.environ.get("NCDU_ROOT", "/data")
BROWSE_ROOT = os.path.realpath(os.environ.get("BROWSE_ROOT") or DATA_ROOT)


@app.get("/api/fs/dirs")
def list_dirs(path: str = ""):
    """Folder picker: subfolders of `path`, never outside BROWSE_ROOT."""
    target = os.path.realpath(path or BROWSE_ROOT)
    if not (target == BROWSE_ROOT or target.startswith(BROWSE_ROOT.rstrip("/") + "/")):
        target = BROWSE_ROOT
    if not os.path.isdir(target):
        raise HTTPException(404, f"Folder not found: {target}")
    try:
        names = sorted((e.name for e in os.scandir(target)
                        if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")), key=str.lower)
    except PermissionError:
        raise HTTPException(403, f"No permission to read {target}")
    return {"path": target, "root": BROWSE_ROOT,
            "parent": None if target == BROWSE_ROOT else os.path.dirname(target),
            "dirs": names[:2000]}


@app.get("/api/info")
def info():
    cfg = config.load()
    return {
        "ncdu_root": DATA_ROOT,
        "browse_root": BROWSE_ROOT,
        "ncdu_default_path": cfg["ncdu_default_path"] or DATA_ROOT,
        "trash_dir": cfg["trash_dir"],
    }


# ---------------------------------------------------------------- scans

class ScanReq(BaseModel):
    max_age_days: float | None = None
    min_gb: float | None = None
    cross_library: bool = False
    folders: list[str] | None = None
    media: list[str] | None = None
    path: str | None = None


SCANS = {
    "torrents": lambda cfg, p, r: scanners.scan_torrents(cfg, p, r.max_age_days, r.folders),
    "dupes_tv": lambda cfg, p, r: scanners.scan_duplicates(cfg, p, "tv", r.cross_library),
    "dupes_movies": lambda cfg, p, r: scanners.scan_duplicates(cfg, p, "movies", r.cross_library),
    "large": lambda cfg, p, r: scanners.scan_large(cfg, p, r.min_gb, r.media),
    "tree": lambda cfg, p, r: tree.scan_tree(r.path, p),
}


@app.post("/api/scan/{kind}")
def start_scan(kind: str, req: ScanReq):
    if kind not in SCANS:
        raise HTTPException(404, "unknown scan")
    if kind == "tree":
        req.path = _inside_browse_root(req.path or config.load()["ncdu_default_path"] or BROWSE_ROOT)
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

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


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


@app.get("/api/tree/{job_id}")
def tree_listing(job_id: str, path: str = ""):
    job = _tree_job(job_id)
    try:
        out = tree.listing(job.result, path)
    except KeyError:
        raise HTTPException(404, "That folder isn't part of this scan")
    roots = _deletable_roots(config.load())
    for e in out["entries"]:
        e["deletable"] = fsops.is_within(e["path"], roots)
    out["scanned_at"] = job.result["scanned_at"]
    return out


class TreeDeleteReq(BaseModel):
    job_id: str
    path: str


@app.post("/api/tree/delete")
def tree_delete(req: TreeDeleteReq):
    job = _tree_job(req.job_id)
    cfg = config.load()
    path = os.path.normpath(req.path)
    nodes = job.result["_tree"]
    parent = nodes.get(os.path.dirname(path))
    if path in nodes:
        size, files = nodes[path]["size"], nodes[path]["files"]
    elif parent and any(t[1] == os.path.basename(path) for t in parent["top"]):
        size = next(t[0] for t in parent["top"] if t[1] == os.path.basename(path))
        files = 1
    else:
        raise HTTPException(404, "That item isn't part of this scan")
    if not fsops.is_within(path, _deletable_roots(cfg)):
        raise HTTPException(403, "Only items inside your library, torrent or trash folders can be deleted here")
    trash = cfg["trash_dir"]
    in_trash = bool(trash) and fsops.is_within(path, [trash])
    try:
        # Items already in the trash folder are deleted for good, not moved into it again.
        action = fsops.remove_path(path, _deletable_roots(cfg), {**cfg, "trash_dir": ""} if in_trash else cfg)
    except Exception as e:
        raise HTTPException(400, str(e))
    with job.lock:
        tree.remove_from_tree(job.result, path, size, files)
    return {"ok": True, "detail": action, "freed": size}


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
