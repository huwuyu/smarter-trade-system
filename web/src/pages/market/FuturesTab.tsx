/** 期货与大宗商品（S2 的「期货」一级 tab）。 */
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, LoadingRows, Notice } from '@/components/ui'
import { Tabs } from '@/components/Tabs'
import { Sparkline } from '@/components/charts'
import { RankSummary } from '@/components/RankSummary'
import { classNames, fmtNum, fmtPct, toneOf } from '@/lib/format'

export interface FuturesTabProps {
  readonly nonce: number
}

const GROUPS = [
  { key: 'all', label: '全部' },
  { key: '贵金属', label: '贵金属' },
  { key: '有色', label: '有色' },
  { key: '能源', label: '能源' },
  { key: '农产品', label: '农产品' },
]

export default function FuturesTab({ nonce }: FuturesTabProps) {
  const [group, setGroup] = useState('all')
  const navigate = useNavigate()
  const commodities = useAsync(() => api.commodities(), [nonce])

  const all = commodities.data?.rows ?? []
  const rows = group === 'all' ? all : all.filter((row) => row.group === group)
  const codes = rows.map((row) => row.code).filter(Boolean)
  const trendKey = codes.join(',')
  const trend = useAsync(() => api.commodityTrend(codes), [trendKey, nonce], { enabled: Boolean(trendKey) })
  const trends = trend.data?.trends ?? {}

  if (commodities.loading && !commodities.data) return <LoadingRows rows={6} />
  if (commodities.error) return <Notice tone="error">期货数据读取失败：{commodities.error}</Notice>

  return (
    <div className="space-y-4">
      <Tabs items={GROUPS} active={group} onChange={setGroup} variant="secondary" />
      <RankSummary rows={rows} title="期货涨跌汇总" />
      <Card padded={false}>
        <div className="px-5 pt-5">
          <CardHeader title={group === 'all' ? '期货 · 黄金与大宗' : `期货 · ${group}`} subtitle={`${rows.length} 个合约 · 新浪`} />
        </div>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse">
            <thead>
              <tr className="bg-subtle border-y border-hairline">
                <th className="text-label text-ink-2 font-medium px-5 h-10 text-left">合约</th>
                <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-left">分组</th>
                <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">最新</th>
                <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">涨跌</th>
                <th className="text-label text-ink-2 font-medium px-2.5 h-10 text-right">涨跌幅</th>
                <th className="text-label text-ink-2 font-medium px-5 h-10 text-right">20日走势</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr
                  key={row.name}
                  className={classNames('border-b border-hairline last:border-b-0 h-11', row.code ? 'cursor-pointer hover:bg-subtle' : '')}
                  onClick={() => row.code && navigate(`/futures?code=${encodeURIComponent(row.code)}`)}
                >
                  <td className="px-5 text-sm text-ink nowrap">{row.name}</td>
                  <td className="px-2.5 text-label text-ink-2 nowrap">{row.group}</td>
                  <td className="px-2.5 text-sm tnum text-right text-ink nowrap">{fmtNum(row.price)}</td>
                  <td className={classNames('px-2.5 text-sm tnum text-right nowrap', toneOf(row.change) === 'up' ? 'text-up' : toneOf(row.change) === 'down' ? 'text-down' : 'text-ink-2')}>
                    {fmtNum(row.change)}
                  </td>
                  <td className={classNames('px-2.5 text-sm tnum text-right font-medium nowrap', toneOf(row.pct) === 'up' ? 'text-up' : toneOf(row.pct) === 'down' ? 'text-down' : 'text-ink-2')}>
                    {fmtPct(row.pct)}
                  </td>
                  <td className="px-5 text-right nowrap">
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
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      <p className="text-label text-ink-3 leading-relaxed">
        口径：国内期货为人民币计价主力连续合约，外盘商品为美元计价；黄金并入期货，不单列一级入口。
      </p>
    </div>
  )
}
