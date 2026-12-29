import asyncio
import re

from kimp_bot.web import STATIC_DIR, create_app


def test_dashboard_serves_modular_static_assets(tmp_path) -> None:
    app = create_app(tmp_path / "missing-settings.yaml")
    dashboard_route = next(route for route in app.routes if route.name == "dashboard")
    static_route = next(route for route in app.routes if route.name == "static")

    response = dashboard_route.endpoint()
    html = response.body.decode()

    assert response.headers["cache-control"] == "no-cache"
    assert '<link rel="stylesheet" href="/static/dashboard.css?v=console-v3">' in html
    assert '<script type="module" src="/static/dashboard.mjs?v=console-v3"></script>' in html
    assert "<style>" not in html
    assert "<script>" not in html
    assert "Market detail" not in html
    assert 'data-view="markets"' not in html
    assert 'data-view-panel="markets"' not in html
    for asset in (
        "dashboard.css",
        "theme.js",
        "api.mjs",
        "format.mjs",
        "overview.mjs",
        "performance-model.mjs",
        "premium-model.mjs",
        "render.mjs",
        "dashboard.mjs",
    ):
        path, stat_result = static_route.app.lookup_path(asset)
        assert path.endswith(asset)
        assert stat_result is not None

    static_response = asyncio.run(
        static_route.app.get_response("dashboard.css", {"headers": [], "method": "GET"})
    )
    assert static_response.headers["cache-control"] == "no-cache"

    dashboard_module = (static_route.app.directory / "dashboard.mjs").read_text()
    render_module = (static_route.app.directory / "render.mjs").read_text()
    assert "'./api.mjs?v=console-v3'" in dashboard_module
    assert "'./render.mjs?v=console-v3'" in dashboard_module
    assert "'./performance-model.mjs?v=console-v3'" in render_module
    assert "'./overview.mjs?v=console-v3'" in render_module


def test_every_element_the_scripts_look_up_exists_once_in_the_page() -> None:
    html = (STATIC_DIR / "index.html").read_text()
    page_ids = re.findall(r'\bid="([^"]+)"', html)
    looked_up = {
        name
        for module in STATIC_DIR.glob("*.mjs")
        for name in re.findall(r"(?:\$|\bset|\btone|setMeter)\('(\w+)'", module.read_text())
    }

    assert len(page_ids) == len(set(page_ids))
    assert looked_up
    assert looked_up <= set(page_ids)


def test_premium_history_endpoint_returns_an_empty_window_before_the_first_poll(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    app = create_app(tmp_path / "missing-settings.yaml")
    route = next(route for route in app.routes if route.name == "premium_history")

    assert route.path == "/api/premium/history"
    assert route.endpoint() == {"symbol": "XRP", "window_hours": 24, "points": []}


def test_dark_is_the_default_theme_and_both_themes_define_every_colour() -> None:
    html = (STATIC_DIR / "index.html").read_text()
    css = (STATIC_DIR / "dashboard.css").read_text()
    themes = re.findall(r"^:root([^{]*)\{(.*?)^\}", css, re.MULTILINE | re.DOTALL)
    tokens = [set(re.findall(r"(--[\w-]+): #", block)) for _, block in themes]
    rules = css.split("* { box-sizing", 1)[1]

    assert '<html lang="en" data-theme="dark">' in html
    assert '<script src="/static/theme.js?v=console-v3"></script>' in html
    assert [selector.strip() for selector, _ in themes] == ["", '[data-theme="light"]']
    assert "color-scheme: dark" in themes[0][1]
    assert tokens[0] == tokens[1]
    assert not re.search(r"#[0-9A-Fa-f]{3,8}\b", rules)
    assert not re.search(r"#[0-9A-Fa-f]{6}\b", (STATIC_DIR / "render.mjs").read_text())
