/**
 * 市场温度条（RQ-01）：涨跌家数 · 涨跌停 · 两市成交额 · 北向 · 主力，同一行。
 *
 * 形态（D-05 结论）：全部竖分隔线，不使用内框。数字 .tnum 右对齐。
 * 降级：单项 unavailable/empty 显示「—」，悬浮 title 说明原因；整行不换行、不塌陷。
 */
import type { ReactNode } from 'react'
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, Skeleton } from '@/components/ui'
import { isNum, toneOf } from '@/lib/format'
import type { TemperatureResponse, ViewItem } from '@/types/api'

export interface MarketTemperatureProps {
  readonly nonce: number
}

/** 空值统一用「—」，原因放进 title，避免整行出现空白或报错。 */
function cellReason<T>(item: ViewItem<T> | undefined): string {
  if (!item) return '数据未返回'
  if (item.status === 'ok') return ''
  return item.reason || (item.status === 'empty' ? '无数据' : '数据暂不可用')
}

function Cell({
  label,
  unit,
  item,
  children,
}: {
  readonly label: string
  readonly unit?: string
  readonly item: ViewItem<unknown> | undefined
  readonly children: ReactNode
}) {
  const reason = cellReason(item)
  return (
    <div
      className="flex-1 min-w-0 px-4 first:pl-0 last:pr-0 flex flex-col gap-1.5 border-l border-hairline first:border-l-0"
      title={reason || undefined}
    >
      <span className="text-micro text-ink-3 nowrap">
        {label}
        {unit ? <span className="ml-1 text-ink-3/80">({unit})</span> : null}
      </span>
      <span className="text-label tnum text-right nowrap leading-none">{children}</span>
    </div>
  )
}

const DASH = <span className="text-ink-3">—</span>

function signedTone(value: number | null | undefined) {
  const tone = toneOf(value ?? null)
  return tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : 'text-ink'
}

export function TemperatureStrip({ data }: { readonly data: TemperatureResponse }) {
  const { items } = data
  const ad = items.advance_decline
  const lim = items.limit
  const to = items.turnover
  const nb = items.northbound
  const mn = items.main_net

  return (
    <div className="flex items-stretch overflow-hidden">
      <Cell label="涨 / 跌家数" unit="家" item={ad}>
        {ad.status === 'ok' && ad.value ? (
          <>
            <span className="text-up">{ad.value.up}</span>
            <span className="text-ink-3 mx-1">/</span>
            <span className="text-down">{ad.value.down}</span>
          </>
        ) : DASH}
      </Cell>
      <Cell label="涨停 / 跌停" unit="家" item={lim}>
        {lim.status === 'ok' && lim.value ? (
          <>
            <span className="text-up">{lim.value.limit_up}</span>
            <span className="text-ink-3 mx-1">/</span>
            <span className="text-down">{lim.value.limit_down}</span>
          </>
        ) : DASH}
      </Cell>
      <Cell label="两市成交额" unit="亿元" item={to}>
        {to.status === 'ok' && isNum(to.value) ? (
          <span className="text-ink">{to.value.toLocaleString('zh-CN', { maximumFractionDigits: 0 })}</span>
        ) : DASH}
      </Cell>
      <Cell label="北向净流入" unit="亿元" item={nb}>
        {nb.status === 'ok' && isNum(nb.value) ? (
          <span className={signedTone(nb.value)}>
            {nb.value > 0 ? '+' : ''}
            {nb.value.toFixed(2)}
          </span>
        ) : DASH}
      </Cell>
      <Cell label="主力净流入" unit="亿元" item={mn}>
        {mn.status === 'ok' && isNum(mn.value) ? (
          <span className={signedTone(mn.value)}>
            {mn.value > 0 ? '+' : ''}
            {mn.value.toFixed(2)}
          </span>
        ) : DASH}
      </Cell>
    </div>
  )
}

export default function MarketTemperature({ nonce }: MarketTemperatureProps) {
  const temp = useAsync(() => api.temperature(), [nonce])

  if (temp.loading && !temp.data) {
    return <Skeleton className="h-[64px]" />
  }
  if (temp.error || !temp.data) {
    return (
      <Card>
        <CardHeader title="市场温度" subtitle={`读取失败：${temp.error ?? '无数据'}`} />
      </Card>
    )
  }

  return (
    <Card padded={false}>
      <div className="px-5 py-4">
        <div className="flex items-baseline justify-between gap-3 mb-3">
          <span className="text-label text-ink-2 nowrap">市场温度</span>
          <span className="text-micro text-ink-3 nowrap">
            {temp.data.as_of || '—'} · 来源 {temp.data.source || '—'}
          </span>
        </div>
        <TemperatureStrip data={temp.data} />
      </div>
    </Card>
  )
}
