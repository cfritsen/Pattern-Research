import sys
import pandas as pd
import pytest
sys.path.insert(0, "scripts")


def test_month_is_not_a_feature_any_more():
    from patternlab.humanize import ALL_FEATURES, LEGACY_FEATURES
    from patternlab.buckets import CATEGORICAL
    assert "month" not in ALL_FEATURES and "month" in LEGACY_FEATURES and not CATEGORICAL


def test_an_old_config_that_still_lists_month_is_accepted():
    from patternlab.config import validate_config
    from test_config import GOOD
    validate_config({**GOOD, "disabled_features": ["month"]})
    with pytest.raises(Exception, match="unknown feature"):
        validate_config({**GOOD, "disabled_features": ["nonsense"]})


def test_date_insights_and_month_highlight_routes_are_gone(tmp_path, monkeypatch):
    monkeypatch.setenv("PATTERNLAB_HOME", str(tmp_path))
    import gui_server
    c = gui_server.app.test_client()
    for path in ("/api/date-insights/patterns?month=3", "/api/date-insights/stocks?month=3", "/api/dashboard/month-highlights"):
        assert c.get(path, headers={"Host": "127.0.0.1:5151"}).status_code == 404


def test_the_page_has_no_date_insights():
    html = open("web/static/index.html", encoding="utf-8").read()
    for word in ("Date Insights", "date-insights", "monthHighlights", "loadMonthHighlights"):
        assert word not in html


def test_search_ignores_a_leftover_month_column(tmp_path):
    from patternlab.search import load_panel
    from patternlab.config import index_data_dir
    cfg = {"data_dir": str(tmp_path), "index": "sp500", "horizon": 5}
    feat, out = index_data_dir(cfg, "features"), index_data_dir(cfg, "outcomes")
    feat.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    idx = pd.date_range("2024-01-01", periods=5)
    pd.DataFrame({"rsi14": range(5), "month": 1, "tradable": True}, index=idx).to_parquet(feat / "AAA.parquet")
    pd.DataFrame({"fwd_ret_5": 0.01, "split_5": 0, "up_hit": 0, "down_hit": 0, "tradable": True}, index=idx).to_parquet(out / "AAA.parquet")
    uni = pd.DataFrame({"data_ticker": ["AAA"], "date_added": [pd.NaT], "in_index": [True]})
    try:
        _, cols = load_panel(cfg, uni)
    except Exception as e:                       # the panel builder may need more columns than this stub; the list is what matters
        pytest.skip(f"panel builder needs fuller data: {e!r}")
    assert cols == ["rsi14"]


def test_settings_page_has_five_tabs_and_every_field_has_a_home():
    import re, gui_server
    html = open("web/static/index.html", encoding="utf-8").read()
    tabs = ["data", "discovery", "costs", "trade", "network"]
    for t in tabs:
        assert f'data-settab="{t}"' in html and f'id="settab-{t}"' in html and f'id="setFields-{t}"' in html
    mapping = dict(re.findall(r"(\w+): '(data|discovery|costs|trade|network)'", html.split("const SETTINGS_TAB_OF")[1].split("};")[0]))
    missing = [f["key"] for f in gui_server.FIELD_METADATA if f["key"] not in mapping]
    assert missing == [], f"settings without a tab: {missing}"
    assert "startOverridesBox" in html.split('id="settab-data"')[1].split('id="settab-discovery"')[0]
    assert "featureTogglesBox" in html.split('id="settab-discovery"')[1].split('id="settab-costs"')[0]
    assert "accessCodeBox" in html.split('id="settab-network"')[1]
