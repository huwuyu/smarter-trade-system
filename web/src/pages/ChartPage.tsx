/** 个股详情（S5 行情 / S6 持仓）：报价条 + K 线 + 信号卡 + 持仓 KPI。 */
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { AppShell } from '@/components/AppShell'
import { Tabs } from '@/components/Tabs'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Button, Card, CardHeader, Chip, EmptyState, LoadingRows, MetricCard, Notice, Skeleton } from '@/components/ui'
import { CandleChart, IntradayChart } from '@/components/charts'
import { resampleBars } from '@/lib/bars'
import { classNames, fmtMoney, fmtNum, fmtPct, fmtQty, fmtSigned, toneOf } from '@/lib/format'
import TradeFormDrawer from './trades/TradeFormDrawer'
import AIDiagnosisPanel, { type AIDiagnosisPayload } from './chart/AIDiagnosisPanel'
import { IconPlus, IconStar } from '@/components/Icons'

type ChartPeriod = 'intraday' | 'daily' | 'week' | 'month' | 'five'

/** 顺序即界面顺序：分时 → 日线 → 周K → 月K → 五日。 */
const PERIODS: { key: ChartPeriod; label: string; hint: string }[] = [
  { key: 'intraday', label: '分时', hint: '当日分时 · 均价 · MACDFS / 大单净量 / 分时量' },
  { key: 'daily', label: '日线', hint: '日线 · MA5 / MA20 · 成交量 · MACD' },
  { key: 'week', label: '周K', hint: '周线（日线聚合）· MA5 / MA20 · 成交量 · MACD' },
  { key: 'month', label: '月K', hint: '月线（日线聚合）· MA5 / MA20 · 成交量 · MACD' },
  { key: 'five', label: '五日', hint: '连续五个交易日分时 · 均价 · 三个副图' },
]

const TABS = [
  { key: 'quote', label: '行情' },
  { key: 'position', label: '持仓' },
]

