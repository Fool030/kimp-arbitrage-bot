from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from kimp_bot.config import load_config
from kimp_bot.execution import ExecutionError
from kimp_bot.service import ServiceError, TradingService


STATIC_DIR = Path(__file__).resolve().parent / "static"


class NoCacheStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: dict[str, Any]):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(config_path: str | Path = "config/settings.yaml") -> FastAPI:
    service = TradingService(load_config(config_path), config_path=config_path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        service.start()
        try:
            yield
        finally:
            service.stop()

    app = FastAPI(title="Parallax — Market-Neutral Basis", lifespan=lifespan)
    app.state.trading_service = service
    app.mount("/static", NoCacheStaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> HTMLResponse:
        return HTMLResponse(
            (STATIC_DIR / "index.html").read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/api/state")
    def state() -> dict[str, Any]:
        return service.get_state()

    @app.get("/api/premium/history")
    def premium_history() -> dict[str, Any]:
        try:
            return service.get_premium_history()
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/trades/logs")
    def trade_logs(limit: int = 100) -> dict[str, Any]:
        try:
            logs = service.get_trade_logs(limit=min(limit, 500))
            return {"trades": logs}
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/performance")
    def performance(limit: int = 500) -> dict[str, Any]:
        try:
            return service.get_performance(limit=min(limit, 500))
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/refresh")
    def refresh() -> dict[str, Any]:
        try:
            service.refresh_once()
            return service.get_state()
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.patch("/api/settings")
    def update_settings(changes: dict[str, Any]) -> dict[str, Any]:
        try:
            service.update_settings(changes)
            return service.get_state()
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/control/arm")
    def arm(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            service.arm_session(str(payload.get("phrase", "")))
            return service.get_state()
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/control/arm-max")
    def arm_max(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            service.arm_max_session(str(payload.get("phrase", "")))
            return service.get_state()
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/control/disarm")
    def disarm() -> dict[str, Any]:
        service.disarm_session()
        return service.get_state()

    @app.post("/api/control/automation")
    def automation(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            service.set_automation(bool(payload.get("enabled", False)))
            return service.get_state()
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/trades/open")
    def open_trade() -> dict[str, Any]:
        try:
            service.open_managed_position()
            return service.get_state()
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/trades/close")
    def close_trade() -> dict[str, Any]:
        try:
            service.close_managed_position()
            return service.get_state()
        except Exception as exc:
            raise _http_error(exc) from exc

    return app


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (ServiceError, ExecutionError, ValueError)):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(
        status_code=502, detail="Exchange request failed; inspect the status panel"
    )


app = create_app()


def main() -> None:
    uvicorn.run("kimp_bot.web:app", host="127.0.0.1", port=8765, reload=False)
