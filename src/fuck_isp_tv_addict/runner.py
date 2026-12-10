import asyncio
import contextlib
import os
import signal
import threading

import uvicorn

from . import console
from .config import load_config
from .stats import StatsStore
from .watcher import BrowserWatcher
from .web.server import create_app

# SSE 长连接会拖住 uvicorn 的优雅关闭，超过时限直接硬退出，避免 MCSM 停止超时
GRACEFUL_SHUTDOWN_SECONDS = 5
HARD_EXIT_SECONDS = 12


async def run() -> None:
    cfg = load_config()
    if not cfg.get("channels"):
        console.error("配置", "config/config.yaml 中未配置任何 channels")
        raise SystemExit(1)

    check_interval = float(cfg.get("check_interval_seconds", 1))
    stats = StatsStore(check_interval=check_interval)
    watcher = BrowserWatcher(cfg, stats)
    app = create_app(cfg, stats)

    web_cfg = cfg.get("web") or {}
    host = str(web_cfg.get("host", "127.0.0.1"))
    port = int(web_cfg.get("port", 61209))
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
        )
    )
    server.capture_signals = contextlib.nullcontext

    pressed = {"count": 0}

    def handle_signal(_sig: int, _frame: object) -> None:
        pressed["count"] += 1
        if pressed["count"] >= 2:
            console.warn("退出", "再次收到停止信号，强制退出")
            os._exit(130)
        console.warn("退出", "收到停止信号，正在优雅退出…（再按一次强制退出）")
        app.state.shutting_down = True
        watcher.request_stop()
        server.should_exit = True
        watchdog = threading.Timer(HARD_EXIT_SECONDS, os._exit, args=(0,))
        watchdog.daemon = True
        watchdog.start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_signal)
        except (ValueError, OSError):
            pass
    if hasattr(signal, "SIGBREAK"):
        try:
            signal.signal(signal.SIGBREAK, handle_signal)
        except (ValueError, OSError):
            pass

    console.info("面板", f"Web UI 已启动: http://{host}:{port}/")
    await watcher.start()
    try:
        await server.serve()
    finally:
        await watcher.shutdown()
        console.bye("退出", "所有 Tab 已关闭，拜拜~")


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        console.bye("退出", "已强制退出，拜拜~")
