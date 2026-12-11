import asyncio
import contextlib
import os
import time
from collections import deque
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

QUALITY_FALLBACK_ORDER = ["720", "540", "480", "360"]


def quality_ladder(quality_key: str) -> list[str]:
    if quality_key not in QUALITY_ITEM_IDS:
        return []
    if quality_key == "auto":
        return ["auto"]
    start = QUALITY_FALLBACK_ORDER.index(quality_key)
    return QUALITY_FALLBACK_ORDER[start:]


HEALTH_CHECK_SECONDS = 10
STALL_RELOAD_SECONDS = 180
BROWSER_RESTART_DELAY = 5
QUALITY_RETRY_INTERVAL = 300
QUALITY_MAX_RETRIES = 2
PROBE_TIMEOUT_SECONDS = 8
PROBE_FAIL_RELOAD_THRESHOLD = 3
MEMORY_POLL_SECONDS = 10


def normalize_quality(value: Any) -> str:
    text = str(value or "超清").strip().lower()
    return QUALITY_ALIASES.get(text, "720")


class BrowserWatcher:
    def __init__(self, cfg: dict[str, Any], stats: StatsStore) -> None:
        self.stats = stats
        browser_cfg = cfg.get("browser") or {}
        self.headless = bool(browser_cfg.get("headless", False))
        self.mute_audio = bool(browser_cfg.get("mute_audio", True))
        self.disable_images = bool(browser_cfg.get("disable_images", True))
        raw_extra = browser_cfg.get("extra_chrome_args") or []
        self.extra_chrome_args = [
            str(arg).strip()
            for arg in raw_extra
            if str(arg).strip().startswith("--")
        ]
        self.executable_path = (browser_cfg.get("executable_path") or "").strip() or None
        self.recycle_hours = float(browser_cfg.get("recycle_hours") or 0)
        self.channels = cfg.get("channels") or []
        self.check_interval = float(cfg.get("check_interval_seconds", 1))
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._roots: list[psutil.Process] = []
        self._before_pids: set[int] = set()
        self._quality_tasks: set[asyncio.Task[None]] = set()
        self._recycle_requested = False

    async def start(self) -> None:
        self._task = asyncio.create_task(self.run())

    def request_stop(self) -> None:
        self._stop.set()

    async def shutdown(self, timeout: float = 15.0) -> None:
        self.request_stop()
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

        reporter = asyncio.create_task(self._report_loop())
        memory = asyncio.create_task(self._memory_poller())
        try:
            while not self._stop.is_set():
                try:
                    await self._run_browser()
                except Exception as exc:
                    if self._stop.is_set():
                        break
                    console.error("浏览器", f"异常退出: {exc}")
                if self._stop.is_set():
                    break
                self.stats.bump_browser_restart()
                if self._recycle_requested:
                    self._recycle_requested = False
                    reason = f"定时回收完成（每 {self.recycle_hours:g} 小时）"
                else:
                    alive = any(root.is_running() for root in self._roots)
                    reason = "浏览器已断开" if not alive else "浏览器会话结束"
                console.warn("浏览器", f"{reason}，{BROWSER_RESTART_DELAY} 秒后自动重启")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=BROWSER_RESTART_DELAY)
                except asyncio.TimeoutError:
                    pass
        finally:
            for task in (reporter, memory):
                task.cancel()

    def _build_chrome_args(self) -> list[str]:
        args = [
            "--autoplay-policy=no-user-gesture-required",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-dev-shm-usage",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-default-apps",
            "--disable-extensions",
            "--metrics-recording-only",
            "--no-pings",
            "--force-prefers-reduced-motion",
            "--disable-features=Translate,OptimizationHints,MediaRouter,"
            "CalculateNativeWinOcclusion",
        ]
        if self.headless:
            args.extend(
                [
                    "--disable-gpu",
                    "--disable-software-rasterizer",
                    "--disable-accelerated-2d-canvas",
                ]
            )
        if self.disable_images:
            args.append("--blink-settings=imagesEnabled=false")
        if self.mute_audio:
            args.append("--mute-audio")
        args.extend(self.extra_chrome_args)
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")
        return args

    async def _run_browser(self) -> None:
        # 浏览器重启时按频道名保留本次会话流量，仅进程重启才归零
        carried = {
            entry.get("name"): int(entry.get("bytes", 0))
            for entry in self.stats.channels
        }
        self.stats.channels.clear()
        self._before_pids = {proc.pid for proc in psutil.process_iter(["pid"])}

        args = self._build_chrome_args()

        async with async_playwright() as p:
            console.launch(
                "启动",
                f"正在启动浏览器 (headless={self.headless}, "
                f"mute_audio={self.mute_audio}, "
                f"disable_images={self.disable_images}, "
                f"args={len(args)}, channels={len(self.channels)})",
            )
            browser = await p.chromium.launch(
                headless=self.headless,
                args=args,
                executable_path=self.executable_path,
            )
            self._roots = []
            self._locate_browser_processes(self.executable_path, self._before_pids)
            context = await browser.new_context(viewport={"width": 1280, "height": 720})
            pages: list[dict[str, Any]] = []
            health: asyncio.Task[None] | None = None
            stop_wait = asyncio.create_task(self._stop.wait())
            try:
                for idx, ch in enumerate(self.channels):
                    pages.append(await self._open_channel(context, idx, ch, carried))
                console.ok("运行中", "所有 Tab 已打开，按 Ctrl+C 优雅停止")
                health = asyncio.create_task(self._health_loop(browser, pages))
                await asyncio.wait(
                    {health, stop_wait}, return_when=asyncio.FIRST_COMPLETED
                )
                if health.done():
                    exc = health.exception()
                    if exc:
                        raise exc
            finally:
                stop_wait.cancel()
                if health is not None:
                    health.cancel()
                for task in list(self._quality_tasks):
                    task.cancel()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(context.close(), timeout=8)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(browser.close(), timeout=8)
                if self._stop.is_set():
                    console.ok("完成", "浏览器已安全关闭")

    async def _open_channel(
        self, context: Any, idx: int, ch: dict[str, Any], carried: dict[str, int]
    ) -> dict[str, Any]:
        name = ch.get("name", f"Channel-{idx + 1}")
        url = ch["url"]
        entry: dict[str, Any] = {
            "name": name,
            "url": url,
            "bytes": carried.get(name, 0),
            "status": "unknown",
        }
        self.stats.channels.append(entry)

        page = await context.new_page()
        # content-length 在 HLS 分片上普遍缺失，改用 CDP 的 encodedDataLength 计量
        cdp = await context.new_cdp_session(page)
        await cdp.send("Network.enable")
        cdp.on("Network.loadingFinished", self._make_counter(entry))

        quality_key = normalize_quality(ch.get("quality"))
        console.channel(
            f"Tab {idx + 1}/{len(self.channels)}",
            f"正在打开 {name} [{quality_key}]: {url}",
        )
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            console.warn(name, f"首次加载超时/异常: {exc}")
        item: dict[str, Any] = {
            "page": page,
            "cdp": cdp,
            "name": name,
            "url": url,
            "quality": quality_key,
            "entry": entry,
            "quality_ok": False,
            "quality_retries": 0,
            "quality_retry_at": 0.0,
        }
        self._schedule_quality(item)
        return item

    def _make_counter(self, entry: dict[str, Any]) -> Any:
        def on_finished(event: dict[str, Any]) -> None:
            try:
                size = int(event.get("encodedDataLength") or 0)
            except (TypeError, ValueError):
                return
            if size > 0:
                entry["bytes"] += size
                self.stats.total_bytes += size

        return on_finished

    def _schedule_quality(self, item: dict[str, Any]) -> None:
        task = asyncio.create_task(self._apply_quality(item))
        self._quality_tasks.add(task)
        task.add_done_callback(self._quality_tasks.discard)

    async def _apply_quality(self, item: dict[str, Any]) -> None:
        page = item["page"]
        name = item["name"]
        quality_key = item["quality"]
        item["quality_ok"] = False
        ladder = quality_ladder(quality_key)
        last_error: Exception | None = None
        for idx, target_key in enumerate(ladder):
            item_id = QUALITY_ITEM_IDS[target_key]
            for attempt in range(1, 4):
                try:
                    await page.wait_for_selector("#player_resolution_player",
                                                timeout=30000, state="attached")
                    await page.hover("#player_resolution_player", timeout=10000)
                    await page.wait_for_timeout(800)
                    target = page.locator(f"#{item_id}")
                    try:
                        await target.wait_for(state="visible", timeout=3000)
                    except Exception:
                        await page.click("#player_resolution_player", timeout=10000)
                        await target.wait_for(state="visible", timeout=3000)
                    await target.click()
                    await page.wait_for_timeout(500)
                    item["quality_ok"] = True
                    item["quality_retry_at"] = 0.0
                    if target_key == quality_key:
                        console.ok(name, f"画质已切换为 {target_key}")
                    else:
                        console.ok(
                            name,
                            f"画质 {quality_key} 不可用，已回退为 {target_key}",
                        )
                    return
                except Exception as exc:
                    last_error = exc
                    if attempt < 3 and not self._stop.is_set():
                        await asyncio.sleep(3)
            if self._stop.is_set():
                return
            if idx + 1 < len(ladder):
                console.warn(name, f"画质 {target_key} 切换失败，尝试更低画质")
        if self._stop.is_set():
            return
        if item["quality_retries"] < QUALITY_MAX_RETRIES:
            item["quality_retries"] += 1
            item["quality_retry_at"] = time.monotonic() + QUALITY_RETRY_INTERVAL
            console.warn(
                name,
                f"画质切换失败 ({quality_key}): {last_error}，"
                f"{QUALITY_RETRY_INTERVAL // 60} 分钟后重试"
                f" ({item['quality_retries']}/{QUALITY_MAX_RETRIES})",
            )
        else:
            console.warn(name, f"画质切换失败 ({quality_key})，已达重试上限，放弃")

    async def _health_loop(
        self, browser: Any, pages: list[dict[str, Any]]
    ) -> None:
        last_bytes = self.stats.total_bytes
        last_progress = time.monotonic()
        started = time.monotonic()
        pause_hits: dict[str, int] = {}
        probe_fails: dict[str, int] = {}
        cooldown: dict[str, float] = {}
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=HEALTH_CHECK_SECONDS)
                return
            except asyncio.TimeoutError:
                pass

            now = time.monotonic()
            if self.recycle_hours > 0 and now - started >= self.recycle_hours * 3600:
                console.warn(
                    "浏览器",
                    f"已连续运行 {self.recycle_hours:g} 小时，定时回收浏览器",
                )
                self._recycle_requested = True
                self.stats.mark_recycle()
                return

            if not browser.is_connected():
                console.warn("浏览器", "Playwright 连接已断开")
                return
            if any(item["page"].is_closed() for item in pages):
                console.warn("浏览器", "有 Tab 已关闭")
                return

            if self.stats.total_bytes != last_bytes:
                last_bytes = self.stats.total_bytes
                last_progress = now
            elif now - last_progress >= STALL_RELOAD_SECONDS:
                console.warn(
                    "浏览器", f"{STALL_RELOAD_SECONDS}s 无下行流量，重载所有 Tab"
                )
                last_progress = now
                pause_hits.clear()
                probe_fails.clear()
                for item in pages:
                    await self._reload_page(item)

            for item in pages:
                retry_at = item.get("quality_retry_at") or 0.0
                if not item.get("quality_ok") and retry_at and now >= retry_at:
                    item["quality_retry_at"] = 0.0
                    self._schedule_quality(item)

            for item in pages:
                name = item["name"]
                in_cooldown = now < cooldown.get(name, 0.0)
                state = await self._check_playback(item)
                if state == "error":
                    fails = probe_fails.get(name, 0) + 1
                    probe_fails[name] = fails
                    if fails >= PROBE_FAIL_RELOAD_THRESHOLD and not in_cooldown:
                        probe_fails[name] = 0
                        console.warn(name, f"连续 {fails} 次播放检测异常，重载 Tab")
                        await self._reload_with_backoff(item, pause_hits, cooldown, now)
                    continue
                probe_fails[name] = 0
                if state == "paused":
                    hits = pause_hits.get(name, 0) + 1
                    pause_hits[name] = hits
                    if hits >= 2 and not in_cooldown:
                        console.warn(name, "播放器持续暂停，重载 Tab")
                        await self._reload_with_backoff(item, pause_hits, cooldown, now)
                else:
                    pause_hits[name] = 0
                    item["reloads"] = 0

    async def _reload_with_backoff(
        self,
        item: dict[str, Any],
        pause_hits: dict[str, int],
        cooldown: dict[str, float],
        now: float,
    ) -> None:
        name = item["name"]
        pause_hits[name] = 0
        reloads = item.get("reloads", 0) + 1
        item["reloads"] = reloads
        if reloads >= 3:
            cooldown[name] = now + 600
            item["reloads"] = 0
            console.warn(name, "多次重载仍无播放，10 分钟后再试")
        await self._reload_page(item)

    async def _check_playback(self, item: dict[str, Any]) -> str:
        # 返回 playing / paused / blank / error，"error" 表示探测本身失败（超时或页面挂死）
        page = item["page"]
        if page.is_closed():
            item["entry"]["status"] = "error"
            return "error"
        try:
            info = await asyncio.wait_for(
                page.evaluate(
                    "() => { const v = document.querySelector('video');"
                    " if (!v) return null;"
                    " return {paused: v.paused, rs: v.readyState,"
                    " w: v.videoWidth, h: v.videoHeight}; }"
                ),
                timeout=PROBE_TIMEOUT_SECONDS,
            )
        except Exception:
            item["entry"]["status"] = "error"
            return "error"
        if not info:
            item["entry"]["status"] = "blank"
            return "blank"
        if info["paused"]:
            item["entry"]["status"] = "paused"
            try:
                await item["cdp"].send(
                    "Runtime.evaluate",
                    {
                        "expression": "document.querySelector('video')?.play()",
                        "userGesture": True,
                        "awaitPromise": True,
                    },
                )
                console.warn(item["name"], "检测到暂停，已尝试恢复播放")
            except Exception:
                pass
            return "paused"
        if not info["w"] or not info["h"] or not info["rs"]:
            item["entry"]["status"] = "blank"
            return "blank"
        item["entry"]["status"] = "playing"
        return "playing"

    async def _reload_page(self, item: dict[str, Any]) -> None:
        page = item["page"]
        if page.is_closed():
            return
        try:
            await page.goto(item["url"], wait_until="domcontentloaded", timeout=30000)
            item["quality_ok"] = False
            item["quality_retries"] = 0
            item["quality_retry_at"] = 0.0
            item["entry"]["status"] = "unknown"
            self._schedule_quality(item)
        except Exception as exc:
            console.warn(item["name"], f"重载失败: {exc}")

    async def _report_loop(self) -> None:
        start = time.monotonic()
        last_log = 0.0
        history: deque[tuple[float, int]] = deque(maxlen=5)
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.stats.base_interval)
                break
            except asyncio.TimeoutError:
                pass

            now = time.monotonic()
            total = self.stats.total_bytes
            # HLS 分片按段突发到达，取最近 5 个采样的窗口速率，避免频繁跳 0
            history.append((now, total))
            base_time, base_total = history[0]
            dt = max(now - base_time, 0.1)
            mbps = (max(total - base_total, 0) * 8) / (dt * 1_000_000)
            channel_rates = []
            for entry in self.stats.channels:
                entry_total = entry.get("bytes", 0)
                hist: deque[tuple[float, int]] = entry.setdefault(
                    "_hist", deque(maxlen=5)
                )
                hist.append((now, entry_total))
                ch_time, ch_total = hist[0]
                ch_dt = max(now - ch_time, 0.1)
                channel_rates.append(
                    (max(entry_total - ch_total, 0) * 8) / (ch_dt * 1_000_000)
                )
            self.stats.tick(mbps, channel_rates, self.stats.memory_mb)
            if now - last_log >= 10:
                console.stats(
                    "状态",
                    f"运行 {int(now - start)}s | 历史累计下行: "
                    f"{format_bytes(self.stats.all_time_total())} | "
                    f"近 {dt:.0f}s 平均速率: {mbps:.2f} Mbps | "
                    f"内存: {self.stats.memory_mb:.0f} MB | 活跃 Tab: {len(self.stats.channels)}",
                )
                last_log = now

    async def _memory_poller(self) -> None:
        while not self._stop.is_set():
            if self.executable_path and not any(
                root.is_running() for root in self._roots
            ):
                self._roots = []
                self._locate_browser_processes(self.executable_path, self._before_pids)
            self.stats.memory_mb = self._tree_memory_mb()
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=MEMORY_POLL_SECONDS
                )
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

    def _tree_memory_mb(self) -> float:
        # 多个匹配到的 Chrome 进程互为祖先/后代，先按 PID 去重再累加
        pids: set[int] = set()
        for root in self._roots:
            try:
                if not root.is_running():
                    continue
                pids.add(root.pid)
                try:
                    pids.update(child.pid for child in root.children(recursive=True))
                except psutil.Error:
                    pass
            except psutil.Error:
                continue
        total = 0
        for pid in pids:
            total += self._process_memory_bytes(pid)
        return total / (1024 * 1024)

    @staticmethod
    def _process_memory_bytes(pid: int) -> int:
        # Linux 用 PSS（共享库/内存按比例只算一次），其他平台回退 RSS
        try:
            with open(f"/proc/{pid}/smaps_rollup", "r", encoding="ascii") as f:
                for line in f:
                    if line.startswith("Pss:"):
                        return int(line.split()[1]) * 1024
        except (OSError, ValueError):
            pass
        try:
            return psutil.Process(pid).memory_info().rss
        except psutil.Error:
            return 0
