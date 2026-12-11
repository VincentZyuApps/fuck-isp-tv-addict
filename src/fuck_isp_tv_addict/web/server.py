import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from ..stats import RANGE_CONFIG, StatsStore

WEB_DIR = Path(__file__).resolve().parent


class RangeBody(BaseModel):
    range: str


def create_app(cfg: dict[str, Any], stats: StatsStore) -> FastAPI:
    app = FastAPI(
        title="fuck-isp-tv-addict",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.shutting_down = False
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=WEB_DIR / "templates")

    @app.get("/")
    async def index(request: Request):
        channels = [
            ch.get("name") or f"Channel-{idx + 1}"
            for idx, ch in enumerate(cfg.get("channels") or [])
        ]
        return templates.TemplateResponse(
            request,
            "index.html",
            {"range": stats.range_key, "ranges": RANGE_CONFIG, "channels": channels},
        )

    @app.get("/api/health")
    async def api_health():
        return {"ok": True}

    @app.get("/api/stats")
    async def api_stats():
        return stats.snapshot()

    @app.post("/api/range")
    async def api_range(body: RangeBody):
        applied = stats.set_range(body.range)
        return {"range": applied, "label": RANGE_CONFIG[applied]["label"]}

    @app.get("/api/series")
    async def api_series(name: str = "total", range: str | None = None):
        return stats.query_series(name, range)

    @app.get("/api/stream")
    async def api_stream(request: Request):
        async def event_gen():
            last_range = stats.range_key
            yield f"event: hello\ndata: {json.dumps({'range': last_range})}\n\n"
            payload = stats.snapshot()
            since = stats.latest_ts(last_range)
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            while not request.app.state.shutting_down:
                if await request.is_disconnected():
                    break
                try:
                    if stats.range_key != last_range:
                        last_range = stats.range_key
                        yield (
                            "event: range\ndata: "
                            + json.dumps(
                                {"range": last_range, "label": RANGE_CONFIG[last_range]["label"]}
                            )
                            + "\n\n"
                        )
                        payload = stats.snapshot()
                        since = stats.latest_ts(last_range)
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    else:
                        payload = stats.cards()
                        payload["points"] = stats.deltas(since)
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                except Exception as exc:
                    yield (
                        "event: error\ndata: "
                        + json.dumps({"error": str(exc)})
                        + "\n\n"
                    )
                await asyncio.sleep(
                    min(stats.base_interval, RANGE_CONFIG[last_range]["every_s"])
                )

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
