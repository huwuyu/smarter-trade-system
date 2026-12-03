/** S10 交易分析：10 个 KPI + 权益曲线 + 月度收益 + 盈亏日历 + FIFO。 */
import { useState } from 'react'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, DataTable, EmptyState, LoadingRows, MetricCard, Notice, Skeleton, type Column } from '@/components/ui'
import { EquityChart } from '@/components/charts'
import { classNames, fmtMoney, fmtNum, fmtPct, fmtPctPlain, fmtSigned, toneOf } from '@/lib/format'
import type { ClosedTrade } from '@/types/api'

const PERIODS = [
  { key: 'all', label: '全部' },
  { key: '30d', label: '近30天' },
  { key: '90d', label: '近90天' },
  { key: 'ytd', label: '今年' },
]

export default function AnalysisTab() {
  const [period, setPeriod] = useState('all')
  const analysis = useAsync(() => api.analysis(period), [period])

  if (analysis.loading && !analysis.data) {
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-5 gap-4">
          {Array.from({ length: 10 }).map((_, index) => (
            <Skeleton key={index} className="h-[104px]" />
          ))}
        </div>
        <LoadingRows rows={4} />
      </div>
    )
  }

  if (analysis.error) return <Notice tone="error">分析数据读取失败：{analysis.error}</Notice>

  const data = analysis.data!
  const m = data.metrics as Record<string, number | string | null>
  const num = (key: string): number | null => {
    const value = m[key]
    return typeof value === 'number' ? value : null
  }

  const closedColumns: Column<ClosedTrade>[] = [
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
    // 未匹配的平仓没有买入日（后端给 null），显示「—」而不是 null
    { key: 'buy', title: '买入日', render: (row) => <span className="tnum text-ink-2">{row.买入日 || '—'}</span> },
    { key: 'sell', title: '卖出日', render: (row) => <span className="tnum text-ink-2">{row.卖出日 || '—'}</span> },
    { key: 'qty', title: '数量', align: 'right', render: (row) => <span className="tnum">{fmtNum(row.数量, 0)}</span> },
    { key: 'days', title: '持有天数', align: 'right', render: (row) => <span className="tnum">{row.持有天数 ?? '—'}</span> },
    {
      key: 'pnl',
      title: '已实现',
      align: 'right',
      render: (row) => (
        <span className={classNames('tnum font-medium', toneOf(row.实现盈亏) === 'up' ? 'text-up' : toneOf(row.实现盈亏) === 'down' ? 'text-down' : 'text-ink')}>
          {fmtSigned(row.实现盈亏)}
        </span>
      ),
    },
    {
      key: 'ret',
      title: '收益率',
      align: 'right',
      render: (row) => (
        <span className={classNames('tnum font-medium', toneOf(row.收益率) === 'up' ? 'text-up' : toneOf(row.收益率) === 'down' ? 'text-down' : 'text-ink')}>
          {fmtPct(row.收益率)}
        </span>
      ),
    },
    { key: 'result', title: '结果', align: 'center', render: (row) => <span className="text-label text-ink-2">{row.结果}</span> },
  ]

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-3">
        <div className="inline-flex items-center gap-0.5 bg-sunken rounded-input p-[3px] h-8 border border-hairline">
          {PERIODS.map((item) => (
            <button
              key={item.key}
              type="button"
              onClick={() => setPeriod(item.key)}
              className={classNames(
                'h-[26px] px-3 rounded-[6px] text-sm transition-colors duration-150 nowrap',
                period === item.key ? 'bg-card text-ink font-medium' : 'text-ink-2 hover:text-ink',
              )}
            >
              {item.label}
            </button>
          ))}
        </div>
        <span className="text-label text-ink-3">口径：权益曲线由「当前总资产 − 累计已实现」反推期初权益</span>
      </div>

      <section className="grid grid-cols-5 gap-4">
        <MetricCard label="总收益" value={fmtSigned(num('total_pnl'))} sub={fmtPct(num('return_pct'))} tone={toneOf(num('total_pnl'))} accent />
        <MetricCard label="累计已实现" value={fmtSigned(num('realized'))} sub={fmtPct(num('realized_return'))} tone={toneOf(num('realized'))} accent />
        <MetricCard label="当前浮盈" value={fmtSigned(num('floating'))} sub="按持仓浮动盈亏合计" tone={toneOf(num('floating'))} />
        <MetricCard label="胜率" value={fmtPctPlain(num('win_rate'), 1)} sub={`${num('win_count') ?? 0} 胜 / ${num('loss_count') ?? 0} 负`} />
        <MetricCard label="盈利因子" value={num('profit_factor') === null ? '—' : fmtNum(num('profit_factor'))} sub="总盈利 ÷ 总亏损" />
        <MetricCard label="平均盈亏比" value={num('payoff') === null ? '—' : fmtNum(num('payoff'))} sub="平均盈利 ÷ 平均亏损" />
        {/* 后端 max_drawdown 是百分比、max_drawdown_amount 是金额，别弄反 */}
        <MetricCard label="最大回撤" value={fmtPct(num('max_drawdown'))} sub={fmtMoney(num('max_drawdown_amount'))} tone="down" />
        <MetricCard label="交易次数" value={String(num('count') ?? 0)} sub={`买 ${num('buy_count') ?? 0} / 卖 ${num('sell_count') ?? 0}`} />
        <MetricCard label="最大连续亏损" value={String(num('max_consecutive_losses') ?? 0)} sub="按平仓序列" />
        <MetricCard label="距上次交易" value={num('days_since_last') === null ? '—' : `${num('days_since_last')} 天`} sub={String(m['last_trade_date'] || '暂无流水')} />
      </section>

      <Card>
        <CardHeader title="权益曲线" subtitle="累计已实现盈亏驱动的反推权益，不是真实净值" />
        <EquityChart points={data.equity_curve} />
      </Card>

      <div className="grid grid-cols-2 gap-4">
        <Card>
          <CardHeader title="月度收益" subtitle="按卖出流水归月" />
          {data.monthly.length === 0 ? (
            <p className="text-label text-ink-3 py-6 text-center">暂无月度数据</p>
          ) : (
            <div className="space-y-2">
              {data.monthly.slice(0, 10).map((item) => (
                <div key={item.月份} className="flex items-center gap-3">
                  <span className="text-label text-ink-2 tnum w-16">{item.月份}</span>
                  <div className="flex-1 h-1.5 rounded-full bg-sunken overflow-hidden">
                    <div
                      className={classNames('h-full rounded-full', (item.实现盈亏 ?? 0) >= 0 ? 'bg-up' : 'bg-down')}
                      style={{
                        width: `${Math.min(100, Math.abs(item.实现盈亏) / Math.max(1, ...data.monthly.map((x) => Math.abs(x.实现盈亏))) * 100)}%`,
                      }}
                    />
                  </div>
                  <span className={classNames('tnum text-label w-24 text-right', toneOf(item.实现盈亏) === 'up' ? 'text-up' : toneOf(item.实现盈亏) === 'down' ? 'text-down' : 'text-ink-2')}>
                    {fmtSigned(item.实现盈亏)}
                  </span>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card>
          <CardHeader title={`盈亏日历 · ${data.calendar.year} 年 ${data.calendar.month} 月`} subtitle="红盈绿亏，按日聚合已实现盈亏" />
          <div className="grid grid-cols-7 gap-1">
            {['一', '二', '三', '四', '五', '六', '日'].map((day) => (
              <div key={day} className="text-label text-ink-3 text-center py-1">
                {day}
              </div>
            ))}
            {data.calendar.weeks.flat().map((cell, index) => (
              <div
                key={index}
                className={classNames(
                  'aspect-square rounded-[6px] flex flex-col items-center justify-center text-label border',
                  cell.day === 0
                    ? 'border-transparent'
                    : cell.count === 0
                      ? 'bg-sunken border-hairline text-ink-3'
                      : cell.pnl > 0
                        ? 'bg-up-soft border-up-line text-up'
                        : cell.pnl < 0
                          ? 'bg-down-soft border-down-line text-down'
                          : 'bg-sunken border-hairline text-ink-2',
                )}
                title={cell.count ? `${fmtSigned(cell.pnl)} · ${cell.count} 笔` : ''}
              >
                {cell.day === 0 ? '' : <span className="tnum">{cell.day}</span>}
              </div>
            ))}
          </div>
        </Card>
      </div>

      <Card padded={false}>
        <div className="px-5 pt-5">
          <CardHeader
            title="单笔交易胜负（FIFO）"
            subtitle="每笔卖出按 FIFO 匹配最早未匹配买入，手续费计入"
          />
        </div>
        <DataTable
          columns={closedColumns}
          rows={data.closed.slice(0, 30)}
          rowKey={(row, index) => `${row.代码}-${row.卖出日}-${index}`}
          empty={<EmptyState title="还没有可配对的平仓记录" hint="FIFO 需要完整的买入流水才能推导单笔胜负。" />}
        />
      </Card>
    </div>
  )
}
