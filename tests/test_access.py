import sys
import pytest
sys.path.insert(0, "scripts")
from patternlab import access as ac

LAN = "192.168.1.50"


def d(method="GET", path="/api/watchlist", addr=LAN, host="192.168.1.10:5151", origin=None, net=True, code=True, authed=False):
    return ac.decide(method, path, addr, host, origin, net, code, authed)[0:2]


def test_code_hash_verifies_and_is_salted():
    h1, h2 = ac.hash_code("secret1"), ac.hash_code("secret1")
    assert h1 != h2 and ac.verify_code("secret1", h1) and not ac.verify_code("secret2", h1)
    assert not ac.verify_code("x", "garbage")


def test_pc_itself_needs_no_code_but_only_local_host_names():
    assert d(addr="127.0.0.1", host="127.0.0.1:5151", code=False) == ("allow", 200)
    assert d(addr="127.0.0.1", host="localhost:5151") == ("allow", 200)
    assert d(addr="127.0.0.1", host="evil.example.com:5151")[0] == "deny"          # look-alike name pointed at 127.0.0.1


def test_other_computers_need_network_on_private_address_code_set_and_login():
    assert d(net=False)[0] == "deny"
    assert d(addr="8.8.8.8")[0] == "deny"
    assert d(code=False)[0] == "deny"
    assert d() == ("login", 401)
    assert d(authed=True) == ("allow", 200)
    assert d(addr="10.0.0.7", authed=True)[0] == "allow" and d(addr="172.16.4.4", authed=True)[0] == "allow"
    assert d(addr="172.32.0.1", authed=True)[0] == "deny"                           # not a private range


def test_login_post_allowed_without_cookie_but_not_when_no_code():
    assert d("POST", "/api/login") == ("allow", 200)
    assert d("POST", "/api/login", code=False)[0] == "deny"


def test_pc_only_routes_refuse_even_a_logged_in_laptop():
    for m, p in ac.LOCAL_ONLY:
        assert d(m, p, authed=True)[0] == "deny"
        assert d(m, p, addr="127.0.0.1", host="127.0.0.1:5151")[0] == "allow"


def test_cross_site_post_refused():
    assert d("POST", "/api/trade-log/trades", addr="127.0.0.1", host="127.0.0.1:5151", origin="http://evil.com")[0] == "deny"
    assert d("POST", "/api/trade-log/trades", addr="127.0.0.1", host="127.0.0.1:5151", origin="http://127.0.0.1:5151")[0] == "allow"
    assert d("GET", "/api/watchlist", addr="127.0.0.1", host="127.0.0.1:5151", origin="http://evil.com")[0] == "allow"


def test_throttle_locks_after_five_failures_then_releases():
    t = [0.0]
    th = ac.Throttle(now=lambda: t[0])
    for _ in range(4):
        th.failed("a")
    assert th.locked("a") == 0
    th.failed("a")
    assert th.locked("a") > 0 and th.locked("b") == 0
    t[0] = 61
    assert th.locked("a") == 0


# ---- through the real server -------------------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PATTERNLAB_HOME", str(tmp_path))
    import gui_server as g
    monkeypatch.setattr(g, "_access_ctx", lambda: ({"network_access_enabled": True}, {"data_dir": str(tmp_path)}))
    monkeypatch.setattr(g, "_throttle", ac.Throttle())
    return g.app.test_client(), tmp_path


def lan(c, method, path, **kw):
    kw.setdefault("headers", {})["Host"] = "192.168.1.10:5151"
    return getattr(c, method)(path, environ_overrides={"REMOTE_ADDR": LAN}, **kw)


def test_laptop_flow_refused_then_code_then_login_then_pc_only_still_refused(client):
    c, tmp = client
    r = lan(c, "get", "/api/ping")
    assert r.status_code == 403 and "access code" in r.get_json()["error"]       # no code yet
    assert c.post("/api/access-code", json={"code": "abc"}, headers={"Host": "127.0.0.1:5151"}).status_code == 400
    assert c.post("/api/access-code", json={"code": "hunter22"}, headers={"Host": "127.0.0.1:5151"}).get_json()["status"] == "set"
    assert "hunter22" not in (tmp / "access.json").read_text()                   # stored hashed
    r = lan(c, "get", "/")
    assert r.status_code == 401 and b"access code" in r.data
    assert lan(c, "get", "/api/ping").status_code == 401
    assert lan(c, "post", "/api/login", json={"code": "wrong"}).status_code == 401
    r = lan(c, "post", "/api/login", json={"code": "hunter22"})
    assert r.status_code == 200 and "pr_auth=" in r.headers["Set-Cookie"] and "HttpOnly" in r.headers["Set-Cookie"]
    assert lan(c, "get", "/api/ping").get_json()["app"] == "pattern-research"      # the cookie is kept by the client
    assert lan(c, "get", "/api/open-folder?which=data_dir").status_code == 403       # PC-only even when logged in
    assert lan(c, "post", "/api/access-code", json={"code": "newnewnew"}).status_code == 403


