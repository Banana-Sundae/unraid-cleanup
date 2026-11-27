"""Minimal Sonarr / Radarr v3 API client (works with Sonarr v3/v4 and Radarr v3+)."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class ArrError(Exception):
    pass


def request(inst: dict, method: str, path: str, params=None, body=None, timeout=60):
    url = inst["url"].rstrip("/") + "/api/v3" + path
    if params:
        url += "?" + urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method=method, headers={
        "X-Api-Key": inst.get("api_key", ""),
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    try:
        with urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise ArrError(f"{inst['name']}: HTTP {e.code} on {method} {path}: {detail}") from None
    except URLError as e:
        raise ArrError(f"{inst['name']}: cannot reach {inst['url']} ({e.reason})") from None


# ---------- path mapping ----------

def _norm(p: str) -> str:
    return os.path.normpath(p).rstrip("/") if p else p


def remote_to_local(path: str, inst: dict) -> str:
    path = _norm(path)
    for m in sorted(inst.get("path_mappings", []), key=lambda m: -len(m["remote"])):
        r = _norm(m["remote"])
        if path == r or path.startswith(r + "/"):
            return _norm(m["local"]) + path[len(r):]
    return path


def _owns_local(inst: dict, local_path: str) -> bool:
    for m in inst.get("path_mappings", []):
        lp = _norm(m["local"])
        if local_path == lp or local_path.startswith(lp + "/"):
            return True
    return False


def find_instance(cfg: dict, kind: str, name: str) -> dict:
    for inst in cfg.get(f"{kind}_instances", []):
        if inst["name"] == name:
            return inst
    raise ArrError(f"no {kind} instance named '{name}'")


def test_all(cfg: dict) -> list[dict]:
    out = []
    for kind in ("sonarr", "radarr"):
        for inst in cfg.get(f"{kind}_instances", []):
            try:
                st = request(inst, "GET", "/system/status", timeout=10)
                out.append({"kind": kind, "name": inst["name"], "ok": True,
                            "detail": f"{st.get('appName', kind)} {st.get('version', '?')}"})
            except ArrError as e:
                out.append({"kind": kind, "name": inst["name"], "ok": False, "detail": str(e)})
    return out


# ---------- Sonarr ----------

class ArrIndex:
    """Maps local folder paths -> Sonarr series or Radarr movies across all instances of a kind."""

    ENDPOINT = {"sonarr": "/series", "radarr": "/movie"}

    def __init__(self, cfg: dict, kind: str):
        self.kind = kind
        self.by_path: dict[str, dict] = {}
        self.by_name: dict[str, list[dict]] = {}
        self.errors: list[str] = []
        self.instances = cfg.get(f"{kind}_instances", [])
        for inst in self.instances:
            try:
                rows = request(inst, "GET", self.ENDPOINT[kind])
            except ArrError as e:
                self.errors.append(str(e))
                continue
            for row in rows:
                if not row.get("path"):
                    continue
                local = remote_to_local(row["path"], inst)
                entry = self._entry(inst, row)
                self.by_path[local] = entry
                self.by_name.setdefault(os.path.basename(local), []).append(entry)

    def _entry(self, inst, row):
        return {"inst": inst, "item": row, "kind": self.kind}

    @property
    def ok(self) -> bool:
        """At least one instance answered."""
        return bool(self.instances) and len(self.errors) < len(self.instances)

    def lookup(self, local_path: str) -> dict | None:
        p = _norm(local_path)
        if p in self.by_path:
            return self.by_path[p]
        # Fallback: same folder name. Only trust it when the instance's mappings cover
        # this path, or the instance has no mappings at all. Otherwise a 4K copy could be
        # matched to the HD instance, and deleting it there would remove the wrong item.
        cands = self.by_name.get(os.path.basename(p), [])
        owned = [c for c in cands if _owns_local(c["inst"], p)]
        if len(owned) == 1:
            return owned[0]
        unmapped = [c for c in cands if not c["inst"].get("path_mappings")]
        if not owned and len(unmapped) == 1:
            return unmapped[0]
        return None


class SeriesIndex(ArrIndex):
    def __init__(self, cfg: dict):
        self._tracked: dict[tuple, set] = {}
        super().__init__(cfg, "sonarr")

    def _entry(self, inst, row):
        return {"inst": inst, "item": row, "series": row, "kind": "sonarr"}

    def tracked_files(self, entry: dict) -> set[str]:
        """Local paths of episode files Sonarr is tracking for this series."""
        key = (entry["inst"]["name"], entry["series"]["id"])
        if key not in self._tracked:
            files = request(entry["inst"], "GET", "/episodefile", {"seriesId": entry["series"]["id"]})
            self._tracked[key] = {remote_to_local(f["path"], entry["inst"]) for f in files if f.get("path")}
        return self._tracked[key]


def movie_summary(entry: dict) -> dict:
    inst, m = entry["inst"], entry["item"]
    base = (inst.get("public_url") or inst["url"]).rstrip("/")
    size = m.get("sizeOnDisk")
    if size is None:
        size = (m.get("statistics") or {}).get("sizeOnDisk")
    return {
        "kind": "radarr",
        "instance": inst["name"],
        "is_4k": bool(inst.get("is_4k")),
        "id": m["id"],
        "title": m.get("title"),
        "year": m.get("year"),
        "status": m.get("status"),
        "monitored": m.get("monitored"),
        "has_file": m.get("hasFile"),
        "size_on_disk": size,
        "ext_id": m.get("tmdbId"),
        "quality_profile_id": m.get("qualityProfileId"),
        "link": f"{base}/movie/{m.get('titleSlug') or m.get('tmdbId') or m['id']}",
    }


def radarr_delete_movie(inst: dict, movie_id: int, delete_files: bool, add_exclusion: bool):
    request(inst, "DELETE", f"/movie/{int(movie_id)}", {
        "deleteFiles": str(bool(delete_files)).lower(),
        "addImportExclusion": str(bool(add_exclusion)).lower(),
    })


def series_summary(entry: dict) -> dict:
    inst, s = entry["inst"], entry["series"]
    stats = s.get("statistics", {})
    base = (inst.get("public_url") or inst["url"]).rstrip("/")
    return {
        "kind": "sonarr",
        "instance": inst["name"],
        "is_4k": bool(inst.get("is_4k")),
        "id": s["id"],
        "title": s.get("title"),
        "year": s.get("year"),
        "status": s.get("status"),
        "monitored": s.get("monitored"),
        "size_on_disk": stats.get("sizeOnDisk"),
        "episode_files": stats.get("episodeFileCount"),
        "ext_id": s.get("tvdbId"),
        "quality_profile_id": s.get("qualityProfileId"),
        "link": f"{base}/series/{s.get('titleSlug', '')}",
        "seasons": {
            str(se["seasonNumber"]): {
                "monitored": se.get("monitored"),
                "size_on_disk": se.get("statistics", {}).get("sizeOnDisk"),
                "episode_files": se.get("statistics", {}).get("episodeFileCount"),
            }
            for se in s.get("seasons", [])
        },
    }


def sonarr_delete_series(inst: dict, series_id: int, delete_files: bool, add_exclusion: bool):
    request(inst, "DELETE", f"/series/{int(series_id)}", {
        "deleteFiles": str(bool(delete_files)).lower(),
        "addImportListExclusion": str(bool(add_exclusion)).lower(),
    })


def sonarr_delete_season(inst: dict, series_id: int, season_number: int, unmonitor: bool = True) -> int:
    series_id, season_number = int(series_id), int(season_number)
    files = request(inst, "GET", "/episodefile", {"seriesId": series_id})
    ids = [f["id"] for f in files if f.get("seasonNumber") == season_number]

    if unmonitor:
        # Unmonitor first so Sonarr doesn't immediately try to re-grab the season.
        series = request(inst, "GET", f"/series/{series_id}")
        for se in series.get("seasons", []):
            if se["seasonNumber"] == season_number:
                se["monitored"] = False
        request(inst, "PUT", f"/series/{series_id}", body=series)
        eps = request(inst, "GET", "/episode", {"seriesId": series_id, "seasonNumber": season_number})
        ep_ids = [e["id"] for e in eps]
        if ep_ids:
            request(inst, "PUT", "/episode/monitor", body={"episodeIds": ep_ids, "monitored": False})

    if ids:
        request(inst, "DELETE", "/episodefile/bulk", body={"episodeFileIds": ids})
    return len(ids)


# ---------- Radarr ----------

def radarr_tracked_files(cfg: dict, errors: list) -> set[str]:
    tracked = set()
    for inst in cfg.get("radarr_instances", []):
        try:
            for m in request(inst, "GET", "/movie"):
                mf = m.get("movieFile") or {}
                if mf.get("path"):
                    tracked.add(remote_to_local(mf["path"], inst))
        except ArrError as e:
            errors.append(str(e))
    return tracked


# ---------- connection probe (used by the Settings page before saving) ----------

def _tail_score(remote: str, local: str) -> int:
    """How many trailing path components match, case-insensitively."""
    r = [p.lower() for p in _norm(remote).split("/") if p]
    lo = [p.lower() for p in _norm(local).split("/") if p]
    n = 0
    while n < min(len(r), len(lo)) and r[-1 - n] == lo[-1 - n]:
        n += 1
    return n


def _is_4k_path(p: str) -> bool:
    low = p.lower()
    return "4k" in low or "uhd" in low or "2160" in low


def suggest_local(remote: str, candidates: list[str], is_4k: bool) -> str | None:
    """Best guess at the local folder for an *arr root folder.

    1. A strong path match: 2+ trailing folders equal (remote /data/media/tv -> local /data/media/tv).
    2. Otherwise only consider libraries of the instance's flavour (4K/UHD in the name or not),
       and take the one whose last folder matches, or the only one of that flavour.
    """
    if not candidates:
        return None
    scored = sorted(((_tail_score(remote, c), c) for c in candidates), reverse=True)
    if scored[0][0] >= 2 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    flavour = [c for c in candidates if _is_4k_path(c) == is_4k] or candidates
    scored = sorted(((_tail_score(remote, c), c) for c in flavour), reverse=True)
    if scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    return flavour[0] if len(flavour) == 1 else None


def probe(kind: str, url: str, api_key: str, is_4k: bool, cfg: dict) -> dict:
    inst = {"name": kind.capitalize(), "url": url, "api_key": api_key}
    status = request(inst, "GET", "/system/status", timeout=10)
    app_name = (status.get("appName") or "").lower()
    if app_name and app_name != kind:
        raise ArrError(f"That URL is {status.get('appName')}, not {kind.capitalize()}")
    roots = request(inst, "GET", "/rootfolder", timeout=10) or []
    profiles = quality_profiles(inst)
    libs = cfg["tv_dirs"] if kind == "sonarr" else cfg["movie_dirs"]
    return {
        "app": status.get("appName", kind.capitalize()),
        "version": status.get("version", "?"),
        "profiles": profiles,
        "root_folders": [
            {"remote": r["path"], "free_space": r.get("freeSpace"),
             "suggested_local": suggest_local(r["path"], libs, is_4k)}
            for r in roots if r.get("path")
        ],
    }


# ---------- follow-ups after deleting duplicates ----------

def rescan(inst: dict, kind: str, item_id: int):
    """Ask Sonarr/Radarr to rescan a series/movie folder so it picks up the remaining file."""
    if kind == "sonarr":
        request(inst, "POST", "/command", body={"name": "RescanSeries", "seriesId": int(item_id)})
    else:
        request(inst, "POST", "/command", body={"name": "RescanMovie", "movieId": int(item_id)})


def unmonitor(inst: dict, kind: str, item_id: int, season: int | None = None, episode: int | None = None) -> str:
    """Stop Sonarr/Radarr grabbing this again: one episode in Sonarr, the movie in Radarr."""
    if kind == "radarr":
        request(inst, "PUT", "/movie/editor", body={"movieIds": [int(item_id)], "monitored": False})
        return "movie unmonitored"
    if season is None or episode is None:
        raise ArrError(f"{inst['name']}: no episode number to unmonitor")
    eps = request(inst, "GET", "/episode", {"seriesId": int(item_id), "seasonNumber": int(season)}) or []
    ids = [e["id"] for e in eps if e.get("episodeNumber") == int(episode)]
    if not ids:
        raise ArrError(f"{inst['name']}: S{int(season):02d}E{int(episode):02d} not found in the series")
    request(inst, "PUT", "/episode/monitor", body={"episodeIds": ids, "monitored": False})
    return f"S{int(season):02d}E{int(episode):02d} unmonitored"


# ---------- the same show/movie in other instances (e.g. an HD + 4K pair kept in sync) ----------

def counterparts(cfg: dict, kind: str, instance_name: str, item_id: int) -> dict:
    """Find the same series/movie in the other instances of this kind.

    Matched on TVDB id (Sonarr) or TMDB id (Radarr), falling back to title + year.
    Deleting from only one of a synced pair just makes the other re-add it.
    """
    src = find_instance(cfg, kind, instance_name)
    endpoint = "/series" if kind == "sonarr" else "/movie"
    ext_key = "tvdbId" if kind == "sonarr" else "tmdbId"
    item = request(src, "GET", f"{endpoint}/{int(item_id)}")
    ext = item.get(ext_key)
    matches, errors = [], []
    for inst in cfg.get(f"{kind}_instances", []):
        if inst["name"] == src["name"]:
            continue
        profiles = None
        try:
            rows = request(inst, "GET", endpoint) or []
        except ArrError as e:
            errors.append(str(e))
            continue
        for r in rows:
            same = (r.get(ext_key) == ext) if ext else (
                r.get("title") == item.get("title") and r.get("year") == item.get("year"))
            if not same:
                continue
            size = r.get("sizeOnDisk")
            if size is None:
                size = (r.get("statistics") or {}).get("sizeOnDisk")
            if profiles is None:
                try:
                    profiles = quality_profiles(inst)
                except ArrError as e:
                    errors.append(str(e))
                    profiles = []
            pid = r.get("qualityProfileId")
            current = next((p for p in profiles if p["id"] == pid), None)
            matches.append({
                "profile_id": pid,
                "profile_name": current["name"] if current else None,
                "profile_is_4k": bool(current) and is_4k_profile(inst, current),
                "fallback_profile_id": inst.get("fallback_profile_id"),
                "profiles": profiles,
                "kind": kind, "instance": inst["name"], "is_4k": bool(inst.get("is_4k")),
                "id": r["id"], "title": r.get("title"), "year": r.get("year"),
                "path": remote_to_local(r["path"], inst) if r.get("path") else None,
                "size_on_disk": size,
            })
    return {"matches": matches, "errors": errors}


# ---------- quality profiles (switching a show/movie off 4K when its 4K copy is removed) ----------

_4K_NAME = ("uhd", "ultra", "4k", "2160")


def quality_profiles(inst: dict) -> list[dict]:
    rows = request(inst, "GET", "/qualityprofile", timeout=15) or []
    return [{"id": p["id"], "name": p.get("name", str(p["id"]))} for p in rows]


def is_4k_profile(inst: dict, profile: dict) -> bool:
    """Ticked in the instance's settings, or (if none ticked) named like UHD / Ultra-HD / 4K / 2160."""
    chosen = inst.get("uhd_profile_ids") or []
    if chosen:
        return profile["id"] in chosen
    return any(k in profile["name"].lower() for k in _4K_NAME)


def set_quality_profile(inst: dict, kind: str, item_id: int, profile_id: int) -> str:
    endpoint = "/series" if kind == "sonarr" else "/movie"
    item = request(inst, "GET", f"{endpoint}/{int(item_id)}")
    names = {p["id"]: p["name"] for p in quality_profiles(inst)}
    if int(profile_id) not in names:
        raise ArrError(f"{inst['name']}: quality profile {profile_id} doesn't exist")
    before = names.get(item.get("qualityProfileId"), item.get("qualityProfileId"))
    item["qualityProfileId"] = int(profile_id)
    request(inst, "PUT", f"{endpoint}/{int(item_id)}", body=item)
    return f"profile {before} → {names[int(profile_id)]}"
