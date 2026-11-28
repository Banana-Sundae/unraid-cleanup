"""Settings stored as JSON in /config/settings.json (edited from the Settings pages)."""
import copy
import json
import os
import threading
import uuid
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "/config"))
SETTINGS_FILE = CONFIG_DIR / "settings.json"
DELETION_LOG = CONFIG_DIR / "deletions.log"

# API keys are never sent to the browser in full. The browser gets this prefix plus
# the last 4 characters; sending that back unchanged means "keep the stored key".
MASK = "••••••••"

# Everything starts empty: folders are chosen on first use in Settings and only
# ever stored in /config/settings.json (appdata), never in the image or repo.
DEFAULTS = {
    # --- Torrent cleanup ---
    "torrent_dirs": [],          # each entry inside these folders is one torrent item
    "torrent_max_age_days": 14,
    "torrent_exclude_names": [],

    # --- Libraries ---
    "tv_dirs": [],
    "movie_dirs": [],
    "video_extensions": [".mkv", ".mp4", ".avi", ".m4v", ".ts", ".wmv", ".mov"],

    # --- Large folders (TV and movies) ---
    "large_folder_min_gb": 50,
    "large_folder_limit": 200,

    # --- Deletion behaviour ---
    "trash_dir": "",

    # --- Disk usage browser ---
    "disk_usage_path": "",       # empty = the top of the data folder

    # --- *arr integrations ---
    # Each: {"id", "name", "url", "api_key", "public_url", "is_4k", "path_mappings": [{"local", "remote"}]}
    "sonarr_instances": [],
    "radarr_instances": [],

    # --- Server tools (read-only reports) ---
    "appdata_path": "",          # empty = APPDATA_ROOT, else /host/mnt/user/appdata
    "alert_interval_hours": 6,   # scheduled checks; 0 = off
    "alert_webhook_kind": "ntfy",  # ntfy | discord | json
    "alert_webhook_url": "",     # secret-ish: masked like API keys
    "alert_db_gb": 2,            # 0 = don't check
    "alert_db_growth_gb": 0.5,   # per week; 0 = don't check
    "alert_pool_pct": 85,
    "alert_disk_temp_c": 50,

    # --- Plex database tools ---
    "plex_container": "",        # Docker container name of Plex Media Server
}

ALERT_NUMBERS = ("alert_interval_hours", "alert_db_gb", "alert_db_growth_gb", "alert_pool_pct", "alert_disk_temp_c")
WEBHOOK_KINDS = ("ntfy", "discord", "json")

INSTANCE_KEYS = ("sonarr_instances", "radarr_instances")
_lock = threading.Lock()


def _with_ids(cfg: dict) -> dict:
    for key in INSTANCE_KEYS:
        for inst in cfg.get(key, []):
            if isinstance(inst, dict):
                inst.setdefault("id", uuid.uuid4().hex[:10])
                inst.setdefault("is_4k", False)
                inst.setdefault("public_url", "")
                inst.setdefault("path_mappings", [])
                inst.setdefault("uhd_profile_ids", [])
                inst.setdefault("fallback_profile_id", None)
    return cfg


def _missing_ids(cfg: dict) -> bool:
    return any(isinstance(i, dict) and not i.get("id") for k in INSTANCE_KEYS for i in cfg.get(k, []))


def _migrate(stored: dict) -> bool:
    """Upgrade settings written by older versions. Returns True if anything changed."""
    changed = False
    if "torrent_dir" in stored:
        old = stored.pop("torrent_dir")
        if "torrent_dirs" not in stored:
            stored["torrent_dirs"] = [old] if old else []
        changed = True
    if "ncdu_default_path" in stored:
        old = stored.pop("ncdu_default_path")
        stored.setdefault("disk_usage_path", old or "")
        changed = True
    return changed


def load() -> dict:
    """Full settings, including real API keys. Server-side use only."""
    with _lock:
        cfg = copy.deepcopy(DEFAULTS)
        stored = {}
        if SETTINGS_FILE.exists():
            try:
                stored = json.loads(SETTINGS_FILE.read_text())
            except json.JSONDecodeError:
                stored = {}
        migrated = _migrate(stored)
        cfg.update({k: v for k, v in stored.items() if k in DEFAULTS})
        if migrated and not _missing_ids(cfg):
            _write(cfg)
        if _missing_ids(cfg):
            # Settings from older versions: give instances stable ids once and write them
            # back, otherwise every load would invent new ids and masked keys couldn't be matched.
            _with_ids(cfg)
            _write(cfg)
        return _with_ids(cfg)


