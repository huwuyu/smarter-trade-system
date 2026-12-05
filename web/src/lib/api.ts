/** 每个后端资源一个函数，页面不直接拼路径。 */
import { downloadUrl, getJson, sendJson } from '@/lib/http'
import type {
  AIConfig,
  AIDiagnosisResponse,
  AnalysisResponse,
  BatchQuote,
  BoardsResponse,
  CashResponse,
  Clock,
  CommodityRow,
  GlobalStatusResponse,
  FundRow,
  FuturesAIResponse,
  FuturesDetailResponse,
  Health,
  IndexRow,
  MarketOverview,
  MonitorLogRow,
  MonitorState,
  PicksResponse,
  PortfolioResponse,
  Quote,
  RisksResponse,
  SearchItem,
  SettingsStatus,
  StockDetail,
  TradesResponse,
  WatchlistResponse,
  Bar,
  IntradayRow,
  Breadth,
  SentimentResponse,
  TemperatureResponse,
} from '@/types/api'

// meta
export const api = {
  health: () => getJson<Health>('/health'),
  clock: () => getJson<Clock>('/clock'),
  globalStatus: () => getJson<GlobalStatusResponse>('/market/global-status'),
  search: (q: string) => getJson<{ items: SearchItem[] }>('/search', { q }),
  refresh: () => sendJson<{ ok: boolean }>('POST', '/market/refresh'),

  // market
  indices: (group?: string) => getJson<{ rows: IndexRow[]; breadth: Breadth; asof: string }>('/market/indices', { group }),
  boards: (kind: 'industry' | 'concept' = 'industry', withFlow = false) =>
    getJson<BoardsResponse>('/market/boards', { kind, with_flow: withFlow ? 'true' : 'false' }),
  temperature: () => getJson<TemperatureResponse>('/market/temperature'),
  sentiment: () => getJson<SentimentResponse>('/market/sentiment'),
  indexHistory: (code: string, days = 250) =>
    getJson<{ bars: Bar[]; source: string }>('/market/index-history', { code, days }),
  indexIntraday: (code: string) =>
    getJson<{ rows: IntradayRow[]; prev_close: number | null; source: string }>('/market/index-intraday', { code }),
  commodities: (group?: string) => getJson<{ rows: CommodityRow[]; breadth: Breadth }>('/market/commodities', { group }),
  commodityTrend: (codes: string[], days = 20) =>
    getJson<{ trends: Record<string, number[]>; days: number; source: string }>(
      '/market/commodity-trend',
      { codes: codes.join(','), days },
    ),
  overview: () => getJson<MarketOverview>('/market/overview'),
  indexTrend: (codes: string[], days = 20) =>
    getJson<{ trends: Record<string, number[]>; days: number; source: string }>(
      '/market/index-trend',
      { codes: codes.join(','), days },
    ),

  // futures（期货详情）
  futuresDetail: (code: string, lookback = 250) =>
    getJson<FuturesDetailResponse>(`/futures/${code}/detail`, { lookback }),
  futuresAI: (code: string, useLlm = true, force = false) =>
    sendJson<FuturesAIResponse>('POST', `/futures/${code}/ai?use_llm=${useLlm}&force=${force}`, {}),

  // stocks
  quote: (symbol: string) => getJson<Quote>(`/stocks/${symbol}/quote`),
  history: (symbol: string, lookback = 250) =>
    getJson<{ bars: Bar[]; source: string }>(`/stocks/${symbol}/history`, { lookback }),
  intraday: (symbol: string, days = 1) =>
    getJson<{ rows: IntradayRow[] }>(`/stocks/${symbol}/intraday`, { days }),
  detail: (symbol: string, lookback = 250) =>
    getJson<StockDetail>(`/stocks/${symbol}/detail`, { lookback }),
  aiDiagnose: (symbol: string, useLlm = true, force = false) =>
    sendJson<AIDiagnosisResponse>(
      'POST',
      `/stocks/${symbol}/ai?use_llm=${useLlm}&force=${force}`,
      {},
    ),
  signal: (symbol: string) =>
    getJson<{ symbol: string; signal: Record<string, unknown> }>(`/stocks/${symbol}/signal`),
  batch: (codes: string[]) =>
    getJson<{ items: BatchQuote[] }>('/stocks/batch', { codes: codes.join(',') }),

  // portfolio
  portfolio: () => getJson<PortfolioResponse>('/portfolio'),
  position: (code: string) => getJson<Record<string, unknown>>(`/portfolio/${code}`),
  cash: () => getJson<CashResponse>('/cash'),
  setCash: (amount: number, reason = '对账', note = '') =>
    sendJson<{ ok: boolean }>('POST', '/cash', { amount, reason, note }),
  updatePosition: (code: string, body: { quantity: number; cost: number; watched?: boolean; reason?: string }) =>
    sendJson<{ ok: boolean }>('PUT', `/portfolio/${code}`, body),

  // trades
  trades: (params: { period?: string; code?: string; side?: string; start?: string; end?: string }) =>
    getJson<TradesResponse>('/trades', params),
  tradeSummary: () => getJson<{ by_code: unknown[]; by_month: unknown[] }>('/trades/summary'),
  analysis: (period = 'all') => getJson<AnalysisResponse>('/trades/analysis', { period }),
  recordTrade: (body: Record<string, unknown>) => sendJson<{ ok: boolean }>('POST', '/trades', body),
  // 用稳定 key（日期+代码+方向+价格+数量）删除，位置无关：
  // 列表是按日期倒序的，用行号会删错行。
  deleteTrade: (key: { date: string; code: string; side: string; price: number; quantity: number }) =>
    sendJson<{ ok: boolean }>('DELETE', '/trades', key),
  recordBatch: (rows: Record<string, unknown>[]) => sendJson<{ ok: boolean }>('POST', '/trades/batch', { rows }),
  exportTrades: (params: { period?: string; code?: string; side?: string }) => downloadUrl('/trades/export', params),

  // watchlist
  watchlist: (kind = 'all') => getJson<WatchlistResponse>('/watchlist', { kind }),
  setWatch: (code: string, watched: boolean) =>
    sendJson<{ ok: boolean }>('PUT', `/watchlist/${code}`, { watched }),

  // funds
  funds: () => getJson<{ rows: FundRow[]; summary: Record<string, number> }>('/funds'),
  refreshFunds: () => sendJson<Record<string, unknown>>('POST', '/funds/refresh'),

  // screener
  picks: () => getJson<PicksResponse>('/screener/picks'),
  scanPicks: () => sendJson<Record<string, unknown>>('POST', '/screener/picks/scan', {}),
  risks: (onlyAction = false) => getJson<RisksResponse>('/screener/risks', { only_action: onlyAction ? 'true' : 'false' }),
  coil: () => getJson<{ rows: Record<string, unknown>[]; count: number }>('/screener/coil'),

  // monitor
  monitorState: () => getJson<MonitorState>('/monitor/state'),
  monitorLogs: (limit = 50) => getJson<{ rows: MonitorLogRow[]; source: string }>('/monitor/logs', { limit }),
  monitorStart: (botId?: string) => sendJson<{ ok: boolean }>('POST', '/monitor/start', { bot_id: botId }),
  monitorStop: () => sendJson<{ ok: boolean }>('POST', '/monitor/stop'),
  monitorTest: (botId?: string) => sendJson<{ ok: boolean }>('POST', '/monitor/test', { bot_id: botId }),
  monitorPool: () => getJson<{ codes: string[]; count: number; watch_mode?: string }>('/monitor/pool'),
  saveScope: (scope: Record<string, unknown>) => sendJson<{ ok: boolean }>('PUT', '/monitor/scope', { scope }),

  // settings
  settingsStatus: () => getJson<SettingsStatus>('/settings/status'),
  backup: () => sendJson<{ ok: boolean; id: string }>('POST', '/settings/backup'),
  restore: (id: string) => sendJson<{ ok: boolean }>('POST', `/settings/restore/${id}`),
  aiConfig: () => getJson<AIConfig>('/settings/ai'),
  saveAI: (body: { api_key: string; base_url: string; model: string }) =>
    sendJson<{ ok: boolean }>('PUT', '/settings/ai', body),
}
