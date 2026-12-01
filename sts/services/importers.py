"""持仓 / 交易流水的导入、校验、去重与备份。

参考 PA_Agent 的做法：先把外部文件**标准化 + 预览 + 校验**，再入库；
不同券商的列名不一致，所以支持列名映射；重复流水按业务键去重；
每次导入前自动备份 ``data/`` 下的账本文件。
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from sts.data.portfolio_store import (
    _clean_stock_code,
    normalize_portfolio,
    save_portfolio,
)
from sts.paths import DATA_DIR
from sts.services.trades import TRADE_COLUMNS

TRADE_ALIASES: Dict[str, Tuple[str, ...]] = {
    "日期": ("日期", "成交日期", "交易日期", "date", "trade_date"),
    "时间": ("时间", "成交时间", "交易时间", "time"),
    "代码": ("代码", "证券代码", "股票代码", "symbol", "code", "证券编码"),
    "名称": ("名称", "证券名称", "股票名称", "name", "证券简称"),
    "方向": ("方向", "买卖", "买卖方向", "操作", "side", "direction", "交易方向"),
    "价格": ("价格", "成交价", "成交价格", "均价", "price", "成交均价"),
    "数量": ("数量", "成交数量", "股数", "quantity", "qty", "volume"),
    "手续费": ("手续费", "佣金", "费用", "fee", "commission"),
    "实现盈亏": ("实现盈亏", "盈亏", "已实现盈亏", "pnl", "realized", "profit"),
    "备注": ("备注", "说明", "note", "memo"),
}

POSITION_ALIASES: Dict[str, Tuple[str, ...]] = {
    "代码": ("代码", "证券代码", "股票代码", "symbol", "code", "证券编码"),
    "名称": ("名称", "证券名称", "股票名称", "name", "证券简称"),
    "持仓数量": ("持仓数量", "数量", "股票余额", "当前数量", "持股数量", "quantity", "qty"),
    "成本价": ("成本价", "成本", "摊薄成本价", "持仓成本", "cost", "avg_price"),
    "现价": ("现价", "最新价", "市价", "price", "current_price"),
    "板块": ("板块", "行业", "所属行业", "sector", "industry"),
    "自选": ("自选", "关注", "watch", "watchlist"),
}

_SIDE = {
    "买入": "买入", "买": "买入", "buy": "买入", "b": "买入",
    "卖出": "卖出", "卖": "卖出", "sell": "卖出", "s": "卖出",
}


def read_table(data: Any, filename: str = "") -> pd.DataFrame:
    """读取 CSV/Excel；CSV 自动尝试 utf-8-sig / gbk。"""
    name = str(filename or getattr(data, "name", "")).lower()
    if name.endswith((".xlsx", ".xls")):
        return pd.read_excel(data, dtype=str)
    if hasattr(data, "seek"):
        data.seek(0)
    last: Optional[Exception] = None
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            if hasattr(data, "seek"):
                data.seek(0)
            return pd.read_csv(data, dtype=str, encoding=encoding)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise ValueError(f"CSV 读取失败：{last}")


def _norm_col(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).strip().lower()


def resolve_mapping(
    frame: pd.DataFrame,
    aliases: Dict[str, Tuple[str, ...]],
    overrides: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, str], List[str]]:
    """返回 ``{标准列: 源列}`` 与缺失的必填列。"""
    actual = {_norm_col(c): c for c in frame.columns}
    mapping: Dict[str, str] = {}
    overrides = overrides or {}
    for canonical, names in aliases.items():
        source = overrides.get(canonical) or ""
        if source and source in frame.columns:
            mapping[canonical] = source
            continue
        for alias in names:
            hit = actual.get(_norm_col(alias))
            if hit:
                mapping[canonical] = hit
                break
    return mapping, [c for c in aliases if c not in mapping]


def _value(row: pd.Series, mapping: Dict[str, str], key: str) -> Any:
    source = mapping.get(key)
    return row.get(source) if source else None


def _num(value: Any) -> Optional[float]:
    try:
        text = str(value).replace(",", "").replace("¥", "").strip()
        if text in ("", "-", "--", "nan", "None", "null"):
            return None
        return float(text)
    except (TypeError, ValueError):
        return None


def normalize_trades(
    frame: pd.DataFrame,
    mapping: Optional[Dict[str, str]] = None,
) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """把外部流水标准化；返回 (合法行, 问题列表)。"""
    mapping = mapping or resolve_mapping(frame, TRADE_ALIASES)[0]
    rows: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []
    for idx, raw in frame.iterrows():
        line = int(idx) + 2  # 含表头，给用户看 Excel 行号
        date_raw = _value(raw, mapping, "日期")
        code = _clean_stock_code(_value(raw, mapping, "代码"))
        side_raw = str(_value(raw, mapping, "方向") or "").strip().lower()
        side = _SIDE.get(side_raw)
        price = _num(_value(raw, mapping, "价格"))
        qty = _num(_value(raw, mapping, "数量"))
        problems = []
        if not code:
            problems.append("代码缺失/非法")
        if not side:
            problems.append(f"方向无法识别：{side_raw or '空'}")
        if price is None or price <= 0:
            problems.append("价格必须大于 0")
        if qty is None or qty <= 0:
            problems.append("数量必须大于 0")
        try:
            day = pd.to_datetime(str(date_raw).strip()[:10], errors="coerce")
            if pd.isna(day):
                raise ValueError
        except Exception:  # noqa: BLE001
            day = pd.NaT
            problems.append(f"日期无法识别：{date_raw}")
        if problems:
            issues.append({"行": line, "问题": "；".join(problems)})
            continue
        fee = _num(_value(raw, mapping, "手续费")) or 0.0
        realized = _num(_value(raw, mapping, "实现盈亏"))
        time_raw = str(_value(raw, mapping, "时间") or "").strip()[:5]
        if time_raw and not re.fullmatch(r"[0-2]\d:[0-5]\d", time_raw):
            time_raw = ""
        amount = price * qty
        rows.append({
            "日期": day.strftime("%Y-%m-%d"),
            "时间": time_raw,
            "代码": code,
            "名称": str(_value(raw, mapping, "名称") or code).strip() or code,
            "方向": side,
            "价格": round(price, 4),
            "数量": round(qty, 4),
            "金额": round(amount, 2),
            "手续费": round(fee, 2),
            "实现盈亏": round(realized, 2) if realized is not None else 0.0,
            "备注": str(_value(raw, mapping, "备注") or "").strip(),
        })
    clean = pd.DataFrame(rows, columns=TRADE_COLUMNS)
    return clean, issues


def normalize_positions(
    frame: pd.DataFrame,
    mapping: Optional[Dict[str, str]] = None,
) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    mapping = mapping or resolve_mapping(frame, POSITION_ALIASES)[0]
    rows: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []
    seen: Dict[str, int] = {}
    for idx, raw in frame.iterrows():
        line = int(idx) + 2
        code = _clean_stock_code(_value(raw, mapping, "代码"))
        if not code:
            issues.append({"行": line, "问题": "代码缺失/非法"})
            continue
        if code in seen:
            issues.append({"行": line, "问题": f"代码重复（与第 {seen[code]} 行）"})
            continue
        seen[code] = line
        qty = _num(_value(raw, mapping, "持仓数量"))
        cost = _num(_value(raw, mapping, "成本价"))
        if qty is not None and qty < 0:
            issues.append({"行": line, "问题": "持仓数量不能为负"})
            continue
        if qty and qty > 0 and (cost is None or cost <= 0):
            issues.append({"行": line, "问题": "有持仓数量时必须填成本价"})
            continue
        rows.append({
            "代码": code,
            "名称": str(_value(raw, mapping, "名称") or code).strip() or code,
            "持仓数量": qty or 0.0,
            "成本价": cost or 0.0,
            "现价": _num(_value(raw, mapping, "现价")) or 0.0,
            "板块": str(_value(raw, mapping, "板块") or "—").strip() or "—",
            "自选": (qty or 0) <= 0,
        })
    clean = pd.DataFrame(rows)
    if not clean.empty:
        clean = normalize_portfolio(clean)
    return clean, issues


def merge_positions(
    existing: pd.DataFrame,
    incoming: pd.DataFrame,
    mode: str = "merge",
) -> pd.DataFrame:
    """覆盖模式直接用导入表；合并模式按代码更新，保留未出现的持仓。"""
    if mode == "replace" or existing is None or existing.empty:
        return normalize_portfolio(incoming)
    base = existing.copy()
    for _, row in incoming.iterrows():
        code = str(row.get("代码") or "").zfill(6)
        match = base.index[base["代码"].astype(str).str.zfill(6) == code].tolist()
        if match:
            idx = match[0]
            for key in ("名称", "持仓数量", "成本价", "现价", "板块"):
                value = row.get(key)
                if key in ("名称", "板块") and not str(value or "").strip():
                    continue
                if value is not None and not (isinstance(value, float) and pd.isna(value)):
                    base.at[idx, key] = value
            base.at[idx, "自选"] = bool(float(row.get("持仓数量") or 0) <= 0)
        else:
            base = pd.concat([base, pd.DataFrame([row])], ignore_index=True)
    return normalize_portfolio(base)


def trade_key(row: Dict[str, Any]) -> str:
    return "|".join([
        str(row.get("日期") or "")[:10],
        str(row.get("代码") or "").zfill(6),
        str(row.get("方向") or ""),
        f"{float(row.get('价格') or 0):.4f}",
        f"{float(row.get('数量') or 0):.4f}",
    ])


def merge_trades(
    existing: pd.DataFrame,
    incoming: pd.DataFrame,
) -> Tuple[pd.DataFrame, int, int]:
    """返回 (合并后的流水, 新增行数, 重复行数)。"""
    base = existing.copy() if existing is not None else pd.DataFrame(columns=TRADE_COLUMNS)
    keys = {trade_key(r) for r in base.to_dict("records")}
    added = 0
    duplicates = 0
    rows = []
    for _, row in incoming.iterrows():
        record = {col: row.get(col, "") for col in TRADE_COLUMNS}
        key = trade_key(record)
        if key in keys:
            duplicates += 1
            continue
        keys.add(key)
        rows.append(record)
        added += 1
    if rows:
        base = pd.concat([base, pd.DataFrame(rows)[TRADE_COLUMNS]], ignore_index=True)
    return base, added, duplicates


def backup_ledger(root: Optional[Path] = None) -> Path:
    """把持仓/流水/meta 备份到 ``data/backups/<时间戳>/``。"""
    base = Path(root) if root else DATA_DIR
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = base / "backups" / stamp
    target.mkdir(parents=True, exist_ok=True)
    for name in ("portfolio.csv", "portfolio_meta.json", "trade_log.csv"):
        source = base / name
        if source.exists():
            shutil.copy2(source, target / name)
    return target


def save_positions(
    df: pd.DataFrame,
    meta: Dict[str, Any],
    *,
    root: Optional[Path] = None,
) -> None:
    """保存持仓并重算 meta（与 UI 的 _save_portfolio_data 口径一致，但不联网）。"""
    base = Path(root) if root else DATA_DIR
    new_df = normalize_portfolio(df)
    if new_df.empty:
        cash = _num(meta.get("available_cash")) or 0.0
        other = _num(meta.get("other_assets")) or 0.0
        updated = dict(meta)
        updated.update({
            "market_value": 0.0, "floating_pnl": 0.0,
            "available_cash": cash, "other_assets": other,
            "total_assets": cash + other, "source": "持仓导入",
            "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
        })
        save_portfolio(new_df, updated)
        return
    market_value = float(new_df["市值"].fillna(0).sum())
    floating = float(new_df["浮动盈亏"].fillna(0).sum())
    cash = _num(meta.get("available_cash")) or 0.0
    other = _num(meta.get("other_assets"))
    if other is None:
        total_hint = _num(meta.get("total_assets")) or (market_value + cash)
        other = max(total_hint - market_value - cash, 0.0)
    updated = dict(meta)
    updated.update({
        "market_value": round(market_value, 2),
        "floating_pnl": round(floating, 2),
        "available_cash": round(cash, 2),
        "other_assets": round(float(other), 2),
        "total_assets": round(market_value + cash + float(other), 2),
        "source": "持仓导入",
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
    })
    save_portfolio(new_df, updated)