export default function ChartPage() {
  const [params, setParams] = useSearchParams()
  const symbol = params.get('symbol') || ''
  const tab = params.get('tab') || 'quote'
  const [nonce, setNonce] = useState(0)
  const [tradeOpen, setTradeOpen] = useState(false)
  const [chartMode, setChartMode] = useState<ChartPeriod>('intraday')
  // 本地规则诊断：进页面就算，零成本、秒出
  const localAi = useAsync(
    () => (symbol ? api.aiDiagnose(symbol, false) : Promise.resolve(null)),
    [symbol, nonce],
    { enabled: Boolean(symbol) },
  )
  // AI 诊断：按需触发，大模型有调用成本
  const [ai, setAi] = useState<{ loading: boolean; data: AIDiagnosisPayload | null; error: string | null }>({
    loading: false,
    data: null,
    error: null,
  })

  const detail = useAsync(
    () => (symbol ? api.detail(symbol, 250) : Promise.resolve(null)),
    [symbol, nonce],
    { enabled: Boolean(symbol) },
  )
  // 周K / 月K 需要更长的日线窗口；只在切到这两个周期时才请求。
  const longDetail = useAsync(
    () => (symbol ? api.detail(symbol, 1200) : Promise.resolve(null)),
    [symbol, nonce],
    { enabled: Boolean(symbol) && (chartMode === 'week' || chartMode === 'month') },
  )
  // 五日分时：一次取 5 个交易日的分钟线。
  const fiveDay = useAsync(
    () => (symbol ? api.intraday(symbol, 5) : Promise.resolve(null)),
    [symbol, nonce],
    { enabled: Boolean(symbol) && chartMode === 'five' },
  )
  // 先看这只在不在持仓里：不在就不请求 /portfolio/{code}，
  // 否则控制台会持续出现预期内的 404 噪音。
  const portfolio = useAsync(() => api.portfolio(), [nonce])
  const held = (portfolio.data?.rows ?? []).some((row) => row.code === symbol && row.quantity > 0)
  const position = useAsync(
    () => (symbol && held ? api.position(symbol) : Promise.resolve(null)),
    [symbol, held, nonce],
    { enabled: Boolean(symbol) && held },
  )

  const runAI = () => {
    if (!symbol || ai.loading) return
    // 已经生成过就 force 一次，避免「重新生成」在 120s 缓存内拿回同一份结果
    const force = Boolean(ai.data)
    setAi({ loading: true, data: null, error: null })
    api
      .aiDiagnose(symbol, true, force)
      .then((payload) => {
        setAi({
          loading: false,
          data: {
            engine: payload.engine,
            markdown: payload.markdown,
            decision: (payload.decision ?? null) as AIDiagnosisPayload['decision'],
            elapsed: payload.elapsed ?? null,
            at: new Date().toLocaleString('zh-CN', { hour12: false }),
            source: payload.source,
            model: payload.model,
            fallbackReason: payload.fallback_reason,
            position: payload.position ?? null,
          },
          error: null,
        })
      })
      .catch((error: unknown) => setAi({ loading: false, data: null, error: error instanceof Error ? error.message : '诊断失败' }))
  }

  const setTab = (key: string) => {
    const next = new URLSearchParams(params)
    next.set('tab', key)
    setParams(next, { replace: true })
  }

  if (!symbol) {
    return (
      <AppShell title="个股详情">
        <EmptyState
          title="还没有选择标的"
          hint="用左侧搜索框输入代码 / 名称 / 拼音，或从行情、自选、持仓列表点任意一行进入。"
        />
      </AppShell>
    )
  }

  const metrics = detail.data?.metrics as Record<string, unknown> | undefined
  const v2 = (metrics?.v2 ?? {}) as Record<string, unknown>
  const name = String(metrics?.name ?? symbol)
  const price = typeof metrics?.price === 'number' ? metrics.price : null
  const changePct = typeof metrics?.change_pct === 'number' ? metrics.change_pct : null
  const positionData = (position.data as { position?: Record<string, unknown>; fifo?: Record<string, unknown>[] } | null) ?? null

  return (
    <AppShell
      title={name}
      subtitle={(() => {
        const industry = String(metrics?.industry ?? '').trim()
        // 腾讯行情源不拉个股资料，行业会是占位符「—」；此时只显示代码，不显示假行业。
        return industry && industry !== '—' ? `${symbol} · ${industry}` : symbol
      })()}
      onRefresh={() => {
        api.refresh().catch(() => undefined)
        setNonce((n) => n + 1)
      }}
    >
      <div className="space-y-5">
        <div className="flex items-center justify-between gap-4 flex-wrap">
          <Tabs items={TABS} active={tab} onChange={setTab} />
          <div className="flex items-center gap-2">
            <Button variant="secondary" size="sm" icon={<IconStar size={14} />} onClick={() => api.setWatch(symbol, true).then(() => setNonce((n) => n + 1)).catch(() => undefined)}>
              加入自选
            </Button>
            <Button variant="primary" size="sm" icon={<IconPlus size={14} />} onClick={() => setTradeOpen(true)}>
              记一笔
            </Button>
          </div>
        </div>

        {detail.loading && !detail.data ? (
          <div className="space-y-4">
            <Skeleton className="h-[88px]" />
            <Skeleton className="h-[320px]" />
          </div>
        ) : detail.error ? (
          <Notice tone="error">行情读取失败：{detail.error}</Notice>
        ) : (
          <>
            <QuoteStrip
              price={price}
              changePct={changePct}
              open={numOrNull(metrics?.open)}
              high={numOrNull(metrics?.high)}
              low={numOrNull(metrics?.low)}
              prevClose={numOrNull(metrics?.prev_close)}
              turnover={numOrNull(metrics?.turnover)}
              volumeRatio={numOrNull(metrics?.volume_ratio)}
              amount={numOrNull(metrics?.amount)}
            />

            {(detail.data?.warnings ?? []).map((warning) => (
              <Notice key={warning} tone="warn">
                {warning}
              </Notice>
            ))}

            {tab === 'quote' ? (
              <>
              <div className="grid grid-cols-[1fr_320px] gap-4 items-stretch">
                <Card padded={false}>
                  <div className="px-5 pt-5 flex items-center justify-between">
                    <CardHeader
                      title="价格走势"
                      subtitle={PERIODS.find((period) => period.key === chartMode)?.hint}
                    />
                    <div className="inline-flex items-center gap-0.5 bg-sunken rounded-input p-[3px] h-8 border border-hairline">
                      {PERIODS.map((period) => (
                        <button
                          key={period.key}
                          type="button"
                          onClick={() => setChartMode(period.key)}
                          className={classNames(
                            'h-[26px] px-3 rounded-[6px] text-sm transition-colors duration-150 nowrap',
                            chartMode === period.key ? 'bg-card text-ink font-medium' : 'text-ink-2 hover:text-ink',
                          )}
                        >
                          {period.label}
                        </button>
                      ))}
                    </div>
                  </div>
                  <div className="px-2 pb-3">
                    {chartMode === 'intraday' ? (
                      <IntradayChart
                        rows={detail.data?.intraday ?? []}
                        prevClose={numOrNull(metrics?.prev_close)}
                        flow={detail.data?.flow?.rows ?? null}
                        height={560}
                      />
                    ) : chartMode === 'five' ? (
                      <IntradayChart rows={fiveDay.data?.rows ?? []} mode="five" height={560} />
                    ) : chartMode === 'daily' ? (
                      <CandleChart bars={detail.data?.bars ?? []} height={460} />
                    ) : (
                      <CandleChart
                        bars={resampleBars(longDetail.data?.bars ?? [], chartMode === 'week' ? 'week' : 'month')}
                        height={460}
                        dateFormat="ym"
                      />
                    )}
                  </div>
                </Card>

                <div className="flex flex-col gap-4 h-full">
                  <Card className="flex-1">
                    <CardHeader title="信号" subtitle="v2 引擎（市场状态 / 熔断 / 事件门控）" />
                    <div className="space-y-2.5">
                      <SignalRow label="信号" value={String(v2.signal ?? '—')} />
                      <SignalRow label="评分" value={v2.score !== undefined ? String(v2.score) : '—'} />
                      <SignalRow
                        label="建议仓位"
                        value={v2.position !== undefined ? `${(Number(v2.position) * 100).toFixed(1)}%` : '—'}
                      />
                      <SignalRow
                        label="止损"
                        value={v2.stop_loss === null || v2.stop_loss === undefined ? '未给出' : fmtNum(Number(v2.stop_loss), 3)}
                      />
                      <SignalRow
                        label="防守位"
                        value={v2.defensive_stop === null || v2.defensive_stop === undefined ? '—' : fmtNum(Number(v2.defensive_stop), 3)}
                      />
                      {Array.isArray(v2.vetoes) && v2.vetoes.length > 0 ? (
                        <div className="pt-2 border-t border-hairline">
                          <span className="text-label text-ink-2">否决</span>
                          <p className="text-label text-down mt-1 leading-relaxed">{(v2.vetoes as string[]).join('；')}</p>
                        </div>
                      ) : null}
                    </div>
                  </Card>
                  <Card className="flex-1">
                    <CardHeader title="技术指标" subtitle="基于日线收盘计算" />
                    <div className="space-y-2">
                      <SignalRow label="MA5" value={fmtNum(numOrNull(metrics?.ma5), 2)} />
                      <SignalRow label="MA20" value={fmtNum(numOrNull(metrics?.ma20), 2)} />
                      <SignalRow label="MACD" value={fmtNum(numOrNull(metrics?.macd), 3)} />
                      <SignalRow label="RSI14" value={fmtNum(numOrNull(metrics?.rsi14), 1)} />
                      <SignalRow label="ATR%" value={fmtNum(numOrNull(metrics?.atr_pct), 2)} />
                      <SignalRow label="20日位置" value={numOrNull(metrics?.pos20) === null ? '—' : `${fmtNum(numOrNull(metrics?.pos20), 0)}%`} />
                    </div>
                  </Card>
                </div>
              </div>
              <AIDiagnosisPanel
                symbol={symbol}
                local={
                  localAi.data
                    ? {
                        engine: localAi.data.engine,
                        markdown: localAi.data.markdown,
                        decision: (localAi.data.decision ?? null) as AIDiagnosisPayload['decision'],
                        elapsed: localAi.data.elapsed ?? null,
                        at: new Date().toLocaleString('zh-CN', { hour12: false }),
                        source: localAi.data.source,
                        model: '',
                        fallbackReason: localAi.data.fallback_reason,
                        position: localAi.data.position ?? null,
                      }
                    : null
                }
                localLoading={localAi.loading && !localAi.data}
                localError={localAi.error}
                ai={ai.data}
                aiLoading={ai.loading}
                aiError={ai.error}
                onRunAI={runAI}
              />
              </>
            ) : (
              <PositionPanel data={positionData} loading={position.loading} onTrade={() => setTradeOpen(true)} />
            )}
          </>
        )}
      </div>

      {tradeOpen ? (
        <TradeFormDrawer
          defaultCode={symbol}
          onClose={() => setTradeOpen(false)}
          onSaved={() => {
            setTradeOpen(false)
            setNonce((n) => n + 1)
          }}
        />
      ) : null}
    </AppShell>
  )
}

function numOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function SignalRow({ label, value }: { readonly label: string; readonly value: string }) {
  return (
    <div className="flex items-center justify-between text-sm">
      <span className="text-ink-2">{label}</span>
      <span className="tnum text-ink font-medium">{value}</span>
    </div>
  )
}

function QuoteStrip(props: {
  readonly price: number | null
  readonly changePct: number | null
  readonly open: number | null
  readonly high: number | null
  readonly low: number | null
  readonly prevClose: number | null
  readonly turnover: number | null
  readonly volumeRatio: number | null
  readonly amount: number | null
}) {
  const tone = toneOf(props.changePct)
  const items: { label: string; value: string; tone?: boolean }[] = [
    { label: '今开', value: fmtNum(props.open, 3) },
    { label: '最高', value: fmtNum(props.high, 3) },
    { label: '最低', value: fmtNum(props.low, 3) },
    { label: '昨收', value: fmtNum(props.prevClose, 3) },
    { label: '换手率', value: props.turnover === null ? '—' : `${fmtNum(props.turnover)}%` },
    { label: '量比', value: fmtNum(props.volumeRatio) },
    { label: '成交额', value: props.amount === null ? '—' : `${fmtNum(props.amount / 1e8)} 亿` },
  ]
  return (
    <Card className="py-4">
      <div className="flex items-end justify-between gap-6 flex-wrap">
        <div className="flex items-baseline gap-3">
          <span className={classNames('text-[32px] font-semibold tnum leading-none', tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : 'text-ink')}>
            {fmtNum(props.price, 3)}
          </span>
          <Chip tone={tone === 'up' ? 'up' : tone === 'down' ? 'down' : 'neutral'}>{fmtPct(props.changePct)}</Chip>
        </div>
        <div className="grid grid-cols-7 gap-x-6 gap-y-1 flex-1 min-w-0">
          {items.map((item) => (
            <div key={item.label} className="min-w-0">
              <div className="text-label text-ink-3 nowrap">{item.label}</div>
              <div className="text-sm tnum text-ink nowrap truncate">{item.value}</div>
            </div>
          ))}
        </div>
      </div>
    </Card>
  )
}

