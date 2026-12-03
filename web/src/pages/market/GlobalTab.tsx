/** 全球指数（S2 的「全球」一级 tab）。 */
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, LoadingRows, Notice } from '@/components/ui'
import { Sparkline } from '@/components/charts'
import { RankSummary } from '@/components/RankSummary'
import { classNames, fmtNum, fmtPct, toneOf } from '@/lib/format'

export interface GlobalTabProps {
  readonly nonce: number
}

const GROUPS = ['A股', '港股', '美股', '欧洲', '亚太']

export default function GlobalTab({ nonce }: GlobalTabProps) {
  const indices = useAsync(() => api.indices(), [nonce])

  const rows = indices.data?.rows ?? []
  const codes = rows.map((row) => row.code).filter(Boolean)
  const trendKey = codes.join(',')
  const trend = useAsync(() => api.indexTrend(codes), [trendKey, nonce], { enabled: Boolean(trendKey) })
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
              <CardHeader title={group} subtitle={`${items.length} 个指数`} />
            </div>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse">
                <thead>
                  <tr className="bg-subtle border-y border-hairline">
                    <th className="text-label text-ink-2 font-medium px-5 h-10 text-left">指数</th>
                    <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">最新</th>
                    <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">涨跌</th>
                    <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">涨跌幅</th>
                    <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">20日走势</th>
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
                      <td className="px-2.5 text-right nowrap">
                        <div className="flex justify-end">
                          <Sparkline
                            values={trends[row.code] ?? []}
                            width={72}
                            height={22}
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
        20 日走势取腾讯日线，仅 A股 / 港股提供；美股与欧洲、亚太上游无日线序列时显示「—」。
      </p>
    </div>
  )
}
