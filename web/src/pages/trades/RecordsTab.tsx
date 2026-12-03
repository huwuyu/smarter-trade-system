/** S8 交易记录：筛选 + 汇总条 + 流水表 + 删除确认。 */
import { useMemo, useState } from 'react'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Button, Card, Chip, DataTable, EmptyState, LoadingRows, Notice, type Column } from '@/components/ui'
import { Modal } from '@/components/Drawer'
import { Select } from '@/components/Field'
import { classNames, fmtMoney, fmtNum, fmtPctPlain, fmtQty, fmtSigned, toneOf } from '@/lib/format'
import type { TradeRow } from '@/types/api'
import { IconDownload, IconPlus, IconTrash } from '@/components/Icons'
import TradeFormDrawer from './TradeFormDrawer'

export interface RecordsTabProps {
  readonly nonce: number
  readonly onChanged: () => void
}

const PERIODS = [
  { value: 'all', label: '全部' },
  { value: '30d', label: '近30天' },
  { value: '90d', label: '近90天' },
  { value: 'ytd', label: '今年' },
]

const SIDES = [
  { value: '', label: '全部方向' },
  { value: '买入', label: '买入' },
  { value: '卖出', label: '卖出' },
]

export default function RecordsTab({ nonce, onChanged }: RecordsTabProps) {
  const [period, setPeriod] = useState('all')
  const [side, setSide] = useState('')
  const [code, setCode] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<TradeRow | null>(null)
  const [busy, setBusy] = useState(false)
  const [localNonce, setLocalNonce] = useState(0)

  const trades = useAsync(() => api.trades({ period, side, code }), [period, side, code, nonce, localNonce])
  const summary = useAsync(() => api.tradeSummary(), [nonce, localNonce])

  const stats = trades.data?.stats
  const rows = trades.data?.rows ?? []

  const columns: Column<TradeRow>[] = useMemo(
    () => [
      {
        key: 'date',
        title: '日期',
        render: (row) => (
          <span className="tnum text-ink-2">
            {row.日期}
            {row.时间 ? <span className="ml-1 text-label text-ink-3">{row.时间}</span> : null}
          </span>
        ),
      },
      {
        key: 'name',
        title: '标的',
        render: (row) => (
          <div className="flex items-baseline gap-2">
            <span className="text-body text-ink">{row.名称 || row.代码}</span>
            <span className="text-label text-ink-2 font-mono">{row.代码}</span>
          </div>
        ),
      },
      {
        key: 'side',
        title: '方向',
        align: 'center',
        render: (row) => <Chip tone={row.方向 === '买入' ? 'up' : 'down'}>{row.方向}</Chip>,
      },
      { key: 'price', title: '成交价', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.价格, 3)}</span> },
      { key: 'qty', title: '数量', align: 'right', render: (row) => <span className="tnum">{fmtQty(row.数量)}</span> },
      { key: 'amount', title: '金额', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.金额)}</span> },
      { key: 'fee', title: '手续费', align: 'right', render: (row) => <span className="tnum text-ink-2">{fmtNum(row.手续费)}</span> },
      {
        key: 'pnl',
        title: '已实现',
        align: 'right',
        render: (row) =>
          row.方向 === '卖出' ? (
            <span className={classNames('tnum font-medium', toneOf(row.实现盈亏) === 'up' ? 'text-up' : toneOf(row.实现盈亏) === 'down' ? 'text-down' : 'text-ink-2')}>
              {fmtSigned(row.实现盈亏)}
            </span>
          ) : (
            <span className="text-ink-3">—</span>
          ),
      },
      {
        key: 'note',
        title: '备注',
        render: (row) => <span className="text-label text-ink-2 truncate max-w-[180px] inline-block align-middle">{row.备注 || '—'}</span>,
      },
      {
        key: 'ops',
        title: '操作',
        align: 'right',
        render: (row) => (
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation()
              setPendingDelete(row)
            }}
            className="text-ink-3 hover:text-danger transition-colors duration-150"
            aria-label="删除这条流水"
          >
            <IconTrash size={15} />
          </button>
        ),
      },
    ],
    [],
  )

  const remove = async () => {
    if (!pendingDelete) return
    setBusy(true)
    try {
      await api.deleteTrade({
        date: pendingDelete.日期,
        code: pendingDelete.代码,
        side: pendingDelete.方向,
        price: pendingDelete.价格,
        quantity: pendingDelete.数量,
      })
      setPendingDelete(null)
      setLocalNonce((n) => n + 1)
      onChanged()
    } catch (err) {
      setPendingDelete(null)
      window.alert(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-4 flex-wrap">
        <div className="flex items-center gap-2 flex-wrap">
          <div className="w-[120px]">
            <Select value={period} onChange={(event) => setPeriod(event.target.value)} options={PERIODS} />
          </div>
          <div className="w-[120px]">
            <Select value={side} onChange={(event) => setSide(event.target.value)} options={SIDES} />
          </div>
          <input
            value={code}
            onChange={(event) => setCode(event.target.value)}
            placeholder="代码筛选"
            className="h-9 w-[130px] rounded-input border border-hairline bg-card px-3 text-sm tnum outline-none focus:border-primary"
          />
        </div>
        <div className="flex items-center gap-2">
          <a
            href={api.exportTrades({ period, code, side })}
            className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-input border border-hairline bg-card text-label font-medium text-ink hover:bg-subtle transition-colors duration-150"
          >
            <IconDownload size={14} className="text-ink-2" />
            导出 CSV
          </a>
          <Button variant="primary" size="sm" icon={<IconPlus size={14} />} onClick={() => setFormOpen(true)}>
            记一笔
          </Button>
        </div>
      </div>

      {stats ? (
        <Card className="py-3">
          <div className="grid grid-cols-6 gap-4">
            <div>
              <div className="text-label text-ink-2">流水笔数</div>
              <div className="text-h3 tnum text-ink mt-1">{stats.count}</div>
            </div>
            <div>
              <div className="text-label text-ink-2">买入金额</div>
              <div className="text-h3 tnum text-ink mt-1">{fmtMoney(stats.buy_amount)}</div>
            </div>
            <div>
              <div className="text-label text-ink-2">卖出金额</div>
              <div className="text-h3 tnum text-ink mt-1">{fmtMoney(stats.sell_amount)}</div>
            </div>
            <div>
              <div className="text-label text-ink-2">已实现盈亏</div>
              <div className={classNames('text-h3 tnum mt-1', toneOf(stats.realized) === 'up' ? 'text-up' : toneOf(stats.realized) === 'down' ? 'text-down' : 'text-ink')}>
                {fmtSigned(stats.realized)}
              </div>
            </div>
            <div>
              <div className="text-label text-ink-2">手续费</div>
              <div className="text-h3 tnum text-ink mt-1">{fmtNum(stats.fees)}</div>
            </div>
            <div>
              <div className="text-label text-ink-2">胜率</div>
              <div className="text-h3 tnum text-ink mt-1">{fmtPctPlain(stats.win_rate, 1)}</div>
            </div>
          </div>
        </Card>
      ) : null}

      {trades.error ? <Notice tone="error">流水读取失败：{trades.error}</Notice> : null}

      <Card padded={false} className="overflow-hidden">
        {trades.loading && !trades.data ? (
          <div className="p-4">
            <LoadingRows rows={6} />
          </div>
        ) : (
          <DataTable
            columns={columns}
            rows={rows}
            rowKey={(row, index) => `${row.日期}-${row.代码}-${index}`}
            empty={
              <EmptyState
                title="还没有交易流水"
                hint="记账是持仓的来源：买入/卖出会自动更新持仓、成本、可用数量与现金，并留下可审计的流水。"
                action={<Button variant="primary" onClick={() => setFormOpen(true)}>记一笔交易</Button>}
              />
            }
          />
        )}
      </Card>

      {trades.data?.truncated ? (
        <p className="text-label text-ink-3">仅显示前 {rows.length} 条，请用筛选或导出查看全部。</p>
      ) : null}

      {summary.data ? (
        <div className="grid grid-cols-2 gap-4">
          <Card>
            <h3 className="text-h3 text-ink mb-3">按股票汇总</h3>
            <div className="space-y-2">
              {(summary.data.by_code as { 代码: string; 名称: string; 实现盈亏: number; 笔数: number }[]).slice(0, 8).map((item) => (
                <div key={item.代码} className="flex items-center justify-between text-sm">
                  <span className="text-ink truncate">
                    {item.名称} <span className="text-label text-ink-2 font-mono">{item.代码}</span>
                  </span>
                  <span className={classNames('tnum', toneOf(item.实现盈亏) === 'up' ? 'text-up' : toneOf(item.实现盈亏) === 'down' ? 'text-down' : 'text-ink-2')}>
                    {fmtSigned(item.实现盈亏)} · {item.笔数} 笔
                  </span>
                </div>
              ))}
              {(summary.data.by_code as unknown[]).length === 0 ? <p className="text-label text-ink-3">暂无数据</p> : null}
            </div>
          </Card>
          <Card>
            <h3 className="text-h3 text-ink mb-3">按月汇总</h3>
            <div className="space-y-2">
              {(summary.data.by_month as { 月份: string; 实现盈亏: number; 笔数: number }[]).slice(0, 8).map((item) => (
                <div key={item.月份} className="flex items-center justify-between text-sm">
                  <span className="text-ink tnum">{item.月份}</span>
                  <span className={classNames('tnum', toneOf(item.实现盈亏) === 'up' ? 'text-up' : toneOf(item.实现盈亏) === 'down' ? 'text-down' : 'text-ink-2')}>
                    {fmtSigned(item.实现盈亏)} · {item.笔数} 笔
                  </span>
                </div>
              ))}
              {(summary.data.by_month as unknown[]).length === 0 ? <p className="text-label text-ink-3">暂无数据</p> : null}
            </div>
          </Card>
        </div>
      ) : null}

      {formOpen ? (
        <TradeFormDrawer
          onClose={() => setFormOpen(false)}
          onSaved={() => {
            setFormOpen(false)
            setLocalNonce((n) => n + 1)
            onChanged()
          }}
        />
      ) : null}

      {pendingDelete ? (
        <Modal
          title="删除这条交易记录？"
          onClose={() => setPendingDelete(null)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setPendingDelete(null)}>取消</Button>
              <Button variant="danger" onClick={remove} disabled={busy}>
                {busy ? '删除中…' : '确认删除'}
              </Button>
            </>
          }
        >
          <p className="text-sm text-ink-2 leading-relaxed">
            将删除 {pendingDelete.日期} {pendingDelete.名称 || pendingDelete.代码} 的{pendingDelete.方向}记录。
            <span className="block mt-2 text-danger">只删流水，不会回滚持仓与现金，请自行核对。</span>
          </p>
        </Modal>
      ) : null}
    </div>
  )
}
