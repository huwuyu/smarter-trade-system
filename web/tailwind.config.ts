import type { Config } from 'tailwindcss'

/**
 * 色板来源：design/stitch/html（云端稿 sts_1 / sts_11 / sts_21 实测一致）。
 * 命名对应 DESIGN.md 的语义角色，组件里只写语义类名，不写死十六进制。
 */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        // 全部语义色走 CSS 变量（通道值形式），浅 / 深两套 token 定义在
        // src/styles/index.css 的 :root 与 :root[data-theme='dark'] 里。
        // 写成 rgb(var(--x) / <alpha-value>) 才能继续用 bg-ink/30 这类透明度修饰。
        // 表面层级：画布 → 卡片 → 凹陷
        canvas: 'rgb(var(--canvas) / <alpha-value>)',
        card: 'rgb(var(--card) / <alpha-value>)',
        sunken: 'rgb(var(--sunken) / <alpha-value>)',
        subtle: 'rgb(var(--subtle) / <alpha-value>)',
        hairline: 'rgb(var(--hairline) / <alpha-value>)',
        'hairline-strong': 'rgb(var(--hairline-strong) / <alpha-value>)',
        // 文字
        ink: 'rgb(var(--ink) / <alpha-value>)',
        'ink-2': 'rgb(var(--ink-2) / <alpha-value>)',
        'ink-3': 'rgb(var(--ink-3) / <alpha-value>)',
        'ink-4': 'rgb(var(--ink-4) / <alpha-value>)',
        // 侧栏（浅色深墨蓝 / 深色近黑）
        sidebar: 'rgb(var(--sidebar) / <alpha-value>)',
        'sidebar-raised': 'rgb(var(--sidebar-raised) / <alpha-value>)',
        'sidebar-hover': 'rgb(var(--sidebar-hover) / <alpha-value>)',
        'sidebar-active': 'rgb(var(--sidebar-active) / <alpha-value>)',
        'sidebar-line': 'rgb(var(--sidebar-line) / <alpha-value>)',
        'sidebar-line-2': 'rgb(var(--sidebar-line-2) / <alpha-value>)',
        'sidebar-text': 'rgb(var(--sidebar-text) / <alpha-value>)',
        'sidebar-muted': 'rgb(var(--sidebar-muted) / <alpha-value>)',
        'sidebar-dim': 'rgb(var(--sidebar-dim) / <alpha-value>)',
        // 交互色（只给可点元素）
        primary: 'rgb(var(--primary) / <alpha-value>)',
        'primary-hover': 'rgb(var(--primary-hover) / <alpha-value>)',
        'primary-soft': 'rgb(var(--primary-soft) / <alpha-value>)',
        'primary-line': 'rgb(var(--primary-line) / <alpha-value>)',
        // 数据色（A 股口径：红涨绿跌）
        up: 'rgb(var(--up) / <alpha-value>)',
        'up-soft': 'rgb(var(--up-soft) / <alpha-value>)',
        'up-line': 'rgb(var(--up-line) / <alpha-value>)',
        down: 'rgb(var(--down) / <alpha-value>)',
        'down-soft': 'rgb(var(--down-soft) / <alpha-value>)',
        'down-line': 'rgb(var(--down-line) / <alpha-value>)',
        warn: 'rgb(var(--warn) / <alpha-value>)',
        'warn-soft': 'rgb(var(--warn-soft) / <alpha-value>)',
        'warn-line': 'rgb(var(--warn-line) / <alpha-value>)',
        danger: 'rgb(var(--danger) / <alpha-value>)',
        flat: 'rgb(var(--flat) / <alpha-value>)',
        // 图表
        grid: 'rgb(var(--grid) / <alpha-value>)',
        axis: 'rgb(var(--axis) / <alpha-value>)',
        ma5: 'rgb(var(--ma5) / <alpha-value>)',
        ma20: 'rgb(var(--ma20) / <alpha-value>)',
        ma60: 'rgb(var(--ma60) / <alpha-value>)',
        // 热力图五档（板块页色阶，深浅两套）
        'heat-up-3': 'rgb(var(--heat-up-3) / <alpha-value>)',
        'heat-up-2': 'rgb(var(--heat-up-2) / <alpha-value>)',
        'heat-up-2-ink': 'rgb(var(--heat-up-2-ink) / <alpha-value>)',
        'heat-up-1': 'rgb(var(--heat-up-1) / <alpha-value>)',
        'heat-down-1': 'rgb(var(--heat-down-1) / <alpha-value>)',
        'heat-down-2': 'rgb(var(--heat-down-2) / <alpha-value>)',
        'heat-down-2-ink': 'rgb(var(--heat-down-2-ink) / <alpha-value>)',
        'heat-down-3': 'rgb(var(--heat-down-3) / <alpha-value>)',
      },
      fontFamily: {
        sans: [
          'Inter', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI',
          'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'sans-serif',
        ],
        mono: ['JetBrains Mono', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
      fontSize: {
        // 设计稿实际用到的字号阶梯
        kpi: ['22px', { lineHeight: '28px', fontWeight: '600' }],
        'kpi-sm': ['20px', { lineHeight: '26px', fontWeight: '600' }],
        page: ['24px', { lineHeight: '32px', fontWeight: '600' }],
        h2: ['18px', { lineHeight: '26px', fontWeight: '600' }],
        h3: ['15px', { lineHeight: '22px', fontWeight: '600' }],
        body: ['14px', { lineHeight: '20px' }],
        sm: ['13px', { lineHeight: '18px' }],
        label: ['12px', { lineHeight: '16px', fontWeight: '500' }],
        tiny: ['11px', { lineHeight: '15px' }],
        micro: ['10px', { lineHeight: '14px' }],
      },
      borderRadius: {
        card: '12px',
        input: '10px',
        chip: '999px',
      },
      screens: {
        // DESIGN.md：1440 舒适（全列），1180–1439 紧凑（隐藏次要列）
        wide: '1440px',
      },
      spacing: {
        sidebar: '248px',
        header: '64px',
      },
      boxShadow: {
        // 只有浮层允许阴影，卡片一律无投影
        popover: '0 8px 24px rgba(15, 23, 42, 0.10)',
        drawer: '0 16px 48px rgba(15, 23, 42, 0.16)',
      },
      transitionTimingFunction: {
        terminal: 'cubic-bezier(0.2, 0, 0, 1)',
      },
    },
  },
  plugins: [],
} satisfies Config
