/** 基础 UI 原子：按钮 / chip / 卡片 / KPI / 表格 / 空态。全部遵循 DESIGN.md 尺寸。 */
import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode } from 'react'
import { classNames, toneOf, type Tone } from '@/lib/format'
import { AutoFit } from './AutoFit'
import { IconAlert, IconInfo } from './Icons'

// ---------------------------------------------------------------------------
// Button
// ---------------------------------------------------------------------------
type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger'

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  readonly variant?: ButtonVariant
  readonly size?: 'sm' | 'md'
  readonly icon?: ReactNode
}

const BUTTON_STYLES: Record<ButtonVariant, string> = {
  primary: 'bg-primary text-white border border-primary hover:bg-primary-hover',
  secondary: 'bg-card text-ink border border-hairline hover:bg-subtle',
  ghost: 'bg-transparent text-ink-2 border border-transparent hover:bg-sunken hover:text-ink',
  danger: 'bg-card text-danger border border-hairline hover:bg-up-soft',
}

export function Button({ variant = 'secondary', size = 'md', icon, className, children, ...rest }: ButtonProps) {
  return (
    <button
      type="button"
      className={classNames(
        'inline-flex items-center justify-center gap-1.5 rounded-input font-medium transition-colors duration-150 disabled:opacity-45 disabled:cursor-not-allowed nowrap',
        size === 'md' ? 'h-9 px-4 text-sm' : 'h-8 px-2.5 text-label',
        BUTTON_STYLES[variant],
        className,
      )}
      {...rest}
    >
      {icon}
      {children}
    </button>
  )
}

// ---------------------------------------------------------------------------
// Chip
// ---------------------------------------------------------------------------
type ChipTone = 'up' | 'down' | 'warn' | 'neutral' | 'primary'

const CHIP_STYLES: Record<ChipTone, string> = {
  up: 'bg-up-soft text-up border-up-line',
  down: 'bg-down-soft text-down border-down-line',
  warn: 'bg-warn-soft text-warn border-warn-line',
  neutral: 'bg-sunken text-flat border-hairline',
  primary: 'bg-primary-soft text-primary border-primary-line',
}

export interface ChipProps extends HTMLAttributes<HTMLSpanElement> {
  readonly tone?: ChipTone
  readonly children: ReactNode
}

export function Chip({ tone = 'neutral', className, children, ...rest }: ChipProps) {
  return (
    <span
      className={classNames(
        'inline-flex items-center h-6 px-2 rounded-chip border text-label leading-none nowrap',
        CHIP_STYLES[tone],
        className,
      )}
      {...rest}
    >
      {children}
    </span>
  )
}

/** 按数值方向自动取色（红涨绿跌）。 */
export function ToneChip({ value, children }: { readonly value: number | null; readonly children: ReactNode }) {
  const tone = toneOf(value)
  return <Chip tone={tone === 'flat' ? 'neutral' : (tone as ChipTone)}>{children}</Chip>
}

// ---------------------------------------------------------------------------
// Card
// ---------------------------------------------------------------------------
export interface CardProps extends HTMLAttributes<HTMLDivElement> {
  readonly children: ReactNode
  readonly padded?: boolean
}

export function Card({ padded = true, className, children, ...rest }: CardProps) {
  return (
    <div className={classNames('card', padded && 'p-5', className)} {...rest}>
      {children}
    </div>
  )
}

export interface CardHeaderProps {
  readonly title: string
  readonly subtitle?: string
  readonly action?: ReactNode
}

