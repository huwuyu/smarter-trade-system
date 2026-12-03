"""设置接口（S12）：账本状态、备份/恢复、AI 模型、显示与刷新偏好。

写操作保持与 Streamlit 版一致：导入前自动备份、AI Key 写回
``.streamlit/secrets.toml``（600 权限），不在日志里回显完整 Key。
"""
from __future__ import annotations

import shutil

import pandas as pd
from datetime import datetime
from typing import Any

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel

from sts.api.serializers import clean, num
from sts.paths import DATA_DIR

router = APIRouter(tags=["settings"])

BACKUP_ROOT = DATA_DIR / "backups"
LEDGER_FILES = ("portfolio.csv", "portfolio_meta.json", "trade_log.csv")


# ---------------------------------------------------------------------------
# 账本状态
# ---------------------------------------------------------------------------
@router.get("/settings/status")
def status() -> dict[str, Any]:
    """S12 顶部「账本状态」：文件、行数、更新时间、备份数。"""
    from sts.data.portfolio_store import load_portfolio, load_trade_log, portfolio_summary

    frame, meta = load_portfolio()
    trades = load_trade_log()
    summary = portfolio_summary(frame, meta) if frame is not None and len(frame) else {}

    files = []
    for name in LEDGER_FILES:
        path = DATA_DIR / name
        if path.exists():
            stat = path.stat()
            files.append({
                "name": name,
                "size": stat.st_size,
                "updated_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })

    backups = []
    if BACKUP_ROOT.exists():
        for path in sorted([p for p in BACKUP_ROOT.glob("*") if p.is_dir()], reverse=True)[:20]:
            backups.append({
                "id": path.name,
                "files": sorted(x.name for x in path.glob("*")),
            })

    # 「持仓」= 数量 > 0 的标的，与 /portfolio 的 counts.all 口径一致。
    # 不能用 ~自选 反推：既持仓又自选的标的会被漏掉（曾是 7 vs 9 的差异来源）。
    holdings = 0
    watched = 0
    if frame is not None and len(frame):
        watched = int(frame["自选"].fillna(False).astype(bool).sum())
        holdings = int((pd.to_numeric(frame["持仓数量"], errors="coerce") > 0).sum())

    return clean({
        "files": files,
        "backups": backups,
        "counts": {
            "holdings": holdings,
            "watched": watched,
            "trades": int(len(trades)) if trades is not None else 0,
        },
        "summary": {
            "total_assets": num(summary.get("total_assets"), 2),
            "cash": num(meta.get("available_cash"), 2),
            "as_of": meta.get("as_of"),
        },
    })


# ---------------------------------------------------------------------------
# 备份 / 恢复
# ---------------------------------------------------------------------------
@router.post("/settings/backup")
def backup() -> dict[str, Any]:
    from sts.services import importers

    path = importers.backup_ledger()
    return clean({"ok": True, "id": path.name, "path": str(path)})


@router.post("/settings/restore/{backup_id}")
def restore(backup_id: str) -> dict[str, Any]:
    """恢复某个备份；恢复前先把当前账本再备份一次，避免误操作不可逆。"""
    from sts.services import importers

    target = (BACKUP_ROOT / backup_id).resolve()
    try:
        target.relative_to(BACKUP_ROOT.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="备份标识不合法") from exc
    if not target.is_dir():
        raise HTTPException(status_code=404, detail=f"没有备份 {backup_id}")

    importers.backup_ledger()
    restored = []
    for name in LEDGER_FILES:
        source = target / name
        if source.exists():
            shutil.copy2(source, DATA_DIR / name)
            restored.append(name)
    return clean({"ok": True, "restored": restored, "id": backup_id})


# ---------------------------------------------------------------------------
# AI 模型
# ---------------------------------------------------------------------------
@router.get("/settings/ai")
def ai_config() -> dict[str, Any]:
    """返回当前生效的 AI 配置；Key 只回显掩码，不回传明文。"""
    from sts.services import app_settings

    key = app_settings.env_api_key()
    masked = ""
    if key:
        masked = key[:4] + "*" * max(0, len(key) - 8) + key[-4:] if len(key) > 8 else "*" * len(key)
    return clean({
        "configured": bool(key),
        "api_key_masked": masked,
        "base_url": app_settings.default_base_url(),
        "model": app_settings.default_model(),
    })


class AIPayload(BaseModel):
    api_key: str = ""
    base_url: str = ""
    model: str = ""


@router.put("/settings/ai")
def save_ai(payload: AIPayload) -> dict[str, Any]:
    from sts.services import app_settings

    app_settings.save_ai_secrets(payload.api_key, payload.base_url, payload.model)
    return clean({"ok": True})


# ---------------------------------------------------------------------------
# 导入
# ---------------------------------------------------------------------------
@router.post("/settings/import/{kind}")
async def import_file(kind: str, file: UploadFile = File(...), mode: str = "merge") -> dict[str, Any]:
    """导入持仓 / 流水 CSV 或 Excel。

    与页面版一致：**先备份再落盘**；导入流水只追加，不改持仓与现金；
    返回解析告警（如「有持仓数量但缺成本价」），由前端逐行展示。
    """
    import io

    from sts.data.portfolio_store import load_portfolio, load_trade_log
    from sts.services import importers
    from sts.core.constants import TRADE_LOG_CSV

    if kind not in ("positions", "trades"):
        raise HTTPException(status_code=422, detail="kind 只能是 positions 或 trades")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=422, detail="文件为空")

    try:
        frame = importers.read_table(io.BytesIO(raw), file.filename or "")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"无法解析文件：{exc}") from exc

    importers.backup_ledger()

    if kind == "positions":
        incoming, issues = importers.normalize_positions(frame)
        old, meta = load_portfolio()
        merged = importers.merge_positions(old, incoming, mode=mode)
        importers.save_positions(merged, meta)
        return clean({
            "ok": True, "kind": kind, "mode": mode,
            "imported": int(len(incoming)), "issues": issues,
        })

    incoming, issues = importers.normalize_trades(frame)
    existing = load_trade_log()
    merged, added, duplicates = importers.merge_trades(existing, incoming)
    merged.to_csv(TRADE_LOG_CSV, index=False, encoding="utf-8")
    return clean({
        "ok": True, "kind": kind, "mode": mode,
        "imported": int(len(incoming)), "added": added,
        "duplicates": duplicates, "issues": issues,
    })
