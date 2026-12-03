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
        // 表面层级：画布 → 卡片 → 凹陷
        canvas: '#F4F5FA',
        card: '#FFFFFF',
        sunken: '#EDEFF7',
        subtle: '#F7F8FD',
        hairline: '#E1E4F0',
        'hairline-strong': '#CBD3E1',
        // 文字
        ink: '#141A2E',
        'ink-2': '#5F6879',
        'ink-3': '#99A4C7',
        'ink-4': '#8A94A6',
        // 侧栏（深墨蓝）
        sidebar: '#1A1F3D',
        'sidebar-raised': '#252B52',
        'sidebar-hover': '#232A54',
        'sidebar-active': '#2E3566',
        'sidebar-line': '#262C52',
        'sidebar-line-2': '#333C6E',
        'sidebar-text': '#C9D0E8',
        'sidebar-muted': '#99A4C7',
        'sidebar-dim': '#7E88A8',
        // 交互色（只给可点元素）
        primary: '#5B5BD6',
        'primary-hover': '#4A4AC4',
        'primary-soft': '#EEEEFC',
        'primary-line': '#DCDDF9',
        // 数据色（A 股口径：红涨绿跌）
        up: '#D42A22',
        'up-soft': '#FEF2F2',
        'up-line': '#FDC8C5',
        down: '#087F5B',
        'down-soft': '#ECFDF5',
        'down-line': '#B3E6D0',
        warn: '#B45309',
        'warn-soft': '#FEF6E7',
        'warn-line': '#F3D9A4',
        danger: '#B42318',
        flat: '#64748B',
        // 图表
        grid: '#EAEDF7',
        axis: '#9AA3BA',
        ma5: '#D97706',
        ma20: '#4F46E5',
        ma60: '#94A3B8',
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
