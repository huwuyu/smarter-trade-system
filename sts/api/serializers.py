"""把 pandas / numpy 的返回值转成可 JSON 序列化的 Python 原生结构。

行情、指标、账本大量使用 ``numpy.float64`` 与 ``NaN``，FastAPI 的默认编码器
对它们不友好（``NaN`` 不是合法 JSON，前端 ``JSON.parse`` 会直接抛错）。
统一在这里收口：``NaN``/``±inf`` → ``None``，时间 → ISO 字符串。
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import pandas as pd

try:  # numpy 是必装依赖，但仍做一次防御，便于极简环境跑测试
    import numpy as np
except Exception:  # noqa: BLE001
    np = None  # type: ignore


def _is_missing(value: Any) -> bool:
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def clean(value: Any) -> Any:
    """递归清洗：NaN→None、numpy 标量→原生类型、DataFrame/Series→list/dict。"""
    if value is None:
        return None
    # NaT 必须最先拦：它既是 datetime 子类，又会被 strftime 拒绝
    if value is pd.NaT:
        return None
    if isinstance(value, str):
        # pandas 的 NaT 会被转成字符串 "NaT"，它不是合法 JSON 语义，统一成 None
        return None if value in ("NaT", "NaN", "nan", "None", "null") else value
    if isinstance(value, (bool, int)):
        return value
    # numpy 标量（np.float64 等）是 Python 内建类型的子类，必须先于 float/int 处理，
    # 否则会原样透传给 JSON 编码器。
    if np is not None and isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, (datetime, date, pd.Timestamp)):
        # 日期列在账本里是「天」粒度，别把 00:00:00 泄漏到界面
        if isinstance(value, datetime) or isinstance(value, pd.Timestamp):
            if (value.hour, value.minute, value.second) == (0, 0, 0):
                return value.strftime("%Y-%m-%d")
            return value.strftime("%Y-%m-%d %H:%M")
        return value.isoformat()
    if isinstance(value, pd.DataFrame):
        return [clean(row) for row in value.to_dict(orient="records")]
    if isinstance(value, pd.Series):
        return [clean(item) for item in value.tolist()]
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [clean(item) for item in value]
    if _is_missing(value):
        return None
    return value


def records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """DataFrame → 干净的字典列表（列名保持中文，前端按 key 取）。"""
    if frame is None or len(frame) == 0:
        return []
    return clean(frame.to_dict(orient="records"))


def num(value: Any, digits: int | None = None) -> float | None:
    """安全取数：None / NaN / 非数字一律返回 None。"""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, digits) if digits is not None else f


__all__ = ["clean", "records", "num"]
