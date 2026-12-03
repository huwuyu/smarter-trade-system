/** S12 设置：账本状态 + 备份恢复 + 导入 + AI 模型 + 显示与刷新。 */
import { useState } from 'react'
import { AppShell } from '@/components/AppShell'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Button, Card, CardHeader, Chip, LoadingRows, MetricCard, Notice, Skeleton } from '@/components/ui'
import { Field, Input } from '@/components/Field'
import { Tabs } from '@/components/Tabs'
import { Modal } from '@/components/Drawer'
import { fmtMoney } from '@/lib/format'

const TABS = [
  { key: 'data', label: '数据管理' },
  { key: 'ai', label: 'AI 模型' },
  { key: 'display', label: '显示与刷新' },
]

export default function SettingsPage() {
  const [tab, setTab] = useState('data')
  const [nonce, setNonce] = useState(0)
  const [notice, setNotice] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null)
  const [restoreTarget, setRestoreTarget] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const status = useAsync(() => api.settingsStatus(), [nonce])
  const ai = useAsync(() => api.aiConfig(), [nonce])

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

  if (status.loading && !status.data) {
    return (
      <AppShell title="设置">
        <div className="space-y-4">
          <div className="grid grid-cols-4 gap-4">
            {Array.from({ length: 4 }).map((_, index) => (
              <Skeleton key={index} className="h-[104px]" />
            ))}
          </div>
          <LoadingRows rows={4} />
        </div>
      </AppShell>
    )
  }

  const data = status.data
  if (!data) return <AppShell title="设置"><Notice tone="error">设置读取失败</Notice></AppShell>

  return (
    <AppShell title="设置" subtitle="系统配置、备份与恢复" onRefresh={() => setNonce((n) => n + 1)}>
      <div className="space-y-5">
        <Tabs items={TABS} active={tab} onChange={setTab} />
        {notice ? <Notice tone={notice.tone}>{notice.text}</Notice> : null}

        <section className="grid grid-cols-4 gap-4">
          <MetricCard label="持仓 / 自选" value={`${data.counts.holdings} / ${data.counts.watched}`} sub="账本行数" />
          <MetricCard label="总资产" value={fmtMoney(data.summary.total_assets)} sub={`更新于 ${data.summary.as_of || '—'}`} />
          <MetricCard label="交易流水" value={`${data.counts.trades} 笔`} sub="完整审计记录" />
          <MetricCard label="可用现金" value={fmtMoney(data.summary.cash)} sub="可用资金及活期储备" />
        </section>

        {tab === 'data' ? (
          <div className="space-y-4">
            <Card>
              <CardHeader
                title="账本文件"
                subtitle="data/ 下的三个文件，已加入 .gitignore；导入前会自动备份"
                action={
                  <Button variant="secondary" size="sm" disabled={busy} onClick={() => act(() => api.backup(), '已备份当前账本')}>
                    立即备份
                  </Button>
                }
              />
              <div className="space-y-2">
                {data.files.map((file) => (
                  <div key={file.name} className="flex items-center justify-between gap-3 h-9 border-b border-hairline last:border-b-0">
                    <span className="text-sm font-mono text-ink">{file.name}</span>
                    <span className="text-label text-ink-2 tnum">
                      {(file.size / 1024).toFixed(1)} KB · {file.updated_at}
                    </span>
                  </div>
                ))}
              </div>
            </Card>

            <Card>
              <CardHeader title="备份与恢复" subtitle="恢复前会把当前账本再备份一次，避免误操作不可逆" />
              {data.backups.length === 0 ? (
                <p className="text-label text-ink-3">还没有备份。点上方「立即备份」生成第一份。</p>
              ) : (
                <div className="space-y-2 max-h-[280px] overflow-y-auto">
                  {data.backups.map((backup) => (
                    <div key={backup.id} className="flex items-center justify-between gap-3 h-10 border-b border-hairline last:border-b-0">
                      <div className="min-w-0">
                        <span className="text-sm font-mono text-ink">{backup.id}</span>
                        <span className="text-label text-ink-3 ml-2">{backup.files.join('、')}</span>
                      </div>
                      <Button variant="ghost" size="sm" disabled={busy} onClick={() => setRestoreTarget(backup.id)}>
                        恢复
                      </Button>
                    </div>
                  ))}
                </div>
              )}
            </Card>

            <Card>
              <CardHeader title="导入持仓 / 流水" subtitle="CSV 或 Excel；按「日期+代码+方向+价格+数量」去重" />
              <div className="flex items-center gap-3">
                <ImportButton kind="positions" label="导入持仓" onDone={(text) => setNotice({ tone: 'ok', text })} onError={(text) => setNotice({ tone: 'error', text })} />
                <ImportButton kind="trades" label="导入流水" onDone={(text) => setNotice({ tone: 'ok', text })} onError={(text) => setNotice({ tone: 'error', text })} />
                <span className="text-label text-ink-3">导入成功后会自动刷新账本</span>
              </div>
            </Card>
          </div>
        ) : null}

        {tab === 'ai' ? (
          <Card>
            <CardHeader
              title="AI 模型"
              subtitle="兼容任意 OpenAI 格式接口；不配置也能用本地规则引擎"
              action={<Chip tone={ai.data?.configured ? 'down' : 'neutral'}>{ai.data?.configured ? '已配置' : '未配置'}</Chip>}
            />
            <AISettings
              initial={ai.data}
              busy={busy}
              onSave={(body) => act(() => api.saveAI(body), 'AI 配置已保存到 .streamlit/secrets.toml')}
            />
          </Card>
        ) : null}

        {tab === 'display' ? (
          <Card>
            <CardHeader title="显示与刷新" subtitle="当前仅提供浅色主题；深墨侧栏是外壳的一部分，不是暗色模式" />
            <div className="space-y-3">
              <div className="flex items-center justify-between text-sm">
                <span className="text-ink-2">主题</span>
                <span className="text-ink">浅色（固定）</span>
              </div>
              <div className="flex items-center justify-between text-sm">
                <span className="text-ink-2">行情刷新</span>
                <span className="text-ink tnum">30 秒缓存</span>
              </div>
              <div className="flex items-center justify-between text-sm">
                <span className="text-ink-2">数字格式</span>
                <span className="text-ink tnum">两位小数 · 等宽 · 右对齐</span>
              </div>
              <div className="flex items-center justify-between text-sm">
                <span className="text-ink-2">涨跌口径</span>
                <span className="text-ink">红涨绿跌（A 股）</span>
              </div>
              <div className="flex items-center justify-between text-sm">
                <span className="text-ink-2">K 线周期</span>
                <span className="text-ink tnum">日线 / 分时</span>
              </div>
            </div>
          </Card>
        ) : null}
      </div>

      {restoreTarget ? (
        <Modal
          title="恢复这个备份？"
          onClose={() => setRestoreTarget(null)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setRestoreTarget(null)}>取消</Button>
              <Button
                variant="danger"
                disabled={busy}
                onClick={async () => {
                  const id = restoreTarget
                  setRestoreTarget(null)
                  await act(() => api.restore(id), `已恢复 ${id}，恢复前已自动备份当前账本`)
                }}
              >
                确认恢复
              </Button>
            </>
          }
        >
          <p className="text-sm text-ink-2 leading-relaxed">
            将用备份 <span className="font-mono text-ink">{restoreTarget}</span> 覆盖 portfolio.csv / portfolio_meta.json / trade_log.csv。
            <span className="block mt-2 text-danger">当前账本会先自动备份，但仍请确认这确实是你要回退的版本。</span>
          </p>
        </Modal>
      ) : null}
    </AppShell>
  )
}

