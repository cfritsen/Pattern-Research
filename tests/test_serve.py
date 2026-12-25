import socket
import sys
import threading
import time
import pytest

sys.path.insert(0, "scripts")


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def test_ping_identifies_the_app():
    import gui_server
    j = gui_server.app.test_client().get("/api/ping").get_json()
    assert j["app"] == "pattern-research" and isinstance(j["pid"], int)


def test_server_running_false_when_nothing_listens():
    import serve
    assert serve.server_running("127.0.0.1", free_port()) is False


def test_server_runs_answers_and_refuses_a_second_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("PATTERNLAB_HOME", str(tmp_path))
    import serve
    from patternlab import scheduler
    monkeypatch.setattr(scheduler, "start_background", lambda *a, **k: None)   # no real scheduler thread in tests
    port = free_port()
    t = threading.Thread(target=serve.serve, args=("127.0.0.1", port), daemon=True)
    t.start()
    for _ in range(50):
        if serve.server_running("127.0.0.1", port):
            break
        time.sleep(0.1)
    assert serve.server_running("127.0.0.1", port)
    assert serve.serve("127.0.0.1", port) == 1                 # second copy refuses
    assert (tmp_path / "data" / "logs" / "server.log").exists()


def test_a_foreign_program_on_the_port_is_not_mistaken_for_the_server():
    import http.server
    import serve
    port = free_port()
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"app": "other"}')
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert serve.server_running("127.0.0.1", port) is False
    finally:
        srv.shutdown()
