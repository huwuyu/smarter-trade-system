/** S7 自选：类型 tab + 列表/迷你图 + 持仓标记。 */
import { useMemo, useState, type FormEvent } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { AppShell } from '@/components/AppShell'
import { Tabs } from '@/components/Tabs'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Button, Card, Chip, DataTable, EmptyState, LoadingRows, Notice, type Column } from '@/components/ui'
import { DayRangeBar, Sparkline } from '@/components/charts'
import { useIntradayMap } from '@/hooks/useIntradayMap'
import { classNames, fmtNum, fmtPct, fmtQty, fmtSigned, isNum, toneOf } from '@/lib/format'
import type { BatchQuote, WatchRow } from '@/types/api'
import { IconChart, IconList, IconPlus, IconStar } from '@/components/Icons'

const SORT_TABS = [
  { key: 'default', label: '默认' },
  { key: 'pct_desc', label: '涨幅' },
  { key: 'pct_asc', label: '跌幅' },
]

const KIND_TABS = [
  { key: 'all', label: '全部' },
  { key: 'stock', label: '股票' },
  { key: 'offfund', label: '场外基金' },
  { key: 'etf', label: '场内基金' },
]

export default function WatchlistPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const kind = params.get('type') || 'all'
  const view = (params.get('view') as 'list' | 'mini') || 'list'
  const sort = params.get('sort') || 'default'
  const [nonce, setNonce] = useState(0)
  const [addCode, setAddCode] = useState('')
  const [addError, setAddError] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)

  const watchlist = useAsync(() => api.watchlist(kind), [kind, nonce])
  const codes = useMemo(
    () => (watchlist.data?.rows ?? []).filter((row) => row.kind !== 'offfund').map((row) => row.code),
    [watchlist.data],
  )
  const quotes = useAsync<{ items: BatchQuote[] }>(
    () => (codes.length ? api.batch(codes) : Promise.resolve({ items: [] })),
    [codes.join(',')],
    { enabled: codes.length > 0 },
  )
  const quoteMap = useMemo(() => {
    const map = new Map<string, BatchQuote>()
    ;(quotes.data?.items ?? []).forEach((item) => map.set(item.code, item))
    return map
  }, [quotes.data])

  // 迷你图要真实分时序列；列表视图用 OHLC 振幅条，避免为每一行额外发请求。
  const series = useIntradayMap(codes, view === 'mini')

  const setParam = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    next.set(key, value)
    setParams(next, { replace: true })
  }

  const rows = useMemo(() => watchlist.data?.rows ?? [], [watchlist.data])
  const counts = watchlist.data?.counts

  // R6：按当日涨跌幅排序（场外基金没有实时涨跌幅，排在最后）
  const sortedRows = useMemo(() => {
    if (sort === 'default') return rows
    const direction = sort === 'pct_desc' ? -1 : 1
    return [...rows].sort((a, b) => {
      const left = quoteMap.get(a.code)?.pct
      const right = quoteMap.get(b.code)?.pct
      if (!isNum(left) && !isNum(right)) return 0
      if (!isNum(left)) return 1
      if (!isNum(right)) return -1
      return (left - right) * direction
    })
  }, [rows, sort, quoteMap])

  const handleAdd = async (event: FormEvent) => {
    event.preventDefault()
    const code = addCode.trim()
    if (!/^\d{6}$/.test(code)) {
      setAddError('请输入 6 位代码')
      return
    }
    setAdding(true)
    setAddError(null)
    try {
      await api.setWatch(code, true)
      setAddCode('')
      setNonce((value) => value + 1)
    } catch {
      setAddError('加入失败，请重试')
    } finally {
      setAdding(false)
    }
  }

  const columns: Column<WatchRow>[] = [
    {
      key: 'name',
      title: '名称 / 代码',
      render: (row) => (
        <div className="flex items-baseline gap-2">
          <span className="text-body font-semibold text-ink">{row.name}</span>
          <span className="text-label text-ink-2 font-mono">{row.code}</span>
          {row.held ? <Chip tone="primary">持仓</Chip> : null}
        </div>
      ),
    },
    {
      key: 'type',
      title: '类型',
      align: 'center',
      render: (row) => <span className="text-label text-ink-2">{row.asset_type}</span>,
    },
    { key: 'price', title: '现价', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.price, 3)}</span> },
    {
      key: 'pct',
      title: '当日',
      align: 'right',
      render: (row) => {
        const pct = quoteMap.get(row.code)?.pct ?? null
        return (
          <span className={classNames('tnum font-medium', toneOf(pct) === 'up' ? 'text-up' : toneOf(pct) === 'down' ? 'text-down' : 'text-ink-2')}>
            {row.kind === 'offfund' ? '净值' : fmtPct(pct)}
          </span>
        )
      },
    },
    { key: 'qty', title: '持仓', align: 'right', render: (row) => <span className="tnum">{row.held ? fmtQty(row.quantity) : '—'}</span> },
    {
      key: 'pnl',
      title: '盈亏',
      align: 'right',
      render: (row) =>
        row.held ? (
          <span className={classNames('tnum font-medium', toneOf(row.pnl) === 'up' ? 'text-up' : toneOf(row.pnl) === 'down' ? 'text-down' : 'text-ink')}>
            {fmtSigned(row.pnl)} · {fmtPct(row.pnl_pct)}
          </span>
        ) : (
          <span className="text-ink-3">—</span>
        ),
    },
    {
      key: 'trend',
      title: '当日振幅',
      align: 'right',
      render: (row) => {
        const quote = quoteMap.get(row.code)
        return (
          <DayRangeBar
            open={quote?.open}
            high={quote?.high}
            low={quote?.low}
            price={quote?.price}
            prevClose={quote?.prev_close}
          />
        )
      },
    },
    {
      key: 'ops',
      title: '',
      align: 'right',
      render: (row) => (
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation()
            api.setWatch(row.code, false).then(() => setNonce((n) => n + 1)).catch(() => undefined)
          }}
          className="text-ink-3 hover:text-warn transition-colors duration-150"
          aria-label="移出自选"
        >
          <IconStar size={15} />
        </button>
      ),
    },
  ]

  return (
    <AppShell
      title="自选"
      subtitle={counts ? `股票 ${counts.stock} · 场外基金 ${counts.offfund} · 场内基金 ${counts.etf}` : undefined}
      onRefresh={() => {
        api.refresh().catch(() => undefined)
        setNonce((n) => n + 1)
      }}
    >
      <div className="space-y-5">
        <div className="flex items-center justify-between gap-4 flex-wrap">
          <Tabs items={KIND_TABS} active={kind} onChange={(key) => setParam('type', key)} />
          <div className="flex items-center gap-2">
            <form onSubmit={handleAdd} className="flex items-center gap-1.5">
              <input
                value={addCode}
                onChange={(event) => {
                  setAddCode(event.target.value.replace(/\D/g, '').slice(0, 6))
                  setAddError(null)
                }}
                inputMode="numeric"
                placeholder="代码"
                aria-label="输入 6 位代码加入自选"
                className="w-[68px] h-8 px-2 rounded-input border border-hairline bg-card text-label text-ink tnum placeholder:text-ink-3 focus:outline-none"
              />
              <Button
                type="submit"
                variant="secondary"
                size="sm"
                disabled={adding}
                icon={<IconPlus size={14} className="text-ink-2" />}
              >
                加入自选
              </Button>
            </form>
            <div className="flex items-center bg-sunken p-0.5 rounded-input border border-hairline">
              {SORT_TABS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => setParam('sort', item.key)}
                  className={classNames(
                    'px-2.5 py-1 text-sm font-medium rounded-[6px] leading-none transition-colors duration-150 nowrap',
                    sort === item.key ? 'bg-card text-ink' : 'text-ink-2 hover:text-ink',
                  )}
                >
                  {item.label}
                </button>
              ))}
            </div>
            <div className="flex items-center bg-sunken p-0.5 rounded-input border border-hairline">
              <button
                type="button"
                onClick={() => setParam('view', 'list')}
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
                onClick={() => setParam('view', 'mini')}
                className={classNames(
                  'flex items-center gap-1.5 px-3 py-1 text-sm font-medium rounded-[6px] leading-none transition-colors duration-150',
                  view === 'mini' ? 'bg-card text-ink' : 'text-ink-2 hover:text-ink',
                )}
              >
                <IconChart size={14} className={view === 'mini' ? 'text-primary' : 'text-ink-3'} />
                迷你图
              </button>
            </div>
          </div>
        </div>

        {addError ? <Notice tone="error">{addError}</Notice> : null}
        {watchlist.error ? <Notice tone="error">自选读取失败：{watchlist.error}</Notice> : null}

        {watchlist.loading && !watchlist.data ? (
          <LoadingRows rows={6} />
        ) : view === 'list' ? (
          <Card padded={false} className="overflow-hidden">
            <DataTable
              columns={columns}
              rows={sortedRows}
              rowKey={(row) => row.code}
              onRowClick={(row) => {
                if (row.kind === 'offfund') return
                navigate(`/chart?symbol=${row.code}`)
              }}
              empty={
                <EmptyState
                  title="自选还是空的"
                  hint="在个股详情页点「加入自选」，或从持仓里把已清仓的标的留作观察。"
                  action={<Button variant="primary" onClick={() => navigate('/market?market=a&sub=stocks')}>去行情挑标的</Button>}
                />
              }
            />
          </Card>
        ) : (
          <div className="grid grid-cols-2 gap-4">
            {sortedRows.length === 0 ? (
              <EmptyState title="自选还是空的" hint="切回列表视图可以先看全部标的。" />
            ) : (
              sortedRows.map((row) => {
                const quote = quoteMap.get(row.code)
                return (
                  <Card
                    key={row.code}
                    className="cursor-pointer hover:bg-subtle transition-colors duration-150"
                    onClick={() => row.kind !== 'offfund' && navigate(`/chart?symbol=${row.code}`)}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="flex items-baseline gap-2">
                          <span className="text-body font-semibold text-ink truncate">{row.name}</span>
                          <span className="text-label text-ink-2 font-mono">{row.code}</span>
                        </div>
                        <div className="text-label text-ink-2 mt-1">{row.asset_type}{row.held ? ' · 持仓中' : ''}</div>
                      </div>
                      <div className="text-right">
                        <div className="tnum text-h3 text-ink">{fmtNum(row.price, 3)}</div>
                        <div className={classNames('text-label tnum', toneOf(quote?.pct) === 'up' ? 'text-up' : toneOf(quote?.pct) === 'down' ? 'text-down' : 'text-ink-2')}>
                          {row.kind === 'offfund' ? '净值' : fmtPct(quote?.pct)}
                        </div>
                      </div>
                    </div>
                    <div className="mt-3 flex items-center justify-between">
                      <Sparkline
                        values={series[row.code] ?? []}
                        width={132}
                        height={34}
                        tone={toneOf(quote?.pct)}
                        baseline={quote?.prev_close ?? null}
                      />
                      <span className={classNames('tnum text-sm', toneOf(row.pnl) === 'up' ? 'text-up' : toneOf(row.pnl) === 'down' ? 'text-down' : 'text-ink-3')}>
                        {row.held ? `${fmtSigned(row.pnl)} · ${fmtPct(row.pnl_pct)}` : '未持仓'}
                      </span>
                    </div>
                  </Card>
                )
              })
            )}
          </div>
        )}
      </div>
    </AppShell>
  )
}
