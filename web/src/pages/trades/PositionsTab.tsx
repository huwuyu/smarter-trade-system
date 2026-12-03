/**
 * S1 持仓 tab：6 张 KPI + 视图切换 + 持仓表 + 现金抽屉。
 *
 * 数据来自 /portfolio（同一份账本），行情列来自 /stocks/batch。
 * 表格行点击进个股详情（与 DESIGN.md「表格行点击统一进 /chart?symbol=」一致）。
 */
import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import {
  Button,
  Card,
  CardHeader,
  DataTable,
  EmptyState,
  LoadingRows,
  MetricCard,
  Notice,
  Skeleton,
  type Column,
} from '@/components/ui'
import { Sparkline } from '@/components/charts'
import { useIntradayMap } from '@/hooks/useIntradayMap'
import { AutoFit } from '@/components/AutoFit'
import { classNames, fmtMoney, fmtNum, fmtPct, fmtQty, fmtSigned, toneOf } from '@/lib/format'
import type { BatchQuote, PositionRow } from '@/types/api'
import { IconChart, IconDownload, IconList, IconPlus } from '@/components/Icons'
import CashDrawer from './CashDrawer'
import TradeFormDrawer from './TradeFormDrawer'

export interface PositionsTabProps {
  readonly nonce: number
  readonly onChanged: () => void
  /** 把「持仓 X 只 · 总资产 ¥…」回填给页头，避免父级重复请求同一接口。 */
  readonly onSubtitle?: (text: string) => void
}

type KindFilter = 'all' | 'stock' | 'etf' | 'offfund'

const KIND_TABS: { key: KindFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'stock', label: '股票' },
  { key: 'etf', label: '场内基金' },
  { key: 'offfund', label: '场外基金' },
]

function kindOf(assetType: string): KindFilter {
  if (assetType === '场外基金') return 'offfund'
  if (assetType === '场内基金') return 'etf'
  return 'stock'
}

