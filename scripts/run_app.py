import os
import sys
import threading
import webview
from gui_server import app

from patternlab import runtime

HOST, PORT = "127.0.0.1", runtime.server_port()     # 5151; 5160 in development mode


def start_server():
    from patternlab import scheduler
    if runtime.scheduler_allowed():
        scheduler.start_background()           # the daily price update; runs for as long as this program does
    # use_reloader=False is already required here -- the reloader spawns a
    # second process, which would break both the in-memory job-runner state
    # (jobs.py) and this single-process launch model entirely.
    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)


def should_host(start_hidden: bool, server_up: bool, service_installed: bool) -> bool:
    """Should this window run its own server? Never when one is already answering. A login (--tray) launch never does
    while the service is installed: it asks the service to start instead (owner, 2026-12-24), because a self-hosted
    server would take the port and keep the service from starting. A normal launch hosts only as a last resort
    (it already tried to start the service)."""
    if server_up:
        return False
    if start_hidden:
        return not service_installed
    return True


def _load_when_up(window) -> None:
    """The login launch has no server yet: start the service, then load the page once it answers."""
    import service_control
    from serve import server_running
    if service_control.ensure_running(lambda: server_running(HOST, PORT), wait=300.0):
        try:
            window.load_url(f"http://{HOST}:{PORT}")
        except Exception:
            pass


def _update_running() -> bool:
    """Is a price update or other job running on the server right now?"""
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://{HOST}:{PORT}/api/jobs/status", timeout=3) as r:
            j = json.loads(r.read().decode())
        return bool(j.get("active") or j.get("queue"))
    except Exception:
        return False


def _confirm(title: str, text: str) -> bool:
    """A Yes/No box (Windows). Anywhere else, or on failure, answer Yes."""
    try:
        import ctypes
        return ctypes.windll.user32.MessageBoxW(0, text, title, 0x00000004 | 0x00000020 | 0x00000100) == 6   # Yes/No, question, default No
    except Exception:
        return True


def main():
    # If the background server is already running, this window is only a viewer of it. Otherwise (development, or the
    # service is not installed) the window hosts its own server, as before, and the daily update runs only while it is open.
    import viewer_tray
    from serve import server_running
    runtime.refuse_installed_data()
    holder = {}
    # One viewer at a time: a second launch asks the first to show its window and exits.
    lock = viewer_tray.become_primary(lambda: holder["ctrl"].show() if "ctrl" in holder else None)
    if lock is None:
        viewer_tray.ask_primary_to_show()
        return
    import service_control
    start_hidden = "--tray" in sys.argv          # the startup shortcut: sit in the tray, no window until asked
    if not start_hidden:
        # opened normally: make sure the background service is running (start it if it was stopped, e.g. by Quit)
        service_control.ensure_running(lambda: server_running(HOST, PORT))
    hosting = should_host(start_hidden, server_running(HOST, PORT), service_control.installed())
    if hosting:
        server_thread = threading.Thread(target=start_server, daemon=True)
        server_thread.start()

    window = webview.create_window("Pattern Research", f"http://{HOST}:{PORT}", width=1800, height=900, hidden=start_hidden)
    ctrl = viewer_tray.ViewerController(window, hosting_server=hosting, stop_service=service_control.stop,
                                        update_running=_update_running, confirm=_confirm)
    holder["ctrl"] = ctrl
    window.events.closing += ctrl.on_closing

    def after_start():
        # the tray starts once the window system is running; if it cannot, a hidden window is shown instead
        if not viewer_tray.start_tray(ctrl) and start_hidden:
            ctrl.show()
        if not hosting and not server_running(HOST, PORT):
            threading.Thread(target=_load_when_up, args=(window,), daemon=True, name="start-service").start()

    # Debug (right-click Inspect) is OFF unless PATTERNLAB_DEBUG=1 is set, for development only.
    webview.start(after_start, debug=os.environ.get("PATTERNLAB_DEBUG") == "1")


if __name__ == "__main__":
    main()
