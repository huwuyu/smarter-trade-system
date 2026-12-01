# PA_Agent 研究笔记：一个 Al Brooks 价格行为 Agent 的工程解剖

> 对象：[rosemarycox5334-debug/PA_Agent](https://github.com/rosemarycox5334-debug/PA_Agent)（AGPL-3.0）
> 结论先行：它最值得偷的不是 Brooks 的形态学，而是**把「判断」拆成可路由的状态、把「动作」限制在状态允许的子集、并把「不做」设为默认值**。本文记录解剖结果，以及这些思想在 STS 里的落地方式。

---

## 0. TL;DR

PA_Agent 是一个桌面端（PySide6）价格行为分析工具：从 MT5 / TradingView / yfinance / AkShare 读 K 线，
把**结构化特征**（不是截图）送给大模型，做**两阶段分析**（市场诊断 → 交易决策），
带决策树可视化、经验库、完整落盘与可配置校验。

它有三个反常识的地方：

1. **模型不负责下单**。阶段一只输出诊断 JSON；阶段二由「决策树 + 硬禁令」裁定，模型给的交易计划要过 20 多条一票否决。
2. **「不交易」是默认值**。看不懂 → wait；方向不明 → wait；高潮 → wait；止损给不出 → wait。wait 是合法结论，不是失败。
3. **它验证了自己的教义，然后公开承认大部分不成立**。`research/pa_validation/` 用预注册 + 随机基线对照，得出「真正站住脚的新发现是 0 个」，并把结论写回提示词，禁止把未验证的数字当概率用。

第 3 点是最稀缺的：多数交易 Agent 在贩卖确定性，它在**生产可证伪性**。

---

## 1. 架构：四层、两阶段、六层校验

```
数据源 (MT5/TV/yfinance/AkShare)
   └─ KlineFrame（不可变快照，含 OHLC、EMA20、ATR14）
        └─ 特征层：Bar 几何 18 字段/根 + 市场结构 28 字段（周期、回撤、突破质量、H/L 计数、S/R、测量移动）
             ├─ 阶段一 诊断（LLM，受 JSON schema 约束）
             │    输出 cycle_position / direction / always_in / confidence / climax_risk / gate_result / key_signals…
             │    └─ 校验 + 归一化 + 重试（失败降级为本地规则诊断）
             ├─ 路由（程序）：按 regime + direction + patterns 选策略文件、取经验案例
             └─ 阶段二 决策（LLM 起草 + 决策树裁定）
                  输出 order_type / entry / stop / TP1 / TP2 / decision_trace / terminal.node_id
                  └─ 闸门短路：gate=wait 时直接合成「不下单」，第二次调用都不发
```

四个关键设计：

- **阶段一只诊断、不三价**（`prompt_engineering/市场诊断框架.txt`）。诊断与动作分离，避免「先有结论再找理由」。
- **路由是程序的事**（`pa_agent/ai/router.py`）。模型不决定加载哪套策略，程序按 `cycle_position` 选文件。
- **闸门短路**（`decision_tree.py: build_stage2_gate_wait_response`）。`gate_result=wait` 时不进入阶段二，既省 token，也断掉模型在噪音行情里「编一笔交易」的机会。
- **契约降级梯子**：strict → lite → relaxed → salvage → 本地规则。每一级明确「放弃什么、保留什么」，安全不变量（不下单 ⇔ 价格字段全空）不允许放宽。

六层校验（`json_validator` / `coherence_checks` / `trace_semantic_checks` / `validation_retry`）：

| 层 | 查什么 | 失败怎么办 |
|---|---|---|
| L0 数据闸门 | bars≥20、OHLC 合法、EMA/ATR 非全 NaN | 直接拒答，不发 API |
| L1 抽取修补 | 代码围栏、控制字符、截断补尾 | salvage 出「不下单」 |
| L2 归一化 | 同义枚举、形态名救回、补必填节点 | 能降级就降级 |
| L3 JSON Schema | required / enum / 类型 | 缺字段→重试；语义错→降级 |
| L4 跨字段语义 | gate 与 trace 一致、K 号在 bar_range 内、买卖与价格互斥 | 分类报错 |
| L5 重试 | 只重试格式类错误；语义/安全错误不重试 | 结构化反馈 + 反作弊 |
| L6 通道降级 | 备用链路 | 本地规则兜底 |

其中两个细节特别值得学：

- **反作弊**：重试时若模型改动了 `direction` / `cycle_position` 这类不可变字段，直接判失败（`retry_policy.py`）。防止模型「为了过校验而改结论」。
- **重试反馈是结构化的**：失败类型 + 解析位置 + ≤6 条「必须修正」+ 明确列出「禁止为了过校验而修改」的字段（`retry_feedback.py`）。

---

## 2. 七个值得偷的思想

### 2.1 先诊断、后决策，两段之间用显式路由

**它怎么做**：阶段一回答「市场在哪」，输出受 schema 约束的诊断；阶段二只在诊断 `proceed` 后启动，并按 regime 加载不同的策略文本。

**为什么好**：一段式 prompt 里，「看懂了什么」和「该做什么」互相污染——模型会为了给出一个交易而美化诊断。拆开之后，诊断可以被单独校验、单独回归测试、单独统计（他们统计了「哪个 judge 老错」）。

**STS 落地**：`sts/services/ai_diagnosis.py`
- `run_two_stage()`：诊断（LLM 或本地）→ 校验 → 确定性决策 → Markdown；
- 阶段一只允许输出 `cycle_position / direction / always_in / confidence / climax_risk / market_phase / key_signals / watch_points / gate_result`；
- 三价（entry/stop/target）由程序在阶段二算，模型看不到也算不出。

### 2.2 特征先算，模型后裁

**它怎么做**：18 个 Bar 级字段 + 28 个结构级字段全部由纯函数计算（`kline_features.py` / `market_features.py`），模型只做归纳与例外判断。

**为什么好**：可复现、可单测、可回测；模型换版本不会让「什么是紧通道」漂移。

**STS 落地**：`sts/strategy/pa_structure.py`
- 周期频谱：`spike / tight_channel / normal_channel / broad_channel / trading_range / extreme_tr / unknown`；
- Always-In：EMA20 + 摆动结构（HH/HL、LH/LL）联合判定；
- H1/H2、L1/L2 回撤计数；腿数与三推/楔形风险；
- 突破状态（突破/跟进/失败/缺口）、20GB 均线缺口棒；
- 测量移动、磁力位、交易者方程。

所有输出都是 dict，带 `evidence` 文本；`snapshot(df)["text"]` 可直接拼进 prompt。

### 2.3 决策树要留痕到节点

**它怎么做**：每个结论必须指回决策树某一节（`terminal.node_id = "9.0P"`），并输出 `gate_trace` / `decision_trace`；程序还会统计节点覆盖率，看哪个 judge 老错。

**为什么好**：对一个以「拒绝」为主的服务，「为什么没做」和「为什么做」同样需要可审计。否则复盘时只能看到一段漂亮的话。

**STS 落地**：`ai_diagnosis.decide()` 返回 `trace`，每个节点记录 `node / name / passed / detail`，UI 里直接渲染成表格：

| 节点 | 检查 | 依据 |
|---|---|---|
| N2 | 方向明确且与 Always-In 一致 | direction=long, always_in=long |
| N1c | 阶段一放行 | gate_result=wait |

### 2.4 契约降级梯子：可用性优先，但不放宽安全不变量

**它怎么做**：strict → lite（精简契约）→ relaxed（容忍缺字段）→ salvage（凑不齐三价就强制不下单）→ 本地规则。

**为什么好**：交易场景里「没有报告」比「报告差一点」更糟；但降级绝不能把「不该下单」降成「下单」。

**STS 落地**：
- 模型 JSON 解析失败 → 重试一次 → 仍失败 → `local_diagnosis()`（同 schema，纯规则）；
- 无论走哪条路，最终都要过同一套 `decide()` 闸门；
- 审计文件里记录 `attempts` 与 `_fallback_reason`，事后知道这次是模型还是规则给的结论。

### 2.5 错误分类决定处置，而不是一律重试

**它怎么做**：语法/缺字段错误可重试；语义错误（枚举非法、方向与 Always-In 冲突、高潮追单）不重试，直接降级。

**为什么好**：语义错误重试，等于在教模型「怎么绕过校验」。

**STS 落地**：`validate_diagnosis()` 的错误带前缀：
- `schema:` / `parse:` → 允许重试；
- `safety:` → 立即停止重试，降级本地诊断；
- 重试时若 `cycle_position` / `direction` 被改动 → 追加 `safety: 重试后篡改了不可变字段`，同样降级。

### 2.6 经验库：按周期位置检索，但必须让模型看见成败标签

**它怎么做**：`experience/<cycle_position>/{success_cases,failure_cases}/`，检索时同 regime +2、同方向 +1，取前 3–5 条拼进 prompt。

**它的问题**（读代码发现）：只有 reader 没有 writer；渲染时只 dump `content`，**成功/失败标签没进 prompt**——模型看到的是一段中性文本。

**STS 落地**：`sts/experience/store.py`
- append-only JSONL（`data/experience/cases.jsonl`），带写入器；
- 一条案例：symbol / date / regime / direction / action / entry / stop / target / outcome / case_type / note；
- `query()` 按 regime + 方向 + 有无结果打分；`stats()` 样本 <5 不给胜率；
- `format_cases()` 明确渲染「[成功案例] / [失败案例] + 结果百分比」；
- 两阶段诊断给出 `buy_limit` 计划时自动落一条 pending 案例，日后 `mark_outcome()` 回填，形成「计划 → 结果」闭环。

### 2.7 预注册：把「什么都没发现」做成可信结论

**它怎么做**（`research/pa_validation/PREREG.md`）：
- 跑统计**之前**写定假设、样本、统计量、阈值、安慰剂方案、成功/失败标准；
- IS/OOS 对半切，阈值不在 IS 上调参；
- 双零模型：IID 打乱（杀掉全部序列相关）与 VOL 镜像（只杀方向、保留波动聚集）；
- 同一检测器跑真实与代理序列，而不是换一个基线模型；
- 三分判定：IS 显著 + OOS 同号 → 成立；IS 显著 + OOS 不稳 → 过拟合；其余 → 未发现，且必须报标准误。

**为什么好**：STS 的 README 里已经有一堆「跑完再解释」的实验（板块动量后半段失效、热度骤升是坏信号、回撤降杠杆无效）。这些结论之所以可信，是因为作者诚实；但流程上仍缺「先写死再跑」的约束。

**STS 落地**：`sts/backtest/prereg.py`
- `register()` 写卡片并记录**登记时的代码哈希**；`verify_code()` 发现「改代码再跑」；
- `split_half()` IS/OOS 同号检验；
- `placebo_p()` 经验 p 值（加一平滑）；
- `verdict()` 三分判定：`confirmed / overfit / not_found`，缺少安慰剂对照时不会给 confirmed。

---

## 3. 他们的实证结论（对 STS 的警告）

`research/` 下的报告值得完整读一遍，摘要：

1. **稳定规律几乎都在波动上，方向结构极弱**。斐波那契回撤、等腿、双顶底、EMA 缺口棒、突破回测，在保留波动结构的 VOL 基线下都能复现同样的数字。
2. **收缩之后更常继续收缩**，不是马上扩张（3 根窄 bar 后下一根约 0.65 倍）。
3. **「缺口是磁铁 / 强势信号」不成立**；被回测率 80–85% 与随机基线无差。
4. **回撤深度的「阶梯」是几何必然**，打乱序列也能复现。
5. **H2 的期望值并不高于 H1**（约低 0.07R），它只是质量过滤，不能当「更高胜率」。
6. **周期状态有持续性（72–83%），但相对「保持原状态」只多 0–2.5 个百分点**——周期切换是滞后的标签，不是前瞻的点杀。
7. 5 个预注册假设只 1 个成立，且那个的零模型还选错了；作者自评「真正站住脚的新发现是 0 个」。

对 STS 的直接含义：

- 结构特征（通道、H 计数、测量移动）应当作为**描述与过滤**，不能作为**概率**。所以 `pa_structure` 的文档与 UI 都避免写「胜率」；
- `ai_diagnosis` 的「先验胜率」明确标注为保守假设，只用于「期望为负时拒绝」，不用于宣称准确率；
- 任何新规则进 STS，先走 `prereg.register()`，跑完用 `verdict()` 判，不用「回测曲线好看」当结论。

---

## 4. STS 落地清单

| 文件 | 作用 | 关键入口 |
|---|---|---|
| `sts/strategy/pa_structure.py` | PA 结构特征层（周期频谱、Always-In、H/L 计数、突破、测量移动、交易者方程） | `snapshot(df)` / `to_text(snap)` |
| `sts/services/ai_diagnosis.py` | 两阶段诊断、JSON 修复与归一化、校验、确定性决策树、审计落盘 | `run_two_stage()` / `decide()` |
| `sts/experience/store.py` | 经验库写入/检索/统计/渲染，带成功失败标签 | `append()` / `query()` / `format_cases()` |
| `sts/backtest/prereg.py` | 预注册卡片、代码哈希、分半、安慰剂 p、三分判定 | `register()` / `verdict()` |
| `sts/ui/gate_flow.py` | 把 gate_trace 画成 Plotly Sankey（绿=通过，红=拦截） | `build_gate_figure()` |
| `sts/ui/dashboard.py` | 「结构化两阶段诊断（PA）」开关 + 闸门链展开图 | 单股页 AI 诊断区 |
| `sts/services/portfolio_diagnosis.py` | 组合级复用：逐只结构动作 + 组合闸门 P0–P5 + 单次模型诊断 + 冲突并列 | `run_portfolio_two_stage()` / `decide_portfolio()` |
| `sts/ui/pages/portfolio.py` | 交易页「结构化两阶段诊断（PA）」开关 + 组合闸门链 | 持仓页 AI 组合诊断区 |
| `data/ai_runs/YYYY-MM-DD/` | 每次诊断的 prompt 快照、原始响应、校验、闸门链 | 自动落盘 |

顺带修掉一个线上 bug：`sts/ui/analysis.py: build_context()` 里引用了未定义的 `ops_text`，
点击「让 AI 诊断盘面」必抛 `NameError`。现在从本地成交记录按代码取当日操作，取不到写「今日无该标的的成交记录」。

UI 用法：

1. 单股页 → AI 技术面诊断 → 勾选「结构化两阶段诊断（PA）」；
2. 配置了 API Key 就走「大模型诊断 + 规则决策」，没配就走「本地诊断 + 规则决策」；
3. 报告分六段：结构定位 / 方向与惯性 / 关键信号 / 决策（含闸门表）/ 风险与观察点 / 数据与免责；
4. 每次分析在 `data/ai_runs/` 留一份 JSON，含 `snapshot / raw_response / attempts / diagnosis / validation / decision`。

交易页（持仓组合）的组合级版本另有一套闸门：P0 结构数据、P1 仓位缓冲、P2 集中度、
P3 行业集中、P4 结构转弱、P5 数据与波动缺口；模型只调 1 次，输出受约束 JSON，
逐只 view 与规则动作冲突时并列展示而不覆盖。设计细节见 README「交易页：组合级两阶段诊断」。

---

## 5. 没有全量引入的部分：哪些是真不能，哪些只是当时不做

先纠正一个容易误读的表述：下面这些**不是「技术上不能融合」**，而是分属三种情况——
架构约束（能做但不该做）、成本取舍（能做，先不做）、产品定位不同（本来就不适用）。

| 项 | 性质 | 当时的理由 | 什么条件下值得做 | 最小实现 |
|---|---|---|---|---|
| 整套 Brooks 形态库（楔形、最终旗形、MTR、二次入场…） | 成本取舍，**已做子集并检验** | 形态边界主观；PA_Agent 的对照实验显示多数形态无统计优势；STS 自己的预注册检验（N3b）也是 `not_found` | 只作**提示**；若要拦截，必须有新的预注册证据 | 已实现 `final_flag()` / `mtr_state()` / `pattern_labels()`，默认 `PATTERN_BLOCK_ENABLED=False` |
| 让模型输出三价 | 架构约束，**不建议** | 与 `signal_engine` 形成两个事实源；价格不可校验；出事时责任边界不清 | 仅作「参考计划」并排展示，不进入决策与回测 | 模型给参考价，闸门仍用规则价，UI 标注两者的差异 |
| 禁止仓位管理 | 产品定位不同，**不适用** | 那是 PA_Agent「不碰账户」的约束；STS 有组合、回测与 `RISK_PER_TRADE`，仓位必须由规则算 | 不适用 | —（STS 已有风险预算 / 波动率目标 / 单票上限） |
| 两阶段都调模型 | 成本取舍，**可做，默认关** | 多一次调用与延迟；阶段二容易变成「模型给自己找理由」；STS 阶段二规则已成熟 | 需要「第二意见」或更细的叙事时，作为可选开关 | 阶段二只产出文字与置信度，不产出三价；与规则结论不一致时并列展示 |
| 增量分析与会话连续性 | 暂缓，**可做** | 当前 UI 是「点一次看一次」，没有跨轮会话，坐标平移的收益兑现不了 | 做盘中连续跟踪、持仓隔夜复盘、监控池滚动分析时 | 记录上次 snapshot 锚点 → 新增 K 线计数 → K 号平移 + 反锚定提示 |
| 决策树 / 赛博主题可视化 | 成本取舍，**可做** | 工程量大；PySide6 自绘与 Streamlit 生态不同 | 要给非技术用户演示「为什么没做」时 | 先用 Plotly 画闸门链（Sankey/网络图）；现有 `gate_trace` 表格已覆盖 80% 的信息 |

补两点实情：

- **「三推/楔形」其实已经落地了一半**：`pa_structure.legs()` 会算 `third_push` 与 `wedge_risk`，
  只是还没接进闸门；接进去是「加严」而不是「新增信号」，成本很低。
- **「二次入场」也有近似**：`h_l_count()` 的 H1/H2 就是二次入场的计数口径，
  但它是**入场触发**，不是独立的形态标签。

**已落地**：① 形态标签——`final_flag()` / `mtr_state()` / `pattern_labels()` 已并入
`pa_structure.snapshot()`；**但 N3b 硬拦截没有通过检验**，默认降级为提示
（`PATTERN_BLOCK_ENABLED=False`）；② 决策树可视化——`sts/ui/gate_flow.py` 把 `gate_trace`
画成 Sankey，报告下方可展开查看。

### 5.1 第一个预注册实验结果：N3b 被证伪

卡片 `7958637994`，登记于跑数之前，代码哈希 `c873fc30c56c4824`。

| 项 | 值 |
|---|---|
| 样本 | 60 只沪深 A 股，2022–2026，12,971 个 Always-In 偏多切片 |
| 被拦 / 对照 | 1,464 / 11,507 |
| 未来 5 日收益 | 被拦 +0.29%，对照 +0.25% |
| 差值 | **+0.045%** |
| 分半 | IS −0.28% / OOS +0.33%（反号） |
| 安慰剂（日期分层置换 300 次） | p = 0.86 |
| 按股票 bootstrap 95% CI | [−0.47%, +0.60%] |
| 判定 | **not_found** |

结论与处置：形态标签**没有**方向性信息，不能作为硬过滤器；默认改为提示，保留标签用于解释。
探索性分周期显示通道内差值为负、尖峰/极端区间为正，但样本分别只有 29/26 个，属于下一轮提假设的
线索，不构成证据。完整报告见 `reports/pa_n3b_study.md`，原始切片在
`reports/pa_n3b_observations.csv.gz`。

### 5.2 第二个预注册实验：扩到 300 只后，子集假设也被证伪

卡片 `25e7590312`（登记于跑数前，哈希 `f25d5786dc5e352a`），假设「尖峰/极端区间里，
被拦样本反而更强」。

| 项 | 值 |
|---|---|
| 样本 | 300 只沪深 A 股，2022–2026，62,943 个切片 |
| 子集 | spike + extreme_tr：3,052 个（被拦 222 / 对照 2,830） |
| 未来 5 日收益 | 被拦 +0.12%，对照 +0.61% |
| 差值 | **−0.49%**（与假设相反） |
| 分半 | IS +0.23% / OOS −1.65%（反号） |
| 安慰剂 | p = 0.43 |
| 判定 | **not_found** |

三个值得记住的教训：

1. **小样本幻觉**：H1 里 spike 的 +12.3% 只有 29 个样本；扩到 131 个后只剩 +0.13%。
2. **合并子集会被组成效应带偏**：spike 与 extreme_tr 各自的差值都是正的（+0.13%、+0.21%），
   合并后却是 −0.49%——被拦样本集中在收益更低的周期。以后应按周期分层、固定权重。
3. **事后全样本**（6,891 个被拦）差值 −0.33%、置换 p=0.01，方向与 H1 相反且未预注册；
   拿它去改开关就是 p-hacking，所以不动开关。

两次检验合起来的结论：形态标签既没有被证明能预测下跌，也没有稳定证据支持反向使用；
**保持提示、不硬拦截**是当前唯一站得住的处置。

### 5.3 第三个预注册实验：选股否决有效，但主要归功于波动率

卡片 `1243b58874`（哈希 `4308ba71f401dbb8`），假设「被 PA 结构否决的买点，未来 5 日更差」。

- 样本：198 只随机沪深 A 股，2025-01~2026-11，1,770 条买点（T+1 开盘、扣 0.15%）
- 否决 1,088 条（61%），保留 682 条
- 5 日：被否 **−0.88%** vs 保留 **+0.72%**，差 **−1.60pp**
- 分半：IS −2.05% / OOS −0.47%（同号）；日期分层置换 p=0.0025
- 判定：**confirmed**

但拆开看：

| 组 | 样本 | 5 日 | IS | OOS |
|---|---|---|---|---|
| 保留 | 682 | +0.72% | +1.24% | −0.48% |
| 仅 ATR 超限 | 1,016 | −0.93% | −0.78% | −1.04% |
| 仅周期标签 | 40 | +0.20% | +0.60% | −2.60% |

真正稳定的是「2×ATR>7%」这条波动率上限；PA 周期标签只有 40 条、方向不稳。
而且保留组 OOS 均值仍为负——**过滤器减少亏损，不制造 alpha**。

因此落地为：监控设置里一个默认关闭的「PA 结构否决」开关，只做减法；
被否样本写入 `data/cache/pa_veto_log.jsonl`，便于以后复核。

剩余路线：③ 增量分析（等做盘中跟踪时）→ ④ 阶段二调模型（永远作为可选对照）。
三价与仓位管理这两条不建议动。

---

## 6. 怎么用

```bash
cd sts

# 结构特征（不联网）
.venv/bin/python -c "
from sts.strategy import pa_structure as pa
from sts.services.market import load_market_data
metrics, df, _notes = load_market_data("600406", 120, "qfq")
print(pa.to_text(pa.snapshot(df, symbol="600406")))
"

# 两阶段诊断（本地规则版，不调模型）
.venv/bin/python -c "
from sts.strategy import pa_structure as pa
from sts.services import ai_diagnosis as ad
snap = pa.snapshot(df)
print(ad.run_two_stage(snap, audit=False)['markdown'])
"

# 经验库统计
.venv/bin/python -m sts.experience.store stats

# 预注册
.venv/bin/python -c "
from sts.backtest import prereg
card = prereg.register(
    hypothesis='5 日缩量回调后放量突破，未来 5 日收益为正',
    sample='沪深 300，2022-2025',
    metric='5 日均值收益（扣 0.15% 成本）',
    success='IS/OOS 同号且安慰剂 p<0.05',
)
print(card['path'])
"

# 测试
.venv/bin/python -m unittest tests.test_pa_structure tests.test_ai_diagnosis \
  tests.test_experience_store tests.test_prereg -v
```

---

## 7. 参考

- PA_Agent 仓库：<https://github.com/rosemarycox5334-debug/PA_Agent>
- 方法论总纲：`prompt_engineering/提示词大纲_人设与思维方式.txt`
- 诊断框架：`prompt_engineering/市场诊断框架.txt`
- 决策树：`prompt_engineering/二元决策.txt`
- 预注册：`research/pa_validation/PREREG.md`
- 实证报告：`research/PA_提示词工程实证验证报告.md`、`research/PA_条件统计结果.md`、`research/PA_市场规律总结.md`
- 工程实现：`pa_agent/orchestrator/two_stage.py`、`pa_agent/ai/prompt_assembler.py`、`pa_agent/ai/decision_tree.py`、`pa_agent/ai/coherence_checks.py`
