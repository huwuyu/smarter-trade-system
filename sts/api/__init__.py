"""STS HTTP 接口层（FastAPI）。

设计约束：
- 只做「协议转换」：把 :mod:`sts.services` / :mod:`sts.data` 的返回值序列化成 JSON，
  不在这一层重写行情、指标、记账或风控逻辑；
- 不 import 任何 ``streamlit`` 页面模块，保证可以脱离 Streamlit 运行时启动；
- 所有写操作与 Streamlit 页面共用同一个账本（``data/*.csv``），
  因此两套界面同时打开也不会出现两份数据。

启动：``python -m sts.api``（默认 http://127.0.0.1:8600）。
"""
from __future__ import annotations

__all__ = ["create_app", "app"]


def create_app():
    from sts.api.app import create_app as _create_app

    return _create_app()


def __getattr__(name: str):
    # 延迟导入，避免 ``import sts.api`` 时就把 fastapi 拉起来。
    if name == "app":
        from sts.api.app import app as _app

        return _app
    raise AttributeError(name)
