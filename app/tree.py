"""ncdu-style disk usage: scan a folder once, then browse sizes level by level.

The whole tree is kept in memory per scan job (directories only, plus the largest
files in each directory), so browsing is instant after the scan. Like ncdu, a file
with several hardlinks inside the scanned folder is counted once.
"""
import heapq
import os
import stat
import time

TOP_FILES = 300        # largest files remembered per directory
MAX_ENTRIES = 1000     # entries returned per directory listing


def scan_tree(root: str, progress) -> dict:
    root = os.path.normpath(root)
    if not os.path.isdir(root):
        raise FileNotFoundError(f"Folder not found: {root}")
    nodes: dict[str, dict] = {}
    order: list[str] = []
    seen: set[tuple] = set()
    stack = [root]
    nfiles = 0
    started = time.time()
    while stack:
        d = stack.pop()
        node = {"own": 0, "own_files": 0, "subdirs": [], "top": [], "error": False}
        nodes[d] = node
        order.append(d)
        try:
            it = os.scandir(d)
        except OSError:
            node["error"] = True
            continue
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(s.st_mode):
                    node["subdirs"].append(e.name)
                    stack.append(e.path)
                elif stat.S_ISREG(s.st_mode):
                    nfiles += 1
                    if nfiles % 5000 == 0:
                        progress(f"{nfiles:,} files · {d}")
                    size = s.st_size
                    if s.st_nlink > 1:
                        key = (s.st_dev, s.st_ino)
                        if key in seen:
                            size = 0           # already counted via another link
                        seen.add(key)
                    node["own"] += size
                    node["own_files"] += 1
                    entry = (size, e.name, s.st_nlink)
                    if len(node["top"]) < TOP_FILES:
                        heapq.heappush(node["top"], entry)
                    elif size > node["top"][0][0]:
                        heapq.heapreplace(node["top"], entry)
    progress("adding up folder sizes…")
    for d in reversed(order):
        n = nodes[d]
        n["size"] = n["own"] + sum(nodes[os.path.join(d, c)]["size"] for c in n["subdirs"])
        n["files"] = n["own_files"] + sum(nodes[os.path.join(d, c)]["files"] for c in n["subdirs"])
        n["top"].sort(reverse=True)
    top = nodes[root]
    return {
        "root": root,
        "size": top["size"],
        "files": top["files"],
        "dirs": len(nodes),
        "seconds": round(time.time() - started, 1),
        "scanned_at": time.time(),
        "_tree": nodes,   # kept server-side only (stripped from job responses)
    }


def listing(result: dict, path: str) -> dict:
    nodes = result["_tree"]
    path = os.path.normpath(path or result["root"])
    node = nodes.get(path)
    if node is None:
        raise KeyError(path)
    entries = [{"name": c, "path": os.path.join(path, c), "type": "dir",
                "size": nodes[os.path.join(path, c)]["size"], "files": nodes[os.path.join(path, c)]["files"],
                "error": nodes[os.path.join(path, c)]["error"]}
               for c in node["subdirs"] if os.path.join(path, c) in nodes]
    entries += [{"name": name, "path": os.path.join(path, name), "type": "file", "size": size,
                 "hardlinked": nlink > 1} for size, name, nlink in node["top"]]
    entries.sort(key=lambda e: e["size"], reverse=True)
    shown_files = len(node["top"])
    return {
        "path": path,
        "root": result["root"],
        "parent": None if path == result["root"] else os.path.dirname(path),
        "size": node["size"],
        "files": node["files"],
        "entries": entries[:MAX_ENTRIES],
        "truncated": max(0, len(entries) - MAX_ENTRIES),
        "files_not_listed": node["own_files"] - shown_files,
        "error": node["error"],
    }


def remove_from_tree(result: dict, path: str, size: int, files: int):
    """Update the in-memory tree after a delete so sizes stay right without rescanning."""
    nodes = result["_tree"]
    parent = os.path.dirname(path)
    name = os.path.basename(path)
    pn = nodes.get(parent)
    if pn is not None:
        if name in pn["subdirs"]:
            pn["subdirs"].remove(name)
            prefix = path + "/"
            for k in [k for k in nodes if k == path or k.startswith(prefix)]:
                del nodes[k]
        else:
            pn["top"] = [t for t in pn["top"] if t[1] != name]
            pn["own"] -= size
            pn["own_files"] -= files
    d = parent
    while d in nodes:
        nodes[d]["size"] -= size
        nodes[d]["files"] -= files
        if d == result["root"]:
            break
        d = os.path.dirname(d)
    result["size"] = nodes[result["root"]]["size"]
    result["files"] = nodes[result["root"]]["files"]
