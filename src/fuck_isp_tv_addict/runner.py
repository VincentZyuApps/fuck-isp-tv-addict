import asyncio
import contextlib
import os
import signal
import threading
from urllib.request import urlopen

import uvicorn

from . import console
from .config import load_config
from .stats import StatsStore
from .watcher import BrowserWatcher
from .web.server import create_app

# SSE 长连接会拖住 uvicorn 的优雅关闭，超过时限直接硬退出，避免 MCSM 停止超时
GRACEFUL_SHUTDOWN_SECONDS = 5
HARD_EXIT_SECONDS = 12

# 进程级看门狗：面板连续无响应就退出，交给外部（MCSM）重启，避免假活
HEALTH_PROBE_INTERVAL = 15
HEALTH_PROBE_TIMEOUT = 5
HEALTH_FAIL_LIMIT = 3
HEALTH_START_TIMEOUT = 90


def _probe_url(host: str, port: int) -> str:
    if host in ("", "0.0.0.0"):
        host = "127.0.0.1"
    elif host == "::":
        host = "[::1]"
    return f"http://{host}:{port}/api/health"


def _web_watchdog(
    server: uvicorn.Server, probe_url: str, finished: threading.Event
) -> None:
    waited = 0
    while not server.started:
        if finished.wait(1):
            return
        waited += 1
        if waited >= HEALTH_START_TIMEOUT:
            console.error("看门狗", "Web 服务迟迟未就绪，强制退出等待自动重启")
            os._exit(1)

    failures = 0
    while not finished.wait(HEALTH_PROBE_INTERVAL):
        try:
            with urlopen(probe_url, timeout=HEALTH_PROBE_TIMEOUT) as resp:
                healthy = 200 <= resp.status < 300
        except Exception:
            healthy = False
        if healthy:
            failures = 0
            continue
        failures += 1
        if failures >= HEALTH_FAIL_LIMIT:
            console.error(
                "看门狗",
                f"面板连续 {failures} 次探测失败，强制退出以便自动重启",
            )
            os._exit(1)


async def run() -> None:
    cfg = load_config()
    if not cfg.get("channels"):
        console.error("配置", "config/config.yaml 中未配置任何 channels")
        raise SystemExit(1)

    check_interval = float(cfg.get("check_interval_seconds", 1))
    storage_cfg = cfg.get("storage") or {}
    stats = StatsStore(
        check_interval=check_interval,
        max_disk_mb=float(storage_cfg.get("max_disk_mb", 128)),
        max_age_days=int(storage_cfg.get("max_age_days", 31)),
    )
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

    probe_finished = threading.Event()
    threading.Thread(
        target=_web_watchdog,
        args=(server, _probe_url(host, port), probe_finished),
        name="web-watchdog",
        daemon=True,
    ).start()

    # 退出时关闭浏览器会让 Playwright 驱动抛 «Connection closed»，
    # 这类残留 Future 只在退出阶段忽略，其余异常照常上报
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()

    def _quiet_playwright_shutdown(loop: asyncio.AbstractEventLoop, context: dict) -> None:
        exc = context.get("exception")
        if (
            app.state.shutting_down
            and exc is not None
            and "Connection closed while reading from the driver" in str(exc)
        ):
            return
        if previous_handler is not None:
            previous_handler(loop, context)
        else:
            loop.default_exception_handler(context)

    loop.set_exception_handler(_quiet_playwright_shutdown)

    console.info("面板", f"Web UI 已启动: http://{host}:{port}/")
    await watcher.start()
    try:
        await server.serve()
    finally:
        probe_finished.set()
        await watcher.shutdown()
        stats.persist_state()
        console.bye("退出", "所有 Tab 已关闭，拜拜~")


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        console.bye("退出", "已强制退出，拜拜~")
