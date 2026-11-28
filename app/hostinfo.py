"""Read-only view of the Unraid host: array state, disks, pools, shares and the mover.

Everything comes from files Unraid already keeps up to date, mounted read-only into
the container:

* /var/local/emhttp  -> HOST_EMHTTP (default /host/emhttp): var.ini, disks.ini, shares.ini
* /mnt               -> HOST_MNT    (default /host/mnt): pool and disk mount points

No disk is queried directly (no smartctl, no reads from array disks), so sleeping
disks stay asleep. The .ini files are Unraid internals, not a stable API: every field
is optional and missing ones show as unknown.
"""
import os
import re
import time

KB = 1024
# Folders in /mnt that are not pools
NOT_POOLS = {"user", "user0", "disks", "remotes", "addons", "rootshare"}


def emhttp_dir() -> str:
    return os.environ.get("HOST_EMHTTP", "/host/emhttp")


def mnt_dir() -> str:
    return os.environ.get("HOST_MNT", "/host/mnt")


def parse_ini(text: str) -> dict[str, dict[str, str]]:
    """Unraid's emhttp .ini files: ["section"] headers and key="value" lines.

    Lines before any section go into the "" section (var.ini has no sections)."""
    out: dict[str, dict[str, str]] = {"": {}}
    cur = out[""]
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        m = re.fullmatch(r'\[\s*"?([^"\]]*)"?\s*\]', line)
        if m:
            cur = out.setdefault(m.group(1), {})
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':
                v = v[1:-1]
            cur[k.strip()] = v
    return out


def _read_ini(name: str) -> dict[str, dict[str, str]] | None:
    try:
        with open(os.path.join(emhttp_dir(), name), encoding="utf-8", errors="replace") as f:
            return parse_ini(f.read())
    except OSError:
        return None


def _int(v, default=None):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def available() -> dict:
    return {
        "emhttp": os.path.isfile(os.path.join(emhttp_dir(), "disks.ini")),
        "mnt": os.path.isdir(mnt_dir()) and os.path.isdir(os.path.join(mnt_dir(), "user")),
    }


# ---------------------------------------------------------------- array + disks

def array_state() -> dict | None:
    ini = _read_ini("var.ini")
    if ini is None:
        return None
    v = ini[""]
    resync_size, resync_pos = _int(v.get("mdResyncSize"), 0), _int(v.get("mdResyncPos"), 0)
    running = _int(v.get("mdResync"), 0) > 0 and resync_size > 0
    last_end = _int(v.get("sbSynced2")) or _int(v.get("sbSynced"))
    return {
        "state": v.get("mdState") or "unknown",          # STARTED / STOPPED
        "version": v.get("version") or "",
        "disabled": _int(v.get("mdNumDisabled"), 0),
        "invalid": _int(v.get("mdNumInvalid"), 0),
        "missing": _int(v.get("mdNumMissing"), 0),
        "parity_running": running,
        "parity_action": v.get("mdResyncAction") or "",
        "parity_progress": round(100 * resync_pos / resync_size, 1) if running else None,
        "parity_last": last_end or None,
        "parity_last_errors": _int(v.get("sbSyncErrs")),
        "mover_schedule": v.get("shareMoverSchedule") or "",
        "mover_active": (v.get("shareMoverActive") or "").lower() == "yes",
    }


def disks() -> list[dict] | None:
    ini = _read_ini("disks.ini")
    if ini is None:
        return None
    out = []
    for sec, d in ini.items():
        if not sec or not d:
            continue
        device = d.get("device") or ""
        status = d.get("status") or ""
        if not device and status in ("DISK_NP", "DISK_NP_DSBL", ""):
            continue  # empty slot
        temp = d.get("temp", "")
        fs_size = _int(d.get("fsSize"))
        fs_free = _int(d.get("fsFree"))
        out.append({
            "name": d.get("name") or sec,
            "type": d.get("type") or "",              # Parity / Data / Cache / Flash
            "device": device,
            "id": d.get("id") or "",
            "status": status,                          # DISK_OK, DISK_DSBL, ...
            "ok": status in ("DISK_OK", ""),
            "spun_down": temp == "*",
            "temp_c": _int(temp),
            "errors": _int(d.get("numErrors"), 0),
            "fs_type": d.get("fsType") or "",
            "size": (_int(d.get("size")) or 0) * KB or None,
            "fs_size": fs_size * KB if fs_size else None,
            "fs_free": fs_free * KB if fs_free is not None and fs_size else None,
            "rotational": d.get("rotational") != "0",
        })
    order = {"Parity": 0, "Data": 1, "Cache": 2, "Flash": 3}
    out.sort(key=lambda x: (order.get(x["type"], 4), _natural(x["name"])))
    return out


