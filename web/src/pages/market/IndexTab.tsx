/** S2 大盘：指数卡 + 市场温度条 + 趋势主图 / 涨停复盘 + 行业强弱榜。 */
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, Chip, LoadingRows, Notice, Skeleton } from '@/components/ui'
import { Sparkline } from '@/components/charts'
import { classNames, fmtAmount, fmtNum, fmtPct, toneOf } from '@/lib/format'
import type { IndexRow } from '@/types/api'
import MarketTemperature from './MarketTemperature'
import IndexMainChart from './IndexMainChart'
import SentimentCard from './SentimentCard'

export interface IndexTabProps {
  readonly nonce: number
}

/**
 * 指数卡（R1）：点位 + 涨跌幅 + 涨跌额 + 成交额 + 迷你 sparkline + 方向色条。
 * 走势单独走 /market/index-trend，避免拖慢 overview 的首屏。
 */
function IndexCards({ rows, nonce }: { readonly rows: IndexRow[]; readonly nonce: number }) {
  const codes = rows.map((row) => row.code).filter(Boolean)
  const trendKey = codes.join(',')
  const trend = useAsync(
    () => api.indexTrend(codes),
    [trendKey, nonce],
    { enabled: Boolean(trendKey) },
  )
  const trends = trend.data?.trends ?? {}

  return (
    <section className="grid grid-cols-6 gap-4">
      {rows.map((row) => {
        const tone = toneOf(row.pct)
        return (
          <div
            key={row.code || row.name}
            className={classNames(
              'relative h-[120px] rounded-card border p-4 flex flex-col justify-between overflow-hidden',
              tone === 'up' ? 'bg-up-soft border-up-line' : tone === 'down' ? 'bg-down-soft border-down-line' : 'bg-card border-hairline',
            )}
          >
            {tone !== 'flat' ? <span className={classNames('absolute left-0 top-0 bottom-0 w-[3px]', tone === 'up' ? 'bg-up' : 'bg-down')} /> : null}
            <div className="flex items-center justify-between">
              <span className="text-label text-ink-2 truncate">{row.name}</span>
              <span className="text-micro text-ink-3">{row.group}</span>
            </div>
            <div className="flex items-end justify-between gap-2">
              <div className="min-w-0">
                <div className={classNames('text-kpi tnum leading-none nowrap', tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : 'text-ink')}>
                  {fmtNum(row.price)}
                </div>
                <div className={classNames('text-label tnum mt-1 leading-none nowrap', tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : 'text-ink-2')}>
                  {fmtPct(row.pct)} · {fmtNum(row.change)}
                </div>
                <div className="text-micro text-ink-3 tnum mt-1 leading-none nowrap">
                  成交额 {fmtAmount(row.amount ?? null)}
                </div>
              </div>
              <Sparkline
                values={trends[row.code] ?? []}
                width={56}
                height={30}
                tone={tone}
                baseline={row.prev ?? null}
              />
            </div>
          </div>
        )
      })}
    </section>
  )
}

export default function IndexTab({ nonce }: IndexTabProps) {
  const overview = useAsync(() => api.overview(), [nonce])

  if (overview.loading && !overview.data) {
    return (
      <div className="space-y-4">
        <div className="grid grid-cols-6 gap-4">
          {Array.from({ length: 6 }).map((_, index) => (
            <Skeleton key={index} className="h-[120px]" />
          ))}
        </div>
        <LoadingRows rows={4} />
      </div>
    )
  }
  if (overview.error) return <Notice tone="error">大盘数据读取失败：{overview.error}</Notice>

  const data = overview.data!
  const indices = data.a_indices.length ? data.a_indices : data.indices
  const boards = data.boards.slice(0, 12)

  return (
    <div className="space-y-5">
      <IndexCards rows={indices.slice(0, 6)} nonce={nonce} />

      <MarketTemperature nonce={nonce} />

      <div className="grid grid-cols-3 gap-4 items-start">
        <div className="col-span-2 min-w-0">
          <IndexMainChart nonce={nonce} />
        </div>
        <div className="col-span-1 min-w-0">
          <SentimentCard nonce={nonce} />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <Card>
          <CardHeader title="行业强弱" subtitle={`数据源 ${data.boards_source || '—'} · 前 6 领涨 / 后 5 领跌`} />
          <div className="flex flex-wrap gap-1.5 mb-3">
            {data.boards.slice(0, 6).map((row) => (
              <Chip key={row.name} tone={toneOf(row.pct) === 'up' ? 'up' : toneOf(row.pct) === 'down' ? 'down' : 'neutral'}>
                {row.name} {fmtPct(row.pct)}
              </Chip>
            ))}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {data.boards.slice(-5).map((row) => (
              <Chip key={row.name} tone={toneOf(row.pct) === 'up' ? 'up' : toneOf(row.pct) === 'down' ? 'down' : 'neutral'}>
                {row.name} {fmtPct(row.pct)}
              </Chip>
            ))}
          </div>
        </Card>

        <Card padded={false}>
          <div className="px-5 pt-5">
            <CardHeader title="板块涨跌榜" subtitle="按涨跌幅排序" />
          </div>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse">
              <thead>
                <tr className="bg-subtle border-y border-hairline">
                  <th className="text-label text-ink-2 font-medium px-4 h-10 text-left">板块</th>
                  <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">涨跌幅</th>
                  <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-left">领涨</th>
                  <th className="text-label text-ink-2 font-medium px-4 h-10 text-right">领涨幅</th>
                </tr>
              </thead>
              <tbody>
                {boards.map((row) => (
                  <tr key={row.name} className="border-b border-hairline last:border-b-0 h-10">
                    <td className="px-4 text-sm text-ink nowrap">{row.name}</td>
                    <td className={classNames('px-2.5 text-sm tnum text-right nowrap', toneOf(row.pct) === 'up' ? 'text-up' : toneOf(row.pct) === 'down' ? 'text-down' : 'text-ink-2')}>
                      {fmtPct(row.pct)}
                    </td>
                    <td className="px-2.5 text-label text-ink-2 nowrap truncate max-w-[120px]">{row.leader || '—'}</td>
                    <td className={classNames('px-4 text-label tnum text-right nowrap', toneOf(row.leader_pct) === 'up' ? 'text-up' : toneOf(row.leader_pct) === 'down' ? 'text-down' : 'text-ink-2')}>
                      {fmtPct(row.leader_pct)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      </div>

      <p className="text-label text-ink-3 leading-relaxed">
        口径：涨跌幅均相对上一交易日收盘价；行业板块为东财口径，接口异常时降级为新浪口径，仅作盘面温度参考。
      </p>
    </div>
  )
}
