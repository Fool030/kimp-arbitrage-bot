from kimp_bot.web import create_app


def test_dashboard_serves_modular_static_assets(tmp_path) -> None:
    app = create_app(tmp_path / "missing-settings.yaml")
    dashboard_route = next(route for route in app.routes if route.name == "dashboard")
    static_route = next(route for route in app.routes if route.name == "static")

    response = dashboard_route.endpoint()
    html = response.body.decode()

    assert '<link rel="stylesheet" href="/static/dashboard.css">' in html
    assert '<script type="module" src="/static/dashboard.mjs"></script>' in html
    assert "<style>" not in html
    assert "<script>" not in html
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