export function CardHeader({ title, subtitle, action }: CardHeaderProps) {
  return (
    <div className="flex items-start justify-between gap-4 mb-4">
      <div className="min-w-0">
        <h3 className="text-h3 text-ink leading-tight">{title}</h3>
        {subtitle ? <p className="text-label text-ink-3 mt-1 leading-tight">{subtitle}</p> : null}
      </div>
      {action ? <div className="flex-shrink-0">{action}</div> : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// KPI 卡
// ---------------------------------------------------------------------------
export interface MetricCardProps {
  readonly label: string
  readonly value: string
  readonly sub?: string
  readonly tone?: Tone
  readonly accent?: boolean
  readonly valueSize?: 'kpi' | 'kpi-sm'
}

/**
 * 有方向的 KPI 带浅底 + 3px 左侧色条（DESIGN.md / DUAL-THEME 的视觉手段），
 * 中性卡保持白底，避免一排同样的白盒子。
 */
export function MetricCard({ label, value, sub, tone = 'flat', accent = false, valueSize = 'kpi' }: MetricCardProps) {
  const tinted = accent && tone !== 'flat'
  return (
    <div
      className={classNames(
        'relative h-[104px] rounded-card border p-4 flex flex-col justify-between overflow-hidden',
        tinted && tone === 'up' ? 'bg-up-soft border-up-line' : '',
        tinted && tone === 'down' ? 'bg-down-soft border-down-line' : '',
        !tinted ? 'bg-card border-hairline' : '',
      )}
    >
      {tinted ? (
        <span
          className={classNames('absolute left-0 top-0 bottom-0 w-[3px]', tone === 'up' ? 'bg-up' : 'bg-down')}
        />
      ) : null}
      <span className={classNames('text-label nowrap', tinted ? 'text-ink-2' : 'text-ink-2')}>{label}</span>
      <div className="min-w-0">
        <AutoFit
          text={value}
          max={valueSize === 'kpi' ? 22 : 20}
          min={11}
          className={classNames(
            'tnum font-semibold tracking-tight leading-none',
            tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : 'text-ink',
          )}
        />
        {sub ? (
          <div
            className={classNames(
              'text-label mt-1.5 leading-none tnum nowrap truncate',
              tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : 'text-ink-2',
            )}
          >
            {sub}
          </div>
        ) : null}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 表格
// ---------------------------------------------------------------------------
export interface Column<T> {
  readonly key: string
  readonly title: string
  readonly align?: 'left' | 'right' | 'center'
  readonly width?: string
  /** 窄屏（<1440）隐藏该列：表头与单元格一起隐藏，避免「有表头没数据」。 */
  readonly compactHidden?: boolean
  readonly render: (row: T, index: number) => ReactNode
}

export interface DataTableProps<T> {
  readonly columns: Column<T>[]
  readonly rows: T[]
  readonly rowKey: (row: T, index: number) => string
  readonly onRowClick?: (row: T) => void
  readonly empty?: ReactNode
  readonly dense?: boolean
}

export function DataTable<T>({ columns, rows, rowKey, onRowClick, empty, dense = false }: DataTableProps<T>) {
  if (!rows.length) return <>{empty ?? <EmptyState title="暂无数据" />}</>
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse">
        <thead>
          <tr className="bg-card border-b border-hairline">
            {columns.map((col) => (
              <th
                key={col.key}
                style={col.width ? { width: col.width } : undefined}
                className={classNames(
                  'text-label text-ink-2 font-medium px-2.5 h-10 nowrap',
                  col.compactHidden && 'hidden wide:table-cell',
                  col.align === 'right' ? 'text-right' : col.align === 'center' ? 'text-center' : 'text-left',
                )}
              >
                {col.title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr
              key={rowKey(row, index)}
              onClick={onRowClick ? () => onRowClick(row) : undefined}
              className={classNames(
                'border-b border-hairline last:border-b-0 transition-colors duration-150',
                onRowClick && 'cursor-pointer hover:bg-subtle',
              )}
            >
              {columns.map((col) => (
                <td
                  key={col.key}
                  className={classNames(
                    'px-2.5 text-body text-ink nowrap',
                    dense ? 'h-9' : 'h-11',
                    col.compactHidden && 'hidden wide:table-cell',
                    col.align === 'right' ? 'text-right' : col.align === 'center' ? 'text-center' : 'text-left',
                  )}
                >
                  {col.render(row, index)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 空态 / 提示条 / 骨架
// ---------------------------------------------------------------------------
export interface EmptyStateProps {
  readonly title: string
  readonly hint?: string
  readonly action?: ReactNode
  readonly icon?: ReactNode
}

export function EmptyState({ title, hint, action, icon }: EmptyStateProps) {
  return (
    <div className="card flex flex-col items-center justify-center text-center px-6 py-16">
      <div className="text-ink-3 mb-3">{icon ?? <IconInfo size={28} />}</div>
      <p className="text-body text-ink-2">{title}</p>
      {hint ? <p className="text-label text-ink-3 mt-2 max-w-md leading-relaxed">{hint}</p> : null}
      {action ? <div className="mt-5">{action}</div> : null}
    </div>
  )
}

export interface NoticeProps {
  readonly tone?: 'info' | 'warn' | 'error' | 'ok'
  readonly children: ReactNode
}

export function Notice({ tone = 'info', children }: NoticeProps) {
  const style =
    tone === 'error'
      ? 'bg-up-soft border-up-line text-up'
      : tone === 'warn'
        ? 'bg-warn-soft border-warn-line text-warn'
        : tone === 'ok'
          ? 'bg-down-soft border-down-line text-down'
          : 'bg-primary-soft border-primary-line text-primary'
  return (
    <div className={classNames('flex items-start gap-2 rounded-input border px-3 py-2 text-sm leading-relaxed', style)}>
      <span className="mt-0.5 flex-shrink-0">{tone === 'info' ? <IconInfo size={15} /> : <IconAlert size={15} />}</span>
      <div className="min-w-0">{children}</div>
    </div>
  )
}

export function Skeleton({ className }: { readonly className?: string }) {
  return <div className={classNames('skeleton', className)} />
}

export function LoadingRows({ rows = 5 }: { readonly rows?: number }) {
  return (
    <div className="space-y-2 py-2">
      {Array.from({ length: rows }).map((_, index) => (
        <Skeleton key={index} className="h-10 w-full" />
      ))}
    </div>
  )
}
