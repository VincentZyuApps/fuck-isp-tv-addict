import asyncio
import os
import time
from pathlib import Path
from typing import Any

import psutil
from playwright.async_api import async_playwright

from . import console
from .stats import StatsStore, format_bytes

QUALITY_ALIASES: dict[str, str] = {
    "超清": "720",
    "chaoqing": "720",
    "chaoqing_hd": "720",
    "高清": "540",
    "gaoqing": "540",
    "hd": "540",
    "标清": "480",
    "biaoqing": "480",
    "sd": "480",
    "流畅": "360",
    "liuchang": "360",
    "自动": "auto",
    "auto": "auto",
    "automatic": "auto",
}

QUALITY_ITEM_IDS: dict[str, str] = {
    "720": "resolution_item_720_player",
    "540": "resolution_item_540_player",
    "480": "resolution_item_480_player",
    "360": "resolution_item_360_player",
    "auto": "resolution_item_auto_player",
}


def normalize_quality(value: Any) -> str:
    text = str(value or "超清").strip().lower()
    return QUALITY_ALIASES.get(text, "720")


class BrowserWatcher:
    def __init__(self, cfg: dict[str, Any], stats: StatsStore) -> None:
        self.stats = stats
        browser_cfg = cfg.get("browser") or {}
        self.headless = bool(browser_cfg.get("headless", False))
        self.mute_audio = bool(browser_cfg.get("mute_audio", True))
        self.executable_path = (browser_cfg.get("executable_path") or "").strip() or None
        self.channels = cfg.get("channels") or []
        self.check_interval = float(cfg.get("check_interval_seconds", 1))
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
        if not self.executable_path:
            console.error(
                "配置",
                "未配置 browser.executable_path！本项目强制使用系统自带浏览器，"
                "不会下载 Playwright 自带 Chromium（避免偷偷占用磁盘）。"
                "请在 config/config.yaml 中填写 Chrome / Chromium 路径。",
            )
            return

        args = [
            "--autoplay-policy=no-user-gesture-required",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if self.mute_audio:
            args.append("--mute-audio")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")

        before_pids = {proc.pid for proc in psutil.process_iter(["pid"])}

        async with async_playwright() as p:
            launch_kwargs: dict[str, Any] = {
                "headless": self.headless,
                "args": args,
                "executable_path": self.executable_path,
            }

            console.launch(
                "启动",
                f"正在启动浏览器 (headless={self.headless}, "
                f"mute_audio={self.mute_audio}, channels={len(self.channels)})",
            )
            browser = await p.chromium.launch(**launch_kwargs)
            self._locate_browser_processes(self.executable_path, before_pids)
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
        quality_key = normalize_quality(ch.get("quality"))
        console.channel(
            f"Tab {idx + 1}/{len(self.channels)}",
            f"正在打开 {name} [{quality_key}]: {url}",
        )
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            console.warn(name, f"首次加载超时/异常: {exc}")
        asyncio.create_task(self._apply_quality(page, name, quality_key))

    async def _apply_quality(self, page: Any, name: str, quality_key: str) -> None:
        item_id = QUALITY_ITEM_IDS.get(quality_key)
        if not item_id:
            return
        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                await page.wait_for_selector("#player_resolution_player", timeout=30000,
                                            state="attached")
                await page.hover("#player_resolution_player", timeout=10000)
                await page.wait_for_timeout(800)
                item = page.locator(f"#{item_id}")
                try:
                    await item.wait_for(state="visible", timeout=3000)
                except Exception:
                    await page.click("#player_resolution_player", timeout=10000)
                    await item.wait_for(state="visible", timeout=3000)
                await item.click()
                await page.wait_for_timeout(500)
                console.ok(name, f"画质已切换为 {quality_key}")
                return
            except Exception as exc:
                last_error = exc
                if attempt < 3 and not self._stop.is_set():
                    await asyncio.sleep(3)
        console.warn(name, f"画质切换失败 ({quality_key}): {last_error}")

    async def _report_loop(self) -> None:
        start = time.monotonic()
        last_time = start
        last_bytes = 0
        last_log = 0.0
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.stats.base_interval)
                break
            except asyncio.TimeoutError:
                pass

            now = time.monotonic()
            dt = max(now - last_time, 0.1)
            total = self.stats.total_bytes
            delta = max(total - last_bytes, 0)
            mbps = (delta * 8) / (dt * 1_000_000)
            channel_rates = []
            for entry in self.stats.channels:
                entry_total = entry.get("bytes", 0)
                entry_last = entry.get("_last", 0)
                entry_rate = (max(entry_total - entry_last, 0) * 8) / (dt * 1_000_000)
                entry["_last"] = entry_total
                channel_rates.append(entry_rate)
            self.stats.tick(mbps, channel_rates, self.stats.memory_mb)
            if now - last_log >= 10:
                console.stats(
                    "状态",
                    f"运行 {int(now - start)}s | 累计下行: {format_bytes(total)} | "
                    f"近 {dt:.0f}s 平均速率: {mbps:.2f} Mbps | "
                    f"内存: {self.stats.memory_mb:.0f} MB | 活跃 Tab: {len(self.stats.channels)}",
                )
                last_log = now
            last_bytes = total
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
        names = {name}
        # /usr/bin/google-chrome 等包装脚本实际 exec 的进程名是 chrome / chromium
        if "chrom" in name:
            names.update({"chrome", "chromium"})
        for proc in psutil.process_iter(["pid", "exe"]):
            info = proc.info
            path = info.get("exe") or ""
            if path and Path(path).name.lower() in names and info["pid"] not in before:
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
