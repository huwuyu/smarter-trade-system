"""项目路径：所有数据/缓存都锚定到仓库根目录，避免模块搬家后写错位置。"""
from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
DATA_CACHE_DIR = DATA_DIR / "cache"
CACHE_DIR = PROJECT_ROOT / ".cache"
HISTORY_CACHE = CACHE_DIR
REPORTS_DIR = PROJECT_ROOT / "reports"

for _p in (DATA_DIR, DATA_CACHE_DIR, CACHE_DIR, REPORTS_DIR):
    _p.mkdir(parents=True, exist_ok=True)
