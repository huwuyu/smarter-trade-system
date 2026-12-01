# STS UI 结构与跳转逻辑审查报告

| 项目 | 内容 |
|---|---|
| 审查对象 | `sts/ui/`（13 个文件，6 500 行）+ 与之耦合的 `monitor/`、`data/`、`strategy/`、`backtest/` 调用面 |
| 代码基线 | `b9bd50f`（工作区另有未提交的目录搬迁改动） |
| 审查方式 | 全量通读 UI 代码 → 12 条链路静态走查 → AST 依赖矩阵 / 未使用导入扫描 / `session_state` 键普查 → 与 Streamlit 1.67 官方导航能力、主流开源路由约定对照 |
| 运行环境 | Python 3.12 / Streamlit 1.67.0（`st.navigation`、`st.Page`、`st.switch_page(query_params=)`、`st.fragment(run_every=)` 均可用） |
| 结论 | UI 不是"写得乱"，而是**导航有两个真源 + UI 反向承担了全应用的门面职责**。已出现用户可见断链，不修会随着页面增加持续恶化 |

> 说明：本报告未做浏览器点测（当前环境无浏览器），结论来自逐行静态走查 + 运行时导入验证。所有"现象"都附 `文件:行` 证据，可直接核对。

---

## 0. 结论摘要

一句话：**跳转逻辑现在有 5 套并发机制、2 个状态变量、5 处手工维护点，其中 3 处漏写导致"菜单高亮"和"实际页面"不一致；同时 `dashboard.py` 被 9 个领域模块反向 import、另有 14 个非 UI 模块直接 import Streamlit，UI 事实上成了全应用的 service locator。**

再说得准一点：这不是"越写越乱"，而是**一次"把 Streamlit 原生多页换成自研 radio"的迁移没收尾**——页面拆成了模块、导航机制换成了状态机、每个旧脚本的导入头却留了下来（证据见 2.0）。所以修复方向是"接回原生路由"，不是"再造一套"。

按严重度排序，必须先修的 5 件事：

| # | 问题 | 用户可感知后果 | 证据 |
|---|---|---|---|
| P0-1 | 导航高亮与实际页面脱节 | 在「持仓」点「批量看盘」后，左侧仍高亮"持仓"，再点"持仓"**无任何反应**（成为死菜单项） | `portfolio.py:1058-1061`、`dashboard.py:443-451`、`charts.py:1108-1113` |
| P0-2 | 「⚡ 蓄势观察池」整页不可达 | README 里写的功能在界面上找不到入口 | `monitor.py:161-181` 只被自己调用，`_render_monitor_panel` 全仓无调用方 |
| P0-3 | 领域层反向依赖 UI 与 Streamlit | `monitor_runner`（无界面后台进程）实测要加载 **1 912 个模块 / 0.97 秒**；后台脚本无法脱离 Streamlit 单独运行与测试 | 9 处 `from sts.ui import dashboard` + 12 个模块里未使用的 `import streamlit` |
| P0-4 | 路由在 5 个地方手工维护 | 新增/改一个页面要同步改 5 处，漏一处就是断链或高亮错乱 | `dashboard.py:198-243, 453-480, 494-511` |
| P0-5 | 深链一次性、URL 不回写 | 刷新页面回到默认页；浏览器"后退"行为错乱；链接无法分享到具体股票/页面 | `dashboard.py:439-480`（读完即 `query_params.clear()`） |

其余 P1/P2 共 12 项，见第 4 节。

---

## 1. 审查范围与方法

### 1.1 范围

- **主审**：`sts/ui/` 下 13 个文件。
- **连审**：因为存在反向依赖，一并检查了 `monitor/`、`data/`、`strategy/`、`backtest/` 中对 `sts.ui.dashboard` 的引用。
- **不审**：策略/回测算法本身的正确性、数据源可用性、AI 提示词质量（另有文档）。

### 1.2 方法

1. **全量通读**：13 个 UI 文件逐行读，记录每个 `st.button` / `st.rerun` / `session_state` 写入点。
2. **AST 依赖矩阵**：统计 `sts/*` 各层之间的 import 边数与方向。
3. **未使用导入扫描**：AST 解析每个文件的导入名与引用名，交叉核对全仓 `app.<name>` 形式的间接使用，区分"模块内未用"与"全仓无引用"。
4. **`session_state` 键普查**：统计所有键名与出现次数，识别命名空间重叠。
5. **链路走查**：把 UI 还原成 12 条用户链路，逐条记录"入口 → 状态变更 → 渲染 → 出口"。
6. **能力对照**：核对当前安装版本的 Streamlit 是否已内置官方多页路由能力（结论：已内置，无需自研）。

---

## 2. UI 结构现状

### 2.0 演进考古：一次"从原生多页换成自研 radio"的迁移，且没收尾

你的判断和代码对得上。仓库 git 只有 2 个提交（`36b4db0`、`b9bd50f`），没有留下原生多页的版本，但代码里保留了 7 处**只可能来自那次迁移**的指纹：

| # | 指纹 | 证据 | 为什么能证明 |
|---|---|---|---|
| 1 | 每个页面模块都自带一份 ~70 行的完整导入头（`akshare`、`streamlit`、`plotly`、`st_autorefresh`、5 个可选 strategy 导入） | 19 个文件（`ui/*.py`、`ui/pages/*.py`、`monitor/*.py`、`core/*.py`…） | 只有"每个文件都是独立的 Streamlit 脚本"才需要自己 import 全套；合并进单脚本后就是纯负担 |
| 2 | `NAV_ITEMS` 的 key 是英文 slug，值是中文标签，且 key 从未被读取 | `dashboard.py:198-205` | 原生多页里路径来自文件名，标签是文件名；合并后只能手写 slug，而没了用途 |
| 3 | `?page=` 白名单只认 5 个 slug，**偏偏不认 `chart`** | `dashboard.py:457` | 因为"看盘"原本就是根页面（无参数即看盘），迁移时只给后加的页面补了白名单，忘了根页面 |
| 4 | `page_mode=""` 表示"看盘"，且初始值被改成 `"overview"` | `dashboard.py:227`、`482-483` | `""` = 默认/根页面，正是"入口脚本即一个页面"的遗留；后来总览要当首页，才又加了个特判 |
| 5 | 用 CSS 隐藏 radio 圆点、`[role="radiogroup"]` 加 hover、`:has(input:checked)` 高亮、固定侧栏 300px | `styles.py:104-122` | 目的就是把 radio 伪装成原生导航条——**把框架免费给的东西手工重做了一遍** |
| 6 | `render_sidebar()` 返回值里带 `"page": "单股看盘"` 常量 | `dashboard.py:341` | 原生页面里"当前页"由框架提供，根本不需要这个字段 |
| 7 | 目录叫 `pages/`，但放在 `sts/ui/` 包内 | `sts/ui/pages/` | 原生 `pages/` 的命名习惯被搬进了包，机制没搬 |

**当年为什么这么干（合理的选择）**：那时要在"任意页面搜索股票 → 跳到单股看盘"，而早期 Streamlit 的多页之间几乎没法带参数跳转，只能用 `st.session_state` + 自建导航硬拗。于是 `page_mode` / `bulk_view` / `_pending_nav` 这套状态机诞生了。

**现在为什么可以不这么干**：当前 1.67 已内置 `st.switch_page(page, query_params={...})`、`st.Page(url_path=...)`、`st.Page(visibility="hidden")`、`st.navigation(position="hidden")`（都在本机验证过）。当年逼出自研导航的那个约束**已经不存在了**。

原生机制 vs 现在的手工复刻：

| 能力 | 原生多页 / `st.navigation` | 现在的手工版 |
|---|---|---|
| 侧边栏选中态 | 框架维护，永远正确 | 自己维护 `nav_choice`，3 处漏写（P0-1） |
| 每页 URL | 自动（`url_path`） | 无，读完即清（P0-5） |
| 刷新 / 前进后退 | 原生 | 丢失 |
| 分享链接 | 直接可分享 | 只能到首页 |
| 新增一个页面 | 加一个文件或一个 `st.Page` | 改 5 处（3.4） |
| 隐藏页（如下钻详情） | `visibility="hidden"` | 无此概念 |
| 页面内共享外框 | 入口文件即外框 | `main()` 里手写 + 每页再写 subheader |
| 导航样式 | 免费 | 27 行 CSS + DOM hack（P2-6） |

**所以本次的建议不是"新建一套路由"，而是"把丢掉的原生路由接回来"**——这也解释了为什么现在的界面感觉"不整齐"：你熟悉的那种整齐感，本来就是 Streamlit 原生给的。

### 2.1 文件盘点

