"""全局配置与 YAML 测试数据加载工具。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"


@dataclass(frozen=True)
class Settings:
    base_url: str = os.getenv("QA_BASE_URL", "")
    username: str = os.getenv("QA_USERNAME", "qa_admin")
    password: str = os.getenv("QA_PASSWORD", "Hit@2026!")
    timeout_sec: float = float(os.getenv("QA_TIMEOUT_SEC", "10.0"))
    max_retries: int = int(os.getenv("QA_MAX_RETRIES", "2"))


def get_settings() -> Settings:
    return Settings(
        base_url=os.getenv("QA_BASE_URL", ""),
        username=os.getenv("QA_USERNAME", "qa_admin"),
        password=os.getenv("QA_PASSWORD", "Hit@2026!"),
        timeout_sec=float(os.getenv("QA_TIMEOUT_SEC", "10.0")),
        max_retries=int(os.getenv("QA_MAX_RETRIES", "2")),
    )


def load_yaml(filename: str) -> Any:
    path = DATA_DIR / filename
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)