def _write(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(SETTINGS_FILE)


def mask_key(key: str) -> str:
    return (MASK + key[-4:]) if key else ""


def masked(cfg: dict) -> dict:
    """Settings safe to send to the browser."""
    out = copy.deepcopy(cfg)
    for key in INSTANCE_KEYS:
        for inst in out[key]:
            inst["api_key"] = mask_key(inst.get("api_key", ""))
    out["alert_webhook_url"] = mask_key(out.get("alert_webhook_url", ""))
    return out


def resolve_key(kind: str, inst_id: str | None, api_key: str) -> str:
    """Turn a masked key from the browser back into the stored one."""
    if api_key and not api_key.startswith(MASK):
        return api_key
    for inst in load().get(f"{kind}_instances", []):
        if inst["id"] == inst_id:
            return inst.get("api_key", "")
    return ""


def save(new: dict) -> tuple[dict, list[str]]:
    """Validate and store. Returns (stored settings, warnings)."""
    current = load()
    merged = copy.deepcopy(DEFAULTS)
    merged.update({k: v for k, v in new.items() if k in DEFAULTS})
    _with_ids(merged)

    # Restore real API keys where the browser sent back the mask
    for key in INSTANCE_KEYS:
        old = {i["id"]: i for i in current.get(key, [])}
        for inst in merged[key]:
            k = inst.get("api_key", "") or ""
            if k.startswith(MASK):
                inst["api_key"] = old.get(inst["id"], {}).get("api_key", "")

    if str(merged.get("alert_webhook_url") or "").startswith(MASK):
        merged["alert_webhook_url"] = current.get("alert_webhook_url", "")

    _normalise(merged)
    warnings = validate(merged)
    with _lock:
        _write(merged)
    return merged, warnings


def _clean_path(p) -> str:
    p = str(p or "").strip()
    return os.path.normpath(p) if p else ""


def _normalise(cfg: dict) -> None:
    for key in ("tv_dirs", "movie_dirs", "torrent_dirs"):
        if isinstance(cfg[key], list):
            seen, out = set(), []
            for p in map(_clean_path, cfg[key]):
                if p and p not in seen:
                    seen.add(p)
                    out.append(p)
            cfg[key] = out
    for key in ("trash_dir", "disk_usage_path", "appdata_path"):
        cfg[key] = _clean_path(cfg[key])
    cfg["alert_webhook_url"] = str(cfg.get("alert_webhook_url") or "").strip()
    cfg["alert_webhook_kind"] = str(cfg.get("alert_webhook_kind") or "ntfy").strip().lower()
    cfg["plex_container"] = str(cfg.get("plex_container") or "").strip()
    if isinstance(cfg["video_extensions"], list):
        exts = []
        for e in cfg["video_extensions"]:
            e = str(e).strip().lower()
            if e:
                exts.append(e if e.startswith(".") else "." + e)
        cfg["video_extensions"] = sorted(set(exts), key=exts.index)
    if isinstance(cfg["torrent_exclude_names"], list):
        cfg["torrent_exclude_names"] = [str(x).strip() for x in cfg["torrent_exclude_names"] if str(x).strip()]
    for key in INSTANCE_KEYS:
        for inst in cfg[key] if isinstance(cfg[key], list) else []:
            if isinstance(inst, dict):
                for f in ("name", "url", "api_key", "public_url"):
                    inst[f] = str(inst.get(f) or "").strip()
                inst["url"] = inst["url"].rstrip("/")
                inst["public_url"] = inst["public_url"].rstrip("/")
                inst["is_4k"] = bool(inst.get("is_4k"))
                # 4K-removal settings: which profiles count as 4K, and what to switch to
                inst["uhd_profile_ids"] = sorted({int(x) for x in inst.get("uhd_profile_ids") or []
                                                  if str(x).lstrip("-").isdigit()})
                fb = inst.get("fallback_profile_id")
                inst["fallback_profile_id"] = int(fb) if str(fb).lstrip("-").isdigit() else None
                maps = []
                for m in inst.get("path_mappings") or []:
                    if isinstance(m, dict) and (m.get("local") or m.get("remote")):
                        maps.append({"local": _clean_path(m.get("local")), "remote": _clean_path(m.get("remote"))})
                inst["path_mappings"] = maps


def _inside(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip("/") + "/")


def validate(cfg: dict) -> list[str]:
    """Raises ValueError for settings that can't be saved; returns soft warnings."""
    warnings = []
    for key in ("tv_dirs", "movie_dirs", "torrent_dirs", "video_extensions", "torrent_exclude_names", *INSTANCE_KEYS):
        if not isinstance(cfg[key], list):
            raise ValueError(f"'{key}' must be a list")
    for key in ("torrent_max_age_days", "large_folder_min_gb", "large_folder_limit"):
        if isinstance(cfg[key], bool) or not isinstance(cfg[key], (int, float)) or cfg[key] < 0:
            raise ValueError(f"'{key}' must be a non-negative number")
    for key in ALERT_NUMBERS:
        if cfg[key] is None:
            cfg[key] = 0
        if isinstance(cfg[key], bool) or not isinstance(cfg[key], (int, float)) or cfg[key] < 0:
            raise ValueError(f"'{key}' must be a non-negative number")
    if cfg["alert_webhook_kind"] not in WEBHOOK_KINDS:
        raise ValueError(f"'alert_webhook_kind' must be one of {', '.join(WEBHOOK_KINDS)}")
    if cfg["alert_webhook_url"] and not cfg["alert_webhook_url"].startswith(("http://", "https://")):
        raise ValueError("Notification URL must start with http:// or https://")
    if cfg["appdata_path"] and not cfg["appdata_path"].startswith("/"):
        raise ValueError("Appdata folder must be an absolute path")
    if cfg["large_folder_limit"] < 1:
        raise ValueError("'large_folder_limit' must be at least 1")

    libs = cfg["tv_dirs"] + cfg["movie_dirs"]
    torrents = cfg["torrent_dirs"]
    for p in libs + torrents:
        if not p.startswith("/") or p == "/":
            raise ValueError(f"Folders must be absolute paths and not '/': {p!r}")
    for p in set(cfg["tv_dirs"]) & set(cfg["movie_dirs"]):
        raise ValueError(f"{p} is listed as both a TV and a movie library")
    for t in torrents:
        for lib in libs:
            if _inside(t, lib) or _inside(lib, t):
                raise ValueError(f"Torrent folder {t} overlaps the library {lib} — "
                                 "old-torrent cleanup could delete your library")

    trash = cfg["trash_dir"]
    if trash:
        if not trash.startswith("/") or trash == "/":
            raise ValueError("Trash folder must be an absolute path and not '/'")
        for p in libs + torrents:
            if _inside(trash, p):
                raise ValueError(f"Trash folder can't be inside {p} (scans would find the trashed files)")
            if _inside(p, trash):
                raise ValueError(f"Trash folder can't contain {p}")

    for p in libs + torrents:
        if not os.path.isdir(p):
            warnings.append(f"Folder not found (saved anyway): {p}")

    for key in INSTANCE_KEYS:
        kind = key.split("_")[0].capitalize()
        names, ids = set(), set()
        for inst in cfg[key]:
            if not isinstance(inst, dict) or not inst.get("name") or not inst.get("url"):
                raise ValueError(f"Every {kind} instance needs a name and a URL")
            if not inst["url"].startswith(("http://", "https://")):
                raise ValueError(f"{kind} '{inst['name']}': URL must start with http:// or https://")
            if not inst.get("api_key"):
                raise ValueError(f"{kind} '{inst['name']}': API key is required")
            if inst["name"].lower() in names:
                raise ValueError(f"Two {kind} instances are both called '{inst['name']}'")
            if inst["id"] in ids:
                raise ValueError(f"Duplicate {kind} instance id")
            names.add(inst["name"].lower())
            ids.add(inst["id"])
            for m in inst["path_mappings"]:
                if not m["local"].startswith("/") or not m["remote"].startswith("/"):
                    raise ValueError(f"{kind} '{inst['name']}': path mappings need both paths, as absolute paths")
            if not inst["path_mappings"]:
                warnings.append(f"{kind} '{inst['name']}' has no path mappings — matching falls back to folder names")
    return warnings
