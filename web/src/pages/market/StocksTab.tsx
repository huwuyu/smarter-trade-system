/** S4 个股：红榜 / 黑榜 / 蓄势池。 */
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Button, Card, Chip, DataTable, EmptyState, LoadingRows, MetricCard, Notice, type Column } from '@/components/ui'
import { BarMeter } from '@/components/charts'
import { Tabs } from '@/components/Tabs'
import { classNames, fmtNum, fmtPct, toneOf } from '@/lib/format'
import type { PickRow, RiskRow } from '@/types/api'
import { SentimentSummary } from './SentimentCard'

export interface StocksTabProps {
  readonly nonce: number
}

const SUB_TABS = [
  { key: 'buy', label: '红榜' },
  { key: 'sell', label: '黑榜' },
  { key: 'coil', label: '蓄势' },
]

export default function StocksTab({ nonce }: StocksTabProps) {
  const [tab, setTab] = useState('buy')
  return (
    <div className="space-y-4">
      <Tabs items={SUB_TABS} active={tab} onChange={setTab} variant="secondary" />
      {tab === 'buy' ? <BuyBoard nonce={nonce} /> : null}
      {tab === 'sell' ? <SellBoard nonce={nonce} /> : null}
      {tab === 'coil' ? <CoilBoard nonce={nonce} /> : null}
    </div>
  )
}

function BuyBoard({ nonce }: { readonly nonce: number }) {
  const navigate = useNavigate()
  const picks = useAsync(() => api.picks(), [nonce])
  const [scanning, setScanning] = useState(false)
  const [scanError, setScanError] = useState<string | null>(null)
  const [, setLocalNonce] = useState(0)

  const scan = async () => {
    setScanning(true)
    setScanError(null)
    try {
      await api.scanPicks()
      setLocalNonce((n) => n + 1)
    } catch (err) {
      setScanError(err instanceof Error ? err.message : String(err))
    } finally {
      setScanning(false)
    }
  }

  const columns: Column<PickRow>[] = [
    { key: 'rank', title: '#', align: 'right', render: (row) => <span className="tnum text-ink-3">{row.rank}</span> },
    {
      key: 'name',
      title: '名称 / 代码',
      render: (row) => (
        <div className="flex items-baseline gap-2">
          <span className="text-body text-ink font-medium">{row.name}</span>
          <span className="text-label text-ink-2 font-mono">{row.code}</span>
        </div>
      ),
    },
    { key: 'price', title: '现价', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.price, 3)}</span> },
    {
      key: 'pct',
      title: '今日',
      align: 'right',
      render: (row) => (
        <span className={classNames('tnum font-medium', toneOf(row.pct) === 'up' ? 'text-up' : toneOf(row.pct) === 'down' ? 'text-down' : 'text-ink-2')}>
          {fmtPct(row.pct)}
        </span>
      ),
    },
    {
      key: 'score',
      title: '评分',
      align: 'right',
      render: (row) => <BarMeter value={row.score} max={100} label={String(row.score)} />,
    },
    { key: 'signal', title: '信号', align: 'center', render: (row) => <Chip tone={row.signal.includes('买') ? 'up' : 'neutral'}>{row.signal}</Chip> },
    { key: 'position', title: '建议仓位', align: 'right', render: (row) => <span className="tnum">{row.position.toFixed(1)}%</span> },
    { key: 'stop', title: '止损', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.stop, 3)}</span> },
    {
      key: 'action',
      title: '动作',
      align: 'center',
      render: (row) => (
        <Chip tone={row.action === '仅观察' ? 'warn' : row.action === '可小仓' ? 'up' : 'neutral'}>{row.action}</Chip>
      ),
    },
    {
      key: 'reason',
      title: '理由',
      render: (row) => <span className="text-label text-ink-2 truncate max-w-[280px] inline-block align-middle">{row.reason || '—'}</span>,
    },
  ]

  if (picks.loading && !picks.data) return <LoadingRows rows={6} />

  const data = picks.data
  const rows = data?.picks ?? []

  return (
    <div className="space-y-4">
      <SentimentSummary nonce={nonce} />
      <div className="flex items-center justify-between gap-3">
        <span className="text-label text-ink-2">
          {data?.generated_at ? `扫描时间 ${data.generated_at} · 候选 ${rows.length} 只` : '还没有扫描结果'}
        </span>
        <Button variant="secondary" size="sm" onClick={scan} disabled={scanning}>
          {scanning ? '扫描中（约 30–90 秒）…' : '扫描全市场'}
        </Button>
      </div>
      {scanError ? <Notice tone="error">扫描失败：{scanError}</Notice> : null}
      {picks.error ? <Notice tone="error">红榜读取失败：{picks.error}</Notice> : null}
      <Card padded={false} className="overflow-hidden">
        <DataTable
          columns={columns}
          rows={rows}
          rowKey={(row) => row.code}
          onRowClick={(row) => navigate(`/chart?symbol=${row.code}`)}
          empty={
            <EmptyState
              title="暂无买入候选"
              hint="点「扫描全市场」立即生成；或让监控进程保持运行，它每轮选股后会自动更新本榜。"
            />
          }
        />
      </Card>
      <p className="text-label text-ink-3 leading-relaxed">
        红榜只是「通过本地规则的候选」，不是买入指令；开盘前请再看公告、流动性和大盘状态。
      </p>
    </div>
  )
}

