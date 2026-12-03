/**
 * 周期聚合：日线 → 周K / 月K。
 *
 * 后端只产出日线，周/月由前端聚合；聚合后 MA 与 MACD 必须按新周期重算，
 * 直接沿用日线值会画出与价格完全错位的均线。
 */
import type { Bar } from '@/types/api'

function ema(values: number[], period: number): number[] {
  const k = 2 / (period + 1)
  const out: number[] = []
  let prev = values[0] ?? 0
  values.forEach((value, index) => {
    prev = index === 0 ? value : value * k + prev * (1 - k)
    out.push(prev)
  })
  return out
}

/** 以周一为起点算周键，避免时区把周日算进下一周。 */
function weekKey(day: string): string {
  const [year, month, date] = day.split('-').map(Number)
  if (!year || !month || !date) return day
  const utc = Date.UTC(year, month - 1, date)
  const offset = (new Date(utc).getUTCDay() + 6) % 7
  return new Date(utc - offset * 86400000).toISOString().slice(0, 10)
}

function rollingMean(values: number[], window: number): (number | null)[] {
  return values.map((_, index) => {
    if (index + 1 < window) return null
    const slice = values.slice(index + 1 - window, index + 1)
    return slice.reduce((sum, value) => sum + value, 0) / window
  })
}

export function resampleBars(bars: Bar[], unit: 'week' | 'month'): Bar[] {
  if (!bars.length) return []
  const groups = new Map<string, Bar[]>()
  bars.forEach((bar) => {
    const key = unit === 'month' ? String(bar.日期).slice(0, 7) : weekKey(String(bar.日期))
    const bucket = groups.get(key)
    if (bucket) bucket.push(bar)
    else groups.set(key, [bar])
  })

  const merged = [...groups.values()].map((group) => {
    const first = group[0]
    const last = group[group.length - 1]
    return {
      ...last,
      日期: last.日期,
      开盘: first.开盘,
      收盘: last.收盘,
      最高: Math.max(...group.map((bar) => bar.最高)),
      最低: Math.min(...group.map((bar) => bar.最低)),
      成交量: group.reduce((sum, bar) => sum + (bar.成交量 || 0), 0),
      成交额: group.reduce((sum, bar) => sum + (bar.成交额 || 0), 0),
    } as Bar
  })

  const closes = merged.map((bar) => bar.收盘)
  const ma5 = rollingMean(closes, 5)
  const ma20 = rollingMean(closes, 20)
  const dif = ema(closes, 12).map((value, index) => value - ema(closes, 26)[index])
  const dea = ema(dif, 9)
  const macd = dif.map((value, index) => 2 * (value - dea[index]))

  return merged.map((bar, index) => ({
    ...bar,
    涨跌幅: index === 0 ? 0 : ((bar.收盘 / merged[index - 1].收盘) - 1) * 100,
    MA5: ma5[index],
    MA20: ma20[index],
    DIF: dif[index],
    DEA: dea[index],
    MACD: macd[index],
  }))
}