def test_changing_the_code_logs_the_laptop_out_and_five_wrong_codes_lock(client):
    c, tmp = client
    pc = {"Host": "127.0.0.1:5151"}
    c.post("/api/access-code", json={"code": "firstcode"}, headers=pc)
    lan(c, "post", "/api/login", json={"code": "firstcode"})
    assert lan(c, "get", "/api/ping").status_code == 200
    c.post("/api/access-code", json={"code": "secondcode"}, headers=pc)
    assert lan(c, "get", "/api/ping").status_code == 401
    for _ in range(5):
        lan(c, "post", "/api/login", json={"code": "nope"})
    assert lan(c, "post", "/api/login", json={"code": "secondcode"}).status_code == 429


def test_removing_the_code_refuses_other_computers_again(client):
    c, _ = client
    pc = {"Host": "127.0.0.1:5151"}
    c.post("/api/access-code", json={"code": "firstcode"}, headers=pc)
    c.post("/api/access-code", json={"code": ""}, headers=pc)
    assert lan(c, "get", "/api/ping").status_code == 403
    assert c.get("/api/ping", headers=pc).status_code == 200


def test_missing_config_does_not_lock_the_pc_out(tmp_path, monkeypatch):
    monkeypatch.setenv("PATTERNLAB_HOME", str(tmp_path))
    import gui_server as g
    ctx = g._access_ctx()
    assert ctx[1]["data_dir"].endswith("data") and isinstance(ctx[0], dict)
    assert g.app.test_client().get("/api/ping", headers={"Host": "127.0.0.1:5151"}).status_code == 200


def test_serve_host_follows_the_setting(monkeypatch):
    import serve
    monkeypatch.setattr("patternlab.config.read_raw_config", lambda *a, **k: {"network_access_enabled": False})
    assert serve.configured_host() == "127.0.0.1"
    monkeypatch.setattr("patternlab.config.read_raw_config", lambda *a, **k: {})
    assert serve.configured_host() == "0.0.0.0"


def test_market_insights_uses_the_resolved_data_folder_not_the_working_folder(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(open("config.yaml", encoding="utf-8").read(), encoding="utf-8")
    elsewhere = tmp_path / "program_folder"
    elsewhere.mkdir()
    monkeypatch.setenv("PATTERNLAB_HOME", str(home))
    monkeypatch.chdir(elsewhere)                              # the service starts in the program's own folder
    import gui_server as g
    seen = {}
    monkeypatch.setattr(g, "compute_market_insights", lambda cfg: seen.update(cfg=cfg) or {})
    r = g.app.test_client().get("/api/dashboard/market-insights", headers={"Host": "127.0.0.1:5151"})
    assert r.status_code == 200
    from pathlib import Path
    assert Path(seen["cfg"]["data_dir"]).is_absolute() and str(Path(seen["cfg"]["data_dir"])).startswith(str(home))
    assert not (elsewhere / "data").exists()


def _logged_in_laptop(c):
    pc = {"Host": "127.0.0.1:5151"}
    c.post("/api/access-code", json={"code": "hunter22"}, headers=pc)
    lan(c, "post", "/api/login", json={"code": "hunter22"})


def test_a_logged_in_laptop_can_start_clear_and_remove_jobs(client, monkeypatch):
    c, _ = client
    import gui_server as g
    calls = []
    monkeypatch.setattr(g, "start_job", lambda job, idx: calls.append((job, idx)) or (True, "started"))
    monkeypatch.setattr(g, "clear_results", lambda: calls.append("clear"))
    monkeypatch.setattr(g, "remove_queued", lambda pos: calls.append(("rm", pos)) or True)
    c.post("/api/access-code", json={"code": "hunter22"}, headers={"Host": "127.0.0.1:5151"})
    assert lan(c, "post", "/api/jobs/start", json={"job": "full_rediscovery", "indices": ["sp500"]}).status_code == 401   # not logged in
    lan(c, "post", "/api/login", json={"code": "hunter22"})
    assert lan(c, "post", "/api/jobs/start", json={"job": "full_rediscovery", "indices": ["sp500"]}).status_code == 200
    assert lan(c, "post", "/api/jobs/results/clear").status_code == 200
    assert lan(c, "post", "/api/jobs/queue/remove", json={"position": 0}).status_code == 200
    assert calls == [("full_rediscovery", ["sp500"]), "clear", ("rm", 0)]


def test_a_laptop_can_save_settings_but_not_the_folders_or_network_access(client, monkeypatch):
    c, _ = client
    import gui_server as g
    saved = []
    current = {"data_dir": "data", "report_dir": "reports", "horizon": 5}          # network_access_enabled absent = on
    monkeypatch.setattr(g, "read_raw_config", lambda *a, **k: dict(current))
    monkeypatch.setattr(g, "save_config", lambda cfg, *a, **k: saved.append(dict(cfg)))
    _logged_in_laptop(c)
    ok = {"data_dir": "data", "report_dir": "reports", "network_access_enabled": True, "horizon": 10}
    assert lan(c, "post", "/api/config", json=ok).status_code == 200 and saved[-1]["horizon"] == 10
    for bad in ({"data_dir": "D:\\elsewhere"}, {"report_dir": "x"}, {"network_access_enabled": False}):
        r = lan(c, "post", "/api/config", json={**ok, **bad})
        assert r.status_code == 403 and "only be changed on the PC" in r.get_json()["error"]
    assert len(saved) == 1
    pc = c.post("/api/config", json={**ok, "network_access_enabled": False}, headers={"Host": "127.0.0.1:5151"})
    assert pc.status_code == 200 and saved[-1]["network_access_enabled"] is False        # the PC may