function SellBoard({ nonce }: { readonly nonce: number }) {
  const navigate = useNavigate()
  const [onlyAction, setOnlyAction] = useState(true)
  const risks = useAsync(() => api.risks(onlyAction), [onlyAction, nonce])

  const columns: Column<RiskRow>[] = [
    {
      key: 'name',
      title: '名称 / 代码',
      render: (row) => (
        <div className="flex items-baseline gap-2">
          <span className="text-body text-ink font-medium">{row.name}</span>
          <span className="text-label text-ink-2 font-mono">{row.code}</span>
        </div>
      ),
    },
    { key: 'price', title: '现价', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.price, 3)}</span> },
    {
      key: 'pct',
      title: '今日',
      align: 'right',
      render: (row) => (
        <span className={classNames('tnum', toneOf(row.pct) === 'up' ? 'text-up' : toneOf(row.pct) === 'down' ? 'text-down' : 'text-ink-2')}>{fmtPct(row.pct)}</span>
      ),
    },
    { key: 'cost', title: '成本', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.cost, 3)}</span> },
    {
      key: 'pnl',
      title: '盈亏%',
      align: 'right',
      render: (row) => (
        <span className={classNames('tnum font-medium', toneOf(row.pnl_pct) === 'up' ? 'text-up' : toneOf(row.pnl_pct) === 'down' ? 'text-down' : 'text-ink-2')}>
          {fmtPct(row.pnl_pct)}
        </span>
      ),
    },
    { key: 'signal', title: '本地信号', align: 'center', render: (row) => <Chip tone={row.signal === '卖点信号' ? 'down' : row.signal === '偏空观察' ? 'warn' : 'neutral'}>{row.signal}</Chip> },
    { key: 'stop', title: '防守止损', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.defensive_stop, 3)}</span> },
    { key: 'dist', title: '距防守位', align: 'right', render: (row) => <span className="tnum">{fmtPct(row.distance_pct, 1)}</span> },
    { key: 'advice', title: '建议', render: (row) => <span className="text-label text-ink">{row.advice}</span> },
    {
      key: 'reason',
      title: '理由',
      render: (row) => <span className="text-label text-ink-2 truncate max-w-[240px] inline-block align-middle">{row.reason || '—'}</span>,
    },
  ]

  if (risks.loading && !risks.data) return <LoadingRows rows={6} />
  if (risks.error) return <Notice tone="error">黑榜读取失败：{risks.error}</Notice>

  const data = risks.data!
  const counts = data.counts

  return (
    <div className="space-y-4">
      <section className="grid grid-cols-3 gap-4">
        <MetricCard label="需要处理" value={`${counts['0'] ?? 0} 只`} sub="卖点 / 个股否决 / 跌破防守位" tone="down" accent />
        <MetricCard label="需要观察" value={`${counts['1'] ?? 0} 只`} sub="偏空或接近防守位" tone="flat" />
        <MetricCard label="继续持有" value={`${counts['2'] ?? 0} 只`} sub="暂无卖出信号" />
      </section>

      {data.market_notes.length > 0 ? (
        <Notice tone="warn">
          大盘层面风险（不是单只持仓的卖点，但应降低总仓位）：{data.market_notes.join('；')}
        </Notice>
      ) : null}

      <div className="flex items-center justify-between gap-3">
        <label className="flex items-center gap-2 text-sm text-ink-2 cursor-pointer">
          <input type="checkbox" checked={onlyAction} onChange={(event) => setOnlyAction(event.target.checked)} className="accent-primary" />
          只看需要处理的
        </label>
        <span className="text-label text-ink-3">对 {data.scanned} 只持仓跑 v2 风控</span>
      </div>

      <Card padded={false} className="overflow-hidden">
        <DataTable
          columns={columns}
          rows={data.rows}
          rowKey={(row) => row.code}
          onRowClick={(row) => navigate(`/chart?symbol=${row.code}&tab=position`)}
          empty={<EmptyState title="当前没有需要卖出的持仓" hint="取消勾选可查看全部持仓的风控结论。" />}
        />
      </Card>
      <p className="text-label text-ink-3 leading-relaxed">
        黑榜按「卖点信号 → 否决 / 跌破防守位 → 偏空 / 接近防守位」排序，只作风险提示。
      </p>
    </div>
  )
}

