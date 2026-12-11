import json
import sqlite3
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any


def format_bytes(num_bytes: float) -> str:
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


RANGE_CONFIG: dict[str, dict[str, Any]] = {
    # every_s: 展示粒度；入库统一按 PERSIST_SECONDS，长档位查询时再聚合
    "1m": {"label": "1 分钟", "every_s": 1, "points": 60, "retention_h": 1, "fmt": "%H:%M:%S"},
    "30s": {"label": "30 秒", "every_s": 1, "points": 30, "retention_h": 1, "fmt": "%H:%M:%S"},
    "1h": {"label": "1 小时", "every_s": 5, "points": 720, "retention_h": 2, "fmt": "%H:%M:%S"},
    "12h": {"label": "12 小时", "every_s": 60, "points": 720, "retention_h": 13, "fmt": "%H:%M"},
    "24h": {"label": "24 小时", "every_s": 120, "points": 720, "retention_h": 25, "fmt": "%H:%M"},
    "1w": {"label": "1 周", "every_s": 900, "points": 672, "retention_h": 24 * 8, "fmt": "%d日%H:%M"},
    "30d": {"label": "30 天", "every_s": 3600, "points": 720, "retention_h": 24 * 31, "fmt": "%m-%d %H:%M"},
}

PERSIST_SECONDS = 60
DEFAULT_MAX_DISK_MB = 128
DEFAULT_MAX_AGE_DAYS = 31

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    series TEXT NOT NULL,
    range_key TEXT NOT NULL,
    ts INTEGER NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (series, range_key, ts)
);
CREATE INDEX IF NOT EXISTS idx_samples_range_ts ON samples (range_key, ts);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


DEFAULT_DB_PATH = Path("data") / "stats.db"