export default function PositionsTab({ nonce, onChanged, onSubtitle }: PositionsTabProps) {
  const navigate = useNavigate()
  const [kind, setKind] = useState<KindFilter>('all')
  const [view, setView] = useState<'list' | 'chart'>('list')
  const [cashOpen, setCashOpen] = useState(false)
  const [tradeOpen, setTradeOpen] = useState(false)

  const portfolio = useAsync(() => api.portfolio(), [nonce])

  const codes = useMemo(
    () =>
      (portfolio.data?.rows ?? [])
        .filter((row) => row.quantity > 0 && row.asset_type !== '场外基金')
        .map((row) => row.code),
    [portfolio.data],
  )
  const quotes = useAsync<{ items: BatchQuote[] }>(
    () => (codes.length ? api.batch(codes) : Promise.resolve({ items: [] })),
    [codes.join(',')],
    { enabled: codes.length > 0 },
  )

  useEffect(() => {
    if (!portfolio.data || !onSubtitle) return
    onSubtitle(`持仓 ${portfolio.data.counts.all} 只 · 总资产 ${fmtMoney(portfolio.data.summary.total_assets)}`)
  }, [portfolio.data, onSubtitle])

  const quoteMap = useMemo(() => {
    const map = new Map<string, BatchQuote>()
    ;(quotes.data?.items ?? []).forEach((item) => map.set(item.code, item))
    return map
  }, [quotes.data])

  // 卡片视图才需要逐只分时：列表页不额外发请求。
  const series = useIntradayMap(codes, view === 'chart')

  if (portfolio.loading && !portfolio.data) {
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-6 gap-4">
          {Array.from({ length: 6 }).map((_, index) => (
            <Skeleton key={index} className="h-[104px]" />
          ))}
        </div>
        <LoadingRows rows={6} />
      </div>
    )
  }

  if (portfolio.error) {
    return <Notice tone="error">持仓读取失败：{portfolio.error}</Notice>
  }

  const summary = portfolio.data!.summary
  // 已清仓（数量 0）的标的只是自选观察，不进持仓表；否则会污染「持仓 X 只」与仓位口径。
  const rows = portfolio.data!.rows
    .filter((row) => row.quantity > 0)
    .filter((row) => (kind === 'all' ? true : kindOf(row.asset_type) === kind))
  const totalAssets = summary.total_assets ?? 0
  const cashPct = totalAssets ? ((summary.cash ?? 0) / totalAssets) * 100 : null

  const columns: Column<PositionRow>[] = [
    {
      key: 'name',
      title: '名称 / 代码',
      width: '18%',
      render: (row) => (
        <div className="flex items-baseline gap-2">
          <span className="text-body font-semibold text-ink">{row.name}</span>
          <span className="text-label text-ink-2 font-mono">{row.code}</span>
          {row.asset_type !== '股票' ? (
            <span className="text-label text-ink-3 hidden wide:inline">{row.asset_type}</span>
          ) : null}
          {row.watched ? <span className="text-label text-primary">自选</span> : null}
        </div>
      ),
    },
    { key: 'quantity', title: '数量', align: 'right', render: (row) => <span className="tnum">{fmtQty(row.quantity)}</span> },
    { key: 'available', title: '可用', align: 'right', compactHidden: true, render: (row) => <span className="tnum">{fmtQty(row.available)}</span> },
    { key: 'cost', title: '成本价', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.cost, 3)}</span> },
    { key: 'price', title: '现价', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.price, 3)}</span> },
    { key: 'mv', title: '市值', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.market_value)}</span> },
    {
      key: 'pnl',
      title: '浮动盈亏',
      align: 'right',
      render: (row) => (
        <span className={classNames('tnum font-medium', toneOf(row.pnl) === 'up' ? 'text-up' : toneOf(row.pnl) === 'down' ? 'text-down' : 'text-ink')}>
          {fmtSigned(row.pnl)}
        </span>
      ),
    },
    {
      key: 'pnl_pct',
      title: '盈亏比例',
      align: 'right',
      render: (row) => (
        <span className={classNames('tnum font-medium', toneOf(row.pnl_pct) === 'up' ? 'text-up' : toneOf(row.pnl_pct) === 'down' ? 'text-down' : 'text-ink')}>
          {fmtPct(row.pnl_pct)}
        </span>
      ),
    },
    {
      key: 'weight',
      title: '仓位',
      align: 'right',
      render: (row) => (
        <span className="tnum">
          {totalAssets && row.market_value ? `${((row.market_value / totalAssets) * 100).toFixed(1)}%` : '—'}
        </span>
      ),
    },
    {
      key: 'day',
      title: '当日涨跌',
      align: 'right',
      render: (row) => {
        const quote = quoteMap.get(row.code)
        const pct = quote?.pct ?? null
        return (
          <span className={classNames('tnum font-medium', toneOf(pct) === 'up' ? 'text-up' : toneOf(pct) === 'down' ? 'text-down' : 'text-ink-2')}>
            {fmtPct(pct)}
          </span>
        )
      },
    },
  ]

  return (
    <div className="space-y-6">
      <section className="grid grid-cols-6 gap-4">
        <MetricCard label="总资产" value={fmtMoney(summary.total_assets)} sub={`市值 ${fmtMoney(summary.market_value)}`} />
        <MetricCard
          label="浮动盈亏"
          value={fmtSigned(summary.floating_pnl)}
          sub={fmtPct(summary.floating_pnl_pct)}
          tone={toneOf(summary.floating_pnl)}
          accent
        />
        <MetricCard
          label="当日盈亏"
          value={summary.day_pnl === null ? '—' : fmtSigned(summary.day_pnl)}
          sub={summary.day_pnl_pct === null ? '待盘中更新' : fmtPct(summary.day_pnl_pct)}
          tone={toneOf(summary.day_pnl)}
          accent={summary.day_pnl !== null}
        />
        <MetricCard
          label="仓位"
          value={summary.position_ratio === null ? '—' : `${fmtNum(summary.position_ratio)}%`}
          sub={cashPct === null ? '现金 —' : `现金 ${fmtNum(100 - (summary.position_ratio ?? 0))}%`}
        />
        <MetricCard
          label="前三大集中度"
          value={summary.top3 === null ? '—' : `${fmtNum(summary.top3)}%`}
          sub={`HHI ${summary.hhi === null ? '—' : Math.round(summary.hhi * 10000).toLocaleString('zh-CN')}`}
        />
        <div className="relative h-[104px] bg-card border border-hairline rounded-card p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between">
            <span className="text-label text-ink-2">现金</span>
            <button type="button" onClick={() => setCashOpen(true)} className="text-label text-primary hover:text-primary-hover font-medium">
              设置现金
            </button>
          </div>
          <div className="min-w-0">
            <AutoFit text={fmtMoney(summary.cash)} max={22} min={11} className="tnum font-semibold tracking-tight leading-none text-ink" />
            <div className="text-label mt-1.5 leading-none text-ink-2 nowrap truncate">可用资金及活期储备</div>
          </div>
        </div>
      </section>

      <div className="flex items-center justify-between pt-1 gap-4 flex-wrap">
        <div className="flex items-center gap-3 flex-wrap">
          <div className="flex items-center bg-sunken p-0.5 rounded-input border border-hairline">
            <button
              type="button"
              onClick={() => setView('list')}
              className={classNames(
                'flex items-center gap-1.5 px-3 py-1 text-sm font-medium rounded-[6px] leading-none transition-colors duration-150',
                view === 'list' ? 'bg-card text-ink' : 'text-ink-2 hover:text-ink',
              )}
            >
              <IconList size={14} className={view === 'list' ? 'text-primary' : 'text-ink-3'} />
              列表
            </button>
            <button
              type="button"
              onClick={() => setView('chart')}
              className={classNames(
                'flex items-center gap-1.5 px-3 py-1 text-sm font-medium rounded-[6px] leading-none transition-colors duration-150',
                view === 'chart' ? 'bg-card text-ink' : 'text-ink-2 hover:text-ink',
              )}
            >
              <IconChart size={14} className={view === 'chart' ? 'text-primary' : 'text-ink-3'} />
              图表
            </button>
          </div>
          <div className="flex items-center bg-sunken p-0.5 rounded-input border border-hairline">
            {KIND_TABS.map((item) => (
              <button
                key={item.key}
                type="button"
                onClick={() => setKind(item.key)}
                className={classNames(
                  'px-3 py-1 text-sm font-medium rounded-[6px] leading-none transition-colors duration-150 nowrap',
                  kind === item.key ? 'bg-card text-ink' : 'text-ink-2 hover:text-ink',
                )}
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>
        <div className="flex items-center gap-2.5">
          <Button variant="secondary" size="sm" icon={<IconDownload size={14} className="text-ink-2" />} onClick={() => setTradeOpen(true)}>
            记一笔
          </Button>
          <Button variant="secondary" size="sm" icon={<IconPlus size={14} className="text-ink-2" />} onClick={() => navigate('/trades?tab=batch')}>
            批量加减仓
          </Button>
        </div>
      </div>

      {view === 'list' ? (
        <Card padded={false} className="overflow-hidden">
          <DataTable
            columns={columns}
            rows={rows}
            rowKey={(row) => row.code}
            onRowClick={(row) => {
              if (row.asset_type === '场外基金') return
              navigate(`/chart?symbol=${row.code}&tab=position`)
            }}
            empty={
              <EmptyState
                title="当前没有持仓"
                hint="用「记一笔」录入买入，或在设置里导入券商对账单；持仓与交易流水共用同一份账本。"
                action={<Button variant="primary" onClick={() => setTradeOpen(true)}>记一笔交易</Button>}
              />
            }
          />
        </Card>
      ) : (
        <div className="grid grid-cols-2 gap-4">
          {rows.length === 0 ? (
            <EmptyState title="当前没有持仓" hint="切换类型筛选，或先记一笔买入。" />
          ) : (
            rows.map((row) => {
              const quote = quoteMap.get(row.code)
              // 场外基金没有分时行情与个股详情页，与列表视图一致：不跳转。
              const clickable = row.asset_type !== '场外基金'
              const weightPct =
                totalAssets && row.market_value ? (row.market_value / totalAssets) * 100 : null
              return (
                <Card
                  key={row.code}
                  onClick={
                    clickable
                      ? () => navigate(`/chart?symbol=${row.code}&tab=position`)
                      : undefined
                  }
                  className={classNames(
                    clickable && 'cursor-pointer hover:bg-subtle transition-colors duration-150',
                  )}
                  aria-label={clickable ? `打开 ${row.name} 详情` : undefined}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex items-baseline gap-2">
                        <span className="text-body font-semibold text-ink truncate">{row.name}</span>
                        <span className="text-label text-ink-2 font-mono">{row.code}</span>
                      </div>
                      <div className="text-label text-ink-2 mt-1 tnum">
                        {fmtQty(row.quantity)} 股 · 成本 {fmtNum(row.cost, 3)}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="tnum text-h3 text-ink">{fmtNum(row.price, 3)}</div>
                      <div className={classNames('text-label tnum', toneOf(quote?.pct) === 'up' ? 'text-up' : toneOf(quote?.pct) === 'down' ? 'text-down' : 'text-ink-2')}>
                        {fmtPct(quote?.pct)}
                      </div>
                    </div>
                  </div>
                  <div className="mt-3 flex items-center justify-between">
                    <Sparkline
                      values={series[row.code] ?? []}
                      width={132}
                      height={34}
                      tone={toneOf(row.pnl)}
                      baseline={quote?.prev_close ?? null}
                    />
                    <span className={classNames('tnum text-sm font-medium', toneOf(row.pnl) === 'up' ? 'text-up' : toneOf(row.pnl) === 'down' ? 'text-down' : 'text-ink')}>
                      {fmtSigned(row.pnl)} · {fmtPct(row.pnl_pct)}
                    </span>
                  </div>
                  {/* 与列表视图对齐：市值、仓位、当日涨跌三个字段 */}
                  <div className="mt-2 pt-2 border-t border-hairline flex items-center justify-between gap-2 text-label text-ink-2 tnum">
                    <span>市值 {fmtNum(row.market_value)}</span>
                    <span>仓位 {weightPct === null ? '—' : `${weightPct.toFixed(1)}%`}</span>
                    <span
                      className={classNames(
                        toneOf(quote?.pct) === 'up' ? 'text-up' : toneOf(quote?.pct) === 'down' ? 'text-down' : 'text-ink-2',
                      )}
                    >
                      当日 {fmtPct(quote?.pct)}
                    </span>
                  </div>
                </Card>
              )
            })
          )}
        </div>
      )}

      {portfolio.data!.sectors.length > 0 ? (
        <Card>
          <CardHeader title="板块分布" subtitle="按市值口径；覆盖不足时不做集中度判断" />
          <div className="space-y-2">
            {portfolio.data!.sectors.slice(0, 8).map((sector) => (
              <div key={sector.name} className="flex items-center gap-3">
                <span className="text-sm text-ink-2 w-24 truncate">{sector.name}</span>
                <div className="flex-1 h-1.5 rounded-full bg-sunken overflow-hidden">
                  <div className="h-full rounded-full bg-primary" style={{ width: `${Math.min(100, sector.pct ?? 0)}%` }} />
                </div>
                <span className="text-label text-ink-2 tnum w-14 text-right">{fmtNum(sector.pct)}%</span>
              </div>
            ))}
          </div>
        </Card>
      ) : null}

      {cashOpen ? (
        <CashDrawer
          balance={summary.cash}
          onClose={() => setCashOpen(false)}
          onSaved={() => {
            setCashOpen(false)
            onChanged()
          }}
        />
      ) : null}
      {tradeOpen ? (
        <TradeFormDrawer
          onClose={() => setTradeOpen(false)}
          onSaved={() => {
            setTradeOpen(false)
            onChanged()
          }}
        />
      ) : null}
    </div>
  )
}
