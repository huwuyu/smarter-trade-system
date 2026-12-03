/** 表单字段原子：输入框 / 下拉 / 文本域，统一 36px 高、10px 圆角。 */
import type { InputHTMLAttributes, ReactNode, SelectHTMLAttributes } from 'react'
import { classNames } from '@/lib/format'

export interface FieldProps {
  readonly label: string
  readonly hint?: string
  readonly children: ReactNode
}

export function Field({ label, hint, children }: FieldProps) {
  return (
    <label className="block">
      <span className="block text-label text-ink-2 mb-1.5">{label}</span>
      {children}
      {hint ? <span className="block text-tiny text-ink-3 mt-1 leading-relaxed">{hint}</span> : null}
    </label>
  )
}

export interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  readonly invalid?: boolean
}

export function Input({ className, invalid, ...rest }: InputProps) {
  return (
    <input
      className={classNames(
        'h-9 w-full rounded-input border bg-card px-3 text-sm text-ink tnum outline-none transition-colors duration-150',
        invalid ? 'border-up' : 'border-hairline focus:border-primary',
        className,
      )}
      {...rest}
    />
  )
}

export interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement> {
  readonly options: { value: string; label: string }[]
}

export function Select({ options, className, ...rest }: SelectProps) {
  return (
    <select
      className={classNames(
        'h-9 w-full rounded-input border border-hairline bg-card px-2.5 text-sm text-ink outline-none transition-colors duration-150 focus:border-primary',
        className,
      )}
      {...rest}
    >
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  )
}
