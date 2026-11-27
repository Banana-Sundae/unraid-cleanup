"""The three scans. Each returns {"items": [...], "summary": {...}, "warnings": [...]}."""
import os
import re
import time

from . import arr
from .fsops import tree_stats

GB = 1024 ** 3


# ---------------------------------------------------------------- torrents

def scan_torrents(cfg: dict, progress, max_age_days=None, folders=None) -> dict:
    """Old items in the torrent folders. Each entry directly inside a folder is one item.

    folders: optional subset of cfg["torrent_dirs"] to scan (anything else is ignored).
    """
    configured = [os.path.normpath(f) for f in cfg.get("torrent_dirs", [])]
    if not configured:
        raise ValueError("No torrent folders set up yet — add them in Settings › Torrents.")
    roots = configured
    if folders:
        wanted = {os.path.normpath(f) for f in folders}
        roots = [r for r in configured if r in wanted]
        if not roots:
            raise ValueError("None of the selected folders are in Settings › Torrents.")
    max_age = float(cfg["torrent_max_age_days"] if max_age_days is None else max_age_days)

    warnings, entries = [], []
    excluded = set(cfg.get("torrent_exclude_names", []))
    for root in roots:
        if not os.path.isdir(root):
            warnings.append(f"Folder not found, skipped: {root}")
            continue
        entries += [(root, e) for e in sorted(os.scandir(root), key=lambda e: e.name)
                    if e.name not in excluded and not e.name.startswith(".")]
    if not entries and len(warnings) == len(roots):
        raise FileNotFoundError("None of the torrent folders could be found: " + ", ".join(roots))

    now = time.time()
    old, kept = [], []
    # Hardlinked files: (dev, ino) -> [nlink, size, {item_key: links_seen}]
    links: dict[tuple, list] = {}

    for i, (root, e) in enumerate(entries, 1):
        progress(f"{i}/{len(entries)}  {os.path.basename(root)}/{e.name}")
        st = tree_stats(e.path)
        if not st:
            continue
        # Age = time since the NEWEST file inside changed, so active downloads are never "old".
        age_days = (now - st["newest_mtime"]) / 86400
        is_old = age_days >= max_age
        bucket = old if is_old else kept
        key = (("o" if is_old else "k") + str(len(bucket)))
        item = {
            "id": key,
            "path": e.path,
            "name": e.name,
            "folder": root,
            "is_dir": st["is_dir"],
            "size": st["size"],
            "freeable": st["freeable"],
            "files": st["files"],
            "age_days": round(age_days, 1),
            "linked_library": 0,   # files also linked from outside the torrent folders
            "shared_size": 0,      # bytes hardlinked with other torrent items (e.g. cross-seeds)
        }
        if not is_old:
            item["newest_file"] = os.path.relpath(st["newest_path"], root)
        bucket.append(item)
        for ino, (nlink, seen, fsize) in st["shared"].items():
            rec = links.setdefault(ino, [nlink, fsize, {}])
            rec[2][key] = rec[2].get(key, 0) + seen

    # Work out hardlinks shared between torrent items vs. links to the library
    by_key = {it["id"]: it for it in old + kept}
    groups: dict[frozenset, int] = {}
    for nlink, fsize, seen_by in links.values():
        if sum(seen_by.values()) >= nlink:
            # every link is inside the scanned folders: freed only if all these items go
            groups[frozenset(seen_by)] = groups.get(frozenset(seen_by), 0) + fsize
            for k in seen_by:
                by_key[k]["shared_size"] += fsize
        else:
            for k in seen_by:
                by_key[k]["linked_library"] += 1

    shared_groups = [{"items": sorted(g), "size": size} for g, size in groups.items()]
    old.sort(key=lambda x: x["size"], reverse=True)
    kept.sort(key=lambda x: x["age_days"])

    def frees(selected: set) -> int:
        return sum(by_key[k]["freeable"] for k in selected) + sum(
            g["size"] for g in shared_groups if set(g["items"]) <= selected)

    return {
        "items": old,
        "kept": kept,
        "shared_groups": shared_groups,
        "summary": {
            "folders": roots,
            "max_age_days": max_age,
            "matched": len(old),
            "matched_size": sum(x["size"] for x in old),
            "matched_freeable": frees({x["id"] for x in old}),
            "newer_kept": len(kept),
            "newer_kept_size": sum(x["size"] for x in kept),
        },
        "warnings": warnings,
    }


def freed_by(result: dict, ids: set) -> int:
    """Space freed by deleting these torrent items (counting shared hardlinks)."""
    by_key = {it["id"]: it for it in result["items"]}
    return sum(by_key[k]["freeable"] for k in ids if k in by_key) + sum(
        g["size"] for g in result.get("shared_groups", []) if set(g["items"]) <= ids)


# ---------------------------------------------------------------- duplicates

