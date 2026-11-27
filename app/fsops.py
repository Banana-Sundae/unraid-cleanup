"""Filesystem helpers: size/age/hardlink stats and guarded deletion."""
import os
import shutil
import stat
import time
from datetime import datetime

from . import config


def tree_stats(path: str) -> dict | None:
    """Size, newest file and 'freeable' bytes for a file or directory tree.

    freeable = bytes that would actually be released if this tree alone were deleted.
    Files hardlinked from elsewhere (torrent -> library, or a cross-seed of the same
    data) are not freeable on their own because the other link keeps the data.

    "shared" lists those hardlinked files as {(dev, ino): (nlink, links_seen_here, size)}
    so a caller can work out space shared between several trees.
    """
    try:
        st = os.lstat(path)
    except OSError:
        return None

    size = freeable = files = linked_elsewhere = 0
    # Age comes from files only: a folder's own mtime changes whenever something inside is
    # added, renamed or removed, which would make old torrents look recently active.
    newest, newest_path = (st.st_mtime, path) if stat.S_ISREG(st.st_mode) else (0, path)
    inodes: dict[tuple, list] = {}  # (dev, ino) -> [nlink, seen, size]

    def account(s):
        nonlocal size, freeable, files
        files += 1
        size += s.st_size
        if s.st_nlink <= 1:
            freeable += s.st_size
        else:
            rec = inodes.setdefault((s.st_dev, s.st_ino), [s.st_nlink, 0, s.st_size])
            rec[1] += 1

    if stat.S_ISREG(st.st_mode):
        account(st)
    elif stat.S_ISDIR(st.st_mode):
        stack = [path]
        while stack:
            d = stack.pop()
            try:
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        s = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(s.st_mode):
                        stack.append(e.path)
                    elif stat.S_ISREG(s.st_mode):
                        if s.st_mtime > newest:
                            newest, newest_path = s.st_mtime, e.path
                        account(s)
        if not files:
            newest = st.st_mtime  # empty folder: fall back to its own time

    shared = {}
    for key, (nlink, seen, fsize) in inodes.items():
        if seen >= nlink:
            freeable += fsize  # every link lives inside this tree
        else:
            linked_elsewhere += 1
            shared[key] = (nlink, seen, fsize)

    return {
        "size": size,
        "freeable": freeable,
        "files": files,
        "linked_elsewhere": linked_elsewhere,
        "newest_mtime": newest,
        "newest_path": newest_path,
        "is_dir": stat.S_ISDIR(st.st_mode),
        "shared": shared,
    }


def _resolved(path: str) -> str:
    # Resolve the parent only, so a symlink itself is judged by where it lives.
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def is_within(path: str, roots: list[str]) -> bool:
    rp = _resolved(path)
    for r in roots:
        rr = os.path.realpath(r).rstrip("/")
        if rr and rp != rr and rp.startswith(rr + "/"):
            return True
    return False


def remove_path(path: str, roots: list[str], cfg: dict) -> str:
    """Delete (or move to trash) a path that must sit strictly inside one of roots."""
    if not is_within(path, roots):
        raise PermissionError(f"refusing to touch path outside allowed folders: {path}")
    if not os.path.lexists(path):
        raise FileNotFoundError(path)

    trash = (cfg.get("trash_dir") or "").strip()
    if trash:
        # e.g. /data/downloads/X -> <trash>/2026-11-27/downloads/X
        base = os.path.commonpath([os.path.dirname(os.path.abspath(trash)), os.path.abspath(path)])
        dest = os.path.join(trash, datetime.now().strftime("%Y-%m-%d"), os.path.relpath(path, base))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.lexists(dest):
            dest += f".{int(time.time())}"
        shutil.move(path, dest)
        action = f"moved to {dest}"
    elif os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
        action = "deleted"
    else:
        os.remove(path)
        action = "deleted"
    log(f"{action}: {path}")
    return action


def log(line: str) -> None:
    try:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(config.DELETION_LOG, "a") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')}  {line}\n")
    except OSError:
        pass