def _natural(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


# ---------------------------------------------------------------- pools + shares

def pools() -> list[dict]:
    """Pool mount points under /mnt (cache, nvme, ...) with their usage."""
    root = mnt_dir()
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    out = []
    for n in names:
        p = os.path.join(root, n)
        if n in NOT_POOLS or re.fullmatch(r"disk\d+", n) or n.startswith(".") or not os.path.isdir(p):
            continue
        try:
            st = os.statvfs(p)
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize
        if not total:
            continue
        free = st.f_bavail * st.f_frsize
        out.append({"name": n, "path": p, "size": total, "free": free, "used": total - free,
                    "used_pct": round(100 * (total - free) / total, 1)})
    return out


def shares() -> dict[str, dict] | None:
    ini = _read_ini("shares.ini")
    if ini is None:
        return None
    out = {}
    for sec, s in ini.items():
        if not sec:
            continue
        name = s.get("name") or sec
        out[name] = {"name": name, "use_cache": (s.get("useCache") or "no").lower(),
                     "pool": s.get("cachePool") or "", "pool2": s.get("cachePool2") or ""}
    return out


def mover_action(share: dict | None, pool: str) -> tuple[str, str]:
    """What the mover will do with this share's files on `pool`: (code, explanation)."""
    if share is None:
        return "unknown", "Not a user share (no share settings found)"
    uc, primary, secondary = share["use_cache"], share["pool"], share["pool2"]
    if primary and primary != pool:
        return "stray", f"Share's pool is '{primary}', not '{pool}'; the mover may leave these files here"
    if uc == "yes":
        dest = f"pool '{secondary}'" if secondary else "the array"
        return "moves", f"Moves to {dest} on the next mover run"
    if uc == "prefer":
        return "stays", "Stays (the mover moves this share's array files onto the pool)"
    if uc == "only":
        return "stays", "Stays on the pool (cache-only share)"
    if uc == "no":
        return "stray", "Share is set to array only; the mover does not move these files"
    return "unknown", f"Unknown cache setting '{uc}'"


def describe_cron(cron: str) -> str:
    parts = cron.split()
    if len(parts) != 5:
        return cron or "not set"
    mi, hr, dom, mon, dow = parts
    if not (mi.isdigit() and hr.isdigit()):
        return cron
    at = f"{int(hr):02d}:{int(mi):02d}"
    days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    if dom == mon == dow == "*":
        return f"daily at {at}"
    if dom == mon == "*" and dow.isdigit() and int(dow) < 7:
        return f"every {days[int(dow)]} at {at}"
    if mon == dow == "*" and dom.isdigit():
        return f"monthly on day {dom} at {at}"
    return cron


def cache_scan(pool: str, progress, scan_tree) -> dict:
    """Sizes of each share's folder on a pool, plus its largest folders and what the mover will do."""
    if not pool or "/" in pool or pool in NOT_POOLS or pool.startswith("."):
        raise ValueError("Pick a pool")
    root = os.path.join(mnt_dir(), pool)
    if not os.path.isdir(root):
        raise FileNotFoundError(f"Pool not found: {pool}")
    tree = scan_tree(root, progress)
    nodes = tree["_tree"]
    share_cfg = shares()
    rows = []
    for name in nodes[root]["subdirs"]:
        p = os.path.join(root, name)
        n = nodes.get(p)
        if not n:
            continue
        kids = [(nodes[os.path.join(p, c)]["size"], c, "dir") for c in n["subdirs"] if os.path.join(p, c) in nodes]
        kids += [(size, fname, "file") for size, fname, _ in n["top"]]
        kids.sort(reverse=True)
        cfg = share_cfg.get(name) if share_cfg is not None else None
        code, why = mover_action(cfg, pool) if share_cfg is not None else ("unknown", "Share settings not mounted")
        rows.append({"share": name, "size": n["size"], "files": n["files"],
                     "use_cache": cfg["use_cache"] if cfg else None, "mover": code, "mover_detail": why,
                     "top": [{"name": c, "size": s, "type": t} for s, c, t in kids[:8]]})
    loose = nodes[root]["own"]
    rows.sort(key=lambda r: r["size"], reverse=True)
    usage = next((x for x in pools() if x["name"] == pool), None)
    state = array_state() or {}
    return {
        "pool": pool, "root": root, "usage": usage, "shares": rows, "loose_files_size": loose,
        "total": tree["size"], "files": tree["files"], "seconds": tree["seconds"], "scanned_at": time.time(),
        "will_move": sum(r["size"] for r in rows if r["mover"] == "moves"),
        "mover_schedule": describe_cron(state.get("mover_schedule", "")),
        "mover_active": state.get("mover_active", False),
    }
