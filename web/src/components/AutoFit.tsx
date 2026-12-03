/**
 * 金额自适应：金额永不折行，放不下就缩小字号（DESIGN.md 硬规则）。
 *
 * 关键点：不能用 `scrollWidth > clientWidth` 判断溢出 —— 对 block + max-width:100%
 * 的元素这是假阴性（内容溢出时 scrollWidth 并不变大）。这里用临时探针量真实文本宽度，
 * 二分找「仍然放得下的最大字号」，只缩不放，下限 11px。
 */
import { useCallback, useEffect, useRef, useState } from 'react'

export interface AutoFitProps {
  readonly text: string
  readonly max?: number
  readonly min?: number
  readonly className?: string
  readonly title?: string
}

export function AutoFit({ text, max = 22, min = 11, className, title }: AutoFitProps) {
  const ref = useRef<HTMLSpanElement>(null)
  const [size, setSize] = useState(max)

  const measure = useCallback(() => {
    const element = ref.current
    const container = element?.parentElement
    if (!element || !container) return
    const available = container.clientWidth
    if (!available) return

    const style = getComputedStyle(element)
    const probe = document.createElement('span')
    probe.style.cssText = `position:absolute;visibility:hidden;white-space:nowrap;font-family:${style.fontFamily};font-weight:${style.fontWeight};letter-spacing:${style.letterSpacing}`
    probe.textContent = text
    document.body.appendChild(probe)

    let next = max
    try {
      probe.style.fontSize = `${next}px`
      while (next > min && probe.getBoundingClientRect().width > available) {
        next -= 0.5
        probe.style.fontSize = `${next}px`
      }
    } finally {
      probe.remove()
    }
    setSize(next)
  }, [text, max, min])

  useEffect(() => {
    measure()
    // 字体加载完成后宽度会变，必须重算；容器尺寸变化同理。
    const element = ref.current
    const container = element?.parentElement
    let observer: ResizeObserver | null = null
    if (container && typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => measure())
      observer.observe(container)
    }
    if (document.fonts?.ready) document.fonts.ready.then(() => measure()).catch(() => undefined)
    window.addEventListener('resize', measure)
    return () => {
      observer?.disconnect()
      window.removeEventListener('resize', measure)
    }
  }, [measure])

  return (
    <span
      ref={ref}
      className={className}
      style={{ fontSize: `${size}px`, whiteSpace: 'nowrap', display: 'block' }}
      title={title ?? text}
    >
      {text}
    </span>
  )
}
