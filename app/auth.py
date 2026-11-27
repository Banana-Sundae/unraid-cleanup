"""Single-user login.

Credentials live in /config/auth.json:
  - password hashed with scrypt (random 16-byte salt)
  - a random session secret used to sign login cookies

Changing the password rotates the secret, which logs out every existing session.
To reset a forgotten password, delete /config/auth.json and reload the page:
you'll be asked to create a new account.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

from . import config

COOKIE = "uc_session"
SESSION_SECONDS = 7 * 24 * 3600
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1, "dklen": 32}
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,64}$")
MIN_PASSWORD = 8

_lock = threading.Lock()
_cache: dict = {"mtime": None, "data": None}
_failures: dict[str, list[float]] = {}  # ip -> recent failure timestamps


def _file():
    return config.CONFIG_DIR / "auth.json"


def _load() -> dict | None:
    f = _file()
    try:
        mtime = f.stat().st_mtime
    except FileNotFoundError:
        _cache.update(mtime=None, data=None)
        return None
    if _cache["mtime"] != mtime:
        _cache.update(mtime=mtime, data=json.loads(f.read_text()))
    return _cache["data"]


def is_configured() -> bool:
    return _load() is not None


def _hash(password: str, salt: bytes, params: dict) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, maxmem=128 * 1024 * 1024, **params)


def _write(username: str, password: str):
    salt = os.urandom(16)
    data = {
        "username": username,
        "algo": "scrypt",
        "params": SCRYPT,
        "salt": base64.b64encode(salt).decode(),
        "hash": base64.b64encode(_hash(password, salt, SCRYPT)).decode(),
        "session_secret": secrets.token_hex(32),
        "updated": int(time.time()),
    }
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _file().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(_file())


def validate_new(username: str, password: str):
    if not USERNAME_RE.match(username or ""):
        raise ValueError("Username must be 3–64 characters: letters, numbers, . _ - @")
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"Password must be at least {MIN_PASSWORD} characters")


def setup(username: str, password: str):
    """First-run only: refuses if an account already exists."""
    validate_new(username, password)
    with _lock:
        if is_configured():
            raise PermissionError("An account already exists")
        _write(username, password)


def verify(username: str, password: str) -> bool:
    data = _load()
    if not data:
        return False
    expected = base64.b64decode(data["hash"])
    got = _hash(password or "", base64.b64decode(data["salt"]), data["params"])
    user_ok = hmac.compare_digest((username or "").encode(), data["username"].encode())
    return hmac.compare_digest(got, expected) and user_ok


def change_password(current: str, new_username: str, new_password: str):
    data = _load()
    if not data or not verify(data["username"], current):
        raise PermissionError("Current password is incorrect")
    validate_new(new_username, new_password)
    with _lock:
        _write(new_username, new_password)


# ---------------- brute-force throttle ----------------

def throttle_check(ip: str) -> float:
    """Seconds the client must wait, or 0. 5 failures per 5 minutes per IP."""
    now = time.time()
    recent = [t for t in _failures.get(ip, []) if now - t < 300]
    _failures[ip] = recent
    if len(recent) >= 5:
        return 300 - (now - recent[0])
    return 0


def record_failure(ip: str):
    _failures.setdefault(ip, []).append(time.time())


def clear_failures(ip: str):
    _failures.pop(ip, None)


# ---------------- signed session cookie ----------------

def _sign(payload: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()


def make_session() -> str:
    data = _load()
    payload = base64.urlsafe_b64encode(json.dumps(
        {"u": data["username"], "exp": int(time.time()) + SESSION_SECONDS}).encode())
    return payload.decode() + "." + _sign(payload, data["session_secret"])


def check_session(token: str | None) -> str | None:
    """Returns the username for a valid cookie, else None."""
    data = _load()
    if not data or not token or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(payload.encode(), data["session_secret"])):
        return None
    try:
        body = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError:
        return None
    if body.get("exp", 0) < time.time() or body.get("u") != data["username"]:
        return None
    return body["u"]
