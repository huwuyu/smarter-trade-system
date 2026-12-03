/** 格式化：数字一律两位小数、正负号、千分位；红涨绿跌由 `tone` 决定。 */
import type { Nullable } from '@/types/api'

const EMPTY = '—'

export function isNum(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

export function fmtNum(value: Nullable<number> | undefined, digits = 2): string {
  if (!isNum(value)) return EMPTY
  return value.toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

export function fmtMoney(value: Nullable<number> | undefined, digits = 2): string {
  if (!isNum(value)) return EMPTY
  return `¥${fmtNum(value, digits)}`
}

/** 成交额 / 成交量的紧凑写法：≥1 亿用「亿」，≥1 万用「万」，其余取整。 */
export function fmtAmount(value: Nullable<number> | undefined): string {
  if (!isNum(value)) return EMPTY
  const abs = Math.abs(value)
  if (abs >= 1e8) return `${(value / 1e8).toFixed(2)}亿`
  if (abs >= 1e4) return `${(value / 1e4).toFixed(1)}万`
  return value.toFixed(0)
}

export function fmtSigned(value: Nullable<number> | undefined, digits = 2): string {
  if (!isNum(value)) return EMPTY
  const sign = value > 0 ? '+' : ''
  return `${sign}${fmtNum(value, digits)}`
}

export function fmtPct(value: Nullable<number> | undefined, digits = 2): string {
  if (!isNum(value)) return EMPTY
  const sign = value > 0 ? '+' : ''
  return `${sign}${fmtNum(value, digits)}%`
}

/**
 * 不带正负号的百分比：胜率、仓位、集中度这类「比例」不该出现 "+"。
 * 涨跌幅、收益率这类「有方向的数字」仍用 fmtPct。
 */
export function fmtPctPlain(value: Nullable<number> | undefined, digits = 2): string {
  if (!isNum(value)) return EMPTY
  return `${fmtNum(value, digits)}%`
}

export function fmtQty(value: Nullable<number> | undefined): string {
  if (!isNum(value)) return EMPTY
  return value.toLocaleString('zh-CN', { maximumFractionDigits: 0 })
}

/** A 股口径：涨/盈 = up（红），跌/亏 = down（绿），0 = flat。 */
export type Tone = 'up' | 'down' | 'flat'

export function toneOf(value: Nullable<number> | undefined): Tone {
  if (!isNum(value) || value === 0) return 'flat'
  return value > 0 ? 'up' : 'down'
}

export const toneText: Record<Tone, string> = {
  up: 'text-up',
  down: 'text-down',
  flat: 'text-ink-2',
}

/** 金额缩字号：金额不能折行，放不下时按容器实测二分收缩（DESIGN.md 金额规则）。 */
export function fitFontSize(element: HTMLElement, max = 22, min = 11): void {
  const parentWidth = element.parentElement?.clientWidth ?? 0
  if (!parentWidth) return
  let size = max
  element.style.fontSize = `${size}px`
  // 用临时探针量真实文本宽度，避免 block + max-width 下 scrollWidth 的假阴性
  const probe = document.createElement('span')
  probe.style.cssText = `position:absolute;visibility:hidden;white-space:nowrap;font:${getComputedStyle(element).font}`
  probe.textContent = element.textContent ?? ''
  element.parentElement?.appendChild(probe)
  try {
    while (size > min && probe.getBoundingClientRect().width > parentWidth) {
      size -= 0.5
      probe.style.fontSize = `${size}px`
    }
    element.style.fontSize = `${size}px`
  } finally {
    probe.remove()
  }
}

export function classNames(...values: (string | false | null | undefined)[]): string {
  return values.filter(Boolean).join(' ')
}