| 文件 | 行数 | 实际职责 | 被谁 import |
|---|---:|---|---|
| `ui/dashboard.py` | 796 | 入口壳 + 侧边栏 + 单股看盘页 + AI 诊断 + **全应用 re-export 门面** | `app.py`、9 个领域模块、5 个脚本、3 处测试 |
| `ui/charts.py` | 1 358 | K 线/分时/批量图表 + 批量看盘页 + **自管导航状态** | dashboard |
| `ui/analysis.py` | 394 | AI 上下文拼接、LLM 调用、后台线程任务、本地规则报告 | dashboard、portfolio |
| `ui/styles.py` | 245 | CSS 注入 + 指标卡 | 6 处 |
| `ui/signals.py` | 231 | 信号卡片渲染 | dashboard |
| `ui/gate_flow.py` | 100 | 闸门链 Plotly 图 | dashboard、portfolio |
| `ui/pages/overview.py` | 458 | 总览（KPI/权益/日历/分布） | dashboard |
| `ui/pages/portfolio.py` | 1 669 | 持仓页 + 交易记账 + 交易流水 + OCR/导入/校正 + **AI 组合诊断** | dashboard、settings、board |
| `ui/pages/board.py` | 342 | 红黑榜（买入候选 / 卖出风控） | dashboard |
| `ui/pages/settings.py` | 349 | 设置（数据/监控/AI/显示 四 tab） | dashboard |
| `ui/pages/monitor.py` | 556 | 监控设置/启动/蓄势池 | dashboard、settings |
| 合计 | **6 498**（另有 2 个 `__init__.py`，共 6 500） | | |

三个结构信号：

1. **`pages/` 不是 Streamlit 的 `pages/`**。它是普通 Python 包，所以拿不到 Streamlit 的多页机制（URL 路由、`st.switch_page`、每页 title/icon）。目录名还和官方约定撞名，容易误判。
2. **`portfolio.py` 一个文件 1 669 行、承担 5 件事**（记账、流水、持仓表、板块图、AI 诊断），还外带 OCR 导入与手工校正——后两者本质属于「设置 → 数据管理」，于是出现 `settings.py` 反向 import `pages/portfolio.py` 的**页面依赖页面**（`settings.py:24-28`），`board.py` 也反向 import 它的 `_scan_holdings`（`board.py:26`）。
3. **`dashboard.py` 是事实上的门面**：232 个导入名里 149 个全仓无人使用；剩下 13 个被外部通过 `app.xxx` 调用（见 2.3）。

### 2.2 依赖矩阵（AST 统计，单位：import 语句数）

| 源层 ＼ 目标层 | core | paths | data | strategy | services | monitor | experience | **ui** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ui | 19 | 9 | 14 | **41** | 13 | 9 | 1 | — |
| monitor | 12 | 7 | 6 | **27** | — | — | — | **1** |
| strategy | 2 | 8 | 5 | — | 1 | — | — | **1** |
| data | 9 | 7 | — | **16** | — | — | — | **3** |
| backtest | — | 3 | 1 | 7 | — | — | — | **4** |
| services | 4 | 5 | 6 | 9 | — | — | 1 | — |

读法：

- UI → 各层共 106 条边，其中 **41 条直连 `strategy`**：页面在直接算策略，而不是通过 `services` 取结果（`dashboard.py:104-107`、`portfolio.py:96-99`）。
- **9 条边是反的**：`monitor→ui`、`strategy→ui`、`data→ui`(3)、`backtest→ui`(4)。分层架构里这是硬伤——领域层不该知道"界面"存在。

### 2.3 导入卫生

| 指标 | 数值 |
|---|---:|
| UI 包内导入名总数 | 598 |
| 在自身模块内未被使用的导入名 | **301（50.3%）** |
| 其中 `dashboard.py` | 232 个导入，**162 个模块内未用** |
| — 全仓无任何引用（真死代码） | **149** |
| — 仅被外部 `app.xxx` 间接使用（意外形成的公共 API） | **13** |

被外部当门面用的 13 个：`_fetch_history`、`_fetch_intraday`、`_fetch_intraday_fund_flow`、`_normalize_history`、`_prev_close_before`、`calculate_indicators`、`evaluate_trade_signal`、`normalize_portfolio`、`_chg_alert_reason`、`_vol_threshold`、`_MonitorState`、`_watch_codes`、`_monitor_loop`。

**关键点：这 13 个函数本来就有正确的家**（`sts/data/market.py`、`sts/core/indicators.py`、`sts/strategy/daily.py`、`sts/data/portfolio_store.py`、`sts/monitor/*`），只是调用方图省事写了 `from sts.ui import dashboard as app`。修复是机械替换，不需要改逻辑。

另外，`ui/styles.py:1-88`、`ui/signals.py`、`ui/analysis.py`、`ui/charts.py`、`ui/pages/monitor.py`、`ui/pages/portfolio.py` **各自带一份 70 行的"全应用导入头"**（含 `akshare`、5 个 `try: from sts.strategy import ...` 可选导入、`streamlit_autorefresh`），绝大多数在该文件里根本用不到。这是过去从单文件拆分时整段复制粘贴留下的，属于典型的"拆了文件，没拆依赖"。

### 2.4 导入代价（实测）

```
import sts.ui.dashboard          0.78s（暖缓存）
拉起的重量级依赖: streamlit, plotly, akshare, pandas, numpy, requests, pypinyin, streamlit_autorefresh
本次进程总模块数: 1945
stderr: "missing ScriptRunContext!" × 2

import sts.monitor.pool          0.97s（暖缓存）
本次进程总模块数: 1912
streamlit loaded: True
```

`sts/monitor/runner.py`（后台监控进程）、`sts/backtest/*`（离线回测）都走这条导入路径——**没有界面的进程，为了拿 4 个纯函数，付了整个 Streamlit 运行时的代价。**

根因不止"反向 import dashboard"：全仓有 **22 个文件在模块级 `import streamlit`，其中 14 个在 `sts/ui` 之外**：

| 非 UI 模块 | 是否真的用到 Streamlit |
|---|---|
| `data/market.py` | ✅ 6 个 `@st.cache_data` |
| `monitor/state.py` | ✅ 1 个 `@st.cache_data` |
| `core/common.py`、`core/indicators.py` | ❌ 0 处使用 |
| `data/portfolio_store.py`、`data/universe.py` | ❌ 0 处使用 |
| `monitor/loop.py`、`pool.py`、`push.py`、`signals.py` | ❌ 0 处使用 |
| `services/market.py`、`strategy/daily.py` | ❌ 0 处使用 |

也就是说 **12 个后端模块的 Streamlit 依赖是纯复制粘贴残留**（正是 2.3 里那份 70 行导入头的产物），只有 2 个是真依赖（缓存装饰器）。

---

## 3. 跳转逻辑现状

### 3.1 状态模型：两个变量编码 7 种界面

```
page_mode ∈ {"", "overview", "portfolio", "board", "settings"}
bulk_view ∈ {"", "holdings", "watchlist"}
```

5 × 3 = **15 种可表示状态**，实际有意义的只有 7 种：

```
page_mode=""            + bulk_view=""          → 看盘（单股）
page_mode=""            + bulk_view="holdings"  → 批量看盘·持仓   ← 导航里没有这一项，只能从持仓页按钮进入
page_mode=""            + bulk_view="watchlist" → 自选
page_mode="overview"    + bulk_view=任意（被忽略）→ 总览
page_mode="portfolio"   + bulk_view=任意（被忽略）→ 持仓
page_mode="board"       + bulk_view=任意（被忽略）→ 红黑榜
page_mode="settings"    + bulk_view=任意（被忽略）→ 设置
```

问题不在"两个变量"，而在**这两个变量不是路由，而是渲染开关**：语义重叠（`""` 既表示"看盘"也表示"未设置"）、非法组合可表示、组合含义靠阅读 `main()` 的 if 链才能推断（`dashboard.py:494-511`）。

### 3.2 五套跳转机制并存

| 机制 | 位置 | 是否同步左侧高亮 | 是否改 URL |
|---|---|---|---|
| ① `st.radio` + `on_change=_on_nav_change` | `dashboard.py:266-271`、`224-243` | 是（靠 widget 自身） | 否 |
| ② 直接写 `page_mode` / `bulk_view` + `st.rerun()` | `portfolio.py:1058-1061`、`charts.py:1108-1113` | **否（漏写 `_pending_nav`）** | 否 |
| ③ `_pending_nav` 消息总线 | `dashboard.py:260-262` + 4 处页面写入 | 是（由侧边栏 pop） | 否 |
| ④ HTML `<a href="?view=600519">` + `query_params` | `portfolio.py:1317`、`dashboard.py:439-451` | **否（漏写 `nav_choice`）** | 写入后立刻清空 |
| ⑤ `?page=` 深链 | `dashboard.py:453-480` | 是（显式写了映射表） | 读后清空 |

同一件"跳转"，有 5 种写法、3 种正确性。**漏同步高亮的两处（②④）正是用户最容易踩到的两条链路。**

### 3.3 一次真实链路的状态时序（"持仓 → 批量看盘"）

```
1. 用户点侧边栏「持仓」
   nav_choice="持仓" → on_change → page_mode="portfolio", bulk_view=""      ✅ 高亮=内容
2. 页面渲染持仓；用户点「📊 批量看盘」(portfolio.py:1058)
   page_mode="", bulk_view="holdings", st.rerun()                            ⚠️ 没写 _pending_nav
3. 脚本重跑 → render_sidebar()
   _nav_label() = "看盘"（因为 page_mode==""）
   但 nav_choice 仍是 "持仓"，且 "持仓" 在 labels 里 → 不会纠正 (dashboard.py:264-265)
   → radio 仍高亮「持仓」                                                      ❌ 高亮≠内容
4. main() 派发：bulk_view ∈ ("holdings","watchlist") → 渲染批量看盘           ✅ 内容正确
5. 用户想回持仓，再点「持仓」→ radio 值没变 → 不触发 on_change → 不重跑 → 界面纹丝不动 ❌ 死菜单
```

