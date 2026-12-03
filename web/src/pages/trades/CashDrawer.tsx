/** 现金抽屉：把可用现金校准到实际余额，写 cash_log 审计记录。 */
import { useState } from 'react'
import { api } from '@/lib/api'
import { Drawer } from '@/components/Drawer'
import { Field, Input } from '@/components/Field'
import { Button, Notice } from '@/components/ui'
import { fmtMoney } from '@/lib/format'

export interface CashDrawerProps {
  readonly balance: number | null
  readonly onClose: () => void
  readonly onSaved: () => void
}

export default function CashDrawer({ balance, onClose, onSaved }: CashDrawerProps) {
  const [amount, setAmount] = useState(balance === null ? '' : String(balance))
  const [reason, setReason] = useState('对账')
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const submit = async () => {
    const value = Number(amount)
    if (!Number.isFinite(value)) {
      setError('请输入数字')
      return
    }
    setSaving(true)
    setError(null)
    try {
      await api.setCash(value, reason, note)
      onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Drawer
      title="设置现金"
      subtitle={`当前可用现金 ${fmtMoney(balance)}`}
      onClose={onClose}
      footer={
        <div className="flex items-center justify-between">
          <span className="text-label text-ink-3">现金只改余额，不动持仓与成本</span>
          <div className="flex gap-2">
            <Button variant="ghost" onClick={onClose}>取消</Button>
            <Button variant="primary" onClick={submit} disabled={saving}>
              {saving ? '保存中…' : '保存'}
            </Button>
          </div>
        </div>
      }
    >
      <div className="space-y-4">
        {error ? <Notice tone="error">{error}</Notice> : null}
        <Field label="可用现金" hint="按券商/银行实际余额填写，保存后写入现金调整记录">
          <Input value={amount} onChange={(event) => setAmount(event.target.value)} inputMode="decimal" placeholder="0.00" />
        </Field>
        <Field label="原因">
          <Input value={reason} onChange={(event) => setReason(event.target.value)} placeholder="对账" />
        </Field>
        <Field label="备注">
          <Input value={note} onChange={(event) => setNote(event.target.value)} placeholder="可选" />
        </Field>
      </div>
    </Drawer>
  )
}