EP_RE = re.compile(r"[Ss](\d{1,3})[ ._-]?[Ee](\d{1,4})")
TAG_RE = re.compile(r"\[([^\]]*)\]")
RES_RE = re.compile(r"(2160|1080|720|576|480)[pi]", re.I)
SAMPLE_RE = re.compile(r"(^|[ ._-])sample([ ._-]|$)", re.I)
EXTRA_SUFFIX_RE = re.compile(
    r"-(trailer|featurette|behindthescenes|deleted|interview|scene|short|other|extra)s?$", re.I)
MULTIPART_RE = re.compile(r"(^|[ ._-])(cd|disc|disk|part|pt)[ ._-]?\d", re.I)
RES_RANK = {"2160": 4, "1080": 3, "720": 2, "576": 1, "480": 1}


def _normalize_title(name: str) -> str:
    name = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", name)
    return re.sub(r"\s+", " ", name).strip().lower()


def _video_files(root: str, exts: set[str]):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in filenames:
            stem, ext = os.path.splitext(f)
            if ext.lower() not in exts or SAMPLE_RE.search(stem) or EXTRA_SUFFIX_RE.search(stem):
                continue
            yield os.path.join(dirpath, f)


def _file_info(path: str, root: str) -> dict | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    name = os.path.basename(path)
    m = RES_RE.search(name)
    res = m.group(1) if m else ("2160" if re.search(r"\b(4k|uhd)\b", name, re.I) else "")
    return {
        "path": path,
        "name": name,
        "library": root,
        "rel_dir": os.path.relpath(os.path.dirname(path), root),
        "size": st.st_size,
        "mtime": st.st_mtime,
        "nlink": st.st_nlink,
        "resolution": f"{res}p" if res else "?",
        "tags": TAG_RE.findall(name),
        "_rank": (RES_RANK.get(res, 0), st.st_size),
    }


def scan_duplicates(cfg: dict, progress, media: str, cross_library: bool = False) -> dict:
    roots = cfg["tv_dirs"] if media == "tv" else cfg["movie_dirs"]
    if not roots:
        raise ValueError(f"No {'TV' if media == 'tv' else 'movie'} libraries set up yet — "
                         "add them in Settings › Media libraries.")
    exts = {e.lower() for e in cfg["video_extensions"]}
    warnings, groups = [], {}

    for root in roots:
        if not os.path.isdir(root):
            warnings.append(f"library not found, skipped: {root}")
            continue
        root = root.rstrip("/")
        count = 0
        for path in _video_files(root, exts):
            count += 1
            if count % 200 == 0:
                progress(f"{root}: {count} files")
            parts = os.path.relpath(path, root).split(os.sep)

            if media == "tv":
                m = EP_RE.search(parts[-1])
                if not m:
                    continue
                code = f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
                show = parts[0] if len(parts) > 1 else ""
                key = (("" if cross_library else root), _normalize_title(show) if cross_library else show, code)
                label = f"{show} — {code}" if show else code
                series_dir = os.path.join(root, show) if show else None
                episode = (int(m.group(1)), int(m.group(2)))
            else:
                if len(parts) > 2:
                    continue  # extras / featurettes subfolders inside a movie folder
                folder = parts[0] if len(parts) == 2 else os.path.splitext(parts[0])[0]
                key = (("" if cross_library else root), _normalize_title(folder))
                label = folder
                series_dir = os.path.join(root, parts[0]) if len(parts) == 2 else None
                episode = None

            info = _file_info(path, root)
            if info:
                info["_series_dir"] = series_dir
                g = groups.setdefault(key, {"label": label, "files": [], "episode": episode})
                g["files"].append(info)

    dupes = [g for g in groups.values() if len(g["files"]) > 1]
    progress(f"found {len(dupes)} duplicate groups, checking *arr…")

    # Which Sonarr/Radarr instance manages each file, and which copy does it track?
    # (the untracked copy is usually the stray). Kept per file because in cross-library
    # mode the copies can belong to different instances (e.g. HD and 4K).
    kind = "sonarr" if media == "tv" else "radarr"
    arr_checked = False
    if cfg.get(f"{kind}_instances") and dupes:
        index = arr.SeriesIndex(cfg) if kind == "sonarr" else arr.ArrIndex(cfg, "radarr")
        warnings += index.errors
        arr_checked = index.ok
        for g in dupes:
            for f in g["files"]:
                entry = index.lookup(f["_series_dir"]) if f["_series_dir"] else None
                f["arr"] = None
                f["tracked"] = False if arr_checked else None
                if not entry:
                    continue
                f["arr"] = {"kind": kind, "instance": entry["inst"]["name"], "id": entry["item"]["id"],
                            "title": entry["item"].get("title"), "is_4k": bool(entry["inst"].get("is_4k"))}
                try:
                    if kind == "sonarr":
                        f["tracked"] = f["path"] in index.tracked_files(entry)
                    else:
                        mf = entry["item"].get("movieFile") or {}
                        f["tracked"] = bool(mf.get("path")) and \
                            arr.remote_to_local(mf["path"], entry["inst"]) == f["path"]
                except arr.ArrError as e:
                    warnings.append(str(e))

    items, out_groups = [], []
    for g in sorted(dupes, key=lambda g: g["label"].lower()):
        best = max(g["files"], key=lambda f: f["_rank"])
        ids, targets = [], {}
        for f in sorted(g["files"], key=lambda f: f["_rank"], reverse=True):
            f["id"] = str(len(items))
            f["best"] = f is best
            f.setdefault("tracked", None)
            f.setdefault("arr", None)
            if f["arr"]:
                targets[(f["arr"]["instance"], f["arr"]["id"])] = f["arr"]
            for k in ("_rank", "_series_dir"):
                f.pop(k, None)
            items.append(f)
            ids.append(f["id"])
        out_groups.append({
            "id": str(len(out_groups)),
            "label": g["label"],
            "file_ids": ids,
            "multipart": all(MULTIPART_RE.search(f["name"]) for f in g["files"]),
            "reclaimable": sum(f["size"] for f in g["files"]) - best["size"],
            "season": g["episode"][0] if g["episode"] else None,
            "episode": g["episode"][1] if g["episode"] else None,
            "arr_targets": list(targets.values()),
        })

    return {
        "items": items,
        "groups": out_groups,
        "summary": {
            "media": media,
            "cross_library": cross_library,
            "groups": len(out_groups),
            "reclaimable": sum(g["reclaimable"] for g in out_groups),
            "arr_checked": arr_checked,
        },
        "warnings": warnings,
    }


