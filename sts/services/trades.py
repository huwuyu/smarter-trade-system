"""交易记账：用「买入/卖出流水」驱动持仓、成本、现金与已实现盈亏。

为什么不再让用户直接改持仓数量/金额：
- 直接改表没有审计轨迹，事后无法复盘"为什么买、为什么卖、成本怎么来的"；
- 买卖会同时影响持仓、成本、可用数量、现金和已实现盈亏，手工改很容易漏项。

本模块把这几件事收在一个入口：

    TradeBook.record(code, side, price, qty, ...)
        -> 更新 portfolio.csv（数量/成本/可用/现金）
        -> 追加 trade_log.csv（含手续费、已实现盈亏、备注）

设计约束：
- 只做增量记账，不重放全部历史（现有持仓可能来自券商导入，没有完整流水）；
- 卖出必须有足够持仓/可用数量，拒绝超卖；
- A 股 T+1：当日买入不计入「可用数量」，历史买入直接计入；
- 现金变化记在 ``portfolio_meta.json`` 的 ``available_cash``，允许为负并提示。
"""
from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from sts.data.portfolio_store import (
    _clean_stock_code,
    _empty_portfolio,
    load_trade_log,
    normalize_portfolio,
)
from sts.paths import DATA_DIR

TRADE_COLUMNS = [
    "日期", "时间", "代码", "名称", "方向", "价格", "数量", "金额", "手续费", "实现盈亏", "备注",
]
SIDE_BUY = "买入"
SIDE_SELL = "卖出"
_SIDE_MAP = {
    "买入": SIDE_BUY, "buy": SIDE_BUY, "b": SIDE_BUY, "加仓": SIDE_BUY,
    "卖出": SIDE_SELL, "sell": SIDE_SELL, "s": SIDE_SELL, "减仓": SIDE_SELL,
}


class TradeError(ValueError):
    """可展示给用户的记账错误（不是程序异常）。"""


def _f(value: Any) -> Optional[float]:
    try:
        if value is None or str(value).strip() in ("", "-", "--", "nan", "None"):
            return None
        f = float(value)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _side(value: Any) -> str:
    key = str(value or "").strip().lower()
    side = _SIDE_MAP.get(key)
    if not side:
        raise TradeError("方向只能是「买入」或「卖出」。")
    return side


def _trade_time(value: Any) -> str:
    if value in (None, ""):
        return ""
    text = str(value).strip()
    try:
        datetime.strptime(text, "%H:%M")
    except ValueError as exc:
        raise TradeError(f"成交时间格式应为 HH:MM：{value}") from exc
    return text


def _trade_date(value: Any) -> date:
    if value in (None, ""):
        return date.today()
    try:
        ts = pd.Timestamp(value)
    except Exception as exc:  # noqa: BLE001
        raise TradeError(f"日期格式不正确：{value}") from exc
    if pd.isna(ts):
        raise TradeError(f"日期格式不正确：{value}")
    day = ts.date()
    if day > date.today():
        raise TradeError("交易日期不能晚于今天。")
    return day


