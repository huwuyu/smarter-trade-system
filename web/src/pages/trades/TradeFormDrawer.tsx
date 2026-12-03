/** 单笔记账抽屉：买入/卖出，写流水并更新持仓、成本、可用与现金。 */
import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { Drawer } from '@/components/Drawer'
import { Field, Input, Select } from '@/components/Field'
import { Button, Notice } from '@/components/ui'
import type { SearchItem } from '@/types/api'

export interface TradeFormDrawerProps {
  readonly onClose: () => void
  readonly onSaved: () => void
  readonly defaultCode?: string
  readonly defaultSide?: '买入' | '卖出'
}

export default function TradeFormDrawer({ onClose, onSaved, defaultCode = '', defaultSide = '买入' }: TradeFormDrawerProps) {
  const [code, setCode] = useState(defaultCode)
  const [name, setName] = useState('')
  const [side, setSide] = useState<'买入' | '卖出'>(defaultSide)
  const [price, setPrice] = useState('')
  const [quantity, setQuantity] = useState('')
  const [date, setDate] = useState(new Date().toISOString().slice(0, 10))
  const [time, setTime] = useState('')
  const [fee, setFee] = useState('0')
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [suggestions, setSuggestions] = useState<SearchItem[]>([])

  useEffect(() => {
    if (!code.trim() || name) return
    let cancelled = false
    const timer = window.setTimeout(() => {
      api
        .search(code.trim())
        .then((res) => {
          if (!cancelled) setSuggestions(res.items.slice(0, 5))
        })
        .catch(() => undefined)
    }, 220)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [code, name])

  const amount = Number(price) * Number(quantity)

  const submit = async () => {
    if (!/^\d{6}$/.test(code.trim())) {
      setError('股票代码必须是 6 位数字')
      return
    }
    if (!(Number(price) > 0)) {
      setError('成交价格必须大于 0')
      return
    }
    if (!(Number(quantity) > 0)) {
      setError('成交数量必须大于 0')
      return
    }
    setSaving(true)
    setError(null)
    try {
      await api.recordTrade({
        code: code.trim(),
        side,
        price: Number(price),
        quantity: Number(quantity),
        name,
        date,
        time: time || null,
        fee: Number(fee) || 0,
        note,
      })
      onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Drawer
      title="记一笔交易"
      subtitle="买入自动重算加权成本并减少现金；卖出计算已实现盈亏"
      onClose={onClose}
      footer={
        <div className="flex items-center justify-between">
          <span className="text-label text-ink-2 tnum">
            金额 {Number.isFinite(amount) && amount > 0 ? amount.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—'}
          </span>
          <div className="flex gap-2">
            <Button variant="ghost" onClick={onClose}>取消</Button>
            <Button variant="primary" onClick={submit} disabled={saving}>
              {saving ? '提交中…' : '提交'}
            </Button>
          </div>
        </div>
      }
    >
      <div className="space-y-4">
        {error ? <Notice tone="error">{error}</Notice> : null}
        <Field label="代码" hint="6 位 A 股 / ETF 代码">
          <Input
            value={code}
            onChange={(event) => {
              setCode(event.target.value)
              setName('')
            }}
            placeholder="如 600519"
            inputMode="numeric"
          />
        </Field>
        {suggestions.length > 0 && !name ? (
          <div className="flex flex-wrap gap-1.5">
            {suggestions.map((item) => (
              <button
                key={item.code}
                type="button"
                onClick={() => {
                  setCode(item.code)
                  setName(item.label.replace(item.code, '').trim() || item.label)
                  setSuggestions([])
                }}
                className="text-label px-2 py-1 rounded-chip border border-hairline text-ink-2 hover:border-primary hover:text-primary transition-colors duration-150"
              >
                {item.label}
              </button>
            ))}
          </div>
        ) : null}
        <Field label="名称" hint="留空则按代码自动补全">
          <Input value={name} onChange={(event) => setName(event.target.value)} placeholder="贵州茅台" />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="方向">
            <Select
              value={side}
              onChange={(event) => setSide(event.target.value as '买入' | '卖出')}
              options={[
                { value: '买入', label: '买入' },
                { value: '卖出', label: '卖出' },
              ]}
            />
          </Field>
          <Field label="日期">
            <Input type="date" value={date} onChange={(event) => setDate(event.target.value)} />
          </Field>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="成交价">
            <Input value={price} onChange={(event) => setPrice(event.target.value)} inputMode="decimal" placeholder="如 4.000" />
          </Field>
          <Field label="数量">
            <Input value={quantity} onChange={(event) => setQuantity(event.target.value)} inputMode="numeric" placeholder="如 100" />
          </Field>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="时间" hint="可选，用于分时图 B/S 标记">
            <Input type="time" value={time} onChange={(event) => setTime(event.target.value)} />
          </Field>
          <Field label="手续费">
            <Input value={fee} onChange={(event) => setFee(event.target.value)} inputMode="decimal" placeholder="0.00" />
          </Field>
        </div>
        <Field label="备注">
          <Input value={note} onChange={(event) => setNote(event.target.value)} placeholder="可选" />
        </Field>
      </div>
    </Drawer>
  )
}