function CoilBoard({ nonce }: { readonly nonce: number }) {
  const navigate = useNavigate()
  const coil = useAsync(() => api.coil(), [nonce])

  if (coil.loading && !coil.data) return <LoadingRows rows={5} />
  if (coil.error) return <Notice tone="error">蓄势池读取失败：{coil.error}</Notice>

  const rows = coil.data!.rows as { code: string; name?: string; score?: number; reasons?: string[]; metrics?: Record<string, number> }[]

  const columns: Column<(typeof rows)[number]>[] = [
    { key: 'code', title: '代码', render: (row) => <span className="font-mono text-label text-ink-2">{row.code}</span> },
    { key: 'name', title: '名称', render: (row) => <span className="text-body text-ink">{row.name || row.code}</span> },
    { key: 'score', title: '分数', align: 'right', render: (row) => <span className="tnum font-medium">{Math.round(row.score ?? 0)}</span> },
    {
      key: 'metrics',
      title: '五日位置',
      align: 'right',
      render: (row) => <span className="tnum text-ink-2">{row.metrics?.pos5 !== undefined ? `${row.metrics.pos5.toFixed(0)}%` : '—'}</span>,
    },
    {
      key: 'ma5',
      title: 'MA5 偏离',
      align: 'right',
      render: (row) => <span className="tnum text-ink-2">{row.metrics?.ma5_dev !== undefined ? fmtPct(row.metrics.ma5_dev, 1) : '—'}</span>,
    },
    {
      key: 'reasons',
      title: '入池理由',
      render: (row) => <span className="text-label text-ink-2 truncate max-w-[320px] inline-block align-middle">{(row.reasons ?? []).join('；') || '—'}</span>,
    },
  ]

  return (
    <Card padded={false} className="overflow-hidden">
      <DataTable
        columns={columns}
        rows={rows}
        rowKey={(row) => row.code}
        onRowClick={(row) => navigate(`/chart?symbol=${row.code}`)}
        empty={<EmptyState title="蓄势池为空" hint="盘前 09:30 前监控会自动建池；也可以在监控页手动触发。" />}
      />
    </Card>
  )
}