# ---------------------------------------------------------------- large TV folders

SEASON_RE = re.compile(r"(?:season|series|staffel|saison|s)[ ._-]*0*(\d+)", re.I)


def _season_number(name: str):
    if re.match(r"specials?$", name, re.I):
        return 0
    m = SEASON_RE.search(name)
    return int(m.group(1)) if m else None


def scan_large(cfg: dict, progress, min_gb=None, media=None) -> dict:
    """Biggest show/movie folders across every TV and movie library.

    Each folder is matched to the Sonarr (TV) or Radarr (movies) instance that manages it,
    including separate 4K instances, so it can be removed through that app.
    media: subset of ("tv", "movies"); default both.
    """
    media = [m for m in (media or ["tv", "movies"]) if m in ("tv", "movies")]
    min_bytes = float(cfg["large_folder_min_gb"] if min_gb is None else min_gb) * GB
    libs = [("tv", r) for r in cfg["tv_dirs"] if "tv" in media] + \
           [("movies", r) for r in cfg["movie_dirs"] if "movies" in media]
    if not libs:
        raise ValueError("No libraries set up yet — add them in Settings › Media libraries.")

    warnings, folders = [], []
    for kind, root in libs:
        if not os.path.isdir(root):
            warnings.append(f"library not found, skipped: {root}")
            continue
        for e in os.scandir(root):
            if e.is_dir(follow_symlinks=False) and not e.name.startswith("."):
                folders.append((kind, root, e))

    results = []
    for i, (kind, root, e) in enumerate(folders, 1):
        progress(f"{i}/{len(folders)}  {e.name}")
        st = tree_stats(e.path)
        if not st or st["size"] < min_bytes:
            continue
        seasons = []
        if kind == "tv":
            for sub in os.scandir(e.path):
                if sub.is_dir(follow_symlinks=False):
                    sst = tree_stats(sub.path) or {"size": 0, "files": 0}
                    seasons.append({"name": sub.name, "number": _season_number(sub.name),
                                    "size": sst["size"], "files": sst["files"]})
            seasons.sort(key=lambda x: x["size"], reverse=True)
        results.append({
            "path": e.path, "name": e.name, "library": root, "media": kind,
            "size": st["size"], "freeable": st["freeable"], "files": st["files"],
            "seasons": seasons, "arr": None,
        })

    results.sort(key=lambda r: r["size"], reverse=True)
    results = results[: int(cfg["large_folder_limit"])]

    checked = {}
    for kind, arr_kind, summarise, index_cls in (
            ("tv", "sonarr", arr.series_summary, arr.SeriesIndex),
            ("movies", "radarr", arr.movie_summary, lambda c: arr.ArrIndex(c, "radarr"))):
        rows = [r for r in results if r["media"] == kind]
        if not rows or not cfg.get(f"{arr_kind}_instances"):
            continue
        progress(f"matching folders to {arr_kind.capitalize()}…")
        index = index_cls(cfg)
        warnings += index.errors
        checked[arr_kind] = index.ok
        for r in rows:
            entry = index.lookup(r["path"])
            r["arr"] = summarise(entry) if entry else None

    for i, r in enumerate(results):
        r["id"] = str(i)
    return {
        "items": results,
        "summary": {
            "min_gb": min_bytes / GB, "count": len(results), "media": media,
            "total": sum(r["size"] for r in results),
            "matched": sum(1 for r in results if r["arr"]),
            "sonarr": {"configured": bool(cfg.get("sonarr_instances")), "ok": checked.get("sonarr")},
            "radarr": {"configured": bool(cfg.get("radarr_instances")), "ok": checked.get("radarr")},
        },
        "warnings": warnings,
    }