同一个缺陷在 `?view=` 深链上重复出现（`dashboard.py:443-451` 只改 `symbol_input/page_mode/bulk_view`，不改 `nav_choice`）。

### 3.4 一处页面改动要同步 5 个地方

新增一个「监控」入口（现在埋在设置里），必须同时改：

| # | 位置 | 内容 |
|---|---|---|
| 1 | `dashboard.py:198-205` | `NAV_ITEMS`（且 key 字段 `"chart"`/`"overview"`… 从未被读取，是死字段） |
| 2 | `dashboard.py:208-221` | `_nav_label()`：状态 → 标签的反向映射 |
| 3 | `dashboard.py:224-243` | `_on_nav_change()`：标签 → 状态的正向映射 |
| 4 | `dashboard.py:453-480` | `?page=` 深链白名单 + `nav_choice` 映射表 |
| 5 | `dashboard.py:494-511` | `main()` 的 if 派发链 |

正反两个映射（2 和 3）是**同一份知识的两份拷贝**，靠人工保持一致——这已经在 `bulk_view="holdings"` 上失效了（`_nav_label()` 里没有它的分支，只能落到 `return "看盘"`）。

---

## 4. 问题清单

严重度定义：**P0** = 已有用户可见错误或架构硬伤；**P1** = 明显不一致/重复，会持续制造 bug；**P2** = 可维护性与体验问题。

### P0-1 导航高亮与实际页面脱节（详见 3.3）

- **现象**：点「批量看盘」后高亮停在"持仓"，再点"持仓"无响应。
- **证据**：`portfolio.py:1058-1061`、`dashboard.py:443-451`、`charts.py:1108-1113`，对照 `dashboard.py:260-271` 的纠正逻辑只在标签非法时才生效。
- **影响**：用户以为界面卡死；这是最容易在演示时被撞到的问题。
- **修法（临时）**：两处有效代码（`portfolio.py:1058`、`dashboard.py:443`）统一补 `_pending_nav`，`charts.py:1108` 这段死代码直接删；**修法（根治）**：删除 `page_mode/bulk_view`，见第 7 节。

### P0-2 蓄势观察池不可达

- **现象**：README:527 写"页面「⚡ 蓄势观察池」可看明细 / 手动重建"，但任何导航都到不了。
- **证据**：`_render_coil_pool_panel` 唯一调用点在 `monitor.py:181`，位于 `_render_monitor_panel` 内；而 `_render_monitor_panel` 仅被 `dashboard.py:113` import，全仓无调用（`_render_monitor_start` + `_render_monitor_settings` 被 `settings.py:343-345` 直接组合，绕过了 panel）。
- **影响**：一个完整功能（盘前五日筛选 + 手动重建 + 后台构建进度）在 UI 上等于不存在；后台仍在跑，用户看不到。
- **修法**：把蓄势池并入「扫描」页（见 7.1），或临时在监控 tab 末尾调用 `_render_coil_pool_panel()`。

### P0-3 领域层反向依赖 UI（以及 Streamlit）

- **证据 1**（9 个模块 `from sts.ui import dashboard as app`）：

| 模块 | 行 | 借用内容 | 正确归属 |
|---|---|---|---|
| `monitor/runner.py` | 18 | `_load_monitor_config` `_MonitorState` `_watch_codes` `_monitor_loop` | `monitor/state.py` `monitor/pool.py` `monitor/loop.py` |
| `backtest/v2.py` | 16 | `_fetch_history` `_normalize_history` `calculate_indicators` `evaluate_trade_signal` | `data/market.py` `core/indicators.py` `strategy/daily.py` |
| `backtest/portfolio.py` | 26 | 同上 | 同上 |
| `backtest/calibration.py` | 21 | 同上 | 同上 |
| `backtest/scanner.py` | 30 | 同上 | 同上 |
| `strategy/scanner.py` | 185 | 同上 | 同上 |
| `data/fund_flow.py` | 61 | `_fetch_intraday_fund_flow` | `data/market.py` |
| `data/sector_screener.py` | 25 | `_fetch_history` `_normalize_history` | `data/market.py` |
| `data/industry_map.py` | 139 | `_fetch_history` `_normalize_history` | `data/market.py` |

- **证据 2**：另有 14 个 `sts/ui` 之外的模块在模块级 `import streamlit`，其中 12 个从未使用（见 2.4）。因此"删掉 UI 就能解耦"并不成立——`core/common.py` 这种最底层的模块也在 import Streamlit。
- **影响**：① 后台进程/回测被迫加载 Streamlit（实测 1 912 个模块 / 0.97 秒）；② 单元测试为了测一个纯函数要 import 整个 UI；③ 循环依赖风险（UI→data→UI）随时会因为一次 import 顺序变成运行期 `ImportError`；④ `tests/test_signal_engine.py:140,292,306` 已经是在用 `app.evaluate_trade_signal` 做对照测试——测试在验证"UI 门面"和"策略实现"是否一致，而这个一致本该由结构保证。
- **修法**：逐个替换为直接 import（纯机械改动），删除 12 个未使用的 `import streamlit`，把 `data/market.py` / `monitor/state.py` 的缓存装饰器抽成可替换的 `core/cache.py`（`@cache_data` 在 Streamlit 环境用 `st.cache_data`，CLI 环境退回 `json_cache`），然后删除 dashboard 的一次性导入块；加 CI 护栏（9.3）。

### P0-4 路由维护点分散（详见 3.4）

- **修法**：路由表唯一化（`st.navigation` + 一张 `PAGES` 表），页面函数只接收参数、不自己改导航状态。

### P0-5 深链一次性、URL 不回写

- **现象**：`?page=board` 打开后 URL 立刻被 `clear()`（`dashboard.py:477-480`）；之后切到别的页面，URL 仍是原始地址（或已被清空）。刷新 = 回默认页；"后退" = 回到那个已被清空的 `?view=` 地址再被重放；`?page=portfolio&view=600519` 时 `view` 被 `page` 覆盖（先处理 view，再处理 page，后者改 `page_mode`），股票参数被静默丢弃。
- **影响**：README:77-78 宣传的"收藏红黑榜"只在第一次打开有效；从飞书/聊天里发的链接只能到首页。
- **修法**：URL 作为唯一真源（7.3），页面切换用 `st.switch_page(page, query_params={...})`。

---

### P1-1 「返回」按钮的语义是错的

`board.py:327-331` 与 `portfolio.py:1050-1054` 都有"← 返回看盘"，硬编码回单股页：

```python
st.session_state["page_mode"] = ""
st.session_state["bulk_view"] = ""
st.session_state["_pending_nav"] = "看盘"
```

- 从「总览」进红黑榜，点返回 → 去看盘，不是回总览。
- 侧边栏本来就在做导航，页面内再放一个"返回"是**重复导航**，且暗示了一个并不存在的历史栈。
- **修法**：删掉页面内返回；需要上下文返回时用 `st.page_link` 指向真实来源，或干脆不做（侧边栏足够）。

### P1-2 同一功能两套/三套实现，行为不一致

| 功能 | 实现 A | 实现 B | 实现 C | 不一致点 |
|---|---|---|---|---|
| AI 诊断 | 单股：`dashboard.py:608-791`（后台线程 + 15s 轮询，异步） | 组合：`portfolio.py:1519-1644`（同步阻塞在页面里） | — | 交互模型不同；状态键分两套（`analysis_*` vs `portfolio_*`） |
| 持仓导入 | 设置：`settings.py:69-131`（映射→校验→预览→合并/覆盖→**自动备份**） | 持仓页：`portfolio.py:846-871`（直接 `pd.read_csv` → 覆盖保存，**不校验、不备份**） | 死代码：`portfolio.py:873-908`（两套入口都无人调用） | 同一文件两种写入口径，一条路径会静默丢数据 |
| 成交流水导入 | 设置：`settings.py:133-192`（去重、预览、备份） | 无 | — | 尚可 |
| 持仓保存 | `_save_portfolio_data`（`portfolio.py:563-624`） | `importers.save_positions`（`importers.py:280`，注释自认"与 UI 的 `_save_portfolio_data` 口径一致"） | — | **业务口径（总资产/浮盈亏重算）写了两份**，注释就是证据 |

- **影响**：用户从持仓页导入会绕过备份和校验；两套 AI 诊断的体验（等 15 秒出结果 vs 页面卡住 90 秒）差异明显，但用户不知道原因。
- **修法**：合并为「一个导入向导」「一个报告面板」（7.5），业务口径下沉到 `services`，UI 只调用。

### P1-3 红黑榜与持仓页对同一份数据的判定口径不同

两边都跑 `_scan_holdings`，都对"否决"做市场/个股拆分，但关键词不同：

| 位置 | 判定"属于大盘"的关键词 |
|---|---|
| `board.py:80-88` `_is_market_reason` | `市场`、`中长期下降`、`情绪极差`、`家，涨停`、`家、涨停`；且"跑输"强制算个股 |
| `portfolio.py:1424-1444`（内联） | 只有 `市场`、`中长期` |

- **后果**：同一条否决理由在红黑榜算"大盘风险（不必每只都卖）"，在持仓页算"个股卖点"，两页结论可能相反。
- **修法**：把 `_split_vetoes` / `_is_market_reason` 提到 `strategy` 或 `services`，两页共用；这类"业务判定"不该住在页面里。

