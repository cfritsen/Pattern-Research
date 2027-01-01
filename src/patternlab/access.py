"""Who may use the server (step 6, LAN access; decisions owner 2026-12-24).

  - The PC itself (127.0.0.1) never needs a code. Only requests whose Host header is 127.0.0.1 or localhost are
    accepted from it (a web page on the internet cannot aim a browser at it through a look-alike name).
  - Other computers must be on a private home network address, network access must be on, an access code must
    be set, and the browser must have logged in with it (a login cookie that lasts 30 days).
  - A few routes act on the PC itself (open a folder, save settings, change the code, start or stop jobs) and
    answer only to the PC.
  - Wrong codes are slowed down per address. The code is stored hashed (PBKDF2); the cookie is an HMAC of the stored
    hash, so changing the code logs every browser out.
Traffic is plain HTTP, so on the home network the code travels unencrypted. That is acceptable at home only."""
from __future__ import annotations
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import time
from pathlib import Path

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
# Routes only the PC itself may use. Everything else, including starting jobs (Full Rediscovery from a laptop) and saving
# settings, is open to a logged-in computer (owner, 2026-12-29). Opening a folder is a window on the PC's own screen;
# the access code is what protects the app, so only the PC may set or clear it.
LOCAL_ONLY = {("GET", "/api/open-folder"), ("POST", "/api/access-code")}
# Settings another computer may not CHANGE (the PC may): where files go and who can connect. A laptop can still save the
# rest of the Settings page; these fields must arrive unchanged. name -> value when the key is absent from config.yaml.
REMOTE_LOCKED_SETTINGS = {"data_dir": None, "report_dir": None, "network_access_enabled": True}
COOKIE = "pr_auth"
COOKIE_DAYS = 30
ITERATIONS = 200_000
MIN_CODE_LENGTH = 6
FAIL_LIMIT = 5
LOCK_SECONDS = 60


def access_file(cfg: dict) -> Path:
    return Path(cfg["data_dir"]) / "access.json"


def _read(cfg: dict) -> dict:
    try:
        return json.loads(access_file(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(cfg: dict, data: dict) -> None:
    p = access_file(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data), encoding="utf-8")


def hash_code(code: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), salt, ITERATIONS)
    return f"pbkdf2${ITERATIONS}${salt.hex()}${h.hex()}"


def verify_code(code: str, stored: str) -> bool:
    try:
        _, iters, salt, want = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(got.hex(), want)
    except Exception:
        return False


def code_is_set(cfg: dict) -> bool:
    return bool(_read(cfg).get("hash"))


def set_code(cfg: dict, code: str) -> None:
    code = (code or "").strip()
    if len(code) < MIN_CODE_LENGTH:
        raise ValueError(f"The access code must be at least {MIN_CODE_LENGTH} characters.")
    data = _read(cfg)
    data["hash"] = hash_code(code)
    data.setdefault("secret", secrets.token_hex(32))
    _write(cfg, data)


def clear_code(cfg: dict) -> None:
    data = _read(cfg)
    data.pop("hash", None)
    _write(cfg, data)


def token_for(cfg: dict) -> str | None:
    """The value a logged-in browser carries; None when no code is set."""
    data = _read(cfg)
    if not data.get("hash") or not data.get("secret"):
        return None
    return hmac.new(bytes.fromhex(data["secret"]), data["hash"].encode(), hashlib.sha256).hexdigest()


def check_login(cfg: dict, code: str) -> bool:
    data = _read(cfg)
    return bool(data.get("hash")) and verify_code(code or "", data["hash"])


class Throttle:
    """Per-address failed-login slowing. After FAIL_LIMIT failures the address is locked for LOCK_SECONDS."""

    def __init__(self, now=time.monotonic):
        self._now = now
        self._fails: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}

    def locked(self, addr: str) -> float:
        until = self._locked.get(addr, 0.0)
        left = until - self._now()
        if left <= 0:
            self._locked.pop(addr, None)
            return 0.0
        return left

    def failed(self, addr: str) -> None:
        t = self._now()
        recent = [x for x in self._fails.get(addr, []) if t - x < 600] + [t]
        self._fails[addr] = recent
        if len(recent) >= FAIL_LIMIT:
            self._locked[addr] = t + LOCK_SECONDS
            self._fails[addr] = []

    def ok(self, addr: str) -> None:
        self._fails.pop(addr, None)


def is_local_addr(addr: str | None) -> bool:
    return addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def is_private_addr(addr: str | None) -> bool:
    try:
        ip = ipaddress.ip_address((addr or "").split("%")[0])
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback


def host_only(host_header: str | None) -> str:
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return h.split("]")[0] + "]"
    return h.split(":")[0]


def decide(method: str, path: str, addr: str | None, host_header: str | None, origin: str | None,
           network_enabled: bool, code_set: bool, authed: bool) -> tuple[str, int, str]:
    """-> (action, status, message). action: 'allow' | 'login' | 'deny'."""
    # a page on another site must not be able to make this browser act on the server
    if origin and method not in ("GET", "HEAD", "OPTIONS"):
        o = origin.split("://", 1)[-1].lower()
        if o != (host_header or "").lower():
            return "deny", 403, "Cross-site request refused."
    if is_local_addr(addr):
        if host_only(host_header) not in LOCAL_HOSTS:
            return "deny", 403, "Use http://127.0.0.1:5151 on this PC."
        return "allow", 200, ""
    if not network_enabled:
        return "deny", 403, "Network access is turned off on the PC (Settings)."
    if not is_private_addr(addr):
        return "deny", 403, "Only computers on the home network may connect."
    if not code_set:
        return "deny", 403, "An access code has not been set. Set one in Settings on the PC, then reload this page."
    if (method, path) in LOCAL_ONLY:
        return "deny", 403, "This action can only be done on the PC itself."
    if authed:
        return "allow", 200, ""
    if (method, path) == ("POST", "/api/login"):
        return "allow", 200, ""
    return "login", 401, "Enter the access code."


LOGIN_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pattern Research</title>
<style>body{font-family:system-ui,sans-serif;max-width:22em;margin:5em auto;padding:0 1em}
input,button{font-size:1em;padding:.5em;margin:.3em 0;width:100%;box-sizing:border-box}#m{color:#b00}</style>
<h2>Pattern Research</h2><p>Enter the access code set on the PC.</p>
<input id="c" type="password" autofocus autocomplete="current-password"><button id="b">Open</button><div id="m"></div>
<script>
async function go(){const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({code:document.getElementById('c').value})});
if(r.ok){location.reload()}else{const j=await r.json().catch(()=>({}));document.getElementById('m').textContent=j.error||'Wrong code.'}}
document.getElementById('b').onclick=go;document.getElementById('c').onkeydown=e=>{if(e.key==='Enter')go()};
</script>"""
