/** 后端接口返回结构（与 sts/api/routers 一一对应）。 */

export type Nullable<T> = T | null

export interface Health {
  ok: boolean
  version: string
  now: string
}

export interface Clock {
  now: string
  time: string
  is_open: boolean
  label: string
}

/** 全球行情：单个市场的交易时段状态与缓存过期时间。 */
export interface GlobalMarketStatus {
  phase: '交易中' | '午休' | '盘前' | '已收盘' | '休市'
  local_time: string
  trading_day: string
  expiry: number
  timezone: string
  note: string
  next_refresh_in: number
}

export interface GlobalStatusResponse {
  markets: Record<string, GlobalMarketStatus>
  active_groups: string[]
  any_open: boolean
  next_refresh_in: number
  now: string
}

export interface SearchItem {
  label: string
  code: string
}

export interface Breadth {
  count: number
  up: number
  down: number
  flat: number
  avg: Nullable<number>
  median: Nullable<number>
}

export interface IndexRow {
  name: string
  group: string
  /** 腾讯 / 新浪代码，如 sh000001；指数卡 sparkline 用它取走势。 */
  code: string
  price: Nullable<number>
  change: Nullable<number>
  pct: Nullable<number>
  high: Nullable<number>
  low: Nullable<number>
  prev: Nullable<number>
  /** 成交额（元）；港美股等上游不提供时为 null。 */
  amount: Nullable<number>
  source: string
  asof: string
}

export interface BoardRow {
  name: string
  pct: Nullable<number>
  up: Nullable<number>
  down: Nullable<number>
  leader: string
  leader_pct: Nullable<number>
  weight: Nullable<number>
  turnover: Nullable<number>
  source: string
  asof: string
  /** 板块主力净流入（亿元）；资金流不可用时为 null（前端整列隐藏）。 */
  main_net?: Nullable<number>
}

export interface BoardsResponse {
  rows: BoardRow[]
  all: BoardRow[]
  source: string
  asof: string
  note: string
  breadth: Breadth
  /** 实际生效口径：概念不可用时服务端降级为 industry。 */
  kind?: 'industry' | 'concept'
  requested_kind?: 'industry' | 'concept'
  flow_available?: boolean
}

export type ItemStatus = 'ok' | 'unavailable' | 'empty'

export interface ViewItem<T> {
  value: T | null
  status: ItemStatus
  reason: string
  unit: string
}

export interface TemperatureResponse {
  as_of: string
  source: string
  items: {
    advance_decline: ViewItem<{ up: number; down: number }>
    limit: ViewItem<{ limit_up: number; limit_down: number }>
    turnover: ViewItem<number>
    northbound: ViewItem<number>
    main_net: ViewItem<number>
  }
}

export interface SentimentMetrics {
  limit_up: number
  gem20_count: number
  blast_count: number
  max_board: number
  blast_rate: Nullable<number>
  ladder: { '1板': number; '2板': number; '3板+': number }
}

export interface SentimentResponse {
  as_of: string
  source: string
  trade_date: string
  status: ItemStatus | 'unavailable'
  reason: string
  metrics: SentimentMetrics | null
  scope: string
}

export interface CommodityRow {
  name: string
  group: string
  /** 新浪代码，如 nf_AU0 / hf_GC；期货卡 sparkline 用它取走势。 */
  code: string
  price: Nullable<number>
  change: Nullable<number>
  pct: Nullable<number>
  /** 昨收 / 昨结，sparkline 的基准线。 */
  prev: Nullable<number>
  source: string
  asof: string
}

export interface MarketOverview {
  indices: IndexRow[]
  a_indices: IndexRow[]
  indices_breadth: Breadth
  boards: BoardRow[]
  boards_source: string
  boards_breadth: Breadth
  commodities: CommodityRow[]
  commodities_breadth: Breadth
}

export interface Quote {
  symbol: string
  ok: boolean
  source: string
  error: string
  name: string
  price: Nullable<number>
  change: Nullable<number>
  pct: Nullable<number>
  open: Nullable<number>
  high: Nullable<number>
  low: Nullable<number>
  prev_close: Nullable<number>
  volume: Nullable<number>
  amount: Nullable<number>
  turnover: Nullable<number>
  volume_ratio: Nullable<number>
  pe: Nullable<number>
  total_mv: Nullable<number>
  float_mv: Nullable<number>
  quote: Record<string, unknown>
}

export interface Bar {
  日期: string
  开盘: number
  收盘: number
  最高: number
  最低: number
  成交量: number
  成交额: number
  涨跌幅: number
  MA5?: Nullable<number>
  MA20?: Nullable<number>
  MA60?: Nullable<number>
  DIF?: Nullable<number>
  DEA?: Nullable<number>
  MACD?: Nullable<number>
  RSI14?: Nullable<number>
  ATR_PCT?: Nullable<number>
  [key: string]: unknown
}

