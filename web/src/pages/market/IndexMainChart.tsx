/**
 * 大盘趋势主图（RQ-02）：分时 / 日K 切换，成交量副图。
 *
 * - 默认分时（D-04 结论）；切换周期时只请求对应接口，已取过的周期由后端缓存命中；
 * - 无数据时显示骨架屏，不渲染空白卡；
 * - 指数仅限三大宽基，避免接口量扩散。
 */
import { useMemo, useState } from 'react'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, Notice, Skeleton } from '@/components/ui'
import { CandleChart, IntradayChart } from '@/components/charts'
import { Tabs } from '@/components/Tabs'

export interface IndexMainChartProps {
  readonly nonce: number
}

const INDEX_OPTIONS = [
  { code: 'sh000001', label: '上证指数' },
  { code: 'sz399001', label: '深证成指' },
  { code: 'sz399006', label: '创业板指' },
]

const PERIOD_TABS = [
  { key: 'intraday', label: '分时' },
  { key: 'daily', label: '日K' },
]

const CHART_HEIGHT = 340

export default function IndexMainChart({ nonce }: IndexMainChartProps) {
  const [code, setCode] = useState(INDEX_OPTIONS[0].code)
  const [period, setPeriod] = useState<'intraday' | 'daily'>('intraday')

  const intraday = useAsync(
    () => api.indexIntraday(code),
    [code, nonce],
    { enabled: period === 'intraday' },
  )
  const daily = useAsync(
    () => api.indexHistory(code, 250),
    [code, nonce],
    { enabled: period === 'daily' },
  )

  const active = period === 'intraday' ? intraday : daily
  const label = INDEX_OPTIONS.find((item) => item.code === code)?.label ?? code
  const subtitle = useMemo(() => {
    if (period === 'intraday') {
      const prev = intraday.data?.prev_close
      return `${label} · 分时 · 昨收 ${prev ? prev.toFixed(2) : '—'}`
    }
    return `${label} · 日K · 近 250 个交易日 · MA5 / MA20`
  }, [label, period, intraday.data?.prev_close])

  return (
    <Card>
      <CardHeader
        title="大盘走势"
        subtitle={subtitle}
        action={
          <div className="flex items-center gap-2">
            <select
              aria-label="选择指数"
              className="h-7 rounded-[6px] border border-hairline bg-card px-2 text-label text-ink"
              value={code}
              onChange={(event) => setCode(event.target.value)}
            >
              {INDEX_OPTIONS.map((item) => (
                <option key={item.code} value={item.code}>
                  {item.label}
                </option>
              ))}
            </select>
            <Tabs items={PERIOD_TABS} active={period} onChange={(key) => setPeriod(key as 'intraday' | 'daily')} variant="secondary" />
          </div>
        }
      />

      {active.loading && !active.data ? <Skeleton className="h-[340px]" /> : null}
      {active.error ? <Notice tone="error">走势读取失败：{active.error}</Notice> : null}

      {period === 'intraday' && intraday.data && intraday.data.rows.length > 0 ? (
        <IntradayChart rows={intraday.data.rows} prevClose={intraday.data.prev_close} height={CHART_HEIGHT} mode="day" />
      ) : null}
      {period === 'intraday' && intraday.data && intraday.data.rows.length === 0 ? (
        <Notice tone="warn">当前没有分时数据（非交易时段或上游暂无返回）。</Notice>
      ) : null}

      {period === 'daily' && daily.data && daily.data.bars.length > 0 ? (
        <CandleChart bars={daily.data.bars} height={CHART_HEIGHT} showVolume showTD9={false} />
      ) : null}
      {period === 'daily' && daily.data && daily.data.bars.length === 0 ? (
        <Notice tone="warn">日K 暂无数据，请稍后刷新。</Notice>
      ) : null}
    </Card>
  )
}
