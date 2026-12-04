/**
 * 期货详情（/futures?code=<新浪代码>）：报价条 + 价格走势 + 本地指标 / 本地规则 + AI 分析。
 *
 * 对标个股详情 ChartPage 的行情 tab，差异见 docs/期货详情页-需求说明与UI稿-2026-12-03.md：
 * - 无持仓 tab、无「记一笔」「加入自选」；
 * - 外盘无成交量 / 持仓量 / 成交额，统一显示「—」，不伪造；
 * - 外盘分时无成交量，无法画均价，改用价格线（国内仍用 IntradayChart）。
 */
import { useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { AppShell } from '@/components/AppShell'
import { Button, Card, CardHeader, Chip, EmptyState, LoadingRows, Notice, Skeleton } from '@/components/ui'
import { CandleChart, IntradayChart } from '@/components/charts'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { resampleBars } from '@/lib/bars'
import { classNames, fmtNum, fmtPct, fmtSigned, toneOf } from '@/lib/format'
import type { Bar, FuturesAIResponse, FuturesBar, FuturesDetailResponse, FuturesMinute, IntradayRow } from '@/types/api'

type Period = 'intraday' | 'daily' | 'week' | 'month'

const PERIODS: { key: Period; label: string; hint: string }[] = [
  { key: 'intraday', label: '分时', hint: '最近一个交易时段 · 价格' },
  { key: 'daily', label: '日线', hint: '日 K · MA5 / MA20 · 成交量（国内）' },
  { key: 'week', label: '周K', hint: '周线（日 K 聚合）· MA5 / MA20' },
  { key: 'month', label: '月K', hint: '月线（日 K 聚合）· MA5 / MA20' },
]

export default function FuturesDetailPage() {
  const [params] = useSearchParams()
  const code = params.get('code') || ''
  const navigate = useNavigate()
  const [nonce, setNonce] = useState(0)
  const [period, setPeriod] = useState<Period>('intraday')
  const [ai, setAi] = useState<{ loading: boolean; data: FuturesAIResponse | null; error: string | null }>({
    loading: false,
    data: null,
    error: null,
  })

  const detail = useAsync(
    () => (code ? api.futuresDetail(code) : Promise.resolve(null)),
    [code, nonce],
    { enabled: Boolean(code) },
  )

  if (!code) {
    return (
      <AppShell title="期货详情">
        <EmptyState
          title="还没有选择合约"
          hint="从期货列表点击任意一个合约进入详情。"
          action={<Button variant="primary" onClick={() => navigate('/market?market=futures')}>返回期货列表</Button>}
        />
      </AppShell>
    )
  }

  const data = detail.data
  const meta = data?.meta
  const quote = data?.quote
  const prev = quote?.prev ?? null
  const price = quote?.price ?? null
  const change = price !== null && prev !== null ? price - prev : null
  const pct = change !== null && prev ? (change / prev) * 100 : null
  const prevLabel = meta?.kind === 'hf' ? '昨收' : '昨结'

  const runAI = () => {
    if (ai.loading) return
    const force = Boolean(ai.data)
    setAi({ loading: true, data: null, error: null })
    api
      .futuresAI(code, true, force)
      .then((payload) => setAi({ loading: false, data: payload, error: null }))
      .catch((error: unknown) =>
        setAi({ loading: false, data: null, error: error instanceof Error ? error.message : 'AI 分析失败' }),
      )
  }

  return (
    <AppShell
      title={meta?.name ?? code}
      subtitle={meta ? `${meta.code} · ${meta.group} · ${meta.kind === 'nf' ? '国内主力连续' : '外盘'} · 新浪` : code}
      onRefresh={() => {
        api.refresh().catch(() => undefined)
        setNonce((n) => n + 1)
        setAi({ loading: false, data: null, error: null })
      }}
    >
      <div className="space-y-5">
        <div className="flex items-center justify-between gap-4 flex-wrap">
          <Button variant="secondary" size="sm" onClick={() => navigate('/market?market=futures')}>
            ← 返回期货列表
          </Button>
        </div>

        {detail.loading && !data ? (
          <div className="space-y-4">
            <Skeleton className="h-[88px]" />
            <Skeleton className="h-[320px]" />
          </div>
        ) : detail.error ? (
          <Notice tone="error">行情读取失败：{detail.error}</Notice>
        ) : data ? (
          <>
            <Card className="py-4">
              <div className="flex items-end justify-between gap-6 flex-wrap">
                <div className="flex items-baseline gap-3">
                  <span
                    className={classNames(
                      'text-[32px] font-semibold tnum leading-none',
                      toneOf(change) === 'up' ? 'text-up' : toneOf(change) === 'down' ? 'text-down' : 'text-ink',
                    )}
                  >
                    {fmtNum(price, 2)}
                  </span>
                  <Chip tone={toneOf(pct) === 'up' ? 'up' : toneOf(pct) === 'down' ? 'down' : 'neutral'}>{fmtPct(pct)}</Chip>
                  <span className="text-sm tnum text-ink-2">{fmtSigned(change)}</span>
                </div>
                <div className="grid grid-cols-6 gap-x-6 gap-y-1 flex-1 min-w-0">
                  <QuoteItem label="今开" value={fmtNum(quote?.open, 2)} />
                  <QuoteItem label="最高" value={fmtNum(quote?.high, 2)} />
                  <QuoteItem label="最低" value={fmtNum(quote?.low, 2)} />
                  <QuoteItem label={prevLabel} value={fmtNum(prev, 2)} />
                  <QuoteItem label="成交量" value={fmtOptional(quote?.volume)} />
                  <QuoteItem label="持仓量" value={fmtOptional(quote?.position)} />
                </div>
              </div>
              <p className="text-label text-ink-3 mt-3">报价时间：{quote?.asof || '未知'}</p>
            </Card>

            {data.warnings.map((warning) => (
              <Notice key={warning} tone="warn">
                {warning}
              </Notice>
            ))}

            <div className="grid grid-cols-[1fr_320px] gap-4 items-stretch">
              <Card padded={false}>
                <div className="px-5 pt-5 flex items-center justify-between">
                  <CardHeader title="价格走势" subtitle={PERIODS.find((item) => item.key === period)?.hint} />
                  <div className="inline-flex items-center gap-0.5 bg-sunken rounded-input p-[3px] h-8 border border-hairline">
                    {PERIODS.map((item) => (
                      <button
                        key={item.key}
                        type="button"
                        onClick={() => setPeriod(item.key)}
                        className={classNames(
                          'h-[26px] px-3 rounded-[6px] text-sm transition-colors duration-150 nowrap',
                          period === item.key ? 'bg-card text-ink font-medium' : 'text-ink-2 hover:text-ink',
                        )}
                      >
                        {item.label}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="px-2 pb-3">
                  <ChartArea data={data} period={period} />
                </div>
              </Card>

              <Card>
                <CardHeader title="本地指标" subtitle="基于日 K 收盘价计算（确定性）" />
                <div className="space-y-2">
                  <IndicatorRow label="MA5" value={fmtOptional(data.local.ma5)} />
                  <IndicatorRow label="MA20" value={fmtOptional(data.local.ma20)} />
                  <IndicatorRow label="MACD" value={fmtOptional(data.local.macd, 3)} />
                  <IndicatorRow label="RSI14" value={fmtOptional(data.local.rsi14, 1)} />
                  <IndicatorRow label="ATR%" value={fmtOptional(data.local.atr_pct, 2)} />
                  <IndicatorRow label="20日位置" value={data.local.pos20 == null ? '—' : `${fmtNum(data.local.pos20, 0)}%`} />
                  <IndicatorRow label="日内振幅" value={data.local.range_pct == null ? '—' : `${fmtNum(data.local.range_pct, 2)}%`} />
                  <IndicatorRow label="持仓量变化" value={data.local.oi_change_pct == null ? '—' : `${fmtSigned(data.local.oi_change_pct)}%`} />
                </div>
              </Card>
            </div>

            <AnalysisPanel data={data} ai={ai} onRunAI={runAI} />
          </>
        ) : null}
      </div>
    </AppShell>
  )
}

function fmtOptional(value: number | null | undefined, digits = 0): string {
  return value === null || value === undefined ? '—' : fmtNum(value, digits)
}

function QuoteItem({ label, value }: { readonly label: string; readonly value: string }) {
  return (
    <div className="min-w-0">
      <div className="text-label text-ink-3 nowrap">{label}</div>
      <div className="text-sm tnum text-ink nowrap truncate">{value}</div>
    </div>
  )
}

function IndicatorRow({ label, value }: { readonly label: string; readonly value: string }) {
  return (
    <div className="flex items-center justify-between text-sm">
      <span className="text-ink-2">{label}</span>
      <span className="tnum text-ink font-medium">{value}</span>
    </div>
  )
}

function ChartArea({ data, period }: { readonly data: FuturesDetailResponse; readonly period: Period }) {
  const bars = useMemo(() => toBars(data.bars), [data.bars])
  const weekly = useMemo(
    () => (period === 'week' || period === 'month' ? resampleBars(bars, period === 'week' ? 'week' : 'month') : []),
    [bars, period],
  )

  if (period === 'intraday') {
    if (data.meta.kind === 'nf') {
      const rows: IntradayRow[] = data.intraday.map(toIntradayRow)
      if (rows.length === 0) return <Empty text="当前无分时数据（非交易时段或上游暂不可用）" />
      return <IntradayChart rows={rows} prevClose={data.quote.prev} height={460} />
    }
    return <PriceLine points={data.intraday} prev={data.quote.prev} />
  }
  if (period === 'daily') {
    if (bars.length === 0) return <Empty text="日 K 暂不可用" />
    return <CandleChart bars={bars} height={460} />
  }
  if (weekly.length === 0) return <Empty text="日 K 暂不可用" />
  return <CandleChart bars={weekly} height={460} dateFormat="ym" />
}

function Empty({ text }: { readonly text: string }) {
  return <div className="h-[460px] flex items-center justify-center text-label text-ink-3">{text}</div>
}

/** 外盘分时：只有价格，画价格线与昨收基线；不画均价（上游无成交量）。 */
function PriceLine({ points, prev }: { readonly points: FuturesMinute[]; readonly prev: number | null }) {
  if (points.length < 2) return <Empty text="当前无分时数据（非交易时段或上游暂不可用）" />
  const width = 900
  const height = 420
  const values = points.map((p) => p.price)
  const all = prev !== null ? [...values, prev] : values
  const lo = Math.min(...all)
  const hi = Math.max(...all)
  const pad = (hi - lo) * 0.08 || hi * 0.002
  const top = hi + pad
  const bottom = lo - pad
  const x = (i: number) => (i / (points.length - 1)) * (width - 20) + 10
  const y = (v: number) => 10 + ((top - v) / (top - bottom || 1)) * (height - 20)
  const line = points.map((p, i) => `${x(i).toFixed(1)},${y(p.price).toFixed(1)}`).join(' ')
  const last = points[points.length - 1]
  const up = prev === null || last.price >= prev
  return (
    <div className="w-full">
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-[460px]" preserveAspectRatio="none" role="img" aria-label="外盘分时价格线">
        {prev !== null ? (
          <line x1={10} x2={width - 10} y1={y(prev)} y2={y(prev)} stroke="currentColor" strokeDasharray="4 4" className="text-ink-3" />
        ) : null}
        <polyline points={line} fill="none" strokeWidth={2} className={up ? 'text-up' : 'text-down'} stroke="currentColor" />
      </svg>
      <p className="text-label text-ink-3 px-3">
        外盘分时仅含价格（上游无成交量，不计算均价）· 虚线为{prev !== null ? '昨收' : '基线'} · 末点 {last.time} {fmtNum(last.price, 2)}
      </p>
    </div>
  )
}

/** 后端 FuturesBar 与前端 Bar 的字段一致；外盘 成交量/成交额 为 null，CandleChart 不读成交额，仅此处做类型收窄。 */
function toBars(rows: FuturesBar[]): Bar[] {
  return rows as unknown as Bar[]
}

function toIntradayRow(point: FuturesMinute): IntradayRow {
  return {
    时间: point.time,
    价格: point.price,
    累计量: point.cum_volume ?? 0,
    成交量: point.volume ?? 0,
  }
}

function AnalysisPanel({
  data,
  ai,
  onRunAI,
}: {
  readonly data: FuturesDetailResponse
  readonly ai: { loading: boolean; data: FuturesAIResponse | null; error: string | null }
  readonly onRunAI: () => void
}) {
  return (
    <Card padded={false}>
      <div className="px-5 pt-5">
        <CardHeader title="AI 分析" subtitle="输入仅为行情与本地指标；不含市场消息（暂缓）" />
      </div>
      <div className="px-5 pb-5 pt-3 space-y-5">
        <section>
          <h3 className="text-label text-ink-2 mb-2">本地规则（常驻，确定性）</h3>
          {data.rules.length === 0 ? (
            <p className="text-label text-ink-3">暂无可用的本地规则结论</p>
          ) : (
            <ul className="space-y-2">
              {data.rules.map((rule) => (
                <li key={rule.item} className="text-sm text-ink">
                  <span className="text-ink-2 mr-2">{rule.item}</span>
                  <span className="font-medium">{rule.view}</span>
                  <span className="text-label text-ink-3 ml-2">（{rule.basis}）</span>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="border-t border-hairline pt-4">
          <div className="flex items-center justify-between gap-4">
            <h3 className="text-label text-ink-2">大模型分析（按需生成）</h3>
            <Button variant="primary" size="sm" onClick={onRunAI} disabled={ai.loading}>
              {ai.loading ? '生成中…' : ai.data ? '重新生成' : '生成 AI 分析'}
            </Button>
          </div>
          {ai.loading ? <LoadingRows rows={3} /> : null}
          {ai.error ? <Notice tone="error">AI 分析失败：{ai.error}</Notice> : null}
          {ai.data ? (
            <div className="mt-3 space-y-2">
              {ai.data.fallback_reason.length > 0 ? (
                <Notice tone="warn">已降级为本地规则：{ai.data.fallback_reason.join('；')}</Notice>
              ) : null}
              <p className="text-label text-ink-3">
                引擎：{ai.data.engine}{ai.data.model ? ` · 模型 ${ai.data.model}` : ''} · 数据来源：{ai.data.data_source} · 行情时间：{ai.data.asof || '未知'}
              </p>
              <div className="text-sm text-ink whitespace-pre-wrap leading-relaxed">{ai.data.markdown}</div>
              <p className="text-label text-ink-3">{ai.data.disclaimer}</p>
            </div>
          ) : null}
        </section>
        {data.meta.kind === 'hf' ? (
          <p className="text-label text-ink-3">外盘合约的成交量与持仓量未接入，分析不包含这两项。</p>
        ) : null}
      </div>
    </Card>
  )
}
