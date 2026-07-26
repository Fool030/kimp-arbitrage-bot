import asyncio

from kimp_bot.web import create_app


def test_dashboard_serves_modular_static_assets(tmp_path) -> None:
    app = create_app(tmp_path / "missing-settings.yaml")
    dashboard_route = next(route for route in app.routes if route.name == "dashboard")
    static_route = next(route for route in app.routes if route.name == "static")

    response = dashboard_route.endpoint()
    html = response.body.decode()

    assert response.headers["cache-control"] == "no-cache"
    assert (
        '<link rel="stylesheet" href="/static/dashboard.css?v=trade-log-v3">' in html
    )
    assert (
        '<script type="module" src="/static/dashboard.mjs?v=trade-log-v3"></script>'
        in html
    )
    assert "<style>" not in html
    assert "<script>" not in html
    assert "Market detail" not in html
    assert 'data-view="markets"' not in html
    assert 'data-view-panel="markets"' not in html
    for asset in (
        "dashboard.css",
        "api.mjs",
        "performance-model.mjs",
        "render.mjs",
        "dashboard.mjs",
    ):
        path, stat_result = static_route.app.lookup_path(asset)
        assert path.endswith(asset)
        assert stat_result is not None

    static_response = asyncio.run(
        static_route.app.get_response(
            "dashboard.css", {"headers": [], "method": "GET"}
        )
    )
    assert static_response.headers["cache-control"] == "no-cache"

    dashboard_module = (static_route.app.directory / "dashboard.mjs").read_text()
    render_module = (static_route.app.directory / "render.mjs").read_text()
    assert "'./api.mjs?v=trade-log-v3'" in dashboard_module
    assert "'./render.mjs?v=trade-log-v3'" in dashboard_module
    assert "'./performance-model.mjs?v=trade-log-v3'" in render_module