### P1-4 异步任务生命周期绑在脚本 run 上

`dashboard.py:725-758`：

```python
with st.spinner("AI 正在分析…（最多等待 15 秒）"):
    while time.time() < deadline:      # 阻塞脚本线程 15 秒
        ...
        time.sleep(0.4)
```

- 超过 15 秒就提示"处理中…可点刷新状态"，用户必须手动点按钮（`dashboard.py:756-758`）。
- `_AI_JOBS` 是模块级字典（`analysis.py:270-272`），**只在成功取走时 pop**；用户中途切页 → 任务结果永久驻留内存，无 TTL。
- 与自动刷新叠加：`st_autorefresh`（`dashboard.py:489-492`）在交易时段每 30–120 秒触发一次全量重跑，与 15 秒阻塞轮询互相打断。
- **修法**：`st.fragment(run_every=1.5)` 轮询 + 任务表加 TTL 清理；把任务状态放 `st.session_state["job:<id>"]` 而不是模块全局。

### P1-5 死代码与死导入（清单）

| 对象 | 位置 | 状态 |
|---|---|---|
| `_render_monitor_panel` | `monitor.py:161-181` | 无调用 → 蓄势池断链（P0-2） |
| `_render_coil_pool_panel` | `monitor.py:96-159` | 仅被上面那个死函数调用 |
| `_render_bulk_controls` | `charts.py:1105-1113` | 无调用（且它自己的跳转也漏 `_pending_nav`） |
| `_render_portfolio_update` | `portfolio.py:873-889` | 无调用 |
| `_render_portfolio_update_sidebar` | `portfolio.py:891-908` | 无调用 |
| `SYSTEM_PROMPT` / `_compact_recent` / `generate_analysis` | `dashboard.py:108` | dashboard 内无引用（多余导入；`_compact_recent` 实际由 `analysis.py` 内部使用） |
| `NAV_ITEMS` 的 key 字段 | `dashboard.py:198-205` | 从未读取 |
| `render_sidebar()` 返回的 `"page": "单股看盘"` | `dashboard.py:341` | 常量，所有页面都不使用 |
| 149 个全仓无引用的导入名 | 见 2.3 | 死导入 |

### P1-6 组件身份被手工"洗"来洗去

```python
# dashboard.py:288-298
if bulk_active:
    if not st.session_state.get("_bulk_searchbox_cleared"):
        st.session_state.pop("stock_searchbox", None)   # 手动销毁 widget 状态
```

- 同一 `st_searchbox` 组件在"侧边栏"用 `rerun_scope="fragment"`（`dashboard.py:192`），在"新增股票"里用 `rerun_scope="app"`（`portfolio.py:1664`），行为不同。
- 这类 `pop(key)` 是 Streamlit 里的"未定义行为区"（widget 状态与 Session State 同键），升级 Streamlit 时最容易坏。
- **修法**：不同用途不同 key；用 `st.form` 或显式 `key` 版本号做重置，不 pop。

---

### P2-1 下钻能力不一致

| 列表 | 能否点进单股 |
|---|---|
| 持仓表 | ✅ `<a href="?view=CODE">` |
| 红榜（买入候选） | ❌ 只能看代码，手动去侧边栏搜 |
| 黑榜（卖出候选） | ❌ 同上 |
| 批量看盘 | ✅ 靠侧边栏搜索（但会丢掉批量态） |
| 总览·最近交易 | ❌ |

- **修法**：所有列表统一 `st.dataframe(on_select="rerun", selection_mode="single-row")` → `router.go("chart", symbol=code)`（1.67 支持，实测签名已确认）。红榜"看到候选→立刻看图"是核心操作路径，现在断了。

### P2-2 表单提交后不重置、不定位

- `portfolio.py:917` `st.form("trade_form", clear_on_submit=False)` + 成功后 `st.rerun()` → 表单保留上一次的代码/价格/数量，容易重复记账；成功提示 `trade_flash` 出现在页面最顶部，而用户视线在表单处。
- 设置页导入成功后 `st.rerun()`，`file_uploader` 仍持有文件，可再次导入。
- **修法**：`clear_on_submit=True`（成功时）+ 把 flash 放在操作区旁；或用 `st.toast`。

### P2-3 文档与实现漂移

| 文档 | 内容 | 实际 |
|---|---|---|
| README:737 | "启动后在侧边栏「AI 设置」里临时填写" | 侧边栏已无 AI 设置，在「设置 → AI 模型」 |
| README:67-74 | 导航说明里「总览」写了两遍（重复条目） | 6 个导航项 |
| README:882 | `dashboard.py  # 入口壳 + 侧边栏 + 看盘页 + main（~640 行）` | 796 行，且已包含 AI 诊断与决策闸门 |
| README:527 | 页面「⚡ 蓄势观察池」 | 不可达（P0-2） |

### P2-4 UI 测试只覆盖到"页面里的纯函数"，没有一条覆盖导航

- `tests/` 23 个文件里，与 UI 相关的是 2 个：
  - `tests/test_board.py:11` 直接 `from sts.ui.pages import board`，测 `_split_vetoes` / `_sell_rank`；
  - `tests/test_gate_flow.py` 测闸门图的数据结构。
- 也就是说：**页面内的业务函数被测了，但"从哪进、从哪出、状态对不对"完全没测**；`grep AppTest` 全仓为 0。
- 副作用：为了测一个纯函数，`test_board` 必须 import 一个页面模块 → 连带拉起 Streamlit/Plotly（`import sts.ui.pages.board` 的传递依赖）。这也是"业务判定住在页面里"的又一个代价。
- **修法**：把 `_split_vetoes`/`_sell_rank` 下沉到 `viewmodels/`，用普通单测；导航用官方 `streamlit.testing.v1.AppTest`（1.67 已装，已验证）补路由测试，见 9.1。

### P2-5 静默失败：UI 层 102 处 `except Exception`

```
grep -c "except Exception" sts/ui → 102
```

不少是 `pass`（如 `dashboard.py:402-403`、`board.py:76-77`、`portfolio.py:1186-1187`）。典型后果：监控自动恢复失败、市场状态拉取失败，用户看到的是"少了一块内容"，没有任何提示。适度的降级是好事，但**没有一处把降级写进可见状态**，排障全靠翻日志。

### P2-6 样式与 Streamlit DOM 强耦合

`styles.py:96-122`：隐藏侧边栏拖拽手柄、固定 300px、用 `[role="radiogroup"]`/`[data-baseweb="radio"]`/`:has(input:checked)` 把单选框伪装成菜单。

- 这是 Streamlit 升级最常见的破碎点（内部 DOM 改名即失效）。
- 官方支持的自定义菜单方式是 `st.navigation(position="hidden")` + `st.page_link`，不需要这些选择器。
- **修法**：先用原生 `st.navigation` 侧栏（删掉 27 行 CSS 与整段 radio 逻辑）；若要保留视觉，再改用 `page_link` 列表。

---

## 5. 逐链路走查

| # | 链路 | 入口 | 状态变更 | 出口 / 返回 | 结论 |
|---|---|---|---|---|---|
| L1 | 冷启动 | 打开 `/` | `page_mode` 缺失 → `"overview"`，`bulk_view` → `"holdings"`（`dashboard.py:482-485`） | 总览 | ⚠️ 默认 `bulk_view="holdings"` 是一个导航里没有对应项的隐藏态：只要有任何代码写了 `page_mode` 而没写 `bulk_view`，就会静默落到批量看盘 |
| L2 | 侧边栏导航 | radio | `on_change` 正映射 | 各页 | ✅ 基本正确；⚠️ 被 L5/L8 绕过时高亮失配 |
| L3 | 全局搜索 → 单股 | 侧边栏搜索框（fragment） | `symbol_input` + `page_mode=""` + `bulk=""` + `_pending_nav="看盘"` + `rerun(scope="app")` | 看盘 | ✅ 正确（唯一写全 4 个键的地方）；⚠️ 从持仓/红黑榜搜索会**无提示离开当前页** |
| L4 | 持仓表 → 单股 | `<a href="?view=CODE">` | `?view` → 改 symbol/page/bulk，清 query | 看盘 | ❌ 不改 `nav_choice` → 高亮错乱；❌ 整页刷新，丢失 AI 报告等会话态；❌ URL 被清，后退异常 |
| L5 | 持仓 → 批量看盘 | 按钮 | `page_mode=""` + `bulk="holdings"` + rerun | 批量看盘 | ❌ 高亮停在"持仓"；❌ 再点"持仓"无反应（P0-1） |
| L6 | 总览 → 记账 | 两处 CTA（`overview.py:67`、`395`） | page/bulk/`_pending_nav` | 持仓页顶部 | ⚠️ 三键写全，但落到页面顶部而非记账区；两处 CTA 重复 |
| L7 | 红黑榜 ↔ 看盘 | "← 返回看盘" | 硬编码回单股 | 看盘 | ❌ 语义错（P1-1）；红榜/黑榜行**不可下钻**（P2-1） |
| L8 | 深链 `?page=` | 收藏/外链 | 显式映射 + 清 query | 对应页 | ⚠️ 只有首次有效；与 `?view=` 同时出现时丢 view |
| L9 | 设置 → 监控 | 设置 tab | 页面内 `st.rerun()` | — | ⚠️ 监控埋在设置里；蓄势池面板被绕过（P0-2） |
| L10 | 监控启动/暂停 | 按钮 | 写配置文件 + 起线程/进程 + rerun | 状态行 | ⚠️ 心跳解析逻辑在 `dashboard.py:246-253`、`monitor.py:434-447`、`monitor.py:464-474` **重复 3 份**，阈值与文案各不相同 |
| L11 | 单股 AI 诊断 | 按钮 | `ai_job_id` + 15s 阻塞轮询 | 本页 | ⚠️ 超时需手动刷新；`_AI_JOBS` 泄漏；`report_key` 不含"是否结构化"→ 切换模式不会让旧报告失效（`dashboard.py:629`） |
| L12 | 组合 AI 诊断 | 按钮 | 同步调用 LLM | 本页 | ⚠️ 全页阻塞；与 L11 状态键、交互模型完全不同 |