export interface IntradayRow {
  时间: string
  价格: number
  /** 累计成交量；上游不提供时（如外盘期货）为 null。 */
  累计量: number | null
  /** 该分钟成交量；上游不提供时（如外盘期货）为 null。 */
  成交量: number | null
  /** 上游直接给出的均价（如新浪期货）；缺省时组件按成交量自行加权。 */
  均价?: number | null
}

export interface IntradayFlowRow {
  时间: string
  大单: number | null
  超大单: number | null
  主力?: number | null
}

/** 后端 /stocks/{code}/detail 的 flow：汇总字段 + 分钟级 rows（不是数组）。 */
export interface IntradayFlow {
  time?: string | null
  main?: number | null
  large?: number | null
  super_large?: number | null
  large_total?: number | null
  rows: IntradayFlowRow[]
}

export interface AIDiagnosisResponse {
  symbol: string
  engine: string
  /** local | local_fallback | llm */
  source: string
  model: string
  fallback_reason: string[]
  markdown: string
  decision: Record<string, unknown>
  elapsed?: number | null
  warnings?: string[]
  position?: { quantity: number; cost: number; name?: string } | null
}

export interface StockDetail {
  metrics: Record<string, unknown> & {
    name?: string
    price?: number
    change_pct?: number
    v2?: Record<string, unknown>
  }
  warnings: string[]
  bars: Bar[]
  intraday: IntradayRow[]
  flow?: IntradayFlow | null
}

export interface PositionRow {
  code: string
  name: string
  quantity: number
  available: Nullable<number>
  cost: number
  price: number
  market_value: Nullable<number>
  pnl: Nullable<number>
  pnl_pct: Nullable<number>
  asset_type: string
  sector: string
  note: string
  watched: boolean
}

export interface PortfolioSummary {
  total_assets: Nullable<number>
  market_value: Nullable<number>
  cost_value: Nullable<number>
  floating_pnl: Nullable<number>
  floating_pnl_pct: Nullable<number>
  cash: Nullable<number>
  other_assets: Nullable<number>
  position_ratio: Nullable<number>
  top1: Nullable<number>
  top3: Nullable<number>
  hhi: Nullable<number>
  day_pnl: Nullable<number>
  day_pnl_pct: Nullable<number>
  as_of: string
  source: string
}

export interface PortfolioResponse {
  rows: PositionRow[]
  counts: { all: number; stocks: number; funds: number; watched: number }
  summary: PortfolioSummary
  sectors: { name: string; pct: Nullable<number> }[]
}

export interface TradeRow {
  日期: string
  时间?: string
  代码: string
  名称: string
  方向: string
  价格: number
  数量: number
  金额: number
  手续费: number
  实现盈亏: number
  备注: string
}

export interface TradeStats {
  count: number
  buy_count: number
  sell_count: number
  buy_amount: number
  sell_amount: number
  fees: number
  realized: number
  win_count: number
  loss_count: number
  win_rate: Nullable<number>
}

export interface TradesResponse {
  rows: TradeRow[]
  stats: TradeStats
  total: number
  truncated: boolean
}

export interface EquityPoint {
  日期: string
  累计盈亏: number
  权益: number
  回撤: number
}

export interface ClosedTrade {
  代码: string
  名称: string
  // 未匹配的平仓没有买入日/买入价，后端返回 null
  买入日: Nullable<string>
  卖出日: Nullable<string>
  数量: number
  买入价: Nullable<number>
  卖出价: Nullable<number>
  持有天数: Nullable<number>
  实现盈亏: Nullable<number>
  收益率: Nullable<number>
  结果: string
  匹配批次: number
}

export interface AnalysisResponse {
  period: string
  metrics: Record<string, number | string | null>
  equity_curve: EquityPoint[]
  monthly: { 月份: string; 买入金额: number; 卖出金额: number; 实现盈亏: number; 笔数: number }[]
  calendar: { year: number; month: number; weeks: { day: number; pnl: number; count: number }[][] }
  closed_summary: Record<string, number | null>
  closed: ClosedTrade[]
  by_code: { 代码: string; 名称: string; 实现盈亏: number; 笔数: number }[]
  recent: TradeRow[]
}

export interface WatchRow {
  code: string
  name: string
  asset_type: string
  kind: 'stock' | 'offfund' | 'etf'
  sector: string
  price: number
  cost: number
  quantity: number
  held: boolean
  market_value: Nullable<number>
  pnl: Nullable<number>
  pnl_pct: Nullable<number>
  note: string
}

export interface WatchlistResponse {
  rows: WatchRow[]
  counts: { all: number; stock: number; offfund: number; etf: number }
}

export interface BatchQuote {
  code: string
  name: string
  price: Nullable<number>
  pct: Nullable<number>
  change: Nullable<number>
  open: Nullable<number>
  high: Nullable<number>
  low: Nullable<number>
  prev_close: Nullable<number>
  volume: Nullable<number>
  amount: Nullable<number>
  turnover: Nullable<number>
  volume_ratio: Nullable<number>
  float_mv: Nullable<number>
  ok: boolean
}

