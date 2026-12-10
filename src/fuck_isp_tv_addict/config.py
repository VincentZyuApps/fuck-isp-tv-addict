import os
import sys
from pathlib import Path
from typing import Any

import yaml


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    config_path = Path(path or os.environ.get("FITA_CONFIG", "config/config.yaml"))
    if not config_path.exists():
        print(f"[错误] 未找到配置文件: {config_path}，请先复制 config/config.example.yaml 为 config/config.yaml")
        sys.exit(1)
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}