**汇总**：12 条链路中，**2 条完全正确（L2、L3）**，**3 条存在明确断链/错链（L4、L5、L7）**，其余 7 条有状态残留或体验缺口。没有一条链路能保证"刷新后原地不动"。

---

## 6. 对标优秀开源实践

### 6.1 Streamlit 官方已经把"路由"这件事做完了

当前固件 1.67.0 内置（均已在本机验证签名）：

| 能力 | 作用 | 本项目现状 |
|---|---|---|
| `st.navigation([st.Page(...)])` + `pg.run()` | 入口文件即路由器；页面 = 文件或函数；自动生成侧边栏/顶部导航 | 自研 radio + if 链 |
| `st.Page(..., url_path=..., icon=..., default=..., visibility="hidden")` | 每页独立 URL、图标、默认页；隐藏页仍可被 URL/`switch_page` 直达 | 无（假 `pages/` 目录） |
| `st.switch_page(page, query_params={...})` | **切页 + 写 URL 一步完成** | 手写 3 个 session 键 + rerun |
| `st.page_link(page, query_params=...)` | 声明式链接（表格里的下钻应走这条路或 `on_select`） | 原生 `<a href>` |
| `st.query_params` | URL ↔ 状态双向绑定 | 只读一次然后清空 |
| `st.fragment(run_every=...)` | 局部定时刷新（改 UI 局部，不整页重跑） | `st_autorefresh` 整页 + `sleep` 轮询 |
| `streamlit.testing.v1.AppTest` | 免浏览器跑页面、断言组件与跳转 | 未使用 |

