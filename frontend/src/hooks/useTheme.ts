import { useCallback, useEffect, useRef, useState } from 'react'

export type ThemePreference = 'light' | 'system' | 'dark'
export type ResolvedTheme = 'light' | 'dark'

const THEME_STORAGE_KEY = 'uphone.theme.v1'

function readStoredPreference(): ThemePreference {
  if (typeof window === 'undefined') return 'system'
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY)
    if (raw === 'light' || raw === 'dark' || raw === 'system') return raw
  } catch {
    // 忽略存储限制
  }
  return 'system'
}

function getSystemTheme(): ResolvedTheme {
  if (typeof window === 'undefined' || !window.matchMedia) return 'light'
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

/**
 * 自适应浅色 / 跟随系统 / 深色主题 Hook：
 * - 同步更新 `<html class="dark">`、`<meta name="theme-color">`；
 * - 在 Electron 桌面端自动同步 Windows 融合标题栏按钮颜色。
 */
export function useTheme() {
  const [preference, setPreferenceState] = useState<ThemePreference>(() => readStoredPreference())
  const [systemTheme, setSystemTheme] = useState<ResolvedTheme>(() => getSystemTheme())

  const resolved: ResolvedTheme = preference === 'system' ? systemTheme : preference
  const prevResolvedRef = useRef<ResolvedTheme | null>(null)

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = (event: MediaQueryListEvent) => {
      setSystemTheme(event.matches ? 'dark' : 'light')
    }
    setSystemTheme(mq.matches ? 'dark' : 'light')
    mq.addEventListener('change', onChange)
    const onStorage = (event: StorageEvent) => {
      if (event.key !== THEME_STORAGE_KEY) return
      const next = event.newValue
      if (next === 'light' || next === 'dark' || next === 'system') {
        setPreferenceState(next)
      }
    }
    window.addEventListener('storage', onStorage)
    return () => {
      mq.removeEventListener('change', onChange)
      window.removeEventListener('storage', onStorage)
    }
  }, [])

  useEffect(() => {
    const root = document.documentElement
    const isThemeSwitch = prevResolvedRef.current !== null && prevResolvedRef.current !== resolved
    prevResolvedRef.current = resolved

    let rafId: number | null = null
    if (isThemeSwitch) {
      root.classList.add('theme-switching')
    }
    root.classList.toggle('dark', resolved === 'dark')
    if (isThemeSwitch) {
      void root.offsetWidth
      rafId = window.requestAnimationFrame(() => {
        root.classList.remove('theme-switching')
      })
    }

    const meta = document.querySelector('meta[name="theme-color"]')
    if (meta) {
      meta.setAttribute('content', resolved === 'dark' ? '#111214' : '#f5f5f7')
    }
    void window.desktopApp?.setTitleBarTheme?.(resolved).catch(() => undefined)

    return () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId)
        root.classList.remove('theme-switching')
      }
    }
  }, [resolved])

  const setPreference = useCallback((next: ThemePreference) => {
    setPreferenceState(next)
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next)
    } catch {
      // 忽略存储限制
    }
  }, [])

  const cyclePreference = useCallback(() => {
    const order: readonly ThemePreference[] = ['light', 'system', 'dark']
    const next = order[(order.indexOf(preference) + 1) % order.length]
    setPreference(next)
  }, [preference, setPreference])

  return {
    preference,
    resolved,
    setPreference,
    cyclePreference,
  }
}