class StatsStore:
    MIN_INTERVAL = 0.5
    MAX_INTERVAL = 60.0

    def __init__(
        self,
        check_interval: float = 1.0,
        db_path: str | Path | None = None,
        max_disk_mb: float = DEFAULT_MAX_DISK_MB,
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    ) -> None:
        self.started_at = time.time()
        self.base_interval = self._clamp(check_interval)
        self.range_key = "1m"
        self.total_bytes = 0
        self.rate_mbps = 0.0
        self.memory_mb = 0.0
        self.channels: list[dict[str, Any]] = []
        self.max_disk_bytes = int(max_disk_mb * 1024 * 1024)
        self.max_age_days = max(1, int(max_age_days))

        self._tick = 0
        self._accums: dict[tuple[str, str], list[float]] = {}
        self._persist_accums: dict[tuple[str, str], list[float]] = {}
        self._ring: dict[str, dict[str, deque[tuple[int, float]]]] = {}

        self._db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        self._pending: list[tuple[str, str, int, float]] = []
        self._last_flush = time.monotonic()
        self._load_meta()

    def _load_meta(self) -> None:
        rows = dict(self._conn.execute("SELECT key, value FROM meta").fetchall())
        starts = rows.get("stats_resets")
        # 首次运行记 0，之后每次进程启动（累计被清零）加 1
        self.stats_resets = int(starts) + 1 if starts is not None else 0
        self.total_bytes_base = int(rows.get("total_bytes_all_time") or 0)
        self.browser_restarts = int(rows.get("browser_restarts") or 0)
        self.last_recycle_ts = int(rows.get("last_recycle_ts") or 0)
        self._write_meta("stats_resets", self.stats_resets)

    def _write_meta(self, key: str, value: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(int(value))),
            )
            self._conn.commit()

    def all_time_total(self) -> int:
        return self.total_bytes_base + self.total_bytes

    def bump_browser_restart(self) -> None:
        self.browser_restarts += 1
        self._write_meta("browser_restarts", self.browser_restarts)

    def mark_recycle(self) -> None:
        self.last_recycle_ts = int(time.time())
        self._write_meta("last_recycle_ts", self.last_recycle_ts)

    def persist_state(self) -> None:
        self._write_meta("total_bytes_all_time", self.all_time_total())

    def _clamp(self, seconds: float) -> float:
        return max(self.MIN_INTERVAL, min(self.MAX_INTERVAL, float(seconds)))

    def set_range(self, key: str) -> str:
        if key in RANGE_CONFIG:
            self.range_key = key
        return self.range_key

    def tick(self, total_mbps: float, channel_rates: list[float], memory_mb: float) -> None:
        self._tick += 1
        ts = int(time.time())
        self.rate_mbps = total_mbps
        self.memory_mb = memory_mb

        series_values: dict[str, float] = {"total": total_mbps, "memory": memory_mb}
        for idx, rate in enumerate(channel_rates):
            series_values[f"ch{idx}"] = rate

        for key, cfg in RANGE_CONFIG.items():
            display_step = max(1, int(cfg["every_s"] / self.base_interval))
            persist_step = max(1, int(PERSIST_SECONDS / self.base_interval))
            ring = self._ring.setdefault(key, {})
            for name, value in series_values.items():
                acc = self._accums.setdefault((name, key), [0.0, 0])
                acc[0] += value
                acc[1] += 1
                if self._tick % display_step == 0:
                    avg = round(acc[0] / acc[1], 2)
                    if name not in ring:
                        ring[name] = deque(maxlen=cfg["points"])
                    ring[name].append((ts, avg))
                    acc[0] = 0.0
                    acc[1] = 0

                pacc = self._persist_accums.setdefault((name, key), [0.0, 0])
                pacc[0] += value
                pacc[1] += 1
                if self._tick % persist_step == 0:
                    self._pending.append((name, key, ts, round(pacc[0] / pacc[1], 2)))
                    pacc[0] = 0.0
                    pacc[1] = 0

        self.total_bytes_db()
        now = time.monotonic()
        if self._pending and now - self._last_flush >= 5:
            self._flush()

    def _flush(self) -> None:
        if not self._pending:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO samples (series, range_key, ts, value) VALUES (?, ?, ?, ?)",
                self._pending,
            )
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES('total_bytes_all_time', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(self.all_time_total()),),
            )
            self._conn.commit()
        self._pending.clear()
        self._last_flush = time.monotonic()
        self._cleanup_if_needed()

    def total_bytes_db(self) -> int:
        try:
            size = self._db_path.stat().st_size
            if size > self.max_disk_bytes:
                self._prune_long_ranges()
                size = self._db_path.stat().st_size
            return size
        except OSError:
            return 0

    def _prune_long_ranges(self) -> None:
        # 磁盘超限时只裁剪最老的长档位数据，每次删 1/4，最多 4 轮，然后 VACUUM 回收空间
        keys = ("12h", "24h", "1w", "30d")
        placeholders = ",".join("?" * len(keys))
        with self._lock:
            for _ in range(4):
                total, _min_ts = self._conn.execute(
                    f"SELECT COUNT(*), MIN(ts) FROM samples "
                    f"WHERE range_key IN ({placeholders})",
                    keys,
                ).fetchone()
                if not total:
                    break
                offset = max(total // 4, 1)
                cut = self._conn.execute(
                    f"SELECT ts FROM samples WHERE range_key IN ({placeholders}) "
                    f"ORDER BY ts LIMIT 1 OFFSET ?",
                    (*keys, offset),
                ).fetchone()
                if cut is None:
                    break
                self._conn.execute(
                    f"DELETE FROM samples WHERE range_key IN ({placeholders}) AND ts < ?",
                    (*keys, cut[0]),
                )
                self._conn.commit()
                if self._db_path.stat().st_size <= self.max_disk_bytes:
                    break
            self._conn.execute("VACUUM")

    def _cleanup_if_needed(self) -> None:
        now = int(time.time())
        global_cutoff = now - self.max_age_days * 86400
        cutoffs = {
            key: max(global_cutoff, now - int(cfg["retention_h"] * 3600))
            for key, cfg in RANGE_CONFIG.items()
        }
        with self._lock:
            for key, cutoff in cutoffs.items():
                self._conn.execute(
                    "DELETE FROM samples WHERE range_key = ? AND ts < ?", (key, cutoff)
                )
            self._conn.commit()

    def cards(self) -> dict[str, Any]:
        db_bytes = self.total_bytes_db()
        total = self.all_time_total()
        return {
            "uptime_seconds": int(time.time() - self.started_at),
            "range": self.range_key,
            "range_label": RANGE_CONFIG[self.range_key]["label"],
            "total_bytes": total,
            "total_bytes_h": format_bytes(total),
            "session_bytes": self.total_bytes,
            "session_bytes_h": format_bytes(self.total_bytes),
            "db_bytes": db_bytes,
            "db_bytes_h": format_bytes(db_bytes),
            "db_max_mb": self.max_disk_bytes // (1024 * 1024),
            "db_max_age_days": self.max_age_days,
            "browser_restarts": self.browser_restarts,
            "stats_resets": self.stats_resets,
            "last_recycle_ts": self.last_recycle_ts,
            "rate_mbps": round(self.rate_mbps, 2),
            "memory_mb": round(self.memory_mb, 1),
            "active_tabs": len(self.channels),
            "channels": [
                {
                    "name": ch["name"],
                    "url": ch["url"],
                    "bytes": ch["bytes"],
                    "bytes_h": format_bytes(ch["bytes"]),
                    "status": ch.get("status", "unknown"),
                }
                for ch in self.channels
            ],
        }

    def _series_names(self) -> list[str]:
        return ["total", "memory"] + [f"ch{idx}" for idx in range(len(self.channels))]

    def query_series(self, name: str, range_key: str | None = None) -> dict[str, Any]:
        key = range_key or self.range_key
        cfg = RANGE_CONFIG[key]
        every = int(cfg["every_s"])
        points = int(cfg["points"])
        cutoff = int(time.time()) - points * every
        # 入库颗粒度为 60s，长档位查询时按展示粒度分桶求均值
        with self._lock:
            rows = list(
                self._conn.execute(
                    "SELECT (ts / ?) * ? AS bucket, AVG(value) FROM samples "
                    "WHERE series=? AND range_key=? AND ts>=? "
                    "GROUP BY bucket ORDER BY bucket DESC LIMIT ?",
                    (every, every, name, key, cutoff, points),
                ).fetchall()
            )
        merged = {int(bucket): value for bucket, value in reversed(rows)}
        for ts, value in self._ring.get(key, {}).get(name, ()):
            if ts >= cutoff:
                merged[(int(ts) // every) * every] = value
        items = sorted(merged.items())[-points:]
        fmt = cfg["fmt"]
        return {
            "labels": [time.strftime(fmt, time.localtime(ts)) for ts, _ in items],
            "data": [v for _, v in items],
        }

    def full_series(self, range_key: str | None = None) -> dict[str, Any]:
        key = range_key or self.range_key
        return {key: {name: self.query_series(name, key) for name in self._series_names()}}

    def latest_ts(self, range_key: str | None = None) -> dict[str, int]:
        key = range_key or self.range_key
        return {
            name: points[-1][0]
            for name, points in self._ring.get(key, {}).items()
            if points
        }

    def deltas(self, since: dict[str, int]) -> dict[str, list[list[Any]]]:
        key = self.range_key
        cfg = RANGE_CONFIG[key]
        fmt = cfg["fmt"]
        ring = self._ring.get(key, {})
        points: dict[str, list[list[Any]]] = {}
        for name in self._series_names():
            series = ring.get(name)
            if not series:
                continue
            last = since.get(name, 0)
            fresh = [(ts, value) for ts, value in series if ts > last]
            if not fresh:
                continue
            fresh = fresh[-cfg["points"]:]
            points[name] = [
                [time.strftime(fmt, time.localtime(ts)), value] for ts, value in fresh
            ]
            since[name] = fresh[-1][0]
        return points

    def snapshot(self) -> dict[str, Any]:
        data = self.cards()
        data["base_interval"] = self.base_interval
        data["db_bytes"] = self.total_bytes_db()
        data["series"] = self.full_series()
        return data
