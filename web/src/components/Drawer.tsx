/** 抽屉容器：右侧滑入 + 32% 墨色遮罩（DESIGN.md Elevation 第 4 层）。 */
import { useEffect } from 'react'
import type { ReactNode } from 'react'
import { IconClose } from './Icons'

export interface DrawerProps {
  readonly title: string
  readonly subtitle?: string
  readonly children: ReactNode
  readonly footer?: ReactNode
  readonly onClose: () => void
  readonly width?: string
}

export function Drawer({ title, subtitle, children, footer, onClose, width = '420px' }: DrawerProps) {
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', handler)
    document.body.style.overflow = 'hidden'
    return () => {
      window.removeEventListener('keydown', handler)
      document.body.style.overflow = ''
    }
  }, [onClose])

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label={title}>
      <button
        type="button"
        aria-label="关闭"
        onClick={onClose}
        className="absolute inset-0 bg-ink/30"
        style={{ backgroundColor: 'rgba(15, 23, 42, 0.32)' }}
      />
      <div
        className="relative h-full bg-card shadow-drawer flex flex-col rounded-l-[16px] border-l border-hairline"
        style={{ width }}
      >
        <div className="flex items-start justify-between gap-4 px-6 pt-6 pb-4 border-b border-hairline">
          <div className="min-w-0">
            <h2 className="text-h3 text-ink leading-tight">{title}</h2>
            {subtitle ? <p className="text-label text-ink-2 mt-1 leading-tight">{subtitle}</p> : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-ink-3 hover:text-ink transition-colors duration-150 flex-shrink-0"
            aria-label="关闭抽屉"
          >
            <IconClose size={18} />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-6 py-5">{children}</div>
        {footer ? <div className="px-6 py-4 border-t border-hairline bg-canvas">{footer}</div> : null}
      </div>
    </div>
  )
}

export interface ModalProps {
  readonly title: string
  readonly children: ReactNode
  readonly footer?: ReactNode
  readonly onClose: () => void
}

export function Modal({ title, children, footer, onClose }: ModalProps) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center" role="dialog" aria-modal="true" aria-label={title}>
      <button type="button" aria-label="关闭" onClick={onClose} className="absolute inset-0" style={{ backgroundColor: 'rgba(15, 23, 42, 0.32)' }} />
      <div className="relative bg-card rounded-[16px] shadow-drawer border border-hairline w-[480px] max-w-[92vw]">
        <div className="flex items-start justify-between gap-4 px-6 pt-6 pb-4">
          <h2 className="text-h3 text-ink leading-tight">{title}</h2>
          <button type="button" onClick={onClose} className="text-ink-3 hover:text-ink" aria-label="关闭弹窗">
            <IconClose size={18} />
          </button>
        </div>
        <div className="px-6 pb-5">{children}</div>
        {footer ? <div className="px-6 py-4 border-t border-hairline flex justify-end gap-2">{footer}</div> : null}
      </div>
    </div>
  )
}
