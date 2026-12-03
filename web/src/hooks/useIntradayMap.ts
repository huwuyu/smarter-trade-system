/**
 * 批量取分时序列，供自选「迷你图」与持仓「图表」画真实走势。
 *
 * 为什么要单独一层：行内的走势图不能拿「昨收 + 现价」两个点充数 —— 两点连线
 * 只能是直线。这里按 code 拉 `/stocks/{code}/intraday`，带 60s 模块级缓存
 * 与并发上限 3，避免一次打开页面就打爆上游行情接口。
 */
import { useEffect, useState } from 'react'
import { api } from '@/lib/api'

const TTL = 60_000
const CONCURRENCY = 3

const cache = new Map<string, { at: number; prices: number[] }>()

export function useIntradayMap(codes: string[], enabled = true): Record<string, number[]> {
  const [series, setSeries] = useState<Record<string, number[]>>({})
  const key = codes.join(',')

  useEffect(() => {
    if (!enabled || !key) return
    const list = key.split(',').filter(Boolean)
    if (!list.length) return

    let cancelled = false
    const ready: Record<string, number[]> = {}
    list.forEach((code) => {
      const hit = cache.get(code)
      if (hit && Date.now() - hit.at < TTL) ready[code] = hit.prices
    })
    if (Object.keys(ready).length) setSeries(ready)

    const pending = list.filter((code) => !ready[code])
    let cursor = 0

    const worker = async () => {
      while (!cancelled && cursor < pending.length) {
        const code = pending[cursor]
        cursor += 1
        try {
          const payload = await api.intraday(code)
          const prices = (payload.rows ?? [])
            .map((row) => row.价格)
            .filter((value): value is number => typeof value === 'number' && Number.isFinite(value))
          cache.set(code, { at: Date.now(), prices })
          if (!cancelled) setSeries((prev) => ({ ...prev, [code]: prices }))
        } catch {
          // 单只失败不影响其它行，行内会自然回退到「—」
        }
      }
    }

    void Promise.all(Array.from({ length: CONCURRENCY }, () => worker()))

    return () => {
      cancelled = true
    }
  }, [key, enabled])

  return series
}