export interface PickRow {
  rank: number
  code: string
  name: string
  price: Nullable<number>
  pct: Nullable<number>
  score: number
  signal: string
  position: number
  stop: Nullable<number>
  action: string
  reason: string
  strength: Nullable<number>
  regime: Nullable<string>
  market_veto: boolean
  vetoes: string[]
  industry: { available?: boolean; name?: string; strength?: number } | null
  chase_risk: boolean
  bias20: Nullable<number>
  data_date: Nullable<string>
  pa: Record<string, unknown> | null
}

export interface PicksResponse {
  picks: PickRow[]
  generated_at: string
  stats: Record<string, number>
  keywords: string
}

export interface RiskRow {
  rank: number
  label: string
  code: string
  name: string
  price: Nullable<number>
  pct: Nullable<number>
  cost: Nullable<number>
  pnl_pct: Nullable<number>
  quantity: Nullable<number>
  signal: string
  defensive_stop: Nullable<number>
  distance_pct: Nullable<number>
  advice: string
  reason: string
  error: string
}

export interface RisksResponse {
  rows: RiskRow[]
  all_rows: RiskRow[]
  counts: Record<string, number>
  market_notes: string[]
  scanned: number
}

export interface MonitorState {
  bots: { id: string; name: string; kind: string; tested: boolean; has_webhook: boolean }[]
  active_bot: string
  auto_start: boolean
  scope: Record<string, unknown>
  running: boolean
  runner: {
    in_process: boolean
    external_process: boolean
    phase: string
    last_check: string
    last_error: string
    heartbeat: Record<string, unknown>
  }
  alerts: { time: string; message: string }[]
}

export interface MonitorLogRow {
  time?: string
  message?: string
  kind?: string
  [key: string]: unknown
}

export interface SettingsStatus {
  files: { name: string; size: number; updated_at: string }[]
  backups: { id: string; files: string[] }[]
  counts: { holdings: number; watched: number; trades: number }
  summary: { total_assets: Nullable<number>; cash: Nullable<number>; as_of: string }
}

export interface AIConfig {
  configured: boolean
  api_key_masked: string
  base_url: string
  model: string
}

export interface CashLogRow {
  日期: string
  调整前: Nullable<number>
  调整后: Nullable<number>
  差额: Nullable<number>
  原因: string
  备注: string
}

export interface CashResponse {
  balance: Nullable<number>
  history: CashLogRow[]
}

export interface FundRow {
  code: string
  name: string
  shares: number
  cost_nav: number
  nav: number
  market_value: Nullable<number>
  pnl: Nullable<number>
  pnl_pct: Nullable<number>
  watched: boolean
  note: string
}

// ---------------------------------------------------------------------------
// 期货详情（/api/futures/*）。外盘无成交量 / 持仓量 / 成交额，统一为 null，前端显示「—」。
// ---------------------------------------------------------------------------
export interface FuturesMeta {
  code: string
  name: string
  group: string
  kind: 'nf' | 'hf'
}

export interface FuturesQuote {
  ok: boolean
  price: number | null
  prev: number | null
  open: number | null
  high: number | null
  low: number | null
  volume: number | null
  position: number | null
  asof: string
}

export interface FuturesLocal {
  enough: boolean
  bars: number
  ma5?: number | null
  ma20?: number | null
  macd?: number | null
  dif?: number | null
  dea?: number | null
  rsi14?: number | null
  atr_pct?: number | null
  pos20?: number | null
  range_pct?: number | null
  oi_change_pct?: number | null
  close?: number | null
  prev_close?: number | null
  date?: string
}

export interface FuturesRule {
  item: string
  view: string
  basis: string
}

/** 与 Bar 字段一致；外盘的成交量、成交额为 null（CandleChart 不读取成交额）。 */
export interface FuturesBar {
  日期: string
  开盘: number
  收盘: number
  最高: number
  最低: number
  成交量: number | null
  成交额: number | null
  涨跌幅: number | null
  MA5: number | null
  MA20: number | null
  DIF: number | null
  DEA: number | null
  MACD: number | null
}

export interface FuturesMinute {
  time: string
  price: number
  avg: number | null
  volume: number | null
  cum_volume: number | null
}

export interface FuturesDetailResponse {
  meta: FuturesMeta
  quote: FuturesQuote
  local: FuturesLocal
  rules: FuturesRule[]
  warnings: string[]
  bars: FuturesBar[]
  intraday: FuturesMinute[]
}

export interface FuturesAIResponse {
  code: string
  name: string
  asof: string
  disclaimer: string
  data_source: string
  engine: string
  source: string
  model: string
  fallback_reason: string[]
  markdown: string
}
