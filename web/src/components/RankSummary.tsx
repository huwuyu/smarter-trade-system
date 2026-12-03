/**
 * 涨跌榜汇总（R5）：全球 / 期货两个纯表格页签的顶部汇总。
 * 只消费各页签已有的行数据，不额外请求接口。
 */
import { Card, Chip } from '@/components/ui'
import { fmtPct, isNum, toneOf } from '@/lib/format'

export interface RankRow {
  readonly name: string
  readonly pct: number | null
}

export interface RankSummaryProps {
  readonly rows: readonly RankRow[]
  /** 计数单位，指数用「个」、合约用「个」，默认「个」。 */
  readonly unit?: string
  readonly title?: string
}

export function RankSummary({ rows, unit = '个', title = '涨跌榜汇总' }: RankSummaryProps) {
  const scored = rows.filter((row): row is RankRow & { pct: number } => isNum(row.pct))
  const up = scored.filter((row) => row.pct > 0).length
  const down = scored.filter((row) => row.pct < 0).length
  const flat = rows.length - up - down
  const avg = scored.length ? scored.reduce((sum, row) => sum + row.pct, 0) / scored.length : null
  const sorted = [...scored].sort((a, b) => b.pct - a.pct)
  const leaders = sorted.slice(0, 3)
  const laggards = sorted.slice(-3).reverse()

  return (
    <Card>
      <div className="flex items-baseline justify-between gap-4 mb-3">
        <h3 className="text-h3 text-ink leading-tight">{title}</h3>
        <span className="text-label text-ink-3 tnum nowrap">
          {rows.length} {unit} · 涨 {up} / 跌 {down} / 平 {flat} · 平均 {fmtPct(avg)}
        </span>
      </div>
      <div className="grid grid-cols-2 gap-4">
        <div>
          <div className="text-label text-ink-3 mb-1.5">领涨</div>
          <div className="flex flex-wrap gap-1.5">
            {leaders.length ? (
              leaders.map((row) => (
                <Chip key={row.name} tone={toneOf(row.pct) === 'down' ? 'down' : 'up'}>
                  <span className="tnum">
                    {row.name} {fmtPct(row.pct)}
                  </span>
                </Chip>
              ))
            ) : (
              <span className="text-label text-ink-3">暂无数据</span>
            )}
          </div>
        </div>
        <div>
          <div className="text-label text-ink-3 mb-1.5">领跌</div>
          <div className="flex flex-wrap gap-1.5">
            {laggards.length ? (
              laggards.map((row) => (
                <Chip key={row.name} tone={toneOf(row.pct) === 'up' ? 'up' : 'down'}>
                  <span className="tnum">
                    {row.name} {fmtPct(row.pct)}
                  </span>
                </Chip>
              ))
            ) : (
              <span className="text-label text-ink-3">暂无数据</span>
            )}
          </div>
        </div>
      </div>
    </Card>
  )
}
