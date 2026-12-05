/** 全球指数（S2 的「全球」一级 tab）。 */
import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, LoadingRows, Notice } from '@/components/ui'
import { Sparkline } from '@/components/charts'
import { RankSummary } from '@/components/RankSummary'
import { classNames, fmtNum, fmtPct, toneOf } from '@/lib/format'
import type { GlobalMarketStatus } from '@/types/api'

export interface GlobalTabProps {
  readonly nonce: number
}

const GROUPS = ['A股', '港股', '美股', '欧洲', '亚太']

/**
 * 五个分组表共享的列宽契约：固定布局 + 统一 colgroup，
 * 保证同一字段在所有分组里横坐标一致（修复「每一列都不对齐」）。
 * 顺序：指数 / 最新 / 涨跌 / 涨跌幅 / 20日走势 / 数据源。
 */
const COLUMN_WIDTHS = [190, 120, 120, 120, 140, 90] as const

export default function GlobalTab({ nonce }: GlobalTabProps) {
  // 各市场交易状态：后端按市场时区与交易日历计算过期时间。
  const status = useAsync(() => api.globalStatus(), [nonce])
  const markets = status.data?.markets ?? {}

  // 规则驱动的自动刷新：按后端 next_refresh_in 定时。
  // 交易时段 60 秒；午休 / 收盘后到下次开盘（钳制到 5 分钟，避免频繁拉取，
  // 同时能及时感知开盘）。手动刷新按钮会强制立即更新。
  const [autoNonce, setAutoNonce] = useState(0)
  const refreshIn = status.data?.next_refresh_in
  useEffect(() => {
    const seconds = Math.min(300, Math.max(5, refreshIn ?? 60))
    const timer = window.setTimeout(() => setAutoNonce((n) => n + 1), seconds * 1000)
    return () => window.clearTimeout(timer)
  }, [refreshIn, autoNonce])

  const refreshKey = nonce + autoNonce
  const indices = useAsync(() => api.indices(), [refreshKey])

  const rows = indices.data?.rows ?? []
  const codes = rows.map((row) => row.code).filter(Boolean)
  const trendKey = codes.join(',')
  const trend = useAsync(() => api.indexTrend(codes), [trendKey, refreshKey], { enabled: Boolean(trendKey) })
  const trends = trend.data?.trends ?? {}

  if (indices.loading && !indices.data) return <LoadingRows rows={8} />
  if (indices.error) return <Notice tone="error">全球指数读取失败：{indices.error}</Notice>

  return (
    <div className="space-y-4">
      <RankSummary rows={rows} title="全球指数涨跌汇总" />
      {GROUPS.map((group) => {
        const items = rows.filter((row) => row.group === group)
        if (!items.length) return null
        return (
          <Card key={group} padded={false}>
            <div className="px-5 pt-5">
              <CardHeader
                title={group}
                subtitle={`${items.length} 个指数 · 数据 ${indices.data?.asof?.slice(-8) ?? '—'}`}
                action={<MarketStatusBadge status={markets[group]} />}
              />
            </div>
            <div className="overflow-x-auto">
              <table className="w-full table-fixed border-collapse">
                <colgroup>
                  {COLUMN_WIDTHS.map((width, index) => (
                    <col key={index} style={{ width }} />
                  ))}
                </colgroup>
                <thead>
                  <tr className="bg-subtle border-y border-hairline">
                    <th className="text-label text-ink-2 font-medium px-5 h-10 text-left">指数</th>
                    <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">最新</th>
                    <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">涨跌</th>
                    <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">涨跌幅</th>
                    <th className="text-label text-ink-2 font-medium px-2 h-10 text-center">20日走势</th>
                    <th className="text-label text-ink-2 font-medium px-5 h-10 text-right">数据源</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((row) => (
                    <tr key={row.name} className="border-b border-hairline last:border-b-0 h-11">
                      <td className="px-5 text-sm text-ink nowrap">{row.name}</td>
                      <td className="px-2.5 text-sm tnum text-right text-ink nowrap">{fmtNum(row.price)}</td>
                      <td className={classNames('px-2.5 text-sm tnum text-right nowrap', toneOf(row.change) === 'up' ? 'text-up' : toneOf(row.change) === 'down' ? 'text-down' : 'text-ink-2')}>
                        {fmtNum(row.change)}
                      </td>
                      <td className={classNames('px-2.5 text-sm tnum text-right font-medium nowrap', toneOf(row.pct) === 'up' ? 'text-up' : toneOf(row.pct) === 'down' ? 'text-down' : 'text-ink-2')}>
                        {fmtPct(row.pct)}
                      </td>
                      <td className="px-2 text-center nowrap">
                        <div className="flex justify-center">
                          <Sparkline
                            values={trends[row.code] ?? []}
                            width={96}
                            height={28}
                            tone={toneOf(row.pct)}
                            baseline={row.prev ?? null}
                          />
                        </div>
                      </td>
                      <td className="px-5 text-label text-ink-3 text-right nowrap">{row.source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        )
      })}
      <p className="text-label text-ink-3 leading-relaxed">
        口径：A股 / 港股 / 美股走腾讯，欧洲 / 日本走新浪；外盘指数有交易时段差异，非同步刷新。
        20 日走势：A股 / 港股 / 美股取腾讯日线（失败时降级新浪），欧洲 / 日本取新浪全球指数日线；
        个别指数在对应数据源均不可用或限流时显示「—」。
        刷新节奏按各市场交易时段：盘中每分钟更新，收盘数据保留到下一交易日开盘。
      </p>
    </div>
  )
}

/** 市场状态胶囊：交易中高亮，其他时段弱化；附市场本地时间。 */
function MarketStatusBadge({ status }: { status?: GlobalMarketStatus }) {
  if (!status) return <span className="text-label text-ink-3 nowrap">—</span>
  const open = status.phase === '交易中'
  return (
    <span
      className={classNames(
        'inline-flex items-center gap-1.5 rounded-chip border px-2 py-0.5 text-label nowrap',
        open ? 'border-primary-line bg-primary-soft text-primary' : 'border-hairline text-ink-3',
      )}
      title={`时区 ${status.timezone} · 交易日 ${status.trading_day}`}
    >
      <span className={classNames('w-1.5 h-1.5 rounded-full', open ? 'bg-primary' : 'bg-ink-3')} />
      {status.phase} · {status.local_time}
    </span>
  )
}
