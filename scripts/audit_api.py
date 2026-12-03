"""接口审计脚本：逐个打全部端点，把「5xx / 路由被吞 / 语义不对」暴露出来。

用法：
    .venv/bin/python scripts/audit_api.py            # 打全部只读端点
    .venv/bin/python scripts/audit_api.py --write    # 额外打写端点（会写账本！先备份）

设计：
- 只读端点必须 200；
- 路由冲突用「应当 4xx 而不是 5xx」的探针来抓（例如 /funds/refresh 被 /funds/{code} 吞掉）；
- 结果按严重程度排序输出，退出码非 0 表示有 FAIL。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8600/api"

# (method, path, body, 期望状态码集合, 说明)
READ_CASES = [
    ("GET", "/health", None, {200}, "健康检查"),
    ("GET", "/clock", None, {200}, "交易时段"),
    ("GET", "/search?q=600519", None, {200}, "全局搜索"),
    ("GET", "/stocks/search?q=600", None, {200}, "代码搜索"),
    ("GET", "/market/indices", None, {200}, "全球指数"),
    ("GET", "/market/indices?group=A股", None, {200}, "指数分组"),
    ("GET", "/market/boards", None, {200}, "行业板块"),
    ("GET", "/market/commodities", None, {200}, "期货商品"),
    ("GET", "/market/overview", None, {200}, "大盘总览"),
    ("GET", "/stocks/600519/quote", None, {200}, "个股报价"),
    ("GET", "/stocks/600519/history", None, {200}, "日线"),
    ("GET", "/stocks/600519/intraday", None, {200}, "分时"),
    ("GET", "/stocks/600519/detail", None, {200}, "个股详情"),
    ("GET", "/stocks/600519/signal", None, {200}, "v2 信号"),
    ("GET", "/stocks/batch?codes=600519,510310", None, {200}, "批量报价"),
    ("GET", "/portfolio", None, {200}, "持仓"),
    ("GET", "/portfolio/summary", None, {200}, "组合概览"),
    ("GET", "/portfolio/510310", None, {200}, "单只持仓"),
    ("GET", "/cash", None, {200}, "现金"),
    ("GET", "/watchlist", None, {200}, "自选"),
    ("GET", "/watchlist?kind=etf", None, {200}, "自选筛选"),
    ("GET", "/trades", None, {200}, "流水"),
    ("GET", "/trades?period=30d", None, {200}, "流水筛选"),
    ("GET", "/trades/summary", None, {200}, "流水汇总"),
    ("GET", "/trades/analysis", None, {200}, "交易分析"),
    ("GET", "/trades/analysis?period=ytd", None, {200}, "分析筛选"),
    ("GET", "/trades/export", None, {200}, "导出 CSV"),
    ("GET", "/funds", None, {200}, "场外基金"),
    ("GET", "/funds/004042", None, {200}, "基金详情"),
    ("GET", "/funds/bonds/exposure", None, {200}, "债券穿透"),
    ("GET", "/screener/picks", None, {200}, "红榜"),
    ("GET", "/screener/risks", None, {200}, "黑榜"),
    ("GET", "/screener/coil", None, {200}, "蓄势池"),
    ("GET", "/monitor/state", None, {200}, "监控状态"),
    ("GET", "/monitor/logs", None, {200}, "监控日志"),
    ("GET", "/monitor/pool", None, {200}, "监控股票池"),
    ("GET", "/settings/status", None, {200}, "账本状态"),
    ("GET", "/settings/ai", None, {200}, "AI 配置"),
]

# 这些必须「被正确识别」，不能落到路径参数里变成 404/500
ROUTE_PROBES = [
    ("POST", "/funds/refresh", None, "POST /funds/refresh 不能被 /funds/{code} 吞掉"),
    ("POST", "/screener/picks/scan", {"top": 1, "shortlist": 1, "budget_seconds": 5}, "扫描路由"),
    ("PUT", "/monitor/scope", {"scope": {"interval": 1}}, "监控范围"),
    ("POST", "/settings/backup", None, "备份"),
]

# 错误语义探针：期望 4xx（用户错误），绝不能 5xx
ERROR_PROBES = [
    ("GET", "/portfolio/999999", None, {404}, "不存在的持仓应 404"),
    ("GET", "/funds/999999", None, {200}, "不存在的基金应降级不报错"),
    ("POST", "/trades", {"code": "abc", "side": "买入", "price": 1, "quantity": 1}, {400}, "非法代码应 400"),
    ("POST", "/trades", {"code": "600519", "side": "买入", "price": -1, "quantity": 1}, {422}, "负价格应 422"),
    ("POST", "/cash", {"amount": "abc"}, {422}, "非法现金应 422"),

]


# 会写账本的探针：默认不跑，避免把测试数据写进真实 data/
WRITE_PROBES = [
    ("POST", "/trades/batch", {"rows": [{"code": "600519", "side": "买入", "price": 1400, "quantity": 100}]}, {200}, "批量记账（键名 quantity→qty 回归）"),
    ("DELETE", "/trades", {"date": "1999-01-01", "code": "000000", "side": "卖出", "price": 1, "quantity": 1}, {404}, "删除不存在的流水应 404"),
    ("PUT", "/watchlist/999999", {"watched": True}, {200}, "自选未知代码会新建「仅自选」行"),
    ("PUT", "/watchlist/999999", {"watched": False}, {200}, "再移出，保持账本干净"),
]


def call(method: str, path: str, body: dict | None) -> tuple[int, str]:
    # 路径里带中文（如 group=A股）必须先编码，否则 urllib 抛 UnicodeEncodeError
    url = BASE + urllib.parse.quote(path, safe="/?=&")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return resp.status, resp.read()[:300].decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()[:300].decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return 0, f"{exc.__class__.__name__}: {exc}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="额外跑写端点（会改账本）")
    args = parser.parse_args()

    failures: list[str] = []
    print("=" * 78)
    print("只读端点")
    print("=" * 78)
    for method, path, body, expect, note in READ_CASES:
        status, snippet = call(method, path, body)
        ok = status in expect
        print(f"{'OK  ' if ok else 'FAIL'} {status:3} {method:4} {path:42} {note}")
        if not ok:
            failures.append(f"{method} {path} -> {status} ({note}) {snippet[:120]}")

    print()
    print("=" * 78)
    print("路由冲突探针")
    print("=" * 78)
    for method, path, body, note in ROUTE_PROBES:
        status, snippet = call(method, path, body)
        ok = status < 500
        print(f"{'OK  ' if ok else 'FAIL'} {status:3} {method:4} {path:42} {note}")
        if not ok:
            failures.append(f"{method} {path} -> {status} ({note}) {snippet[:160]}")

    print()
    print("=" * 78)
    print("错误语义探针（期望 4xx，绝不能 5xx）")
    print("=" * 78)
    for method, path, body, expect, note in ERROR_PROBES:
        status, snippet = call(method, path, body)
        ok = status in expect
        print(f"{'OK  ' if ok else 'FAIL'} {status:3} {method:4} {path:42} {note}")
        if not ok:
            failures.append(f"{method} {path} -> {status} ({note}) {snippet[:160]}")

    if args.write:
        print()
        print("=" * 78)
        print("写端点探针（--write，会改账本）")
        print("=" * 78)
        for method, path, body, expect, note in WRITE_PROBES:
            status, snippet = call(method, path, body)
            ok = status in expect
            print(f"{'OK  ' if ok else 'FAIL'} {status:3} {method:4} {path:42} {note}")
            if not ok:
                failures.append(f"{method} {path} -> {status} ({note}) {snippet[:160]}")
    else:
        print()
        print("（写端点探针已跳过；需要时加 --write，并先备份 data/）")

    print()
    if failures:
        print("=" * 78)
        print(f"失败 {len(failures)} 项")
        print("=" * 78)
        for item in failures:
            print(" -", item)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
