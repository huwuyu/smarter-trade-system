/**
 * 主题（晨雾醒 / 夜盘醒）：只切换 <html data-theme>，颜色全部由 CSS 变量接管。
 *
 * 首选值来自 localStorage，没有记录时跟随系统偏好；index.html 里的内联脚本
 * 在首帧前做同一件事，避免刷新时先闪一下浅色再变深。
 */
export type Theme = 'light' | 'dark'

export const THEME_STORAGE_KEY = 'sts-theme'

export const THEME_LABEL: Record<Theme, string> = {
  light: '浅色',
  dark: '深色',
}

/** 当前应使用的主题：已保存的优先，否则跟随系统。 */
export function readTheme(): Theme {
  try {
    const saved = window.localStorage.getItem(THEME_STORAGE_KEY)
    if (saved === 'light' || saved === 'dark') return saved
  } catch {
    // 隐私模式下 localStorage 会抛错，退回系统偏好即可
  }
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

/** 写入 <html data-theme>，CSS 变量随选择器切换。 */
export function applyTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme
}

export function saveTheme(theme: Theme): void {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, theme)
  } catch {
    // 存不下也不影响本次会话内的切换
  }
}
