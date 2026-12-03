# STS Web（React + FastAPI）

DESIGN.md 与 `design/stitch` 的 13 屏设计稿的落地实现。Streamlit 版（`run.sh`）仍然可用，
两者读写**同一份** `data/` 账本。

## 运行

```bash
# 一条命令：构建前端 + 启动接口与静态托管
./run_web.sh                      # http://127.0.0.1:8600
STS_PORT=8601 ./run_web.sh        # 换端口
```

开发模式（前端热更新，接口代理到 8600）：

```bash
cd web && pnpm install
pnpm dev                          # http://127.0.0.1:5173
# 另一个终端
.venv/bin/python -m sts.api       # http://127.0.0.1:8600
```

> `web/vite.config.ts` 已把 `/api` 代理到 `127.0.0.1:8600`；
> 换后端端口用 `STS_API_TARGET=http://127.0.0.1:8601 pnpm dev`。

## 结构

```
sts/api/                 FastAPI 接口层（只做协议转换，不重写业务）
  app.py                 应用装配、错误分层、SPA 托管
  cache.py               进程内 TTL 缓存（30s 行情）
  serializers.py         NaN/numpy/Timestamp → 合法 JSON
  routers/
    meta.py              健康检查 / 交易时段 / 全局搜索
    market.py            全球指数、行业板块、期货、K 线、分时、v2 信号
    stocks.py            批量报价、代码搜索
    accounts.py          持仓、组合概览、现金校准、持仓纠错
    trades.py            记账、流水、汇总、批量、分析、导出
    watchlist.py         自选（股票 / 场内 / 场外基金）
    funds.py             场外基金、净值刷新、底层债券穿透
    screener.py          红榜 / 黑榜 / 蓄势池
    monitor.py           机器人配置、启停、日志、股票池
    settings.py          账本状态、备份恢复、导入、AI 配置

web/src/
  components/            AppShell、Tabs、Drawer、ui 原子、charts、AutoFit、Icons
  pages/                 13 屏对应页面
  lib/                   http 客户端、api 封装、格式化与配色口径
  hooks/                 useAsync（loading / error / reload）
```

## 设计约束的落点

| DESIGN.md 规则 | 实现位置 |
|---|---|
| 红涨绿跌（A 股口径） | `lib/format.ts` 的 `toneOf` / `toneText`，全站唯一取色入口 |
| 金额不折行、放不下缩字号 | `components/AutoFit.tsx`：探针量真实文本宽度后二分收缩，下限 11px |
| 数字等宽右对齐 | `.tnum`（`font-variant-numeric: tabular-nums`）+ 表格 `align: 'right'` |
| 卡片无投影、1px 发丝线、12px 圆角 | `tailwind.config.ts` 的 `card` / `hairline` + `.card` 工具类 |
| 248px 深墨侧栏、64px 页头 | `AppShell.tsx`，`spacing.sidebar` / `spacing.header` |
| 1180–1439 紧凑档隐藏次要列 | `wide:` 断点（1440）+ `Column.compactHidden` |
| 图标全部内联 SVG、无图标字体 | `components/Icons.tsx`，1.5px 线性，`currentColor` |
| 全部简体中文、不用 emoji | 页面文案 |
| 旧链接不失效 | `App.tsx` 的 `LegacyRedirect`：`?page=` / `?view=` / `/overview` / `/holdings` / `/screener` |

## 与 Streamlit 版的关系

- 数据层完全共用：`sts/services`、`sts/data`、`sts/strategy` 一行未改地复用；
- 记账、现金、持仓纠错、导入、备份都走同一套服务函数与同一批校验；
- 接口层不 import 任何 `sts.ui.*` 页面模块（`tests/test_layering.py` 的约束继续成立）；
- 两边**不要同时开着写账本**，CSV 没有并发锁。

## 已知限制

- 债券页签（`/market?market=a&sub=bonds`）仍是占位：交易所债券行情需要单独数据源；
- 场外基金没有分时与 K 线，只有净值序列与季度穿透；
- 个股「行业」在腾讯行情源下会是空值（东财被限流时不会主动请求个股资料），界面按空值处理；
- 监控循环是进程内线程，API 进程与 `monitor_runner.py` 靠 `data/cache/monitor.lock` 互斥。
