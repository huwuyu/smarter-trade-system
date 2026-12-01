# 用统一假设评估 PA_Agent 的决策记录

> 目的：把「作者说买卖点很好」变成可复现的数字。工具只读 PA_Agent 的记录格式，
> 不调用它的模型、不依赖 PyQt，也不改动它的代码。

## 为什么不是直接用它的 replayer

`pa_agent/demo/replayer.py` 是 PyQt6 的 UI 回放器：它把一份保存好的 `AnalysisRecord`
按时间重新“流”到界面里，**不产生交易结果**，也不能 headless 跑。真正有价值的资产是
它的记录格式：

- `trade_records/{symbol}_{tf}.csv`：每笔计划的 `order_type / entry / stop / TP1 / TP2 /
  direction / terminal_node` 等 52 列；
- `records/pending/*.json`：完整诊断与决策 JSON（含发给模型的 K 线）。

本工具复用前者，再配一份独立的 K 线，就能按统一规则撮合。

## 需要准备什么

1. **决策记录**：PA_Agent 目录下的 `trade_records/*.csv`（目录或单个文件）。
2. **K 线**：一个目录，每只票一个 CSV，文件名包含代码即可（如 `XAUUSDm_15m.csv`），
   列名支持 `date/time/datetime` + `open/high/low/close`（大小写不敏感）。
   K 线必须覆盖决策时刻**之后**的若干根，否则只能判为 `no_bars`。

## 执行假设（固定，不因结果调整）

- 信号在决策 K 线收盘后产生，从下一根开始撮合；
- 市价单：下一根开盘；限价单：价格触及才成交；突破单：价格越过才成交；
- 同一根内同时触及止损与目标 → **按止损处理**；
- 超时（默认 10 根）未触发 → 按收盘平仓；
- 成本按往返 bps 从 R 中扣除；默认 2bps。

这些假设偏保守，目的是**可比**，不是复刻作者的成交。

## 怎么跑

```bash
cd sts

# 先自检（合成数据，不需要 PA_Agent）
.venv/bin/python tools/pa_agent_eval.py --demo

# 评估真实记录
.venv/bin/python tools/pa_agent_eval.py \
  --records /path/to/PA_Agent/trade_records \
  --bars-dir /path/to/bars \
  --timeout 10 --cost-bps 2 --tp tp1 \
  --out reports/pa_agent_eval.md
```

输出：整体成交率、胜率、平均 R、盈亏比、最大回撤、止损/目标/超时占比，按单型与方向拆分，
并在 JSON 里保留每一笔的 R 与退出原因。

## 怎么读

- **成交率**低说明大量计划从未触发，不能只统计成交的单（会高估）；
- **平均 R** 是核心：胜率高但 R 小，长期仍可能亏；
- **最大回撤（R）** 比胜率更能反映“能不能拿得住”；
- 同一段行情让模型重跑多次时，用 `run_id` 区分，工具会额外给**平均 R 的均值与标准差**——
  LLM 的方差本身就是要评估的一部分。

## 已知局限

- 只测 TP1（`--tp tp2` 可切），没有分批；
- 滑点只用一个 bps 参数，没建模点差/流动性；
- 需要外部 K 线，工具不负责取数；
- 样本量小时结论不稳，按品种/周期分段看。

## 下一步

拿到一份真实的 `trade_records` + 对应 K 线后，先跑 50–100 笔看方差，再决定是否值得
做完整回放。没有这一步，任何“他的买卖点好不好”的判断都只是印象。
