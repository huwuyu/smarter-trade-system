from __future__ import annotations

from sts.paths import DATA_DIR

APP_TITLE = "STS · Smarter Trade System"

DEFAULT_SYMBOL = "600519"

DEFAULT_MODEL = "deepseek-chat"

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"

UP_COLOR = "#e5484d"

DOWN_COLOR = "#16a34a"

MA5_COLOR = "#3b82f6"

MA20_COLOR = "#f59e0b"

ADJUST_MAP = {"前复权": "qfq", "后复权": "hfq", "不复权": ""}

LOOKBACK_MIN, LOOKBACK_MAX, LOOKBACK_DEFAULT, LOOKBACK_STEP = 60, 1200, 250, 20

QUOTE_TTL_SECONDS = 30

PROFILE_TTL_SECONDS = 300

HISTORY_TTL_SECONDS = 86400

PORTFOLIO_DIR = DATA_DIR

PORTFOLIO_CSV = PORTFOLIO_DIR / "portfolio.csv"

PORTFOLIO_META = PORTFOLIO_DIR / "portfolio_meta.json"

TRADE_LOG_CSV = PORTFOLIO_DIR / "trade_log.csv"

CASH_LOG_CSV = PORTFOLIO_DIR / "cash_log.csv"

POSITION_ADJUSTMENT_CSV = PORTFOLIO_DIR / "position_adjustments.csv"

STOCK_UNIVERSE_CACHE = PORTFOLIO_DIR / "stock_universe.csv"

STOCK_UNIVERSE_TTL = 10 * 86400

PORTFOLIO_COLUMNS = [
    "代码", "名称", "持仓数量", "可用数量", "成本价", "现价", "市值",
    "浮动盈亏", "盈亏比例", "资产类型", "板块", "备注", "自选",
]

EDITABLE_PORTFOLIO_COLUMNS = ["代码", "持仓数量", "成本价"]
