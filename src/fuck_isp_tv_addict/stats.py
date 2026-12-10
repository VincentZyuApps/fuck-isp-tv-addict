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
MAX_DISK_BYTES = 64 * 1024 * 1024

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

    def __init__(self, check_interval: float = 1.0, db_path: str | Path | None = None) -> None:
        self.started_at = time.time()
        self.base_interval = self._clamp(check_interval)
        self.range_key = "1m"
        self.total_bytes = 0
        self.rate_mbps = 0.0
        self.memory_mb = 0.0
        self.channels: list[dict[str, Any]] = []

        self._tick = 0
        self._accums: dict[tuple[str, str], list[float]] = {}
        self._persist_accums: dict[tuple[str, str], list[float]] = {}
        self._ring: dict[str, dict[str, deque[tuple[int, float]]]] = {}

        self._db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        self._lock = threading.Lock()
        self._pending: list[tuple[str, str, int, float]] = []
        self._last_flush = time.monotonic()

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
            self._conn.commit()
        self._pending.clear()
        self._last_flush = time.monotonic()
        self._cleanup_if_needed()

    def total_bytes_db(self) -> int:
        try:
            size = self._db_path.stat().st_size
            if size > MAX_DISK_BYTES:
                with self._lock:
                    self._conn.execute(
                        "DELETE FROM samples WHERE range_key IN ('12h','24h','1w','30d')"
                    )
                    self._conn.commit()
            return size
        except OSError:
            return 0

    def _cleanup_if_needed(self) -> None:
        cutoffs = {
            key: int(time.time()) - int(cfg["retention_h"] * 3600)
            for key, cfg in RANGE_CONFIG.items()
        }
        with self._lock:
            for key, cutoff in cutoffs.items():
                self._conn.execute(
                    "DELETE FROM samples WHERE range_key = ? AND ts < ?", (key, cutoff)
                )
            self._conn.commit()

    def cards(self) -> dict[str, Any]:
        return {
            "uptime_seconds": int(time.time() - self.started_at),
            "range": self.range_key,
            "range_label": RANGE_CONFIG[self.range_key]["label"],
            "total_bytes": self.total_bytes,
            "total_bytes_h": format_bytes(self.total_bytes),
            "rate_mbps": round(self.rate_mbps, 2),
            "memory_mb": round(self.memory_mb, 1),
            "active_tabs": len(self.channels),
            "channels": [
                {
                    "name": ch["name"],
                    "url": ch["url"],
                    "bytes": ch["bytes"],
                    "bytes_h": format_bytes(ch["bytes"]),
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
