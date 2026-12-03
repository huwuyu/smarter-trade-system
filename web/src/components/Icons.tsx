/**
 * 图标：全部内联 SVG，1.5px 线性，currentColor。
 * DESIGN.md 明令禁止图标字体与 emoji，所以这里不用任何 icon font。
 */
import type { SVGProps } from 'react'

type IconProps = SVGProps<SVGSVGElement> & { size?: number }

function base({ size = 16, ...props }: IconProps, children: React.ReactNode) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      {children}
    </svg>
  )
}

export const IconSearch = (p: IconProps) =>
  base(p, <><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></>)

export const IconTrend = (p: IconProps) =>
  base(p, <><path d="M13 7h8m0 0v8m0-8-8 8-4-4-6 6" /></>)

export const IconStar = (p: IconProps) =>
  base(p, <path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1-5.4-2.9-5.4 2.9 1-6.1L3.2 9.5l6.1-.9L12 3Z" />)

export const IconSwap = (p: IconProps) =>
  base(p, <><path d="M8 7h12m0 0-4-4m4 4-4 4" /><path d="M16 17H4m0 0 4 4m-4-4 4-4" /></>)

// 雷达脉冲：柱状图字形在 14–16px 下会读成「0 0」，且与「行情」的折线语义撞车。
export const IconMonitor = (p: IconProps) =>
  base(p, <><circle cx="12" cy="12" r="2.2" /><path d="M12 3a9 9 0 0 1 9 9" /><path d="M12 6.5a5.5 5.5 0 0 1 5.5 5.5" /><path d="M12 21a9 9 0 0 1-9-9" /><path d="M12 17.5A5.5 5.5 0 0 1 6.5 12" /></>)

export const IconSettings = (p: IconProps) =>
  base(p, <><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1A1.7 1.7 0 0 0 9 19.4a1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1A1.7 1.7 0 0 0 4.6 9a1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z" /></>)

export const IconRefresh = (p: IconProps) =>
  base(p, <><path d="M4 4v5h5" /><path d="M4.6 9a8 8 0 1 1 1.2 8.6" /></>)

export const IconSun = (p: IconProps) =>
  base(p, <><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4" /></>)

export const IconMoon = (p: IconProps) =>
  base(p, <path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5Z" />)

export const IconChevronDown = (p: IconProps) => base(p, <path d="m6 9 6 6 6-6" />)
export const IconChevronRight = (p: IconProps) => base(p, <path d="m9 6 6 6-6 6" />)
export const IconPlus = (p: IconProps) => base(p, <path d="M12 5v14M5 12h14" />)
export const IconClose = (p: IconProps) => base(p, <path d="M18 6 6 18M6 6l12 12" />)
export const IconCheck = (p: IconProps) => base(p, <path d="m20 6-11 11-5-5" />)
export const IconAlert = (p: IconProps) =>
  base(p, <><path d="M12 9v4m0 4h.01" /><path d="M10.3 3.9 2.4 17a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z" /></>)
export const IconInfo = (p: IconProps) =>
  base(p, <><circle cx="12" cy="12" r="9" /><path d="M12 11v5m0-8h.01" /></>)
export const IconTrash = (p: IconProps) =>
  base(p, <><path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" /><path d="M6 7l1 13h10l1-13" /></>)
export const IconDownload = (p: IconProps) =>
  base(p, <><path d="M12 3v12m0 0 4-4m-4 4-4-4" /><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" /></>)
export const IconUpload = (p: IconProps) =>
  base(p, <><path d="M12 21V9m0 0 4 4m-4-4-4 4" /><path d="M4 7V5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v2" /></>)
export const IconPlay = (p: IconProps) => base(p, <path d="M7 4v16l13-8L7 4Z" />)
export const IconPause = (p: IconProps) => base(p, <><path d="M8 5v14M16 5v14" /></>)
export const IconList = (p: IconProps) =>
  base(p, <><path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01" /></>)
export const IconChart = (p: IconProps) =>
  base(p, <><path d="M3 3v18h18" /><path d="m7 14 4-4 3 3 5-6" /></>)
export const IconCalendar = (p: IconProps) =>
  base(p, <><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M8 3v4m8-4v4M3 11h18" /></>)
export const IconDatabase = (p: IconProps) =>
  base(p, <><ellipse cx="12" cy="6" rx="8" ry="3" /><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6" /><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3" /></>)
export const IconSpark = (p: IconProps) =>
  base(p, <path d="M12 3v4m0 10v4M3 12h4m10 0h4M6.3 6.3l2.8 2.8m5.8 5.8 2.8 2.8m0-11.4-2.8 2.8m-5.8 5.8-2.8 2.8" />)
