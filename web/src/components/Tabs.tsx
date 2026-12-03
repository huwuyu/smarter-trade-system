/** Tab：一级 tab 用下划线，二级 tab 用凹陷底槽 + 白色药丸（DESIGN.md 组件规范）。 */
import type { ReactNode } from 'react'
import { classNames } from '@/lib/format'

export interface TabItem {
  readonly key: string
  readonly label: string
  readonly badge?: number
}

export interface TabsProps {
  readonly items: TabItem[]
  readonly active: string
  readonly onChange: (key: string) => void
  readonly variant?: 'primary' | 'secondary'
}

export function Tabs({ items, active, onChange, variant = 'primary' }: TabsProps) {
  if (variant === 'secondary') {
    return (
      <div className="inline-flex items-center gap-0.5 bg-sunken rounded-input p-[3px] h-8">
        {items.map((item) => (
          <button
            key={item.key}
            type="button"
            onClick={() => onChange(item.key)}
            className={classNames(
              'h-[26px] px-2 rounded-[6px] text-sm transition-colors duration-150 nowrap',
              active === item.key ? 'bg-card text-ink shadow-none font-medium' : 'text-ink-2 hover:text-ink',
            )}
          >
            {item.label}
            {typeof item.badge === 'number' ? <span className="ml-1 text-label text-ink-3 tnum">{item.badge}</span> : null}
          </button>
        ))}
      </div>
    )
  }

  return (
    <div className="flex items-center gap-6 border-b border-hairline">
      {items.map((item) => (
        <button
          key={item.key}
          type="button"
          onClick={() => onChange(item.key)}
          className={classNames(
            'relative pb-3 text-body leading-none transition-colors duration-150 nowrap',
            active === item.key ? 'text-ink font-semibold' : 'text-ink-2 font-medium hover:text-ink',
          )}
        >
          {item.label}
          {typeof item.badge === 'number' ? <span className="ml-1.5 text-label text-ink-3 tnum">{item.badge}</span> : null}
          {active === item.key ? <span className="absolute bottom-0 left-0 right-0 h-[2px] bg-primary" /> : null}
        </button>
      ))}
    </div>
  )
}

export interface PageSectionProps {
  readonly children: ReactNode
  readonly className?: string
}

export function PageSection({ children, className }: PageSectionProps) {
  return <section className={classNames('space-y-4', className)}>{children}</section>
}