function ImportButton({
  kind,
  label,
  onDone,
  onError,
}: {
  readonly kind: 'positions' | 'trades'
  readonly label: string
  readonly onDone: (text: string) => void
  readonly onError: (text: string) => void
}) {
  const [busy, setBusy] = useState(false)
  return (
    <label className="inline-flex">
      <input
        type="file"
        accept=".csv,.xlsx,.xls"
        className="hidden"
        onChange={async (event) => {
          const file = event.target.files?.[0]
          if (!file) return
          setBusy(true)
          try {
            const body = new FormData()
            body.append('file', file)
            const response = await fetch(`/api/settings/import/${kind}`, { method: 'POST', body })
            if (!response.ok) {
              const payload = await response.json().catch(() => ({}))
              throw new Error(payload.detail || `导入失败（HTTP ${response.status}）`)
            }
            const result = await response.json()
            const extra = Array.isArray(result.issues) && result.issues.length ? `，${result.issues.length} 行有问题` : ''
            onDone(`${label}成功：导入 ${result.imported ?? 0} 行${extra}`)
          } catch (err) {
            onError(err instanceof Error ? err.message : String(err))
          } finally {
            setBusy(false)
            event.target.value = ''
          }
        }}
      />
      <span className="inline-flex items-center h-8 px-2.5 rounded-input border border-hairline bg-card text-label font-medium text-ink hover:bg-subtle transition-colors duration-150 cursor-pointer">
        {busy ? '导入中…' : label}
      </span>
    </label>
  )
}

function AISettings({
  initial,
  busy,
  onSave,
}: {
  readonly initial: { configured: boolean; api_key_masked: string; base_url: string; model: string } | null
  readonly busy: boolean
  readonly onSave: (body: { api_key: string; base_url: string; model: string }) => void
}) {
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState(initial?.base_url ?? '')
  const [model, setModel] = useState(initial?.model ?? '')

  return (
    <div className="space-y-3">
      <Field label="API Key" hint={initial?.configured ? `已配置（${initial.api_key_masked}）；留空表示不修改` : '留空则只用本地规则引擎'}>
        <Input value={apiKey} onChange={(event) => setApiKey(event.target.value)} placeholder="sk-..." type="password" />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Base URL">
          <Input value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} placeholder="https://api.deepseek.com/v1" />
        </Field>
        <Field label="模型">
          <Input value={model} onChange={(event) => setModel(event.target.value)} placeholder="deepseek-chat" />
        </Field>
      </div>
      <div className="flex items-center justify-between">
        <span className="text-label text-ink-3 tnum">配置写入 .streamlit/secrets.toml（600 权限）</span>
        <Button variant="primary" size="sm" disabled={busy} onClick={() => onSave({ api_key: apiKey, base_url: baseUrl, model })}>
          保存配置
        </Button>
      </div>
      <p className="text-label text-ink-3 leading-relaxed">
        AI 只发送权重、盈亏比例、板块与技术指标，不发送账号、姓名与绝对金额。
      </p>
    </div>
  )
}
