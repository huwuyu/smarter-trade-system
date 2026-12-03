/** S11 监控：机器人状态 + 推送配置 + 股票池 + 运行日志。 */
import { useState } from 'react'
import { AppShell } from '@/components/AppShell'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Button, Card, CardHeader, Chip, LoadingRows, MetricCard, Notice, Skeleton } from '@/components/ui'
import { Field, Input, Select } from '@/components/Field'
import { classNames } from '@/lib/format'
import { IconPlay } from '@/components/Icons'

const SCAN_MODES = [
  { value: '我的持仓', label: '我的持仓' },
  { value: '全市场精选（沪深，不含科创）', label: '全市场精选（沪深，不含科创）' },
]

export default function MonitorPage() {
  const [nonce, setNonce] = useState(0)
  const state = useAsync(() => api.monitorState(), [nonce])
  const logs = useAsync(() => api.monitorLogs(30), [nonce])
  const pool = useAsync(() => api.monitorPool(), [nonce])
  const [notice, setNotice] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null)
  const [busy, setBusy] = useState(false)

  const act = async (fn: () => Promise<unknown>, okText: string) => {
    setBusy(true)
    setNotice(null)
    try {
      await fn()
      setNotice({ tone: 'ok', text: okText })
      setNonce((n) => n + 1)
    } catch (err) {
      setNotice({ tone: 'error', text: err instanceof Error ? err.message : String(err) })
    } finally {
      setBusy(false)
    }
  }

  if (state.loading && !state.data) {
    return (
      <AppShell title="监控">
        <div className="space-y-4">
          <Skeleton className="h-[104px]" />
          <LoadingRows rows={5} />
        </div>
      </AppShell>
    )
  }
  if (state.error) {
    return (
      <AppShell title="监控">
        <Notice tone="error">监控状态读取失败：{state.error}</Notice>
      </AppShell>
    )
  }

  const data = state.data!
  const running = data.running
  const scope = data.scope as Record<string, unknown>
  const activeBot = data.bots.find((bot) => bot.id === data.active_bot) ?? data.bots[0]

  return (
    <AppShell
      title="监控"
      subtitle={`${data.bots.length} 个机器人 · ${running ? '运行中' : '未启动'}`}
      onRefresh={() => setNonce((n) => n + 1)}
    >
      <div className="space-y-5">
        {notice ? <Notice tone={notice.tone}>{notice.text}</Notice> : null}

        <section className="grid grid-cols-4 gap-4">
          <MetricCard
            label="运行状态"
            value={running ? '运行中' : '未启动'}
            sub={data.runner.in_process ? '本进程内线程' : data.runner.external_process ? '独立进程' : '无活动实例'}
            tone={running ? 'up' : 'flat'}
            accent={running}
          />
          <MetricCard label="当前阶段" value={data.runner.phase || '—'} sub={`最后心跳 ${String(data.runner.heartbeat.time ?? data.runner.last_check ?? '—')}`} />
          <MetricCard label="监控标的" value={`${pool.data?.count ?? 0} 只`} sub={String(pool.data?.watch_mode ?? scope.watch_mode ?? '—')} />
          <MetricCard label="活跃机器人" value={activeBot?.name ?? '—'} sub={activeBot?.tested ? 'Webhook 已测试' : '未测试'} />
        </section>

        {data.runner.last_error ? <Notice tone="error">{data.runner.last_error}</Notice> : null}

        <Card>
          <CardHeader
            title="机器人"
            subtitle="同一时间只运行一个机器人；切换启动会先停止当前线程"
            action={
              <div className="flex items-center gap-2">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy || !activeBot}
                  onClick={() => act(() => api.monitorTest(activeBot?.id), '已发送测试消息，请检查机器人是否收到')}
                >
                  测试推送
                </Button>
                {running ? (
                  <Button variant="danger" size="sm" disabled={busy} onClick={() => act(() => api.monitorStop(), '已停止监控')}>
                    停止
                  </Button>
                ) : (
                  <Button
                    variant="primary"
                    size="sm"
                    icon={<IconPlay size={13} />}
                    disabled={busy || !activeBot?.has_webhook}
                    onClick={() => act(() => api.monitorStart(activeBot?.id), '已启动监控')}
                  >
                    启动
                  </Button>
                )}
              </div>
            }
          />
          <div className="space-y-2">
            {data.bots.length === 0 ? (
              <p className="text-label text-ink-3">还没有配置机器人，可在设置里保存 Webhook 后再启用。</p>
            ) : (
              data.bots.map((bot) => (
                <div key={bot.id} className="flex items-center justify-between gap-3 h-11 border-b border-hairline last:border-b-0">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className={classNames('w-2 h-2 rounded-full flex-shrink-0', running && data.active_bot === bot.id ? 'bg-down' : 'bg-ink-3')} />
                    <span className="text-sm text-ink truncate">{bot.name}</span>
                    <span className="text-label text-ink-3">{bot.kind}</span>
                  </div>
                  <div className="flex items-center gap-1.5 flex-shrink-0">
                    <Chip tone={bot.has_webhook ? 'primary' : 'neutral'}>{bot.has_webhook ? 'Webhook 已配置' : '未配置'}</Chip>
                    <Chip tone={bot.tested ? 'down' : 'warn'}>{bot.tested ? '已测试' : '未测试'}</Chip>
                  </div>
                </div>
              ))
            )}
          </div>
        </Card>

        <Card>
          <CardHeader title="监控范围与策略" subtitle="全市场精选有独立阈值，不套用起爆参数" />
          <div className="grid grid-cols-3 gap-3">
            <Field label="监控模式">
              <Select
                value={String(scope.watch_mode ?? '我的持仓')}
                onChange={(event) => {
                  api.saveScope({ ...scope, watch_mode: event.target.value }).then(() => setNonce((n) => n + 1)).catch(() => undefined)
                }}
                options={SCAN_MODES}
              />
            </Field>
            <Field label="扫描间隔（分钟）">
              <Input
                type="number"
                min={1}
                value={String(scope.interval ?? 1)}
                onChange={(event) => {
                  const value = Number(event.target.value)
                  if (value >= 1) api.saveScope({ ...scope, interval: value }).catch(() => undefined)
                }}
              />
            </Field>
            <Field label="过热阈值（%）" hint="超过该涨幅不推，转为「已拉升，等回踩」">
              <Input
                type="number"
                step={0.5}
                value={String(scope.scan_overheat_pct ?? 6)}
                onChange={(event) => {
                  const value = Number(event.target.value)
                  if (value > 0) api.saveScope({ ...scope, scan_overheat_pct: value }).catch(() => undefined)
                }}
              />
            </Field>
          </div>
        </Card>

        <div className="grid grid-cols-2 gap-4">
          <Card padded={false}>
            <div className="px-5 pt-5">
              <CardHeader title="监控股票池" subtitle={pool.data ? `${pool.data.count} 只` : ''} />
            </div>
            <div className="px-5 pb-5 max-h-[260px] overflow-y-auto">
              {pool.data && pool.data.codes.length > 0 ? (
                <div className="flex flex-wrap gap-1.5">
                  {pool.data.codes.map((code) => (
                    <span key={code} className="text-label font-mono px-2 py-1 rounded-[6px] bg-sunken text-ink-2">
                      {code}
                    </span>
                  ))}
                </div>
              ) : (
                <p className="text-label text-ink-3">股票池为空：未启动机器人，或监控模式未取到持仓。</p>
              )}
            </div>
          </Card>

          <Card padded={false}>
            <div className="px-5 pt-5">
              <CardHeader title="运行日志" subtitle={`来源 ${logs.data?.source ?? '—'}`} />
            </div>
            <div className="px-5 pb-5 max-h-[260px] overflow-y-auto space-y-1.5">
              {logs.data && logs.data.rows.length > 0 ? (
                logs.data.rows.slice(0, 20).map((row, index) => (
                  <div key={index} className="flex items-start gap-2 text-label leading-relaxed">
                    <span className="text-ink-3 tnum flex-shrink-0">{String(row.time ?? row['时间'] ?? '')}</span>
                    <span className="text-ink-2 min-w-0 truncate">{String(row.message ?? row['内容'] ?? JSON.stringify(row))}</span>
                  </div>
                ))
              ) : (
                <p className="text-label text-ink-3">暂无日志。启动机器人后，每轮检查都会写入日志。</p>
              )}
            </div>
          </Card>
        </div>
      </div>
    </AppShell>
  )
}
