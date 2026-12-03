/**
 * 应用外壳：248px 深墨侧栏 + 64px 页头 + 可滚动内容区。
 *
 * 侧栏顺序固定（行情 / 自选 / 交易 ── 系统 ── 监控 / 设置），DESIGN.md 要求
 * 不新增、不隐藏、不排序；搜索只出现在侧栏顶部，页面内不再放全局搜索。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { NavLink, useNavigate } from 'react-router-dom'
import { api } from '@/lib/api'
import type { Clock, SearchItem } from '@/types/api'
import { classNames } from '@/lib/format'
import {
  IconMonitor,
  IconMoon,
  IconRefresh,
  IconSearch,
  IconSettings,
  IconStar,
  IconSun,
  IconSwap,
  IconTrend,
} from './Icons'
import { applyTheme, readTheme, saveTheme, THEME_LABEL, type Theme } from '@/lib/theme'

const NAV = [
  { to: '/market', label: '行情', icon: IconTrend },
  { to: '/watchlist', label: '自选', icon: IconStar },
  { to: '/trades', label: '交易', icon: IconSwap },
]

const SYSTEM_NAV = [
  { to: '/monitor', label: '监控', icon: IconMonitor },
  { to: '/settings', label: '设置', icon: IconSettings },
]

export interface AppShellProps {
  readonly title: string
  readonly subtitle?: string
  readonly children: React.ReactNode
  readonly onRefresh?: () => void
}

function SidebarSearch() {
  const navigate = useNavigate()
  const [term, setTerm] = useState('')
  const [items, setItems] = useState<SearchItem[]>([])
  const [open, setOpen] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        inputRef.current?.focus()
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [])

  useEffect(() => {
    if (!term.trim()) {
      setItems([])
      return
    }
    let cancelled = false
    const timer = window.setTimeout(() => {
      api
        .search(term.trim())
        .then((res) => {
          if (!cancelled) setItems(res.items)
        })
        .catch(() => {
          if (!cancelled) setItems([])
        })
    }, 180)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [term])

  const submit = (code: string) => {
    setTerm('')
    setItems([])
    setOpen(false)
    navigate(`/chart?symbol=${code}`)
  }

  return (
    <div className="px-4 mb-4 relative">
      <div className="flex items-center bg-sidebar-raised border border-sidebar-line-2 rounded-input px-3 py-2">
        <IconSearch size={16} className="text-sidebar-dim mr-2.5 flex-shrink-0" />
        <input
          ref={inputRef}
          value={term}
          onChange={(event) => {
            setTerm(event.target.value)
            setOpen(true)
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => window.setTimeout(() => setOpen(false), 150)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && items[0]) submit(items[0].code)
            if (event.key === 'Escape') setOpen(false)
          }}
          placeholder="搜索股票 / ETF"
          className="bg-transparent border-0 outline-none text-sm text-sidebar-text placeholder:text-sidebar-dim w-full min-w-0"
          aria-label="搜索股票或 ETF"
        />
        <span className="ml-2 text-micro bg-sidebar border border-sidebar-line-2 text-sidebar-muted px-1.5 py-0.5 rounded font-mono flex-shrink-0">
          ⌘K
        </span>
      </div>
      {open && items.length > 0 ? (
        <ul className="absolute left-4 right-4 top-full mt-1 bg-sidebar-raised border border-sidebar-line-2 rounded-input shadow-popover overflow-hidden z-30">
          {items.map((item) => (
            <li key={`${item.code}-${item.label}`}>
              <button
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => submit(item.code)}
                className="w-full text-left px-3 py-2 text-sm text-sidebar-text hover:bg-sidebar-hover transition-colors duration-150 flex items-center justify-between gap-3"
              >
                <span className="truncate">{item.label}</span>
                <span className="text-label text-sidebar-dim font-mono flex-shrink-0">{item.code}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}

function NavItem({ to, label, icon: Icon }: { readonly to: string; readonly label: string; readonly icon: typeof IconTrend }) {
  return (
    <NavLink
      to={to}
      className={({ isActive }) =>
        classNames(
          'relative flex items-center gap-3 px-5 py-2.5 text-sm font-medium transition-colors duration-150',
          isActive ? 'text-white bg-sidebar-active' : 'text-sidebar-muted hover:text-white hover:bg-sidebar-hover',
        )
      }
    >
      {({ isActive }) => (
        <>
          {isActive ? <span className="absolute left-0 top-0 bottom-0 w-[3px] bg-primary" /> : null}
          <Icon size={16} className={isActive ? 'text-white' : 'text-sidebar-dim'} />
          <span>{label}</span>
        </>
      )}
    </NavLink>
  )
}

export function AppShell({ title, subtitle, children, onRefresh }: AppShellProps) {
  const [clock, setClock] = useState<Clock | null>(null)
  const [theme, setTheme] = useState<Theme>(() => readTheme())

  // 主题只落在 <html data-theme> 上，全站颜色由 CSS 变量跟着切，组件里不写死色值。
  useEffect(() => {
    applyTheme(theme)
    saveTheme(theme)
  }, [theme])

  useEffect(() => {
    let cancelled = false
    const load = () => {
      api
        .clock()
        .then((value) => {
          if (!cancelled) setClock(value)
        })
        .catch(() => undefined)
    }
    load()
    const timer = window.setInterval(load, 60_000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [])

  const statusTone = useMemo(() => (clock?.is_open ? 'bg-primary' : 'bg-ink-3'), [clock])

  return (
    <div className="flex h-full min-h-screen bg-canvas">
      <aside className="w-sidebar flex-shrink-0 bg-sidebar flex flex-col justify-between select-none">
        <div className="flex flex-col">
          <div className="px-5 pt-6 pb-5">
            <div className="text-[20px] font-bold tracking-tight text-white leading-none">STS</div>
            <p className="text-tiny text-sidebar-dim mt-1.5 leading-none">Smarter Trade System</p>
          </div>
          <SidebarSearch />
          <nav className="space-y-0.5">
            {NAV.map((item) => (
              <NavItem key={item.to} {...item} />
            ))}
          </nav>
          <div className="my-3 mx-5 border-t border-sidebar-line" />
          <div className="px-5 pb-2 text-tiny font-semibold text-sidebar-dim tracking-wider">系统</div>
          <nav className="space-y-0.5">
            {SYSTEM_NAV.map((item) => (
              <NavItem key={item.to} {...item} />
            ))}
          </nav>
        </div>
        <div className="p-5 border-t border-sidebar-line">
          <div className="flex items-center gap-2 mb-2">
            <span className={classNames('w-2 h-2 rounded-full', statusTone)} />
            <span className="text-tiny text-sidebar-muted nowrap">
              {clock ? `${clock.label} · ${clock.time}` : '读取时钟…'}
            </span>
          </div>
          <p className="text-tiny leading-relaxed text-sidebar-muted">数据源：AkShare（腾讯 / 东方财富 / 新浪）</p>
          <p className="text-tiny text-sidebar-dim mt-0.5 leading-relaxed">仅供学习研究，不构成投资建议。</p>
        </div>
      </aside>

      <div className="flex-1 min-w-0 flex flex-col h-screen overflow-hidden">
        <header className="h-header flex-shrink-0 bg-canvas border-b border-hairline px-7 flex items-center justify-between gap-4">
          <div className="flex items-baseline gap-4 min-w-0">
            <h1 className="text-page text-ink tracking-tight leading-none nowrap">{title}</h1>
            {subtitle ? <span className="text-sm text-ink-2 truncate">{subtitle}</span> : null}
          </div>
          <div className="flex items-center gap-3 flex-shrink-0">
            <div className="flex items-center gap-1.5 px-3 py-1 rounded-chip bg-primary-soft text-primary text-label border border-primary-line">
              <span className={classNames('w-1.5 h-1.5 rounded-full', clock?.is_open ? 'bg-primary' : 'bg-ink-3')} />
              <span className="nowrap">{clock ? `${clock.label} · ${clock.time}` : '—'}</span>
            </div>
            <span className="text-label text-ink-2 nowrap">数据 {clock?.time ?? '—'} · 腾讯</span>
            {onRefresh ? (
              <button
                type="button"
                onClick={onRefresh}
                className="flex items-center gap-1.5 text-label text-ink-2 hover:text-ink font-medium transition-colors duration-150 px-2 py-1 rounded hover:bg-sunken"
              >
                <IconRefresh size={14} />
                <span>刷新</span>
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => setTheme((prev) => (prev === 'light' ? 'dark' : 'light'))}
              className="flex items-center gap-1.5 px-2.5 py-1 rounded-input border border-hairline text-ink-2 text-label font-medium hover:bg-sunken transition-colors duration-150"
              title={theme === 'light' ? '切换到夜盘醒（深色）' : '切换到晨雾醒（浅色）'}
              aria-label={theme === 'light' ? '切换到夜盘醒深色主题' : '切换到晨雾醒浅色主题'}
            >
              {theme === 'light' ? (
                <IconSun size={14} className="text-warn" />
              ) : (
                <IconMoon size={14} className="text-primary" />
              )}
              <span>{THEME_LABEL[theme]}</span>
            </button>
          </div>
        </header>
        <main className="flex-1 min-w-0 overflow-y-auto px-7 py-6">{children}</main>
      </div>
    </div>
  )
}
