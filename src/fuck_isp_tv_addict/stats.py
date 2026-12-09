import time
from collections import deque
from typing import Any


def format_bytes(num_bytes: float) -> str:
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


def format_clock(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


class StatsStore:
    def __init__(self, check_interval: int, max_history: int = 360) -> None:
        self.started_at = time.time()
        self.check_interval = check_interval
        self.total_bytes = 0
        self.rate_mbps = 0.0
        self.memory_mb = 0.0
        self.channels: list[dict[str, Any]] = []
        self.rate_history: deque[dict[str, Any]] = deque(maxlen=max_history)

    def push_history(self, mbps: float) -> None:
        self.rate_history.append({"t": format_clock(time.time()), "mbps": round(mbps, 2)})

    def snapshot(self) -> dict[str, Any]:
        return {
            "uptime_seconds": int(time.time() - self.started_at),
            "check_interval": self.check_interval,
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
            "rate_history": list(self.rate_history),
        }
