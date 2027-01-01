"""Headless server: the web app and the daily scheduler with no window. This is the part that keeps running when
the window is closed, and the part the Windows service will run (owner, 2026-12-21: two processes, the server and
the per-user tray/viewer).

  <program> --serve [--port N] [--host H]

Listens on all network adapters when "Network access" is on in Settings (the default), else on 127.0.0.1 only; other
computers also need the access code (patternlab/access.py). Refuses to start a second copy (the port
is taken) and says so. Logs to data/logs/server.log (no console exists when it runs as a service)."""
import logging
import logging.handlers
import sys
from pathlib import Path

from patternlab import runtime

HOST, PORT = "127.0.0.1", runtime.server_port()     # 5151; 5160 in development mode (patternlab/runtime.py)
APP_ID = "pattern-research"


def server_running(host: str = HOST, port: int = PORT, timeout: float = 1.0) -> bool:
    """True if a Pattern Research server answers on host:port (any other program on that port does not count)."""
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/ping", timeout=timeout) as r:
            return json.loads(r.read().decode()).get("app") == APP_ID
    except Exception:
        return False


def _log_to_file() -> None:
    from patternlab.paths import app_home
    path = Path(app_home()) / "data" / "logs" / "server.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(h)


def serve(host: str = HOST, port: int = PORT) -> int:
    from waitress import create_server
    from gui_server import app
    from patternlab import scheduler
    _log_to_file()
    log = logging.getLogger("serve")
    if server_running(host, port):
        print(f"Pattern Research is already running on {host}:{port}; not starting a second copy.")
        return 1
    try:
        server = create_server(app, host=host, port=port, threads=8)
    except OSError as e:
        log.error("cannot listen on %s:%s: %r", host, port, e)
        print(f"Cannot listen on {host}:{port}: {e}")
        return 1
    if runtime.scheduler_allowed():
        scheduler.start_background()
    else:
        log.info("development mode: the scheduler is not started")
    log.info("server started on %s:%s%s", host, port, " (network access on)" if host != HOST else " (this PC only)")
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        log.info("server stopped")
    return 0


def configured_host() -> str:
    """0.0.0.0 (all network adapters) when network access is on in Settings, else this PC only."""
    if runtime.is_dev():
        return HOST                      # development: this PC only
    try:
        from patternlab.config import read_raw_config
        return "0.0.0.0" if read_raw_config().get("network_access_enabled", True) else HOST
    except Exception:
        return HOST


def main(argv: list[str]) -> int:
    runtime.refuse_installed_data()
    host, port = configured_host(), PORT
    if "--port" in argv:
        port = int(argv[argv.index("--port") + 1])
    if "--host" in argv:
        host = argv[argv.index("--host") + 1]
    return serve(host, port)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
