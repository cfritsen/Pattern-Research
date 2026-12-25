import socket
import sys
import time
sys.path.insert(0, "scripts")
import viewer_tray as vt


class Win:
    def __init__(self): self.calls = []
    def hide(self): self.calls.append("hide")
    def show(self): self.calls.append("show")
    def destroy(self): self.calls.append("destroy")


class FakeIcon:
    def __init__(self, name, image, title, menu): self.stopped = False; self.menu = menu; self.title = title
    def run_detached(self): self.running = True
    def stop(self): self.stopped = True


class FakePystray:
    Icon = FakeIcon
    class Menu:
        def __init__(self, *items): self.items = items
    class MenuItem:
        def __init__(self, text, action, default=False): self.text, self.action, self.default = text, action, default


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def test_close_hides_to_tray_only_when_the_tray_is_running():
    w = Win(); c = vt.ViewerController(w)
    assert c.on_closing() is None and w.calls == []          # no tray: the close goes through
    c.tray_active = True
    assert c.on_closing() is False and w.calls == ["hide"]    # tray running: cancelled and hidden


def test_quit_allows_the_close_stops_the_icon_and_destroys_the_window():
    w = Win(); c = vt.ViewerController(w); c.tray_active = True; c.icon = FakeIcon("a", None, "t", None)
    c.quit()
    assert c.icon.stopped and w.calls == ["destroy"]
    assert c.on_closing() is None                              # the close triggered by destroy is not cancelled


def test_show_shows_the_window():
    w = Win(); vt.ViewerController(w).show()
    assert w.calls == ["show"]


def test_start_tray_builds_menu_and_marks_active():
    w = Win(); c = vt.ViewerController(w)
    assert vt.start_tray(c, FakePystray) is True and c.tray_active and c.icon.running
    items = c.icon.menu.items
    assert items[0].default and items[0].text == "Open Pattern Research"
    assert "stops background updates" in items[1].text
    items[0].action(); items[1].action()
    assert w.calls == ["show", "destroy"]


def test_quit_stops_the_service_when_a_separate_one_is_running():
    w = Win(); stopped = []
    c = vt.ViewerController(w, stop_service=lambda: stopped.append(1), update_running=lambda: False)
    c.quit()
    assert stopped == [1] and w.calls == ["destroy"]


def test_quit_during_an_update_asks_and_can_be_cancelled():
    w = Win(); stopped = []; asked = []
    c = vt.ViewerController(w, stop_service=lambda: stopped.append(1), update_running=lambda: True,
                            confirm=lambda t, m: asked.append(m) or False)
    c.quit()
    assert asked and stopped == [] and w.calls == [] and not c.quitting          # cancelled: nothing happened
    c2 = vt.ViewerController(w, stop_service=lambda: stopped.append(1), update_running=lambda: True, confirm=lambda t, m: True)
    c2.quit()
    assert stopped == [1] and w.calls == ["destroy"]


def test_quit_with_a_self_hosted_server_does_not_touch_any_service():
    w = Win(); stopped = []
    c = vt.ViewerController(w, hosting_server=True, stop_service=lambda: stopped.append(1))
    c.quit()
    assert stopped == [] and w.calls == ["destroy"]


def test_a_failing_service_stop_still_quits_the_viewer():
    w = Win()
    def boom(): raise OSError("access denied")
    c = vt.ViewerController(w, stop_service=boom)
    c.quit()
    assert w.calls == ["destroy"]


def test_tray_failure_leaves_close_to_work_normally():
    class Broken(FakePystray):
        class Icon(FakeIcon):
            def run_detached(self): raise RuntimeError("no notification area")
    w = Win(); c = vt.ViewerController(w)
    assert vt.start_tray(c, Broken) is False and not c.tray_active
    assert c.on_closing() is None and w.calls == []
    assert vt.start_tray(c, None) in (True, False)             # missing library path must not raise


def test_icon_image_is_made():
    img = vt.make_icon_image()
    assert img.size == (64, 64)


def test_second_viewer_is_refused_and_asks_the_first_to_show():
    port = free_port(); shown = []
    s = vt.become_primary(lambda: shown.append(1), port)
    assert s is not None
    assert vt.become_primary(lambda: None, port) is None       # a second viewer cannot take the lock
    assert vt.ask_primary_to_show(port) is True
    for _ in range(50):
        if shown: break
        time.sleep(0.05)
    assert shown == [1]
    s.close()


def test_ask_show_with_no_viewer_returns_false():
    assert vt.ask_primary_to_show(free_port()) is False


def test_login_launch_never_self_hosts_when_the_service_is_installed():
    import run_app
    assert run_app.should_host(True, False, True) is False        # asks the service to start instead
    assert run_app.should_host(True, False, False) is True        # no service installed: host as before
    assert run_app.should_host(True, True, True) is False         # a server is already answering
    assert run_app.should_host(False, False, True) is True        # normal launch: last resort after trying the service
    assert run_app.should_host(False, True, False) is False
