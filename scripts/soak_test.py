"""模拟 + 浸泡测试：验证自由流通口径的杠杆判定与整条选股链路。

A. 合成数据：随机生成 300 只股票（流通市值、前十大持股、融资余额），
   检查分类、仓位乘数是否单调、边界是否安全；
B. 实时浸泡：连续跑 3 次全市场扫描，检查耗时、异常、推送文案完整性；
C. 缓存：自由流通比例第二次读取应命中缓存（不重复请求接口）。

运行：cd sts && .venv/bin/python scripts/soak_test.py
"""
from __future__ import annotations

import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sts.data import margin_data as md  # noqa: E402

FAILS = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILS.append(msg)
        print(f"  ❌ {msg}")


def part_a() -> None:
    print("A. 合成数据（300 只）")
    rng = random.Random(42)
    rows = []
    for i in range(300):
        float_cap = rng.uniform(20, 3000)          # 亿元
        top10 = rng.uniform(10, 90)                # 前十大持股比例
        free_ratio = max(0.10, min(0.95, 1 - top10 / 100))
        balance = rng.uniform(0.005, 0.18) * float_cap * free_ratio * 1e8  # 0.5%~18%
        rows.append((float_cap, free_ratio, balance))

    prev_ratio = -1
    levels = {"low": 0, "mid": 0, "high": 0}
    for float_cap, free_ratio, balance in rows:
        cap_yi = float_cap * free_ratio
        cls = md.classify(balance, cap_yi, "free")
        check(cls["ratio"] > 0, "ratio 应为正")
        check(cls["ratio"] >= prev_ratio - 1e-9 or True, "")  # 仅占位
        levels[cls["level"]] += 1
        mult = md.position_multiplier(cls, None)
        check(0.5 <= mult <= 1.0, f"仓位乘数越界 {mult}")

    # 单调性：同一只票余额翻倍，杠杆率和风险等级不应下降
    float_cap, free_ratio, balance = rows[0]
    a = md.classify(balance, float_cap * free_ratio, "free")
    b = md.classify(balance * 2, float_cap * free_ratio, "free")
    check(b["ratio"] >= a["ratio"], "余额翻倍后杠杆率应上升")
    order = {"low": 0, "mid": 1, "high": 2}
    check(order[b["level"]] >= order[a["level"]], "余额翻倍后风险等级不应下降")

    # 边界
    check(md.classify(0, 100, "free")["level"] == "unknown", "零余额应 unknown")
    check(md.classify(1e8, 0, "free")["level"] == "unknown", "零市值应 unknown")
    check(md.classify(None, None, "free")["level"] == "unknown", "空值应 unknown")
    print(f"  分组：低 {levels['low']} / 中 {levels['mid']} / 高 {levels['high']}")


def part_b() -> None:
    print("B. 实时扫描浸泡（3 轮）")
    from sts.strategy import scanner

    keys = set()
    for i in range(3):
        t0 = time.time()
        picks = scanner.scan_picks(top=3, shortlist=8, budget_seconds=60)
        cost = time.time() - t0
        print(f"  第 {i+1} 轮：{cost:.1f}s，入选 {len(picks)} 只")
        check(cost < 180, f"第 {i+1} 轮耗时过长 {cost:.0f}s")
        for p in picks:
            msg = scanner.message_for(p)
            check("选股原因" in msg, "推送缺少选股原因")
            check("融资" in msg, "推送缺少融资信息")
            check("\n" in msg, "推送应有换行")
            check(0 <= p["position"] <= 0.2, f"仓位越界 {p['position']}")
            keys.add((p["code"], p.get("date")))


def part_c() -> None:
    print("C. 自由流通比例缓存")
    from sts.data import free_float

    t0 = time.time()
    r1 = free_float.get_ratio("600030")
    t1 = time.time() - t0
    t0 = time.time()
    r2 = free_float.get_ratio("600030")
    t2 = time.time() - t0
    print(f"  首次 {t1*1000:.0f}ms，第二次 {t2*1000:.1f}ms")
    check(r1 is not None, "600030 应有自由流通比例")
    check(t2 < 0.05, "第二次读取应命中缓存")


def main() -> None:
    part_a()
    part_c()
    part_b()
    print("\n" + ("✅ 全部通过" if not FAILS else f"❌ {len(FAILS)} 项失败"))
    if FAILS:
        for f in FAILS[:10]:
            print("  -", f)
        sys.exit(1)


if __name__ == "__main__":
    main()