function PositionPanel({
  data,
  loading,
  onTrade,
}: {
  readonly data: { position?: Record<string, unknown>; fifo?: Record<string, unknown>[] } | null
  readonly loading: boolean
  readonly onTrade: () => void
}) {
  if (loading) return <LoadingRows rows={4} />
  const pos = data?.position
  if (!pos) {
    return (
      <EmptyState
        title="这只还没有持仓"
        hint="记一笔买入后，这里会显示持仓 KPI、成本、浮盈与 FIFO 平仓明细。"
        action={<Button variant="primary" onClick={onTrade}>记一笔买入</Button>}
      />
    )
  }
  const quantity = Number(pos.quantity ?? 0)
  const cost = Number(pos.cost ?? 0)
  const price = Number(pos.price ?? 0)
  const pnl = typeof pos.pnl === 'number' ? pos.pnl : null
  const pnlPct = typeof pos.pnl_pct === 'number' ? pos.pnl_pct : null
  const marketValue = typeof pos.market_value === 'number' ? pos.market_value : null
  const fifo = data?.fifo ?? []

  return (
    <div className="space-y-4">
      <section className="grid grid-cols-5 gap-4">
        <MetricCard label="持仓数量" value={fmtQty(quantity)} sub={`可用 ${fmtQty(typeof pos.available === 'number' ? pos.available : null)}`} />
        <MetricCard label="成本价" value={fmtNum(cost, 3)} sub="加权平均成本" />
        <MetricCard label="现价" value={fmtNum(price, 3)} sub={fmtMoney(marketValue)} />
        <MetricCard label="浮动盈亏" value={fmtSigned(pnl)} sub={fmtPct(pnlPct)} tone={toneOf(pnl)} accent />
        <MetricCard label="盈亏比例" value={fmtPct(pnlPct)} sub="相对加权成本" tone={toneOf(pnlPct)} />
      </section>

      <Card padded={false}>
        <div className="px-5 pt-5">
          <CardHeader title="FIFO 平仓明细" subtitle="每笔卖出匹配最早未匹配买入，手续费计入" />
        </div>
        {fifo.length === 0 ? (
          <p className="px-5 pb-5 text-label text-ink-3">还没有可配对的平仓记录。</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse">
              <thead>
                <tr className="bg-subtle border-y border-hairline">
                  {['买入日', '卖出日', '数量', '买入价', '卖出价', '持有天数', '已实现', '收益率'].map((title) => (
                    <th key={title} className="text-label text-ink-2 font-medium px-2.5 h-10 text-right first:text-left nowrap">
                      {title}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {fifo.map((row, index) => {
                  const value = Number(row['实现盈亏'] ?? 0)
                  const ret = Number(row['收益率'] ?? 0)
                  return (
                    <tr key={index} className="border-b border-hairline last:border-b-0 h-11">
                      <td className="px-2.5 text-sm tnum text-ink-2 text-left nowrap">{String(row['买入日'] ?? '')}</td>
                      <td className="px-2.5 text-sm tnum text-ink-2 text-right nowrap">{String(row['卖出日'] ?? '')}</td>
                      <td className="px-2.5 text-sm tnum text-ink text-right nowrap">{fmtNum(Number(row['数量'] ?? 0), 0)}</td>
                      <td className="px-2.5 text-sm tnum text-ink text-right nowrap">{fmtNum(Number(row['买入价'] ?? 0), 3)}</td>
                      <td className="px-2.5 text-sm tnum text-ink text-right nowrap">{fmtNum(Number(row['卖出价'] ?? 0), 3)}</td>
                      <td className="px-2.5 text-sm tnum text-ink text-right nowrap">{String(row['持有天数'] ?? '')}</td>
                      <td className={classNames('px-2.5 text-sm tnum font-medium text-right nowrap', toneOf(value) === 'up' ? 'text-up' : toneOf(value) === 'down' ? 'text-down' : 'text-ink')}>
                        {fmtSigned(value)}
                      </td>
                      <td className={classNames('px-2.5 text-sm tnum text-right nowrap', toneOf(ret) === 'up' ? 'text-up' : toneOf(ret) === 'down' ? 'text-down' : 'text-ink')}>
                        {fmtPct(ret)}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}
