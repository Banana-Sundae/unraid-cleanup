"""Scheduled read-only checks with notifications.

Every few hours (Settings › Server tools) the app checks the array, disks, pools and
app database sizes against your thresholds. A notification is sent only when a problem
first appears, not on every run while it lasts. Checks never change anything.
"""
import json
import logging
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import config, dbhealth, hostinfo

log = logging.getLogger("alerts")
GB = 1024 ** 3
LOG_KEEP = 50
_run_lock = threading.Lock()


def state_file():
    return config.CONFIG_DIR / "alerts.json"


def load_state() -> dict:
    try:
        s = json.loads(state_file().read_text())
    except (OSError, ValueError):
        s = {}
    s.setdefault("last_run", None)
    s.setdefault("active", {})
    s.setdefault("log", [])
    s.setdefault("errors", [])
    return s


def _save_state(s: dict) -> None:
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = state_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    tmp.replace(state_file())


def _a(key, level, title, detail=""):
    return {"key": key, "level": level, "title": title, "detail": detail}


def evaluate(cfg: dict) -> tuple[list[dict], list[str]]:
    """Current problems as alerts, plus notes about checks that couldn't run."""
    alerts, notes = [], []
    arr = hostinfo.array_state()
    disks = hostinfo.disks()
    if arr is None or disks is None:
        notes.append("Array and disk checks skipped: Unraid's status files aren't mounted")
    if arr:
        if arr["state"] != "STARTED":
            alerts.append(_a("array:state", "critical", f"Array is {arr['state'].lower()}"))
        bad = arr["disabled"] + arr["invalid"] + arr["missing"]
        if bad:
            alerts.append(_a("array:disabled", "critical", f"{bad} disk(s) disabled, invalid or missing"))
        if arr["parity_last_errors"]:
            alerts.append(_a("array:parity", "warning",
                             f"Last parity check found {arr['parity_last_errors']} error(s)"))
    for d in disks or []:
        if not d["ok"]:
            alerts.append(_a(f"disk:{d['name']}:status", "critical", f"{d['name']} status is {d['status']}"))
        if d["errors"]:
            alerts.append(_a(f"disk:{d['name']}:errors", "warning", f"{d['name']} has {d['errors']} read/write error(s)"))
        limit = cfg["alert_disk_temp_c"]
        if limit and d["temp_c"] is not None and d["temp_c"] >= limit:
            alerts.append(_a(f"disk:{d['name']}:temp", "warning",
                             f"{d['name']} is at {d['temp_c']} °C", f"Threshold {limit} °C"))
    pct = cfg["alert_pool_pct"]
    pools = hostinfo.pools()
    if pct:
        for p in pools:
            if p["used_pct"] >= pct:
                alerts.append(_a(f"pool:{p['name']}:full", "warning", f"Pool '{p['name']}' is {p['used_pct']:.0f}% full",
                                 f"{p['free'] / GB:.1f} GB free; threshold {pct:.0f}%"))
    if not pools and not hostinfo.available()["mnt"]:
        notes.append("Pool checks skipped: /mnt isn't mounted")

    db_gb, grow_gb = cfg["alert_db_gb"], cfg["alert_db_growth_gb"]
    if db_gb or grow_gb:
        try:
            for db in dbhealth.sizes_only(cfg):
                size = db["size"] + db["wal_size"]
                if db_gb and size >= db_gb * GB:
                    alerts.append(_a(f"db:{db['rel']}:size", "warning", f"{db['rel']} is {size / GB:.1f} GB",
                                     f"Threshold {db_gb:g} GB"))
                g = db.get("growth_7d")
                if grow_gb and g and g["bytes"] >= grow_gb * GB:
                    alerts.append(_a(f"db:{db['rel']}:growth", "warning",
                                     f"{db['rel']} grew {g['bytes'] / GB:.1f} GB in {g['days']:g} days",
                                     f"Threshold {grow_gb:g} GB a week"))
        except FileNotFoundError as e:
            notes.append(f"Database checks skipped: {e}")
    return alerts, notes


# ---------------------------------------------------------------- notifications

def send(cfg: dict, title: str, body: str) -> None:
    url, kind = cfg["alert_webhook_url"], cfg["alert_webhook_kind"]
    if not url:
        raise ValueError("No notification URL set")
    if kind == "ntfy":
        req = Request(url, data=body.encode(), method="POST",
                      headers={"Title": title.encode("ascii", "replace").decode(), "Tags": "warning"})
    elif kind == "discord":
        req = Request(url, data=json.dumps({"content": f"**{title}**\n{body}"[:1900]}).encode(), method="POST",
                      headers={"Content-Type": "application/json"})
    else:
        req = Request(url, data=json.dumps({"title": title, "message": body}).encode(), method="POST",
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=15) as r:
            r.read()
    except HTTPError as e:
        raise ValueError(f"Notification failed: HTTP {e.code}") from None
    except URLError as e:
        raise ValueError(f"Notification failed: {e.reason}") from None


def run(cfg: dict | None = None, notify: bool = True) -> dict:
    """Evaluate, remember which alerts are active, and notify about new ones."""
    cfg = cfg or config.load()
    with _run_lock:
        state = load_state()
        now = time.time()
        alerts, notes = evaluate(cfg)
        before = state["active"]
        active = {}
        for a in alerts:
            a["since"] = before.get(a["key"], {}).get("since", now)
            active[a["key"]] = a
        new = [a for a in alerts if a["key"] not in before]
        cleared = [before[k] for k in before if k not in active]
        sent_error = None
        if notify and new and cfg["alert_webhook_url"]:
            body = "\n".join(f"• {a['title']}" + (f" ({a['detail']})" if a["detail"] else "") for a in new)
            try:
                send(cfg, f"Unraid tools: {len(new)} new alert{'s' if len(new) != 1 else ''}", body)
            except ValueError as e:
                sent_error = str(e)
        for a in new:
            state["log"].append({"ts": now, "event": "new", "title": a["title"], "level": a["level"]})
        for a in cleared:
            state["log"].append({"ts": now, "event": "cleared", "title": a["title"], "level": a["level"]})
        del state["log"][:-LOG_KEEP]
        state.update(last_run=now, active=active, errors=notes + ([sent_error] if sent_error else []))
        _save_state(state)
        return {**state, "new": new, "cleared": cleared}


# ---------------------------------------------------------------- scheduler

_started = False


def start_scheduler(tick: int = 60) -> None:
    """Background thread: runs the checks every alert_interval_hours (0 = off)."""
    global _started
    if _started:
        return
    _started = True

    def loop():
        while True:
            time.sleep(tick)
            try:
                cfg = config.load()
                hours = cfg["alert_interval_hours"]
                last = load_state()["last_run"] or 0
                if hours and time.time() - last >= hours * 3600:
                    run(cfg)
            except Exception:  # keep the scheduler alive
                log.exception("scheduled check failed")

    threading.Thread(target=loop, daemon=True, name="alerts-scheduler").start()
