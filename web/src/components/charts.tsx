/**
 * 图表：纯 SVG 手绘，不引图表库。
 *
 * 理由：DESIGN.md 对线宽、颜色、网格、标注都有硬约束（1px 发丝线、无边框轴、
 * 唯一允许的渐变只用于面积填充），图表库要覆盖这些默认样式反而更费代码；
 * 手绘能保证每个 token 都落在设计稿上。
 *
 * 版式对齐 Stitch 工程「STS 墨色终端 · 部件重构」的图表稿：
 * K 线三窗格（K + 成交量 + MACD）、分时含均价线与成交量副图、
 * 权益曲线带金额与日期刻度。所有图按容器实测宽度渲染，
 * 不再用 preserveAspectRatio="none" 拉伸 —— 那会把轴标签压扁。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import type { Bar, EquityPoint, IntradayFlowRow, IntradayRow } from '@/types/api'
import { isNum } from '@/lib/format'

// 图表颜色一律取 CSS 变量：切主题时 SVG 跟着换色，不用重绘逻辑。
const C = {
  grid: 'rgb(var(--grid))',
  axis: 'rgb(var(--axis))',
  up: 'rgb(var(--up))',
  down: 'rgb(var(--down))',
  line: 'rgb(var(--chart-line))',
  area: 'rgb(var(--chart-area))',
  ma5: 'rgb(var(--ma5))',
  ma20: 'rgb(var(--ma20))',
  vwap: 'rgb(var(--ma5))',
  upSoft: 'rgb(var(--up-soft))',
  downSoft: 'rgb(var(--down-soft))',
  hairline: 'rgb(var(--hairline))',
  hairlineStrong: 'rgb(var(--hairline-strong))',
  muted: 'rgb(var(--ink-3))',
  surface: 'rgb(var(--card))',
}

const MONO = 'JetBrains Mono, ui-monospace, monospace'

/** 量出容器真实宽度：SVG 用像素坐标绘制，文字才不会被非等比缩放拉扁。 */
function useWidth() {
  const ref = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  useEffect(() => {
    const element = ref.current
    if (!element) return
    const read = () => setWidth(element.clientWidth)
    read()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(read)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  return { ref, width }
}

function fmtPrice(value: number): string {
  if (!isNum(value)) return '—'
  if (Math.abs(value) >= 10) return value.toFixed(2)
  return value.toFixed(3)
}

function fmtAxisPct(value: number): string {
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
}

/** 时间戳取 HH:MM（接口给的是 `2026-12-02 09:30:00`）。 */
function clock(value: string): string {
  const match = /(\d{1,2}):(\d{2})/.exec(value || '')
  return match ? `${match[1].padStart(2, '0')}:${match[2]}` : ''
}

/** TD9：连续 9 根收盘价高于/低于 4 日前收盘价的点。 */
function td9(values: number[]): { sell: number[]; buy: number[] } {
  const sell: number[] = []
  const buy: number[] = []
  let up = 0
  let down = 0
  for (let i = 4; i < values.length; i += 1) {
    if (values[i] > values[i - 4]) {
      up += 1
      down = 0
    } else if (values[i] < values[i - 4]) {
      down += 1
      up = 0
    } else {
      up = 0
      down = 0
    }
    if (up === 9) sell.push(i)
    if (down === 9) buy.push(i)
  }
  return { sell, buy }
}

/**
 * 九转序列（K 线用）：逐根记录 1..9 的连续计数。
 * 上涨序列画在 K 线上方、下跌序列画在下方；第 9 根是信号，1-8 只是过程。
 */
function tdSequence(values: number[]): { up: (number | null)[]; down: (number | null)[] } {
  const up: (number | null)[] = new Array(values.length).fill(null)
  const down: (number | null)[] = new Array(values.length).fill(null)
  let a = 0
  let b = 0
  let aStart = 0
  let bStart = 0
  for (let i = 4; i < values.length; i += 1) {
    if (values[i] > values[i - 4]) {
      if (a === 0) aStart = i
      a += 1
      b = 0
    } else if (values[i] < values[i - 4]) {
      if (b === 0) bStart = i
      b += 1
      a = 0
    } else {
      a = 0
      b = 0
    }
    // 只有走满 9 根的序列才回填 1..9；中途断掉的不显示，避免满屏 1、2、3
    if (a === 9) {
      for (let k = 0; k < 9; k += 1) up[aStart + k] = k + 1
    }
    if (b === 9) {
      for (let k = 0; k < 9; k += 1) down[bStart + k] = k + 1
    }
  }
  return { up, down }
}

function Empty({ height, text }: { readonly height: number; readonly text: string }) {
  return (
    <div className="w-full flex items-center justify-center text-label text-ink-3" style={{ height }}>
      {text}
    </div>
  )
}

// ---------------------------------------------------------------------------
// K 线：K + 成交量 + MACD 三窗格
// ---------------------------------------------------------------------------
export interface CandleChartProps {
  readonly bars: Bar[]
  readonly height?: number
  readonly showVolume?: boolean
  /** 横轴日期格式：day=MM-DD；ym=YYYY-MM（周/月线跨年后 MM-DD 会有歧义）。 */
  readonly dateFormat?: 'day' | 'ym'
  /** 是否标注九转（TD9）。 */
  readonly showTD9?: boolean
}

export function CandleChart({ bars, height = 340, showVolume = true, dateFormat = 'day', showTD9 = true }: CandleChartProps) {
  const { ref, width } = useWidth()
  const total = bars.length
  // 缩放：span = 可见根数，end = 右端（不含）。滚轮缩放、拖拽平移、双击复位。
  const [zoom, setZoom] = useState({ span: Math.min(90, total || 90), end: total })
  const [drag, setDrag] = useState<{ x: number; end: number } | null>(null)

  useEffect(() => {
    setZoom({ span: Math.min(90, total), end: total })
  }, [total])

  const start = Math.max(0, zoom.end - zoom.span)
  const view = useMemo(() => bars.slice(start, zoom.end), [bars, start, zoom.end])

  const hasMacd = useMemo(() => view.some((bar) => isNum(bar.DIF) || isNum(bar.MACD)), [view])

  // wheel 必须用非被动监听，否则 preventDefault 无效、整页跟着滚
  useEffect(() => {
    const element = ref.current
    if (!element || total <= 1) return
    const AXIS_W = 52
    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      const rect = element.getBoundingClientRect()
      const plot = Math.max(160, rect.width - AXIS_W)
      // 以鼠标所在位置为锚点：缩放前后，光标下的那根 K 线保持不动
      const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / plot))
      const factor = event.deltaY > 0 ? 1.18 : 0.85
      setZoom((prev) => {
        const nextSpan = Math.max(12, Math.min(total, Math.round(prev.span * factor)))
        if (nextSpan === prev.span) return prev
        const prevStart = Math.max(0, prev.end - prev.span)
        const anchor = prevStart + ratio * Math.max(0, prev.span - 1)
        const rawStart = Math.round(anchor - ratio * Math.max(0, nextSpan - 1))
        const nextStart = Math.min(Math.max(0, rawStart), Math.max(0, total - nextSpan))
        return { span: nextSpan, end: nextStart + nextSpan }
      })
    }
    element.addEventListener('wheel', onWheel, { passive: false })
    return () => element.removeEventListener('wheel', onWheel)
  }, [ref, total])

  if (!view.length) {
    return (
      <div ref={ref} className="w-full">
        <Empty height={height} text="暂无 K 线数据" />
      </div>
    )
  }

  const highs = view.map((bar) => bar.最高)
  const lows = view.map((bar) => bar.最低)
  // 轴宽按刻度字符数算：期货价格 8–9 位（112330.00）在固定 52px 里会溢出画布。
  const axisChars = Math.max(7, fmtPrice(Math.max(...highs.map(Math.abs))).length)
  const axisW = Math.max(52, axisChars * 6 + 10)
  const padTop = 22
  const axisH = 18
  const gap = 12
  const plotW = Math.max(160, width - axisW)
  const volH = showVolume ? Math.max(26, Math.round(height * 0.12)) : 0
  const macdH = hasMacd ? Math.max(34, Math.round(height * 0.16)) : 0
  const priceH = Math.max(90, height - padTop - volH - macdH - axisH - gap * (hasMacd ? 2 : 1))
  const max = Math.max(...highs)
  const min = Math.min(...lows)
  const span = max - min || 1
  const step = plotW / view.length
  const bodyW = Math.max(2, Math.min(9, step * 0.58))

  const y = (value: number) => padTop + ((max - value) / span) * priceH
  const volTop = padTop + priceH + gap
  const macdTop = volTop + volH + gap
  const maxVol = Math.max(...view.map((bar) => bar.成交量 || 0), 1)

  const line = (key: 'MA5' | 'MA20') =>
    view
      .map((bar, index) => (isNum(bar[key]) ? `${index * step + step / 2},${y(bar[key] as number)}` : null))
      .filter(Boolean)
      .join(' ')

  const priceTicks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => max - span * ratio)
  const dateTicks = [0, 0.25, 0.5, 0.75, 1]
    .map((ratio) => Math.min(view.length - 1, Math.round(ratio * (view.length - 1))))
    .filter((index, position, all) => all.indexOf(index) === position)

  // 九转（TD9）是 K 线指标：按本周期收盘价计，日线/周K/月K 各自独立计数。
  const sequence = showTD9 ? tdSequence(view.map((bar) => bar.收盘)) : { up: [], down: [] }

  const macdValues = view.map((bar) => (isNum(bar.MACD) ? (bar.MACD as number) : 0))
  const macdAbs = Math.max(...macdValues.map((value) => Math.abs(value)), 1e-6)
  const macdMid = macdTop + macdH / 2
  const macdY = (value: number) => macdMid - (value / macdAbs) * (macdH / 2 - 2)
  const maLine = (key: 'DIF' | 'DEA') =>
    view
      .map((bar, index) => (isNum(bar[key]) ? `${index * step + step / 2},${macdY(bar[key] as number)}` : null))
      .filter(Boolean)
      .join(' ')

  const last = view[view.length - 1]

  return (
    <div ref={ref} className="w-full">
      {width > 0 ? (
        <svg
          width={width}
          height={height}
          role="img"
          aria-label="K 线图"
          style={{ cursor: drag ? 'grabbing' : 'grab' }}
          onPointerDown={(event) => setDrag({ x: event.clientX, end: zoom.end })}
          onPointerMove={(event) => {
            if (!drag) return
            const perBar = Math.max(1, plotW / Math.max(1, zoom.span))
            const shift = Math.round((event.clientX - drag.x) / perBar)
            const nextEnd = Math.max(zoom.span, Math.min(total, drag.end - shift))
            setZoom((prev) => ({ ...prev, end: nextEnd }))
          }}
          onPointerUp={() => setDrag(null)}
          onPointerLeave={() => setDrag(null)}
          onDoubleClick={() => setZoom({ span: Math.min(90, total), end: total })}
        >
          {/* 网格与右轴刻度 */}
          {priceTicks.map((value, index) => (
            <g key={`p-${index}`}>
              <line x1={0} x2={plotW} y1={y(value)} y2={y(value)} style={{ stroke: C.grid }} strokeWidth={1} />
              <text x={plotW + 6} y={y(value) + 3} fontSize={10} style={{ fill: C.axis }} fontFamily={MONO}>
                {fmtPrice(value)}
              </text>
            </g>
          ))}

          {/* MA 图例 */}
          <g fontFamily={MONO} fontSize={10}>
            <rect x={0} y={4} width={10} height={2} style={{ fill: C.ma5 }} />
            <text x={14} y={9} style={{ fill: C.ma5 }}>
              MA5 {isNum(last.MA5) ? fmtPrice(last.MA5 as number) : '—'}
            </text>
            <rect x={96} y={4} width={10} height={2} style={{ fill: C.ma20 }} />
            <text x={110} y={9} style={{ fill: C.ma20 }}>
              MA20 {isNum(last.MA20) ? fmtPrice(last.MA20 as number) : '—'}
            </text>
          </g>

          {/* K 线本体 */}
          {view.map((bar, index) => {
            const up = bar.收盘 >= bar.开盘
            const color = up ? C.up : C.down
            const x = index * step + step / 2
            const openY = y(bar.开盘)
            const closeY = y(bar.收盘)
            const top = Math.min(openY, closeY)
            return (
              <g key={bar.日期 ?? index}>
                <line x1={x} x2={x} y1={y(bar.最高)} y2={y(bar.最低)} style={{ stroke: color }} strokeWidth={1} />
                <rect x={x - bodyW / 2} y={top} width={bodyW} height={Math.max(1, Math.abs(closeY - openY))} style={{ fill: color }} />
              </g>
            )
          })}

          {/* 九转序列：1-8 是过程（裸数字），9 是信号（气泡 + 虚线牵引） */}
          {sequence.up.map((count, index) => {
            if (count === null) return null
            const cx = index * step + step / 2
            const anchor = y(view[index].最高)
            if (count < 9) {
              return (
                <text key={`td-u-${index}`} x={cx} y={Math.max(padTop + 8, anchor - 5)} fontSize={8} style={{ fill: C.up }} fontFamily={MONO} textAnchor="middle">
                  {count}
                </text>
              )
            }
            const boxY = Math.max(padTop + 2, anchor - 27)
            return (
              <g key={`td-u-${index}`}>
                <line x1={cx} x2={cx} y1={boxY + 13} y2={anchor - 2} style={{ stroke: C.down }} strokeWidth={1} strokeDasharray="2 2" opacity={0.75} />
                <circle cx={cx} cy={anchor} r={1.6} style={{ fill: C.down }} />
                <rect x={cx - 7} y={boxY} width={14} height={13} rx={3} style={{ fill: C.downSoft, stroke: C.down }} strokeWidth={1} />
                <text x={cx} y={boxY + 9.5} fontSize={8} style={{ fill: C.down }} fontFamily={MONO} textAnchor="middle">
                  9
                </text>
              </g>
            )
          })}
          {sequence.down.map((count, index) => {
            if (count === null) return null
            const cx = index * step + step / 2
            const anchor = y(view[index].最低)
            if (count < 9) {
              return (
                <text key={`td-d-${index}`} x={cx} y={anchor + 10} fontSize={8} style={{ fill: C.down }} fontFamily={MONO} textAnchor="middle">
                  {count}
                </text>
              )
            }
            const boxY = anchor + 14
            return (
              <g key={`td-d-${index}`}>
                <line x1={cx} x2={cx} y1={anchor + 2} y2={boxY} style={{ stroke: C.up }} strokeWidth={1} strokeDasharray="2 2" opacity={0.75} />
                <circle cx={cx} cy={anchor} r={1.6} style={{ fill: C.up }} />
                <rect x={cx - 7} y={boxY} width={14} height={13} rx={3} style={{ fill: C.upSoft, stroke: C.up }} strokeWidth={1} />
                <text x={cx} y={boxY + 9.5} fontSize={8} style={{ fill: C.up }} fontFamily={MONO} textAnchor="middle">
                  9
                </text>
              </g>
            )
          })}

          <polyline points={line('MA5')} fill="none" style={{ stroke: C.ma5 }} strokeWidth={1.2} />
          <polyline points={line('MA20')} fill="none" style={{ stroke: C.ma20 }} strokeWidth={1.2} />

          {/* 成交量窗格 */}
          {showVolume ? (
            <g>
              <line x1={0} x2={plotW} y1={volTop + volH} y2={volTop + volH} style={{ stroke: C.grid }} strokeWidth={1} />
              <text x={0} y={volTop + 9} fontSize={9} style={{ fill: C.axis, stroke: C.surface }} fontFamily={MONO} strokeWidth={2.5} paintOrder="stroke">
                成交量（手）
              </text>
              {view.map((bar, index) => {
                const up = bar.收盘 >= bar.开盘
                const h = ((bar.成交量 || 0) / maxVol) * (volH - 12)
                return (
                  <rect
                    key={`v-${bar.日期 ?? index}`}
                    x={index * step + step / 2 - bodyW / 2}
                    y={volTop + volH - h}
                    width={bodyW}
                    height={Math.max(1, h)}
                    style={{ fill: up ? C.up : C.down }}
                    opacity={0.55}
                  />
                )
              })}
            </g>
          ) : null}

          {/* MACD 窗格 */}
          {hasMacd ? (
            <g>
              <line x1={0} x2={plotW} y1={macdMid} y2={macdMid} style={{ stroke: C.grid }} strokeWidth={1} />
              <text x={0} y={macdTop - 3} fontSize={9} style={{ fill: C.axis, stroke: C.surface }} fontFamily={MONO} strokeWidth={2.5} paintOrder="stroke">
                MACD(12,26,9) DIF {isNum(last.DIF) ? (last.DIF as number).toFixed(2) : '—'} DEA{' '}
                {isNum(last.DEA) ? (last.DEA as number).toFixed(2) : '—'}
              </text>
              {view.map((bar, index) => {
                const value = isNum(bar.MACD) ? (bar.MACD as number) : 0
                const zero = macdY(0)
                const top = Math.min(zero, macdY(value))
                return (
                  <rect
                    key={`m-${bar.日期 ?? index}`}
                    x={index * step + step / 2 - Math.max(1, bodyW / 2 - 1)}
                    y={top}
                    width={Math.max(1.5, bodyW - 2)}
                    height={Math.max(1, Math.abs(macdY(value) - zero))}
                    style={{ fill: value >= 0 ? C.up : C.down }}
                    opacity={0.7}
                  />
                )
              })}
              <polyline points={maLine('DIF')} fill="none" style={{ stroke: C.line }} strokeWidth={1.2} />
              <polyline points={maLine('DEA')} fill="none" style={{ stroke: C.ma5 }} strokeWidth={1.2} />
            </g>
          ) : null}

          {/* 横轴日期 */}
          {dateTicks.map((index) => (
            <text
              key={`d-${index}`}
              x={Math.min(plotW, Math.max(0, index * step + step / 2))}
              y={height - 5}
              fontSize={10}
              style={{ fill: C.axis }}
              fontFamily={MONO}
              textAnchor={index === 0 ? 'start' : index === view.length - 1 ? 'end' : 'middle'}
            >
              {dateFormat === 'ym' ? (view[index].日期 || '').slice(0, 7) : (view[index].日期 || '').slice(5)}
            </text>
          ))}
        </svg>
      ) : (
        <div style={{ height }} />
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 分时：价格 + 均价 + 昨收 + 高/低 + TD9 + 成交量副图
// ---------------------------------------------------------------------------
export type IntradaySub = 'MACDFS' | '大单净量' | '分时量'

export interface IntradayChartProps {
  readonly rows: IntradayRow[]
  readonly prevClose?: number | null
  readonly height?: number
  /** 分时副图「大单净量」用；取不到资金流时为 null，副图显示不可用。 */
  readonly flow?: IntradayFlowRow[] | null
  /** day = 单日分时；five = 五日连续分时 */
  readonly mode?: 'day' | 'five'
  /** 副图集合；不传则用股票默认的三个。上游没有的能力不要留空格子。 */
  readonly subs?: IntradaySub[]
  /** 时间轴：fixed = 股票交易时段；auto = 按首末时刻等距（期货夜盘等非标准时段）。 */
  readonly timeAxis?: 'fixed' | 'auto'
}

const SUB_OPTIONS: IntradaySub[] = ['MACDFS', '大单净量', '分时量']
const SELECT_W = 86

/** 指数移动平均，算分时 MACDFS 用。 */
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

function fmtWan(value: number | null | undefined): string {
  if (!isNum(value)) return '--'
  const abs = Math.abs(value)
  if (abs >= 1e8) return `${(value / 1e8).toFixed(2)}亿`
  if (abs >= 1e4) return `${(value / 1e4).toFixed(1)}万`
  return value.toFixed(0)
}

/**
 * 取日期部分。上游时间格式不统一：股票是 `2026-12-04 09:30:00`，
 * 期货分时是裸 `21:00`。裸时刻没有日期概念，返回空串让所有行归到同一天，
 * 否则每行都被判成新的一天、整张图被当成五日模式渲染。
 */
const dayOf = (value: string) => {
  const head = String(value || '').slice(0, 10)
  return /^\d{4}-\d{2}-\d{2}$/.test(head) ? head : ''
}

/**
 * 分时：与日线图同一套版式（主图 + 三个副图 + 共享时间轴）。
 *
 * 轴标按同花顺口径只留三档：上界价 / 昨收 / 下界价，右侧对应 ±maxDev%。
 * maxDev 取「最大涨幅」与「最大跌幅」绝对值的较大者，所以涨得多的那天上界
 * 就是最高价、跌得多的那天下界就是最低价，标出来的价格与右边百分比严格对应。
 */
export function IntradayChart({
  rows,
  prevClose,
  height = 560,
  flow = null,
  mode = 'day',
  subs: subOptions = ['MACDFS', '大单净量', '分时量'],
  timeAxis = 'fixed',
}: IntradayChartProps) {
  const { ref, width } = useWidth()
  const view = useMemo(() => rows.filter((row) => isNum(row.价格)), [rows])
  const [subs, setSubs] = useState<IntradaySub[]>(subOptions)
  // 站内从国内合约切到外盘时组件不会卸载，副图集合要跟着 prop 走，否则数量对不上。
  const subKey = subOptions.join(',')
  useEffect(() => {
    setSubs(subKey.split(',') as IntradaySub[])
  }, [subKey])
  const subCount = Math.max(1, subs.length)

  const legendH = 20
  const axisH = 18
  const gap = 12
  const mainTop = legendH + 6
  // 副图少时不能让单个副图吃掉主图空间：封顶后把余量还给主图，总高不变。
  const subH = Math.min(120, Math.max(58, Math.round((height - mainTop - axisH - Math.round(height * 0.42) - gap * (subCount + 1)) / subCount)))
  const mainH = Math.max(150, height - mainTop - axisH - gap * (subCount + 1) - subH * subCount)
  const totalH = mainTop + mainH + gap + (subH + gap) * subCount + axisH

  // 轴宽按刻度字符数算：期货价格 8–9 位（94220.00）在固定 52px 里会被裁掉首位。
  const axisChars = useMemo(() => {
    const peak = view.reduce((m, row) => Math.max(m, Math.abs(row.价格)), 0)
    return Math.max(7, fmtPrice(peak).length)
  }, [view])
  const leftW = Math.max(52, axisChars * 6 + 10)
  const rightW = 58
  const plotW = Math.max(160, width - leftW - rightW)

  const dayStarts: number[] = []
  view.forEach((row, index) => {
    if (index === 0 || dayOf(row.时间) !== dayOf(view[index - 1].时间)) dayStarts.push(index)
  })
  const multi = mode === 'five' || dayStarts.length > 1

  const prices = view.length ? view.map((row) => row.价格) : [0]
  const base = prevClose ?? prices[0]
  const rawMax = Math.max(...prices)
  const rawMin = Math.min(...prices)
  // 单日：对称轴，上下界按「涨跌幅绝对值较大的一侧」取，等价于同花顺的 ±maxDev；
  // 五日：跨日涨跌幅没有统一基准，改用真实上下界，避免半个画布留白。
  const maxDev = Math.max(rawMax - base, base - rawMin, base * 0.004)
  const pad = (rawMax - rawMin) * 0.05 || rawMax * 0.004
  const topValue = multi ? rawMax + pad : base + maxDev
  const bottomValue = multi ? rawMin - pad : base - maxDev
  const span = topValue - bottomValue || 1
  const step = plotW / Math.max(1, view.length - 1)
  const x = (index: number) => leftW + index * step
  const mainBottom = mainTop + mainH
  const y = (value: number) => mainTop + ((topValue - value) / span) * mainH
  const subTop = (index: number) => mainBottom + gap + index * (subH + gap)

  // 均价：优先用上游直接给的（新浪期货的 avg 按整个时段累计，比窗口内重算准）；
  // 没有时才按成交量自行加权——外盘期货无量，自算会退化成与价格线重合的假均价。
  const vwap: number[] = []
  let amount = 0
  let volume = 0
  const resetAt = new Set(dayStarts)
  view.forEach((row, index) => {
    if (resetAt.has(index)) {
      amount = 0
      volume = 0
    }
    const size = isNum(row.成交量) ? (row.成交量 as number) : 0
    amount += row.价格 * size
    volume += size
    vwap[index] = isNum(row.均价) ? (row.均价 as number) : volume > 0 ? amount / volume : row.价格
  })

  const points = view.map((row, index) => `${x(index)},${y(row.价格)}`).join(' ')
  const vwapPoints = vwap.map((value, index) => `${x(index)},${y(value)}`).join(' ')

  // TD9 按交易日重新计数：跨日连续会把昨天的第 3 根和今天的第 6 根拼成假信号。
  // 五日视图一格只有 1~2 像素，一天十来个九转会糊成一片，因此每天每种方向只留最近 2 个。
  const marks = { sell: [] as number[], buy: [] as number[] }
  dayStarts.forEach((start, dayIndex) => {
    const end = dayIndex + 1 < dayStarts.length ? dayStarts[dayIndex + 1] : prices.length
    const segment = td9(prices.slice(start, end))
    const keep = (list: number[]) => (multi ? list.slice(-1) : list)
    keep(segment.sell).forEach((offset) => marks.sell.push(start + offset))
    keep(segment.buy).forEach((offset) => marks.buy.push(start + offset))
  })
  // 分频太密：同方向 15 分钟内只留第一个。这是显示层的去噪，不改九转定义。
  const GAP_BARS = 15
  const thin = (list: number[]) => {
    const kept: number[] = []
    list.forEach((index) => {
      if (!kept.length || index - kept[kept.length - 1] >= GAP_BARS) kept.push(index)
    })
    return kept
  }
  marks.sell = thin(marks.sell)
  marks.buy = thin(marks.buy)
  if (multi) {
    // 五日一格只有 1~2 像素，按分钟去重不够，再按像素间距筛一次
    const MIN_GAP = 20
    const spread = (list: number[]) => {
      const kept: number[] = []
      list.forEach((index) => {
        if (!kept.length || Math.abs(x(index) - x(kept[kept.length - 1])) >= MIN_GAP) kept.push(index)
      })
      return kept
    }
    marks.sell = spread(marks.sell)
    marks.buy = spread(marks.buy)
  }

  const closes = view.map((row) => row.价格)
  const ema12 = ema(closes, 12)
  const ema26 = ema(closes, 26)
  const dif = ema12.map((value, index) => value - ema26[index])
  const dea = ema(dif, 9)
  const macd = dif.map((value, index) => 2 * (value - dea[index]))

  const flowMap = new Map<string, number>()
  ;(flow ?? []).forEach((row) => {
    flowMap.set(clock(row.时间), (row.大单 ?? 0) + (row.超大单 ?? 0))
  })
  const hasFlow = flowMap.size > 0
  const netSeries = view.map((row) => flowMap.get(clock(row.时间)) ?? null)
  const netValues = netSeries.filter((value): value is number => value !== null)

  const maxVol = Math.max(...view.map((row) => (isNum(row.成交量) ? (row.成交量 as number) : 0)), 1)
  // 上游没有分时成交量时（外盘期货），画一排 0 高柱子等于假装有数据，改为不可用态。
  const hasVolume = view.some((row) => isNum(row.成交量))
  // 「现手/额」取最后一个有成交的点：收盘那根成交量恒为 0，直接用末行会误导成「现手:0手」。
  const lastTraded =
    [...view].reverse().find((row) => isNum(row.成交量) && (row.成交量 as number) > 0) ?? view[view.length - 1]

  const timeTicks = ['09:30', '10:30', '11:30', '13:30', '14:30', '15:00']
  const tickIndex = (label: string) => {
    const found = view.findIndex((row) => clock(row.时间) >= label)
    return found < 0 ? view.length - 1 : found
  }
  // auto：时段由数据决定（期货夜盘 21:00–02:30 等），等距取 6 档；
  // 用固定交易时段做字符串比较会把标签全堆到第一个点上。
  const autoTicks = useMemo(() => {
    if (timeAxis !== 'auto' || view.length === 0) return []
    const count = Math.min(6, view.length)
    const stepIdx = view.length > 1 ? (view.length - 1) / (count - 1) : 0
    const seen = new Set<number>()
    const out: { label: string; index: number }[] = []
    for (let i = 0; i < count; i += 1) {
      const index = Math.round(i * stepIdx)
      if (seen.has(index)) continue
      seen.add(index)
      out.push({ label: clock(view[index].时间), index })
    }
    return out
  }, [timeAxis, view])

  const lastRow = view[view.length - 1]
  const lastPct = lastRow ? (lastRow.价格 / base - 1) * 100 : 0
  const lineColor = lastPct >= 0 ? C.up : C.down

  /** TD9 气泡：高九画在价格上方（绿），低九画在下方（红），并夹在绘图区内。 */
  const bubble = (index: number, high: boolean) => {
    const cx = Math.min(leftW + plotW - 14, Math.max(leftW + 14, x(index)))
    const anchor = y(prices[index])
    const gap = 28
    const raw = high ? anchor - gap : anchor + gap
    const cy = Math.min(mainBottom - 11, Math.max(mainTop + 11, raw))
    const stroke = high ? C.down : C.up
    const fill = high ? C.downSoft : C.upSoft
    return (
      <g key={`td-${high ? 'h' : 'l'}-${index}`}>
        {/* 虚线把气泡吊到价格点上，气泡本身不压线 */}
        <line
          x1={cx}
          x2={cx}
          y1={high ? cy + 8 : cy - 8}
          y2={high ? anchor - 2 : anchor + 2}
          style={{ stroke: stroke }}
          strokeWidth={1}
          strokeDasharray="2 2"
          opacity={0.8}
        />
        <circle cx={cx} cy={anchor} r={1.8} style={{ fill: stroke }} />
        <rect x={cx - 9} y={cy - 8} width={18} height={16} rx={3} style={{ fill: fill, stroke: stroke }} strokeWidth={1} />
        <text x={cx} y={cy + 3.8} fontSize={10} style={{ fill: stroke }} fontFamily={MONO} textAnchor="middle">
          9
        </text>
      </g>
    )
  }

  const axisRows = multi
    ? [
        { value: topValue, pct: null as number | null, dashed: false },
        { value: bottomValue, pct: null, dashed: false },
      ]
    : [
        { value: topValue, pct: (topValue / base - 1) * 100, dashed: false },
        { value: base, pct: 0, dashed: true },
        { value: bottomValue, pct: (bottomValue / base - 1) * 100, dashed: false },
      ]

  return (
    <div ref={ref} className="relative w-full">
      {view.length === 0 ? (
        <Empty height={height} text="暂无分时数据" />
      ) : width > 0 ? (
        <>
          <svg width={width} height={totalH} role="img" aria-label="分时图（含三个副图）">
            {/* 顶部图例：与日线图 MA 图例同一位置与字号 */}
            <g fontFamily={MONO} fontSize={10}>
              <rect x={0} y={4} width={10} height={2} style={{ fill: C.vwap }} />
              <text x={14} y={9} style={{ fill: C.vwap }}>
                均价 {fmtPrice(vwap[vwap.length - 1] ?? base)}
              </text>
              <rect x={104} y={4} width={10} height={2} style={{ fill: lineColor }} />
              <text x={118} y={9} style={{ fill: lineColor }}>
                最新 {fmtPrice(lastRow?.价格 ?? base)} {multi ? `5日 ${fmtAxisPct(lastPct)}` : fmtAxisPct(lastPct)}
              </text>
              <text x={286} y={9} style={{ fill: C.axis }}>
                {multi ? `区间 ${fmtPrice(prices[0])} → ${fmtPrice(prices[prices.length - 1])}` : `昨收 ${fmtPrice(base)}`}
              </text>
            </g>

            {/* 只画三档轴：上界 / 昨收 / 下界，左侧写价格、右侧写百分比 */}
            {axisRows.map((row, index) => (
              <g key={`axis-${index}`}>
                <line
                  x1={leftW}
                  x2={leftW + plotW}
                  y1={y(row.value)}
                  y2={y(row.value)}
                  style={{ stroke: row.dashed ? C.hairlineStrong : C.grid }}
                  strokeWidth={1}
                  strokeDasharray={row.dashed ? '3 3' : undefined}
                />
                <text x={leftW - 8} y={y(row.value) + 3.5} fontSize={10} style={{ fill: row.dashed ? C.axis : lineColor }} fontFamily={MONO} textAnchor="end">
                  {fmtPrice(row.value)}
                </text>
                {row.pct === null ? null : (
                  <text x={leftW + plotW + 8} y={y(row.value) + 3.5} fontSize={10} style={{ fill: row.dashed ? C.axis : lineColor }} fontFamily={MONO}>
                    {row.dashed ? '0.00%' : fmtAxisPct(row.pct)}
                  </text>
                )}
              </g>
            ))}

            <polyline points={points} fill="none" style={{ stroke: lineColor }} strokeWidth={1.4} />
            <polyline points={vwapPoints} fill="none" style={{ stroke: C.vwap }} strokeWidth={1.1} opacity={0.9} />

            {multi
              ? dayStarts.slice(1).map((index) => (
                  <line key={`sep-${index}`} x1={x(index)} x2={x(index)} y1={mainTop} y2={mainBottom} style={{ stroke: C.grid }} strokeWidth={1} />
                ))
              : null}

            {marks.sell.map((index) => bubble(index, true))}
            {marks.buy.map((index) => bubble(index, false))}

            {/* 三个副图 */}
            {subs.map((kind, paneIndex) => {
              const paneY = subTop(paneIndex)
              const paneBottom = paneY + subH
              const headH = 15
              const drawTop = paneY + headH
              const drawBottom = paneBottom
              return (
                <g key={`sub-${paneIndex}`}>
                  <line x1={leftW} x2={leftW + plotW} y1={paneY} y2={paneY} style={{ stroke: C.grid }} strokeWidth={1} />

                  {kind === 'MACDFS' ? (
                    (() => {
                      const refAbs = Math.max(...dif.map(Math.abs), ...dea.map(Math.abs), ...macd.map(Math.abs), 1e-6)
                      const mid = (drawTop + drawBottom) / 2
                      const sy = (value: number) => mid - (value / refAbs) * ((drawBottom - drawTop) / 2 - 2)
                      return (
                        <g>
                          <text x={leftW + SELECT_W + 6} y={paneY + 11} fontSize={9} style={{ fill: C.axis }} fontFamily={MONO}>
                            MACDFS(12,26,9) MACDFS:{macd[macd.length - 1]?.toFixed(3) ?? '--'} DIFF:{dif[dif.length - 1]?.toFixed(3) ?? '--'} DEA:{dea[dea.length - 1]?.toFixed(3) ?? '--'}
                          </text>
                          <line x1={leftW} x2={leftW + plotW} y1={mid} y2={mid} style={{ stroke: C.grid }} strokeWidth={1} strokeDasharray="2 2" />
                          {macd.map((value, index) => (
                            <rect
                              key={`macd-${index}`}
                              x={x(index) - Math.max(1, step * 0.3)}
                              y={Math.min(mid, sy(value))}
                              width={Math.max(1, step * 0.6)}
                              height={Math.max(0.6, Math.abs(sy(value) - mid))}
                              style={{ fill: value >= 0 ? C.up : C.down }}
                              opacity={0.6}
                            />
                          ))}
                          <polyline points={dif.map((value, index) => `${x(index)},${sy(value)}`).join(' ')} fill="none" style={{ stroke: C.line }} strokeWidth={1} />
                          <polyline points={dea.map((value, index) => `${x(index)},${sy(value)}`).join(' ')} fill="none" style={{ stroke: C.ma5 }} strokeWidth={1} />
                        </g>
                      )
                    })()
                  ) : null}

                  {kind === '大单净量' ? (
                    hasFlow && netValues.length ? (
                      (() => {
                        const maxAbs = Math.max(...netValues.map(Math.abs), 1)
                        const mid = (drawTop + drawBottom) / 2
                        const sy = (value: number) => mid - (value / maxAbs) * ((drawBottom - drawTop) / 2 - 2)
                        return (
                          <g>
                            <text x={leftW + SELECT_W + 6} y={paneY + 11} fontSize={9} style={{ fill: C.axis }} fontFamily={MONO}>
                              大单净量（元） 最新:{fmtWan(netValues[netValues.length - 1])}
                            </text>
                            <line x1={leftW} x2={leftW + plotW} y1={mid} y2={mid} style={{ stroke: C.grid }} strokeWidth={1} strokeDasharray="2 2" />
                            <polyline
                              points={netSeries
                                .map((value, index) => (value === null ? null : `${x(index)},${sy(value)}`))
                                .filter(Boolean)
                                .join(' ')}
                              fill="none"
                              style={{ stroke: C.up }}
                              strokeWidth={1.1}
                            />
                          </g>
                        )
                      })()
                    ) : (
                      <g>
                        <text x={leftW + SELECT_W + 6} y={paneY + 11} fontSize={9} style={{ fill: C.axis }} fontFamily={MONO}>
                          大单净量（元） 净量:--
                        </text>
                        <text x={leftW + plotW / 2} y={paneY + subH / 2 + 8} fontSize={10} style={{ fill: C.axis }} fontFamily={MONO} textAnchor="middle">
                          资金流数据不可用（逐笔接口未返回）
                        </text>
                      </g>
                    )
                  ) : null}

                  {kind === '分时量' ? (
                    hasVolume ? (
                      <g>
                        <text x={leftW + SELECT_W + 6} y={paneY + 11} fontSize={9} style={{ fill: C.axis }} fontFamily={MONO}>
                          分时量（单分钟） 现手:
                          {lastTraded && isNum(lastTraded.成交量) ? Math.round(lastTraded.成交量 as number) : '--'}手 额:
                          {fmtWan(lastTraded && isNum(lastTraded.成交量) ? lastTraded.价格 * (lastTraded.成交量 as number) * 100 : null)}元
                        </text>
                        {view.map((row, index) => {
                          const size = isNum(row.成交量) ? (row.成交量 as number) : 0
                          const barH = (size / maxVol) * (drawBottom - drawTop - 2)
                          const previous = index > 0 ? view[index - 1].价格 : row.价格
                          return (
                            <rect
                              key={`vol-${index}`}
                              x={x(index) - Math.max(1, step * 0.3)}
                              y={drawBottom - barH}
                              width={Math.max(1, step * 0.6)}
                              height={Math.max(0.5, barH)}
                              style={{ fill: row.价格 >= previous ? C.up : C.down }}
                              opacity={0.55}
                            />
                          )
                        })}
                      </g>
                    ) : (
                      <g>
                        <text x={leftW + SELECT_W + 6} y={paneY + 11} fontSize={9} style={{ fill: C.axis }} fontFamily={MONO}>
                          分时量（单分钟） 现手:-- 额:--元
                        </text>
                        <text x={leftW + plotW / 2} y={paneY + subH / 2 + 8} fontSize={10} style={{ fill: C.axis }} fontFamily={MONO} textAnchor="middle">
                          成交量数据不可用（上游未返回）
                        </text>
                      </g>
                    )
                  ) : null}
                </g>
              )
            })}

            {/* 时间轴：五日按交易日，其余按时刻（auto 时由数据决定档位） */}
            {multi ? (
              dayStarts.map((index) => (
                <text
                  key={`day-${index}`}
                  x={x(index)}
                  y={totalH - 5}
                  fontSize={10}
                  style={{ fill: C.axis }}
                  fontFamily={MONO}
                  textAnchor={index === 0 ? 'start' : 'middle'}
                >
                  {dayOf(view[index].时间).slice(5)}
                </text>
              ))
            ) : autoTicks.length > 0 ? (
              autoTicks.map((tick) => (
                <text
                  key={`auto-${tick.index}`}
                  x={x(tick.index)}
                  y={totalH - 5}
                  fontSize={10}
                  style={{ fill: C.axis }}
                  fontFamily={MONO}
                  textAnchor={tick.index === 0 ? 'start' : tick.index === view.length - 1 ? 'end' : 'middle'}
                >
                  {tick.label}
                </text>
              ))
            ) : (
              timeTicks.map((label) => (
                <text key={label} x={x(tickIndex(label))} y={totalH - 5} fontSize={10} style={{ fill: C.axis }} fontFamily={MONO} textAnchor="middle">
                  {label}
                </text>
              ))
            )}
          </svg>

          {/* 每个副图的指标选择器：贴在自己那一格的上沿 */}
          {subs.map((kind, index) => (
            <div key={`sel-${index}`} className="absolute" style={{ top: subTop(index) + 1, left: leftW, width: SELECT_W }}>
              <select
                value={kind}
                onChange={(event) => {
                  const next = [...subs]
                  next[index] = event.target.value as IntradaySub
                  setSubs(next)
                }}
                className="w-full bg-card border border-hairline rounded-[4px] px-1 py-[1px] text-[10px] leading-[14px] text-ink-2"
                aria-label={`副图${index + 1}指标`}
              >
                {SUB_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </div>
          ))}
        </>
      ) : (
        <div style={{ height: totalH }} />
      )}
    </div>
  )
}


export interface EquityChartProps {
  readonly points: EquityPoint[]
  readonly height?: number
}

export function EquityChart({ points, height = 220 }: EquityChartProps) {
  const { ref, width } = useWidth()

  if (!points.length) {
    return (
      <div ref={ref} className="w-full">
        <Empty height={height} text="暂无权益曲线" />
      </div>
    )
  }

  const axisW = 64
  const axisH = 18
  const plotW = Math.max(160, width - axisW)
  const values = points.map((point) => point.权益)
  const max = Math.max(...values)
  const min = Math.min(...values)
  const span = max - min || 1
  const padY = 10
  const step = plotW / Math.max(1, points.length - 1)
  const y = (value: number) => padY + ((max - value) / span) * (height - padY * 2 - axisH)
  const poly = points.map((point, index) => `${index * step},${y(point.权益)}`).join(' ')
  const area = `0,${height - axisH} ${poly} ${plotW},${height - axisH}`

  const ticks = [0, 0.5, 1].map((ratio) => max - span * ratio)
  const dateIndex = [0, Math.floor((points.length - 1) / 2), points.length - 1]

  const money = (value: number) => {
    if (Math.abs(value) >= 10000) return `${(value / 10000).toFixed(1)}万`
    return value.toFixed(0)
  }

  return (
    <div ref={ref} className="w-full">
      {width > 0 ? (
        <svg width={width} height={height} role="img" aria-label="权益曲线">
          <defs>
            <linearGradient id="equityArea" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" style={{ stopColor: C.area }} />
              <stop offset="100%" stopColor="transparent" />
            </linearGradient>
          </defs>
          {ticks.map((value, index) => (
            <g key={`t-${index}`}>
              <line x1={0} x2={plotW} y1={y(value)} y2={y(value)} style={{ stroke: C.grid }} strokeWidth={1} />
              <text x={plotW + 6} y={y(value) + 3} fontSize={10} style={{ fill: C.axis }} fontFamily={MONO}>
                ¥{money(value)}
              </text>
            </g>
          ))}
          <polygon points={area} fill="url(#equityArea)" />
          <polyline points={poly} fill="none" style={{ stroke: C.line }} strokeWidth={1.4} />
          {dateIndex.map((index, position) => (
            <text
              key={`d-${index}`}
              x={Math.min(plotW, index * step)}
              y={height - 4}
              fontSize={10}
              style={{ fill: C.axis }}
              fontFamily={MONO}
              textAnchor={position === 0 ? 'start' : position === dateIndex.length - 1 ? 'end' : 'middle'}
            >
              {(points[index].日期 || '').slice(5)}
            </text>
          ))}
        </svg>
      ) : (
        <div style={{ height }} />
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 迷你走势（自选 / 持仓行内）——必须喂真实分时序列，两个点画不出形状
// ---------------------------------------------------------------------------
export interface SparklineProps {
  readonly values: number[]
  readonly width?: number
  readonly height?: number
  readonly tone?: 'up' | 'down' | 'flat'
  readonly baseline?: number | null
}

/**
 * 迷你走势图：信息密度增强版。
 * 在原有折线 + 末点基础上，补上面积填充、昨收基准线（baseline）、
 * 最高/最低点标记与 hover 数值提示，解决「缺乏细节」的观感。
 * 颜色仍走 CSS token（--up / --down），切主题自动跟随。
 */
export function Sparkline({ values, width = 96, height = 28, tone = 'flat', baseline }: SparklineProps) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)
  if (values.length < 2) {
    // 与有数据图形同宽的空占位，保证「20日走势」列在各分组等宽对齐。
    return (
      <span className="text-label text-ink-3 inline-flex items-center justify-center" style={{ width, height }}>
        —
      </span>
    )
  }
  const max = Math.max(...values)
  const min = Math.min(...values)
  const span = max - min || 1
  const padX = 2
  const padY = 3
  const plotW = width - padX * 2
  const plotH = height - padY * 2
  const x = (index: number) => padX + (index / (values.length - 1)) * plotW
  const y = (value: number) => padY + (1 - (value - min) / span) * plotH
  const linePath = values.map((value, index) => `${index === 0 ? 'M' : 'L'}${x(index).toFixed(1)},${y(value).toFixed(1)}`).join(' ')
  const areaPath = `${linePath} L${x(values.length - 1).toFixed(1)},${(height - padY).toFixed(1)} L${x(0).toFixed(1)},${(height - padY).toFixed(1)} Z`
  const color = tone === 'up' ? C.up : tone === 'down' ? C.down : C.muted
  const softColor = tone === 'up' ? C.upSoft : tone === 'down' ? C.downSoft : 'rgb(var(--surface-container))'
  const gradientId = `spark-fill-${tone}-${width}-${values.length}`
  const baseY = isNum(baseline) ? y(baseline as number) : null
  const maxIdx = values.indexOf(max)
  const minIdx = values.indexOf(min)
  const lastIdx = values.length - 1
  const activeIdx = hoverIdx !== null ? hoverIdx : null

  return (
    <span className="relative inline-flex items-center justify-center" style={{ width, height }}>
      <svg
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        className="cursor-crosshair"
        onMouseMove={(event) => {
          const rect = event.currentTarget.getBoundingClientRect()
          const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width))
          setHoverIdx(Math.round(ratio * lastIdx))
        }}
        onMouseLeave={() => setHoverIdx(null)}
      >
        <defs>
          <linearGradient id={gradientId} x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" style={{ stopColor: softColor }} stopOpacity={0.45} />
            <stop offset="100%" style={{ stopColor: softColor }} stopOpacity={0} />
          </linearGradient>
        </defs>
        {baseY !== null ? (
          <line x1={padX} x2={width - padX} y1={baseY} y2={baseY} style={{ stroke: C.hairlineStrong }} strokeWidth={0.75} strokeDasharray="2 2" />
        ) : null}
        <path d={areaPath} fill={`url(#${gradientId})`} />
        <path d={linePath} fill="none" style={{ stroke: color }} strokeWidth={1.3} strokeLinejoin="round" strokeLinecap="round" />
        <circle cx={x(maxIdx)} cy={y(max)} r={1.5} style={{ fill: color }} />
        <circle cx={x(minIdx)} cy={y(min)} r={1.5} style={{ fill: color }} />
        <circle cx={x(lastIdx)} cy={y(values[lastIdx])} r={2} style={{ fill: color }} />
        {activeIdx !== null ? (
          <>
            <line x1={x(activeIdx)} x2={x(activeIdx)} y1={padY} y2={height - padY} style={{ stroke: C.hairlineStrong }} strokeWidth={0.75} strokeDasharray="2 2" />
            <circle cx={x(activeIdx)} cy={y(values[activeIdx])} r={2.4} style={{ fill: color }} />
          </>
        ) : null}
      </svg>
      {activeIdx !== null ? (
        <span
          className="absolute -top-6 left-1/2 -translate-x-1/2 whitespace-nowrap rounded bg-card px-1.5 py-0.5 text-label text-ink shadow-sm pointer-events-none z-10"
          style={{ fontSize: 10 }}
        >
          {`${activeIdx === lastIdx ? '今日' : `前 ${lastIdx - activeIdx} 日`} ${values[activeIdx].toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`}
        </span>
      ) : null}
    </span>
  )
}

// ---------------------------------------------------------------------------
// 当日振幅条：开 / 高 / 低 / 现价，无需额外请求，也不会假装成走势图
// ---------------------------------------------------------------------------
export interface DayRangeBarProps {
  readonly open?: number | null
  readonly high?: number | null
  readonly low?: number | null
  readonly price?: number | null
  readonly prevClose?: number | null
}

export function DayRangeBar({ open, high, low, price, prevClose }: DayRangeBarProps) {
  if (!isNum(high) || !isNum(low) || !isNum(price) || high === low) {
    return <span className="text-label text-ink-3">—</span>
  }
  const width = 96
  const height = 10
  const top = high as number
  const bottom = low as number
  const span = top - bottom
  const x = (value: number) => 2 + ((value - bottom) / span) * (width - 4)
  const up = isNum(prevClose) ? (price as number) >= (prevClose as number) : true
  const color = up ? C.up : C.down

  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      <line x1={2} x2={width - 2} y1={height / 2} y2={height / 2} style={{ stroke: C.hairline }} strokeWidth={3} strokeLinecap="round" />
      {isNum(open) ? <line x1={x(open as number)} x2={x(open as number)} y1={3} y2={7} style={{ stroke: C.muted }} strokeWidth={1} /> : null}
      <circle cx={x(price as number)} cy={height / 2} r={2.6} style={{ fill: color }} />
    </svg>
  )
}

// ---------------------------------------------------------------------------
// 水平条（评分 / 仓位 / 集中度）
// ---------------------------------------------------------------------------
export interface BarMeterProps {
  readonly value: number
  readonly max?: number
  readonly tone?: 'primary' | 'neutral' | 'up' | 'down'
  readonly label?: string
}

export function BarMeter({ value, max = 100, tone = 'neutral', label }: BarMeterProps) {
  const pct = Math.max(0, Math.min(100, (value / max) * 100))
  const color =
    tone === 'primary' ? 'bg-primary' : tone === 'up' ? 'bg-up' : tone === 'down' ? 'bg-down' : 'bg-hairline-strong'
  return (
    <div className="flex items-center gap-2 min-w-0">
      <div className="h-1.5 rounded-full bg-sunken flex-1 min-w-[48px] overflow-hidden">
        <div className={`h-full rounded-full ${color}`} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-label text-ink-2 tnum nowrap">{label ?? `${Math.round(pct)}`}</span>
    </div>
  )
}
