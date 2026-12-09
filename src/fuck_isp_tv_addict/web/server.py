from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..stats import StatsStore

WEB_DIR = Path(__file__).resolve().parent


def create_app(cfg: dict[str, Any], stats: StatsStore) -> FastAPI:
    app = FastAPI(
        title="fuck-isp-tv-addict",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=WEB_DIR / "templates")

    @app.get("/")
    async def index(request: Request):
        refresh_interval = min(int(cfg.get("check_interval_seconds", 15)), 5)
        return templates.TemplateResponse(
            request,
            "index.html",
            {"refresh_interval": refresh_interval},
        )

    @app.get("/api/stats")
    async def api_stats():
        return stats.snapshot()

    return app
