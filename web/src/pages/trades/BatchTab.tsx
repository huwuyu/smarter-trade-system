/** S9 批量操作：多行加减仓，提交走 record_many（全部成功才落账）。 */
import { useState } from 'react'
import { api } from '@/lib/api'
import { Button, Card, CardHeader, Notice } from '@/components/ui'
import { Select } from '@/components/Field'
import { fmtNum, toneOf, classNames } from '@/lib/format'
import { IconPlus, IconTrash } from '@/components/Icons'

export interface BatchTabProps {
  readonly onDone: () => void
}

interface DraftRow {
  key: string
  code: string
  name: string
  side: '买入' | '卖出'
  price: string
  quantity: string
  fee: string
  note: string
}

const emptyRow = (): DraftRow => ({
  key: Math.random().toString(36).slice(2),
  code: '',
  name: '',
  side: '买入',
  price: '',
  quantity: '',
  fee: '0',
  note: '',
})

export default function BatchTab({ onDone }: BatchTabProps) {
  const [rows, setRows] = useState<DraftRow[]>([emptyRow()])
  const [notice, setNotice] = useState<{ tone: 'ok' | 'error'; message: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const patch = (key: string, changes: Partial<DraftRow>) => {
    setRows((prev) => prev.map((row) => (row.key === key ? { ...row, ...changes } : row)))
  }

  const validRows = rows.filter((row) => /^\d{6}$/.test(row.code.trim()) && Number(row.price) > 0 && Number(row.quantity) > 0)
  const totalAmount = validRows.reduce((sum, row) => sum + Number(row.price) * Number(row.quantity), 0)

  const submit = async () => {
    if (!validRows.length) {
      setError('至少需要一行完整填写（6 位代码、价格、数量）')
      return
    }
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      await api.recordBatch(
        validRows.map((row) => ({
          code: row.code.trim(),
          side: row.side,
          price: Number(row.price),
          quantity: Number(row.quantity),
          name: row.name,
          fee: Number(row.fee) || 0,
          note: row.note,
        })),
      )
      setResult(`已提交 ${validRows.length} 笔，持仓与现金同步更新。`)
      setRows([emptyRow()])
      onDone()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4">
      <Card padded={false}>
        <div className="px-5 pt-5">
          <CardHeader
            title="批量加减仓"
            subtitle="全部行校验通过才落账；任一行失败整批不写，账本不会出现半成品"
            action={
              <Button variant="secondary" size="sm" icon={<IconPlus size={14} />} onClick={() => setRows((prev) => [...prev, emptyRow()])}>
                添加一行
              </Button>
            }
          />
        </div>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse">
            <thead>
              <tr className="bg-subtle border-y border-hairline">
                {['代码', '名称', '方向', '价格', '数量', '手续费', '备注', ''].map((title) => (
                  <th key={title} className="text-label text-ink-2 font-medium px-2.5 h-10 text-left nowrap">
                    {title}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.key} className="border-b border-hairline last:border-b-0">
                  <td className="px-2.5 py-2">
                    <input
                      value={row.code}
                      onChange={(event) => patch(row.key, { code: event.target.value })}
                      placeholder="如 600519"
                      className="h-9 w-[92px] rounded-input border border-hairline px-2.5 text-sm tnum outline-none focus:border-primary"
                    />
                  </td>
                  <td className="px-2.5 py-2">
                    <input
                      value={row.name}
                      onChange={(event) => patch(row.key, { name: event.target.value })}
                      placeholder="可选"
                      className="h-9 w-[110px] rounded-input border border-hairline px-2.5 text-sm outline-none focus:border-primary"
                    />
                  </td>
                  <td className="px-2.5 py-2">
                    <div className="w-[88px]">
                      <Select
                        value={row.side}
                        onChange={(event) => patch(row.key, { side: event.target.value as '买入' | '卖出' })}
                        options={[
                          { value: '买入', label: '买入' },
                          { value: '卖出', label: '卖出' },
                        ]}
                      />
                    </div>
                  </td>
                  <td className="px-2.5 py-2">
                    <input
                      value={row.price}
                      onChange={(event) => patch(row.key, { price: event.target.value })}
                      placeholder="如 4.000"
                      className="h-9 w-[88px] rounded-input border border-hairline px-2.5 text-sm tnum outline-none focus:border-primary"
                    />
                  </td>
                  <td className="px-2.5 py-2">
                    <input
                      value={row.quantity}
                      onChange={(event) => patch(row.key, { quantity: event.target.value })}
                      placeholder="如 100"
                      className="h-9 w-[88px] rounded-input border border-hairline px-2.5 text-sm tnum outline-none focus:border-primary"
                    />
                  </td>
                  <td className="px-2.5 py-2">
                    <input
                      value={row.fee}
                      onChange={(event) => patch(row.key, { fee: event.target.value })}
                      className="h-9 w-[76px] rounded-input border border-hairline px-2.5 text-sm tnum outline-none focus:border-primary"
                    />
                  </td>
                  <td className="px-2.5 py-2">
                    <input
                      value={row.note}
                      onChange={(event) => patch(row.key, { note: event.target.value })}
                      placeholder="可选"
                      className="h-9 w-[140px] rounded-input border border-hairline px-2.5 text-sm outline-none focus:border-primary"
                    />
                  </td>
                  <td className="px-2.5 py-2 text-right">
                    <button
                      type="button"
                      onClick={() => setRows((prev) => (prev.length > 1 ? prev.filter((item) => item.key !== row.key) : prev))}
                      className="text-ink-3 hover:text-danger transition-colors duration-150"
                      aria-label="删除该行"
                    >
                      <IconTrash size={15} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="flex items-center justify-between gap-4 px-5 py-4 border-t border-hairline bg-canvas">
          <span className="text-label text-ink-2 tnum">
            有效 {validRows.length} / {rows.length} 行 · 合计金额 {fmtNum(totalAmount)}
          </span>
          <Button variant="primary" onClick={submit} disabled={busy}>
            {busy ? '提交中…' : '提交批量记账'}
          </Button>
        </div>
      </Card>

      {error ? <Notice tone="error">{error}</Notice> : null}
      {result ? (
        <div className={classNames('rounded-input border px-3 py-2 text-sm', toneOf(1) === 'up' ? 'bg-down-soft border-down-line text-down' : '')}>
          <Notice tone="ok">{result}</Notice>
        </div>
      ) : null}

      <Card>
        <CardHeader title="批量同步持仓" subtitle="按券商导出对账，只改数量与成本，不动现金" />
        <div className="grid grid-cols-2 gap-4">
          <ImportBlock
            label="同步持仓"
            hint="CSV / Excel · 覆盖数量与成本，不动现金与流水"
            kind="positions"
            onDone={(message) => {
              setNotice({ tone: 'ok', message })
              onDone()
            }}
            onError={(message) => setNotice({ tone: 'error', message })}
          />
          <ImportBlock
            label="导入交易流水"
            hint="CSV / Excel · 只追加，重复记录自动跳过"
            kind="trades"
            onDone={(message) => {
              setNotice({ tone: 'ok', message })
              onDone()
            }}
            onError={(message) => setNotice({ tone: 'error', message })}
          />
        </div>
        <p className="text-[11px] text-ink-3 mt-3">
          导入前自动备份到 <span className="font-mono text-ink">data/backups/</span>，可随时在「设置 → 数据管理」恢复。
        </p>
        {notice ? (
          <div className="mt-3">
            <Notice tone={notice.tone === 'ok' ? 'ok' : 'error'}>{notice.message}</Notice>
          </div>
        ) : null}
      </Card>
    </div>
  )
}

/** 单文件导入：选文件即上传，成功后回调父级刷新账本。 */
function ImportBlock({
  label,
  hint,
  kind,
  onDone,
  onError,
}: {
  readonly label: string
  readonly hint: string
  readonly kind: 'positions' | 'trades'
  readonly onDone: (message: string) => void
  readonly onError: (message: string) => void
}) {
  const [busy, setBusy] = useState(false)

  const upload = async (file: File | null) => {
    if (!file || busy) return
    setBusy(true)
    try {
      const body = new FormData()
      body.append('file', file)
      const response = await fetch(`/api/settings/import/${kind}`, { method: 'POST', body })
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}))
        throw new Error((payload as { detail?: string }).detail || `导入失败（HTTP ${response.status}）`)
      }
      const result = (await response.json()) as { imported?: number; added?: number; issues?: string[] }
      const extra = Array.isArray(result.issues) && result.issues.length ? `，${result.issues.length} 行有问题` : ''
      const suffix = kind === 'trades' && result.added !== undefined ? `（新增 ${result.added} 条）` : ''
      onDone(`${label}成功：导入 ${result.imported ?? 0} 行${suffix}${extra}`)
    } catch (error) {
      onError(error instanceof Error ? error.message : '导入失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="rounded-[8px] border border-dashed border-hairline-strong bg-subtle px-4 py-3">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="text-sm font-medium text-ink">{label}</div>
          <div className="text-[11px] text-ink-3 mt-0.5">{hint}</div>
        </div>
        <label className="px-3 py-1.5 rounded-input border border-hairline bg-card text-sm text-ink cursor-pointer hover:bg-subtle nowrap">
          {busy ? '导入中…' : '选择文件'}
          <input
            type="file"
            accept=".csv,.xlsx,.xls,.txt"
            className="hidden"
            disabled={busy}
            onChange={(event) => {
              void upload(event.target.files?.[0] ?? null)
              event.target.value = ''
            }}
          />
        </label>
      </div>
    </div>
  )
}