@dataclass
class TradeBook:
    """持仓 + 交易流水的本地账本（默认锚定 data/ 目录）。"""

    root: Path = DATA_DIR

    @property
    def portfolio_csv(self) -> Path:
        return Path(self.root) / "portfolio.csv"

    @property
    def meta_path(self) -> Path:
        return Path(self.root) / "portfolio_meta.json"

    @property
    def trade_csv(self) -> Path:
        return Path(self.root) / "trade_log.csv"

    # -- 读写 ---------------------------------------------------------------
    def load(self) -> Tuple[pd.DataFrame, Dict[str, Any]]:
        if self.portfolio_csv.exists():
            try:
                df = pd.read_csv(self.portfolio_csv, dtype={"代码": str})
            except Exception:  # noqa: BLE001
                df = _empty_portfolio()
        else:
            df = _empty_portfolio()
        meta: Dict[str, Any] = {}
        if self.meta_path.exists():
            try:
                meta = json.loads(self.meta_path.read_text("utf-8"))
            except Exception:  # noqa: BLE001
                meta = {}
        return normalize_portfolio(df), meta

    def _save(self, df: pd.DataFrame, meta: Dict[str, Any]) -> None:
        Path(self.root).mkdir(parents=True, exist_ok=True)
        normalize_portfolio(df).to_csv(self.portfolio_csv, index=False, encoding="utf-8")
        self.meta_path.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def history(
        self,
        *,
        start: Any = None,
        end: Any = None,
        code: str = "",
        side: str = "",
    ) -> pd.DataFrame:
        df = load_trade_log(self.trade_csv)
        if df.empty:
            return df
        if start not in (None, ""):
            df = df[df["日期"] >= pd.Timestamp(start).normalize()]
        if end not in (None, ""):
            df = df[df["日期"] <= pd.Timestamp(end).normalize()]
        if code:
            clean = _clean_stock_code(code)
            if clean:
                df = df[df["代码"].astype(str).str.zfill(6) == clean]
        if side:
            try:
                df = df[df["方向"] == _side(side)]
            except TradeError:
                pass
        return df.sort_values("日期", ascending=False).reset_index(drop=True)

    def settle_available(self) -> int:
        """按 T+1 结转可用数量：把「昨天及更早买入」的部分恢复为可卖。

        返回修改的行数。只上调、不下调，避免覆盖用户手工设置（如质押/冻结）。
        """
        trades = load_trade_log(self.trade_csv)
        today_buys: Dict[str, float] = {}
        if not trades.empty:
            today = date.today()
            recent = trades[
                (trades["方向"] == SIDE_BUY)
                & (trades["日期"].dt.date == today)
            ]
            for code, group in recent.groupby("代码"):
                today_buys[str(code).zfill(6)] = float(group["数量"].fillna(0).sum())
        df, meta = self.load()
        if df.empty:
            return 0
        changed = 0
        for idx, row in df.iterrows():
            qty = _f(row.get("持仓数量")) or 0.0
            if qty <= 0:
                continue
            code = str(row.get("代码") or "").zfill(6)
            expected = max(0.0, qty - today_buys.get(code, 0.0))
            current = _f(row.get("可用数量"))
            if current is None or current < expected:
                df.at[idx, "可用数量"] = expected
                changed += 1
        if changed:
            self._save(df, meta)
        return changed

    # -- 记账 ---------------------------------------------------------------
    def record(
        self,
        code: str,
        side: str,
        price: Any,
        qty: Any,
        *,
        name: str = "",
        trade_date: Any = None,
        trade_time: Any = None,
        fee: Any = 0.0,
        note: str = "",
        asset_type: str = "",
    ) -> Dict[str, Any]:
        clean = _clean_stock_code(code)
        if not clean:
            raise TradeError("股票代码必须是 6 位数字。")
        direction = _side(side)
        px = _f(price)
        quantity = _f(qty)
        fees = _f(fee) or 0.0
        if px is None or px <= 0:
            raise TradeError("成交价格必须大于 0。")
        if quantity is None or quantity <= 0:
            raise TradeError("成交数量必须大于 0。")
        if fees < 0:
            raise TradeError("手续费不能为负。")
        day = _trade_date(trade_date)
        time_text = _trade_time(trade_time)
        df, meta = self.load()
        today = date.today()

        # 定位/创建标的行
        match = df.index[df["代码"].astype(str).str.zfill(6) == clean].tolist()
        if match:
            idx = match[0]
            row = df.loc[idx].copy()
        else:
            if direction == SIDE_SELL:
                raise TradeError(f"{clean} 当前没有持仓，不能卖出。")
            row = pd.Series({col: None for col in df.columns}, dtype=object)
            row["代码"] = clean
            row["持仓数量"] = 0.0
            row["可用数量"] = 0.0
            row["成本价"] = 0.0
            row["资产类型"] = str(asset_type or "股票").strip() or "股票"
            row["板块"] = "—"
            df.loc[len(df), :] = row
            idx = df.index[-1]
            row = df.loc[idx].copy()

        old_qty = _f(row.get("持仓数量")) or 0.0
        old_cost = _f(row.get("成本价")) or 0.0
        old_avail_raw = _f(row.get("可用数量"))
        old_avail = old_qty if old_avail_raw is None else old_avail_raw
        price_now = px
        realized = 0.0
        cash = _f(meta.get("available_cash")) or 0.0

        if direction == SIDE_BUY:
            if old_qty > 0 and old_cost <= 0:
                raise TradeError(
                    f"{row.get('名称') or clean} 已有持仓但成本价为 0，"
                    "请先在「持仓校正」里补成本价，再记账。"
                )
            new_qty = old_qty + quantity
            new_cost = (
                (old_qty * old_cost + quantity * price_now + fees) / new_qty
                if new_qty else 0.0
            )
            # T+1：当日买入不算可用；补记历史买入视为已结算
            add_avail = quantity if day < today else 0.0
            new_avail = old_avail + add_avail
            cash -= quantity * price_now + fees
        else:
            if quantity > old_qty + 1e-6:
                raise TradeError(
                    f"卖出 {quantity:g} 股超过持仓 {old_qty:g} 股。"
                )
            if quantity > old_avail + 1e-6:
                raise TradeError(
                    f"卖出 {quantity:g} 股超过可用 {old_avail:g} 股（T+1 当日买入不可卖）。"
                )
            new_qty = max(0.0, old_qty - quantity)
            new_cost = old_cost if new_qty > 0 else 0.0
            new_avail = max(0.0, min(old_avail - quantity, new_qty))
            realized = (price_now - old_cost) * quantity - fees if old_cost > 0 else 0.0
            cash += quantity * price_now - fees

        row["代码"] = clean
        row["名称"] = str(name or row.get("名称") or clean).strip() or clean
        row["持仓数量"] = new_qty
        row["可用数量"] = new_avail
        row["成本价"] = round(new_cost, 4)
        row["现价"] = round(price_now, 4)
        row["市值"] = round(new_qty * price_now, 2)
        row["浮动盈亏"] = round((price_now - new_cost) * new_qty, 2) if new_qty else 0.0
        row["盈亏比例"] = (
            round((price_now / new_cost - 1) * 100, 2) if new_qty and new_cost > 0 else 0.0
        )
        row["自选"] = bool(new_qty <= 0)
        if new_qty <= 0:
            row["成本价"] = 0.0
            row["可用数量"] = 0.0
            if direction == SIDE_SELL and "清仓" not in str(row.get("备注") or ""):
                row["备注"] = (str(row.get("备注") or "") + " 已清仓").strip()
        df.loc[idx, :] = row

        meta = dict(meta)
        meta.update(_recalc_meta(df, meta, cash=cash, source="交易记账"))
        self._save(df, meta)

        trade = {
            "日期": day.isoformat(),
            "时间": time_text,
            "代码": clean,
            "名称": row["名称"],
            "方向": direction,
            "价格": round(price_now, 4),
            "数量": round(quantity, 4),
            "金额": round(quantity * price_now, 2),
            "手续费": round(fees, 2),
            "实现盈亏": round(realized, 2),
            "备注": str(note or "").strip(),
        }
        self._append_trade(trade)
        return {
            "ok": True,
            "trade": trade,
            "realized": round(realized, 2),
            "cash": round(cash, 2),
            "position": round(new_qty, 4),
            "cost": round(new_cost, 4),
            "message": _message(trade, new_qty, cash),
        }

    def delete_trade(self, index: int) -> Dict[str, Any]:
        """删除一条流水（仅流水，不改持仓/现金）。"""
        df = load_trade_log(self.trade_csv)
        if index not in df.index:
            raise TradeError("没有找到该交易记录。")
        row = df.loc[index].copy()
        df = df.drop(index=index).reset_index(drop=True)
        Path(self.root).mkdir(parents=True, exist_ok=True)
        df.to_csv(self.trade_csv, index=False, encoding="utf-8")
        return {str(k): (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in row.items()}

    def record_many(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """批量记账：先在临时目录全部试算，全部成功后再替换真实账本。

        任一行失败时真实文件不变；成功时一次性替换 portfolio/meta/trade_log。
        """
        if not rows:
            return []
        with tempfile.TemporaryDirectory(prefix="sts_trade_batch_") as td:
            tmp = Path(td)
            for name in ("portfolio.csv", "portfolio_meta.json", "trade_log.csv"):
                src = Path(self.root) / name
                if src.exists():
                    shutil.copy2(src, tmp / name)
            book = TradeBook(tmp)
            results: List[Dict[str, Any]] = []
            for idx, row in enumerate(rows, 1):
                try:
                    results.append(book.record(
                        row.get("code"), row.get("side"), row.get("price"), row.get("qty"),
                        name=str(row.get("name") or ""),
                        trade_date=row.get("trade_date"),
                        trade_time=row.get("trade_time"),
                        fee=row.get("fee") or 0.0,
                        asset_type=row.get("asset_type") or "",
                        note=str(row.get("note") or ""),
                    ))
                except TradeError as exc:
                    raise TradeError(f"第 {idx} 行：{exc}") from exc
                except Exception as exc:  # noqa: BLE001
                    raise TradeError(f"第 {idx} 行记账失败：{exc}") from exc
            for name in ("portfolio.csv", "portfolio_meta.json", "trade_log.csv"):
                src = tmp / name
                if not src.exists():
                    continue
                dst = Path(self.root) / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                staged = dst.with_name(dst.name + ".tmp")
                shutil.copy2(src, staged)
                os.replace(staged, dst)
            return results

    def _append_trade(self, trade: Dict[str, Any]) -> None:
        """整表重写而不是直接 append：旧文件可能没有「手续费」列。"""
        Path(self.root).mkdir(parents=True, exist_ok=True)
        existing = load_trade_log(self.trade_csv)
        if existing.empty:
            existing = pd.DataFrame(columns=TRADE_COLUMNS)
        for col in TRADE_COLUMNS:
            if col not in existing.columns:
                existing[col] = 0.0 if col in ("价格", "数量", "金额", "手续费", "实现盈亏") else ""
        new_row = pd.DataFrame([{col: trade.get(col, "") for col in TRADE_COLUMNS}])
        merged = pd.concat([existing[TRADE_COLUMNS], new_row], ignore_index=True)
        merged.to_csv(self.trade_csv, index=False, encoding="utf-8")


def _message(trade: Dict[str, Any], position: float, cash: float) -> str:
    action = "买入" if trade["方向"] == SIDE_BUY else "卖出"
    text = (
        f"已记录{action} {trade['名称']}（{trade['代码']}）"
        f" {trade['数量']:g} 股 @ {trade['价格']:.3f}，金额 {trade['金额']:,.2f}"
    )
    if trade["方向"] == SIDE_SELL:
        text += f"，实现盈亏 {trade['实现盈亏']:+,.2f}"
    text += f"；剩余持仓 {position:g} 股，可用现金 {cash:,.2f}"
    if cash < 0:
        text += "（可用现金为负，请核对入金/账户资金）"
    return text


def _recalc_meta(
    df: pd.DataFrame,
    meta: Dict[str, Any],
    *,
    cash: float,
    source: str,
) -> Dict[str, Any]:
    market_value = float(df["市值"].fillna(0).sum()) if not df.empty else 0.0
    if not df.empty and df["浮动盈亏"].notna().any():
        floating_pnl = float(df["浮动盈亏"].fillna(0).sum())
    else:
        cost = float((df["持仓数量"].fillna(0) * df["成本价"].fillna(0)).sum()) if not df.empty else 0.0
        floating_pnl = market_value - cost
    other_assets = _f(meta.get("other_assets"))
    if other_assets is None:
        total_hint = _f(meta.get("total_assets")) or (market_value + cash)
        other_assets = max(total_hint - market_value - cash, 0.0)
    return {
        "market_value": round(market_value, 2),
        "floating_pnl": round(floating_pnl, 2),
        "available_cash": round(cash, 2),
        "other_assets": round(float(other_assets), 2),
        "total_assets": round(market_value + cash + float(other_assets), 2),
        "source": source,
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


# ---------------------------------------------------------------------------
# 统计
# ---------------------------------------------------------------------------
def summarize(trades: pd.DataFrame) -> Dict[str, Any]:
    """买入/卖出金额、手续费、已实现盈亏、胜率。"""
    if trades is None or trades.empty:
        return {
            "count": 0, "buy_count": 0, "sell_count": 0,
            "buy_amount": 0.0, "sell_amount": 0.0, "fees": 0.0,
            "realized": 0.0, "win_count": 0, "loss_count": 0, "win_rate": None,
        }
    buys = trades[trades["方向"] == SIDE_BUY]
    sells = trades[trades["方向"] == SIDE_SELL]
    realized = float(sells["实现盈亏"].fillna(0).sum()) if not sells.empty else 0.0
    profit = sells[sells["实现盈亏"].fillna(0) > 0] if not sells.empty else sells
    loss = sells[sells["实现盈亏"].fillna(0) < 0] if not sells.empty else sells
    closed = len(profit) + len(loss)
    return {
        "count": int(len(trades)),
        "buy_count": int(len(buys)),
        "sell_count": int(len(sells)),
        "buy_amount": round(float((buys["金额"].fillna(0) + buys["手续费"].fillna(0)).sum()), 2),
        "sell_amount": round(float((sells["金额"].fillna(0) - sells["手续费"].fillna(0)).sum()), 2),
        "fees": round(float(trades["手续费"].fillna(0).sum()), 2),
        "realized": round(realized, 2),
        "win_count": int(len(profit)),
        "loss_count": int(len(loss)),
        "win_rate": round(len(profit) / closed * 100, 1) if closed else None,
    }


def by_code(trades: pd.DataFrame) -> pd.DataFrame:
    if trades is None or trades.empty:
        return pd.DataFrame(columns=["代码", "名称", "买入金额", "卖出金额", "实现盈亏", "笔数", "最近交易"])
    rows: List[Dict[str, Any]] = []
    for code, group in trades.groupby("代码", sort=False):
        buys = group[group["方向"] == SIDE_BUY]
        sells = group[group["方向"] == SIDE_SELL]
        rows.append({
            "代码": str(code).zfill(6),
            "名称": str(group["名称"].dropna().iloc[-1]) if group["名称"].notna().any() else "",
            "买入金额": round(float((buys["金额"].fillna(0) + buys["手续费"].fillna(0)).sum()), 2),
            "卖出金额": round(float((sells["金额"].fillna(0) - sells["手续费"].fillna(0)).sum()), 2),
            "实现盈亏": round(float(sells["实现盈亏"].fillna(0).sum()), 2),
            "笔数": int(len(group)),
            "最近交易": group["日期"].max().date() if pd.notna(group["日期"].max()) else None,
        })
    return pd.DataFrame(rows).sort_values("实现盈亏", ascending=True).reset_index(drop=True)


def by_month(trades: pd.DataFrame) -> pd.DataFrame:
    if trades is None or trades.empty:
        return pd.DataFrame(columns=["月份", "买入金额", "卖出金额", "实现盈亏", "笔数"])
    working = trades.copy()
    working["月份"] = working["日期"].dt.strftime("%Y-%m")
    rows: List[Dict[str, Any]] = []
    for month, group in working.groupby("月份", sort=False):
        buys = group[group["方向"] == SIDE_BUY]
        sells = group[group["方向"] == SIDE_SELL]
        rows.append({
            "月份": month,
            "买入金额": round(float((buys["金额"].fillna(0) + buys["手续费"].fillna(0)).sum()), 2),
            "卖出金额": round(float((sells["金额"].fillna(0) - sells["手续费"].fillna(0)).sum()), 2),
            "实现盈亏": round(float(sells["实现盈亏"].fillna(0).sum()), 2),
            "笔数": int(len(group)),
        })
    return pd.DataFrame(rows).sort_values("月份", ascending=False).reset_index(drop=True)


def guess_name(code: str) -> str:
    """优先从持仓表拿名称，其次从本地搜索联想解析，拿不到就返回代码。"""
    clean = _clean_stock_code(code)
    if not clean:
        return str(code or "")
    try:
        from sts.data.portfolio_store import load_portfolio

        df, _meta = load_portfolio()
        matched = df[df["代码"].astype(str).str.zfill(6) == clean]
        if not matched.empty:
            name = str(matched.iloc[0].get("名称") or "").strip()
            if name and name != clean:
                return name
    except Exception:  # noqa: BLE001
        pass
    try:
        import re

        from sts.data.universe import _stock_search_suggestions

        for label, value in _stock_search_suggestions(clean):
            if str(value) != clean:
                continue
            text = str(label)
            if " · " in text:
                text = text.split(" · ", 1)[1]
            text = re.sub(r"\s*\d{6}\s*$", "", text).strip()
            if text:
                return text
    except Exception:  # noqa: BLE001
        pass
    return clean
