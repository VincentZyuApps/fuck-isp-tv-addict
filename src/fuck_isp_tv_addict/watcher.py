import asyncio
import time
from pathlib import Path
from typing import Any

import psutil
from playwright.async_api import async_playwright

from . import console
from .stats import StatsStore, format_bytes


class BrowserWatcher:
    def __init__(self, cfg: dict[str, Any], stats: StatsStore) -> None:
        self.stats = stats
        browser_cfg = cfg.get("browser") or {}
        self.headless = bool(browser_cfg.get("headless", False))
        self.mute_audio = bool(browser_cfg.get("mute_audio", True))
        self.executable_path = (browser_cfg.get("executable_path") or "").strip() or None
        self.channels = cfg.get("channels") or []
        self.check_interval = int(cfg.get("check_interval_seconds", 15))
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._roots: list[psutil.Process] = []

    async def start(self) -> None:
        self._task = asyncio.create_task(self.run())

    async def shutdown(self, timeout: float = 15.0) -> None:
        self._stop.set()
        task = self._task
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(task, timeout=timeout)
        except asyncio.TimeoutError:
            console.warn("退出", "关闭浏览器超时，强制取消")
            task.cancel()
        except asyncio.CancelledError:
            pass

    async def run(self) -> None:
        try:
            await self._run()
        except Exception as exc:
            console.error("浏览器", f"进程异常: {exc}")
        finally:
            self._task = None

    async def _run(self) -> None:
        args = [
            "--autoplay-policy=no-user-gesture-required",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if self.mute_audio:
            args.append("--mute-audio")

        before_pids = {proc.pid for proc in psutil.process_iter(["pid"])}

        async with async_playwright() as p:
            launch_kwargs: dict[str, Any] = {"headless": self.headless, "args": args}
            if self.executable_path:
                launch_kwargs["executable_path"] = self.executable_path
            exe = self.executable_path or self._bundled_executable(p)

            console.launch(
                "启动",
                f"正在启动浏览器 (headless={self.headless}, "
                f"mute_audio={self.mute_audio}, channels={len(self.channels)})",
            )
            browser = await p.chromium.launch(**launch_kwargs)
            self._locate_browser_processes(exe, before_pids)
            context = await browser.new_context(viewport={"width": 1280, "height": 720})

            try:
                for idx, ch in enumerate(self.channels):
                    await self._open_channel(context, idx, ch)
                console.ok("运行中", "所有 Tab 已打开，按 Ctrl+C 优雅停止")
                poller = asyncio.create_task(self._memory_poller())
                try:
                    await self._report_loop()
                finally:
                    poller.cancel()
            finally:
                await context.close()
                await browser.close()
                console.ok("完成", "浏览器已安全关闭")

    def _bundled_executable(self, p: Any) -> str | None:
        try:
            return p.chromium.executable_path
        except Exception:
            return None

    async def _open_channel(self, context: Any, idx: int, ch: dict[str, Any]) -> None:
        name = ch.get("name", f"Channel-{idx + 1}")
        url = ch["url"]
        entry = {"name": name, "url": url, "bytes": 0}
        self.stats.channels.append(entry)

        def on_response(resp: Any) -> None:
            try:
                content_length = resp.headers.get("content-length")
                if content_length and content_length.isdigit():
                    size = int(content_length)
                    entry["bytes"] += size
                    self.stats.total_bytes += size
            except Exception:
                pass

        page = await context.new_page()
        page.on("response", on_response)
        console.channel(f"Tab {idx + 1}/{len(self.channels)}", f"正在打开 {name}: {url}")
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            console.warn(name, f"首次加载超时/异常: {exc}")

    async def _report_loop(self) -> None:
        start = time.monotonic()
        last_time = start
        last_bytes = 0
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.check_interval)
                break
            except asyncio.TimeoutError:
                pass

            now = time.monotonic()
            dt = max(now - last_time, 0.1)
            delta = self.stats.total_bytes - last_bytes
            mbps = (delta * 8) / (dt * 1_000_000)
            self.stats.rate_mbps = mbps
            self.stats.push_history(mbps)
            console.stats(
                "状态",
                f"运行 {int(now - start)}s | 累计下行: {format_bytes(self.stats.total_bytes)} | "
                f"近 {dt:.0f}s 平均速率: {mbps:.2f} Mbps | "
                f"内存: {self.stats.memory_mb:.0f} MB | 活跃 Tab: {len(self.stats.channels)}",
            )
            last_bytes = self.stats.total_bytes
            last_time = now

    async def _memory_poller(self) -> None:
        while not self._stop.is_set():
            self.stats.memory_mb = self._tree_rss_mb()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

    def _locate_browser_processes(self, exe: str | None, before: set[int]) -> None:
        if not exe:
            return
        name = Path(exe).name.lower()
        for proc in psutil.process_iter(["pid", "exe"]):
            info = proc.info
            path = info.get("exe") or ""
            if path and Path(path).name.lower() == name and info["pid"] not in before:
                self._roots.append(psutil.Process(info["pid"]))

    def _tree_rss_mb(self) -> float:
        total = 0
        for root in self._roots:
            try:
                if not root.is_running():
                    continue
                pids = [root.pid]
                try:
                    pids += [child.pid for child in root.children(recursive=True)]
                except psutil.Error:
                    pass
                for pid in pids:
                    try:
                        total += psutil.Process(pid).memory_info().rss
                    except psutil.Error:
                        pass
            except psutil.Error:
                continue
        return total / (1024 * 1024)
