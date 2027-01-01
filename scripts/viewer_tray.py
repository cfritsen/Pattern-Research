"""Tray icon and close-to-tray for the viewer window (step 5, piece 2).

Rules (owner, 2026-12-21): closing the window hides it to the system tray instead of exiting; the tray icon opens
it again or quits; a second launch of the program shows the existing window instead of opening another.

Safety: the window is only hidden when a tray icon is really running. If the tray cannot start (library missing,
no notification area), closing the window closes it normally, so it can never disappear with no way back."""
from __future__ import annotations
import socket
import threading

from patternlab import runtime

LOCK_PORT = runtime.lock_port()   # 5152 (5161 in development mode); localhost only; holding it is what makes this the one viewer


class ViewerController:
    """The window's behaviour, kept apart from the GUI libraries so it can be tested with fake objects."""

    def __init__(self, window, hosting_server: bool = False, stop_service=None, update_running=None, confirm=None):
        self.window = window
        self.hosting_server = hosting_server      # True when this window also runs the server (no separate service)
        self._stop_service = stop_service         # () -> bool; stops the background service (None: nothing to stop)
        self._update_running = update_running     # () -> bool; is a price update or other job running right now
        self._confirm = confirm                   # (title, text) -> bool; asks the user
        self.tray_active = False
        self.quitting = False
        self.icon = None

    def on_closing(self):
        """pywebview 'closing' handler: returning False cancels the close."""
        if self.quitting or not self.tray_active:
            return None
        self.window.hide()
        return False

    def show(self) -> None:
        self.window.show()

    def quit(self) -> None:
        # Quit also stops the background service (owner, 2026-12-24). A running update would be cut off, so ask first.
        if self._stop_service is not None and not self.hosting_server:
            try:
                running = bool(self._update_running and self._update_running())
            except Exception:
                running = False
            if running and self._confirm is not None and not self._confirm(
                    "Pattern Research", "An update is running. Quitting stops it (it is picked up again the next time the "
                    "program starts). Quit anyway?"):
                return
            try:
                self._stop_service()
            except Exception:
                pass
        self.quitting = True
        try:
            if self.icon is not None:
                self.icon.stop()
        finally:
            self.window.destroy()


def make_icon_image(size: int = 64):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, size - 3, size - 3), radius=size // 6, fill=(31, 78, 121, 255))
    bars = [(0.20, 0.55), (0.42, 0.35), (0.64, 0.45)]          # three bars: a plain chart mark
    for i, (x, top) in enumerate(bars):
        x0 = int(size * x)
        d.rectangle((x0, int(size * top), x0 + int(size * 0.14), int(size * 0.80)), fill=(255, 255, 255, 255))
    return img


def start_tray(ctrl: ViewerController, pystray_module=None) -> bool:
    """Start the tray icon (detached thread). Returns True if it is running."""
    try:
        pystray = pystray_module or __import__("pystray")
        image = make_icon_image()
    except Exception:
        return False
    quit_label = "Quit (also stops background updates)"
    menu = pystray.Menu(pystray.MenuItem("Open Pattern Research", lambda icon=None, item=None: ctrl.show(), default=True),
                        pystray.MenuItem(quit_label, lambda icon=None, item=None: ctrl.quit()))
    try:
        ctrl.icon = pystray.Icon("pattern-research", image, "Pattern Research", menu)
        ctrl.icon.run_detached()
    except Exception:
        ctrl.icon = None
        return False
    ctrl.tray_active = True
    return True


# ---- one viewer at a time ----------------------------------------------------------------------------------------
def become_primary(on_show, port: int = LOCK_PORT):
    """Take the one-viewer lock. Returns the listening socket (keep a reference), or None if another viewer holds it.
    A later launch that connects and sends 'show' makes this one call on_show()."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        s.close()
        return None
    s.listen(4)

    def loop():
        while True:
            try:
                conn, _ = s.accept()
            except OSError:
                return
            try:
                conn.settimeout(1.0)
                if conn.recv(16).strip() == b"show":
                    on_show()
            except Exception:
                pass
            finally:
                conn.close()

    threading.Thread(target=loop, daemon=True, name="viewer-lock").start()
    return s


def ask_primary_to_show(port: int = LOCK_PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as c:
            c.sendall(b"show")
        return True
    except OSError:
        return False