> 官方文档明确：`st.navigation` 是"首选的多页方案"，入口文件充当 page router，放在入口文件的元素成为**所有页面共享的外框**（正好对应现在的"标题 + 刷新时间 + 侧边栏"），每页可用 `st.set_page_config` 覆盖 title/icon。
> 参考：[Define multipage apps with st.Page and st.navigation](https://docs.streamlit.io/develop/concepts/multipage-apps/page-and-navigation)、[Working with fragments](https://docs.streamlit.io/develop/concepts/architecture/fragments)。

**结论**：不需要 `st-pages`、`streamlit-option-menu` 等第三方方案，也不该继续自研。**你项目最初用的就是这套原生机制**——本条建议是把丢掉的接回来（见 2.0）。

### 6.2 原则一：URL 是导航状态的唯一真源

主流路由（Next.js App Router 的嵌套 layout + `searchParams`、React Router 的 `useSearchParams`、Django 的命名 URL）共享同一条约束：**任何回答"我在哪、我在看什么"的信息都必须能从 URL 还原**。

对照本项目：

- URL 只进不出（读完即 `clear()`）→ 刷新、后退、分享全部失效。
- 同一份信息存在 `page_mode`、`bulk_view`、`nav_choice`、`_pending_nav` 四个地方 → 天然不同步（P0-1 就是必然结果）。

### 6.3 原则二：依赖必须单向（UI → 领域）

Clean Architecture / Hexagonal 的共同红线：**domain 不知道 delivery 层存在**。一个可检验的等价判据是"删掉 UI 包，domain 层还能不能 import 并跑测试"。

- 本项目：删掉 `sts/ui` 后，`monitor/runner`、`backtest/` 下 4 个模块（另有 `scripts/` 5 个研究脚本）、`strategy/scanner`、3 个 data 模块全部 import 失败；而且**即便删掉 UI，仍有 12 个模块会 import Streamlit**。这就是 P0-3 的严重性。
- 正确形态：`sts/ui` 是唯一允许 import `services/data/strategy` 的层；反向边数量应为 0，并且可以由 CI 断言。

### 6.4 原则三：一个概念一个实现

成熟项目的共性不是"代码少"，而是**同一概念只有一个实现入口**：一个 Layout、一个 Dialog 组件、一个 Report 面板、一个 Wizard。

本项目在同一概念上有：2 套 AI 诊断、2 套持仓保存口径、3 套导入 UI、3 份心跳解析、2 份否决拆分规则。它们的差异不是"有意为之的定制"，而是**复制时漂移**——这正是"乱"的主观来源。

### 6.5 原则四：异步任务用"任务句柄 + 轮询"，不要阻塞脚本

- 反例：`time.sleep` 轮询 15 秒（`dashboard.py:731-737`）、同步等 LLM 90 秒（`portfolio.py:1557`、`call_llm` 的 `timeout=(10, 90)`）。
- 正例：任务表（`job_id → status/result/expires_at`）+ `@st.fragment(run_every="1.5s")` 渲染进度；任务表带 TTL，页面离开不泄漏。Streamlit 文档专门用这个场景介绍 `run_every`（citations above）。

### 6.6 原则五：路由必须可测

Django 有 URL resolver 测试，Next.js 有 route 快照测试。Streamlit 的等价物是 `AppTest`：可以 `at.run()`、断言 `at.sidebar.radio` / `at.button` / `at.session_state`、`at.switch_page` 的落地页。

本项目 6 500 行 UI、5 种跳转机制、0 条导航测试——这是所有 P0 能长期存活的根本原因。

---

## 7. 目标结构设计

### 7.1 信息架构：按"用户任务"分组，而不是按"实现文件"分组

```
看盘  ├─ 总览            /overview                （默认页，/ 自动重定向）
      ├─ 行情            /chart?symbol=600519     （单股，可被任意列表直达）
      └─ 自选与批量      /watchlist?scope=watchlist|holdings
组合  ├─ 持仓            /holdings                （组合概览 + 持仓表 + 技术扫描 + AI 组合诊断）
      └─ 交易            /trades                  （记一笔 + 流水/统计/导出）
机会  └─ 扫描            /screener?tab=buy|sell|coil
系统  ├─ 监控            /monitor                 （启动/暂停 + 设置 + 蓄势池进度）
      └─ 设置            /settings?tab=data|ai|display
```

相对现状的 4 个调整及理由：

| 调整 | 理由 |
|---|---|
| 「自选」改名「自选与批量」，`scope` 用一个参数表达 | 现在"自选"其实是一种列表模式，和"批量看盘·持仓"是同一页的两个 scope；拆成两个变量才产生了 15 种状态 |
| 从「持仓」拆出「交易」 | 记账/流水是独立任务，约占 `portfolio.py` 150 行，且总览的 CTA 是直接指向它 |
| 从「设置」拆出「监控」 | 监控是高频操作的运行态页面，不是配置；现在埋在设置第二个 tab 里，蓄势池因此彻底失踪 |
| 红黑榜 + 蓄势池合并为「扫描」 | 三者都是"候选/风险的批量输出"，共用下钻（→ /chart）与筛选 |

### 7.2 路由表（唯一真源）

```python
# sts/ui/router.py
from __future__ import annotations
import streamlit as st
from dataclasses import dataclass

@dataclass(frozen=True)
class Route:
    page: str
    symbol: str | None = None
    scope: str = "watchlist"      # watchlist | holdings
    tab: str | None = None        # 页面内 tab

# 页面注册表：新增页面只改这里
PAGES: dict[str, st.Page] = {
    "overview":  st.Page(render_overview,  title="总览",        url_path="overview",  default=True),
    "chart":     st.Page(render_chart,     title="行情",        url_path="chart"),
    "watchlist": st.Page(render_watchlist, title="自选与批量",  url_path="watchlist"),
    "holdings":  st.Page(render_holdings,  title="持仓",        url_path="holdings"),
    "trades":    st.Page(render_trades,    title="交易",        url_path="trades"),
    "screener":  st.Page(render_screener,  title="扫描",        url_path="screener"),
    "monitor":   st.Page(render_monitor,   title="监控",        url_path="monitor"),
    "settings":  st.Page(render_settings,  title="设置",        url_path="settings"),
}

def go(page: str, *, symbol: str | None = None, tab: str | None = None,
       scope: str | None = None) -> None:
    """切页 + 写 URL，一步到位。"""
    params = {k: v for k, v in {"symbol": symbol, "tab": tab, "scope": scope}.items() if v}
    st.switch_page(PAGES[page], query_params=params)

def route() -> Route:
    q = st.query_params
    return Route(
        page=st.session_state.get("_page", "overview"),  # 由 st.navigation 回填
        symbol=q.get("symbol"),
        scope=q.get("scope", "watchlist"),
        tab=q.get("tab"),
    )
```

入口（`app.py` / `dashboard.main`）变成官方推荐的"页面外框"：

```python
def main() -> None:
    st.set_page_config(page_title=APP_TITLE, page_icon="📈", layout="wide")
    inject_css()
    with st.sidebar:
        st.markdown("##### STS")
        st.page_link(PAGES["overview"], label="总览")
        st.page_link(PAGES["chart"],    label="行情")
        ...
    pg = st.navigation(list(PAGES.values()), position="hidden")
    st.session_state["_page"] = next(k for k, v in PAGES.items() if v is pg)
    pg.run()
```

> 若要保留现在的侧边栏观感，用 `position="hidden"` + `st.page_link` 列表（官方支持的自定义菜单方式），从而删掉 `styles.py:96-122` 那段 DOM hack。**不建议**继续用被伪装成菜单的 `st.radio`。

### 7.3 状态约定

| 存哪 | 放什么 | 禁止 |
|---|---|---|
| **URL** | 页面、`symbol`、`scope`、`tab`、图表周期/复权 | 放密码、放列表全量数据 |
| `session_state["draft:*"]` | 表单草稿（未提交的记账/导入输入） | 用裸键名 |
| `session_state["job:*"]` | 异步任务句柄（id、状态、过期时间） | 把报告正文常驻（用 job 结果 + TTL） |
| `session_state["pref:*"]` | 自动刷新、滚轮缩放等本地偏好 | 影响数据的设置 |

**明确删除**：`page_mode`、`bulk_view`、`nav_choice`、`_pending_nav`、`_bulk_searchbox_cleared`。

### 7.4 目录结构

```
sts/ui/
├── shell.py           # 外框：标题栏、刷新、侧边栏、st.navigation（替代 dashboard.py）
├── router.py          # 路由表 + go()/route()
├── styles.py          # 只留 CSS 与指标卡
├── components/        # 可复用块（原来散在各页）
│   ├── report_panel.py    # AI 报告面板（引擎提示/运行/轮询/闸门链/下载/免责声明）
│   ├── import_wizard.py   # 导入向导（映射→校验→预览→备份→合并/覆盖）
│   ├── holdings_table.py  # 持仓表（支持行选择下钻）
│   └── charts.py / signals.py / metrics.py
├── pages/             # 目录名沿用；真正生效的是 router.py 的 st.Page 注册表
│   ├── overview.py  chart.py  watchlist.py  holdings.py
│   ├── trades.py    screener.py  monitor.py  settings.py
└── viewmodels/        # 页面用的纯函数（无 st.* 依赖，可单测）
    ├── portfolio_vm.py   # 组合汇总、板块加权、否决拆分
    └── screener_vm.py
```

关键约束：

- `pages/*` **不允许** import 其他 `pages/*`（消灭 `settings→portfolio`、`board→portfolio`）。
- `pages/*` 不直接读写导航状态，只调 `router.go()`。
- 业务判定（如"这条否决算大盘还是个股"）放 `viewmodels/` 或更下层，不写在页面里。

### 7.5 两个核心组件的契约

**报告面板**（替代 `dashboard.py:608-791` + `portfolio.py:1519-1644`）：

```python
# components/report_panel.py
def render_report_panel(
    *,
    key: str,                       # 唯一命名空间，替代 analysis_*/portfolio_*
    title: str,
    engine_hint: str,
    run: Callable[[], JobHandle],    # 只负责"发起"，不负责"等"
    render_extra: Callable[[Any], None] | None = None,   # 决策闸门链
    download_name: str,
) -> None:
    """引擎提示 → 运行按钮 → fragment(run_every=1.5s) 轮询 → 陈旧检测 → 报告 → 闸门链 → 下载 → 免责声明"""
```

**导入向导**（替代 3 套导入）：

```python
# components/import_wizard.py
def render_import_wizard(
    *, kind: Literal["positions", "trades"],
    aliases: dict, required: list[str],
    on_commit: Callable[[pd.DataFrame], None],   # 内部统一 backup_ledger() 后提交
) -> None:
    """模板下载 → 上传 → 原始预览 → 列映射 → 校验报告 → 合并/覆盖 → 自动备份 → 提交"""
```

两个组件落地后，4 条 AI 路径收敛成 2 个调用点、3 套导入收敛成 1 个，P1-2 与 P2-2 一并消失。

### 7.6 旧 → 新 迁移映射

| 旧 | 新 | 备注 |
|---|---|---|
| `dashboard.py` 侧边栏 + radio | `shell.py` + `st.navigation` | 删 3 个状态变量 |
| `dashboard.py:439-480` 深链 | URL 原生 | `?page=board` → `/screener`；保留 301 式兼容可在 shell 里做一次重定向 |
| `dashboard.py:169-195` 搜索框 | `components/searchbox.py`，`go("chart", symbol=...)` | 从任意页发起都正确 |
| `dashboard.py:494-511` if 派发 | `pg.run()` | |
| `dashboard.py:608-791` 单股 AI | `report_panel` | |
| `portfolio.py:1519-1644` 组合 AI | `report_panel` | |
| `portfolio.py:873-960` 记账/流水 | `pages/trades.py` | 顺带修 P2-2 |
| `portfolio.py:846-908` 导入 | `import_wizard` | 删 2 个死函数 |
| `portfolio.py:1049-1061,1317` 跳转 | `router.go` / `on_select` | 修 P0-1、P2-1 |
| `board.py:327-331` 返回 | 删除 | 侧边栏已足够 |
| `monitor.py:161-181` 孤儿面板 | 并入 `pages/monitor.py` 顶部 | 修 P0-2 |
| `settings.py:343-345` 监控 tab | 移出到 `pages/monitor.py` | 设置剩 3 tab |
| `charts.py:1105-1113` 死控制 | 删除 | |
| 9 处 `from sts.ui import dashboard as app` | 直接 import 真实归属 | 修 P0-3 |

---

## 8. 分阶段实施计划

估算按单人对现有代码熟悉后计，含自测，不含评审等待。

### Stage 0：止血（0.5 人日）— 不改架构

| 任务 | 产出 |
|---|---|
| 两处补齐 `_pending_nav`（`portfolio.py:1058`、`dashboard.py:443`），删除 `charts.py:1108` 死代码 | 修好"点持仓没反应" |
| 在设置→监控 tab 末尾调用 `_render_coil_pool_panel()` | 蓄势池可见 |
| 删除「← 返回看盘」两处 | 去掉错误返回 |
| README 修正 4 处漂移（P2-3） | 文档与界面一致 |

**验收**：`L1–L12` 中不再有"无提示无反应"的链路。

### Stage 1：拆掉反向依赖（0.5 人日）

| 任务 | 产出 |
|---|---|
| 9 处 `app.xxx` 改为直接 import | 领域层不再依赖 UI |
| 删掉 12 个非 UI 模块里未使用的 `import streamlit` | 底层模块不再依赖 Web 框架 |
| `data/market.py` / `monitor/state.py` 的缓存装饰器抽到 `core/cache.py` | CLI 与 Web 共用缓存 |
| 删除 `dashboard.py` 的 149 个死导入 + 门面导入块 | 232 个导入降到 70 以内 |
| 加 CI 护栏 `tests/test_layering.py` | 防回归 |

**验收**：`python -c "import sts.monitor.pool"` 不再加载 streamlit；模块数从 1 912 降到 < 900（预估，主要去掉 streamlit/plotly/akshare）。

### Stage 2：回归原生多页（2–3 人日，核心）｜✅ 已完成，见第 11 节

分两步走，**先恢复机制，再调整 IA**，避免"机制 + 布局"同时动而失控：

**2a 最小回归（半天，先让原生导航跑起来）**

1. `app.py` → `sts.ui.shell.main()`；`shell.py` 里放标题栏、刷新、侧边栏搜索、`st.navigation`。
2. 现有 **4 个页面函数**（`render_overview_page` / `render_portfolio_page` / `render_board_page` / `render_settings_page`）**一行不改**，直接 `st.Page(fn, url_path=...)` 注册；剩下两个（看盘、自选/批量看盘）目前写在 `main()` 的 if 链里（`dashboard.py:507-511`、`513-791`），需要抽成 `render_chart_page()` / `render_watchlist_page()`——纯搬移，约 30–50 行。
3. 加一层**兼容垫片**（约 40 行）：每轮开始时把旧状态翻译成新路由——
   - `?view=CODE` → 切到 `/chart?symbol=CODE`；
   - `?page=slug` → 切到 `/slug`（因为 slug 沿用旧值，不需要映射表）；
   - 页面按钮写入的 `page_mode`/`bulk_view`/`_pending_nav` → 下一轮由垫片 `st.switch_page` 兑现，然后清空。
   这样 `portfolio.py:1058` 的批量看盘、`overview.py` 的记账 CTA、`dashboard.py:443` 的深链**全部自动变正确**，一行页面代码都不用动。
4. 删掉 `render_sidebar()` 里的 radio、`_on_nav_change`、`_nav_label` 和 `styles.py:104-122` 的导航 CSS。

**2b IA 调整（1.5–2 天）**：按 7.1 拆出「交易」「监控」，合并「扫描」，把 `scope`/`tab` 参数化；`url_path` 换成 7.1 的新路径，旧 slug 保留为 301 重定向（`?page=board` → `/screener`），最后把垫片里对 `page_mode` 的兼容删掉。

| 任务 | 产出 |
|---|---|
| `shell.py` + `st.navigation` + 兼容垫片 | 5 套跳转机制收敛为 1 套；P0-1/P0-5 直接消失 |
| 页面注册表 `PAGES` | 新增页面只改 1 处（原 5 处） |
| 列表下钻统一 `on_select` | 红榜/黑榜/持仓都能进行情 |
| 旧 `?page=`/`?view=` 兼容 | 旧收藏不失效 |

**验收**：旧 URL（`?page=board`、`?view=600519`）落地正确；任一状态刷新后原地不动；后退/前进符合预期；侧边栏高亮 100% 正确；6 个 URL 可直接分享。

### Stage 3：收敛重复实现（3–4 人日）

| 任务 | 产出 |
|---|---|
| `report_panel` 统一 4 条 AI 路径 | 异步一致、无泄漏（单股页 -180 行、组合页 -120 行） |
| `import_wizard` 统一 3 套导入，OCR/校正迁到 `components/` | 全部带备份与校验；`portfolio.py` 约 -500 行 |
| 记账/流水迁到 `pages/trades.py` | `portfolio.py` 再 -140 行 |
| 否决拆分、组合口径下沉 `viewmodels/services` | 红黑榜与持仓结论一致 |
| 删 5 个死函数 | |

**验收**：`ui/pages/` 单文件 ≤ 1 000 行（`portfolio.py` 由 1 669 降到约 900）；跨页 import 为 0。

### Stage 4：测试与文档（1–2 人日）

- 9.1 的 12 个 `AppTest` 用例；
- README 的 UI 章节按新 IA 重写（含路由表、状态约定截图）；
- 用 `python -m compileall` + 路由测试进 CI。

**总工期**：约 7.5–10 人日。**投入产出**：Stage 0+1 两天内就能拿到 80% 的"不再乱"体感。

### 不建议做的事

- ❌ 换成 React/Vue 重写界面（收益与风险不成比例，且后台进程依赖问题依旧存在）。
- ❌ 引入 `st-pages` / `streamlit-option-menu`（官方能力已覆盖，多引入一个依赖就多一份升级风险）。
- ❌ 保留两套导航（radio + `st.navigation`）做灰度——双真源正是当前问题的根因。

---

## 9. 验收与回归测试

### 9.1 路由单测（`streamlit.testing.v1.AppTest`，已确认可用）

| # | 用例 | 断言 |
|---|---|---|
| T1 | 冷启动 | 落地 `/`，页面 = 总览，侧边栏无选中态错乱 |
| T2 | 点击每个导航项 | `at.session_state["_page"]` 与渲染页一致；地址栏 path 同步 |
| T3 | 持仓 → 批量看盘 | 落地 `/watchlist?scope=holdings`；侧边栏高亮 = 自选与批量 |
| T4 | 持仓 → 批量 → 点侧边栏"持仓" | 页面变回持仓（现在会失败） |
| T5 | 任意列表点行 | 落地 `/chart?symbol=...`；`symbol` 与表格行一致 |
| T6 | `?symbol=600519` 直接打开 | 行情页 + 正确股票；URL 不被清空 |
| T7 | `?page=board` 旧链接 | 重定向到 `/screener` |
| T8 | 刷新（重跑）任意页 | 页面与 URL 不变 |
| T9 | 深链 `?symbol=600519&tab=buy` | 两个参数都保留（现在同类参数会被 `?page=` 覆盖） |
| T10 | 记账成功 | 表单清空 + 流水 +1 + 停留在当前页（不被 rerun 弹走） |
| T11 | 设置导入持仓 | 自动产生 `data/backups/<ts>/`；校验失败行不入库 |
| T12 | AI 任务未完成时切页 | 无异常；任务 60s 后过期清理（断言 `_JOBS` 长度回落） |

### 9.2 手工验收 checklist（浏览器）

- [ ] 12 条链路逐条走一遍，每条记录"入口 URL / 出口 URL"。
- [ ] 每个页面按 F5，停留位置不变。
- [ ] 后退/前进三次，不出现"空页面"或"重放已清空的参数"。
- [ ] 侧边栏高亮在 8 个页面 + 4 条下钻路径下全部正确。
- [ ] 窄屏（< 1 000px）下导航与表格可用。

### 9.3 CI 护栏（防止新债）

```python
# tests/test_layering.py
import pathlib

FORBIDDEN = ("sts.ui",)   # 领域层不得 import UI
def test_domain_does_not_import_ui():
    for p in pathlib.Path("sts").rglob("*.py"):
        if "sts/ui" in p.as_posix():
            continue
        src = p.read_text("utf-8")
        assert "from sts.ui" not in src, f"{p} 反向依赖 UI"
        assert "import sts.ui" not in src, f"{p} 反向依赖 UI"

def test_pages_do_not_import_pages():
    for p in pathlib.Path("sts/ui/pages").glob("*.py"):
        src = p.read_text("utf-8")
        assert "sts.ui.pages." not in src, f"{p} 页面互相 import"

def test_no_legacy_nav_state():
    for p in pathlib.Path("sts/ui").rglob("*.py"):
        src = p.read_text("utf-8")
        for key in ("page_mode", "bulk_view", "_pending_nav"):
            assert key not in src, f"{p} 仍在用旧导航状态 {key}"
```

---

## 10. 附录

### A. 证据索引（可直接跳转核对）

| 主题 | 位置 |
|---|---|
| 全应用导入块 | `sts/ui/dashboard.py:88-124` |
| 导航项定义 | `sts/ui/dashboard.py:198-205` |
| 状态→标签反查 | `sts/ui/dashboard.py:208-221` |
| 标签→状态正查 | `sts/ui/dashboard.py:224-243` |
| 侧边栏 radio + `_pending_nav` | `sts/ui/dashboard.py:256-271` |
| 搜索框组件重置 hack | `sts/ui/dashboard.py:287-298` |
| `cfg` 返回值（含恒量 `page`） | `sts/ui/dashboard.py:339-351` |
| `?view=` 深链 | `sts/ui/dashboard.py:439-451` |
| `?page=` 深链 | `sts/ui/dashboard.py:453-480` |
| 页内派发 | `sts/ui/dashboard.py:494-511` |
| 15 秒阻塞轮询 | `sts/ui/dashboard.py:726-758` |
| 批量看盘按钮（漏 `_pending_nav`） | `sts/ui/pages/portfolio.py:1058-1061` |
| 持仓表 HTML 链接（漏 `nav_choice`） | `sts/ui/pages/portfolio.py:1312-1321` |
| 死函数 | `sts/ui/pages/portfolio.py:873-908` |
| 无校验导入 | `sts/ui/pages/portfolio.py:846-871` |
| 否决拆分（与 board 不一致） | `sts/ui/pages/portfolio.py:1424-1444` |
| 报告 key 重复构造 | `sts/ui/pages/portfolio.py:1608-1618` |
| 页面互相 import | `sts/ui/pages/settings.py:24-28`、`sts/ui/pages/board.py:26` |
| 错误返回按钮 | `sts/ui/pages/board.py:327-331`、`sts/ui/pages/portfolio.py:1050-1054` |
| 大盘/个股判定 | `sts/ui/pages/board.py:80-99` |
| 孤儿面板 | `sts/ui/pages/monitor.py:161-181` |
| 心跳解析 3 份 | `sts/ui/dashboard.py:246-253`、`sts/ui/pages/monitor.py:434-447`、`464-474` |
| 死批量控件 | `sts/ui/charts.py:1105-1113` |
| DOM hack CSS | `sts/ui/styles.py:96-122` |
| 口径重复自述 | `sts/services/importers.py:286` |
| 反向依赖 9 处 | `monitor/runner.py:18`、`backtest/{v2,portfolio,calibration,scanner}.py`、`data/{fund_flow,sector_screener,industry_map}.py`、`strategy/scanner.py:185` |
| 后端未使用的 `import streamlit` | `core/common.py`、`core/indicators.py`、`data/portfolio_store.py`、`data/universe.py`、`monitor/{loop,pool,push,signals}.py`、`services/market.py`、`strategy/daily.py`（12 个；仅 `data/market.py`、`monitor/state.py` 真用缓存） |

### B. `session_state` 键清单（≈60 个，按命名空间归类）

> 统计口径：显式 `session_state[...]` / `.get()` / `.pop()` 访问。仅作 widget `key=` 使用的键（如 `trade_code`、`trade_price`、`overview_period`）未逐一列出，实际键总数更多。

| 命名空间 | 键 | 问题 |
|---|---|---|
| 导航 | `page_mode` `bulk_view` `nav_choice` `_pending_nav` `_bulk_searchbox_cleared` | 应全部删除 |
| 单股 AI | `analysis_report/_engine/_notice/_at/_elapsed/_key` `pa_flow` | 与组合 AI 重复 |
| 任务 | `ai_job_id/_started/_key` | 应并入 `job:*` |
| 组合 AI | `portfolio_report/_engine/_notice/_at/_key` `portfolio_pa_flow` | |
| 图表 | `chart_lookback` `chart_period` `adjust_label_choice` `_chart_period_fallback/_notice` | 应进 URL |
| 监控 | `monitor_*` | 表单草稿与持久配置混在 session 里 |
| 设置 | `settings_*` | |
| 表单 | `trade_*` `add_selected_code` `stock_searchbox` `portfolio_flash/trade_flash` | |
| 其他 | `symbol_input` `last_refresh_at` `auto_refresh_choice` `kline_wheel_zoom` `bulk_k_autoscale` `_monitor_settings_bot` | |

### C. 复现本报告的扫描脚本

```bash
# 依赖矩阵 / 未使用导入
.venv/bin/python - <<'PY'
import ast, pathlib
for p in sorted(pathlib.Path('sts/ui').rglob('*.py')):
    tree = ast.parse(p.read_text('utf-8')); imported = {}; used = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            for a in n.names: imported[a.asname or a.name] = n.lineno
        elif isinstance(n, ast.Import):
            for a in n.names: imported[a.asname or a.name.split('.')[0]] = n.lineno
        elif isinstance(n, ast.Name): used.add(n.id)
        elif isinstance(n, ast.Attribute):
            x = n
            while isinstance(x, ast.Attribute): x = x.value
            if isinstance(x, ast.Name): used.add(x.id)
    dead = {k: v for k, v in imported.items() if k not in used and k != 'annotations'}
    if dead: print(f"{p}: {len(dead)}/{len(imported)} 未使用")
PY

# 反向依赖
grep -rn "from sts.ui import dashboard" sts/ --include=*.py | grep -v "^sts/ui"

# 导航测试缺口
grep -rn "AppTest" tests/ || echo "无路由测试"
```

---

**报告完**（共 17 项发现：5×P0、6×P1、6×P2；建议按 Stage 0→3 推进，前两阶段约 1 人日即可拿到 80% 的改善）


---

## 11. 落地记录（Stage 2 已实施）

日期：2026-11-30。范围：2a 最小回归 + 2b IA 调整（Stage 1 / Stage 3 未做）。

### 11.1 现在的导航

```
看盘  ├─ 总览        /overview
      ├─ 行情        /chart?symbol=600519
      └─ 自选与批量  /watchlist?scope=watchlist|holdings
组合  ├─ 持仓        /holdings
      └─ 交易        /trades
机会  └─ 扫描        /screener?tab=buy|sell|coil
系统  ├─ 监控        /monitor
      └─ 设置        /settings?tab=data|ai|display
```

### 11.2 文件级变更

| 变更 | 文件 | 说明 |
|---|---|---|
| 新增 | `sts/ui/shell.py` | 外框 + `PAGE_SPECS` + `st.navigation` + 旧链接重定向（约 360 行） |
| 新增 | `sts/ui/router.py` | `go()` / `route()` / `set_param()`，唯一导航入口 |
| 新增 | `sts/ui/scan.py` | `scan_holdings` / `load_pa_bars`（从页面抽出，消除 page→page import） |
| 新增 | `sts/ui/pages/chart.py` | 单股看盘从 `dashboard.main()` 抽出（312 行，AI 面板已并入组件） |
| 新增 | `sts/ui/pages/watchlist.py` | 自选/批量合并，`scope` 参数化 |
| 新增 | `sts/ui/pages/trades.py` | 记账 + 流水从 `portfolio.py` 抽出 |
| 新增 | `sts/ui/pages/screener.py` | 红黑榜 + 蓄势池合并，`tab` 参数化，列表行可下钻 |
| 删除 | `sts/ui/dashboard.py` | Stage 1 完成后删除；旧 `app.xxx` 调用全部改为直接 import |
| 重写 | `sts/ui/pages/board.py` | 342 → 14 行兼容壳（re-export screener，测试不炸） |
| 瘦身 | `sts/ui/pages/portfolio.py` | 1 669 → 1 418 行；移除交易、两条死导入路径、错误返回、`page_mode` |
| 调整 | `sts/ui/pages/settings.py` | 移除「监控」tab（独立成页），tab 与 `?tab=` 同步 |
| 调整 | `sts/ui/pages/monitor.py` | 删除 2 个无人调用的面板；新增 `render_monitor_page` |
| 调整 | `sts/ui/pages/overview.py` | 3 处手写跳转改 `router.go`；去掉重复 CTA |
| 调整 | `sts/ui/charts.py` | `render_bulk_charts(mode=...)`；删除 `_render_bulk_controls` 死代码 |
| 删减 | `sts/ui/styles.py` | 删除 27 行导航 CSS（radio 伪装 / 固定 300px / 隐藏拖拽手柄） |
| 调整 | `app.py` | 改为 `from sts.ui.shell import main` |
| 测试 | `tests/test_routing.py` | 9 个用例：注册表自洽、旧链接解析、页面渲染 smoke |

### 11.3 旧机制的去向

| 旧机制 | 现在 |
|---|---|
| `page_mode` / `bulk_view` | 删除；页面 = URL 路径，`scope`/`tab` = URL 参数 |
| `nav_choice` + `st.radio` + `on_change` | 删除；`st.navigation` 维护选中态 |
| `_pending_nav` 消息总线 | 删除；`router.go()` 直接切页并写 URL |
| `?view=` / `?page=` 一次性深链 | 保留为兼容入口 → 一次重定向后清参 |
| `render_sidebar()` / `_nav_label()` / `_on_nav_change()` | 全部删除 |
| 页面内「← 返回看盘」 | 删除（侧边栏即导航） |
| 批量看盘作为隐藏状态 | `/watchlist?scope=holdings` 一等公民 |

### 11.4 验证结果

- `python -m unittest discover -s tests`：**293 通过**（新增 9 个路由用例，`test_board` 经兼容壳仍绿）。
- `AppTest.from_file("app.py")`：无异常，落地 `overview`。
- 页面级 smoke（`AppTest.from_string`）：`trades` / `settings` / `screener` / `monitor` / `watchlist` / `portfolio`(打桩行情) 均无异常。
- 静态：`compileall` 通过；新文件未使用导入为 0；`portfolio.py` / `monitor.py` 各清掉 22 / 29 个死导入。

### 11.5 Stage 1 + Stage 3 也已完成（同日）

**Stage 1：UI 门面已拆除**

- 15 个文件（9 个领域模块 + 5 个脚本 + 1 个测试）的 `from sts.ui import dashboard as app` 全部改为直接 import 真实归属；
- `sts/ui/dashboard.py` **已删除**，并由 `tests/test_layering.py` 防止复活；
- 顺手清掉后端 **269 个**、UI 包 **74 个**未使用导入（含 12 个模块里根本没用到的 `import streamlit`）；
- 验证：`import sts.monitor.runner` 不再加载任何 `sts.ui`（P0-3 的核心问题消失）。
- 卫生度：`dashboard.py` 的 232 个导入已随文件删除；UI 包导入名从 598 降到 420，未使用从 301 降到 1。

**Stage 3：重复实现已收敛**

| 重复项 | 处理 |
|---|---|
| 两套 AI 诊断面板（异步 sleep 轮询 vs 同步阻塞） | 合并为 `components/report_panel.py`：后台线程 + `st.fragment(run_every=1.5)` 轮询 + 统一陈旧检测/闸门链/下载 |
| 两套 AI 任务表（`analysis._AI_JOBS` 无 TTL） | 合并为 `sts/ui/jobs.py`：任务表 + 30 分钟 TTL 清理 |
| 三套导入 UI（设置映射校验版 / 持仓页裸覆盖 / 死代码） | 合并为 `components/import_wizard.py`；删除裸覆盖与不可达实现 |
| 持仓校正 OCR 四处散落、设置页反向 import 持仓页 | 抽成 `components/holding_editor.py`；`settings.py` 不再 import `pages/portfolio.py` |
| `board.py` 兼容壳 | 删除，测试直接指向 `screener` |

页面体积变化：`portfolio.py` 1 669 → **822** 行，`settings.py` 349 → **218** 行，`chart.py` 从 `dashboard` 抽出后 312 行。

**测试从 293 → 302 个**，新增覆盖：

- `tests/test_layering.py`：领域层不得 import UI、门面不得复活、页面不得互相 import；
- `tests/test_shell_routing.py`：用替身接管 `st.navigation` / `st.switch_page`，断言语义——
  - 选中「设置/交易/扫描」时 `session_state["_page"]` 与渲染区块一致；
  - `?page=board` → 跳「扫描」且 `tab=buy`、`?view=600519` → 跳「行情」且带 `symbol`、`?page=portfolio` → 「持仓」；
  - 面板异步流：点击 → 后台任务 → 轮询 → 报告与引擎信息落到页面。

### 11.6 已知边界（剩余）

1. **`data/market.py` 与 `monitor/state.py` 仍 import streamlit**：用 `st.cache_data` / `st.cache_resource` / `st.session_state` 做缓存。因此 CLI 进程虽然不再加载 UI，仍会间接加载 Streamlit。彻底解耦需要 `core/cache.py`（缓存 + 会话状态抽象），属行为敏感改动，建议单独一轮做。
2. **两套缓存口径**（`st.cache_data` 与 `core/json_cache`）仍并存；`_save_portfolio_data` / `importers.save_positions` 的重算口径仍然重复（P1-2 的持仓保存一半）。
3. **AI 计算仍在线程里跑页面闭包**：代码可读，但若要做多用户并发，建议改成 jobs 里存纯数据快照的形态。
4. 旧 `?page=` 链接会在一次重定向后清参：有意为之。
