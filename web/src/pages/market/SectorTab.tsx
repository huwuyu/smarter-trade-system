/** S3 板块：行业 / 概念双口径热力网格（五档色阶）+ 涨跌榜 + 主力净流入（可用时）。 */
import { useMemo, useState } from 'react'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, LoadingRows, Notice } from '@/components/ui'
import { Tabs } from '@/components/Tabs'
import { classNames, fmtPct, isNum, toneOf } from '@/lib/format'

type BoardKind = 'industry' | 'concept'

const KIND_TABS = [
  { key: 'industry', label: '行业' },
  { key: 'concept', label: '概念' },
]

function fmtFlow(value: number | null | undefined): string {
  if (!isNum(value)) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}亿`
}

export interface SectorTabProps {
  readonly nonce: number
}

/**
 * 热力色阶：按涨跌幅分五档，红涨绿跌（A 股口径，方向不能反）。
 * 必须让下跌档真正出现在画面上 —— 只渲染前 N 个上涨板块会让图例变成谎话。
 */
function heatClass(pct: number | null): string {
  if (pct === null) return 'bg-sunken text-ink-2 border-hairline'
  if (pct >= 3) return 'bg-heat-up-3 text-white border-heat-up-3'
  if (pct >= 1) return 'bg-heat-up-2 text-heat-up-2-ink border-heat-up-3/40'
  if (pct > 0) return 'bg-heat-up-1 text-up border-up-line'
  if (pct === 0) return 'bg-sunken text-ink-2 border-hairline'
  if (pct > -1) return 'bg-heat-down-1 text-down border-down-line'
  if (pct > -3) return 'bg-heat-down-2 text-heat-down-2-ink border-down-line'
  return 'bg-heat-down-3 text-white border-heat-down-3'
}

const LEGEND = [
  { label: '跌≥3%', className: 'bg-heat-down-3 text-white border-heat-down-3' },
  { label: '跌1-3%', className: 'bg-heat-down-2 text-heat-down-2-ink border-down-line' },
  { label: '平', className: 'bg-sunken text-ink-2 border-hairline' },
  { label: '涨1-3%', className: 'bg-heat-up-2 text-heat-up-2-ink border-heat-up-3/40' },
  { label: '涨≥3%', className: 'bg-heat-up-3 text-white border-heat-up-3' },
]

export default function SectorTab({ nonce }: SectorTabProps) {
  const [kind, setKind] = useState<BoardKind>('industry')
  // 切换口径时保留上一份数据直到新数据到达（useAsync 行为），页面高度不跳，滚动位置保留
  const boards = useAsync(() => api.boards(kind, true), [kind, nonce])
  const [hover, setHover] = useState<string | null>(null)

  const rows = useMemo(() => {
    const all = boards.data?.all?.length ? boards.data.all : boards.data?.rows ?? []
    return [...all].sort((a, b) => (b.pct ?? 0) - (a.pct ?? 0))
  }, [boards.data])

  if (boards.loading && !boards.data) return <LoadingRows rows={8} />
  if (boards.error) return <Notice tone="error">板块数据读取失败：{boards.error}</Notice>

  const data = boards.data!
  const lead = rows.slice(0, 6)
  const lag = rows.slice(-5).reverse()
  const hovered = rows.find((row) => row.name === hover)
  const downCount = rows.filter((row) => (row.pct ?? 0) < 0).length
  const effective: BoardKind = data.kind ?? kind
  const degraded = Boolean(data.note) && data.requested_kind !== undefined && data.requested_kind !== effective
  const flowOn = Boolean(data.flow_available)
  const kindLabel = effective === 'concept' ? '概念' : '行业'

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader
          title={`${kindLabel}热力图`}
          subtitle={`${rows.length} 个板块（${downCount} 个下跌）· 按涨跌幅从高到低 · 数据源 ${data.source || '—'} · ${data.asof || ''}`}
          action={
            <div className="flex items-center gap-3">
              <Tabs items={KIND_TABS} active={kind} onChange={(key) => setKind(key as BoardKind)} variant="secondary" />
            <div className="flex items-center gap-1.5 text-[11px]">
              {LEGEND.map((item) => (
                <span key={item.label} className={classNames('px-1.5 py-0.5 rounded border', item.className)}>
                  {item.label}
                </span>
              ))}
            </div>
            </div>
          }
        />
        <div className="grid grid-cols-7 gap-1.5">
          {rows.map((row) => (
            <div
              key={row.name}
              className={classNames(
                'rounded-[6px] border px-2 py-2 flex flex-col justify-between min-h-[62px] cursor-default transition-colors duration-150',
                heatClass(row.pct),
                // 卡片体系无投影：hover 只用内描边提亮，不用阴影
                hover === row.name ? 'ring-1 ring-inset ring-white/25' : '',
              )}
              onMouseEnter={() => setHover(row.name)}
              onMouseLeave={() => setHover(null)}
              title={`${row.name} ${fmtPct(row.pct)} · 领涨 ${row.leader || '—'} ${fmtPct(row.leader_pct)}${flowOn ? ` · 主力 ${fmtFlow(row.main_net)}` : ''}`}
            >
              <span className="text-[12px] leading-tight truncate">{row.name}</span>
              <span className="text-[13px] font-semibold tnum leading-none mt-1.5">{fmtPct(row.pct)}</span>
            </div>
          ))}
        </div>
        <div className="mt-2 text-[11px] text-ink-3 h-4">
          {hovered
            ? `${hovered.name} ${fmtPct(hovered.pct)} · 领涨 ${hovered.leader || '—'} ${fmtPct(hovered.leader_pct)} · 上涨 ${hovered.up ?? '—'} / 下跌 ${hovered.down ?? '—'}${flowOn ? ` · 主力净流入 ${fmtFlow(hovered.main_net)}` : ''}`
            : '悬停查看单个板块的领涨股与涨跌家数；网格按涨跌幅排序，颜色分五档。'}
        </div>
      </Card>

      <div className="grid grid-cols-2 gap-4">
        <Card>
          <CardHeader title="领涨板块" subtitle="前 6 名" />
          <div className="space-y-2">
            {lead.map((row) => (
              <div key={row.name} className="flex items-center justify-between gap-3">
                <span className="text-sm text-ink truncate">{row.name}</span>
                <div className="flex items-center gap-2 flex-shrink-0">
                  <span className="text-label text-ink-3 truncate max-w-[90px]">{row.leader || '—'}</span>
                  {flowOn ? (
                    <span className={classNames('text-label tnum w-20 text-right nowrap', toneOf(row.main_net) === 'up' ? 'text-up' : toneOf(row.main_net) === 'down' ? 'text-down' : 'text-ink-3')}>
                      {fmtFlow(row.main_net)}
                    </span>
                  ) : null}
                  <span className={classNames('text-sm tnum font-medium w-16 text-right', toneOf(row.pct) === 'up' ? 'text-up' : toneOf(row.pct) === 'down' ? 'text-down' : 'text-ink-2')}>
                    {fmtPct(row.pct)}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </Card>
        <Card>
          <CardHeader title="领跌板块" subtitle="后 5 名" />
          <div className="space-y-2">
            {lag.map((row) => (
              <div key={row.name} className="flex items-center justify-between gap-3">
                <span className="text-sm text-ink truncate">{row.name}</span>
                <div className="flex items-center gap-2 flex-shrink-0">
                  <span className="text-label text-ink-3 truncate max-w-[90px]">{row.leader || '—'}</span>
                  {flowOn ? (
                    <span className={classNames('text-label tnum w-20 text-right nowrap', toneOf(row.main_net) === 'up' ? 'text-up' : toneOf(row.main_net) === 'down' ? 'text-down' : 'text-ink-3')}>
                      {fmtFlow(row.main_net)}
                    </span>
                  ) : null}
                  <span className={classNames('text-sm tnum font-medium w-16 text-right', toneOf(row.pct) === 'up' ? 'text-up' : toneOf(row.pct) === 'down' ? 'text-down' : 'text-ink-2')}>
                    {fmtPct(row.pct)}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </Card>
      </div>

      {degraded ? <Notice tone="warn">{data.note}</Notice> : data.note ? <Notice tone="warn">数据源降级：{data.note}</Notice> : null}
    </div>
  )
}
